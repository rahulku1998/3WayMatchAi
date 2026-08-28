"""Filesystem backend: treat a watched directory as the mailbox.

Useful in three situations -- a shared drive where the DPR is dropped instead of
mailed, a machine without Outlook automation, and end-to-end rehearsal of the
SAP half of the flow against a saved workbook.
"""

from __future__ import annotations

import datetime as _dt
import logging
import shutil
from pathlib import Path

from ..config import MailConfig
from ..errors import MailError
from ..models import FetchedWorkbook, MailMessage
from .base import MailSource, matching_attachments, safe_filename

log = logging.getLogger(__name__)


class FolderMailSource(MailSource):
    """Each file in the watched directory is presented as a one-attachment mail."""

    def __init__(self, cfg: MailConfig) -> None:
        if cfg.watch_dir is None:
            raise MailError("mail.watch_dir must be set for the folder mail source")
        self.cfg = cfg
        self.watch_dir = cfg.watch_dir

    def list_candidates(self, limit: int = 50) -> list[MailMessage]:
        if not self.watch_dir.exists():
            raise MailError(f"mail.watch_dir does not exist: {self.watch_dir}")

        files = [p for p in self.watch_dir.iterdir() if p.is_file()]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)

        out: list[MailMessage] = []
        for path in files[:limit]:
            stat = path.stat()
            out.append(
                MailMessage(
                    entry_id=str(path.resolve()),
                    # The filename stands in for the subject so the same
                    # subject_patterns config works for both backends.
                    subject=path.name,
                    sender=f"file://{self.watch_dir.name}",
                    received=_dt.datetime.fromtimestamp(stat.st_mtime),
                    attachment_names=(path.name,),
                )
            )
        return out

    def download(self, message: MailMessage, dest_dir: Path) -> FetchedWorkbook:
        source = Path(message.entry_id)
        if not source.exists():
            raise MailError(f"file disappeared before it could be copied: {source}")
        if not matching_attachments([source.name], self.cfg):
            raise MailError(
                f"{source.name} does not match mail.attachment_patterns "
                f"{[p.pattern for p in self.cfg.attachment_patterns]}"
            )

        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = dest_dir / safe_filename(source.name, prefix=f"{stamp}_")
        shutil.copy2(source, out_path)
        return FetchedWorkbook(
            path=out_path, source_mail=message, downloaded_at=_dt.datetime.now()
        )

    def after_success(self, message: MailMessage) -> None:
        if not self.cfg.move_to_folder:
            return
        source = Path(message.entry_id)
        target_dir = self.watch_dir / self.cfg.move_to_folder
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target_dir / source.name))
            log.info("moved %s to %s", source.name, target_dir)
        except OSError as exc:  # pragma: no cover - filesystem specific
            log.warning("could not move %s: %s", source.name, exc)
