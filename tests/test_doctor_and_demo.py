"""Unit tests for sf doctor diagnostics and sf demo pack generation."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from sapsf_shared.cli import main as cli_main
from sapsf_shared.doctor import format_doctor_text, run_doctor


def test_run_doctor_against_synthetic_workspace(tmp_path: Path) -> None:
    shared_src = tmp_path / "_shared" / "src"
    shared_src.mkdir(parents=True)
    report = run_doctor(sapsf_root=tmp_path)
    assert report["ok"] is False
    assert report["summary"]["failed"] == 12
    text = format_doctor_text(report)
    assert "SAP SF Studio Doctor" in text
    assert "sf-scope-prep" in text


def test_cli_doctor_json_on_real_workspace(capsys: pytest.CaptureFixture[str]) -> None:
    sapsf_root = Path(__file__).resolve().parents[2]
    rc = cli_main(["doctor", "--json", "--sapsf-root", str(sapsf_root)])
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["ok"] is True, out
    assert rc == 0
    assert len(data["tools"]) == 12


def test_cli_demo_creates_valid_pack(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_dir = tmp_path / "demo"
    rc = cli_main(["demo", "--out-dir", str(out_dir)])
    assert rc == 0
    printed = capsys.readouterr().out
    assert "demo_engagement_pack.zip" in printed
    for fname in (
        "demo_engagement_pack.zip",
        "executive-dossier.html",
        "action-workbook.xlsx",
        "assurance.sapsf-v1.json",
        "manifest.json",
    ):
        assert (out_dir / fname).is_file(), fname
    with zipfile.ZipFile(out_dir / "demo_engagement_pack.zip") as zf:
        assert "manifest.json" in zf.namelist()
