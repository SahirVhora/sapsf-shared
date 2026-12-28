"""Executive HTML / Print-to-PDF Dossier renderer (100% offline, zero CDNs)."""

from __future__ import annotations

import html as _html
from typing import Any

from sapsf_shared.reporting.sanitize import assert_safe_assurance_document

_SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")
_STATUS_LABEL = {
    "pass": "PASS",
    "attention_required": "ATTENTION REQUIRED",
    "blocked": "BLOCKED",
    "incomplete": "INCOMPLETE",
}


def _esc(value: Any) -> str:
    return _html.escape("" if value is None else str(value), quote=True)


def _render_body(document: dict[str, Any], *, subtitle: str = "", standalone: bool = True) -> str:
    eng = document["engagement"]
    run = document["run"]
    summary = document["summary"]
    findings: list[dict[str, Any]] = document["findings"]
    actions: list[dict[str, Any]] = document["actions"]
    evidence: list[dict[str, Any]] = document["evidence"]

    by_sev: dict[str, int] = summary.get("by_severity") or {}
    total_findings = len(findings)
    crit_high = by_sev.get("critical", 0) + by_sev.get("high", 0)
    open_actions = sum(1 for a in actions if a.get("status") not in {"completed", "cancelled"})
    status_key = str(summary.get("status", "incomplete"))
    status_label = _STATUS_LABEL.get(status_key, status_key.upper())

    countries = ", ".join(str(c) for c in (eng.get("countries") or [])) or "Global"
    modules = ", ".join(str(m) for m in (eng.get("modules") or [])) or "All in scope"
    tenant_row = (
        f"<div><dt>Tenant (Masked)</dt><dd>{_esc(run['tenant'])}</dd></div>"
        if run.get("tenant")
        else ""
    )

    fix_first = [f for f in findings if f.get("severity") in {"critical", "high"}]
    fix_first_items = "".join(
        f'<li><span class="ed-pill ed-sev-{_esc(f["severity"])}">{_esc(f["severity"].upper())}</span> '
        f"<strong>{_esc(f['title'])}</strong> "
        f'<span class="ed-muted">({_esc(f["object_type"])}: {_esc(f["object_ref"])})</span></li>'
        for f in fix_first[:5]
    )
    fix_first_block = (
        f'<section class="ed-card ed-callout"><h2>Fix First — Top {min(len(fix_first), 5)} Priorities</h2>'
        f'<ul class="ed-priority-list">{fix_first_items}</ul></section>'
        if fix_first
        else '<section class="ed-card ed-callout-ok"><h2>Fix First</h2>'
        '<p class="ed-muted">No critical or high-severity findings were reported in this run.</p></section>'
    )

    # Severity distribution summary pills (pure HTML, no inline styles needed)
    sev_chips = "".join(
        f'<div class="ed-sev-chip ed-sev-{sev}">'
        f'<span class="ed-sev-name">{sev.upper()}</span>'
        f'<span class="ed-sev-count">{int(by_sev.get(sev, 0))}</span></div>'
        for sev in _SEVERITY_ORDER
    )

    action_rows = "".join(
        "<tr>"
        f"<td><code>{_esc(a['id'])}</code></td>"
        f'<td><span class="ed-pill ed-sev-{_esc(a["priority"])}">{_esc(a["priority"].upper())}</span></td>'
        f"<td>{_esc(a['status'])}</td>"
        f"<td>{_esc(a['owner_role'])}</td>"
        f"<td>{_esc(a['title'])}</td>"
        f"<td>{_esc(', '.join(a.get('finding_refs') or []) or '—')}</td>"
        "</tr>"
        for a in actions
    )
    actions_section = (
        '<section class="ed-card"><h2>Remediation Action Plan</h2>'
        '<div class="ed-table-wrap"><table class="ed-table">'
        "<thead><tr><th>ID</th><th>Priority</th><th>Status</th><th>Owner Role</th><th>Action</th><th>Findings</th></tr></thead>"
        f"<tbody>{action_rows}</tbody></table></div></section>"
        if actions
        else ""
    )

    finding_rows = "".join(
        f'<tr data-severity="{_esc(f["severity"])}" data-search="{_esc((f["title"] + " " + f["rule_id"] + " " + f["category"] + " " + f["object_ref"]).lower())}">'
        f"<td><code>{_esc(f['id'])}</code></td>"
        f'<td><span class="ed-pill ed-sev-{_esc(f["severity"])}">{_esc(f["severity"].upper())}</span></td>'
        f"<td>{_esc(f['status'])}</td>"
        f"<td>{_esc(f['category'])}</td>"
        f"<td><code>{_esc(f['object_type'])}: {_esc(f['object_ref'])}</code></td>"
        f'<td><strong>{_esc(f["title"])}</strong><div class="ed-muted">{_esc(f["description"])}</div></td>'
        "</tr>"
        for f in findings
    )
    toolbar_html = (
        '<div class="ed-toolbar ed-no-print">'
        '<div class="ed-filter-group" role="group" aria-label="Filter findings by severity">'
        '<button type="button" class="ed-filter-btn is-active" data-ed-sev="all">All</button>'
        '<button type="button" class="ed-filter-btn" data-ed-sev="critical">Critical</button>'
        '<button type="button" class="ed-filter-btn" data-ed-sev="high">High</button>'
        '<button type="button" class="ed-filter-btn" data-ed-sev="medium">Medium</button>'
        '<button type="button" class="ed-filter-btn" data-ed-sev="low">Low</button>'
        '<button type="button" class="ed-filter-btn" data-ed-sev="info">Info</button>'
        "</div>"
        '<input type="text" id="ed-search" class="ed-search" placeholder="Search findings…" aria-label="Search findings">'
        "</div>"
        if standalone
        else ""
    )
    findings_body = (
        finding_rows
        if finding_rows
        else '<tr><td colspan="6" class="ed-muted">No findings recorded for this run.</td></tr>'
    )

    ev_rows = "".join(
        "<tr>"
        f"<td><code>{_esc(e['id'])}</code></td>"
        f"<td>{_esc(e['type'])}</td>"
        f"<td>{_esc(e['classification'])}</td>"
        f"<td>{_esc(e['source'])}</td>"
        f"<td>{_esc(e['description'])}</td>"
        f"<td><code>{_esc((e.get('sha256') or '—')[:16])}</code></td>"
        "</tr>"
        for e in evidence
    )
    ev_body = (
        ev_rows
        if ev_rows
        else '<tr><td colspan="6" class="ed-muted">No external evidence entries attached.</td></tr>'
    )

    print_btn = (
        '<button type="button" class="ed-print-btn ed-no-print" id="ed-print">Print / Save as PDF</button>'
        if standalone
        else ""
    )
    sub_line = f'<p class="ed-subtitle">{_esc(subtitle)}</p>' if subtitle else ""

    return (
        '<div class="ed-dossier">'
        '<header class="ed-cover">'
        '<div class="ed-cover-top">'
        '<div><div class="ed-eyebrow">SAP SuccessFactors Assurance Dossier</div>'
        f"<h1>{_esc(eng['name'])}</h1>{sub_line}</div>"
        '<div class="ed-cover-right">'
        f'<span class="ed-status ed-status-{_esc(status_key)}">{_esc(status_label)}</span>'
        f"{print_btn}</div></div>"
        '<dl class="ed-meta">'
        f"<div><dt>Client Alias</dt><dd>{_esc(eng['client_alias'])}</dd></div>"
        f"<div><dt>Stage</dt><dd>{_esc(eng['stage'])}</dd></div>"
        f"<div><dt>Tool &amp; Version</dt><dd>{_esc(run['tool'])} v{_esc(run['tool_version'])}</dd></div>"
        f"<div><dt>Run ID</dt><dd><code>{_esc(run['id'])}</code></dd></div>"
        f"<div><dt>Generated (UTC)</dt><dd>{_esc(run['generated_at'])}</dd></div>"
        f"<div><dt>Countries</dt><dd>{_esc(countries)}</dd></div>"
        f"<div><dt>Modules</dt><dd>{_esc(modules)}</dd></div>"
        f"{tenant_row}</dl></header>"
        '<section class="ed-kpi-grid" aria-label="Key metrics">'
        f'<div class="ed-kpi"><div class="ed-kpi-label">Records Assessed</div><div class="ed-kpi-value">{int(summary["records_assessed"]):,}</div></div>'
        f'<div class="ed-kpi"><div class="ed-kpi-label">Total Findings</div><div class="ed-kpi-value">{total_findings:,}</div></div>'
        f'<div class="ed-kpi"><div class="ed-kpi-label">Critical &amp; High</div><div class="ed-kpi-value">{crit_high:,}</div></div>'
        f'<div class="ed-kpi"><div class="ed-kpi-label">Open Actions</div><div class="ed-kpi-value">{open_actions:,}</div></div>'
        f'<div class="ed-kpi"><div class="ed-kpi-label">Evidence Items</div><div class="ed-kpi-value">{len(evidence):,}</div></div>'
        "</section>"
        f'<section class="ed-card"><h2>Severity Distribution</h2><div class="ed-sev-grid">{sev_chips}</div></section>'
        f"{fix_first_block}"
        f"{actions_section}"
        '<section class="ed-card"><h2>Findings Register</h2>'
        f"{toolbar_html}"
        '<div class="ed-table-wrap"><table class="ed-table" id="ed-findings-table">'
        "<thead><tr><th>ID</th><th>Severity</th><th>Status</th><th>Category</th><th>Object</th><th>Summary &amp; Detail</th></tr></thead>"
        f"<tbody>{findings_body}</tbody></table></div></section>"
        '<section class="ed-card"><h2>Run Provenance &amp; Evidence Catalogue</h2>'
        '<div class="ed-table-wrap"><table class="ed-table">'
        "<thead><tr><th>ID</th><th>Type</th><th>Class</th><th>Source</th><th>Description</th><th>SHA-256 (prefix)</th></tr></thead>"
        f"<tbody>{ev_body}</tbody></table></div></section>"
        '<footer class="ed-footer">Schema: <code>sapsf-assurance/v1</code> &middot; '
        "PII &amp; credential redaction verified &middot; Generated offline with zero external dependencies.</footer>"
        "</div>"
    )


