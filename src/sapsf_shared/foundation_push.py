"""Create foundation records in SF through the API: plan, send, read back, settle.

The one send engine for tools that prepare foundation data. A tool reads its own files into
``Record`` objects and passes the field metadata of the instance; this module decides what would
be created (``plan``), sends what a person approved (``send_approved``) and finds out later what
became of a send that was cut off (``settle``). ``plan`` and ``settle`` only read SF.

Rules:

- Create only. A code SF holds, on any date and with any status, is left alone: an upsert on it
  could replace its names and drop its links to other parents. There is no update, no end-dating
  and no delete here.
- Parents first: ``ORDER``. A parent counts when SF has it in force on the record's start date,
  or when this run would create it.
- Never to an instance that looks like production, and only with its company ID typed.
- Only records approved in a preview, with the values shown there. The plan is made again from a
  fresh read of SF, and one difference stops the send before anything goes out.
- One record at a time. Each is looked up again just before it is sent and read back after. The
  first that does not end well stops the run, so nothing is sent under a parent that failed.
- No request is sent twice. When SF's answer is lost, reading SF decides.
- The journal is written before and after every request, with what SF held before the run.

Banks have no parent and no dates. Pay scales are not covered. No employee data: organisation
codes and names only.

Metadata (``Meta``) is ``{entity: {field name in lower case: {...}}}`` with the keys ``field``,
``kind`` ("property" or "navigation"), ``required``, ``visible``, ``upsertable`` and
``max_length``. The caller makes sure it came from the instance that is written to.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sapsf_shared.exceptions import AmbiguousWriteError, SFClientError
from sapsf_shared.upsert import is_production_tenant, parse_upsert_response
from sapsf_shared.utils import odata_escape, parse_sf_date

JOURNAL_SCHEMA = "sf-foundation-push/v1"
JOURNAL_PREFIX = "Foundation_Push_Result_"
REMOVE_JOURNAL_SCHEMA = "sf-foundation-remove/v1"
REMOVE_JOURNAL_PREFIX = "Foundation_Remove_Result_"
ENDPOINT = "upsert?purgeType=incremental"
ALL_DATES = {"fromDate": "1900-01-01", "toDate": "9999-12-31"}
CHUNK = 50  # codes per request: short enough for the URL
READ_BACK_WAITS = (0, 2, 5)  # seconds before each try to read a sent record
# A cut-off send is settled only after this: SF may still be working on the last request
SETTLE_AFTER = timedelta(minutes=10)

CREATE, EXISTS, BLOCKED = "Would be created", "Already in SF, left alone", "Cannot be created"
UPDATE, NEW_SLICE = "Would update existing", "Would add dated slice"
REMOVE, REMOVED = "Would be removed", "removed"

PicklistMap = dict[str, dict[str, str]]

_LEAF_ENTITIES = frozenset(
    {
        "FOCostCenter",
        "FOLocation",
        "PayScaleLevel",
        "PayScalePayComponent",
        "Bank",
        "FOPayRange",
        "FOPayComponent",
    }
)

# Candidate Position field names per foundation entity for active-reference checks
_POSITION_FIELDS: dict[str, tuple[str, ...]] = {
    "FOCompany": ("company",),
    "FOBusinessUnit": ("businessUnit",),
    "FODivision": ("division",),
    "FODepartment": ("department",),
    "cust_SubDepartment": ("cust_subDepartment", "cust_SubDepartment", "cust_subdepartment"),
    "FOLocation": ("location",),
    "FOCostCenter": ("costCenter",),
    "FOJobCode": ("jobCode",),
    "FOPayGrade": ("payGrade",),
    "PayScaleType": ("payScaleType",),
    "PayScaleArea": ("payScaleArea",),
    "PayScaleGroup": ("payScaleGroup",),
    "PayScaleLevel": ("payScaleLevel",),
}

# What became of one record of a send
SENDING, CREATED, UPDATED, DIFFERENT, REFUSED, UNCERTAIN, ABSENT, NOT_SENT = (
    "sending",
    "created",
    "updated",
    "different",
    "refused",
    "uncertain",
    "absent",
    "not sent",
)

Meta = dict[str, dict[str, dict[str, Any]]]


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def parse_load_date(value: str) -> datetime | None:
    """A date as the load files write it. The whole value must be a date."""
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]00:00(:00(\.0+)?)?", text):
        text = text[:10]
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _sf_day(raw: Any, default: str) -> str:
    try:
        parsed = parse_sf_date(raw)
    except (OverflowError, ValueError):
        parsed = None
    return parsed.isoformat() if parsed else default


@dataclass(frozen=True)
class Parent:
    """A column that names a parent, and how the API takes it."""

    column: str
    entity: str
    field: str | tuple[str, ...]
    link: bool | str  # True, False, or "auto" (navigation iff metadata says so)
    optional: bool = False  # blank at the top of a tree
    exact_date: bool = False  # composite children require parent on the exact same start date
    aliases: tuple[str, ...] = ()

    @property
    def all_columns(self) -> tuple[str, ...]:
        return (self.column, *self.aliases)


@dataclass(frozen=True)
class Spec:
    label: str
    entity: str
    parents: tuple[Parent, ...]
    columns: dict[
        str, str | tuple[str, ...]
    ]  # file column -> API field(s), without language columns
    names: dict[str, str]  # language column prefix -> API field prefix
    start: str = "startDate"
    end: str = "endDate"
    status: str = "status"
    code_field: str = "externalCode"
    parent_key_field: str = ""
    sub_key_field: str = ""
    require_name: bool = True

    @property
    def dated(self) -> bool:
        return bool(self.start)

    @property
    def composite(self) -> bool:
        return bool(self.parent_key_field and self.sub_key_field)


_FO = {
    "effectiveStartDate": "startDate",
    "externalCode": "externalCode",
    "effectiveStatus": "status",
}
_FO_DATES = {
    "start-date": "startDate",
    "effectiveStartDate": "startDate",
    "startDate": "startDate",
    "externalCode": "externalCode",
    "status": "status",
    "effectiveStatus": "status",
    "name": "name_defaultValue",
    "description": "description_defaultValue",
}
_FO_NAMES = {"name": "name", "description": "description"}

# Reference-only entities: validated in SF when referenced as parents, never created here
REF_ENTITIES: dict[str, tuple[str, str, str, str, str]] = {
    "FOJobFunction": ("Job Function", "externalCode", "startDate", "endDate", "status"),
    "cust_jobSubFunction": (
        "Job Sub Function",
        "externalCode",
        "effectiveStartDate",
        "mdfSystemEffectiveEndDate",
        "mdfSystemStatus",
    ),
    "Currency": ("Currency", "code", "effectiveStartDate", "effectiveEndDate", "status"),
    "Country": ("Country", "code", "effectiveStartDate", "effectiveEndDate", "status"),
}

# In load order: each object's parents come before it
ORDER: tuple[Spec, ...] = (
    Spec(
        "Legal Entity",
        "FOCompany",
        (),
        {
            **_FO,
            "start-date": "startDate",
            "startDate": "startDate",
            "status": "status",
            "name": "name_defaultValue",
            "description": "description_defaultValue",
            "currency.code": "currency",
            "currency": "currency",
            "countryOfRegistration.code": "country",
            "country.code": "country",
            "country": "country",
            "defaultLocation.externalCode": "defaultLocation",
            "defaultLocation": "defaultLocation",
            "standardHours": "standardHours",
            "toNameFormat.externalCode": "toNameFormat",
            "toDisplayNameFormat.externalCode": "toDisplayNameFormat",
            "cust_toNameFormatGO.externalCode": "cust_toNameFormatGO",
            "cust_toCountry.code": "cust_toCountry",
        },
        _FO_NAMES,
    ),
    Spec(
        "Geozone",
        "FOGeozone",
        (),
        {
            **_FO_DATES,
            "adjustmentPercentage": "adjustmentPercentage",
        },
        _FO_NAMES,
    ),
    Spec(
        "Location Group",
        "FOLocationGroup",
        (),
        dict(_FO_DATES),
        _FO_NAMES,
    ),
    Spec(
        "Frequency",
        "FOFrequency",
        (),
        {
            "externalCode": "externalCode",
            "name": "name_defaultValue",
            "description": "description_defaultValue",
            "annualizationFactor": "annualizationFactor",
        },
        _FO_NAMES,
        start="",
        end="",
        status="",
    ),
    Spec(
        "Pay Grade",
        "FOPayGrade",
        (),
        {
            **_FO_DATES,
            "paygradeLevel": "paygradeLevel",
        },
        _FO_NAMES,
    ),
    Spec(
        "Compensation Type",
        "cust_CompensationType",
        (),
        {
            "effectiveStartDate": "effectiveStartDate",
            "externalCode": "externalCode",
            "mdfSystemStatus": "mdfSystemStatus",
            "effectiveStatus": "mdfSystemStatus",
            "status": "mdfSystemStatus",
            "externalName": "externalName_defaultValue",
            "name": "externalName_defaultValue",
            "country.code": ("country", "cust_country"),
            "country": ("country", "cust_country"),
            "cust_country.code": ("cust_country", "country"),
        },
        {"externalName": "externalName", "name": "externalName"},
        start="effectiveStartDate",
        end="mdfSystemEffectiveEndDate",
        status="mdfSystemStatus",
    ),
    Spec(
        "Pay Component Group",
        "FOPayComponentGroup",
        (),
        {
            **_FO_DATES,
            "currency.code": "currency",
            "currency": "currency",
            "useForComparatioCalc": "useForComparatioCalc",
            "showOnCompUI": "showOnCompUI",
            "sortOrder": "sortOrder",
            "displayOnSelfService": "displayOnSelfService",
        },
        _FO_NAMES,
    ),
    Spec(
        "Pay Component",
        "FOPayComponent",
        (
            Parent(
                "frequencyCode",
                "FOFrequency",
                ("frequencyCode", "frequency"),
                "auto",
                optional=True,
                aliases=("frequency.externalCode", "frequency"),
            ),
            Parent(
                "basePayComponentGroup",
                "FOPayComponentGroup",
                "basePayComponentGroup",
                "auto",
                optional=True,
                aliases=("basePayComponentGroup.externalCode",),
            ),
        ),
        {
            **_FO_DATES,
            "payComponentType": "payComponentType",
            "payComponentValue": "payComponentValue",
            "currency.code": "currency",
            "currency": "currency",
            "isEarning": "isEarning",
            "recurring": "recurring",
            "taxTreatment": "taxTreatment",
            "canOverride": "canOverride",
            "selfServiceDescription": "selfServiceDescription",
            "displayOnSelfService": "displayOnSelfService",
            "usedForCompPlanning": "usedForCompPlanning",
            "target": "target",
            "isEndDatedPayment": "isEndDatedPayment",
            "number": "number",
            "unitOfMeasure": "unitOfMeasure",
            "rate": "rate",
        },
        _FO_NAMES,
    ),
    Spec(
        "Business Unit",
        "FOBusinessUnit",
        (
            Parent("cust_legalEntity.externalCode", "FOCompany", "cust_legalEntity", True),
            Parent(
                "cust_parentBusinessUnit.externalCode",
                "FOBusinessUnit",
                "cust_parentBusinessUnit",
                False,
                optional=True,
            ),
        ),
        {**_FO, "cust_businessUnitType.externalCode": "cust_businessUnitType"},
        _FO_NAMES,
    ),
    Spec(
        "Division",
        "FODivision",
        (
            Parent("cust_BusinessUnit.externalCode", "FOBusinessUnit", "cust_BusinessUnit", True),
            Parent("parentDivision.externalCode", "FODivision", "parent", False, optional=True),
        ),
        _FO,
        _FO_NAMES,
    ),
    Spec(
        "Department",
        "FODepartment",
        (
            Parent("cust_Division.externalCode", "FODivision", "cust_Division", True),
            Parent("parentDepartment.externalCode", "FODepartment", "parent", False, optional=True),
        ),
        _FO,
        _FO_NAMES,
    ),
    Spec(
        "Sub-Department",
        "cust_SubDepartment",
        (
            Parent("cust_Department.externalCode", "FODepartment", "cust_Department", True),
            # Named after departments, but the codes SF holds there are sub-departments
            Parent(
                "cust_parentDepartment.externalCode",
                "cust_SubDepartment",
                "cust_parentDepartment",
                False,
                optional=True,
            ),
        ),
        {
            "effectiveStartDate": "effectiveStartDate",
            "externalCode": "externalCode",
            "effectiveStatus": "mdfSystemStatus",
            "mdfSystemStatus": "mdfSystemStatus",
        },
        {
            "name": "externalName",
            "externalName": "externalName",
            "description": "cust_description",
            "cust_description": "cust_description",
        },
        start="effectiveStartDate",
        end="mdfSystemEffectiveEndDate",
        status="mdfSystemStatus",
    ),
    Spec(
        "Location",
        "FOLocation",
        (
            Parent("LegalEntity.externalCode", "FOCompany", "companyFlx", False),
            Parent("BusinessUnit.externalCode", "FOBusinessUnit", "businessUnitFlx", False),
            Parent(
                "geozone.externalCode",
                "FOGeozone",
                ("geozoneFlx", "geozone"),
                False,
                optional=True,
                aliases=("geozone",),
            ),
            Parent(
                "locationGroup.externalCode",
                "FOLocationGroup",
                ("locationGroup", "locationGroupFlx"),
                False,
                optional=True,
                aliases=("locationGroup",),
            ),
        ),
        {
            "start-date": "startDate",
            "externalCode": "externalCode",
            "status": "status",
            "name": "name",
            "description": "description",
            "timezone": "timezone",
            "address.country": "addressCountry",
            "address.address1": "addressAddress1",
            "address.address2": "addressAddress2",
            "address.city": "addressCity",
            "address.state": "addressState",
            "address.province": "addressProvince",
            "address.county": "addressCounty",
            "address.zip-code": "addressZipCode",
        },
        {},
    ),
    Spec(
        "Cost Center",
        "FOCostCenter",
        (
            Parent("legalEntity.externalCode", "FOCompany", "legalEntity", False),
            Parent("cust_BusinessUnit.externalCode", "FOBusinessUnit", "cust_BusinessUnit", True),
        ),
        _FO,
        _FO_NAMES,
    ),
    Spec(
        "Pay Group",
        "FOPayGroup",
        (
            Parent(
                "legalEntity.externalCode",
                "FOCompany",
                ("legalEntity", "companyFlx", "cust_legalEntity"),
                "auto",
                optional=True,
                aliases=("LegalEntity.externalCode", "cust_legalEntity.externalCode", "company"),
            ),
        ),
        {
            **_FO_DATES,
            "paymentFrequency": ("paymentFrequency", "payFrequency", "paymentFrequencyFO"),
            "payFrequency": ("paymentFrequency", "payFrequency", "paymentFrequencyFO"),
            "paymentFrequencyFO": ("paymentFrequencyFO", "paymentFrequency"),
            "weeksInPayPeriod": "weeksInPayPeriod",
            "lag": "lag",
            "earliestChangeDate": "earliestChangeDate",
            "dataDelimiter": "dataDelimiter",
            "decimalPoint": "decimalPoint",
            "primaryContactID": "primaryContactID",
            "primaryContactEmail": "primaryContactEmail",
            "primaryContactName": "primaryContactName",
            "secondaryContactID": "secondaryContactID",
            "secondaryContactEmail": "secondaryContactEmail",
            "secondaryContactName": "secondaryContactName",
        },
        _FO_NAMES,
    ),
    Spec(
        "Pay Range",
        "FOPayRange",
        (
            Parent(
                "payGrade.externalCode",
                "FOPayGrade",
                ("payGradeFlx", "payGrade"),
                "auto",
                optional=True,
                aliases=("payGrade",),
            ),
            Parent(
                "geozone.externalCode",
                "FOGeozone",
                ("geozoneFlx", "geozone"),
                "auto",
                optional=True,
                aliases=("geozone",),
            ),
            Parent(
                "LegalEntity.externalCode",
                "FOCompany",
                ("companyFlx", "legalEntity", "company"),
                "auto",
                optional=True,
                aliases=("legalEntity.externalCode", "company"),
            ),
            Parent(
                "frequency.externalCode",
                "FOFrequency",
                ("frequencyCode", "frequency"),
                "auto",
                optional=True,
                aliases=("frequencyCode", "frequency"),
            ),
            Parent(
                "cust_CompensationType.externalCode",
                "cust_CompensationType",
                ("custCompensationTypeFlx", "cust_CompensationType"),
                "auto",
                optional=True,
                aliases=("cust_CompensationType",),
            ),
        ),
        {
            **_FO_DATES,
            "minimumPay": "minimumPay",
            "midPoint": "midPoint",
            "maximumPay": "maximumPay",
            "currency.code": "currency",
            "currency": "currency",
            "payRangeGroup": "payRangeGroup",
        },
        _FO_NAMES,
    ),
    Spec(
        "Pay Scale Type",
        "PayScaleType",
        (),
        {
            "code": "code",
            "payScaleType": "payScaleType",
            "country.code": "country",
            "country": "country",
            "externalName": "externalName_defaultValue",
        },
        {"externalName": "externalName"},
        start="",
        end="",
        status="",
        code_field="code",
    ),
    Spec(
        "Pay Scale Area",
        "PayScaleArea",
        (),
        {
            "code": "code",
            "payScaleArea": "payScaleArea",
            "country.code": "country",
            "country": "country",
            "externalName": "externalName_defaultValue",
        },
        {"externalName": "externalName"},
        start="",
        end="",
        status="",
        code_field="code",
    ),
    Spec(
        "Pay Scale Group",
        "PayScaleGroup",
        (
            Parent(
                "payScaleArea",
                "PayScaleArea",
                "payScaleArea",
                "auto",
                aliases=("payScaleArea.code",),
            ),
            Parent(
                "payScaleType",
                "PayScaleType",
                "payScaleType",
                "auto",
                aliases=("payScaleType.code",),
            ),
            Parent(
                "cust_CompensationType.externalCode",
                "cust_CompensationType",
                "cust_CompensationType",
                "auto",
                optional=True,
                aliases=("cust_CompensationType",),
            ),
        ),
        {
            "code": "code",
            "payScaleGroup": "payScaleGroup",
            "country.code": "country",
            "country": "country",
            "cust_TariffIndicator.externalCode": "cust_TariffIndicator",
            "cust_TariffIndicator": "cust_TariffIndicator",
            "externalName": "externalName_defaultValue",
        },
        {"externalName": "externalName"},
        start="",
        end="",
        status="",
        code_field="code",
    ),
    Spec(
        "Pay Scale Level",
        "PayScaleLevel",
        (
            Parent(
                "payScaleGroup",
                "PayScaleGroup",
                "payScaleGroup",
                "auto",
                aliases=("payScaleGroup.code",),
            ),
            Parent(
                "nextPayScaleLevel.code",
                "PayScaleLevel",
                "nextPayScaleLevel",
                "auto",
                optional=True,
                aliases=("nextPayScaleLevel",),
            ),
        ),
        {
            "code": "code",
            "effectiveStartDate": "effectiveStartDate",
            "payScaleLevel": "payScaleLevel",
            "cust_Years": "cust_Years",
            "cust_ProgressionCriteria.externalCode": "cust_ProgressionCriteria",
            "cust_ProgressionCriteria": "cust_ProgressionCriteria",
            "externalName": "externalName_defaultValue",
        },
        {"externalName": "externalName"},
        start="effectiveStartDate",
        end="effectiveEndDate",
        status="",
        code_field="code",
    ),
    Spec(
        "Pay Scale Level pay components",
        "PayScalePayComponent",
        (
            Parent(
                "PayScaleLevel_code",
                "PayScaleLevel",
                "PayScaleLevel_code",
                False,
                exact_date=True,
            ),
            Parent("code", "FOPayComponent", "code", False),
            Parent(
                "frequency.externalCode",
                "FOFrequency",
                ("frequency", "frequencyCode"),
                False,
                optional=True,
                aliases=("frequency", "frequencyCode"),
            ),
        ),
        {
            "PayScaleLevel_code": "PayScaleLevel_code",
            "PayScaleLevel_effectiveStartDate": "PayScaleLevel_effectiveStartDate",
            "code": "code",
            "amount": "amount",
            "currency.code": "currency",
            "currency": "currency",
            "number": "number",
            "unit.code": "unit",
            "unit": "unit",
            "rate": "rate",
            "percentage": "percentage",
        },
        {},
        start="PayScaleLevel_effectiveStartDate",
        end="",
        status="",
        code_field="code",
        parent_key_field="PayScaleLevel_code",
        sub_key_field="code",
        require_name=False,
    ),
    Spec(
        "Job Classification",
        "FOJobCode",
        (
            Parent(
                "payGrade.externalCode",
                "FOPayGrade",
                ("grade", "payGrade"),
                "auto",
                optional=True,
                aliases=("grade", "payGrade"),
            ),
            Parent(
                "jobFunction.externalCode",
                "FOJobFunction",
                "jobFunction",
                "auto",
                optional=True,
                aliases=("jobFunction",),
            ),
            Parent(
                "cust_jobSubFunction.externalCode",
                "cust_jobSubFunction",
                ("cust_jobsubfunction", "cust_jobSubFunction"),
                "auto",
                optional=True,
                aliases=("cust_jobsubfunction", "cust_jobSubFunction"),
            ),
            Parent(
                "payScaleGroup.code",
                "PayScaleGroup",
                "payScaleGroup",
                "auto",
                optional=True,
                aliases=("payScaleGroup",),
            ),
            Parent(
                "payScaleLevel.code",
                "PayScaleLevel",
                "payScaleLevel",
                "auto",
                optional=True,
                aliases=("payScaleLevel",),
            ),
        ),
        {
            **_FO,
            "start-date": "startDate",
            "startDate": "startDate",
            "status": "status",
            "name": "name_defaultValue",
            "description": "description_defaultValue",
            "defaultJobLevel": "defaultJobLevel",
            "defaultEmployeeClass": "defaultEmployeeClass",
            "defaultSupervisorLevel": "defaultSupervisorLevel",
            "employeeClass": "employeeClass",
            "employeeClass.externalCode": "employeeClass",
            "isFulltimeEmployee": "isFulltimeEmployee",
            "regularTemporary": "regularTemporary",
            "regularTemporary.externalCode": "regularTemporary",
            "standardHours": "standardHours",
            "workerCompCode": "workerCompCode",
            "cust_careerPath": "cust_careerPath",
            "cust_careerPath.externalCode": "cust_careerPath",
            "cust_JobClassificationStatus": "cust_JobClassificationStatus",
            "cust_JobClassificationStatus.externalCode": "cust_JobClassificationStatus",
            "cust_OrgType": ("cust_OrgType", "cust_Org_Types"),
            "cust_Org_Types": ("cust_Org_Types", "cust_OrgType"),
            "cust_OrgType.externalCode": ("cust_OrgType", "cust_Org_Types"),
            "cust_Org_Types.externalCode": ("cust_Org_Types", "cust_OrgType"),
        },
        _FO_NAMES,
    ),
    Spec(
        "Job Classification Country",
        "JobClassificationCountry",
        (
            Parent(
                "JobClassification_externalCode",
                "FOJobCode",
                "JobClassification_externalCode",
                False,
                exact_date=True,
            ),
        ),
        {
            "JobClassification_externalCode": "JobClassification_externalCode",
            "JobClassification_effectiveStartDate": "JobClassification_effectiveStartDate",
            "country.code": "country",
            "country": "country",
        },
        {},
        start="JobClassification_effectiveStartDate",
        end="",
        status="",
        code_field="country",
        parent_key_field="JobClassification_externalCode",
        sub_key_field="country",
        require_name=False,
    ),
    Spec(
        "Bank",
        "Bank",
        (),
        {
            "externalCode": "externalCode",
            "bankCountry.code": "bankCountry",
            "bankName": "bankName",
            "bankBranch": "bankBranch",
            "street": "street",
            "city": "city",
            "businessIdentifierCode": "businessIdentifierCode",
            "routingNumber": "routingNumber",
            "effectiveStatus": "effectiveStatus",
        },
        {},
        start="",
        end="",
        status="effectiveStatus",
    ),
)
_BY_ENTITY = {s.entity: s for s in ORDER}
_DATES: dict[str, tuple[str, str, str, str]] = {
    entity: (code_field, start, end, status)
    for entity, (_label, code_field, start, end, status) in REF_ENTITIES.items()
}
_DATES.update({s.entity: (s.code_field, s.start, s.end, s.status) for s in ORDER})
_LABELS: dict[str, str] = {entity: label for entity, (label, *_rest) in REF_ENTITIES.items()}
_LABELS.update({s.entity: s.label for s in ORDER})
# Columns that steer a file import, and the end date, which SF sets itself
_NOT_SENT = frozenset({"[operator]", "end-date", "effectiveenddate", "parent.code"})

Slice = tuple[str, str, bool]  # start, end, active
Slices = dict[str, dict[str, list[Slice]]]  # entity -> code -> dated records


@dataclass
class Record:
    """One row of an import file and what a push would do with it."""

    spec: Spec
    file: str
    values: dict[str, str]
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    status: str = ""
    action: str = ""
    changes: list[dict[str, str]] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)
    held: list[str] = field(default_factory=list)  # why the tool itself will not create it

    @property
    def code(self) -> str:
        if self.spec.composite:
            parent_val = self.values.get(self.spec.parent_key_field, "")
            sub_val = (
                self.values.get(self.spec.sub_key_field)
                or self.values.get(f"{self.spec.sub_key_field}.code")
                or ""
            )
            return f"{parent_val}|{sub_val}" if parent_val and sub_val else ""
        return (
            self.values.get(self.spec.code_field)
            or self.values.get("externalCode")
            or self.values.get("code", "")
        )

    @property
    def start(self) -> str:
        """The start date as yyyy-mm-dd, or blank when it is not a date."""
        if not self.spec.dated:
            return "1900-01-01"
        for col, target in self.spec.columns.items():
            targets = target if isinstance(target, tuple) else (target,)
            if self.spec.start in targets and self.values.get(col, ""):
                parsed = parse_load_date(self.values[col])
                return f"{parsed:%Y-%m-%d}" if parsed else ""
        return ""

    @property
    def name(self) -> str:
        for column in (
            "name.defaultValue",
            "name.en_US",
            "name",
            "externalName.defaultValue",
            "externalName.en_US",
            "externalName",
            "bankName",
            "payScaleLevel",
            "payScaleGroup",
            "payScaleArea",
            "payScaleType",
            "country.code",
            "country",
        ):
            if self.values.get(column):
                return self.values[column]
        return ""

    @property
    def key(self) -> str:
        return f"{self.spec.label}|{self.code}"

    @property
    def fingerprint(self) -> str:
        """Changes when anything that would be sent changes. Blank when nothing would be."""
        if not self.payload:
            return ""
        text = json.dumps(self.payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def parents(self, parent: Parent) -> list[str]:
        out: list[str] = []
        for col in parent.all_columns:
            raw = self.values.get(col, "")
            for part in raw.split("|"):
                item = part.strip()
                if item and item not in out:
                    out.append(item)
        return out


def spec_for_columns(columns: list[str]) -> Spec | None:
    """The object a file holds, from its technical header."""
    have = set(columns)
    lower = {c.lower() for c in columns}
    if any(c.startswith("toPayScalePayComponents.") for c in columns) or (
        {"PayScaleLevel_code", "amount"} <= have
    ):
        return _BY_ENTITY["PayScalePayComponent"]
    if {"code", "payScaleLevel"} <= have:
        return _BY_ENTITY["PayScaleLevel"]
    if {"code", "payScaleGroup"} <= have:
        return _BY_ENTITY["PayScaleGroup"]
    if {"code", "payScaleArea"} <= have:
        return _BY_ENTITY["PayScaleArea"]
    if {"code", "payScaleType"} <= have:
        return _BY_ENTITY["PayScaleType"]
    if any(c.startswith("toJobClassificationCountry.") for c in columns) or (
        {"JobClassification_externalCode", "country"} <= have
        or {"JobClassification_externalCode", "country.code"} <= have
    ):
        return _BY_ENTITY["JobClassificationCountry"]
    if "externalCode" not in have:
        return None
    if "bankName" in have:
        return _BY_ENTITY["Bank"]
    if {"start-date", "LegalEntity.externalCode"} <= have:
        return _BY_ENTITY["FOLocation"]
    if "legalEntity.externalCode" in have:
        return _BY_ENTITY["FOCostCenter"]
    for entity in ("FOBusinessUnit", "FODivision", "FODepartment", "cust_SubDepartment"):
        spec = _BY_ENTITY[entity]
        if spec.parents[0].column in have:
            return spec
    if "currency.code" in lower and "countryofregistration.code" in lower:
        return _BY_ENTITY["FOCompany"]
    if "adjustmentpercentage" in lower:
        return _BY_ENTITY["FOGeozone"]
    if "annualizationfactor" in lower:
        return _BY_ENTITY["FOFrequency"]
    if "paygradelevel" in lower:
        return _BY_ENTITY["FOPayGrade"]
    if "minimumpay" in lower and "maximumpay" in lower:
        return _BY_ENTITY["FOPayRange"]
    if "useforcomparatiocalc" in lower or "showoncompui" in lower:
        return _BY_ENTITY["FOPayComponentGroup"]
    if "paycomponenttype" in lower:
        return _BY_ENTITY["FOPayComponent"]
    if {"payfrequency", "paymentfrequency", "paymentfrequencyfo"} & lower:
        return _BY_ENTITY["FOPayGroup"]
    if ({"paygrade.externalcode", "grade"} & lower) and (
        {
            "jobfunction.externalcode",
            "jobfunction",
            "cust_jobsubfunction.externalcode",
            "cust_jobsubfunction",
            "cust_careerpath",
        }
        & lower
    ):
        return _BY_ENTITY["FOJobCode"]
    return None


def _resolve_field(target: str | tuple[str, ...], fields: dict[str, dict[str, Any]] | None) -> str:
    if isinstance(target, str):
        return target
    if not target:
        return ""
    if fields:
        for candidate in target:
            meta = fields.get(candidate.lower())
            if meta and meta.get("upsertable"):
                return candidate
        for candidate in target:
            if candidate.lower() in fields:
                return candidate
    return target[0]


def _is_nav_link(parent: Parent, field_name: str, fields: dict[str, dict[str, Any]]) -> bool:
    if parent.link == "auto":
        return fields.get(field_name.lower(), {}).get("kind") == "navigation"
    return bool(parent.link)


def fetch_slices(client: Any, wanted: dict[str, set[str]]) -> Slices:
    """Every dated record of these codes. A read that fails raises: a gap is never assumed."""
    out: Slices = {}
    for entity, codes in wanted.items():
        spec = _BY_ENTITY.get(entity)
        found: dict[str, list[Slice]] = defaultdict(list)
        if spec and spec.composite:
            parent_codes = sorted({c.partition("|")[0] for c in codes if "|" in c})
            for i in range(0, len(parent_codes), CHUNK):
                values = ",".join(f"'{odata_escape(c)}'" for c in parent_codes[i : i + CHUNK])
                for r in client.get(
                    entity,
                    select=[spec.parent_key_field, spec.sub_key_field, spec.start],
                    filter_expr=f"{spec.parent_key_field} in {values}",
                    params=dict(ALL_DATES),
                ):
                    key = (
                        f"{_text(r.get(spec.parent_key_field))}|{_text(r.get(spec.sub_key_field))}"
                    )
                    if key in codes:
                        day = _sf_day(r.get(spec.start), "1900-01-01")
                        found[key].append((day, day, True))
        else:
            code_field, start, end, status = _DATES[entity]
            ordered = sorted(codes)
            for i in range(0, len(ordered), CHUNK):
                values = ",".join(f"'{odata_escape(c)}'" for c in ordered[i : i + CHUNK])
                for r in client.get(
                    entity,
                    select=[code_field, *(n for n in (start, end, status) if n)],
                    filter_expr=f"{code_field} in {values}",
                    params=dict(ALL_DATES) if start else None,
                ):
                    found[_text(r.get(code_field))].append(
                        (
                            _sf_day(r.get(start), "1900-01-01") if start else "1900-01-01",
                            _sf_day(r.get(end), "9999-12-31") if end else "9999-12-31",
                            (not status) or _text(r.get(status)).upper() in {"A", "ACTIVE"},
                        )
                    )
        out[entity] = {code: sorted(rows) for code, rows in found.items()}
    return out


def wanted_codes(records: list[Record]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for r in records:
        if r.code:
            out[r.spec.entity].add(r.code)
        for parent in r.spec.parents:
            out[parent.entity].update(r.parents(parent))
    return {entity: codes for entity, codes in out.items() if codes}


def _enc(value: str, url_encode: bool) -> str:
    escaped = value.replace("'", "''")
    return quote(escaped, safe="") if url_encode else escaped


def _uri(entity: str, code: str, start: str, *, url_encode: bool = False) -> str:
    spec = _BY_ENTITY.get(entity)
    if spec and spec.composite:
        parent_code, _, sub_code = code.partition("|")
        return (
            f"{entity}({spec.parent_key_field}='{_enc(parent_code, url_encode)}',"
            f"{spec.start}=datetime'{start}T00:00:00',"
            f"{spec.sub_key_field}='{_enc(sub_code, url_encode)}')"
        )
    code_field, start_field, _end, _status = _DATES[entity]
    key = _enc(code, url_encode)
    if not start_field:
        if code_field == "externalCode":
            return f"{entity}('{key}')"
        return f"{entity}({code_field}='{key}')"
    return f"{entity}({code_field}='{key}',{start_field}=datetime'{start}T00:00:00')"


def _parent_start(
    r: Record,
    entity: str,
    code: str,
    in_sf: Slices,
    planned: dict[tuple[str, str], str],
    *,
    exact_date: bool = False,
) -> str:
    """Start of the parent's record in force on this record's start; blank adds a problem."""
    slices = in_sf.get(entity, {}).get(code, [])
    label = _LABELS.get(entity, entity)
    if exact_date:
        for start, _end, active in slices:
            if active and start == r.start:
                return start
        if slices:
            r.problems.append(f"{label} {code} has no active record starting on {r.start}.")
            return ""
        mine = planned.get((entity, code))
        if mine is None:
            r.problems.append(f"{label} {code} is not in SF and this run would not create it.")
        elif mine != r.start:
            r.problems.append(f"{label} {code} would start on {mine}, not {r.start}.")
        else:
            return mine
        return ""
    for start, end, active in slices:
        if active and start <= r.start <= end:
            return start
    if slices:
        later = [s for s, _e, active in slices if active and s > r.start]
        r.problems.append(
            f"{label} {code} starts on {min(later)}, after this record."
            if later
            else f"{label} {code} is inactive or ended on {r.start}."
        )
        return ""
    mine = planned.get((entity, code))
    if mine is None:
        r.problems.append(f"{label} {code} is not in SF and this run would not create it.")
    elif mine > r.start:
        r.problems.append(f"{label} {code} would start on {mine}, after this record.")
    else:
        return mine
    return ""


def _add_parents(
    r: Record,
    in_sf: Slices,
    planned: dict[tuple[str, str], str],
    fields: dict[str, dict[str, Any]],
) -> None:
    for parent in r.spec.parents:
        codes = r.parents(parent)
        if not codes:
            if not parent.optional:
                r.problems.append(f"No parent in {parent.column}.")
            continue
        field_name = _resolve_field(parent.field, fields)
        is_link = _is_nav_link(parent, field_name, fields)
        if parent.optional and not fields.get(field_name.lower(), {}).get("upsertable"):
            r.problems.append(f"{parent.column} cannot be sent: SF has no such field to write.")
            continue
        if parent.entity == r.spec.entity and r.code in codes:
            r.problems.append(f"The record is its own parent in {parent.column}.")
            continue
        starts = [
            _parent_start(r, parent.entity, c, in_sf, planned, exact_date=parent.exact_date)
            for c in codes
        ]
        if is_link:
            links = [
                {"__metadata": {"uri": _uri(parent.entity, c, s)}}
                for c, s in zip(codes, starts, strict=True)
                if s
            ]
            r.payload[field_name] = links[0] if len(links) == 1 else links
            if len(links) > 1:
                r.notes.append(f"{len(links)} parents: check in SF that all of them arrive.")
        elif len(codes) > 1:
            r.problems.append(
                f"{parent.column} holds {len(codes)} codes and the API field takes "
                "one: load this record by file import."
            )
        else:
            r.payload[field_name] = codes[0]


def _api_field(spec: Spec, column: str, fields: dict[str, dict[str, Any]] | None = None) -> str:
    """API field of a file column, blank when there is none."""
    if column in spec.columns:
        return _resolve_field(spec.columns[column], fields)
    prefix, _, language = column.partition(".")
    if language and prefix in spec.names:
        return f"{spec.names[prefix]}_{language}"
    if fields:
        candidate = ""
        if column.lower().startswith("address."):
            part = column[len("address.") :]
            camel = "".join(piece[:1].upper() + piece[1:] for piece in part.split("-") if piece)
            candidate = f"address{camel}" if camel else ""
        elif column.endswith(".externalCode"):
            candidate = column[: -len(".externalCode")]
        elif column.endswith(".code"):
            candidate = column[: -len(".code")]
        elif "." not in column:
            candidate = column
        if candidate and candidate.lower().startswith(("cust_", "address")):
            meta = fields.get(candidate.lower())
            if meta and meta.get("kind") == "property" and meta.get("upsertable"):
                return str(meta["field"])
    return ""


def unmapped_columns(
    spec: Spec, values: dict[str, str], fields: dict[str, dict[str, Any]] | None = None
) -> list[str]:
    """Filled columns this module does not send for the object, whatever the instance accepts.

    ``plan`` only notes them. A tool can put them in ``Record.held`` instead: a record created
    without them stays incomplete, because nothing here updates it later.
    """
    known = {col for p in spec.parents for col in p.all_columns}
    return [
        c
        for c, v in values.items()
        if v and c not in known and c.lower() not in _NOT_SENT and not _api_field(spec, c, fields)
    ]


def _resolve_picklist_value(
    column: str,
    value: str,
    meta: dict[str, Any],
    picklists: PicklistMap | None,
    r: Record,
) -> str:
    if not picklists:
        return value
    pl_name = _text(meta.get("picklist"))
    if not pl_name:
        return value
    pl_map = picklists.get(pl_name.lower())
    if not pl_map:
        return value
    resolved = pl_map.get(value.strip().lower())
    if resolved is None:
        r.problems.append(f"{column} value '{value}' is not in picklist '{pl_name}'.")
        return value
    if resolved != value:
        r.notes.append(f"Resolved {column} '{value}' -> '{resolved}' via picklist {pl_name}.")
    return resolved


def _add_values(
    r: Record, fields: dict[str, dict[str, Any]], picklists: PicklistMap | None = None
) -> None:
    parent_columns = {col for p in r.spec.parents for col in p.all_columns}
    no_field: list[str] = []
    for column, value in r.values.items():
        if not value or column in parent_columns or column.lower() in _NOT_SENT:
            continue  # a blank is never sent: it would clear the field
        name = _api_field(r.spec, column, fields)
        meta = fields.get(name.lower())
        if not name or meta is None or not meta["upsertable"]:
            no_field.append(column)
            continue
        value = _resolve_picklist_value(column, value, meta, picklists, r)
        limit = meta.get("max_length")
        if limit and len(value) > int(limit):
            r.problems.append(f"{column} has {len(value)} characters; SF takes {limit}.")
        r.payload[name] = value
    if no_field:
        r.notes.append("Not sent, no such field in the API: " + ", ".join(no_field) + ".")
    if r.spec.dated and r.start:
        parsed = parse_load_date(r.start)
        assert parsed is not None
        r.payload[r.spec.start] = f"/Date({int(parsed.timestamp() * 1000)})/"


def _check_required(r: Record, fields: dict[str, dict[str, Any]]) -> None:
    """Required API fields the payload does not fill. ``<link>Prop`` is the link's text twin."""
    for meta in fields.values():
        name = meta["field"]
        if not meta["required"] or not meta["upsertable"] or meta["kind"] != "property":
            continue
        if name not in r.payload and name.removesuffix("Prop") not in r.payload:
            r.problems.append(f"Required field {name} is blank.")


