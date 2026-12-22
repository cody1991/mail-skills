from __future__ import annotations

from ..models import AccountConfig
from .apple_mail import AppleMailProvider
from .base import MailProvider
from .imap import ImapMailProvider


def create_provider(account: AccountConfig) -> MailProvider:
    provider_type = account.provider.lower().strip()
    if provider_type == "imap":
        return ImapMailProvider(account)
    if provider_type == "apple_mail":
        return AppleMailProvider(account)
    raise ValueError(f"暂不支持的邮箱协议类型: {account.provider}")


__all__ = ["MailProvider", "ImapMailProvider", "AppleMailProvider", "create_provider"]
