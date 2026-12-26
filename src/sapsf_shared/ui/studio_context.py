"""Shared persistent Studio context across local SAP SuccessFactors tools.

Stores non-secret workspace metadata (client name, engagement name, active
tenant alias, theme preference, and Studio Hub URL) in a chmod-600 JSON file
so every tool launched standalone or from ``sf studio`` shares the same
context without re-entering it per port.

Never stores passwords, tokens, OAuth secrets, or API keys.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

VALID_THEMES = frozenset({"system", "light", "dark"})
_MAX_FIELD_LEN = 120
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_STUDIO_URL = "http://127.0.0.1:5000"


@dataclass
class StudioContext:
    """Non-secret active engagement context shared across Studio tools."""

    engagement_name: str = ""
    client_name: str = ""
    active_tenant_alias: str = ""
    theme: str = "system"
    studio_url: str = _DEFAULT_STUDIO_URL
    updated_at: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @property
    def label(self) -> str:
        """Compact display label for the Studio top bar."""
        parts = [p for p in (self.client_name.strip(), self.engagement_name.strip()) if p]
        if parts:
            return " — ".join(parts)
        return "Set engagement"

    @property
    def color_scheme_meta(self) -> str:
        """Value for ``<meta name=\"color-scheme\">``."""
        if self.theme == "light":
            return "light"
        if self.theme == "dark":
            return "dark"
        return "light dark"


def context_path() -> Path:
    """Resolve the Studio context JSON path (honors ``SAPSF_STUDIO_CONTEXT``)."""
    override = os.environ.get("SAPSF_STUDIO_CONTEXT", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "sapsf" / "studio_context.json"


def _sanitize_text(value: Any, max_len: int = _MAX_FIELD_LEN) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text[:max_len]


def _validate_studio_url(url: str) -> str:
    candidate = _sanitize_text(url, 200)
    if not candidate:
        return _DEFAULT_STUDIO_URL
    parsed = urlsplit(candidate)
    if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
        raise ValueError("studio_url must be a loopback http:// URL")
    if parsed.username or parsed.password:
        raise ValueError("studio_url must not contain credentials")
    if parsed.port is None:
        host = f"[{parsed.hostname}]" if parsed.hostname == "::1" else parsed.hostname
        return f"http://{host}"
    host = f"[{parsed.hostname}]" if parsed.hostname == "::1" else parsed.hostname
    return f"http://{host}:{parsed.port}"


def load_context() -> StudioContext:
    """Load the persisted Studio context, returning defaults if absent or corrupt."""
    path = context_path()
    env_studio_url = os.environ.get("SAPSF_STUDIO_URL", "").strip()
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, ValueError):
            raw = {}

    theme = str(raw.get("theme", "system")).strip().lower()
    if theme not in VALID_THEMES:
        theme = "system"

    raw_url = env_studio_url or str(raw.get("studio_url", _DEFAULT_STUDIO_URL))
    try:
        studio_url = _validate_studio_url(raw_url)
    except ValueError:
        studio_url = _DEFAULT_STUDIO_URL

    return StudioContext(
        engagement_name=_sanitize_text(raw.get("engagement_name")),
        client_name=_sanitize_text(raw.get("client_name")),
        active_tenant_alias=_sanitize_text(raw.get("active_tenant_alias")),
        theme=theme,
        studio_url=studio_url,
        updated_at=_sanitize_text(raw.get("updated_at"), 40),
    )


def save_context(updates: dict[str, Any]) -> StudioContext:
    """Atomically merge and persist *updates* into the Studio context file."""
    current = load_context()

    engagement_name = (
        _sanitize_text(updates["engagement_name"])
        if "engagement_name" in updates
        else current.engagement_name
    )
    client_name = (
        _sanitize_text(updates["client_name"]) if "client_name" in updates else current.client_name
    )
    active_tenant_alias = (
        _sanitize_text(updates["active_tenant_alias"])
        if "active_tenant_alias" in updates
        else current.active_tenant_alias
    )

    if "theme" in updates:
        theme = str(updates["theme"] or "system").strip().lower()
        if theme not in VALID_THEMES:
            raise ValueError(f"Invalid theme {theme!r}; expected one of: system, light, dark")
    else:
        theme = current.theme

    if "studio_url" in updates:
        studio_url = _validate_studio_url(str(updates["studio_url"]))
    else:
        studio_url = current.studio_url

    updated = StudioContext(
        engagement_name=engagement_name,
        client_name=client_name,
        active_tenant_alias=active_tenant_alias,
        theme=theme,
        studio_url=studio_url,
        updated_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
    )

    path = context_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=".studio_context.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            json.dump(updated.to_dict(), fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, str(path))
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise

    return updated


def list_known_tenant_aliases() -> list[str]:
    """Return non-secret tenant alias names discovered under ``~/.config/sapsf``.

    Reads only key prefixes or alias names — never returns secret values.
    """
    aliases: set[str] = set()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    config_dir = (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "sapsf"

    secrets_file = config_dir / "secrets.json"
    if secrets_file.exists():
        try:
            data = json.loads(secrets_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in data:
                    if isinstance(key, str) and ":" in key:
                        alias = key.split(":", 1)[0].strip()
                        if alias and len(alias) <= 64:
                            aliases.add(alias)
        except (OSError, ValueError):
            pass

    for filename in ("tenants.json", "instances.json"):
        candidate = config_dir / filename
        if candidate.exists():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in data:
                        if isinstance(key, str) and key.strip() and len(key) <= 64:
                            aliases.add(key.strip())
                elif isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict):
                            alias = str(item.get("alias") or item.get("name") or "").strip()
                            if alias and len(alias) <= 64:
                                aliases.add(alias)
            except (OSError, ValueError):
                pass

    return sorted(aliases)
