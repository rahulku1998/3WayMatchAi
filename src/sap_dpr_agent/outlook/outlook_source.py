"""Outlook desktop backend, driven through MAPI/COM.

Uses the locally running Outlook profile, so it inherits the user's existing
authentication -- no mailbox password is stored anywhere by this agent.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import logging
from pathlib import Path

from ..config import MailConfig
from ..errors import AttachmentError, MailError
from ..models import FetchedWorkbook, MailMessage
from ..util.text import clean
from .base import MailSource, matching_attachments, safe_filename

log = logging.getLogger(__name__)

OL_FOLDER_INBOX = 6
OL_MAIL_ITEM = 43  # olMail; skips meeting requests, reports, etc.


class OutlookMailSource(MailSource):
    """Reads the DPR mail from the desktop Outlook client."""

    def __init__(self, cfg: MailConfig) -> None:
        self.cfg = cfg
        self._app = None
        self._namespace = None
        self._folder = None
        self._items_by_id: dict[str, object] = {}

    # -- COM plumbing ------------------------------------------------------- #

    def _connect(self) -> None:
        if self._folder is not None:
            return
        try:
            import pythoncom  # type: ignore[import-not-found]
            import win32com.client  # type: ignore[import-not-found]
        except ImportError as exc:
            raise MailError(
                "Outlook automation needs pywin32 on Windows "
                "(pip install pywin32). Use mail.source: folder to run without it."
            ) from exc

        with contextlib.suppress(Exception):  # pragma: no cover - already initialised
            pythoncom.CoInitialize()

        try:
            self._app = win32com.client.Dispatch("Outlook.Application")
            self._namespace = self._app.GetNamespace("MAPI")
        except Exception as exc:
            raise MailError(
                f"could not attach to Outlook: {exc}. Outlook must be installed and "
                "running as the same Windows user as this agent."
            ) from exc

        self._folder = self._resolve_folder()
        log.info("connected to Outlook folder %r", self.cfg.folder_path)

    def _resolve_folder(self):
        """Walk ``mail.folder_path`` (``Inbox/Production Reports``) to a folder."""
        ns = self._namespace
        parts = [p for p in self.cfg.folder_path.replace("\\", "/").split("/") if p.strip()]
        if not parts:
            parts = ["Inbox"]

        root = None
        if self.cfg.store:
            wanted = self.cfg.store.strip().lower()
            for i in range(1, ns.Folders.Count + 1):
                store = ns.Folders.Item(i)
                if clean(store.Name).lower() == wanted:
                    root = store
                    break
            if root is None:
                available = [
                    clean(ns.Folders.Item(i).Name) for i in range(1, ns.Folders.Count + 1)
                ]
                raise MailError(
                    f"Outlook store {self.cfg.store!r} not found. Available: {available}"
                )

        if root is None:
            if parts[0].strip().lower() == "inbox":
                current = ns.GetDefaultFolder(OL_FOLDER_INBOX)
                parts = parts[1:]
            else:
                raise MailError(
                    "mail.folder_path must start with 'Inbox' when mail.store is not "
                    f"set (got {self.cfg.folder_path!r})"
                )
        else:
            current = root

        for part in parts:
            wanted = part.strip().lower()
            found = None
            for i in range(1, current.Folders.Count + 1):
                child = current.Folders.Item(i)
                if clean(child.Name).lower() == wanted:
                    found = child
                    break
            if found is None:
                available = [
                    clean(current.Folders.Item(i).Name)
                    for i in range(1, current.Folders.Count + 1)
                ]
                raise MailError(
                    f"Outlook subfolder {part!r} not found under "
                    f"{clean(current.Name)!r}. Available: {available}"
                )
            current = found
        return current

    # -- MailSource --------------------------------------------------------- #

    def list_candidates(self, limit: int = 50) -> list[MailMessage]:
        self._connect()
        items = self._folder.Items
        # Sort in Outlook and filter in Python. Items.Restrict date syntax is
        # locale-dependent and silently returns nothing on a mismatched profile,
        # which would look exactly like "the DPR did not arrive today".
        try:
            items.Sort("[ReceivedTime]", True)
        except Exception as exc:  # pragma: no cover - depends on folder type
            log.warning("could not sort Outlook items (%s); reading in folder order", exc)

        self._items_by_id.clear()
        out: list[MailMessage] = []
        count = 0
        item = items.GetFirst()
        while item is not None and count < limit:
            count += 1
            try:
                message = self._to_message(item)
            except Exception as exc:  # pragma: no cover - odd items in a mailbox
                log.debug("skipping unreadable Outlook item: %s", exc)
                item = items.GetNext()
                continue
            if message is not None:
                self._items_by_id[message.entry_id] = item
                out.append(message)
            item = items.GetNext()
        return out

    def _to_message(self, item) -> MailMessage | None:
        try:
            if int(getattr(item, "Class", 0)) != OL_MAIL_ITEM:
                return None
        except Exception:
            return None

        if self.cfg.require_unread and not bool(getattr(item, "UnRead", False)):
            return None

        received = getattr(item, "ReceivedTime", None)
        received_dt = _coerce_datetime(received)

        names: list[str] = []
        try:
            attachments = item.Attachments
            for i in range(1, attachments.Count + 1):
                names.append(clean(attachments.Item(i).FileName))
        except Exception as exc:  # pragma: no cover
            log.debug("could not read attachments: %s", exc)

        return MailMessage(
            entry_id=str(item.EntryID),
            subject=clean(getattr(item, "Subject", "")),
            sender=_sender_address(item),
            received=received_dt,
            attachment_names=tuple(names),
        )

    def download(self, message: MailMessage, dest_dir: Path) -> FetchedWorkbook:
        self._connect()
        item = self._items_by_id.get(message.entry_id)
        if item is None:
            item = self._namespace.GetItemFromID(message.entry_id)
        if item is None:
            raise MailError(f"mail {message.subject!r} disappeared before download")

        wanted = matching_attachments(list(message.attachment_names), self.cfg)
        if not wanted:
            raise AttachmentError(
                f"mail {message.subject!r} has no attachment matching "
                f"{[p.pattern for p in self.cfg.attachment_patterns]}"
            )
        target_name = wanted[0]

        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = dest_dir / safe_filename(target_name, prefix=f"{stamp}_")

        attachments = item.Attachments
        for i in range(1, attachments.Count + 1):
            attachment = attachments.Item(i)
            if clean(attachment.FileName) != target_name:
                continue
            try:
                attachment.SaveAsFile(str(out_path))
            except Exception as exc:
                raise AttachmentError(
                    f"could not save {target_name!r} to {out_path}: {exc}"
                ) from exc
            break
        else:  # pragma: no cover - list came from the same item
            raise AttachmentError(f"attachment {target_name!r} vanished from the mail")

        return FetchedWorkbook(
            path=out_path, source_mail=message, downloaded_at=_dt.datetime.now()
        )

    def after_success(self, message: MailMessage) -> None:
        item = self._items_by_id.get(message.entry_id)
        if item is None:
            return
        try:
            if self.cfg.mark_as_read and bool(getattr(item, "UnRead", False)):
                item.UnRead = False
                item.Save()
            if self.cfg.move_to_folder:
                target = self._find_sibling(self.cfg.move_to_folder)
                if target is not None:
                    item.Move(target)
                    log.info("moved processed mail to %r", self.cfg.move_to_folder)
        except Exception as exc:  # pragma: no cover - cosmetic step
            log.warning("post-processing of the mail failed: %s", exc)

    def _find_sibling(self, name: str):
        parent = self._folder.Parent
        wanted = name.strip().lower()
        for container in (self._folder, parent):
            try:
                for i in range(1, container.Folders.Count + 1):
                    child = container.Folders.Item(i)
                    if clean(child.Name).lower() == wanted:
                        return child
            except Exception:  # pragma: no cover
                continue
        log.warning("mail.move_to_folder %r not found; leaving the mail in place", name)
        return None

    def close(self) -> None:
        self._items_by_id.clear()
        self._folder = None
        self._namespace = None
        self._app = None
        try:
            import pythoncom  # type: ignore[import-not-found]

            pythoncom.CoUninitialize()
        except Exception:  # pragma: no cover
            pass


def _coerce_datetime(value) -> _dt.datetime:
    """pywin32 hands back a PyTime; normalise it to a naive local datetime."""
    if value is None:
        return _dt.datetime.now()
    if isinstance(value, _dt.datetime):
        return value.replace(tzinfo=None)
    try:
        return _dt.datetime(
            int(value.year),
            int(value.month),
            int(value.day),
            int(value.hour),
            int(value.minute),
            int(value.second),
        )
    except Exception:  # pragma: no cover - unexpected COM type
        return _dt.datetime.now()


def _sender_address(item) -> str:
    """Get an SMTP address even when Exchange reports an X.500 DN."""
    address = clean(getattr(item, "SenderEmailAddress", ""))
    if address and "@" in address:
        return address
    try:
        sender = item.Sender
        if sender is not None:
            exchange_user = sender.GetExchangeUser()
            if exchange_user is not None:
                smtp = clean(exchange_user.PrimarySmtpAddress)
                if smtp:
                    return smtp
    except Exception:  # pragma: no cover - non-Exchange or restricted
        pass
    return address or clean(getattr(item, "SenderName", ""))