def _build(
    r: Record,
    in_sf: Slices,
    planned: dict[tuple[str, str], str],
    meta: Meta,
    *,
    picklists: PicklistMap | None = None,
) -> None:
    fields = meta.get(r.spec.entity)
    if not fields:
        r.problems.append(f"No field metadata for {r.spec.entity}: pull the SF metadata again.")
        return
    if not r.start:
        r.problems.append("The start date is blank or not a date.")
        return
    if r.spec.status:
        status_cols = [
            c
            for c, f in r.spec.columns.items()
            if r.spec.status in (f if isinstance(f, tuple) else (f,))
        ]
        status_col = next((c for c in status_cols if r.values.get(c)), status_cols[0])
        if r.values.get(status_col, "").upper() not in {"A", "ACTIVE"}:
            r.problems.append("Only active records are created: the status is not A.")
        else:
            r.values[status_col] = "A"
    r.payload["__metadata"] = {"uri": _uri(r.spec.entity, r.code, r.start)}
    _add_values(r, fields, picklists=picklists)
    before = len(r.problems)
    _add_parents(r, in_sf, planned, fields)
    if len(r.problems) == before:
        _check_required(r, fields)
    if r.spec.require_name:
        if not r.name:
            r.problems.append("The name is blank.")
        elif r.name == r.code or (len(r.code) >= 4 and r.name.endswith(r.code[-4:])):
            r.notes.append("The name looks like a placeholder made from the code: check it.")


