"""Standard external data-directory resolution for local SAP SuccessFactors tools.

Keeps runtime SQLite databases, snapshots, run outputs, and caches outside Git
repositories under ``~/.sapsf/<app_name>`` (or ``$SAPSF_DATA_ROOT/<app_name>``)
with owner-only directory permissions on POSIX systems.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def app_data_dir(
    app_name: str,
    *,
    env_var: str | None = None,
    base_dir: Path | None = None,
    create: bool = True,
) -> Path:
    """Resolve (and optionally create) an external per-app data directory.

    Precedence:
      1. ``os.environ[env_var]`` when ``env_var`` is provided and non-empty.
      2. ``base_dir / app_name`` when ``base_dir`` is provided.
      3. ``$SAPSF_DATA_ROOT / app_name`` when ``SAPSF_DATA_ROOT`` is non-empty.
      4. ``Path.home() / ".sapsf" / app_name``.
    """
    if not app_name or not _APP_NAME_RE.match(app_name) or ".." in app_name:
        raise ValueError(f"Invalid app_name {app_name!r}: expected a safe slug")

    override = os.environ.get(env_var, "").strip() if env_var else ""
    if override:
        target = Path(override).expanduser()
    elif base_dir is not None:
        target = Path(base_dir).expanduser() / app_name
    else:
        root_env = os.environ.get("SAPSF_DATA_ROOT", "").strip()
        root = Path(root_env).expanduser() if root_env else Path.home() / ".sapsf"
        target = root / app_name

    if create:
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            target.chmod(0o700)

    return target
