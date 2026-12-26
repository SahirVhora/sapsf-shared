"""Standardized 4-tab Excel Action Workbook renderer with stdlib OOXML fallback."""

from __future__ import annotations

import io
import zipfile
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from sapsf_shared.reporting.sanitize import assert_safe_assurance_document, sanitize_excel_cell

_SHEET_NAMES = (
    "Executive Summary",
    "Fix First (P0-P1)",
    "All Findings",
    "Run Provenance",
)


def _extract_tabs(document: dict[str, Any]) -> list[tuple[str, list[list[Any]]]]:
    eng = document["engagement"]
    run = document["run"]
    summary = document["summary"]
    findings: list[dict[str, Any]] = document["findings"]
    actions: list[dict[str, Any]] = document["actions"]
    evidence: list[dict[str, Any]] = document["evidence"]
    by_sev: dict[str, int] = summary.get("by_severity") or {}

    action_by_finding: dict[str, list[dict[str, Any]]] = {}
    for act in actions:
        for fid in act.get("finding_refs") or []:
            action_by_finding.setdefault(fid, []).append(act)

    summary_rows: list[list[Any]] = [
        ["Field", "Value"],
        ["Engagement", eng["name"]],
        ["Client Alias", eng["client_alias"]],
        ["Stage", eng["stage"]],
        ["Countries", ", ".join(eng.get("countries") or []) or "Global"],
        ["Modules", ", ".join(eng.get("modules") or []) or "All in scope"],
        ["Tool", f"{run['tool']} v{run['tool_version']}"],
        ["Run ID", run["id"]],
        ["Mode", run["mode"]],
        ["Generated (UTC)", run["generated_at"]],
        ["Readiness Status", str(summary["status"]).upper()],
        ["Records Assessed", int(summary["records_assessed"])],
        ["Total Findings", len(findings)],
        ["Critical", int(by_sev.get("critical", 0))],
        ["High", int(by_sev.get("high", 0))],
        ["Medium", int(by_sev.get("medium", 0))],
        ["Low", int(by_sev.get("low", 0))],
        ["Info", int(by_sev.get("info", 0))],
        ["Actions", len(actions)],
        ["Evidence Items", len(evidence)],
    ]
    if run.get("tenant"):
        summary_rows.insert(7, ["Tenant (Masked)", run["tenant"]])

    fix_first_rows: list[list[Any]] = [
        [
            "Finding ID",
            "Severity",
            "Category",
            "Object Type",
            "Object Ref",
            "Finding Title",
            "Action Title",
            "Owner Role",
            "Action Status",
        ]
    ]
    for f in findings:
        if f.get("severity") not in {"critical", "high"}:
            continue
        linked = action_by_finding.get(f["id"]) or []
        if not linked:
            fix_first_rows.append(
                [
                    f["id"],
                    f["severity"].upper(),
                    f["category"],
                    f["object_type"],
                    f["object_ref"],
                    f["title"],
                    "Assign remediation action",
                    "SF Functional Lead",
                    "open",
                ]
            )
        else:
            for act in linked:
                fix_first_rows.append(
                    [
                        f["id"],
                        f["severity"].upper(),
                        f["category"],
                        f["object_type"],
                        f["object_ref"],
                        f["title"],
                        act["title"],
                        act["owner_role"],
                        act["status"],
                    ]
                )

    all_findings_rows: list[list[Any]] = [
        [
            "Finding ID",
            "Rule ID",
            "Severity",
            "Status",
            "Category",
            "Object Type",
            "Object Ref",
            "Title",
            "Description",
        ]
    ]
    for f in findings:
        all_findings_rows.append(
            [
                f["id"],
                f["rule_id"],
                f["severity"].upper(),
                f["status"],
                f["category"],
                f["object_type"],
                f["object_ref"],
                f["title"],
                f["description"],
            ]
        )

    prov_rows: list[list[Any]] = [
        ["Section", "Key / ID", "Type / Class", "Source / Value", "Description / SHA-256"],
        ["Run", "schema", "contract", document["schema"], "Control Tower compatible"],
        ["Run", "tool", run["tool_version"], run["tool"], f"mode={run['mode']}"],
        ["Run", "run_id", "identifier", run["id"], run["generated_at"]],
        ["Run", "pii_redacted", "attestation", "true", "Email & credential patterns blocked"],
    ]
    for skey, sval in (run.get("scope") or {}).items():
        prov_rows.append(["Scope", str(skey), "scope", str(sval), ""])
    for ev in evidence:
        prov_rows.append(
            [
                "Evidence",
                ev["id"],
                f"{ev['type']} / {ev['classification']}",
                ev["source"],
                f"{ev['description']} | sha256={ev.get('sha256', '')}",
            ]
        )

    sanitized_tabs: list[tuple[str, list[list[Any]]]] = []
    for name, rows in zip(
        _SHEET_NAMES,
        (summary_rows, fix_first_rows, all_findings_rows, prov_rows),
        strict=True,
    ):
        sanitized_tabs.append((name, [[sanitize_excel_cell(cell) for cell in row] for row in rows]))
    return sanitized_tabs