def _above(records: list[Record], in_sf: Slices) -> dict[tuple[str, str], str]:
    """Record -> its parent of the same object, where the files hold both and SF lacks both."""
    missing = {
        (r.spec.entity, r.code) for r in records if not in_sf.get(r.spec.entity, {}).get(r.code)
    }
    return {
        (r.spec.entity, r.code): code
        for r in records
        for parent in r.spec.parents
        if parent.entity == r.spec.entity and (r.spec.entity, r.code) in missing
        for code in r.parents(parent)[:1]
        if (r.spec.entity, code) in missing
    }


def _chain(r: Record, above: dict[tuple[str, str], str]) -> list[str]:
    """The parents of the same object over a record, nearest first. Holds its own code in a circle."""
    chain: list[str] = []
    code = above.get((r.spec.entity, r.code))
    while code and code not in chain:
        chain.append(code)
        code = above.get((r.spec.entity, code))
    return chain


def fetch_existing_rows(
    client: Any,
    records: list[Record],
    meta: Meta,
    in_sf: Slices,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Fetch visible fields and parent links for codes that already exist in SF."""
    by_entity: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        if r.code and in_sf.get(r.spec.entity, {}).get(r.code):
            by_entity[r.spec.entity].append(r)
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for entity, recs in by_entity.items():
        spec = _BY_ENTITY[entity]
        fields = meta.get(entity) or {}
        if not fields:
            continue
        link_map: dict[str, str] = {}
        for p in spec.parents:
            fname = _resolve_field(p.field, fields)
            if fname.lower() in fields and _is_nav_link(p, fname, fields):
                link_map[fname] = _DATES[p.entity][0]
        select_set: set[str] = set()
        if spec.composite:
            select_set.update([spec.parent_key_field, spec.sub_key_field])
        else:
            select_set.add(spec.code_field)
        if spec.dated:
            select_set.add(spec.start)
        if spec.status and spec.status.lower() in fields:
            select_set.add(fields[spec.status.lower()]["field"])
        for r in recs:
            for col in r.values:
                if col.lower() in _NOT_SENT:
                    continue
                fname = _api_field(spec, col, fields)
                fmeta = fields.get(fname.lower()) if fname else None
                if fmeta and fmeta.get("visible") and fmeta.get("kind") == "property":
                    select_set.add(fmeta["field"])
        for p in spec.parents:
            fname = _resolve_field(p.field, fields)
            fmeta = fields.get(fname.lower())
            if fmeta and fmeta.get("visible") and fmeta.get("kind") == "property":
                select_set.add(fmeta["field"])
        select_list = sorted(select_set)
        for lname, lcode in link_map.items():
            select_list.append(f"{lname}/{lcode}")
        expand = list(link_map) or None
        if spec.composite:
            parent_codes = sorted({r.code.partition("|")[0] for r in recs if "|" in r.code})
            wanted_keys = {r.code for r in recs}
            for i in range(0, len(parent_codes), CHUNK):
                values = ",".join(f"'{odata_escape(c)}'" for c in parent_codes[i : i + CHUNK])
                rows = client.get(
                    entity,
                    select=select_list,
                    expand=expand,
                    filter_expr=f"{spec.parent_key_field} in {values}",
                    params=dict(ALL_DATES) if spec.dated else None,
                )
                for row in rows:
                    key = f"{_text(row.get(spec.parent_key_field))}|{_text(row.get(spec.sub_key_field))}"
                    if key in wanted_keys:
                        day = _sf_day(row.get(spec.start), "1900-01-01") if spec.dated else ""
                        out[(entity, key, day)] = row
        else:
            codes = sorted({r.code for r in recs})
            for i in range(0, len(codes), CHUNK):
                values = ",".join(f"'{odata_escape(c)}'" for c in codes[i : i + CHUNK])
                rows = client.get(
                    entity,
                    select=select_list,
                    expand=expand,
                    filter_expr=f"{spec.code_field} in {values}",
                    params=dict(ALL_DATES) if spec.dated else None,
                )
                for row in rows:
                    code = _text(row.get(spec.code_field))
                    day = _sf_day(row.get(spec.start), "1900-01-01") if spec.dated else ""
                    out[(entity, code, day)] = row
    return out


def _diff_against_existing(
    r: Record, existing: dict[str, Any], fields: dict[str, dict[str, Any]], in_sf: Slices
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Build a minimal upsert payload containing only changed fields; union multi-parent links."""
    skip_fields = {"__metadata", r.spec.code_field}
    if r.spec.dated:
        skip_fields.add(r.spec.start)
    if r.spec.composite:
        skip_fields.update([r.spec.parent_key_field, r.spec.sub_key_field])
    link_map: dict[str, Parent] = {}
    for p in r.spec.parents:
        fname = _resolve_field(p.field, fields)
        if _is_nav_link(p, fname, fields):
            link_map[fname] = p

    update_payload: dict[str, Any] = {"__metadata": r.payload["__metadata"]}
    if r.spec.composite:
        parent_val, _, sub_val = r.code.partition("|")
        update_payload[r.spec.parent_key_field] = parent_val
        update_payload[r.spec.sub_key_field] = sub_val
    else:
        update_payload[r.spec.code_field] = r.code
    if r.spec.dated:
        update_payload[r.spec.start] = r.payload[r.spec.start]

    changes: list[dict[str, str]] = []
    for name, value in r.payload.items():
        if name in skip_fields:
            continue
        if name in link_map:
            parent = link_map[name]
            code_field = _DATES[parent.entity][0]
            want = _sent_links(value, code_field)
            held = _codes_of(existing.get(name), code_field)
            if want <= held:
                continue  # all incoming parents already linked; preserve existing ones
            merged = sorted(want | held)
            links: list[dict[str, Any]] = []
            for code in merged:
                slices = in_sf.get(parent.entity, {}).get(code, [])
                pstart = next((s for s, e, act in slices if act and s <= r.start <= e), r.start)
                links.append({"__metadata": {"uri": _uri(parent.entity, code, pstart)}})
            update_payload[name] = links[0] if len(links) == 1 else links
            if held - want:
                r.notes.append(
                    f"Preserved existing {name} link(s): {'|'.join(sorted(held - want))}."
                )
            changes.append(
                {"field": name, "before": "|".join(sorted(held)), "after": "|".join(merged)}
            )
            continue
        fmeta = fields.get(name.lower())
        if fmeta and not fmeta.get("visible"):
            continue
        if not _same_value(value, existing.get(name)):
            update_payload[name] = value
            changes.append(
                {"field": name, "before": _text(existing.get(name)), "after": _text(value)}
            )
    return update_payload, changes


def plan_push(
    records: list[Record],
    in_sf: Slices,
    meta: Meta,
    *,
    allow_updates: bool = False,
    existing_rows: dict[tuple[str, str, str], dict[str, Any]] | None = None,
    picklists: PicklistMap | None = None,
) -> list[Record]:
    """Give every record its status, problems and payload. Returns them in load order."""
    rank = {s.entity: i for i, s in enumerate(ORDER)}
    above = _above(records, in_sf)
    chains = {(r.spec.entity, r.code): _chain(r, above) for r in records}

    def load_order(r: Record) -> tuple[int, int, str, str]:
        return rank[r.spec.entity], len(chains[r.spec.entity, r.code]), r.code, r.start

    ordered = sorted(records, key=load_order)
    seen = Counter(
        (r.spec.entity, r.code, r.start if allow_updates and r.spec.dated else "") for r in records
    )
    planned: dict[tuple[str, str], str] = {}
    for r in ordered:
        # Start afresh: a record can be planned again
        r.status, r.action, r.changes, r.problems, r.notes, r.payload = (
            "",
            "",
            [],
            list(r.held),
            [],
            {},
        )
        key = (r.spec.entity, r.code)
        dup_key = (r.spec.entity, r.code, r.start if allow_updates and r.spec.dated else "")
        if not r.code:
            r.problems.append("The code is blank.")
        elif in_sf.get(r.spec.entity, {}).get(r.code):
            if not allow_updates:
                r.status, r.problems = EXISTS, []
                if not any(active for _s, _e, active in in_sf[r.spec.entity][r.code]):
                    r.notes.append("Every record of this code in SF is inactive.")
                continue
            same_date = (not r.spec.dated) or any(
                s == r.start for s, _e, _a in in_sf[r.spec.entity][r.code]
            )
            if r.values.get("[OPERATOR]"):
                r.problems.append("The row has an operator (Delimit, Clear or Delete).")
            elif seen[dup_key] > 1:
                r.problems.append("The code is in the files more than once: keep one record.")
            else:
                _build(r, in_sf, planned, meta, picklists=picklists)
                if not r.problems:
                    if same_date:
                        existing = (existing_rows or {}).get(
                            (r.spec.entity, r.code, r.start if r.spec.dated else "")
                        )
                        if existing is None:
                            r.status, r.payload = EXISTS, {}
                            r.notes.append(
                                "Existing SF record could not be loaded for diff; left alone."
                            )
                            continue
                        update_payload, changes = _diff_against_existing(
                            r, existing, meta.get(r.spec.entity) or {}, in_sf
                        )
                        if not changes:
                            r.status, r.payload = EXISTS, {}
                            r.notes.append("Already matches SF.")
                            continue
                        r.status, r.action, r.changes, r.payload = (
                            UPDATE,
                            "update",
                            changes,
                            update_payload,
                        )
                        continue
                    r.status = NEW_SLICE
                    r.action = "new_slice"
                    r.changes = [
                        {"field": r.spec.start, "before": "(new dated slice)", "after": r.start}
                    ]
                    planned[key] = r.start
                    continue
        elif r.values.get("[OPERATOR]"):
            r.problems.append("The row has an operator (Delimit, Clear or Delete).")
        elif seen[dup_key] > 1:
            r.problems.append("The code is in the files more than once: keep one record.")
        elif len(chains[key]) > 1 and r.code in chains[key]:
            r.problems.append(f"Its parents lead back to itself: {', '.join(chains[key])}.")
        else:
            _build(r, in_sf, planned, meta, picklists=picklists)
        r.status = BLOCKED if r.problems else CREATE
        if r.status == CREATE:
            r.action = "create"
            planned[key] = r.start
        else:
            r.payload = {}
    return ordered


def plan(
    records: list[Record],
    client: Any,
    meta: Meta,
    *,
    allow_updates: bool = False,
    picklists: PicklistMap | None = None,
) -> list[Record]:
    """Look every code and parent up in SF and say what a send would do. Reads only."""
    in_sf = fetch_slices(client, wanted_codes(records))
    existing_rows = fetch_existing_rows(client, records, meta, in_sf) if allow_updates else None
    return plan_push(
        records,
        in_sf,
        meta,
        allow_updates=allow_updates,
        existing_rows=existing_rows,
        picklists=picklists,
    )


def _codes_of(value: Any, code_field: str = "externalCode") -> set[str]:
    """Codes of an expanded link, whether SF gives one record or a list."""
    rows = value.get("results", [value]) if isinstance(value, dict) else value or []
    return {_text(r.get(code_field)) for r in rows if r.get(code_field)}


def _sent_links(value: Any, code_field: str = "externalCode") -> set[str]:
    links = value if isinstance(value, list) else [value]
    out: set[str] = set()
    marker = f"{code_field}='"
    for link in links:
        uri = link["__metadata"]["uri"]
        if marker in uri:
            raw = uri.split(marker, 1)[1].split("'", 1)[0]
            out.add(raw.replace("''", "'"))
        elif "('" in uri:
            raw = uri.split("('", 1)[1].split("'", 1)[0]
            out.add(raw.replace("''", "'"))
    return out


def _same_value(sent: Any, got: Any) -> bool:
    s = _text(sent)
    g = _text(got)
    if s == g:
        return True
    if s.lower() in {"true", "false"} and g.lower() in {"true", "false"}:
        return s.lower() == g.lower()
    if re.fullmatch(r"0\d+", s) or re.fullmatch(r"0\d+", g):
        return False
    try:
        return Decimal(s) == Decimal(g)
    except (InvalidOperation, ValueError):
        return False


def read_back(
    client: Any,
    spec: Spec,
    payload: dict[str, Any],
    start: str,
    meta: Meta,
    *,
    allow_multiple_slices: bool = False,
) -> tuple[bool, list[str], list[str]]:
    """(found, differences, fields SF does not show) of a record that was sent."""
    fields = meta[spec.entity]
    link_map: dict[str, str] = {}
    for p in spec.parents:
        field_name = _resolve_field(p.field, fields)
        if field_name in payload and _is_nav_link(p, field_name, fields):
            link_map[field_name] = _DATES[p.entity][0]
    links = list(link_map)
    sent = [n for n in payload if n not in {"__metadata", spec.start, *links}]
    shown = [n for n in sent if fields[n.lower()]["visible"]]
    if spec.composite:
        parent_val = payload[spec.parent_key_field]
        sub_val = payload[spec.sub_key_field]
        filter_expr = (
            f"{spec.parent_key_field} eq '{odata_escape(parent_val)}' "
            f"and {spec.sub_key_field} eq '{odata_escape(sub_val)}'"
        )
        key_select = [spec.start]
    else:
        filter_expr = f"{spec.code_field} eq '{odata_escape(payload[spec.code_field])}'"
        key_select = [spec.start] if spec.dated else [spec.code_field]
    rows = client.get(
        spec.entity,
        select=[
            *key_select,
            *shown,
            *[f"{name}/{code_field}" for name, code_field in link_map.items()],
        ],
        expand=links or None,
        filter_expr=filter_expr,
        params=dict(ALL_DATES) if spec.dated else None,
    )
    if not rows:
        return False, ["Not found in SF after the send."], []
    differences = []
    if allow_multiple_slices and spec.dated:
        matched = [row for row in rows if _sf_day(row.get(spec.start), "") == start]
        if not matched:
            return False, [f"No slice starting on {start} found in SF after the send."], []
        got = matched[0]
    else:
        if len(rows) > 1:
            differences.append(f"SF holds {len(rows)} dated records, expected one.")
        got = rows[0]
    if spec.dated and (have := _sf_day(got.get(spec.start), "")) != start:
        differences.append(f"{spec.start}: sent {start}, SF has {have or 'blank'}.")
    for name in shown:
        value = _text(got.get(name))
        if not _same_value(payload[name], value):
            differences.append(f"{name}: sent {payload[name]}, SF has {value or 'blank'}.")
    for name, code_field in link_map.items():
        want = _sent_links(payload[name], code_field)
        held = _codes_of(got.get(name), code_field)
        if want != held:
            differences.append(
                f"{name}: sent {'|'.join(sorted(want))}, SF has {'|'.join(sorted(held)) or 'blank'}."
            )
    return True, differences, [n for n in sent if n not in shown]


# --- journal ------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _save(path: Path, journal: dict[str, Any]) -> None:
    """Replace the journal in one step, so a crash never leaves half a file."""
    journal["updated"] = _now().isoformat()
    part = path.with_suffix(".part")
    with part.open("w", encoding="utf-8") as fh:
        json.dump(journal, fh, indent=1, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    part.chmod(0o600)
    part.replace(path)


def _is_open(journal: dict[str, Any]) -> bool:
    return not journal["finished"] or any(
        r["state"] in {SENDING, UNCERTAIN} for r in journal["results"]
    )


def open_journals(folder: Path, company_id: str) -> list[tuple[Path, dict[str, Any]]]:
    """Sends to this instance that were cut off, or that left a record without an answer."""
    out = []
    for path in sorted(folder.glob(f"{JOURNAL_PREFIX}*.json")):
        try:
            journal = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"{path.name} cannot be read. Check it before another send.") from exc
        if not isinstance(journal, dict) or journal.get("schema") != JOURNAL_SCHEMA:
            continue  # written by an older version, which kept no states
        if journal["instance"] == company_id and _is_open(journal):
            out.append((path, journal))
    return out


def settle(client: Any, folder: Path, company_id: str, meta: Meta) -> list[dict[str, Any]]:
    """Read SF to find out what became of cut-off sends, and close their journals. Sends nothing.

    Returns the records that were settled. Raises when a send may still be running, or when SF
    cannot be read: what is not known stays open.
    """
    settled: list[dict[str, Any]] = []
    for path, journal in open_journals(folder, company_id):
        if _now() - datetime.fromisoformat(journal["updated"]) < SETTLE_AFTER:
            raise ValueError(
                f"A send to {company_id} is still running or ended without an answer less than "
                f"{SETTLE_AFTER.seconds // 60} minutes ago ({path.name}). Try again later."
            )
        for result, payload in zip(journal["results"], journal["payloads"], strict=False):
            if result["state"] not in {SENDING, UNCERTAIN}:
                continue
            found, differences, hidden = read_back(
                client, _BY_ENTITY[result["entity"]], payload, result["start"], meta
            )
            result.update(
                state=_state_in_sf(differences) if found else ABSENT,
                found_in_sf=found,
                differences=differences,
                not_shown_by_sf=hidden,
            )
            settled.append(result)
        journal["finished"] = True
        _save(path, journal)
    return settled


# --- send ---------------------------------------------------------------------------------


def check_allowed(company_id: str, confirm: str, chosen: Collection[str], *where: str) -> None:
    """Raise unless records are named, and the instance is not production and confirmed.

    ``send_approved`` checks this itself; a tool can call it before it reads anything.
    """
    if not chosen:
        raise ValueError("Nothing was sent: name each code to create.")
    if is_production_tenant(company_id, *where):
        raise ValueError("Nothing was sent: this does not write to a production instance.")
    if not company_id or confirm.strip() != company_id:
        raise ValueError(
            f"Nothing was sent: confirm the instance by its company ID '{company_id}'."
        )


def _state_in_sf(differences: list[str], success_state: str = CREATED) -> str:
    return DIFFERENT if differences else success_state


def _post_batch(client: Any, payloads: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(answer, message) for each payload in a batch upsert."""
    try:
        status_code, body = client.post(ENDPOINT, payloads)
    except AmbiguousWriteError as exc:
        return [("UNCONFIRMED", str(exc))] * len(payloads)
    except SFClientError as exc:
        refused = exc.status_code is not None and 400 <= exc.status_code < 500
        text = f"{exc} {exc.body}".strip() if exc.body and exc.body not in str(exc) else str(exc)
        status = "ERROR" if refused and exc.status_code != 408 else "UNCONFIRMED"
        return [(status, text)] * len(payloads)
    except Exception as exc:
        return [("UNCONFIRMED", str(exc) or type(exc).__name__)] * len(payloads)
    return parse_upsert_response(status_code, body, len(payloads))


def _post(client: Any, payload: dict[str, Any]) -> tuple[str, str]:
    """(answer, message) of one request. ``UNCONFIRMED`` when SF may have saved it or not."""
    return _post_batch(client, [payload])[0]


def _verify_sent_one(
    client: Any, r: Record, meta: Meta, answer: str, message: str
) -> dict[str, Any]:
    refused = answer in {"ERROR", "NOT_SAVED"}
    is_update = r.status in {UPDATE, NEW_SLICE}
    success_state = UPDATED if is_update else CREATED
    found, differences, hidden = False, ["Could not be read back."], list[str]()
    for wait in READ_BACK_WAITS:
        time.sleep(wait)
        try:
            found, differences, hidden = read_back(
                client, r.spec, r.payload, r.start, meta, allow_multiple_slices=is_update
            )
        except Exception as exc:
            found, differences = False, [f"Could not be read back: {exc}"]
        if found or refused:
            break
    state = REFUSED if refused else UNCERTAIN
    if found:
        state = _state_in_sf(differences, success_state=success_state)
    return {
        "state": state,
        "sf_answer": answer,
        "sf_error": message,
        "found_in_sf": found,
        "differences": differences,
        "not_shown_by_sf": hidden,
        "ok": state == success_state and answer in {"OK", "WARNING"},
    }


def _send_one(client: Any, r: Record, meta: Meta) -> dict[str, Any]:
    """Post one record and read it back, also when the answer to the post was an error."""
    answer, message = _post(client, r.payload)
    return _verify_sent_one(client, r, meta, answer, message)


def _in_sf_now(client: Any, r: Record) -> str:
    """Why the record must not be sent after all, blank when SF still lacks the code."""
    if r.status in {UPDATE, NEW_SLICE}:
        return ""
    try:
        held = fetch_slices(client, {r.spec.entity: {r.code}})[r.spec.entity]
    except Exception as exc:
        return f"Not sent: SF could not be read just before. {exc}"
    return "Not sent: the code came into SF during this run." if held else ""


def _approved_plan(
    records: list[Record],
    client: Any,
    meta: Meta,
    approved: dict[str, str],
    *,
    allow_updates: bool = False,
    picklists: PicklistMap | None = None,
) -> tuple[list[Record], Slices]:
    """The approved records, planned again. Raises when one differs from what was approved."""
    chosen = [r for r in records if r.key in approved]
    in_sf = fetch_slices(client, wanted_codes(chosen))
    existing_rows = fetch_existing_rows(client, chosen, meta, in_sf) if allow_updates else None
    planned = plan_push(
        chosen,
        in_sf,
        meta,
        allow_updates=allow_updates,
        existing_rows=existing_rows,
        picklists=picklists,
    )
    allowed_statuses = {CREATE, UPDATE, NEW_SLICE} if allow_updates else {CREATE}
    stopped = [
        f"{r.code}: {r.status}. {' '.join(r.problems)}".strip()
        for r in planned
        if r.status not in allowed_statuses
    ]
    if stopped:
        raise ValueError("Nothing was sent. " + " ".join(stopped))
    if approved != {r.key: r.fingerprint for r in planned}:
        raise ValueError(
            "Nothing was sent: the files or SF changed since the preview. "
            "Preview again and choose the records again."
        )
    return planned, in_sf


def send_approved(
    records: list[Record],
    *,
    client: Any,
    meta: Meta,
    company_id: str,
    confirm_instance: str,
    approved: dict[str, str],
    folder: Path,
    where: tuple[str, ...] = (),
    progress: Callable[[str], None] | None = None,
    allow_updates: bool = False,
    picklists: PicklistMap | None = None,
    continue_on_error: bool = False,
    batch_size: int = 1,
) -> dict[str, Any]:
    """Create (or update when ``allow_updates=True``) approved records in SF, parents first.

    ``approved`` is what the person saw and chose: record key -> fingerprint, both from ``plan``.
    ``where`` is what else tells the instance (label, base URL), for the production check.
    ``folder`` holds the journals: use the same one for every send of a tool, because a send that
    was cut off is found there and settled before anything new goes out.
    """
    check_allowed(company_id, confirm_instance, approved, *where)
    batch_limit = max(1, min(int(batch_size or 1), 50))
    folder.mkdir(parents=True, exist_ok=True)
    settle(client, folder, company_id, meta)
    planned, in_sf = _approved_plan(
        records, client, meta, approved, allow_updates=allow_updates, picklists=picklists
    )
    path = folder / f"{JOURNAL_PREFIX}{datetime.now():%Y%m%d_%H%M%S_%f}.json"
    results: list[dict[str, Any]] = []
    journal: dict[str, Any] = {
        "schema": JOURNAL_SCHEMA,
        "instance": company_id,
        "started": _now().isoformat(),
        "finished": False,
        "before": in_sf,
        "results": results,
        "payloads": [r.payload for r in planned],
    }
    _save(path, journal)
    failed_entities: set[tuple[str, str]] = set()
    aborted = False
    idx = 0
    while idx < len(planned):
        r = planned[idx]
        if continue_on_error:
            bad_parent = next(
                (
                    (p.entity, code)
                    for p in r.spec.parents
                    for code in r.parents(p)
                    if (p.entity, code) in failed_entities
                ),
                None,
            )
            if bad_parent is not None:
                p_ent, p_code = bad_parent
                if progress:
                    progress(f"Skipping {r.spec.label} {r.code} (parent {p_code} failed)")
                results.append(
                    {
                        "object": r.spec.label,
                        "entity": r.spec.entity,
                        "code": r.code,
                        "name": r.name,
                        "start": r.start,
                        "state": NOT_SENT,
                        "ok": False,
                        "sf_answer": "",
                        "sf_error": f"Skipped: parent {_LABELS.get(p_ent, p_ent)} {p_code} failed.",
                        "found_in_sf": False,
                        "differences": [],
                        "not_shown_by_sf": [],
                    }
                )
                failed_entities.add((r.spec.entity, r.code))
                _save(path, journal)
                idx += 1
                continue

        # Chunk consecutive leaf CREATE records when batch_size > 1
        if batch_limit > 1 and r.status == CREATE and r.spec.entity in _LEAF_ENTITIES:
            chunk: list[Record] = [r]
            chunk_codes = {r.code}
            j = idx + 1
            while j < len(planned) and len(chunk) < batch_limit:
                cand = planned[j]
                if cand.status != CREATE or cand.spec.entity != r.spec.entity:
                    break
                if any(
                    p.entity == cand.spec.entity and code in chunk_codes
                    for p in cand.spec.parents
                    for code in cand.parents(p)
                ):
                    break
                if continue_on_error and any(
                    (p.entity, code) in failed_entities
                    for p in cand.spec.parents
                    for code in cand.parents(p)
                ):
                    break
                chunk.append(cand)
                chunk_codes.add(cand.code)
                j += 1
            if len(chunk) > 1:
                eligible: list[tuple[Record, dict[str, Any]]] = []
                for item in chunk:
                    if progress:
                        progress(f"Creating {item.spec.label} {item.code} in {company_id}")
                    res_row: dict[str, Any] = {
                        "object": item.spec.label,
                        "entity": item.spec.entity,
                        "code": item.code,
                        "name": item.name,
                        "start": item.start,
                        "state": SENDING,
                        "ok": False,
                    }
                    results.append(res_row)
                    if problem := _in_sf_now(client, item):
                        res_row.update(
                            state=NOT_SENT,
                            sf_answer="",
                            sf_error=problem,
                            found_in_sf=False,
                            differences=[],
                            not_shown_by_sf=[],
                        )
                        failed_entities.add((item.spec.entity, item.code))
                    else:
                        eligible.append((item, res_row))
                _save(path, journal)
                if eligible:
                    answers = _post_batch(client, [item.payload for item, _ in eligible])
                    for (item, res_row), (ans, msg) in zip(eligible, answers, strict=True):
                        res_row.update(_verify_sent_one(client, item, meta, ans, msg))
                        _save(path, journal)
                        if not res_row["ok"]:
                            failed_entities.add((item.spec.entity, item.code))
                            if res_row["state"] == UNCERTAIN or not continue_on_error:
                                aborted = True
                idx = j
                if aborted:
                    break
                continue

        if progress:
            verb = (
                "Updating"
                if r.status == UPDATE
                else "Adding slice"
                if r.status == NEW_SLICE
                else "Creating"
            )
            progress(f"{verb} {r.spec.label} {r.code} in {company_id}")
        result: dict[str, Any] = {
            "object": r.spec.label,
            "entity": r.spec.entity,
            "code": r.code,
            "name": r.name,
            "start": r.start,
            "state": SENDING,
            "ok": False,
        }
        results.append(result)
        if problem := _in_sf_now(client, r):
            result.update(
                state=NOT_SENT,
                sf_answer="",
                sf_error=problem,
                found_in_sf=False,
                differences=[],
                not_shown_by_sf=[],
            )
            failed_entities.add((r.spec.entity, r.code))
        else:
            _save(path, journal)  # before the request: a crash from here on leaves a trace
            result.update(_send_one(client, r, meta))
            if not result["ok"]:
                failed_entities.add((r.spec.entity, r.code))
        _save(path, journal)
        idx += 1
        if not result["ok"] and (result["state"] == UNCERTAIN or not continue_on_error):
            break

    sent = [res for res in results if res["state"] != NOT_SENT]
    not_sent_records = [
        r for i, r in enumerate(planned) if i >= len(results) or results[i]["state"] == NOT_SENT
    ]
    incomplete_keys = [
        r.key for i, r in enumerate(planned) if i >= len(results) or not results[i]["ok"]
    ]
    summary = {
        "ok": len(sent) == len(planned) and all(res["ok"] for res in results),
        "instance": company_id,
        "sent": len(sent),
        "not_sent": [r.code for r in not_sent_records],
        "not_sent_keys": incomplete_keys,
        "results": results,
        "report": str(path),
    }
    journal.update(summary, finished=True)
    _save(path, journal)
    return summary


# --- remove / rollback --------------------------------------------------------------------


@dataclass(frozen=True)
class RemoveTarget:
    """One foundation record (or dated slice) considered for removal from SF."""

    spec: Spec
    code: str
    start: str = ""
    name: str = ""

    @property
    def key(self) -> str:
        return (
            f"{self.spec.label}|{self.code}|{self.start}"
            if self.spec.dated
            else f"{self.spec.label}|{self.code}"
        )

    @property
    def fingerprint(self) -> str:
        raw = json.dumps([self.spec.entity, self.code, self.start, self.name], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_active_row(row: dict[str, Any], status_field: str) -> bool:
    if not status_field:
        return True
    raw = _text(
        row.get(status_field)
        or row.get("effectiveStatus")
        or row.get("status")
        or row.get("mdfSystemStatus")
    ).upper()
    return raw not in {"I", "INACTIVE", "D", "DELETED"}


def _slice_present(target: RemoveTarget, in_sf: Slices) -> bool:
    slices = in_sf.get(target.spec.entity, {}).get(target.code, [])
    if not slices:
        return False
    if not target.spec.dated:
        return True
    return any(start == target.start for start, _end, _active in slices)


def _reverse_order_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort removal items in reverse load order, with same-entity children before parents."""
    rank = {spec.entity: idx for idx, spec in enumerate(reversed(ORDER))}
    by_key = {item["key"]: item for item in items}
    ordered: list[dict[str, Any]] = []
    state: dict[str, int] = {}  # 0=unseen, 1=visiting, 2=done

    def visit(item: dict[str, Any]) -> None:
        key = item["key"]
        if state.get(key) == 2:
            return
        if state.get(key) == 1:
            msg = "Cannot order removal: records reference each other in a cycle."
            if msg not in item["problems"]:
                item["problems"].append(msg)
            item["status"] = BLOCKED
            return
        state[key] = 1
        for dep_key in item["needs"]:
            dep = by_key.get(dep_key)
            if dep is not None and dep["entity"] == item["entity"]:
                visit(dep)
        state[key] = 2
        ordered.append(item)

    for item in sorted(items, key=lambda it: (rank.get(it["entity"], 99), it["code"], it["start"])):
        visit(item)
    return ordered


def _is_not_supported_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    return status in {400, 403, 404} or any(code in str(exc) for code in ("400", "403", "404"))


def plan_remove(targets: Sequence[RemoveTarget], client: Any, meta: Meta) -> list[dict[str, Any]]:
    """Read SF and report which target records can safely be removed (children before parents)."""
    dedup: dict[str, RemoveTarget] = {}
    for target in targets:
        dedup.setdefault(target.key, target)
    unique_targets = list(dedup.values())
    if not unique_targets:
        return []

    codes_by_entity: dict[str, set[str]] = defaultdict(set)
    target_by_ec: dict[tuple[str, str], RemoveTarget] = {}
    for target in unique_targets:
        codes_by_entity[target.spec.entity].add(target.code)
        target_by_ec[(target.spec.entity, target.code)] = target

    in_sf = fetch_slices(client, codes_by_entity)
    pos_meta = meta.get("Position") or {}
    planned: list[dict[str, Any]] = []

    for target in unique_targets:
        problems: list[str] = []
        notes: list[str] = []
        needs: set[str] = set()

        if not _slice_present(target, in_sf):
            planned.append(
                {
                    "key": target.key,
                    "entity": target.spec.entity,
                    "object": target.spec.label,
                    "code": target.code,
                    "name": target.name,
                    "start": target.start,
                    "status": ABSENT,
                    "needs": [],
                    "problems": [],
                    "notes": ["Already absent from SF."],
                    "fingerprint": target.fingerprint,
                }
            )
            continue

        # Check active child references in SF across every foundation entity in ORDER
        target_code_field = _DATES[target.spec.entity][0]
        for child_spec in ORDER:
            child_meta = meta.get(child_spec.entity, {})
            for parent in child_spec.parents:
                if parent.entity != target.spec.entity:
                    continue
                parent_field = _resolve_field(parent.field, child_meta)
                is_link = _is_nav_link(parent, parent_field, child_meta)
                filt = (
                    f"{parent_field}/{target_code_field} eq '{odata_escape(target.code)}'"
                    if is_link
                    else f"{parent_field} eq '{odata_escape(target.code)}'"
                )
                select_fields = (
                    [child_spec.parent_key_field, child_spec.sub_key_field]
                    if child_spec.composite
                    else [child_spec.code_field]
                )
                if child_spec.status:
                    select_fields.append(child_spec.status)
                query: dict[str, Any] = {
                    "filter_expr": filt,
                    "select": select_fields,
                }
                if child_spec.dated:
                    query["params"] = ALL_DATES
                try:
                    rows = client.get(child_spec.entity, **query)
                except Exception as exc:
                    if _is_not_supported_error(exc):
                        notes.append(f"Could not check {child_spec.label} references ({exc}).")
                        continue
                    raise
                blocking: list[str] = []
                seen_children: set[str] = set()
                for row in rows:
                    child_code = (
                        f"{_text(row.get(child_spec.parent_key_field))}|{_text(row.get(child_spec.sub_key_field))}"
                        if child_spec.composite
                        else _text(row.get(child_spec.code_field))
                    )
                    if not child_code or child_code == "|" or child_code in seen_children:
                        continue
                    if child_spec.entity == target.spec.entity and child_code == target.code:
                        continue
                    if not _is_active_row(row, child_spec.status):
                        continue
                    seen_children.add(child_code)
                    child_target = target_by_ec.get((child_spec.entity, child_code))
                    if child_target is not None:
                        needs.add(child_target.key)
                    else:
                        blocking.append(child_code)
                if blocking:
                    shown = ", ".join(sorted(blocking)[:5])
                    more = f" (+{len(blocking) - 5} more)" if len(blocking) > 5 else ""
                    problems.append(
                        f"Still referenced by active {child_spec.label}: {shown}{more}."
                    )

        # Check active Position references when Position metadata is present
        pos_field = next(
            (
                pos_meta[cand.lower()]["field"]
                for cand in _POSITION_FIELDS.get(target.spec.entity, ())
                if cand.lower() in pos_meta
            ),
            "",
        )
        if pos_field:
            try:
                pos_rows = client.get(
                    "Position",
                    filter_expr=f"{pos_field} eq '{odata_escape(target.code)}'",
                    select=["code", "effectiveStatus"],
                    params=ALL_DATES,
                )
            except Exception as exc:
                if _is_not_supported_error(exc):
                    notes.append(f"Could not check Position references ({exc}).")
                else:
                    raise
            else:
                pos_codes = sorted(
                    {
                        _text(row.get("code"))
                        for row in pos_rows
                        if _text(row.get("code")) and _is_active_row(row, "effectiveStatus")
                    }
                )
                if pos_codes:
                    shown = ", ".join(pos_codes[:5])
                    more = f" (+{len(pos_codes) - 5} more)" if len(pos_codes) > 5 else ""
                    problems.append(
                        f"Still used by active Position(s) in SF ({shown}{more}). "
                        "Remove or reassign those positions first."
                    )

        planned.append(
            {
                "key": target.key,
                "entity": target.spec.entity,
                "object": target.spec.label,
                "code": target.code,
                "name": target.name,
                "start": target.start,
                "status": BLOCKED if problems else REMOVE,
                "needs": sorted(needs),
                "problems": problems,
                "notes": notes,
                "fingerprint": target.fingerprint,
            }
        )

    return _reverse_order_items(planned)


def _delete_one(client: Any, item: dict[str, Any]) -> dict[str, Any]:
    """Delete one approved record by composite key and read SF back to confirm it is gone."""
    spec = _BY_ENTITY[item["entity"]]
    entity_uri = _uri(item["entity"], item["code"], item["start"], url_encode=True)
    try:
        if hasattr(client, "delete_uri"):
            status_code, err = client.delete_uri(entity_uri)
        elif not spec.dated:
            status_code = client.delete(item["entity"], item["code"])
            err = "" if status_code < 400 else f"HTTP {status_code}"
        else:
            raise SFClientError("Client does not support composite-key DELETE.")
    except AmbiguousWriteError as exc:
        return {
            "state": UNCERTAIN,
            "sf_error": str(exc),
            "found_in_sf": True,
            "differences": [],
            "not_shown_by_sf": [],
            "ok": False,
        }
    except SFClientError as exc:
        return {
            "state": REFUSED,
            "sf_error": str(exc),
            "found_in_sf": True,
            "differences": [],
            "not_shown_by_sf": [],
            "ok": False,
        }
    except Exception as exc:
        return {
            "state": UNCERTAIN,
            "sf_error": str(exc) or type(exc).__name__,
            "found_in_sf": True,
            "differences": [],
            "not_shown_by_sf": [],
            "ok": False,
        }

    if status_code >= 400:
        return {
            "state": REFUSED,
            "sf_error": err or f"HTTP {status_code}",
            "found_in_sf": True,
            "differences": [],
            "not_shown_by_sf": [],
            "ok": False,
        }

    target = RemoveTarget(spec, item["code"], item["start"], item["name"])
    still_present = True
    read_err = ""
    for wait in READ_BACK_WAITS:
        time.sleep(wait)
        try:
            current = fetch_slices(client, {item["entity"]: {item["code"]}})
            still_present = _slice_present(target, current)
            read_err = ""
        except Exception as exc:
            read_err = str(exc)
            still_present = True
        if not still_present:
            break

    if not still_present:
        return {
            "state": REMOVED,
            "sf_error": "",
            "found_in_sf": False,
            "differences": [],
            "not_shown_by_sf": [],
            "ok": True,
        }
    return {
        "state": UNCERTAIN,
        "sf_error": read_err or "SF accepted DELETE but the record is still readable.",
        "found_in_sf": True,
        "differences": [],
        "not_shown_by_sf": [],
        "ok": False,
    }


def remove_approved(
    targets: Sequence[RemoveTarget],
    *,
    client: Any,
    meta: Meta,
    company_id: str,
    confirm_instance: str,
    approved: dict[str, str],
    folder: Path,
    where: tuple[str, ...] = (),
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Delete approved foundation records in reverse dependency order and confirm each is gone."""
    check_allowed(company_id, confirm_instance, approved, *where)
    folder.mkdir(parents=True, exist_ok=True)
    fresh = plan_remove(targets, client, meta)
    by_key = {item["key"]: item for item in fresh}

    missing = [key for key in approved if key not in by_key]
    if missing:
        raise ValueError(
            "SF or the selection changed since preview. Preview again before removing."
        )
    for key, fp in approved.items():
        item = by_key[key]
        if item["status"] != REMOVE or item["fingerprint"] != fp:
            detail = " ".join(item["problems"]) or item["status"]
            raise ValueError(
                f"SF or the selection changed since preview ({item['code']}: {detail}). "
                "Preview again before removing."
            )
        unapproved_deps = [dep for dep in item["needs"] if dep not in approved]
        if unapproved_deps:
            raise ValueError(
                f"Cannot remove {item['code']} before its child record(s): {', '.join(unapproved_deps)}."
            )

    chosen = [item for item in fresh if item["key"] in approved]
    path = folder / f"{REMOVE_JOURNAL_PREFIX}{datetime.now():%Y%m%d_%H%M%S_%f}.json"
    results: list[dict[str, Any]] = []
    journal: dict[str, Any] = {
        "schema": REMOVE_JOURNAL_SCHEMA,
        "instance": company_id,
        "started": _now().isoformat(),
        "finished": False,
        "results": results,
    }
    _save(path, journal)
    for item in chosen:
        if progress:
            progress(f"Removing {item['object']} {item['code']} from {company_id}")
        result: dict[str, Any] = {
            "object": item["object"],
            "entity": item["entity"],
            "code": item["code"],
            "name": item["name"],
            "start": item["start"],
            "state": SENDING,
            "ok": False,
        }
        results.append(result)
        _save(path, journal)
        result.update(_delete_one(client, item))
        _save(path, journal)
        if not result["ok"]:
            break

    sent = [r for r in results if r["state"] != NOT_SENT]
    removed_count = sum(1 for r in results if r["state"] == REMOVED)
    summary = {
        "ok": len(sent) == len(chosen) and all(r["ok"] for r in results),
        "instance": company_id,
        "removed": removed_count,
        "sent": len(sent),
        "not_sent": [item["code"] for item in chosen[len(sent) :]],
        "results": results,
        "report": str(path),
    }
    journal.update(summary, finished=True)
    _save(path, journal)
    return summary
