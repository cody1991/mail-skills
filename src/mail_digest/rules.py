from __future__ import annotations

from .models import EmailMessage, RulesConfig, TriageResult


def _first_line(text: str, max_len: int = 120) -> str:
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned[:max_len] + ("..." if len(cleaned) > max_len else "")
    return ""


def apply_rules(email: EmailMessage, rules: RulesConfig) -> TriageResult | None:
    """Apply fast local rules before invoking an LLM.

    Returns a TriageResult if matched, otherwise None so the email can be sent to the LLM.
    """
    sender_blob = f"{email.sender_name} {email.sender_email}".lower()
    subject_lower = email.subject.lower()

    for pattern in rules.vip_senders:
        pat = pattern.strip().lower()
        if pat and pat in sender_blob:
            return TriageResult(
                email=email,
                priority="high",
                needs_attention=True,
                reason=f"命中 VIP 发件人规则: {pattern}",
                summary=_first_line(email.snippet) or email.subject,
                action="请尽快查看邮件详情",
                source="rule",
            )

    for kw in rules.vip_keywords:
        pat = kw.strip().lower()
        if pat and pat in subject_lower:
            return TriageResult(
                email=email,
                priority="high",
                needs_attention=True,
                reason=f"命中高优主题关键词: {kw}",
                summary=_first_line(email.snippet) or email.subject,
                action="建议及时核对并处理",
                source="rule",
            )

    for pattern in rules.ignore_senders:
        pat = pattern.strip().lower()
        if pat and pat in sender_blob:
            return TriageResult(
                email=email,
                priority="low",
                needs_attention=False,
                reason=f"命中忽略发件人规则: {pattern}",
                summary=email.subject,
                action="",
                source="rule",
            )

    for kw in rules.ignore_keywords:
        pat = kw.strip().lower()
        if pat and pat in subject_lower:
            return TriageResult(
                email=email,
                priority="low",
                needs_attention=False,
                reason=f"命中忽略主题关键词: {kw}",
                summary=email.subject,
                action="",
                source="rule",
            )

    return None
