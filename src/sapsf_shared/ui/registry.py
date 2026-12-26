"""Canonical registry of consolidated SAP SuccessFactors Studio web tools."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Phase = Literal["Discover", "Compare", "Validate", "Cutover", "Govern"]

PHASE_ORDER: tuple[Phase, ...] = (
    "Discover",
    "Compare",
    "Validate",
    "Cutover",
    "Govern",
)


@dataclass(frozen=True)
class SubView:
    """Named navigation tab inside a consolidated tool."""

    label: str
    path: str


@dataclass(frozen=True)
class StudioTool:
    """Metadata and launcher recipe for a single flagship SAP SF web app."""

    id: str
    name: str
    phase: Phase
    port: int
    repo_dir: str
    tagline: str
    sub_views: tuple[SubView, ...]
    dark_compat: bool = True
    entrypoint_kind: str = "app_py"
    module_name: str = ""
    extra_args: tuple[str, ...] = ()

    def base_url(self, port: int | None = None) -> str:
        return f"http://127.0.0.1:{self.port if port is None else port}"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "phase": self.phase,
            "port": self.port,
            "repo_dir": self.repo_dir,
            "tagline": self.tagline,
            "url": self.base_url(),
            "sub_views": [{"label": sv.label, "path": sv.path} for sv in self.sub_views],
        }

    def launch_command(self, sapsf_root: Path, port: int | None = None) -> tuple[list[str], Path]:
        """Return ``(argv, cwd)`` to run this tool locally on loopback."""
        target_port = self.port if port is None else port
        repo_path = sapsf_root / self.repo_dir
        python_bin = repo_path / ".venv" / "bin" / "python"
        py = str(python_bin)

        if self.entrypoint_kind == "app_py":
            return [py, "app.py"], repo_path
        if self.entrypoint_kind == "web_py":
            return [py, "web.py"], repo_path
        if self.entrypoint_kind == "module_port":
            return [
                py,
                "-m",
                self.module_name,
                *self.extra_args,
                "--port",
                str(target_port),
            ], repo_path
        if self.entrypoint_kind == "module_env":
            return [py, "-m", self.module_name, *self.extra_args], repo_path
        if self.entrypoint_kind == "script_py":
            return [py, self.module_name, *self.extra_args], repo_path
        if self.entrypoint_kind == "code_serve":
            return [py, "-c", self.module_name.format(port=target_port)], repo_path
        raise ValueError(f"Unknown entrypoint_kind {self.entrypoint_kind!r} for {self.id}")


STUDIO_TOOLS: tuple[StudioTool, ...] = (
    # Discover
    StudioTool(
        id="sf-scope-prep",
        name="Scope Prep",
        phase="Discover",
        port=5055,
        repo_dir="sf-scope-prep",
        tagline="Workbooks, SEE cascading checks, review centre & run history.",
        sub_views=(
            SubView("Workbook Prep", "/"),
            SubView("SEE Cascading", "/see/"),
            SubView("Review Centre", "/review"),
            SubView("Run History", "/history"),
        ),
        entrypoint_kind="app_py",
    ),
    StudioTool(
        id="sf-ja-retrofit",
        name="JA Retrofit",
        phase="Discover",
        port=8765,
        repo_dir="sf-ja-retrofit",
        tagline="Country Job Architecture retrofit packs and raw catalogue loader.",
        sub_views=(
            SubView("JA Retrofit", "/"),
            SubView("JA Raw", "/ja-raw/"),
        ),
        entrypoint_kind="module_port",
        module_name="sf_ja_retrofit.web",
    ),
    StudioTool(
        id="sf-rule-tester",
        name="Rule Tester",
        phase="Discover",
        port=5060,
        repo_dir="sf-rule-tester",
        tagline="Business rule regression testing and dependency mapping.",
        sub_views=(
            SubView("Rule Tester", "/"),
            SubView("Rule Map", "/map/"),
        ),
        entrypoint_kind="module_env",
        module_name="webapp.app",
    ),
    # Compare
    StudioTool(
        id="sf-config-compare-ec",
        name="Config Compare EC",
        phase="Compare",
        port=5080,
        repo_dir="sf-config-compare-ec",
        tagline="Live EC migration diffs, wave matrix & offline instance compare.",
        sub_views=(
            SubView("Instances", "/"),
            SubView("EC Migration", "/ec-migration"),
            SubView("Offline Compare", "/instance-compare/"),
            SubView("Wave Matrix", "/ec-migration/wave-matrix"),
        ),
        entrypoint_kind="app_py",
    ),
    StudioTool(
        id="sf-foundation-compare",
        name="Foundation Compare",
        phase="Compare",
        port=5056,
        repo_dir="sf-foundation-compare",
        tagline="Read-only MDF vs legacy foundation data assurance comparisons.",
        sub_views=(
            SubView("Connections", "/"),
            SubView("Validation Scope", "/scope"),
            SubView("Run History", "/runs"),
        ),
        entrypoint_kind="app_py",
    ),
    StudioTool(
        id="sf-change-ledger",
        name="Change Ledger",
        phase="Compare",
        port=5075,
        repo_dir="sf-change-ledger",
        tagline="Snapshot diff risk scoring, regression checklists & quick audit.",
        sub_views=(
            SubView("Change Ledger", "/"),
            SubView("Quick Audit", "/audit/"),
        ),
        entrypoint_kind="script_py",
        module_name="web/app.py",
    ),
    StudioTool(
        id="sf-rbp-drift-detector",
        name="RBP Drift Detector",
        phase="Compare",
        port=5200,
        repo_dir="sf-rbp-drift-detector",
        tagline="Role-based permission drift detection and blast-radius analysis.",
        sub_views=(
            SubView("Drift Detector", "/"),
            SubView("Blast Radius", "/blast-radius"),
        ),
        dark_compat=False,
        entrypoint_kind="web_py",
    ),
    # Validate
    StudioTool(
        id="sf-ec-hcm-validator",
        name="EC/HCM Validator",
        phase="Validate",
        port=5050,
        repo_dir="sf-ec-hcm-validator",
        tagline="EC-to-HCM readiness checks, parallel payroll & reconciliation.",
        sub_views=(
            SubView("Validator", "/"),
            SubView("Parallel Payroll", "/parallel-verifier/"),
            SubView("Payroll Reconcile", "/reconcile/"),
        ),
        entrypoint_kind="code_serve",
        module_name=(
            "from sf_validator.web import create_app; "
            "create_app().run(host='127.0.0.1', port={port}, debug=False, use_reloader=False)"
        ),
    ),
    StudioTool(
        id="sf-ec-replication-triage",
        name="Replication Triage",
        phase="Validate",
        port=5118,
        repo_dir="sf-ec-replication-triage",
        tagline="BIB/EC payroll replication error triage and error stitcher.",
        sub_views=(
            SubView("Replication Triage", "/"),
            SubView("Error Stitcher", "/stitcher/"),
        ),
        entrypoint_kind="code_serve",
        module_name=(
            "from pathlib import Path; "
            "from triage.store import Store; "
            "from triage.domain import registry; "
            "from triage.workbench import Workbench; "
            "from triage.web import create_app; "
            "wb = Workbench(Store(Path.home() / '.sapsf' / 'sf-ec-replication-triage', 30), registry(), inline=True); "
            "create_app(wb, port={port}).run(host='127.0.0.1', port={port}, debug=False, use_reloader=False)"
        ),
    ),
    # Cutover
    StudioTool(
        id="sf-cutover-planner",
        name="Cutover Planner",
        phase="Cutover",
        port=5107,
        repo_dir="sf-cutover-planner",
        tagline="Cutover workbooks, holiday impact, digital twin & countdown.",
        sub_views=(
            SubView("Cutover Planner", "/"),
            SubView("Countdown", "/countdown"),
            SubView("Past Plans", "/history"),
        ),
        entrypoint_kind="web_py",
    ),
    StudioTool(
        id="sf-transport-pilot",
        name="Transport Pilot",
        phase="Cutover",
        port=5090,
        repo_dir="sf-transport-pilot",
        tagline="Controlled configuration transport cockpit with audit trail.",
        sub_views=(SubView("Transport Pilot", "/"),),
        dark_compat=False,
        entrypoint_kind="code_serve",
        module_name=(
            "from sftp.webui.app import create_app; "
            "create_app().run(host='127.0.0.1', port={port}, debug=False, use_reloader=False)"
        ),
    ),
    # Govern
    StudioTool(
        id="sf-assurance-control-tower",
        name="Control Tower",
        phase="Govern",
        port=5115,
        repo_dir="sf-assurance-control-tower",
        tagline="G0–G4 assurance gate aggregation across sapsf-assurance/v1 runs.",
        sub_views=(SubView("Control Tower", "/"),),
        entrypoint_kind="module_port",
        module_name="tact",
        extra_args=("serve", "--host", "127.0.0.1"),
    ),
)

_TOOLS_BY_ID: dict[str, StudioTool] = {tool.id: tool for tool in STUDIO_TOOLS}

TOOLS_BY_PHASE: dict[Phase, tuple[StudioTool, ...]] = {
    phase: tuple(tool for tool in STUDIO_TOOLS if tool.phase == phase) for phase in PHASE_ORDER
}


def get_tool(tool_id: str) -> StudioTool | None:
    """Lookup a registered Studio tool by its ID."""
    return _TOOLS_BY_ID.get(tool_id)
