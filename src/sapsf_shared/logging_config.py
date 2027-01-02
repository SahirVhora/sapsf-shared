"""Logging setup shared across SAP SuccessFactors tools.

Provides a consistent, pretty log format (coloured in the console, plain in files)
with sensible defaults. Tools call setup_logging() once at startup.

Also includes a CredentialRedactionFilter that strips passwords and tokens
from log messages before they hit handlers.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from .redaction import redact, redact_fields

_RichHandler: Any
try:
    from rich.logging import RichHandler as _RichHandler
except ImportError:  # pragma: no cover - optional dependency fallback
    _RichHandler = None

_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class CredentialRedactionFilter(logging.Filter):
    """Protect rendered arguments, structured fields and cached exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            # Interpolate before masking so placeholders and mapping arguments survive.
            try:
                record.msg = redact(record.getMessage())
            except (ValueError, TypeError, KeyError, OverflowError):
                record.msg = "[Invalid log format - arguments omitted]"
            record.args = ()
        else:
            record.msg = redact_fields(record.msg)
        for key, value in redact_fields(
            {k: v for k, v in vars(record).items() if k not in _STANDARD}
        ).items():
            setattr(record, key, value)
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            # Prevent Rich and other handlers from rendering the original exception again.
            record.exc_info = None
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def protect_handlers(logger: logging.Logger | None = None) -> None:
    """Attach once per destination without reconfiguring existing handlers."""
    for handler in (logger or logging.getLogger()).handlers:
        if not any(isinstance(item, CredentialRedactionFilter) for item in handler.filters):
            handler.addFilter(CredentialRedactionFilter())


class ColoredFormatter(logging.Formatter):
    """Simple colourised formatter for console output (no Rich dependency)."""

    _COLORS = {
        "DEBUG": "\033[36m",  # cyan
        "INFO": "\033[32m",  # green
        "WARNING": "\033[33m",  # yellow
        "ERROR": "\033[31m",  # red
        "CRITICAL": "\033[35m",  # magenta
    }
    _RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self._COLORS.get(record.levelname, "")
        original = record.levelname
        try:
            record.levelname = f"{color}{original}{self._RESET}"
            return super().format(record)
        finally:
            record.levelname = original


def setup_logging(
    level: int | str = logging.INFO,
    *,
    log_dir: Path | str | None = None,
    log_file: str | None = None,
    max_bytes: int = 5_000_000,
    backup_count: int = 3,
    rich_console: bool = True,
    format_str: str | None = None,
    enable_redaction: bool = True,
) -> None:
    """Configure root logging for an SAP SF tool.

    Args:
        level: Log level (e.g. logging.DEBUG or "DEBUG")
        log_dir: Directory for rotating file logs. If None, no file handler.
        log_file: Filename inside log_dir. Defaults to "app.log"
        max_bytes: Max size per log file before rotation
        backup_count: Number of backup files to keep
        rich_console: Use RichHandler (pretty) instead of plain StreamHandler
        format_str: Override the default log format string
        enable_redaction: Apply credential redaction filter (default: True)
    """
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)

    fmt = format_str or "%(asctime)s %(levelname)s %(name)s: %(message)s"
    handlers: list[logging.Handler] = []

    # Console handler
    console_handler: logging.Handler
    if rich_console and _RichHandler is not None:
        try:
            console_handler = _RichHandler(
                show_time=True,
                show_path=False,
                rich_tracebacks=True,
            )
            console_handler.setFormatter(logging.Formatter(fmt))
        except Exception:
            # Fallback if Rich handler fails to initialize
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setFormatter(ColoredFormatter(fmt))
    else:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(ColoredFormatter(fmt))

    if enable_redaction:
        console_handler.addFilter(CredentialRedactionFilter())
    handlers.append(console_handler)

    # File handler
    if log_dir is not None:
        log_path = Path(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)
        file_name = log_file or "app.log"
        file_handler = RotatingFileHandler(
            log_path / file_name,
            maxBytes=max_bytes,
            backupCount=backup_count,
        )
        file_handler.setFormatter(logging.Formatter(fmt))
        if enable_redaction:
            file_handler.addFilter(CredentialRedactionFilter())
        handlers.append(file_handler)

    logging.basicConfig(
        level=level,
        handlers=handlers,
        force=True,  # override any existing basicConfig
    )
