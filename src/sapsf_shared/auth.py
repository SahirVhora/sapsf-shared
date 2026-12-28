"""Authentication layer for SAP SuccessFactors OData APIs.

Supports three auth methods:
  - basic:       HTTP Basic Auth (username + password)
  - oauth2:      OAuth 2.0 client credentials grant
  - certificate: Mutual TLS with client cert + private key

Credential storage uses the OS keyring when available; falls back to a
local chmod-600 JSON file on headless systems (WSL, CI, etc.).
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import requests
from requests.auth import AuthBase, HTTPBasicAuth

from sapsf_shared.exceptions import AuthError

logger = logging.getLogger(__name__)

_DEFAULT_KEYRING_SERVICE = "sapsf_shared"


def _detect_keyring(service: str) -> bool:
    """Probe whether a keyring backend is functional."""
    try:
        import keyring as _keyring

        _keyring.get_password(service, "__probe__")
        return True
    except Exception as exc:
        logger.debug("Keyring unavailable: %s", exc)
        return False


class CredentialStore:
    """Secure credential storage with keyring fallback to a local JSON file.

    Usage:
        store = CredentialStore(service="my_tool")
        store.set("prd:password", "secret123")
        pwd = store.get("prd:password")
    """

    def __init__(
        self,
        *,
        service: str = _DEFAULT_KEYRING_SERVICE,
        fallback_path: Path | None = None,
    ) -> None:
        self.service = service
        self._use_keyring = _detect_keyring(service)
        if not self._use_keyring:
            logger.warning(
                "No keyring backend available; using local fallback file (chmod 600 applied)."
            )
        self._fallback = fallback_path or self._default_fallback_path()

    # ------------------------------------------------------------------
    # Internal file helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _default_fallback_path() -> Path:
        """XDG-compliant default location: ~/.config/sapsf/secrets.json."""
        xdg = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
        return Path(xdg) / "sapsf" / "secrets.json"

    def _file_load(self) -> dict[str, str]:
        if self._fallback.exists():
            try:
                return json.loads(self._fallback.read_text())
            except Exception as exc:
                logger.warning("Failed to load secrets file %s: %s", self._fallback, exc)
                return {}
        return {}

    def _file_save(self, data: dict[str, str]) -> None:
        # Write atomically: temp file + os.replace avoids data loss on crash/disk-full.
        import tempfile as _tempfile

        try:
            self._fallback.parent.mkdir(parents=True, exist_ok=True)
            tmp_fd, tmp_path = _tempfile.mkstemp(
                dir=str(self._fallback.parent),
                prefix=".secrets.",
                suffix=".tmp",
            )
            try:
                with os.fdopen(tmp_fd, "w") as f:
                    json.dump(data, f, indent=2)
                os.chmod(tmp_path, 0o600)
                os.replace(tmp_path, str(self._fallback))  # atomic on POSIX
            except Exception:
                # Clean up temp file on any write failure
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
                raise
        except OSError as exc:
            raise AuthError(f"Failed to write secrets file: {exc}") from exc

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set(self, key: str, value: str) -> None:
        """Persist *value* under *key*."""
        if self._use_keyring:
            import keyring as _keyring

            _keyring.set_password(self.service, key, value)
        else:
            data = self._file_load()
            data[key] = value
            self._file_save(data)

    def get(self, key: str) -> str | None:
        """Retrieve the value for *key* or None."""
        if self._use_keyring:
            import keyring as _keyring

            return _keyring.get_password(self.service, key)
        return self._file_load().get(key)

    def delete(self, key: str) -> None:
        """Remove *key* from storage."""
        if self._use_keyring:
            import keyring as _keyring

            with contextlib.suppress(Exception):
                _keyring.delete_password(self.service, key)
        else:
            data = self._file_load()
            data.pop(key, None)
            self._file_save(data)

    def clear_alias(self, alias: str) -> None:
        """Delete all keys scoped to *alias*."""
        for suffix in ("password", "client_secret"):
            self.delete(f"{alias}:{suffix}")


# ── OAuth bearer auth ─────────────────────────────────────────────────────


class _BearerAuth(AuthBase):
    """Attaches an OAuth 2.0 Bearer token to every request."""

    def __init__(self, token: str) -> None:
        self._token = token

    def __call__(self, r: requests.PreparedRequest) -> requests.PreparedRequest:
        r.headers["Authorization"] = f"Bearer {self._token}"
        return r


# ── Auth config dataclass ─────────────────────────────────────────────────


@dataclass
class AuthConfig:
    """Immutable authentication configuration for a single SF tenant.

    Fields map cleanly onto the form fields used across your Flask UIs.
    """

    base_url: str
    company_id: str = ""
    auth_type: str = "basic"  # basic | oauth2 | certificate
    username: str = ""
    password: str = ""
    client_id: str = ""
    client_secret: str = ""
    token_url: str = ""
    cert_path: str = ""
    key_path: str = ""
    timeout_sec: int = 30

    # Optional store for persisting / retrieving secrets (lazily initialized on first use)
    store: CredentialStore | None = None

    # ── Validation ─────────────────────────────────────────────────────

    def validate(self) -> None:
        """Raise AuthError if required fields are missing."""
        for label, value in (("base_url", self.base_url), ("token_url", self.token_url)):
            if label == "token_url" and not value:
                continue
            parsed = urllib.parse.urlparse(value)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.fragment
            ):
                raise AuthError(
                    f"{label} must be an HTTPS URL without embedded credentials or fragments"
                )

        if self.auth_type == "basic":
            if not self.username:
                raise AuthError("username is required for basic auth")
            if not self.password:
                raise AuthError("password is required for basic auth")

        elif self.auth_type == "oauth2":
            if not self.client_id:
                raise AuthError("client_id is required for OAuth 2.0")
            if not self.client_secret:
                raise AuthError("client_secret is required for OAuth 2.0")
            if not self.company_id:
                raise AuthError("company_id is required for OAuth 2.0")
            if not self.token_url:
                # Auto-derive from base_url
                parsed = urllib.parse.urlparse(self.base_url)
                self.token_url = f"{parsed.scheme}://{parsed.netloc}/oauth/token"
                logger.debug("Auto-derived token_url: %s", self.token_url)

        elif self.auth_type == "certificate":
            if not self.cert_path or not Path(self.cert_path).is_file():
                raise AuthError(f"cert_path does not exist: {self.cert_path}")
            if not self.key_path or not Path(self.key_path).is_file():
                raise AuthError(f"key_path does not exist: {self.key_path}")
        else:
            raise AuthError(
                f"Unknown auth_type '{self.auth_type}'. Must be one of: basic, oauth2, certificate"
            )

    # ── Persistence helpers (store / load via keyring/file) ────────────

    def _get_store(self) -> CredentialStore:
        """Return the configured CredentialStore, initializing it lazily on first use."""
        if self.store is None:
            self.store = CredentialStore()
        return self.store

    def save_secrets(self) -> None:
        """Persist password or client_secret for this config's base_url."""
        alias = self._alias()
        if self.auth_type == "basic" and self.password:
            self._get_store().set(f"{alias}:password", self.password)
        elif self.auth_type == "oauth2" and self.client_secret:
            self._get_store().set(f"{alias}:client_secret", self.client_secret)

    def load_secrets(self) -> None:
        """Hydrate password / client_secret from the credential store."""
        alias = self._alias()
        if self.auth_type == "basic":
            stored = self._get_store().get(f"{alias}:password")
            if stored:
                self.password = stored
        elif self.auth_type == "oauth2":
            stored = self._get_store().get(f"{alias}:client_secret")
            if stored:
                self.client_secret = stored

    def with_timeout(self, timeout_sec: int) -> AuthConfig:
        """Return a copy of this AuthConfig with ``timeout_sec`` updated."""
        return replace(self, timeout_sec=max(1, int(timeout_sec)))

    def _alias(self) -> str:
        """Derive a short alias from base_url for keyring keys."""
        parsed = urllib.parse.urlparse(self.base_url)
        return parsed.netloc.replace(":", "_")


