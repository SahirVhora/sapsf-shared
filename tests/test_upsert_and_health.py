"""Tests for SFClient.get_count, AuthConfig.with_timeout, upsert helpers, and ServerHealth."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from sapsf_shared import (
    NOT_SAVED_MESSAGE,
    UNCONFIRMED_PREFIX,
    UPSERT_TIMEOUT_SEC,
    AuthConfig,
    ServerHealth,
    SFClient,
    SFClientError,
    code_fingerprint,
    is_production_tenant,
    parse_upsert_response,
    sdk_problem,
    with_timeout,
)


def _make_client() -> SFClient:
    auth = AuthConfig(
        base_url="https://api.example.invalid",
        company_id="TESTCO",
        auth_type="basic",
        username="svc",
        password="not-a-real-value",  # pragma: allowlist secret
    )
    return SFClient(auth)


def test_auth_with_timeout_method_and_helper() -> None:
    base = AuthConfig(
        base_url="https://api.example.invalid",
        company_id="TESTCO",
        username="svc",
        password="not-a-real-value",  # pragma: allowlist secret
        timeout_sec=30,
    )
    updated_method = base.with_timeout(UPSERT_TIMEOUT_SEC)
    updated_helper = with_timeout(base, 0)

    assert base.timeout_sec == 30
    assert updated_method.timeout_sec == 300
    assert updated_helper.timeout_sec == 1


def test_get_count_parses_bom_and_passes_filter() -> None:
    client = _make_client()
    mock_resp = SimpleNamespace(status_code=200, text="\ufeff 42 \n", headers={})
    client._request_with_retry = MagicMock(return_value=mock_resp)  # type: ignore[method-assign]

    count = client.get_count(
        "FODivision", filter_expr="status eq 'A'", params={"asOfDate": "2026-01-01"}
    )

    assert count == 42
    args, kwargs = client._request_with_retry.call_args
    assert args[0] == "GET"
    assert args[1].endswith("/odata/v2/FODivision/$count")
    assert kwargs["params"] == {"asOfDate": "2026-01-01", "$filter": "status eq 'A'"}


def test_get_count_raises_on_non_integer_and_http_error() -> None:
    client = _make_client()
    client._request_with_retry = MagicMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(status_code=200, text="<html>oops</html>", headers={})
    )
    with pytest.raises(SFClientError, match="Non-integer"):
        client.get_count("User")

    client._request_with_retry = MagicMock(  # type: ignore[method-assign]
        return_value=SimpleNamespace(status_code=403, text="Forbidden", headers={})
    )
    with pytest.raises(SFClientError, match="Access denied"):
        client.get_count("User")


def test_parse_upsert_response_variants() -> None:
    body = {
        "d": [
            {"status": "OK", "message": ""},
            {"status": "SUCCESS", "message": "ignored"},
            {"status": "WARNING", "message": "minor note"},
            {"status": "ACCEPTED", "message": "rolled back"},
            {"status": "", "message": ""},
            {"status": "ERROR", "message": "invalid field"},
        ]
    }
    out = parse_upsert_response(200, body, 6)
    assert out == [
        ("OK", ""),
        ("OK", ""),
        ("WARNING", "minor note"),
        ("NOT_SAVED", NOT_SAVED_MESSAGE),
        ("UNCONFIRMED", UNCONFIRMED_PREFIX + "SF gave this row no status."),
        ("ERROR", "invalid field"),
    ]

    # Single dict wrapped in d.results
    assert parse_upsert_response(200, {"d": {"results": [{"status": "OK"}]}}, 1) == [("OK", "")]
    # Single dict with status directly under d
    assert parse_upsert_response(200, {"d": {"status": "WARNING", "message": "careful"}}, 1) == [
        ("WARNING", "careful")
    ]
    # Mismatched count on 200 -> UNCONFIRMED
    short = parse_upsert_response(200, {"d": [{"status": "OK"}]}, 2)
    assert len(short) == 2
    assert all(st == "UNCONFIRMED" and "1 of 2" in msg for st, msg in short)
    # Non-2xx error payload
    err = parse_upsert_response(400, {"error": {"message": {"value": "bad request"}}}, 2)
    assert err == [("ERROR", "bad request"), ("ERROR", "bad request")]
    # Empty batch
    assert parse_upsert_response(200, {}, 0) == []


def test_is_production_tenant() -> None:
    assert is_production_tenant("PROD") is True
    assert is_production_tenant("myco_prd", "https://api.sapsf.eu") is True
    assert is_production_tenant("live-eu") is True
    assert is_production_tenant("T5", "T5_TEST", "https://api55.sapsf.eu") is False
    assert is_production_tenant("", "   ") is False


def test_server_health_detects_changes_and_checks_sdk(tmp_path: Path) -> None:
    src = tmp_path / "app.py"
    src.write_text("x = 1\n", encoding="utf-8")
    ignored = tmp_path / "__pycache__"
    ignored.mkdir()
    (ignored / "app.cpython-314.pyc").write_bytes(b"123")

    health = ServerHealth(tmp_path)
    st1 = health.status()
    assert st1["code_changed"] is False
    assert st1["sdk_problem"] == ""
    assert st1["asset_version"] == health.started_with[:12]
    assert sdk_problem() == ""

    # Change size + bump mtime explicitly
    src.write_text("x = 12345\n", encoding="utf-8")
    old_stat = src.stat()
    os.utime(src, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))
    st2 = health.status()
    assert st2["code_changed"] is True
    assert code_fingerprint(tmp_path) != health.started_with
