"""Formula-injection sanitization, PII redaction, and Control Tower safety checks."""

from __future__ import annotations

import re
from typing import Any

from sapsf_shared.assurance import AssuranceValidationError, validate_assurance_document

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
CREDENTIAL_RE = re.compile(
    r"(?:\bBearer\s+[A-Za-z0-9._~-]{12,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9_]{30,})"
)
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_excel_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula-injection prefixes on untrusted text values."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    stripped = text.lstrip(" ")
    if stripped and stripped[0] in _FORMULA_PREFIXES:
        return "'" + text
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def redact_sensitive_text(text: str) -> str:
    """Redact email addresses and credential-shaped tokens from free-form text."""
    if not text:
        return ""
    cleaned = EMAIL_RE.sub("[REDACTED_EMAIL]", str(text))
    return CREDENTIAL_RE.sub("[REDACTED_CREDENTIAL]", cleaned)


def _scan_safe_values(value: Any, path: str = "document") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _scan_safe_values(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _scan_safe_values(child, f"{path}[{index}]")
    elif isinstance(value, str) and (EMAIL_RE.search(value) or CREDENTIAL_RE.search(value)):
        raise AssuranceValidationError(
            f"{path}: personal email or credential-shaped value is forbidden"
        )


def assert_safe_assurance_document(document: dict[str, Any]) -> None:
    """Validate ``sapsf-assurance/v1`` schema AND Control Tower safe-value rules."""
    validate_assurance_document(document)
    _scan_safe_values(document)