# ── Auth builder classes ──────────────────────────────────────────────────


class BasicAuth:
    """Builds an HTTPBasicAuth instance + headers from an AuthConfig."""

    @staticmethod
    def build(config: AuthConfig) -> HTTPBasicAuth:
        config.validate()
        # SuccessFactors convention: username@company_id
        if config.company_id and "@" not in config.username:
            user = f"{config.username}@{config.company_id}"
        else:
            user = config.username
        logger.debug("Building BasicAuth for user=%s", user.split("@")[0])
        return HTTPBasicAuth(user, config.password)


class OAuth2Auth:
    """Fetches an OAuth 2.0 access token via client-credentials grant.

    Tokens are cached per (token_url, client_id, company_id) until shortly
    before they expire, so re-creating a client does not hit the token
    endpoint on every call.
    """

    # cache_key -> (access_token, expiry_monotonic)
    _token_cache: dict[tuple[str, str, str], tuple[str, float]] = {}
    # Refresh this many seconds before the reported expiry.
    _EXPIRY_SKEW_SEC = 60

    @staticmethod
    def fetch_token(config: AuthConfig, *, force_refresh: bool = False) -> str:
        config.validate()
        cache_key = (
            config.token_url or "",
            config.client_id or "",
            config.company_id or "",
        )
        if not force_refresh:
            cached = OAuth2Auth._token_cache.get(cache_key)
            if cached and cached[1] > time.monotonic():
                logger.debug("OAuth token served from cache for %s", config.token_url)
                return cached[0]

        # requests handles ``Content-Type: application/x-www-form-urlencoded``
        # and URL-encoding automatically when ``data=`` is a dict.
        payload = {
            "grant_type": "client_credentials",
            "client_id": config.client_id,
            "client_secret": config.client_secret,
            "company_id": config.company_id,
        }

        try:
            # OAuth IdP endpoints never legitimately return 3xx for a
            # client-credentials grant; force allow_redirects=False so a
            # crafted redirect cannot siphon the token.
            resp = requests.post(
                config.token_url,
                data=payload,
                timeout=config.timeout_sec,
                allow_redirects=False,
            )
            if not resp.ok:
                raise AuthError(
                    f"OAuth token request failed: HTTP {resp.status_code}",
                    details=resp.text[:500],
                )
            data = resp.json()
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError(f"OAuth token request failed: {exc}") from exc

        token = data.get("access_token")
        if not token:
            raise AuthError(
                "OAuth response missing access_token",
                details=str(data)[:500],
            )
        try:
            expires_in = int(data.get("expires_in", 0))
        except (TypeError, ValueError):
            expires_in = 0
        if expires_in > OAuth2Auth._EXPIRY_SKEW_SEC:
            expiry = time.monotonic() + expires_in - OAuth2Auth._EXPIRY_SKEW_SEC
            OAuth2Auth._token_cache[cache_key] = (token, expiry)
        logger.debug("OAuth token obtained from %s", config.token_url)
        return token

    @staticmethod
    def build(config: AuthConfig) -> _BearerAuth:
        token = OAuth2Auth.fetch_token(config)
        return _BearerAuth(token)


