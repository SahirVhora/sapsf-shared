"""Workspace health diagnostics for SAP SF Studio and flagship tools."""

from __future__ import annotations

import importlib.util
import os
import socket
import stat
import sys
from pathlib import Path
from typing import Any

from sapsf_shared.ui.registry import STUDIO_TOOLS
from sapsf_shared.ui.studio_context import context_path


def _default_sapsf_root() -> Path:
    # _shared/src/sapsf_shared/doctor.py -> parents[3] == sapsf/
    return Path(__file__).resolve().parents[3]


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _shared_link_ok(venv_python: Path, expected_src: Path) -> bool:
    site_packages_dirs = list((venv_python.parent.parent / "lib").glob("python*/site-packages"))
    target = str(expected_src)
    for sp in site_packages_dirs:
        for pth in sp.glob("*.pth"):
            content = pth.read_text(encoding="utf-8", errors="ignore")
            if target in content:
                return True
    return False


def _shared_version() -> str:
    try:
        from importlib.metadata import version

        return version("sapsf-shared")
    except Exception:
        return "0.3.0"


def run_doctor(sapsf_root: Path | None = None, *, check_ports: bool = False) -> dict[str, Any]:
    """Inspect local Studio prerequisites, permissions, and all 12 registered tools."""
    root = (sapsf_root or _default_sapsf_root()).resolve()
    expected_shared_src = (root / "_shared" / "src").resolve()
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    # Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    add("python", "pass", f"Python {py_ver}")

    # Core packages
    for pkg, level in (("flask", "fail"), ("openpyxl", "warn")):
        if importlib.util.find_spec(pkg) is not None:
            add(f"pkg:{pkg}", "pass", f"{pkg} available")
        else:
            add(f"pkg:{pkg}", level, f"{pkg} not installed (stdlib fallback active for xlsx)")

    # Unique Studio ports
    ports = [t.port for t in STUDIO_TOOLS]
    if len(ports) == len(set(ports)):
        add("registry:ports", "pass", f"{len(STUDIO_TOOLS)} unique loopback ports registered")
    else:
        add("registry:ports", "fail", "Duplicate port detected in STUDIO_TOOLS")

    # Context file permissions
    ctx_file = context_path()
    if ctx_file.exists():
        mode = stat.S_IMODE(os.stat(ctx_file).st_mode)
        if mode & 0o077 == 0:
            add("studio_context", "pass", f"{ctx_file} mode {oct(mode)}")
        else:
            add("studio_context", "warn", f"{ctx_file} mode {oct(mode)} (expected 0o600)")
    else:
        add("studio_context", "pass", f"Default context (not yet written: {ctx_file})")

    tools_report: list[dict[str, Any]] = []
    for tool in STUDIO_TOOLS:
        repo_path = root / tool.repo_dir
        venv_py = repo_path / ".venv" / "bin" / "python"
        repo_ok = repo_path.is_dir()
        venv_ok = venv_py.is_file()
        shared_ok = venv_ok and _shared_link_ok(venv_py, expected_shared_src)
        status = "pass" if (repo_ok and venv_ok and shared_ok) else "fail"
        notes: list[str] = []
        if not repo_ok:
            notes.append("missing repo dir")
        if not venv_ok:
            notes.append("missing .venv")
        if venv_ok and not shared_ok:
            notes.append("sapsf_shared not linked editably")
        entry: dict[str, Any] = {
            "id": tool.id,
            "name": tool.name,
            "phase": tool.phase,
            "port": tool.port,
            "status": status,
            "repo_exists": repo_ok,
            "venv_exists": venv_ok,
            "shared_linked": shared_ok,
            "detail": "; ".join(notes) if notes else "healthy",
        }
        if check_ports:
            entry["listening"] = _port_open(tool.port)
        tools_report.append(entry)
        add(f"tool:{tool.id}", status, entry["detail"])

    passed = sum(1 for c in checks if c["status"] == "pass")
    warnings = sum(1 for c in checks if c["status"] == "warn")
    failed = sum(1 for c in checks if c["status"] == "fail")

    return {
        "ok": failed == 0,
        "sapsf_root": str(root),
        "python": py_ver,
        "sapsf_shared_version": _shared_version(),
        "summary": {"passed": passed, "warnings": warnings, "failed": failed},
        "checks": checks,
        "tools": tools_report,
    }


def format_doctor_text(report: dict[str, Any]) -> str:
    """Format a doctor report dict as a concise terminal status table."""
    lines = [
        f"SAP SF Studio Doctor — sapsf-shared v{report['sapsf_shared_version']}",
        f"Workspace: {report['sapsf_root']}",
        f"Python:    {report['python']}",
        "",
        "Environment Checks:",
    ]
    for chk in report["checks"]:
        if chk["name"].startswith("tool:"):
            continue
        mark = {"pass": "OK  ", "warn": "WARN", "fail": "FAIL"}.get(chk["status"], chk["status"])
        lines.append(f"  [{mark}] {chk['name']}: {chk['detail']}")

    lines.append("")
    lines.append("Registered Studio Tools (12):")
    for tool in report["tools"]:
        mark = "OK  " if tool["status"] == "pass" else "FAIL"
        port_note = ""
        if "listening" in tool:
            port_note = " (listening)" if tool["listening"] else " (stopped)"
        lines.append(
            f"  [{mark}] {tool['id']:28s} :{tool['port']}  {tool['phase']:8s}  {tool['detail']}{port_note}"
        )

    s = report["summary"]
    lines.append("")
    lines.append(f"Summary: {s['passed']} passed, {s['warnings']} warnings, {s['failed']} failed")
    return "\n".join(lines)
