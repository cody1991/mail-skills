from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from ..models import AccountConfig, EmailMessage
from ..state import FolderCursor


@dataclass(slots=True)
class FetchBatch:
    messages: list[EmailMessage]
    uidvalidity: str | None
    highest_uid: int


class MailProvider(ABC):
    def __init__(self, account: AccountConfig) -> None:
        self.account = account

    @abstractmethod
    def test_connection(self) -> str:
        """Verify credentials and return a short human-readable status message."""

    @abstractmethod
    def fetch_folder(
        self,
        folder: str,
        cursor: FolderCursor,
        cutoff_dt: datetime,
        max_emails: int,
        body_preview_chars: int,
        ignore_cursor: bool = False,
    ) -> FetchBatch:
        """Fetch new emails from a folder without altering their read/unread state."""

    @abstractmethod
    def fetch_by_uid(
        self,
        folder: str,
        uid: int,
        max_chars: int = 8000,
    ) -> EmailMessage | None:
        """Fetch a single email's full content by UID without marking it as read."""

    def set_read_status(self, folder: str, uid: int, is_read: bool) -> None:
        """Update read/unread flag on the remote mail server."""
        raise NotImplementedError(f"{self.account.provider} 暂不支持同步修改已读状态")
