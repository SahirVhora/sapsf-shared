"""Sanitise human-readable diagnostics without changing transport data."""

from __future__ import annotations

import re
from typing import Any

_MASK = "[REDACTED]"
_KEY = (
    r"password|passwd|pwd|(?:client[_-]?)?secret|"
    r"(?:(?:x[_-])?(?:access|refresh|id|auth|csrf|report|bearer|session)[_-]?)?token|"
    r"(?:x[_-])?(?:sf[_-])?api[_-]?key|(?:proxy[_-])?authorization|"
    r"(?:set[_-]|session[_-]?)?cookie|jsessionid|mysapsso2|"
    r"saml(?:response|[_-]?assertion)|assertion|private[_-]?key"
)
_SENSITIVE = re.compile(_KEY, re.I)
# Header values may contain spaces, semicolons and multiple credentials.
_HEADERS = re.compile(r"(?i)\b((?:set-)?cookie|(?:proxy-)?authorization)(\s*[:=]\s*)[^\r\n]+")
_FIELD = re.compile(
    rf"""(?i)(?<![\w])({_KEY})["']?\s*[:=]\s*"""
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:(?!\s+[A-Za-z_][\w.-]*\s*[:=])[^\r\n&,;])+)"""
)
_AUTH = re.compile(r"(?i)\b(Basic|Bearer)\s+[a-z0-9+./_~=-]+")
_USERINFO = re.compile(r"(?i)(https?://)[^/\s?#@]+@")
_BLOCK = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)"
    r"|<(?:[\w.-]+:)?Assertion\b.*?(?:</(?:[\w.-]+:)?Assertion>|\Z)",
    re.I | re.S,
)


def redact(text: str) -> str:
    text = _BLOCK.sub(_MASK, text)
    text = _USERINFO.sub(r"\1[REDACTED]@", text)
    text = _HEADERS.sub(r"\1\2[REDACTED]", text)
    text = _AUTH.sub(r"\1 [REDACTED]", text)
    return _FIELD.sub(r"\1=[REDACTED]", text)


def redact_fields(value: Any, depth: int = 0) -> Any:
    """Copy structured fields. Bound recursion for cyclic logging context."""
    if depth > 12:
        return _MASK
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {
            k: _MASK if _SENSITIVE.fullmatch(str(k)) else redact_fields(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        items = [redact_fields(v, depth + 1) for v in value]
        return tuple(items) if isinstance(value, tuple) else items
    return value
