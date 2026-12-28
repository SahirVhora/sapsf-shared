"""Fast stale-code and SDK-capability checks for local web servers."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

_IGNORED_DIRS = frozenset({"__pycache__", ".venv", ".git", "node_modules"})


def code_fingerprint(
    root: Path,
    *,
    extensions: tuple[str, ...] = (".py", ".html"),
) -> str:
    """Hash relative paths, mtimes (ns), and sizes of source files under *root*."""
    digest = hashlib.sha256()
    base = Path(root).resolve()
    if not base.exists():
        return digest.hexdigest()
    files: list[Path] = []
    for ext in extensions:
        pattern = f"*{ext}" if ext.startswith(".") else f"*.{ext}"
        for path in base.rglob(pattern):
            if any(part in _IGNORED_DIRS for part in path.parts):
                continue
            if path.is_file():
                files.append(path)
    for path in sorted(set(files), key=lambda p: str(p.relative_to(base))):
        stat = path.stat()
        rel = path.relative_to(base).as_posix()
        digest.update(f"{rel}|{stat.st_mtime_ns}|{stat.st_size}\n".encode())
    return digest.hexdigest()


def sdk_problem() -> str:
    """Return a user-facing message when ``sapsf_shared`` lacks required capabilities."""
    try:
        import sapsf_shared
        from sapsf_shared.client import SFClient
    except ImportError:
        return "The sapsf_shared package is not installed."
    missing = [name for name in ("get_metadata", "get_count") if not hasattr(SFClient, name)]
    if not missing:
        return ""
    return (
        f"The sapsf_shared package loaded from {sapsf_shared.__file__} is missing "
        f"{', '.join(f'SFClient.{m}' for m in missing)}. Reinstall _shared in editable mode."
    )


class ServerHealth:
    """Tracks whether code on disk changed since the local server started."""

    def __init__(
        self,
        root: Path,
        *,
        extensions: tuple[str, ...] = (".py", ".html"),
    ) -> None:
        self.root = Path(root).resolve()
        self.extensions = extensions
        self.started_with = code_fingerprint(self.root, extensions=self.extensions)

    @property
    def asset_version(self) -> str:
        return self.started_with[:12]

    def status(self) -> dict[str, Any]:
        try:
            changed = code_fingerprint(self.root, extensions=self.extensions) != self.started_with
        except OSError:
            changed = True
        return {
            "code_changed": changed,
            "sdk_problem": sdk_problem(),
            "asset_version": self.asset_version,
        }
