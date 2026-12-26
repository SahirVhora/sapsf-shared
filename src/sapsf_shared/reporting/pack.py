"""4-Artifact Client Engagement Pack (.zip) builder with SHA-256 manifest."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sapsf_shared.reporting.excel import render_action_workbook_xlsx
from sapsf_shared.reporting.html_dossier import render_executive_dossier_html
from sapsf_shared.reporting.sanitize import assert_safe_assurance_document

PACK_SCHEMA = "sapsf-engagement-pack/v1"
_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _safe_stem(value: str, fallback: str = "pack") -> str:
    cleaned = _SAFE_NAME_RE.sub("-", (value or "").strip()).strip("-._")
    return cleaned[:64] or fallback


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class EngagementPack:
    """Bundled 4-artifact client deliverable ready for download or archive."""

    zip_bytes: bytes
    filename: str
    manifest: dict[str, Any]
    dossier_html: str
    workbook_xlsx: bytes
    assurance_json: str


def build_engagement_pack(
    document: dict[str, Any],
    *,
    extras: dict[str, bytes] | None = None,
    subtitle: str = "",
) -> EngagementPack:
    """Build a tamper-evident 4-artifact Engagement Pack ``.zip``."""
    assert_safe_assurance_document(document)

    assurance_json = json.dumps(document, indent=2, sort_keys=True) + "\n"
    assurance_bytes = assurance_json.encode("utf-8")
    dossier_html = render_executive_dossier_html(document, subtitle=subtitle, standalone=True)
    dossier_bytes = dossier_html.encode("utf-8")
    workbook_xlsx = render_action_workbook_xlsx(document)

    entries: list[tuple[str, str, bytes]] = [
        ("executive-dossier.html", "text/html; charset=utf-8", dossier_bytes),
        (
            "action-workbook.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            workbook_xlsx,
        ),
        ("assurance.sapsf-v1.json", "application/json; charset=utf-8", assurance_bytes),
    ]
    for raw_name, payload in sorted((extras or {}).items()):
        base = _safe_stem(Path(raw_name).name, "extra.bin")
        entries.append((f"extras/{base}", "application/octet-stream", payload))

    artifacts = [
        {
            "filename": fname,
            "media_type": mtype,
            "bytes": len(data),
            "sha256": _sha256(data),
        }
        for fname, mtype, data in entries
    ]
    manifest: dict[str, Any] = {
        "schema": PACK_SCHEMA,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "tool": document["run"]["tool"],
        "tool_version": document["run"]["tool_version"],
        "run_id": document["run"]["id"],
        "engagement": {
            "id": document["engagement"]["id"],
            "name": document["engagement"]["name"],
            "client_alias": document["engagement"]["client_alias"],
        },
        "status": document["summary"]["status"],
        "pii_redacted": True,
        "artifacts": artifacts,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, _, data in entries:
            zf.writestr(fname, data)
        zf.writestr("manifest.json", manifest_bytes)

    tool_stem = _safe_stem(document["run"]["tool"], "sapsf-tool")
    run_stem = _safe_stem(document["run"]["id"], "run")
    return EngagementPack(
        zip_bytes=buf.getvalue(),
        filename=f"{tool_stem}_{run_stem}_engagement_pack.zip",
        manifest=manifest,
        dossier_html=dossier_html,
        workbook_xlsx=workbook_xlsx,
        assurance_json=assurance_json,
    )
