"""Unit tests for sf doctor diagnostics and sf demo pack generation."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from sapsf_shared.cli import main as cli_main
from sapsf_shared.doctor import format_doctor_text, run_doctor
from sapsf_shared.ui.registry import STUDIO_TOOLS


def test_run_doctor_against_synthetic_workspace(tmp_path: Path) -> None:
    shared_src = tmp_path / "_shared" / "src"
    shared_src.mkdir(parents=True)
    report = run_doctor(sapsf_root=tmp_path)
    assert report["ok"] is False
    assert report["summary"]["failed"] == 12
    text = format_doctor_text(report)
    assert "SAP SF Studio Doctor" in text
    assert "sf-scope-prep" in text


def test_cli_doctor_json_on_synthetic_healthy_workspace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shared_src = tmp_path / "_shared" / "src"
    shared_src.mkdir(parents=True)
    for tool in STUDIO_TOOLS:
        tool_dir = tmp_path / tool.repo_dir
        py_bin = tool_dir / ".venv" / "bin" / "python"
        py_bin.parent.mkdir(parents=True)
        py_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        py_bin.chmod(0o755)
        site_pkgs = tool_dir / ".venv" / "lib" / "python3.11" / "site-packages"
        site_pkgs.mkdir(parents=True)
        (site_pkgs / "_editable_impl_sapsf_shared.pth").write_text(
            str(shared_src) + "\n", encoding="utf-8"
        )
    rc = cli_main(["doctor", "--json", "--sapsf-root", str(tmp_path)])
    out = capsys.readouterr().out
    data = json.loads(out)
    assert rc == 0, out
    assert data["ok"] is True, out
    assert len(data["tools"]) == 12


def test_cli_doctor_json_on_real_workspace(capsys: pytest.CaptureFixture[str]) -> None:
    sapsf_root = Path(__file__).resolve().parents[2]
    if not (sapsf_root / "sf-scope-prep").is_dir():
        pytest.skip("Standalone checkout without sibling Studio repos")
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
