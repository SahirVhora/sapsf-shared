"""Unit tests for sapsf_shared.reporting — sanitization, Excel, HTML dossier, pack, /packs."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import openpyxl
import pytest

from sapsf_shared.assurance import AssuranceValidationError
from sapsf_shared.cli import main as cli_main
from sapsf_shared.reporting import (
    PACK_SCHEMA,
    assert_safe_assurance_document,
    build_assurance_document,
    build_engagement_pack,
    redact_sensitive_text,
    render_action_workbook_xlsx,
    render_executive_dossier_html,
    sample_assurance_document,
    sanitize_excel_cell,
)
from sapsf_shared.reporting.excel import _extract_tabs, _render_stdlib_xlsx
from sapsf_shared.ui import create_studio_app


@pytest.fixture
def isolated_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ctx_file = tmp_path / "studio_context.json"
    monkeypatch.setenv("SAPSF_STUDIO_CONTEXT", str(ctx_file))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return ctx_file


def test_sanitize_excel_cell_neutralizes_formulas() -> None:
    assert sanitize_excel_cell("=SUM(A1:A5)") == "'=SUM(A1:A5)"
    assert sanitize_excel_cell("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert sanitize_excel_cell("-1+1") == "'-1+1"
    assert sanitize_excel_cell("@SUM(1,2)") == "'@SUM(1,2)"
    assert sanitize_excel_cell("  =1+1") == "'  =1+1"
    assert sanitize_excel_cell(42) == 42
    assert sanitize_excel_cell(3.14) == 3.14
    assert sanitize_excel_cell("Safe text") == "Safe text"


def test_redact_and_block_sensitive_values(isolated_ctx: Path) -> None:
    assert "[REDACTED_EMAIL]" in redact_sensitive_text("Contact jane.doe@acme.example")
    assert "[REDACTED_CREDENTIAL]" in redact_sensitive_text(
        "Authorization: Bearer abcdef1234567890"
    )

    doc = sample_assurance_document()
    assert_safe_assurance_document(doc)

    bad = json.loads(json.dumps(doc))
    bad["findings"][0]["description"] = "Leak jane.doe@acme.example"
    with pytest.raises(AssuranceValidationError, match="forbidden"):
        assert_safe_assurance_document(bad)


def test_builder_normalizes_and_computes_status(isolated_ctx: Path) -> None:
    doc = build_assurance_document(
        tool="sf-test-tool",
        tool_version="0.1.0",
        run_id="run_001",
        records_assessed=10,
        findings=[
            {
                "id": "F1",
                "severity": "WARNING",
                "title": "Warn owner bob@example.com",
                "description": "=HYPERLINK('evil')",
            }
        ],
        actions=[{"id": "A1", "title": "Fix", "priority": "P1", "finding_refs": ["F1"]}],
        tenant_alias="preview-eu10",
    )
    assert doc["summary"]["status"] == "attention_required"
    assert doc["summary"]["by_severity"] == {"high": 1}
    assert "bob@example.com" not in doc["findings"][0]["title"]
    assert "***masked***" in doc["run"]["tenant"]
    assert doc["findings"][0]["action_refs"] == ["a1"]
    assert_safe_assurance_document(doc)


def test_executive_dossier_html_is_offline_and_escaped(isolated_ctx: Path) -> None:
    doc = sample_assurance_document()
    doc["findings"][0]["title"] = "<script>alert(1)</script> Pay mismatch"
    standalone = render_executive_dossier_html(doc, subtitle="Wave 2 Gate", standalone=True)
    assert "<script>alert(1)</script>" not in standalone
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in standalone
    assert "cdn.jsdelivr.net" not in standalone
    assert "fonts.googleapis.com" not in standalone
    assert "Print / Save as PDF" in standalone

    fragment = render_executive_dossier_html(doc, standalone=False)
    assert "<script" not in fragment.lower()
    assert 'style="' not in fragment.lower()
    assert "Fix First" in fragment


def test_excel_workbook_openpyxl_and_stdlib_fallback(isolated_ctx: Path) -> None:
    doc = sample_assurance_document()
    doc["findings"][0]["title"] = "=SUM(A1:A2) formula test"

    for label, blob in (
        ("openpyxl", render_action_workbook_xlsx(doc)),
        ("stdlib", _render_stdlib_xlsx(_extract_tabs(doc))),
    ):
        wb = openpyxl.load_workbook(io.BytesIO(blob))
        assert wb.sheetnames == [
            "Executive Summary",
            "Fix First (P0-P1)",
            "All Findings",
            "Run Provenance",
        ], label
        ws_all = wb["All Findings"]
        titles = [ws_all.cell(row=r, column=8).value for r in range(2, ws_all.max_row + 1)]
        assert any(str(t).startswith("'=SUM(A1:A2)") for t in titles), label


def test_engagement_pack_zip_and_sha256_manifest(isolated_ctx: Path) -> None:
    doc = sample_assurance_document()
    pack = build_engagement_pack(doc, extras={"source.txt": b"extra evidence"})
    assert pack.manifest["schema"] == PACK_SCHEMA
    assert pack.manifest["pii_redacted"] is True
    assert pack.filename.endswith("_engagement_pack.zip")

    with zipfile.ZipFile(io.BytesIO(pack.zip_bytes)) as zf:
        names = set(zf.namelist())
        assert {
            "executive-dossier.html",
            "action-workbook.xlsx",
            "assurance.sapsf-v1.json",
            "manifest.json",
            "extras/source.txt",
        }.issubset(names)
        manifest = json.loads(zf.read("manifest.json"))
        for entry in manifest["artifacts"]:
            raw = zf.read(entry["filename"])
            assert len(raw) == entry["bytes"]
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]


def test_studio_packs_routes_and_cli(isolated_ctx: Path, tmp_path: Path) -> None:
    app = create_studio_app(sapsf_root=tmp_path, studio_port=5098)
    client = app.test_client()

    page = client.get("/packs")
    assert page.status_code == 200
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    assert "<script>" not in page.get_data(as_text=True).lower()

    preview = client.get("/packs/sample/preview")
    assert preview.status_code == 200
    assert "script-src 'self'" in preview.headers["Content-Security-Policy"]
    assert b"Fix First" in preview.data

    assert client.get("/packs/sample/zip").status_code == 200
    assert client.get("/packs/sample/xlsx").status_code == 200
    assert client.get("/packs/sample/html").status_code == 200
    assert client.get("/packs/sample/json").status_code == 200

    # CSRF enforced on upload endpoint
    assert client.post("/packs/build").status_code == 403
    with client.session_transaction() as sess:
        csrf = sess["csrf_token"]
    doc_bytes = json.dumps(sample_assurance_document()).encode("utf-8")
    built = client.post(
        "/packs/build",
        data={
            "csrf_token": csrf,
            "format": "zip",
            "assurance_file": (io.BytesIO(doc_bytes), "run.json"),
        },
        content_type="multipart/form-data",
    )
    assert built.status_code == 200
    assert built.mimetype == "application/zip"

    src_json = tmp_path / "demo.json"
    src_json.write_bytes(doc_bytes)
    out_zip = tmp_path / "out_pack.zip"
    assert cli_main(["pack", "build", str(src_json), "--out", str(out_zip)]) == 0
    assert out_zip.exists()
    with zipfile.ZipFile(out_zip) as zf:
        assert "manifest.json" in zf.namelist()