def _col_letter(index: int) -> str:
    result = ""
    n = index
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def _render_stdlib_xlsx(tabs: list[tuple[str, list[list[Any]]]]) -> bytes:
    """Minimal dependency-free OOXML .xlsx writer readable by Excel and openpyxl."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(tabs) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{overrides}</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>',
        )
        sheet_tags = "".join(
            f'<sheet name="{xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, (name, _) in enumerate(tabs, start=1)
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{sheet_tags}</sheets></workbook>",
        )
        wb_rels = "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(tabs) + 1)
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{wb_rels}</Relationships>",
        )
        for i, (_, rows) in enumerate(tabs, start=1):
            row_xml: list[str] = []
            for r_idx, row in enumerate(rows, start=1):
                cells_xml: list[str] = []
                for c_idx, val in enumerate(row, start=1):
                    ref = f"{_col_letter(c_idx)}{r_idx}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cells_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
                    else:
                        text = xml_escape("" if val is None else str(val))
                        cells_xml.append(
                            f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                        )
                row_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')
            zf.writestr(
                f"xl/worksheets/sheet{i}.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_xml)}</sheetData></worksheet>",
            )
    return buf.getvalue()


def _render_openpyxl_xlsx(tabs: list[tuple[str, list[list[Any]]]]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    default_ws = wb.active
    if default_ws is not None:
        wb.remove(default_ws)

    header_fill = PatternFill(start_color="0B1E36", end_color="0B1E36", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="132033")
    zebra_fill = PatternFill(start_color="F4F6F9", end_color="F4F6F9", fill_type="solid")
    sev_fills = {
        "CRITICAL": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        "BLOCKED": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        "HIGH": PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid"),
        "MEDIUM": PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
        "ATTENTION_REQUIRED": PatternFill(
            start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"
        ),
        "PASS": PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
        "LOW": PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid"),
    }

    for name, rows in tabs:
        ws = wb.create_sheet(title=name[:31])
        for r_idx, row in enumerate(rows, start=1):
            ws.append(row)
            is_header = r_idx == 1
            for c_idx, val in enumerate(row, start=1):
                cell = ws.cell(row=r_idx, column=c_idx)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if is_header:
                    cell.fill = header_fill
                    cell.font = header_font
                else:
                    cell.font = body_font
                    key = str(val or "").strip().upper()
                    if key in sev_fills and c_idx in {2, 3}:
                        cell.fill = sev_fills[key]
                    elif r_idx % 2 == 0:
                        cell.fill = zebra_fill

        ws.freeze_panes = "A2"
        if rows:
            last_col = get_column_letter(len(rows[0]))
            ws.auto_filter.ref = f"A1:{last_col}{len(rows)}"
            for c_idx in range(1, len(rows[0]) + 1):
                max_len = max(
                    (len(str(r[c_idx - 1])) for r in rows if c_idx - 1 < len(r)), default=12
                )
                ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len + 3, 14), 56)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def render_action_workbook_xlsx(document: dict[str, Any]) -> bytes:
    """Render the standardized 4-tab Excel Action Workbook from ``sapsf-assurance/v1``."""
    assert_safe_assurance_document(document)
    tabs = _extract_tabs(document)
    try:
        return _render_openpyxl_xlsx(tabs)
    except ImportError:
        return _render_stdlib_xlsx(tabs)
