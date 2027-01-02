"""The shared foundation send engine, against a made-up SF. Nothing here opens a connection."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import responses

from sapsf_shared import AmbiguousWriteError, AuthConfig, SFClient, SFClientError
from sapsf_shared import foundation_push as fp

DAY = "1900-01-01"


def _f(name: str, required: bool = False, kind: str = "property", **more: Any) -> dict[str, Any]:
    return {
        "field": name, "kind": kind, "max_length": 128, "required": required,
        "visible": True, "upsertable": True, **more,
    }  # fmt: skip


def _meta(*fields: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["field"].lower(): f for f in fields}


def _fo(link: str, *more: str) -> dict[str, dict[str, Any]]:
    return _meta(
        *[_f(name) for name in more],
        _f("externalCode", True), _f("startDate", True), _f("status", True),
        _f("name_defaultValue", max_length=20), _f("description_defaultValue"), _f(f"{link}Prop", True),
        _f(link, kind="navigation"),
    )  # fmt: skip


META = {
    "FOBusinessUnit": _fo("cust_legalEntity", "cust_parentBusinessUnit", "cust_businessUnitType"),
    "FODivision": _fo("cust_BusinessUnit", "parent"),
    "FODepartment": _fo("cust_Division", "parent"),
    "Bank": _meta(_f("externalCode", True), _f("bankName"), _f("bankCountry"), _f("routingNumber")),
}
PARENT = {
    "FOBusinessUnit": "cust_legalEntity.externalCode",
    "FODivision": "cust_BusinessUnit.externalCode",
    "FODepartment": "cust_Division.externalCode",
}
SPECS = {s.entity: s for s in fp.ORDER}


def _rec(entity: str, code: str, parent: str, name: str = "Real name", **more: str) -> fp.Record:
    return fp.Record(
        SPECS[entity],
        "file.csv",
        {
            "externalCode": code, "effectiveStartDate": "01/01/1900", "effectiveStatus": "A",
            "name.defaultValue": name, PARENT[entity]: parent, **more,
        },
    )  # fmt: skip


class SF:
    """Holds records, answers reads, and keeps what is posted. ``on_post`` plays the accidents."""

    def __init__(self, *held: tuple[str, str], on_post: Any = None) -> None:
        self.rows = [
            {"entity": e, "externalCode": c, "startDate": DAY, "status": "A"}
            for e, c in (("FOCompany", "LE1"), *held)
        ]
        self.on_post = on_post
        self.posts: list[str] = []
        self.reads = 0

    def save(self, payload: dict[str, Any], **change: Any) -> None:
        entity = payload["__metadata"]["uri"].split("(")[0]
        self.rows.append({**payload, "entity": entity, "startDate": DAY, **change})

    def get(self, entity: str, *, filter_expr: str, **_kw: Any) -> list[dict[str, Any]]:
        self.reads += 1
        asked = {c.replace("''", "'") for c in re.findall(r"'((?:[^']|'')*)'", filter_expr)}
        out = []
        for row in self.rows:
            if row["entity"] != entity or row["externalCode"] not in asked:
                continue
            row = dict(row)
            for name, value in row.items():
                if isinstance(value, dict) and "__metadata" in value:
                    code = value["__metadata"]["uri"].split("externalCode='")[1].split("'")[0]
                    row[name] = {"externalCode": code}
            out.append(row)
        return out

    def post(self, endpoint: str, rows: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
        assert endpoint == "upsert?purgeType=incremental" and len(rows) == 1
        self.posts.append(rows[0]["externalCode"])
        answer = self.on_post(self, rows[0]) if self.on_post else None
        if answer is None:
            self.save(rows[0])
            answer = {"status": "OK"}
        return 200, {"d": [answer]}


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fp, "READ_BACK_WAITS", (0, 0))


def _tree() -> list[fp.Record]:
    """Three levels, given children first."""
    return [
        _rec("FODepartment", "DEP1", "DIV1"),
        _rec("FODivision", "DIV1", "BU1"),
        _rec("FOBusinessUnit", "BU1", "LE1"),
    ]


def _approve(records: list[fp.Record], sf: SF) -> dict[str, str]:
    return {r.key: r.fingerprint for r in fp.plan(records, sf, META)}


def _send(sf: SF, folder: Path, records: list[fp.Record] | None = None, **kw: Any) -> Any:
    records = records or _tree()
    approved = kw.pop("approved", None) or _approve(records, sf)
    options = {"company_id": "TEST", "confirm_instance": "TEST", **kw}
    return fp.send_approved(
        records, client=sf, meta=META, approved=approved, folder=folder, **options
    )


def _journal(folder: Path) -> dict[str, Any]:
    (path,) = folder.glob("*.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _age(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fp, "SETTLE_AFTER", timedelta(0))


def test_plan_reads_only_and_puts_parents_first() -> None:
    sf = SF()
    planned = fp.plan(_tree(), sf, META)
    assert [r.code for r in planned] == ["BU1", "DIV1", "DEP1"]
    assert {r.status for r in planned} == {fp.CREATE} and not sf.posts
    assert planned[1].payload == {
        "__metadata": {
            "uri": "FODivision(externalCode='DIV1',startDate=datetime'1900-01-01T00:00:00')"
        },
        "externalCode": "DIV1",
        "startDate": "/Date(-2208988800000)/",
        "status": "A",
        "name_defaultValue": "Real name",
        "cust_BusinessUnit": {
            "__metadata": {
                "uri": "FOBusinessUnit(externalCode='BU1',startDate=datetime'1900-01-01T00:00:00')"
            }
        },
    }


def test_planning_twice_gives_the_same_answer() -> None:
    records = [*_tree(), _rec("FODivision", "BAD", "GONE")]
    first = [(r.key, r.status, r.fingerprint, r.problems) for r in fp.plan(records, SF(), META)]
    again = [(r.key, r.status, r.fingerprint, r.problems) for r in fp.plan(records, SF(), META)]
    assert first == again


def test_a_code_in_sf_is_never_sent(tmp_path: Path) -> None:
    sf = SF(("FOBusinessUnit", "BU1"))
    (record,) = fp.plan([_rec("FOBusinessUnit", "BU1", "LE1", name="New name")], sf, META)
    assert (record.status, record.payload, record.fingerprint) == (fp.EXISTS, {}, "")
    with pytest.raises(ValueError, match="BU1: Already in SF"):
        _send(sf, tmp_path, [record])
    assert not sf.posts


def test_send_creates_parents_first_and_keeps_a_private_journal(tmp_path: Path) -> None:
    sf = SF()
    res = _send(sf, tmp_path)
    assert res["ok"] and res["sent"] == 3 and res["not_sent"] == []
    assert sf.posts == ["BU1", "DIV1", "DEP1"]
    assert Path(res["report"]).stat().st_mode & 0o777 == 0o600
    journal = _journal(tmp_path)
    assert [r["state"] for r in journal["results"]] == ["created"] * 3 and journal["finished"]
    # What SF held before: the legal entity, and none of the codes sent
    assert journal["before"]["FOCompany"] == {"LE1": [[DAY, "9999-12-31", True]]}
    assert journal["before"]["FODivision"] == {}


def test_only_approved_records_go_out(tmp_path: Path) -> None:
    sf = SF(("FOBusinessUnit", "BU1"))
    records = [_rec("FODivision", c, "BU1") for c in ("D1", "D2", "D3")]
    approved = {k: v for k, v in _approve(records, sf).items() if k == "Division|D2"}
    assert _send(sf, tmp_path, records, approved=approved)["ok"] and sf.posts == ["D2"]


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"approved": {"Division|OTHER": "abc"}}, "changed since the preview"),
        ({"approved": {"Business Unit|BU1": "old"}}, "changed since the preview"),
        ({"approved": {"Division|DIV1": "x"}}, "BU1 is not in SF"),
        ({"confirm_instance": ""}, "confirm the instance"),
        ({"confirm_instance": "test"}, "confirm the instance"),
        ({"company_id": "", "confirm_instance": ""}, "confirm the instance"),
        ({"company_id": "acmePRD", "confirm_instance": "acmePRD"}, "production"),
        ({"where": ("Live system", "")}, "production"),
        ({"where": ("T5", "https://api-prod.example.invalid")}, "production"),
    ],
)
def test_refusals_come_before_any_send(tmp_path: Path, change: dict[str, Any], words: str) -> None:
    sf = SF()
    with pytest.raises(ValueError, match=words):
        _send(sf, tmp_path, **change)
    assert not sf.posts and not list(tmp_path.glob("*.json"))


def test_nothing_approved_sends_nothing(tmp_path: Path) -> None:
    sf = SF()
    with pytest.raises(ValueError, match="name each code"):
        fp.send_approved(
            _tree(), client=sf, meta=META, company_id="TEST", confirm_instance="TEST",
            approved={}, folder=tmp_path,
        )  # fmt: skip
    assert not sf.posts and not sf.reads


def test_a_change_in_sf_after_the_preview_stops_the_send(tmp_path: Path) -> None:
    sf = SF(("FOBusinessUnit", "BU1"))
    records = [_rec("FODivision", "DIV1", "BU1")]
    approved = _approve(records, sf)
    sf.rows[-1]["startDate"] = "1899-01-01"  # the link would point at another dated record
    with pytest.raises(ValueError, match="changed since the preview"):
        _send(sf, tmp_path, records, approved=approved)
    assert not sf.posts


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "ERROR", "message": "refused"},
        SFClientError("HTTP 400", status_code=400, body="refused"),
    ],
)
def test_a_refused_parent_stops_what_hangs_under_it(tmp_path: Path, answer: Any) -> None:
    def refuse(_sf: SF, _payload: dict[str, Any]) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    sf = SF(on_post=refuse)
    res = _send(sf, tmp_path)
    assert (res["ok"], sf.posts, res["not_sent"]) == (False, ["BU1"], ["DIV1", "DEP1"])
    assert res["results"][0]["state"] == "refused" and "refused" in res["results"][0]["sf_error"]
    assert fp.open_journals(tmp_path, "TEST") == []  # a clear no leaves nothing to settle


def _lost(saved: bool) -> Any:
    def post(sf: SF, payload: dict[str, Any]) -> None:
        if saved:
            sf.save(payload)
        raise AmbiguousWriteError("no answer", method="POST", status_code=504)

    return post


def test_a_lost_answer_is_settled_by_reading_and_never_sent_again(tmp_path: Path) -> None:
    sf = SF(on_post=_lost(saved=True))
    res = _send(sf, tmp_path)
    assert sf.posts == ["BU1"] and not res["ok"]
    assert res["results"][0]["state"] == "created" and res["not_sent"] == ["DIV1", "DEP1"]


def test_an_uncertain_send_blocks_the_next_until_it_is_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sf = SF(on_post=_lost(saved=False))
    assert _send(sf, tmp_path)["results"][0]["state"] == "uncertain"
    sf.on_post = None
    with pytest.raises(ValueError, match="Try again later"):
        _send(sf, tmp_path)
    assert sf.posts == ["BU1"]
    # Another instance is not held up by it
    assert fp.open_journals(tmp_path, "OTHER") == []
    _age(monkeypatch)
    sf.save(_approved_payload("BU1"))  # SF saved it late
    (settled,) = fp.settle(sf, tmp_path, "TEST", META)
    assert (settled["code"], settled["state"], sf.posts) == ("BU1", "created", ["BU1"])
    assert fp.settle(sf, tmp_path, "TEST", META) == []


def _approved_payload(code: str) -> dict[str, Any]:
    return next(r.payload for r in fp.plan(_tree(), SF(), META) if r.code == code)


def test_restart_after_a_crash_sends_only_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(sf: SF, payload: dict[str, Any]) -> None:
        if payload["externalCode"] == "DIV1":
            sf.save(payload)
            raise KeyboardInterrupt

    sf = SF(on_post=crash)
    with pytest.raises(KeyboardInterrupt):
        _send(sf, tmp_path)
    journal = _journal(tmp_path)
    assert [r["state"] for r in journal["results"]] == ["created", "sending"]
    assert not journal["finished"]
    _age(monkeypatch)
    sf.on_post = None
    planned = fp.plan(_tree(), sf, META)
    assert [r.status for r in planned] == [fp.EXISTS, fp.EXISTS, fp.CREATE]
    approved = {r.key: r.fingerprint for r in planned if r.fingerprint}
    assert _send(sf, tmp_path, approved=approved)["ok"]
    assert sf.posts == ["BU1", "DIV1", "DEP1"]
    first = json.loads(sorted(tmp_path.glob("*.json"))[0].read_text())
    assert [r["state"] for r in first["results"]] == ["created", "created"]


def test_a_settle_that_cannot_read_stays_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sf = SF(on_post=_lost(saved=False))
    _send(sf, tmp_path)
    _age(monkeypatch)
    monkeypatch.setattr(sf, "get", lambda *_a, **_k: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(OSError, match="offline"):
        fp.settle(sf, tmp_path, "TEST", META)
    assert len(fp.open_journals(tmp_path, "TEST")) == 1


def test_a_code_that_appears_during_the_run_is_not_overwritten(tmp_path: Path) -> None:
    def colleague(sf: SF, payload: dict[str, Any]) -> None:
        if payload["externalCode"] == "BU1":
            sf.save({**_approved_payload("DIV1"), "name_defaultValue": "Theirs"})

    sf = SF(on_post=colleague)
    res = _send(sf, tmp_path)
    assert (sf.posts, res["sent"], res["not_sent"]) == (["BU1"], 1, ["DIV1", "DEP1"])
    assert res["results"][1]["state"] == "not sent" and not res["ok"]
    assert "came into SF" in res["results"][1]["sf_error"]


def test_a_value_sf_changed_stops_the_run(tmp_path: Path) -> None:
    def cut(sf: SF, payload: dict[str, Any]) -> dict[str, str]:
        sf.save(payload, name_defaultValue="Real")
        return {"status": "OK"}

    sf = SF(on_post=cut)
    res = _send(sf, tmp_path)
    assert res["results"][0]["state"] == "different" and sf.posts == ["BU1"]
    assert res["results"][0]["differences"] == ["name_defaultValue: sent Real name, SF has Real."]


def test_an_ok_that_cannot_be_read_back_is_not_a_success(tmp_path: Path) -> None:
    sf = SF(on_post=lambda _sf, _payload: {"status": "OK"})
    res = _send(sf, tmp_path)
    assert not res["ok"] and res["results"][0]["state"] == "uncertain"


def test_a_damaged_journal_stops_the_send_and_an_old_report_does_not(tmp_path: Path) -> None:
    sf = SF()
    (tmp_path / f"{fp.JOURNAL_PREFIX}1.json").write_text('{"ok": true, "results": []}')
    bad = tmp_path / f"{fp.JOURNAL_PREFIX}2.json"
    bad.write_text('{"schema": ')
    with pytest.raises(ValueError, match="cannot be read"):
        _send(sf, tmp_path)
    assert not sf.posts
    bad.unlink()
    assert _send(sf, tmp_path)["ok"]


def test_codes_with_quotes_and_banks_without_dates(tmp_path: Path) -> None:
    sf = SF()
    bank = fp.Record(
        SPECS["Bank"],
        "b.csv",
        {"externalCode": "B'1", "bankName": "A bank", "bankCountry.code": "PRT",
         "effectiveStatus": "A"},
    )  # fmt: skip
    res = _send(sf, tmp_path, [bank])
    assert res["ok"] and sf.posts == ["B'1"]


def test_what_a_tool_holds_is_not_created_and_holds_what_hangs_under_it() -> None:
    records = _tree()
    unit = records[2]
    unit.values["headOfUnit.externalCode"] = "Somebody"
    unit.values["name.xx_XX"] = "A language the instance lacks"
    unit.values["headOfUnit"] = ""
    unmapped = fp.unmapped_columns(unit.spec, unit.values)
    assert unmapped == ["headOfUnit.externalCode"]
    unit.held = ["The head of unit is not sent."]
    for _again in range(2):
        planned = fp.plan(records, SF(), META)
        assert {r.status for r in planned} == {fp.BLOCKED}
        assert planned[0].problems == ["The head of unit is not sent."] and not planned[0].payload
    (there,) = fp.plan([unit], SF(("FOBusinessUnit", "BU1")), META)
    assert (there.status, there.problems) == (fp.EXISTS, [])  # nothing to hold: SF has it


def test_blank_cells_are_never_sent() -> None:
    record = _rec("FOBusinessUnit", "BU1", "LE1")
    record.values["description.defaultValue"] = ""
    (planned,) = fp.plan([record], SF(), META)
    assert "" not in planned.payload.values()
    assert not any("description" in n for n in planned.payload)


@pytest.mark.parametrize(
    ("columns", "entity"),
    [
        (["externalCode", "bankName"], "Bank"),
        (["externalCode", "start-date", "LegalEntity.externalCode"], "FOLocation"),
        (["externalCode", "legalEntity.externalCode"], "FOCostCenter"),
        (["externalCode", "cust_Division.externalCode"], "FODepartment"),
        (["externalCode", "other"], None),
        (["bankName"], None),
    ],
)
def test_a_file_is_known_by_its_header(columns: list[str], entity: str | None) -> None:
    spec = fp.spec_for_columns(columns)
    assert (spec.entity if spec else None) == entity


@pytest.mark.parametrize(
    ("status", "body", "state"),
    [
        (504, "gateway timeout", "uncertain"),
        (429, "too many requests", "uncertain"),
        (400, "bad request", "refused"),
        (200, {"d": [{"status": "ERROR", "message": "no"}]}, "refused"),
        (200, {"d": []}, "uncertain"),
        (200, "<html>not json</html>", "uncertain"),
    ],
)
@responses.activate
def test_one_request_whatever_sf_answers(
    tmp_path: Path, status: int, body: Any, state: str
) -> None:
    """Through the real client, so that no layer below repeats a write."""
    base = "https://api.example.invalid/odata/v2"

    def company(request: Any) -> tuple[int, dict[str, str], str]:
        row = {
            "externalCode": "LE1", "startDate": "/Date(-2208988800000)/",
            "endDate": "/Date(253402214400000)/", "status": "A",
        }  # fmt: skip
        return 200, {}, json.dumps({"d": {"results": [row]}})

    responses.add_callback(responses.GET, f"{base}/FOCompany", callback=company)
    responses.get(f"{base}/FOBusinessUnit", json={"d": {"results": []}})
    kind = {"json": body} if isinstance(body, dict) else {"body": body}
    responses.post(f"{base}/upsert", status=status, **kind)
    auth = AuthConfig(
        base_url="https://api.example.invalid", company_id="TEST", username="u",
        password="not-a-real-value",  # pragma: allowlist secret
    )  # fmt: skip
    records = [_rec("FOBusinessUnit", "BU1", "LE1")]
    with SFClient(auth) as client:
        approved = {r.key: r.fingerprint for r in fp.plan(records, client, META)}
        res = fp.send_approved(
            records, client=client, meta=META, company_id="TEST", confirm_instance="TEST",
            approved=approved, folder=tmp_path,
        )  # fmt: skip
    assert sum(c.request.method == "POST" for c in responses.calls) == 1
    assert res["results"][0]["state"] == state and not res["ok"]
    assert "not-a-real-value" not in Path(res["report"]).read_text()


def _dep(code: str, over: str = "", **more: str) -> fp.Record:
    return _rec("FODepartment", code, "DIV1", **{"parentDepartment.externalCode": over}, **more)


DIV = ("FODivision", "DIV1")


def test_a_parent_of_the_same_object_goes_first_and_is_sent_as_a_code(tmp_path: Path) -> None:
    records = [_dep("A", "B"), _dep("B", "C"), _dep("C"), _dep("D")]  # A hangs under B under C
    sf = SF(DIV)
    planned = fp.plan(records, sf, META)
    assert [r.code for r in planned] == ["C", "D", "B", "A"]
    assert {r.code: r.payload.get("parent") for r in planned} == {
        "A": "B", "B": "C", "C": None, "D": None,
    }  # fmt: skip
    assert _send(sf, tmp_path, records)["ok"]
    assert sf.posts == ["C", "D", "B", "A"]


def test_a_parent_of_the_same_object_may_be_in_sf_only() -> None:
    (record,) = fp.plan([_dep("A", "OLD")], SF(DIV, ("FODepartment", "OLD")), META)
    assert (record.status, record.payload["parent"]) == (fp.CREATE, "OLD")
    (record,) = fp.plan([_dep("A", "OLD")], SF(DIV), META)
    assert record.problems == ["Department OLD is not in SF and this run would not create it."]


def test_a_parent_that_starts_later_holds_the_record() -> None:
    later = _dep("B", effectiveStartDate="1950-01-01")
    planned = {r.code: r for r in fp.plan([_dep("A", "B"), later], SF(DIV), META)}
    assert planned["B"].status == fp.CREATE
    assert planned["A"].problems == ["Department B would start on 1950-01-01, after this record."]


def test_circles_are_held_unless_sf_already_breaks_them() -> None:
    records = [_dep("A", "B"), _dep("B", "A"), _dep("C", "B"), _dep("D", "D")]
    planned = {r.code: r for r in fp.plan(records, SF(DIV), META)}
    assert {r.status for r in planned.values()} == {fp.BLOCKED}
    assert planned["A"].problems == ["Its parents lead back to itself: B, A."]
    assert planned["D"].problems == [
        "The record is its own parent in parentDepartment.externalCode."
    ]
    planned = {r.code: r for r in fp.plan(records, SF(DIV, ("FODepartment", "B")), META)}
    assert [planned[c].status for c in "ABC"] == [fp.CREATE, fp.EXISTS, fp.CREATE]


def test_an_unapproved_parent_of_the_same_object_stops_the_send(tmp_path: Path) -> None:
    records, sf = [_dep("A", "B"), _dep("B")], SF(DIV)
    approved = {k: v for k, v in _approve(records, sf).items() if k.endswith("|A")}
    with pytest.raises(ValueError, match="B is not in SF"):
        _send(sf, tmp_path, records, approved=approved)
    assert sf.posts == []


def test_unit_type_and_parent_unit_are_sent_and_compared(tmp_path: Path) -> None:
    more = {
        "cust_businessUnitType.externalCode": "STORE",
        "cust_parentBusinessUnit.externalCode": "BU0",
    }
    unit = _rec("FOBusinessUnit", "BU1", "LE1", **more)
    assert fp.unmapped_columns(unit.spec, unit.values) == []

    def drop(sf: SF, payload: dict[str, Any]) -> dict[str, Any]:
        sf.save(payload, cust_businessUnitType=None)
        return {"status": "OK"}

    result = _send(SF(("FOBusinessUnit", "BU0"), on_post=drop), tmp_path, [unit])
    assert result["results"][0]["differences"] == [
        "cust_businessUnitType: sent STORE, SF has blank."
    ]
    journal = _journal(tmp_path)
    assert journal["payloads"][0]["cust_parentBusinessUnit"] == "BU0"


def test_a_parent_field_the_instance_lacks_holds_the_record() -> None:
    fields = {n: f for n, f in META["FODepartment"].items() if n != "parent"}
    meta = {**META, "FODepartment": fields}
    (record,) = fp.plan([_dep("A", "OLD")], SF(DIV, ("FODepartment", "OLD")), meta)
    assert record.problems == [
        "parentDepartment.externalCode cannot be sent: SF has no such field to write."
    ]
    (record,) = fp.plan([_dep("A")], SF(DIV), meta)  # blank: nothing to send
    assert record.status == fp.CREATE


@pytest.mark.parametrize("column", ["effectiveStatus", "mdfSystemStatus"])
def test_a_sub_department_file_names_the_status_in_two_ways(column: str) -> None:
    meta = {**META, "cust_SubDepartment": _meta(
        _f("externalCode"), _f("effectiveStartDate", True), _f("mdfSystemStatus", True),
        _f("externalName_defaultValue"), _f("cust_Department", kind="navigation"),
    )}  # fmt: skip
    values = {
        "externalCode": "S1", "effectiveStartDate": DAY, "externalName.defaultValue": "Desk",
        "cust_Department.externalCode": "DEP1",
    }  # fmt: skip
    for status, result in (("A", fp.CREATE), ("I", fp.BLOCKED)):
        record = fp.Record(SPECS["cust_SubDepartment"], "f.csv", {**values, column: status})
        assert fp.unmapped_columns(record.spec, record.values) == []
        (planned,) = fp.plan([record], SF(("FODepartment", "DEP1")), meta)
        assert planned.status == result
        assert planned.payload.get("mdfSystemStatus") == ("A" if result == fp.CREATE else None)


class RemoveSF(SF):
    """Test SF supporting child/Position queries and composite-key DELETE."""

    def __init__(
        self, *held: tuple[str, str], extra_rows: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(*held)
        self.deletes: list[str] = []
        self.fail_delete_code = ""
        if extra_rows:
            self.rows.extend(extra_rows)

    def get(self, entity: str, *, filter_expr: str = "", **_kw: Any) -> list[dict[str, Any]]:
        self.reads += 1
        if (
            " in " in filter_expr
            or filter_expr.startswith("externalCode eq ")
            or " or " in filter_expr
        ):
            asked = {c.replace("''", "'") for c in re.findall(r"'((?:[^']|'')*)'", filter_expr)}
            out = []
            for row in self.rows:
                if row["entity"] == entity and row.get("externalCode") in asked:
                    out.append(dict(row))
            return out
        match = re.fullmatch(r"([A-Za-z0-9_]+)(?:/externalCode)? eq '((?:[^']|'')*)'", filter_expr)
        if match:
            field, value = match.group(1), match.group(2).replace("''", "'")
            out = []
            for row in self.rows:
                if row["entity"] != entity:
                    continue
                val = row.get(field)
                if isinstance(val, dict):
                    if (
                        "__metadata" in val
                        and f"externalCode='{value}'" in val["__metadata"]["uri"]
                        or val.get("externalCode") == value
                    ):
                        out.append(dict(row))
                elif str(val or "") == value:
                    out.append(dict(row))
            return out
        return []

    def delete_uri(self, entity_uri: str) -> tuple[int, str]:
        self.deletes.append(entity_uri)
        match = re.fullmatch(r"([A-Za-z0-9_]+)\(externalCode='([^']*)'.*\)", entity_uri)
        if not match:
            return 400, f"Unexpected URI: {entity_uri}"
        entity, code = match.group(1), match.group(2)
        if code == self.fail_delete_code:
            return 400, "Refused by SF"
        self.rows = [
            r for r in self.rows if not (r["entity"] == entity and r.get("externalCode") == code)
        ]
        return 200, ""


def test_plan_remove_checks_references_and_orders_children_first(tmp_path: Path) -> None:
    sub_meta = _meta(
        _f("externalCode"),
        _f("effectiveStartDate", True),
        _f("mdfSystemStatus", True),
        _f("externalName_defaultValue"),
        _f("cust_Department", kind="navigation"),
        _f("cust_parentDepartment"),
    )
    pos_meta = _meta(_f("code", True), _f("effectiveStatus", True), _f("cust_subDepartment"))
    meta = {**META, "cust_SubDepartment": sub_meta, "Position": pos_meta}
    sf = RemoveSF(
        extra_rows=[
            {
                "entity": "cust_SubDepartment",
                "externalCode": "S_PARENT",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
            },
            {
                "entity": "cust_SubDepartment",
                "externalCode": "S_CHILD",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
                "cust_parentDepartment": "S_PARENT",
            },
            {
                "entity": "cust_SubDepartment",
                "externalCode": "S_USED_POS",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
            },
            {
                "entity": "cust_SubDepartment",
                "externalCode": "S_USED_EXT",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
            },
            {
                "entity": "cust_SubDepartment",
                "externalCode": "EXT_CHILD",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
                "cust_parentDepartment": "S_USED_EXT",
            },
            {
                "entity": "Position",
                "code": "POS_1",
                "effectiveStatus": "A",
                "cust_subDepartment": "S_USED_POS",
            },
        ]
    )
    sub_spec = SPECS["cust_SubDepartment"]
    targets = [
        fp.RemoveTarget(sub_spec, "S_PARENT", DAY, "Parent"),
        fp.RemoveTarget(sub_spec, "S_CHILD", DAY, "Child"),
        fp.RemoveTarget(sub_spec, "S_USED_POS", DAY, "UsedByPos"),
        fp.RemoveTarget(sub_spec, "S_USED_EXT", DAY, "UsedByExt"),
        fp.RemoveTarget(sub_spec, "S_GONE", DAY, "AlreadyGone"),
    ]
    planned = fp.plan_remove(targets, sf, meta)
    by_code = {item["code"]: item for item in planned}
    assert by_code["S_CHILD"]["status"] == fp.REMOVE
    assert by_code["S_PARENT"]["status"] == fp.REMOVE
    assert by_code["S_PARENT"]["needs"] == [by_code["S_CHILD"]["key"]]
    assert planned.index(by_code["S_CHILD"]) < planned.index(by_code["S_PARENT"])
    assert by_code["S_USED_POS"]["status"] == fp.BLOCKED
    assert "Position" in by_code["S_USED_POS"]["problems"][0]
    assert by_code["S_USED_EXT"]["status"] == fp.BLOCKED
    assert "EXT_CHILD" in by_code["S_USED_EXT"]["problems"][0]
    assert by_code["S_GONE"]["status"] == fp.ABSENT

    # Approving parent without child must fail
    with pytest.raises(ValueError, match="before its child"):
        fp.remove_approved(
            targets,
            client=sf,
            meta=meta,
            company_id="TEST",
            confirm_instance="TEST",
            approved={by_code["S_PARENT"]["key"]: by_code["S_PARENT"]["fingerprint"]},
            folder=tmp_path,
        )

    # Removing both removes child before parent and writes a remove journal
    approved = {by_code[c]["key"]: by_code[c]["fingerprint"] for c in ("S_PARENT", "S_CHILD")}
    res = fp.remove_approved(
        targets,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved=approved,
        folder=tmp_path,
    )
    assert res["ok"] is True
    assert res["removed"] == 2
    assert sf.deletes[0].startswith("cust_SubDepartment(externalCode='S_CHILD'")
    assert sf.deletes[1].startswith("cust_SubDepartment(externalCode='S_PARENT'")
    assert Path(res["report"]).name.startswith(fp.REMOVE_JOURNAL_PREFIX)
    saved = json.loads(Path(res["report"]).read_text(encoding="utf-8"))
    assert saved["schema"] == fp.REMOVE_JOURNAL_SCHEMA


def test_remove_approved_stops_on_first_refusal_and_blocks_production(tmp_path: Path) -> None:
    sub_meta = _meta(
        _f("externalCode"),
        _f("effectiveStartDate", True),
        _f("mdfSystemStatus", True),
        _f("externalName_defaultValue"),
    )
    meta = {**META, "cust_SubDepartment": sub_meta}
    sf = RemoveSF(
        extra_rows=[
            {
                "entity": "cust_SubDepartment",
                "externalCode": "S1",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
            },
            {
                "entity": "cust_SubDepartment",
                "externalCode": "S2",
                "effectiveStartDate": DAY,
                "mdfSystemStatus": "A",
            },
        ]
    )
    sf.fail_delete_code = "S1"
    targets = [
        fp.RemoveTarget(SPECS["cust_SubDepartment"], "S1", DAY, "One"),
        fp.RemoveTarget(SPECS["cust_SubDepartment"], "S2", DAY, "Two"),
    ]
    planned = fp.plan_remove(targets, sf, meta)
    approved = {item["key"]: item["fingerprint"] for item in planned}
    with pytest.raises(ValueError, match="production"):
        fp.remove_approved(
            targets,
            client=sf,
            meta=meta,
            company_id="PRD1",
            confirm_instance="PRD1",
            approved=approved,
            folder=tmp_path,
        )
    res = fp.remove_approved(
        targets,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved=approved,
        folder=tmp_path,
    )
    assert res["ok"] is False
    assert res["removed"] == 0
    assert res["not_sent"] == ["S2"]
    assert res["results"][0]["state"] == fp.REFUSED


class ExtendedSF:
    """In-memory SF double supporting code/externalCode, undated, and composite keys."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows: list[dict[str, Any]] = list(rows or [])
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.deletes: list[str] = []

    def _entity_of(self, payload: dict[str, Any]) -> str:
        return payload["__metadata"]["uri"].split("(", 1)[0]

    def _matches_filter(self, row: dict[str, Any], filter_expr: str) -> bool:
        if " and " in filter_expr:
            return all(
                self._matches_filter(row, part.strip()) for part in filter_expr.split(" and ")
            )
        in_match = re.fullmatch(r"([A-Za-z0-9_]+) in (.+)", filter_expr)
        if in_match:
            field, values = in_match.group(1), in_match.group(2)
            wanted = {v.replace("''", "'") for v in re.findall(r"'((?:[^']|'')*)'", values)}
            return str(row.get(field) or "") in wanted
        eq_match = re.fullmatch(
            r"([A-Za-z0-9_]+)(?:/([A-Za-z0-9_]+))? eq '((?:[^']|'')*)'", filter_expr
        )
        if eq_match:
            field, sub, wanted = (
                eq_match.group(1),
                eq_match.group(2),
                eq_match.group(3).replace("''", "'"),
            )
            val = row.get(field)
            if isinstance(val, dict):
                if "__metadata" in val:
                    uri = val["__metadata"]["uri"]
                    key_m = re.search(r"(?:externalCode|code)='((?:[^']|'')*)'", uri) or re.search(
                        r"\('((?:[^']|'')*)'\)", uri
                    )
                    return bool(key_m and key_m.group(1).replace("''", "'") == wanted)
                return str(val.get(sub or "externalCode") or "") == wanted
            return str(val or "") == wanted
        return False

    def get(
        self, entity: str, *, filter_expr: str = "", params: Any = None, **_kw: Any
    ) -> list[dict[str, Any]]:
        spec = fp._BY_ENTITY.get(entity)
        if spec and not spec.dated:
            assert params is None, f"Undated entity {entity} must not pass fromDate/toDate"
        out = []
        for row in self.rows:
            if row["entity"] != entity or not self._matches_filter(row, filter_expr):
                continue
            copy = dict(row)
            for key, value in list(copy.items()):
                if isinstance(value, dict) and "__metadata" in value:
                    uri = value["__metadata"]["uri"]
                    m = re.search(r"(externalCode|code)='((?:[^']|'')*)'", uri)
                    if m:
                        copy[key] = {m.group(1): m.group(2).replace("''", "'")}
                    elif "('" in uri:
                        copy[key] = {
                            "externalCode": uri.split("('", 1)[1]
                            .split("'", 1)[0]
                            .replace("''", "'")
                        }
                elif (
                    isinstance(value, list)
                    and value
                    and all(isinstance(v, dict) and "__metadata" in v for v in value)
                ):
                    expanded = []
                    for item in value:
                        uri = item["__metadata"]["uri"]
                        m = re.search(r"(externalCode|code)='((?:[^']|'')*)'", uri)
                        if m:
                            expanded.append({m.group(1): m.group(2).replace("''", "'")})
                    copy[key] = {"results": expanded}
            out.append(copy)
        return out

    def post(self, endpoint: str, rows: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
        assert endpoint == "upsert?purgeType=incremental" and len(rows) == 1
        payload = rows[0]
        entity = self._entity_of(payload)
        self.posts.append((entity, payload))
        saved = {**payload, "entity": entity}
        spec = fp._BY_ENTITY[entity]
        if (
            spec.dated
            and spec.start in saved
            and isinstance(saved[spec.start], str)
            and "/Date(" in saved[spec.start]
        ):
            ms = int(re.search(r"-?\d+", saved[spec.start]).group(0))
            from datetime import UTC, datetime

            saved[spec.start] = datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d")
        # Simulate SF returning trimmed decimal on PayScalePayComponent.amount
        if entity == "PayScalePayComponent" and saved.get("amount") == "100.50":
            saved["amount"] = "100.5"
        self.rows.append(saved)
        return 200, {"d": [{"status": "OK"}]}

    def delete_uri(self, entity_uri: str) -> tuple[int, str]:
        self.deletes.append(entity_uri)
        from urllib.parse import unquote

        decoded = unquote(entity_uri)
        entity, _, rest = decoded.partition("(")
        args = rest.rstrip(")")
        spec = fp._BY_ENTITY[entity]
        if spec.composite:
            pm = re.search(rf"(?:^|,){spec.parent_key_field}='([^']*)'", args)
            sm = re.search(rf"(?:^|,){spec.sub_key_field}='([^']*)'", args)
            if not (pm and sm):
                return 400, f"Bad composite URI {entity_uri}"
            self.rows = [
                r
                for r in self.rows
                if not (
                    r["entity"] == entity
                    and r.get(spec.parent_key_field) == pm.group(1)
                    and r.get(spec.sub_key_field) == sm.group(1)
                )
            ]
            return 200, ""
        cm = re.search(rf"{spec.code_field}='([^']*)'", args) or re.search(r"^'([^']*)'$", args)
        if not cm:
            return 400, f"Bad URI {entity_uri}"
        self.rows = [
            r
            for r in self.rows
            if not (r["entity"] == entity and r.get(spec.code_field) == cm.group(1))
        ]
        return 200, ""


def test_legal_entity_create_and_position_blocked_remove(tmp_path: Path) -> None:
    meta = {
        "FOCompany": _meta(
            _f("externalCode", True),
            _f("startDate", True),
            _f("status", True),
            _f("name_defaultValue"),
            _f("currency"),
            _f("country"),
        ),
        "Position": _meta(_f("code", True), _f("effectiveStatus", True), _f("company")),
    }
    sf = ExtendedSF(
        [{"entity": "Position", "code": "POS_LE", "effectiveStatus": "A", "company": "LE_NEW"}]
    )
    rec = fp.Record(
        SPECS["FOCompany"],
        "le.csv",
        {
            "externalCode": "LE_NEW",
            "effectiveStartDate": "1900-01-01",
            "effectiveStatus": "A",
            "name.defaultValue": "New Co",
            "currency.code": "AUD",
            "countryOfRegistration.code": "AUS",
        },
    )
    (planned,) = fp.plan([rec], sf, meta)
    assert planned.status == fp.CREATE
    res = fp.send_approved(
        [rec],
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved={planned.key: planned.fingerprint},
        folder=tmp_path,
    )
    assert res["ok"] is True
    rem = fp.plan_remove([fp.RemoveTarget(SPECS["FOCompany"], "LE_NEW", DAY, "New Co")], sf, meta)
    assert rem[0]["status"] == fp.BLOCKED
    assert "Position" in rem[0]["problems"][0]


def test_full_pay_scale_chain_create_decimal_readback_and_encoded_delete(tmp_path: Path) -> None:
    meta = {
        "PayScaleType": _meta(
            _f("code", True),
            _f("payScaleType", True),
            _f("country", True),
            _f("externalName_defaultValue"),
        ),
        "PayScaleArea": _meta(
            _f("code", True),
            _f("payScaleArea", True),
            _f("country", True),
            _f("externalName_defaultValue"),
        ),
        "PayScaleGroup": _meta(
            _f("code", True),
            _f("payScaleGroup", True),
            _f("country", True),
            _f("payScaleArea", kind="navigation"),
            _f("payScaleType", kind="navigation"),
            _f("externalName_defaultValue"),
        ),
        "PayScaleLevel": _meta(
            _f("code", True),
            _f("effectiveStartDate", True),
            _f("payScaleLevel", True),
            _f("payScaleGroup", kind="navigation"),
            _f("nextPayScaleLevel", kind="navigation"),
            _f("externalName_defaultValue"),
        ),
        "PayScalePayComponent": _meta(
            _f("PayScaleLevel_code", True),
            _f("PayScaleLevel_effectiveStartDate", True),
            _f("code", True),
            _f("amount"),
            _f("currency"),
            _f("frequency"),
        ),
        "FOPayComponent": _meta(
            _f("externalCode", True), _f("startDate", True), _f("status", True)
        ),
        "FOFrequency": _meta(_f("externalCode", True)),
    }
    sf = ExtendedSF(
        [
            {
                "entity": "FOPayComponent",
                "externalCode": "S100",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {"entity": "FOFrequency", "externalCode": "MON"},
        ]
    )
    records = [
        fp.Record(
            SPECS["PayScalePayComponent"],
            "pc.csv",
            {
                "PayScaleLevel_code": "KOR/A1/01/G1/00",
                "PayScaleLevel_effectiveStartDate": "1900-01-01",
                "code": "S100",
                "amount": "100.50",
                "currency.code": "KRW",
                "frequency.externalCode": "MON",
            },
        ),
        fp.Record(
            SPECS["PayScaleLevel"],
            "lvl.csv",
            {
                "code": "KOR/A1/01/G1/00",
                "effectiveStartDate": "1900-01-01",
                "payScaleLevel": "00",
                "payScaleGroup": "KOR/A1/01/G1",
                "nextPayScaleLevel.code": "KOR/A1/01/G1/01",
                "externalName.defaultValue": "Level 0",
            },
        ),
        fp.Record(
            SPECS["PayScaleLevel"],
            "lvl.csv",
            {
                "code": "KOR/A1/01/G1/01",
                "effectiveStartDate": "1900-01-01",
                "payScaleLevel": "01",
                "payScaleGroup": "KOR/A1/01/G1",
                "externalName.defaultValue": "Level 1",
            },
        ),
        fp.Record(
            SPECS["PayScaleGroup"],
            "grp.csv",
            {
                "code": "KOR/A1/01/G1",
                "payScaleGroup": "G1",
                "country.code": "KOR",
                "payScaleArea": "KOR/A1",
                "payScaleType": "KOR/01",
                "externalName.defaultValue": "Group 1",
            },
        ),
        fp.Record(
            SPECS["PayScaleArea"],
            "area.csv",
            {
                "code": "KOR/A1",
                "payScaleArea": "A1",
                "country.code": "KOR",
                "externalName.defaultValue": "Area 1",
            },
        ),
        fp.Record(
            SPECS["PayScaleType"],
            "type.csv",
            {
                "code": "KOR/01",
                "payScaleType": "01",
                "country.code": "KOR",
                "externalName.defaultValue": "Type 1",
            },
        ),
    ]
    planned = fp.plan(records, sf, meta)
    assert all(r.status == fp.CREATE for r in planned), [
        (r.code, r.status, r.problems) for r in planned
    ]
    # Next level (01) must precede level pointing to it (00)
    codes_order = [r.code for r in planned]
    assert codes_order.index("KOR/A1/01/G1/01") < codes_order.index("KOR/A1/01/G1/00")
    approved = {r.key: r.fingerprint for r in planned}
    res = fp.send_approved(
        records,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved=approved,
        folder=tmp_path,
    )
    assert res["ok"] is True, res["results"]
    assert res["sent"] == 6

    # Composite child with mismatched date must be held
    bad_pc = fp.Record(
        SPECS["PayScalePayComponent"],
        "pc.csv",
        {
            "PayScaleLevel_code": "KOR/A1/01/G1/00",
            "PayScaleLevel_effectiveStartDate": "2026-01-01",
            "code": "S200",
            "amount": "50",
            "currency.code": "KRW",
        },
    )
    (bad_plan,) = fp.plan([bad_pc], sf, meta)
    assert bad_plan.status == fp.BLOCKED
    assert "no active record starting on 2026-01-01" in " ".join(bad_plan.problems)

    # Reverse removal encodes '/' as '%2F'
    rem_targets = [
        fp.RemoveTarget(SPECS["PayScaleType"], "KOR/01", DAY, "Type 1"),
        fp.RemoveTarget(SPECS["PayScaleArea"], "KOR/A1", DAY, "Area 1"),
        fp.RemoveTarget(SPECS["PayScaleGroup"], "KOR/A1/01/G1", DAY, "Group 1"),
        fp.RemoveTarget(SPECS["PayScaleLevel"], "KOR/A1/01/G1/01", DAY, "Level 1"),
        fp.RemoveTarget(SPECS["PayScaleLevel"], "KOR/A1/01/G1/00", DAY, "Level 0"),
        fp.RemoveTarget(SPECS["PayScalePayComponent"], "KOR/A1/01/G1/00|S100", DAY, "S100"),
    ]
    rem_plan = fp.plan_remove(rem_targets, sf, meta)
    assert all(item["status"] == fp.REMOVE for item in rem_plan), rem_plan
    rem_res = fp.remove_approved(
        rem_targets,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved={i["key"]: i["fingerprint"] for i in rem_plan},
        folder=tmp_path,
    )
    assert rem_res["ok"] is True, rem_res["results"]
    assert rem_res["removed"] == 6
    assert any("KOR%2F01" in uri for uri in sf.deletes)
    assert any("PayScaleLevel_code='KOR%2FA1%2F01%2FG1%2F00'" in uri for uri in sf.deletes)


def test_job_code_references_and_job_country_composite(tmp_path: Path) -> None:
    meta = {
        "FOJobCode": _meta(
            _f("externalCode", True),
            _f("startDate", True),
            _f("status", True),
            _f("name_defaultValue"),
            _f("grade"),
            _f("jobFunction"),
            _f("cust_jobsubfunction", kind="navigation"),
        ),
        "JobClassificationCountry": _meta(
            _f("JobClassification_externalCode", True),
            _f("JobClassification_effectiveStartDate", True),
            _f("country", True),
        ),
    }
    sf = ExtendedSF(
        [
            {
                "entity": "FOPayGrade",
                "externalCode": "G1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FOJobFunction",
                "externalCode": "JF1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "cust_jobSubFunction",
                "externalCode": "JSF1",
                "effectiveStartDate": DAY,
                "mdfSystemEffectiveEndDate": "9999-12-31",
                "mdfSystemStatus": "A",
            },
        ]
    )
    records = [
        fp.Record(
            SPECS["JobClassificationCountry"],
            "jc_c.csv",
            {
                "JobClassification_externalCode": "JC100",
                "JobClassification_effectiveStartDate": "1900-01-01",
                "country.code": "AUS",
            },
        ),
        fp.Record(
            SPECS["FOJobCode"],
            "jc.csv",
            {
                "externalCode": "JC100",
                "effectiveStartDate": "1900-01-01",
                "effectiveStatus": "A",
                "name.defaultValue": "Sales Lead",
                "payGrade.externalCode": "G1",
                "jobFunction.externalCode": "JF1",
                "cust_jobSubFunction.externalCode": "JSF1",
            },
        ),
    ]
    planned = fp.plan(records, sf, meta)
    assert [r.spec.entity for r in planned] == ["FOJobCode", "JobClassificationCountry"]
    assert all(r.status == fp.CREATE for r in planned), [(r.code, r.problems) for r in planned]
    res = fp.send_approved(
        records,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved={r.key: r.fingerprint for r in planned},
        folder=tmp_path,
    )
    assert res["ok"] is True, res["results"]
    rem_targets = [
        fp.RemoveTarget(SPECS["FOJobCode"], "JC100", DAY, "Sales Lead"),
        fp.RemoveTarget(SPECS["JobClassificationCountry"], "JC100|AUS", DAY, "AUS"),
    ]
    rem_plan = fp.plan_remove(rem_targets, sf, meta)
    assert [i["entity"] for i in rem_plan] == ["JobClassificationCountry", "FOJobCode"]
    rem_res = fp.remove_approved(
        rem_targets,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved={i["key"]: i["fingerprint"] for i in rem_plan},
        folder=tmp_path,
    )
    assert rem_res["ok"] is True, rem_res["results"]


def test_pay_range_flx_resolution_and_undated_frequency(tmp_path: Path) -> None:
    meta = {
        "FOFrequency": _meta(
            _f("externalCode", True), _f("name_defaultValue"), _f("annualizationFactor")
        ),
        "FOPayRange": _meta(
            _f("externalCode", True),
            _f("startDate", True),
            _f("status", True),
            _f("name_defaultValue"),
            _f("minimumPay"),
            _f("maximumPay"),
            _f("currency"),
            _f("payGradeFlx", kind="navigation"),
            _f("companyFlx", kind="navigation"),
            _f("geozoneFlx", kind="navigation"),
        ),
    }
    sf = ExtendedSF(
        [
            {
                "entity": "FOCompany",
                "externalCode": "3310",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FOPayGrade",
                "externalCode": "GR1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FOGeozone",
                "externalCode": "GZ1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
        ]
    )
    records = [
        fp.Record(
            SPECS["FOFrequency"],
            "freq.csv",
            {"externalCode": "ANN", "name.defaultValue": "Annual", "annualizationFactor": "1"},
        ),
        fp.Record(
            SPECS["FOPayRange"],
            "pr.csv",
            {
                "externalCode": "PR1",
                "start-date": "1900-01-01",
                "status": "A",
                "name.defaultValue": "Range 1",
                "minimumPay": "100",
                "maximumPay": "200",
                "currency.code": "AUD",
                "payGrade.externalCode": "GR1",
                "LegalEntity.externalCode": "3310",
                "geozone.externalCode": "GZ1",
            },
        ),
    ]
    planned = fp.plan(records, sf, meta)
    assert all(r.status == fp.CREATE for r in planned), [(r.code, r.problems) for r in planned]
    res = fp.send_approved(
        records,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved={r.key: r.fingerprint for r in planned},
        folder=tmp_path,
    )
    assert res["ok"] is True, res["results"]
    assert res["sent"] == 2


def test_allow_updates_diffs_fields_preserves_multi_parents_and_adds_slice(tmp_path: Path) -> None:
    meta = {
        "FODivision": _fo("cust_BusinessUnit", "parent"),
    }
    sf = ExtendedSF(
        [
            {
                "entity": "FOBusinessUnit",
                "externalCode": "BU1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FOBusinessUnit",
                "externalCode": "BU2",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FODivision",
                "externalCode": "D1",
                "startDate": DAY,
                "endDate": "2025-12-31",
                "status": "A",
                "name_defaultValue": "Old Name",
                "description_defaultValue": "Keep me",
                "cust_BusinessUnit": {
                    "__metadata": {
                        "uri": "FOBusinessUnit(externalCode='BU1',startDate=datetime'1900-01-01T00:00:00')"
                    }
                },
            },
            {
                "entity": "FODivision",
                "externalCode": "D2",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
                "name_defaultValue": "Same",
                "cust_BusinessUnit": {"externalCode": "BU1"},
            },
        ]
    )

    def smart_post(endpoint: str, rows: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
        assert endpoint == "upsert?purgeType=incremental"
        for payload in rows:
            entity = payload["__metadata"]["uri"].split("(")[0]
            sf.posts.append((entity, payload))
            from datetime import UTC, datetime

            ms = int(re.search(r"-?\d+", payload["startDate"]).group(0))
            day = datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d")
            existing = next(
                (
                    r
                    for r in sf.rows
                    if r["entity"] == entity
                    and r.get("externalCode") == payload["externalCode"]
                    and r.get("startDate") == day
                ),
                None,
            )
            if existing:
                existing.update({k: v for k, v in payload.items() if k != "__metadata"})
                existing["startDate"] = day
            else:
                sf.rows.append({**payload, "entity": entity, "startDate": day})
        return 200, {"d": [{"status": "OK"} for _ in rows]}

    sf.post = smart_post  # type: ignore[method-assign]

    records = [
        _rec("FODivision", "D1", "BU2", name="New Name"),
        _rec("FODivision", "D2", "BU1", name="Same"),
        fp.Record(
            SPECS["FODivision"],
            "future.csv",
            {
                "externalCode": "D1",
                "effectiveStartDate": "2026-01-01",
                "effectiveStatus": "A",
                "name.defaultValue": "Future Name",
                "cust_BusinessUnit.externalCode": "BU1",
            },
        ),
    ]
    planned = fp.plan(records, sf, meta, allow_updates=True)
    by_code_start = {(r.code, r.start): r for r in planned}
    upd = by_code_start[("D1", DAY)]
    same = by_code_start[("D2", DAY)]
    slc = by_code_start[("D1", "2026-01-01")]

    assert upd.status == fp.UPDATE
    assert upd.action == "update"
    assert same.status == fp.EXISTS
    assert slc.status == fp.NEW_SLICE
    assert slc.action == "new_slice"
    # Existing parent BU1 must be preserved alongside incoming BU2
    assert any("BU1" in n for n in upd.notes)
    sent_bu_uris = [u["__metadata"]["uri"] for u in upd.payload["cust_BusinessUnit"]]
    assert any("BU1" in u for u in sent_bu_uris) and any("BU2" in u for u in sent_bu_uris)
    # Untouched description must not be in the update payload
    assert "description_defaultValue" not in upd.payload

    # Send update and verify read-back
    upd_only = [records[0]]
    approved = {upd.key: upd.fingerprint}
    res = fp.send_approved(
        upd_only,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved=approved,
        folder=tmp_path,
        allow_updates=True,
    )
    assert res["ok"] is True, res["results"]
    assert res["results"][0]["state"] == fp.UPDATED


def test_dynamic_cust_field_and_picklist_resolution() -> None:
    meta = {
        "FOLocation": _meta(
            _f("externalCode", True),
            _f("startDate", True),
            _f("status", True),
            _f("name"),
            _f("companyFlx"),
            _f("businessUnitFlx"),
            _f("addressState", picklist="STATE_PL"),
            _f("cust_siteTier"),
        ),
    }
    picklists = {"state_pl": {"nsw": "NSW", "new south wales": "NSW"}}
    assert (
        fp.unmapped_columns(
            SPECS["FOLocation"],
            {"address.state": "New South Wales", "cust_siteTier": "Tier 1"},
            meta["FOLocation"],
        )
        == []
    )
    sf = ExtendedSF(
        [
            {
                "entity": "FOCompany",
                "externalCode": "LE1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FOBusinessUnit",
                "externalCode": "BU1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
        ]
    )
    good = fp.Record(
        SPECS["FOLocation"],
        "loc.csv",
        {
            "externalCode": "L1",
            "start-date": "1900-01-01",
            "status": "A",
            "name": "Sydney",
            "LegalEntity.externalCode": "LE1",
            "BusinessUnit.externalCode": "BU1",
            "address.state": "New South Wales",
            "cust_siteTier": "Tier 1",
        },
    )
    bad = fp.Record(
        SPECS["FOLocation"],
        "loc.csv",
        {
            "externalCode": "L2",
            "start-date": "1900-01-01",
            "status": "A",
            "name": "Unknown",
            "LegalEntity.externalCode": "LE1",
            "BusinessUnit.externalCode": "BU1",
            "address.state": "Atlantis",
        },
    )
    planned = {r.code: r for r in fp.plan([good, bad], sf, meta, picklists=picklists)}
    assert planned["L1"].status == fp.CREATE
    assert planned["L1"].payload["addressState"] == "NSW"
    assert planned["L1"].payload["cust_siteTier"] == "Tier 1"
    assert any("New South Wales" in n and "NSW" in n for n in planned["L1"].notes)
    assert planned["L2"].status == fp.BLOCKED
    assert any("Atlantis" in p for p in planned["L2"].problems)


def test_continue_on_error_skips_only_failed_branch(tmp_path: Path) -> None:
    meta = {
        "FOBusinessUnit": _fo("cust_legalEntity"),
        "FODivision": _fo("cust_BusinessUnit"),
    }
    sf = ExtendedSF(
        [
            {
                "entity": "FOCompany",
                "externalCode": "LE1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
        ]
    )

    def refuse_bu1(endpoint: str, rows: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
        out = []
        for payload in rows:
            entity = payload["__metadata"]["uri"].split("(")[0]
            sf.posts.append((entity, payload))
            if payload["externalCode"] == "BU1":
                out.append({"status": "ERROR", "message": "Refused BU1"})
            else:
                sf.rows.append({**payload, "entity": entity, "startDate": DAY})
                out.append({"status": "OK"})
        return 200, {"d": out}

    sf.post = refuse_bu1  # type: ignore[method-assign]
    records = [
        _rec("FOBusinessUnit", "BU1", "LE1", name="Bad BU"),
        _rec("FODivision", "D1", "BU1", name="Child of Bad"),
        _rec("FOBusinessUnit", "BU2", "LE1", name="Good BU"),
        _rec("FODivision", "D2", "BU2", name="Child of Good"),
    ]
    planned = fp.plan(records, sf, meta)
    approved = {r.key: r.fingerprint for r in planned}
    res = fp.send_approved(
        records,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved=approved,
        folder=tmp_path,
        continue_on_error=True,
    )
    assert res["ok"] is False
    by_code = {r["code"]: r for r in res["results"]}
    assert by_code["BU1"]["state"] == fp.REFUSED
    assert by_code["D1"]["state"] == fp.NOT_SENT
    assert "parent" in by_code["D1"]["sf_error"].lower()
    assert by_code["BU2"]["state"] == fp.CREATED
    assert by_code["D2"]["state"] == fp.CREATED
    assert "Business Unit|BU1" in res["not_sent_keys"]
    assert "Division|D1" in res["not_sent_keys"]


def test_chunked_leaf_batch_upsert(tmp_path: Path) -> None:
    meta = {
        "FOCostCenter": _meta(
            _f("externalCode", True),
            _f("startDate", True),
            _f("status", True),
            _f("name_defaultValue"),
            _f("legalEntity"),
            _f("cust_BusinessUnit", kind="navigation"),
            _f("cust_BusinessUnitProp", True),
        ),
    }
    sf = ExtendedSF(
        [
            {
                "entity": "FOCompany",
                "externalCode": "LE1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
            {
                "entity": "FOBusinessUnit",
                "externalCode": "BU1",
                "startDate": DAY,
                "endDate": "9999-12-31",
                "status": "A",
            },
        ]
    )
    post_sizes: list[int] = []

    def batch_post(endpoint: str, rows: list[dict[str, Any]]) -> tuple[int, dict[str, Any]]:
        assert endpoint == "upsert?purgeType=incremental"
        post_sizes.append(len(rows))
        for payload in rows:
            entity = payload["__metadata"]["uri"].split("(")[0]
            sf.posts.append((entity, payload))
            sf.rows.append({**payload, "entity": entity, "startDate": DAY})
        return 200, {"d": [{"status": "OK"} for _ in rows]}

    sf.post = batch_post  # type: ignore[method-assign]
    records = [
        fp.Record(
            SPECS["FOCostCenter"],
            "cc.csv",
            {
                "externalCode": f"CC{i}",
                "effectiveStartDate": "1900-01-01",
                "effectiveStatus": "A",
                "name.defaultValue": f"Cost {i}",
                "legalEntity.externalCode": "LE1",
                "cust_BusinessUnit.externalCode": "BU1",
            },
        )
        for i in range(1, 5)
    ]
    planned = fp.plan(records, sf, meta)
    approved = {r.key: r.fingerprint for r in planned}
    res = fp.send_approved(
        records,
        client=sf,
        meta=meta,
        company_id="TEST",
        confirm_instance="TEST",
        approved=approved,
        folder=tmp_path,
        batch_size=20,
    )
    assert res["ok"] is True, res["results"]
    assert res["sent"] == 4
    assert post_sizes == [4]
