from __future__ import annotations

import pytest

from sapsf_shared.workshop_proxy import (
    encode_capped_body,
    filter_forward_headers,
    is_loopback_address,
    is_public_static_path,
    validate_provider_url,
)

HOSTS = {"api.anthropic.com": "anthropic", "generativelanguage.googleapis.com": "gemini"}
PREFIXES = {"anthropic": ("/v1/messages",), "gemini": ("/v1beta/models/",)}


def test_is_loopback_address() -> None:
    assert is_loopback_address("127.0.0.1") is True
    assert is_loopback_address("::1") is True
    assert is_loopback_address("[::1]") is True
    assert is_loopback_address("localhost") is True
    assert is_loopback_address("10.0.0.1") is False


def test_is_public_static_path() -> None:
    assert is_public_static_path("/index.html") is True
    assert is_public_static_path("/.env") is False
    assert is_public_static_path("/%252eenv") is False


def test_validate_provider_url() -> None:
    assert (
        validate_provider_url("https://api.anthropic.com/v1/messages", HOSTS, PREFIXES)
        == "anthropic"
    )
    assert (
        validate_provider_url(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            HOSTS,
            PREFIXES,
        )
        == "gemini"
    )
    with pytest.raises(ValueError):
        validate_provider_url("http://api.anthropic.com/v1/messages", HOSTS, PREFIXES)
    with pytest.raises(ValueError):
        validate_provider_url("https://evil.example/v1/messages", HOSTS, PREFIXES)


def test_filter_forward_headers_and_body_cap() -> None:
    clean = filter_forward_headers(
        {"Content-Type": "application/json", "Host": "evil"}, {"content-type"}
    )
    assert clean == {"Content-Type": "application/json"}
    with pytest.raises(ValueError):
        filter_forward_headers({"Content-Type": "a\r\nb"}, {"content-type"})
    assert encode_capped_body({"ok": True}, 100) == b'{"ok": true}'
    with pytest.raises(ValueError):
        encode_capped_body({"big": "x" * 100}, 20)
