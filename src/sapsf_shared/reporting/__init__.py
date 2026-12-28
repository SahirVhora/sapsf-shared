"""Universal client-ready output engine for SAP SuccessFactors Studio."""

from sapsf_shared.reporting.builders import (
    build_assurance_document,
    normalize_severity,
    sample_assurance_document,
    slugify_id,
)
from sapsf_shared.reporting.excel import render_action_workbook_xlsx
from sapsf_shared.reporting.html_dossier import render_executive_dossier_html
from sapsf_shared.reporting.pack import PACK_SCHEMA, EngagementPack, build_engagement_pack
from sapsf_shared.reporting.sanitize import (
    assert_safe_assurance_document,
    redact_sensitive_text,
    sanitize_excel_cell,
)

__all__ = [
    "PACK_SCHEMA",
    "EngagementPack",
    "assert_safe_assurance_document",
    "build_assurance_document",
    "build_engagement_pack",
    "normalize_severity",
    "redact_sensitive_text",
    "render_action_workbook_xlsx",
    "render_executive_dossier_html",
    "sample_assurance_document",
    "sanitize_excel_cell",
    "slugify_id",
]
