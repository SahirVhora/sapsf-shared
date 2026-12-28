"""Builders for canonical, Control-Tower-safe ``sapsf-assurance/v1`` documents."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any

from sapsf_shared.assurance import (
    ACTION_STATUSES,
    ASSURANCE_SCHEMA,
    EVIDENCE_CLASSIFICATIONS,
    FINDING_STATUSES,
    PRIORITIES,
    SEVERITIES,
)
from sapsf_shared.reporting.sanitize import assert_safe_assurance_document, redact_sensitive_text

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SEVERITY_MAP: dict[str, str] = {
    "critical": "critical",
    "blocker": "critical",
    "p0": "critical",
    "sev1": "critical",
    "high": "high",
    "error": "high",
    "fail": "high",
    "failed": "high",
    "p1": "high",
    "warn": "high",
    "warning": "high",
    "medium": "medium",
    "moderate": "medium",
    "review": "medium",
    "p2": "medium",
    "low": "low",
    "minor": "low",
    "p3": "low",
    "info": "info",
    "informational": "info",
    "pass": "info",
    "ok": "info",
}


def slugify_id(value: str, fallback: str = "local") -> str:
    cleaned = _SLUG_RE.sub("-", (value or "").strip().lower()).strip("-")
    return cleaned[:64] or fallback


def normalize_severity(value: Any) -> str:
    raw = str(value or "info").strip().lower()
    if raw in SEVERITIES:
        return raw
    return _SEVERITY_MAP.get(raw, "info")


def _safe_alias(raw: str, fallback: str) -> str:
    cleaned = redact_sensitive_text((raw or "").strip())
    cleaned = cleaned.replace("@", "-at-").strip()
    return cleaned[:80] or fallback


def _mask_tenant(alias: str | None) -> str | None:
    if not alias or not str(alias).strip():
        return None
    clean = slugify_id(str(alias), "tenant")[:16]
    return f"***masked***:{clean}"


def build_assurance_document(
    *,
    tool: str,
    tool_version: str,
    run_id: str,
    records_assessed: int,
    findings: list[dict[str, Any]],
    actions: list[dict[str, Any]] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    scope: dict[str, Any] | None = None,
    countries: list[str] | None = None,
    modules: list[str] | None = None,
    stage: str = "discovery",
    engagement_id: str | None = None,
    engagement_name: str | None = None,
    client_alias: str | None = None,
    tenant_alias: str | None = None,
    mode: str = "local",
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    """Build and strictly validate a ``sapsf-assurance/v1`` document.

    Falls back to ``StudioContext`` for client/engagement/tenant metadata when
    not explicitly supplied. Guarantees Control Tower ingestion safety.
    """
    from sapsf_shared.ui.studio_context import load_context

    ctx = load_context()
    timestamp = (generated_at or datetime.now(UTC)).replace(microsecond=0).isoformat()

    resolved_client = _safe_alias(client_alias or ctx.client_name, "local-workspace")
    resolved_eng_name = redact_sensitive_text(
        (engagement_name or ctx.engagement_name or "Local Assurance Run").strip()
    )[:120]
    resolved_eng_id = slugify_id(
        engagement_id or f"{resolved_client}-{resolved_eng_name}", "local-engagement"
    )
    resolved_run_id = slugify_id(run_id or f"{tool}-{timestamp}", f"{slugify_id(tool)}-run")
    masked_tenant = _mask_tenant(tenant_alias or ctx.active_tenant_alias)

    norm_evidence: list[dict[str, Any]] = []
    evidence_ids: set[str] = set()
    for idx, item in enumerate(evidence or [], start=1):
        eid = slugify_id(str(item.get("id") or f"ev-{idx}"), f"ev-{idx}")
        while eid in evidence_ids:
            eid = f"{eid}-{idx}"
        evidence_ids.add(eid)
        classification = str(item.get("classification") or "internal").strip().lower()
        if classification not in EVIDENCE_CLASSIFICATIONS:
            classification = "internal"
        ev: dict[str, Any] = {
            "id": eid,
            "type": redact_sensitive_text(str(item.get("type") or "report"))[:80],
            "description": redact_sensitive_text(str(item.get("description") or "Tool output"))[
                :300
            ],
            "classification": classification,
            "source": redact_sensitive_text(str(item.get("source") or tool))[:160],
            "generated_at": str(item.get("generated_at") or timestamp),
        }
        sha = item.get("sha256")
        if isinstance(sha, str) and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha):
            ev["sha256"] = sha
        norm_evidence.append(ev)

    norm_findings: list[dict[str, Any]] = []
    finding_ids: set[str] = set()
    by_severity: dict[str, int] = {}
    for idx, raw in enumerate(findings, start=1):
        fid = slugify_id(str(raw.get("id") or f"f-{idx}"), f"f-{idx}")
        while fid in finding_ids:
            fid = f"{fid}-{idx}"
        finding_ids.add(fid)
        severity = normalize_severity(raw.get("severity"))
        by_severity[severity] = by_severity.get(severity, 0) + 1
        status = str(raw.get("status") or "open").strip().lower()
        if status not in FINDING_STATUSES:
            status = "open"
        ev_refs = [
            slugify_id(str(r), "")
            for r in (raw.get("evidence_refs") or [])
            if slugify_id(str(r), "") in evidence_ids
        ]
        norm_findings.append(
            {
                "id": fid,
                "rule_id": redact_sensitive_text(str(raw.get("rule_id") or f"{tool}.check"))[:100],
                "severity": severity,
                "status": status,
                "category": redact_sensitive_text(str(raw.get("category") or "assurance"))[:80],
                "title": redact_sensitive_text(str(raw.get("title") or "Finding"))[:200],
                "description": redact_sensitive_text(str(raw.get("description") or ""))[:1000],
                "object_type": redact_sensitive_text(str(raw.get("object_type") or "config"))[:80],
                "object_ref": redact_sensitive_text(str(raw.get("object_ref") or "workspace"))[
                    :160
                ],
                "evidence_refs": ev_refs,
                "action_refs": [],
            }
        )

    finding_map = {f["id"]: f for f in norm_findings}
    norm_actions: list[dict[str, Any]] = []
    action_ids: set[str] = set()
    for idx, raw in enumerate(actions or [], start=1):
        aid = slugify_id(str(raw.get("id") or f"a-{idx}"), f"a-{idx}")
        while aid in action_ids:
            aid = f"{aid}-{idx}"
        action_ids.add(aid)
        priority = normalize_severity(raw.get("priority") or "medium")
        if priority not in PRIORITIES:
            priority = "medium"
        status = str(raw.get("status") or "open").strip().lower()
        if status not in ACTION_STATUSES:
            status = "open"
        linked = [
            slugify_id(str(r), "")
            for r in (raw.get("finding_refs") or [])
            if slugify_id(str(r), "") in finding_map
        ]
        action_entry: dict[str, Any] = {
            "id": aid,
            "title": redact_sensitive_text(str(raw.get("title") or "Remediate finding"))[:200],
            "owner_role": redact_sensitive_text(str(raw.get("owner_role") or "SF Functional Lead"))[
                :80
            ],
            "priority": priority,
            "status": status,
            "finding_refs": linked,
        }
        if raw.get("due_date"):
            action_entry["due_date"] = redact_sensitive_text(str(raw["due_date"]))[:32]
        norm_actions.append(action_entry)
        for fid in linked:
            if aid not in finding_map[fid]["action_refs"]:
                finding_map[fid]["action_refs"].append(aid)

    safe_records = max(int(records_assessed or 0), 0)
    crit_count = by_severity.get("critical", 0)
    high_med_count = by_severity.get("high", 0) + by_severity.get("medium", 0)
    if crit_count > 0:
        summary_status = "blocked"
    elif high_med_count > 0:
        summary_status = "attention_required"
    elif safe_records > 0:
        summary_status = "pass"
    else:
        summary_status = "incomplete"

    run_section: dict[str, Any] = {
        "id": resolved_run_id,
        "tool": redact_sensitive_text(tool)[:80],
        "tool_version": redact_sensitive_text(tool_version)[:40],
        "generated_at": timestamp,
        "mode": redact_sensitive_text(mode)[:40] or "local",
        "scope": scope if isinstance(scope, dict) else {},
    }
    if masked_tenant is not None:
        run_section["tenant"] = masked_tenant

    document: dict[str, Any] = {
        "schema": ASSURANCE_SCHEMA,
        "engagement": {
            "id": resolved_eng_id,
            "name": resolved_eng_name,
            "client_alias": resolved_client,
            "countries": [redact_sensitive_text(str(c))[:16] for c in (countries or [])],
            "modules": [redact_sensitive_text(str(m))[:40] for m in (modules or [])],
            "stage": redact_sensitive_text(stage)[:40] or "discovery",
        },
        "run": run_section,
        "summary": {
            "status": summary_status,
            "records_assessed": safe_records,
            "findings": len(norm_findings),
            "by_severity": by_severity,
        },
        "findings": norm_findings,
        "actions": norm_actions,
        "evidence": norm_evidence,
    }
    assert_safe_assurance_document(document)
    return document


def sample_assurance_document() -> dict[str, Any]:
    """Return a rich synthetic ``sapsf-assurance/v1`` document for live previews."""
    digest_a = hashlib.sha256(b"synthetic-ec-migration-diff-v1").hexdigest()
    digest_b = hashlib.sha256(b"synthetic-rbp-blast-radius-v1").hexdigest()
    return build_assurance_document(
        tool="sapsf-studio-demo",
        tool_version="1.0.0",
        run_id="demo-wave2-20261226",
        records_assessed=1482,
        countries=["GBR", "DEU", "IND"],
        modules=["EC", "RBP", "Payroll"],
        stage="pre-cutover",
        client_alias="acme-global",
        engagement_name="EC Rollout Wave 2 (Synthetic Demo)",
        tenant_alias="preview-eu10",
        mode="demo",
        scope={
            "entities": ["Position", "FOCompany", "FOCostCenter", "EmpJob", "PicklistV2"],
            "baseline": "qas-2026-12-01",
            "target": "prd-precutover",
        },
        evidence=[
            {
                "id": "ev-config-diff",
                "type": "config_diff_json",
                "description": "Synthetic EC configuration comparison snapshot",
                "classification": "internal",
                "source": "sf-config-compare-ec",
                "sha256": digest_a,
            },
            {
                "id": "ev-rbp-scan",
                "type": "rbp_drift_report",
                "description": "Synthetic role-based permission drift scan",
                "classification": "internal",
                "source": "sf-rbp-drift-detector",
                "sha256": digest_b,
            },
        ],
        findings=[
            {
                "id": "f-crit-paycomp",
                "rule_id": "ec.pay_component.currency_mismatch",
                "severity": "critical",
                "category": "compensation",
                "title": "Pay component BASE_SAL currency differs between QAS and target",
                "description": "Target tenant lists EUR while QAS and payroll schema expect GBP for legal entity GB01.",
                "object_type": "PayComponent",
                "object_ref": "BASE_SAL",
                "evidence_refs": ["ev-config-diff"],
            },
            {
                "id": "f-high-rbp-admin",
                "rule_id": "rbp.privilege.excessive_grant",
                "severity": "high",
                "category": "security",
                "title": "Unapproved Manage User permission granted in Payroll Viewer role",
                "description": "Blast radius indicates 14 role holders gained write access to Employee Data.",
                "object_type": "RBPRole",
                "object_ref": "PAYROLL_VIEWER_EMEA",
                "evidence_refs": ["ev-rbp-scan"],
            },
            {
                "id": "f-med-picklist",
                "rule_id": "ec.picklist.missing_label_de",
                "severity": "medium",
                "category": "localization",
                "title": "Missing de_DE translation on terminationReason code VOL_RELOC",
                "description": "Fallback English label will display for German ESS users until localized.",
                "object_type": "PicklistV2",
                "object_ref": "terminationReason/VOL_RELOC",
                "evidence_refs": ["ev-config-diff"],
            },
            {
                "id": "f-low-event",
                "rule_id": "ec.event_reason.naming",
                "severity": "low",
                "category": "governance",
                "title": "Legacy event reason description missing change-ticket reference",
                "description": "Informational governance note for CAB hygiene review.",
                "object_type": "EventReason",
                "object_ref": "PROMO_ADJ",
                "evidence_refs": ["ev-config-diff"],
            },
        ],
        actions=[
            {
                "id": "a-fix-paycomp",
                "title": "Correct BASE_SAL currency to GBP before payroll parallel run",
                "owner_role": "EC Compensation Lead",
                "priority": "critical",
                "status": "open",
                "finding_refs": ["f-crit-paycomp"],
                "due_date": "2026-12-30",
            },
            {
                "id": "a-revoke-rbp",
                "title": "Revoke Manage User grant from PAYROLL_VIEWER_EMEA and re-scan",
                "owner_role": "SF Security Lead",
                "priority": "high",
                "status": "in_progress",
                "finding_refs": ["f-high-rbp-admin"],
                "due_date": "2027-01-02",
            },
            {
                "id": "a-localize-pl",
                "title": "Add de_DE label for terminationReason/VOL_RELOC",
                "owner_role": "Localization Coordinator",
                "priority": "medium",
                "status": "open",
                "finding_refs": ["f-med-picklist"],
            },
        ],
    )
