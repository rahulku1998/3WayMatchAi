"""Mail source interface and the matching rules shared by every backend."""

from __future__ import annotations

import datetime as _dt
import logging
import re
from abc import ABC, abstractmethod
from pathlib import Path

from ..config import MailConfig
from ..errors import AttachmentError, MailNotFoundError
from ..models import FetchedWorkbook, MailMessage
from ..util.text import clean

log = logging.getLogger(__name__)


def matches_subject(subject: str, cfg: MailConfig) -> bool:
    return any(p.search(subject or "") for p in cfg.subject_patterns)


def matches_sender(sender: str, cfg: MailConfig) -> bool:
    if not cfg.sender_patterns:
        return True
    return any(p.search(sender or "") for p in cfg.sender_patterns)


def matching_attachments(names: list[str], cfg: MailConfig) -> list[str]:
    """Attachment names that look like the DPR workbook, best candidate first."""
    hits = [n for n in names if any(p.search(n) for p in cfg.attachment_patterns)]
    # Prefer real workbooks over inline images that happen to match, and prefer
    # the longest name (usually the one carrying the date).
    hits.sort(key=lambda n: (Path(n).suffix.lower() not in {".xlsx", ".xlsm", ".xls"}, -len(n)))
    return hits


def within_window(received: _dt.datetime, now: _dt.datetime, cfg: MailConfig) -> bool:
    if cfg.lookback_hours <= 0:
        return True
    cutoff = now - _dt.timedelta(hours=cfg.lookback_hours)
    return received >= cutoff


def select_message(
    candidates: list[MailMessage], cfg: MailConfig, *, now: _dt.datetime | None = None
) -> MailMessage:
    """Apply every mail filter and pick the one message to process.

    Kept free of COM so the selection rules can be unit-tested directly.
    """
    now = now or _dt.datetime.now()
    rejected: list[str] = []
    keep: list[MailMessage] = []

    for message in candidates:
        if not within_window(message.received, now, cfg):
            rejected.append(f"{message.subject!r}: outside the {cfg.lookback_hours}h window")
            continue
        if not matches_subject(message.subject, cfg):
            rejected.append(f"{message.subject!r}: subject did not match")
            continue
        if not matches_sender(message.sender, cfg):
            rejected.append(f"{message.subject!r}: sender {message.sender!r} not allowed")
            continue
        if not matching_attachments(list(message.attachment_names), cfg):
            rejected.append(
                f"{message.subject!r}: no attachment matched "
                f"(has {list(message.attachment_names)})"
            )
            continue
        keep.append(message)

    if not keep:
        detail = "\n  - ".join(rejected[:15]) if rejected else "no messages in the folder"
        raise MailNotFoundError(
            f"no DPR mail found in {cfg.folder_path!r} within the last "
            f"{cfg.lookback_hours}h.\nCandidates considered:\n  - {detail}"
        )

    keep.sort(key=lambda m: m.received)
    chosen = keep[-1] if cfg.pick == "latest" else keep[0]
    if len(keep) > 1:
        log.warning(
            "%d mails matched; picked the %s one: %s",
            len(keep),
            cfg.pick,
            chosen.describe(),
        )
    return chosen


def safe_filename(name: str, *, prefix: str = "") -> str:
    """Make an attachment name safe to write to disk."""
    base = clean(name) or "attachment.xlsx"
    base = re.sub(r"[^\w.\- ]+", "_", base).strip().replace(" ", "_")
    base = base.lstrip(".") or "attachment.xlsx"
    return f"{prefix}{base}" if prefix else base


class MailSource(ABC):
    """Something that can hand the agent today's DPR workbook."""

    @abstractmethod
    def list_candidates(self, limit: int = 50) -> list[MailMessage]:
        """Recent messages in the watched folder, newest first."""

    @abstractmethod
    def download(self, message: MailMessage, dest_dir: Path) -> FetchedWorkbook:
        """Save the matching attachment of ``message`` into ``dest_dir``."""

    def after_success(self, message: MailMessage) -> None:  # noqa: B027
        """Post-processing hook (mark read / move to folder).

        Deliberately concrete and empty: a backend that has nothing to do
        after a successful run should not have to implement it.
        """

    def close(self) -> None:  # noqa: B027
        """Release any COM handles. Optional, hence not abstract."""

    def fetch(self, dest_dir: Path, cfg: MailConfig, *, now: _dt.datetime | None = None) -> FetchedWorkbook:
        """Find the DPR mail and download its workbook."""
        candidates = self.list_candidates()
        log.info("inspected %d messages in %s", len(candidates), cfg.folder_path)
        message = select_message(candidates, cfg, now=now)
        log.info("selected mail: %s", message.describe())
        fetched = self.download(message, dest_dir)
        if not fetched.path.exists() or fetched.path.stat().st_size == 0:
            raise AttachmentError(
                f"attachment saved to {fetched.path} but the file is empty"
            )
        log.info(
            "downloaded %s (%.1f KB)", fetched.path.name, fetched.path.stat().st_size / 1024
        )
        return fetched