_STANDALONE_CSS = """
:root { color-scheme: light; --ed-bg:#f4f6f9; --ed-card:#fff; --ed-ink:#132033; --ed-muted:#526277; --ed-border:#d8e0ea; --ed-navy:#0b1e36; }
* { box-sizing: border-box; }
body { margin:0; background:var(--ed-bg); color:var(--ed-ink); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,Roboto,sans-serif; font-size:14px; line-height:1.45; }
.ed-dossier { max-width:1160px; margin:0 auto; padding:24px 20px 48px; }
.ed-cover { background:var(--ed-navy); color:#f1f5f9; border-radius:14px; padding:24px 28px; margin-bottom:18px; }
.ed-cover-top { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; flex-wrap:wrap; }
.ed-cover-right { display:flex; flex-direction:column; align-items:flex-end; gap:10px; }
.ed-eyebrow { font-size:11px; text-transform:uppercase; letter-spacing:.08em; color:#93c5fd; font-weight:700; margin-bottom:6px; }
.ed-cover h1 { margin:0; font-size:26px; letter-spacing:-.02em; }
.ed-subtitle { margin:6px 0 0; color:#cbd5e1; }
.ed-meta { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px 18px; margin:18px 0 0; padding-top:16px; border-top:1px solid rgba(255,255,255,.16); }
.ed-meta dt { font-size:10px; text-transform:uppercase; letter-spacing:.06em; color:#9eb3cc; }
.ed-meta dd { margin:2px 0 0; font-size:13px; font-weight:600; }
.ed-meta code { color:#e2e8f0; background:rgba(255,255,255,.12); padding:1px 5px; border-radius:4px; }
.ed-status { display:inline-block; padding:6px 14px; border-radius:999px; font-size:12px; font-weight:800; letter-spacing:.05em; }
.ed-status-pass { background:#dcfce7; color:#166534; }
.ed-status-attention_required { background:#fef3c7; color:#92400e; }
.ed-status-blocked { background:#fee2e2; color:#991b1b; }
.ed-status-incomplete { background:#e2e8f0; color:#334155; }
.ed-print-btn { border:1px solid rgba(255,255,255,.35); background:rgba(255,255,255,.1); color:#fff; border-radius:7px; padding:6px 12px; font:inherit; font-size:12px; font-weight:600; cursor:pointer; }
.ed-kpi-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:16px; }
.ed-kpi { background:var(--ed-card); border:1px solid var(--ed-border); border-radius:10px; padding:14px 16px; break-inside:avoid; }
.ed-kpi-label { font-size:11px; text-transform:uppercase; letter-spacing:.05em; color:var(--ed-muted); font-weight:700; }
.ed-kpi-value { font-size:28px; font-weight:800; margin-top:4px; font-variant-numeric:tabular-nums; }
.ed-card { background:var(--ed-card); border:1px solid var(--ed-border); border-radius:12px; padding:18px 20px; margin-bottom:16px; break-inside:avoid; }
.ed-card h2 { margin:0 0 12px; font-size:16px; }
.ed-callout { border-left:4px solid #dc2626; }
.ed-callout-ok { border-left:4px solid #16a34a; }
.ed-sev-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(110px,1fr)); gap:10px; }
.ed-sev-chip { border-radius:8px; padding:10px 12px; display:flex; justify-content:space-between; align-items:center; font-weight:700; font-size:12px; }
.ed-sev-count { font-size:18px; }
.ed-sev-critical { background:#fee2e2; color:#991b1b; }
.ed-sev-high { background:#ffedd5; color:#9a3412; }
.ed-sev-medium { background:#fef3c7; color:#92400e; }
.ed-sev-low { background:#e0f2fe; color:#075985; }
.ed-sev-info { background:#f1f5f9; color:#475569; }
.ed-pill { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; white-space:nowrap; }
.ed-priority-list { margin:0; padding-left:18px; display:grid; gap:8px; }
.ed-toolbar { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:12px; }
.ed-filter-group { display:flex; gap:6px; flex-wrap:wrap; }
.ed-filter-btn { border:1px solid var(--ed-border); background:#fff; color:var(--ed-ink); border-radius:999px; padding:4px 12px; font:inherit; font-size:12px; font-weight:600; cursor:pointer; }
.ed-filter-btn.is-active { background:var(--ed-navy); color:#fff; border-color:var(--ed-navy); }
.ed-search { min-width:220px; padding:6px 10px; border:1px solid var(--ed-border); border-radius:7px; font:inherit; font-size:13px; }
.ed-table-wrap { overflow-x:auto; border:1px solid var(--ed-border); border-radius:8px; }
.ed-table { width:100%; border-collapse:collapse; font-size:13px; }
.ed-table th, .ed-table td { text-align:left; padding:9px 11px; border-bottom:1px solid var(--ed-border); vertical-align:top; }
.ed-table th { background:#f1f5f9; font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--ed-muted); }
.ed-table code { font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace; font-size:12px; }
.ed-muted { color:var(--ed-muted); font-size:12px; }
.ed-footer { text-align:center; color:var(--ed-muted); font-size:12px; margin-top:20px; }
@media print {
  body { background:#fff; }
  .ed-no-print { display:none !important; }
  .ed-dossier { padding:0; max-width:none; }
  .ed-cover, .ed-card, .ed-kpi { box-shadow:none; break-inside:avoid; }
  .ed-cover { -webkit-print-color-adjust:exact; print-color-adjust:exact; }
  .ed-pill, .ed-sev-chip, .ed-status { -webkit-print-color-adjust:exact; print-color-adjust:exact; }
}
"""

