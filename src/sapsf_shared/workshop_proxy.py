"""Shared SSRF-hardened local AI proxy primitives for the SAP workshop advisors.

All three workshop advisors (``sf-workshop-advisor``, ``sap-workshop-advisor``,
and ``sap-integration-workshop-advisor``) keep their domain content libraries
separate while delegating loopback checks, provider URL validation, header
allowlisting, dotfile path blocking, and capped body handling to this module.
"""

from __future__ import annotations

import ipaddress
import json
import urllib.parse
from collections.abc import Mapping, Sequence


def is_loopback_address(address: str) -> bool:
    """Return True only for loopback IP addresses or ``localhost``."""
    if not isinstance(address, str):
        return False
    candidate = address.strip().strip("[]").lower()
    if candidate == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def is_public_static_path(path: str) -> bool:
    """Reject hidden/dotfile path segments even after double URL-decoding."""
    decoded = urllib.parse.urlparse(path).path
    for _ in range(2):
        decoded = urllib.parse.unquote(decoded)
    return not any(part.startswith(".") for part in decoded.split("/") if part)


def validate_provider_url(
    url: str,
    allowed_hosts: Mapping[str, str],
    allowed_path_prefixes: Mapping[str, Sequence[str]],
) -> str:
    """Validate an HTTPS AI-provider URL against strict host and path allowlists."""
    if not isinstance(url, str):
        raise ValueError("Proxy target must be a URL")
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.port not in (None, 443)
    ):
        allowed = ", ".join(sorted(allowed_hosts))
        raise ValueError(f"Proxy target is not allowed. Allowed hosts: {allowed}")
    provider = allowed_hosts.get((parsed.hostname or "").lower())
    if not provider:
        allowed = ", ".join(sorted(allowed_hosts))
        raise ValueError(f"Proxy target is not allowed. Allowed hosts: {allowed}")
    if parsed.params:
        raise ValueError(f"Proxy path is not allowed for {provider}")

    prefixes = allowed_path_prefixes[provider]
    if provider == "gemini":
        if not parsed.path.startswith(prefixes[0]):
            raise ValueError("Proxy path is not allowed for gemini")
        model_action = parsed.path[len(prefixes[0]) :]
        if model_action.count(":") != 1:
            raise ValueError("Proxy path is not allowed for gemini")
        model, action = model_action.split(":")
        decoded_model = urllib.parse.unquote(model)
        if (
            not model
            or "/" in decoded_model
            or ":" in decoded_model
            or action not in ("generateContent", "streamGenerateContent")
        ):
            raise ValueError("Proxy path is not allowed for gemini")
    elif parsed.path not in prefixes:
        raise ValueError(f"Proxy path is not allowed for {provider}")
    return provider


def filter_forward_headers(
    headers: object, allowed_headers: set[str] | frozenset[str]
) -> dict[str, str]:
    """Allowlist outbound request headers and reject CR/LF header injection."""
    if not isinstance(headers, dict):
        raise ValueError("headers must be an object")
    clean: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ValueError("Proxy header names and values must be strings")
        if "\r" in name or "\n" in name or "\r" in value or "\n" in value:
            raise ValueError("Invalid header")
        if name.lower() in allowed_headers:
            clean[name] = value
    return clean


def read_capped_response(response, max_bytes: int) -> bytes:
    """Read at most ``max_bytes`` from a streamed ``requests.Response``."""
    data = response.raw.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Provider response too large")
    return data


def encode_capped_body(body: object, max_bytes: int) -> bytes:
    """JSON-encode ``body`` while enforcing a strict maximum byte size."""
    data = json.dumps(body).encode("utf-8")
    if len(data) > max_bytes:
        raise ValueError("Provider request body too large")
    return data
