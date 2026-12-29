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
