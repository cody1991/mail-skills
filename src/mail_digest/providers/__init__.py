from __future__ import annotations

from ..models import AccountConfig
from .base import MailProvider
from .imap import ImapMailProvider


def create_provider(account: AccountConfig) -> MailProvider:
    provider_type = account.provider.lower().strip()
    if provider_type == "imap":
        return ImapMailProvider(account)
    raise ValueError(f"暂不支持的邮箱协议类型: {account.provider}")


__all__ = ["MailProvider", "ImapMailProvider", "create_provider"]