class CertificateAuth:
    """Validates that cert/key files exist. The actual cert tuple is
    passed directly to requests.Session.cert."""

    @staticmethod
    def build(config: AuthConfig) -> tuple[str, str]:
        config.validate()
        return (config.cert_path, config.key_path)


# ── Unified auth builder ──────────────────────────────────────────────────


def build_requests_auth(config: AuthConfig) -> tuple[Any, Any]:
    """Return (auth_object, cert_tuple) compatible with requests.Session.

    For basic  → (HTTPBasicAuth, None)
    For oauth2 → (_BearerAuth, None)
    For cert   → (None, (cert_path, key_path))
    """
    if config.auth_type == "basic":
        return BasicAuth.build(config), None
    elif config.auth_type == "oauth2":
        return OAuth2Auth.build(config), None
    elif config.auth_type == "certificate":
        return None, CertificateAuth.build(config)
    else:
        raise AuthError(f"Unsupported auth_type: {config.auth_type}")


def with_timeout(auth: AuthConfig, timeout_sec: int) -> AuthConfig:
    """Return a copy of *auth* with ``timeout_sec`` updated (at least 1 second)."""
    return replace(auth, timeout_sec=max(1, int(timeout_sec)))


def build_auth_headers(config: AuthConfig) -> dict[str, str]:
    """Return a dict of Authorization headers for urllib-based callers.

    This is used by tools that prefer urllib over requests (e.g. sf-audit).
    """
    if config.auth_type == "basic":
        config.validate()
        if config.company_id and "@" not in config.username:
            credential_str = f"{config.username}@{config.company_id}:{config.password}"
        else:
            credential_str = f"{config.username}:{config.password}"
        encoded = base64.b64encode(credential_str.encode("utf-8")).decode("utf-8")
        return {"Authorization": f"Basic {encoded}"}

    elif config.auth_type == "oauth2":
        token = OAuth2Auth.fetch_token(config)
        return {"Authorization": f"Bearer {token}"}

    else:
        raise AuthError(f"build_auth_headers does not support auth_type={config.auth_type}")
