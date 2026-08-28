"""Logging configuration: readable console output plus a durable run log."""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path

_CONSOLE_FMT = "%(asctime)s %(levelname)-7s %(name)-28s %(message)s"
_FILE_FMT = "%(asctime)s %(levelname)-7s %(name)s %(filename)s:%(lineno)d %(message)s"

_SECRET_HINTS = ("password", "passwd", "secret", "token", "credential")


class SecretFilter(logging.Filter):
    """Belt-and-braces guard against a credential reaching the log file."""

    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or []) if s]

    def add(self, secret: str) -> None:
        if secret and secret not in self._secrets:
            self._secrets.append(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        redacted = message
        for secret in self._secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "***")
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


SECRET_FILTER = SecretFilter()


def setup_logging(
    log_dir: Path | None = None,
    *,
    level: int = logging.INFO,
    run_id: str | None = None,
    quiet: bool = False,
) -> Path | None:
    """Configure root logging. Returns the log file path when one is used."""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    console = logging.StreamHandler(stream=sys.stderr)
    console.setLevel(logging.WARNING if quiet else level)
    console.setFormatter(logging.Formatter(_CONSOLE_FMT, datefmt="%H:%M:%S"))
    console.addFilter(SECRET_FILTER)
    root.addHandler(console)

    log_path: Path | None = None
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path = log_dir / f"dpr-{stamp}.log"
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter(_FILE_FMT))
        file_handler.addFilter(SECRET_FILTER)
        root.addHandler(file_handler)

    # The COM plumbing is chatty and adds nothing at INFO.
    for noisy in ("comtypes", "win32com", "pywintypes"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    return log_path


def register_secret(secret: str) -> None:
    """Register a value that must never appear in logs."""
    SECRET_FILTER.add(secret)


def looks_secret(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in _SECRET_HINTS)
