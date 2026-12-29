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
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sapsf_shared.exceptions import AmbiguousWriteError, SFClientError
from sapsf_shared.upsert import is_production_tenant, parse_upsert_response
from sapsf_shared.utils import odata_escape, parse_sf_date

JOURNAL_SCHEMA = "sf-foundation-push/v1"
JOURNAL_PREFIX = "Foundation_Push_Result_"
ENDPOINT = "upsert?purgeType=incremental"
ALL_DATES = {"fromDate": "1900-01-01", "toDate": "9999-12-31"}
CHUNK = 50  # codes per request: short enough for the URL
READ_BACK_WAITS = (0, 2, 5)  # seconds before each try to read a sent record
# A cut-off send is settled only after this: SF may still be working on the last request
SETTLE_AFTER = timedelta(minutes=10)

CREATE, EXISTS, BLOCKED = "Would be created", "Already in SF, left alone", "Cannot be created"

# What became of one record of a send
SENDING, CREATED, DIFFERENT, REFUSED, UNCERTAIN, ABSENT, NOT_SENT = (
    "sending",
    "created",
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
    field: str
    link: bool  # a link to the parent's dated record; otherwise its code as text
    optional: bool = False  # blank at the top of a tree


@dataclass(frozen=True)
class Spec:
    label: str
    entity: str
    parents: tuple[Parent, ...]
    columns: dict[str, str]  # file column -> API field, without the language columns
    names: dict[str, str]  # language column prefix -> API field prefix
    start: str = "startDate"
    end: str = "endDate"
    status: str = "status"

    @property
    def dated(self) -> bool:
        return bool(self.start)


_FO = {
    "effectiveStartDate": "startDate",
    "externalCode": "externalCode",
    "effectiveStatus": "status",
}
_FO_NAMES = {"name": "name", "description": "description"}

# In load order: each object's parents come before it
ORDER: tuple[Spec, ...] = (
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
        ),
        {
            "start-date": "startDate",
            "externalCode": "externalCode",
            "status": "status",
            "name": "name",
            "description": "description",
            "timezone": "timezone",
            "geozone.externalCode": "geozoneFlx",
            "address.country": "addressCountry",
            "address.address1": "addressAddress1",
            "address.address2": "addressAddress2",
            "address.city": "addressCity",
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
_DATES = {
    "FOCompany": ("startDate", "endDate", "status"),
    **{s.entity: (s.start, s.end, s.status) for s in ORDER},
}
# Columns that steer a file import, and the end date, which SF sets itself
_NOT_SENT = frozenset({"[operator]", "end-date", "effectiveenddate"})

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
    payload: dict[str, Any] = field(default_factory=dict)
    held: list[str] = field(default_factory=list)  # why the tool itself will not create it

    @property
    def code(self) -> str:
        return self.values.get("externalCode", "")

    @property
    def start(self) -> str:
        """The start date as yyyy-mm-dd, or blank when it is not a date."""
        if not self.spec.dated:
            return "1900-01-01"
        column = next(c for c, f in self.spec.columns.items() if f == self.spec.start)
        parsed = parse_load_date(self.values.get(column, ""))
        return f"{parsed:%Y-%m-%d}" if parsed else ""

    @property
    def name(self) -> str:
        for column in (
            "name.defaultValue",
            "name.en_US",
            "name",
            "externalName.defaultValue",
            "externalName.en_US",
            "bankName",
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
        raw = self.values.get(parent.column, "")
        return list(dict.fromkeys(p.strip() for p in raw.split("|") if p.strip()))


def spec_for_columns(columns: list[str]) -> Spec | None:
    """The object a file holds, from its technical header."""
    have = set(columns)
    if "externalCode" not in have:
        return None
    if "bankName" in have:
        return _BY_ENTITY["Bank"]
    if {"start-date", "LegalEntity.externalCode"} <= have:
        return _BY_ENTITY["FOLocation"]
    if "legalEntity.externalCode" in have:
        return _BY_ENTITY["FOCostCenter"]
    for spec in ORDER[:4]:
        if spec.parents[0].column in have:
            return spec
    return None


def fetch_slices(client: Any, wanted: dict[str, set[str]]) -> Slices:
    """Every dated record of these codes. A read that fails raises: a gap is never assumed."""
    out: Slices = {}
    for entity, codes in wanted.items():
        start, end, status = _DATES[entity]
        found: dict[str, list[Slice]] = defaultdict(list)
        ordered = sorted(codes)
        for i in range(0, len(ordered), CHUNK):
            values = ",".join(f"'{odata_escape(c)}'" for c in ordered[i : i + CHUNK])
            for r in client.get(
                entity,
                select=["externalCode", *(n for n in (start, end, status) if n)],
                filter_expr=f"externalCode in {values}",
                params=dict(ALL_DATES),
            ):
                found[_text(r.get("externalCode"))].append(
                    (
                        _sf_day(r.get(start), "1900-01-01"),
                        _sf_day(r.get(end), "9999-12-31"),
                        _text(r.get(status)).upper() in {"A", "ACTIVE"},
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


def _uri(entity: str, code: str, start: str) -> str:
    key = code.replace("'", "''")
    if not _DATES[entity][0]:
        return f"{entity}('{key}')"
    return f"{entity}(externalCode='{key}',{_DATES[entity][0]}=datetime'{start}T00:00:00')"


def _parent_start(
    r: Record, entity: str, code: str, in_sf: Slices, planned: dict[tuple[str, str], str]
) -> str:
    """Start of the parent's record in force on this record's start; blank adds a problem."""
    slices = in_sf.get(entity, {}).get(code, [])
    label = "Legal entity" if entity == "FOCompany" else _BY_ENTITY[entity].label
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
        if parent.optional and not fields.get(parent.field.lower(), {}).get("upsertable"):
            r.problems.append(f"{parent.column} cannot be sent: SF has no such field to write.")
            continue
        if parent.entity == r.spec.entity and r.code in codes:
            r.problems.append(f"The record is its own parent in {parent.column}.")
            continue
        starts = [_parent_start(r, parent.entity, c, in_sf, planned) for c in codes]
        if parent.link:
            links = [
                {"__metadata": {"uri": _uri(parent.entity, c, s)}}
                for c, s in zip(codes, starts, strict=True)
                if s
            ]
            r.payload[parent.field] = links[0] if len(links) == 1 else links
            if len(links) > 1:
                r.notes.append(f"{len(links)} parents: check in SF that all of them arrive.")
        elif len(codes) > 1:
            r.problems.append(
                f"{parent.column} holds {len(codes)} codes and the API field takes "
                "one: load this record by file import."
            )
        else:
            r.payload[parent.field] = codes[0]


def _api_field(spec: Spec, column: str) -> str:
    """API field of a file column, blank when there is none."""
    if column in spec.columns:
        return spec.columns[column]
    prefix, _, language = column.partition(".")
    return f"{spec.names[prefix]}_{language}" if language and prefix in spec.names else ""


def unmapped_columns(spec: Spec, values: dict[str, str]) -> list[str]:
    """Filled columns this module does not send for the object, whatever the instance accepts.

    ``plan`` only notes them. A tool can put them in ``Record.held`` instead: a record created
    without them stays incomplete, because nothing here updates it later.
    """
    known = {p.column for p in spec.parents}
    return [
        c
        for c, v in values.items()
        if v and c not in known and c.lower() not in _NOT_SENT and not _api_field(spec, c)
    ]


def _add_values(r: Record, fields: dict[str, dict[str, Any]]) -> None:
    parent_columns = {p.column for p in r.spec.parents}
    no_field: list[str] = []
    for column, value in r.values.items():
        if not value or column in parent_columns or column.lower() in _NOT_SENT:
            continue  # a blank is never sent: it would clear the field
        name = _api_field(r.spec, column)
        meta = fields.get(name.lower())
        if not name or meta is None or not meta["upsertable"]:
            no_field.append(column)
            continue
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


def _build(r: Record, in_sf: Slices, planned: dict[tuple[str, str], str], meta: Meta) -> None:
    fields = meta.get(r.spec.entity)
    if not fields:
        r.problems.append(f"No field metadata for {r.spec.entity}: pull the SF metadata again.")
        return
    if not r.start:
        r.problems.append("The start date is blank or not a date.")
        return
    status_cols = [c for c, f in r.spec.columns.items() if f == r.spec.status]
    status_col = next((c for c in status_cols if r.values.get(c)), status_cols[0])
    if r.values.get(status_col, "").upper() not in {"A", "ACTIVE"}:
        r.problems.append("Only active records are created: the status is not A.")
    else:
        r.values[status_col] = "A"
    r.payload["__metadata"] = {"uri": _uri(r.spec.entity, r.code, r.start)}
    _add_values(r, fields)
    before = len(r.problems)
    _add_parents(r, in_sf, planned, fields)
    if len(r.problems) == before:
        _check_required(r, fields)
    if not r.name:
        r.problems.append("The name is blank.")
    elif r.name == r.code or r.name.endswith(r.code[-4:]):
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


def plan_push(records: list[Record], in_sf: Slices, meta: Meta) -> list[Record]:
    """Give every record its status, problems and payload. Returns them in load order."""
    rank = {s.entity: i for i, s in enumerate(ORDER)}
    above = _above(records, in_sf)
    chains = {(r.spec.entity, r.code): _chain(r, above) for r in records}

    def load_order(r: Record) -> tuple[int, int, str, str]:
        return rank[r.spec.entity], len(chains[r.spec.entity, r.code]), r.code, r.start

    ordered = sorted(records, key=load_order)
    seen = Counter((r.spec.entity, r.code) for r in records)
    planned: dict[tuple[str, str], str] = {}
    for r in ordered:
        # Start afresh: a record can be planned again
        r.status, r.problems, r.notes, r.payload = "", list(r.held), [], {}
        key = (r.spec.entity, r.code)
        if not r.code:
            r.problems.append("The code is blank.")
        elif in_sf.get(r.spec.entity, {}).get(r.code):
            r.status, r.problems = EXISTS, []
            if not any(active for _s, _e, active in in_sf[r.spec.entity][r.code]):
                r.notes.append("Every record of this code in SF is inactive.")
            continue
        elif r.values.get("[OPERATOR]"):
            r.problems.append("The row has an operator (Delimit, Clear or Delete).")
        elif seen[key] > 1:
            r.problems.append("The code is in the files more than once: keep one record.")
        elif len(chains[key]) > 1 and r.code in chains[key]:
            r.problems.append(f"Its parents lead back to itself: {', '.join(chains[key])}.")
        else:
            _build(r, in_sf, planned, meta)
        r.status = BLOCKED if r.problems else CREATE
        if r.status == CREATE:
            planned[key] = r.start
        else:
            r.payload = {}
    return ordered


def plan(records: list[Record], client: Any, meta: Meta) -> list[Record]:
    """Look every code and parent up in SF and say what a send would do. Reads only."""
    return plan_push(records, fetch_slices(client, wanted_codes(records)), meta)


def _codes_of(value: Any) -> set[str]:
    """Codes of an expanded link, whether SF gives one record or a list."""
    rows = value.get("results", [value]) if isinstance(value, dict) else value or []
    return {_text(r.get("externalCode")) for r in rows if r.get("externalCode")}


def _sent_links(value: Any) -> set[str]:
    links = value if isinstance(value, list) else [value]
    return {
        link["__metadata"]["uri"].split("externalCode='", 1)[1].split("',", 1)[0].replace("''", "'")
        for link in links
    }


def read_back(
    client: Any, spec: Spec, payload: dict[str, Any], start: str, meta: Meta
) -> tuple[bool, list[str], list[str]]:
    """(found, differences, fields SF does not show) of a record that was sent."""
    fields = meta[spec.entity]
    links = [p.field for p in spec.parents if p.link and p.field in payload]
    sent = [n for n in payload if n not in {"__metadata", spec.start, *links}]
    shown = [n for n in sent if fields[n.lower()]["visible"]]
    rows = client.get(
        spec.entity,
        select=[
            *([spec.start] if spec.dated else ["externalCode"]),
            *shown,
            *[f"{n}/externalCode" for n in links],
        ],
        expand=links or None,
        filter_expr=f"externalCode eq '{odata_escape(payload['externalCode'])}'",
        params=dict(ALL_DATES),
    )
    if not rows:
        return False, ["Not found in SF after the send."], []
    differences = []
    if len(rows) > 1:
        differences.append(f"SF holds {len(rows)} dated records, expected one.")
    got = rows[0]
    if spec.dated and (have := _sf_day(got.get(spec.start), "")) != start:
        differences.append(f"{spec.start}: sent {start}, SF has {have or 'blank'}.")
    for name in shown:
        value = _text(got.get(name))
        if value != payload[name]:
            differences.append(f"{name}: sent {payload[name]}, SF has {value or 'blank'}.")
    for name in links:
        want, held = _sent_links(payload[name]), _codes_of(got.get(name))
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


def _state_in_sf(differences: list[str]) -> str:
    return DIFFERENT if differences else CREATED


def _post(client: Any, payload: dict[str, Any]) -> tuple[str, str]:
    """(answer, message) of one request. ``UNCONFIRMED`` when SF may have saved it or not."""
    try:
        status_code, body = client.post(ENDPOINT, [payload])
    except AmbiguousWriteError as exc:
        return "UNCONFIRMED", str(exc)
    except SFClientError as exc:
        refused = exc.status_code is not None and 400 <= exc.status_code < 500
        text = f"{exc} {exc.body}".strip() if exc.body and exc.body not in str(exc) else str(exc)
        return ("ERROR" if refused and exc.status_code != 408 else "UNCONFIRMED"), text
    except Exception as exc:  # no answer at all: the read decides
        return "UNCONFIRMED", str(exc) or type(exc).__name__
    return parse_upsert_response(status_code, body, 1)[0]


def _send_one(client: Any, r: Record, meta: Meta) -> dict[str, Any]:
    """Post one record and read it back, also when the answer to the post was an error."""
    answer, message = _post(client, r.payload)
    refused = answer in {"ERROR", "NOT_SAVED"}
    found, differences, hidden = False, ["Could not be read back."], list[str]()
    for wait in READ_BACK_WAITS:
        time.sleep(wait)
        try:
            found, differences, hidden = read_back(client, r.spec, r.payload, r.start, meta)
        except Exception as exc:
            found, differences = False, [f"Could not be read back: {exc}"]
        if found or refused:
            break
    state = REFUSED if refused else UNCERTAIN
    if found:
        state = _state_in_sf(differences)
    return {
        "state": state,
        "sf_answer": answer,
        "sf_error": message,
        "found_in_sf": found,
        "differences": differences,
        "not_shown_by_sf": hidden,
        "ok": state == CREATED and answer in {"OK", "WARNING"},
    }


def _in_sf_now(client: Any, r: Record) -> str:
    """Why the record must not be sent after all, blank when SF still lacks the code."""
    try:
        held = fetch_slices(client, {r.spec.entity: {r.code}})[r.spec.entity]
    except Exception as exc:
        return f"Not sent: SF could not be read just before. {exc}"
    return "Not sent: the code came into SF during this run." if held else ""


def _approved_plan(
    records: list[Record], client: Any, meta: Meta, approved: dict[str, str]
) -> tuple[list[Record], Slices]:
    """The approved records, planned again. Raises when one differs from what was approved."""
    chosen = [r for r in records if r.key in approved]
    in_sf = fetch_slices(client, wanted_codes(chosen))
    planned = plan_push(chosen, in_sf, meta)
    stopped = [
        f"{r.code}: {r.status}. {' '.join(r.problems)}".strip()
        for r in planned
        if r.status != CREATE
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
) -> dict[str, Any]:
    """Create the approved records in SF, parents first, and read each one back.

    ``approved`` is what the person saw and chose: record key -> fingerprint, both from ``plan``.
    ``where`` is what else tells the instance (label, base URL), for the production check.
    ``folder`` holds the journals: use the same one for every send of a tool, because a send that
    was cut off is found there and settled before anything new goes out.
    """
    check_allowed(company_id, confirm_instance, approved, *where)
    folder.mkdir(parents=True, exist_ok=True)
    settle(client, folder, company_id, meta)
    planned, in_sf = _approved_plan(records, client, meta, approved)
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
    for r in planned:
        if progress:
            progress(f"Creating {r.spec.label} {r.code} in {company_id}")
        result = {
            "object": r.spec.label, "entity": r.spec.entity, "code": r.code, "name": r.name,
            "start": r.start, "state": SENDING, "ok": False,
        }  # fmt: skip
        results.append(result)
        if problem := _in_sf_now(client, r):
            result.update(
                state=NOT_SENT, sf_answer="", sf_error=problem, found_in_sf=False,
                differences=[], not_shown_by_sf=[],
            )  # fmt: skip
        else:
            _save(path, journal)  # before the request: a crash from here on leaves a trace
            result.update(_send_one(client, r, meta))
        _save(path, journal)
        if not result["ok"]:
            break
    sent = [r for r in results if r["state"] != NOT_SENT]
    summary = {
        "ok": len(sent) == len(planned) and all(r["ok"] for r in results),
        "instance": company_id,
        "sent": len(sent),
        "not_sent": [r.code for r in planned[len(sent) :]],
        "results": results,
        "report": str(path),
    }
    journal.update(summary, finished=True)
    _save(path, journal)
    return summary