_STANDALONE_JS = """
(function(){
  var printBtn = document.getElementById("ed-print");
  if (printBtn) printBtn.addEventListener("click", function(){ window.print(); });
  var activeSev = "all";
  var search = document.getElementById("ed-search");
  function apply() {
    var q = (search ? search.value : "").trim().toLowerCase();
    document.querySelectorAll("#ed-findings-table tbody tr[data-severity]").forEach(function(tr){
      var sevOk = activeSev === "all" || tr.getAttribute("data-severity") === activeSev;
      var qOk = !q || (tr.getAttribute("data-search") || "").indexOf(q) !== -1;
      tr.hidden = !(sevOk && qOk);
    });
  }
  document.querySelectorAll("[data-ed-sev]").forEach(function(btn){
    btn.addEventListener("click", function(){
      activeSev = btn.getAttribute("data-ed-sev") || "all";
      document.querySelectorAll("[data-ed-sev]").forEach(function(b){
        b.classList.toggle("is-active", b === btn);
      });
      apply();
    });
  });
  if (search) search.addEventListener("input", apply);
})();
"""


def render_executive_dossier_html(
    document: dict[str, Any], *, subtitle: str = "", standalone: bool = True
) -> str:
    """Render an Executive HTML / Print-to-PDF Dossier from ``sapsf-assurance/v1``.

    When ``standalone=False`` returns a strict-CSP-safe HTML fragment with zero
    inline ``<script>`` tags or ``style=""`` attributes (styled by ``tokens.css``).
    """
    assert_safe_assurance_document(document)
    body = _render_body(document, subtitle=subtitle, standalone=standalone)
    if not standalone:
        return body

    title = _esc(document["engagement"]["name"])
    return (
        "<!doctype html>\n<html lang='en'>\n<head>\n"
        "<meta charset='utf-8'>\n"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>\n"
        "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; "
        "style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; "
        "base-uri 'none'; form-action 'none'\">\n"
        f"<title>{title} — Executive Assurance Dossier</title>\n"
        f"<style>{_STANDALONE_CSS}</style>\n"
        "</head>\n<body>\n"
        f"{body}\n"
        f"<script>{_STANDALONE_JS}</script>\n"
        "</body>\n</html>\n"
    )
