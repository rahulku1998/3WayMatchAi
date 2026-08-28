"""Mail retrieval: Outlook via COM, or a watched folder."""

from ..config import MailConfig
from .base import MailSource, select_message
from .folder_source import FolderMailSource
from .outlook_source import OutlookMailSource

__all__ = [
    "MailSource",
    "OutlookMailSource",
    "FolderMailSource",
    "select_message",
    "create_mail_source",
]


def create_mail_source(cfg: MailConfig) -> MailSource:
    """Build the mail source named by ``mail.source``."""
    if cfg.source == "folder":
        return FolderMailSource(cfg)
    return OutlookMailSource(cfg)
