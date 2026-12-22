from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

PriorityLevel = Literal["high", "medium", "low"]


@dataclass(slots=True)
class AccountConfig:
    name: str
    label: str
    provider: str = "imap"
    enabled: bool = True
    host: str = ""
    port: int = 993
    use_ssl: bool = True
    username: str = ""
    password: str = ""
    folders: list[str] = field(default_factory=lambda: ["INBOX"])
    timeout_seconds: int = 30


@dataclass(slots=True)
class GeneralConfig:
    lookback_hours: int = 24
    max_emails_per_account: int = 50
    body_preview_chars: int = 1200
    report_dir: str = "reports"
    state_file: str = "data/state.json"
    archive_dir: str = "~/.local/share/mail-skills/archive"


@dataclass(slots=True)
class LLMConfig:
    enabled: bool = True
    api_base: str = ""
    api_key: str = ""
    model: str = ""
    timeout_seconds: int = 30
    user_context: str = (
        "关注需要回复的工作/个人邮件、账单与付款提醒、安全告警、重要审批或截止日期；"
        "忽略广告、营销推广、常规验证码、纯订阅资讯。"
    )

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.api_base.strip() and self.model.strip())


@dataclass(slots=True)
class RulesConfig:
    vip_senders: list[str] = field(default_factory=list)
    vip_keywords: list[str] = field(default_factory=list)
    ignore_senders: list[str] = field(default_factory=list)
    ignore_keywords: list[str] = field(default_factory=list)


@dataclass(slots=True)
class NotifyConfig:
    macos_notification: bool = True
    wecom_webhook_url: str = ""
    only_notify_when_attention_needed: bool = True


@dataclass(slots=True)
class AppConfig:
    general: GeneralConfig = field(default_factory=GeneralConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    rules: RulesConfig = field(default_factory=RulesConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    accounts: list[AccountConfig] = field(default_factory=list)


@dataclass(slots=True)
class EmailMessage:
    account_name: str
    account_label: str
    folder: str
    uid: int
    message_id: str
    subject: str
    sender_name: str
    sender_email: str
    received_at: datetime
    snippet: str
    is_unread: bool = True
    body_html: str = ""

    @property
    def sender_display(self) -> str:
        if self.sender_name and self.sender_email and self.sender_name != self.sender_email:
            return f"{self.sender_name} <{self.sender_email}>"
        return self.sender_email or self.sender_name or "(未知发件人)"


@dataclass(slots=True)
class TriageResult:
    email: EmailMessage
    priority: PriorityLevel
    needs_attention: bool
    reason: str
    summary: str
    action: str = ""
    source: str = "rule"  # "rule" | "llm" | "fallback"
