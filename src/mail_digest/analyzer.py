from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from typing import Any

from .models import EmailMessage, LLMConfig, PriorityLevel, RulesConfig, TriageResult
from .rules import apply_rules

_SYSTEM_PROMPT = """你是一个严谨的个人邮件分拣助手。你会收到一批最近收到的邮件，请判断每封邮件是否需要用户关注或处理。

分级标准：
- high（需要关注）：需要用户回复/决策/审批、带有截止时间、账单/扣款/发票、账号安全或异常告警、重要个人/工作沟通。
- medium（建议留意）：有参考价值的工作进展、日程/物流变动、重要服务通知，但不需要立刻处理。
- low（可忽略）：广告营销、推广促销、自动抄送且无行动项、普通订阅资讯、验证码等低价值通知。

请严格只返回一个 JSON 数组（不要输出任何额外说明），每个元素对应一封邮件，格式如下：
[
  {
    "id": "输入中的 id",
    "priority": "high" | "medium" | "low",
    "needs_attention": true | false,
    "summary": "一句话中文摘要（不超过 40 字）",
    "reason": "简短判定理由（不超过 25 字）",
    "action": "建议下一步动作（无需处理则留空字符串）"
  }
]
"""


def _extract_json_array(text: str) -> list[dict[str, Any]]:
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, list):
        raise ValueError("LLM 返回内容不是 JSON 数组")
    return [item for item in parsed if isinstance(item, dict)]


def _fallback_result(email: EmailMessage, reason: str) -> TriageResult:
    first_line = ""
    for line in email.snippet.splitlines():
        if line.strip():
            first_line = line.strip()[:100]
            break
    return TriageResult(
        email=email,
        priority="medium" if email.is_unread else "low",
        needs_attention=email.is_unread,
        reason=reason,
        summary=first_line or email.subject,
        action="未启用 AI，建议人工扫一眼" if email.is_unread else "",
        source="fallback",
    )


def _call_openai_compatible(
    llm: LLMConfig,
    batch: list[tuple[str, EmailMessage]],
) -> dict[str, dict[str, Any]]:
    url = llm.api_base.rstrip("/") + "/chat/completions"
    items_payload = [
        {
            "id": item_id,
            "mailbox": msg.account_label,
            "from": msg.sender_display,
            "subject": msg.subject,
            "received_at": msg.received_at.strftime("%Y-%m-%d %H:%M"),
            "unread": msg.is_unread,
            "snippet": msg.snippet,
        }
        for item_id, msg in batch
    ]

    user_prompt = (
        f"用户偏好说明：{llm.user_context}\n\n"
        f"请分拣以下 {len(items_payload)} 封邮件：\n"
        f"{json.dumps(items_payload, ensure_ascii=False, indent=2)}"
    )

    body = {
        "model": llm.model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }

    headers = {"Content-Type": "application/json"}
    if llm.api_key:
        headers["Authorization"] = f"Bearer {llm.api_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    with urllib.request.urlopen(req, timeout=llm.timeout_seconds) as resp:
        resp_data = json.loads(resp.read().decode("utf-8"))

    content = resp_data["choices"][0]["message"]["content"]
    parsed_list = _extract_json_array(content)
    return {str(item.get("id", "")): item for item in parsed_list}


def _normalize_priority(raw: Any) -> PriorityLevel:
    val = str(raw).lower().strip()
    if val in ("high", "medium", "low"):
        return val  # type: ignore[return-value]
    return "medium"


def triage_emails(
    emails: list[EmailMessage],
    rules: RulesConfig,
    llm: LLMConfig,
    batch_size: int = 10,
) -> list[TriageResult]:
    results: list[TriageResult] = []
    pending: list[tuple[str, EmailMessage]] = []

    for idx, msg in enumerate(emails):
        rule_hit = apply_rules(msg, rules)
        if rule_hit is not None:
            results.append(rule_hit)
        else:
            pending.append((f"m{idx}", msg))

    if not pending:
        return results

    if not llm.is_configured:
        for _, msg in pending:
            results.append(_fallback_result(msg, "未配置大模型，按未读状态归类"))
        return results

    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        try:
            llm_map = _call_openai_compatible(llm, batch)
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"[warn] 大模型分拣调用失败，降级为本地归类: {exc}", file=sys.stderr)
            for _, msg in batch:
                results.append(_fallback_result(msg, "大模型调用失败，已降级保留"))
            continue

        for item_id, msg in batch:
            verdict = llm_map.get(item_id)
            if not verdict:
                results.append(_fallback_result(msg, "大模型未返回该邮件结果"))
                continue
            priority = _normalize_priority(verdict.get("priority"))
            needs_attention = bool(verdict.get("needs_attention", priority == "high"))
            results.append(
                TriageResult(
                    email=msg,
                    priority=priority,
                    needs_attention=needs_attention,
                    reason=str(verdict.get("reason", "")).strip() or "AI 综合判断",
                    summary=str(verdict.get("summary", "")).strip() or msg.subject,
                    action=str(verdict.get("action", "")).strip(),
                    source="llm",
                )
            )

    priority_rank = {"high": 0, "medium": 1, "low": 2}
    results.sort(
        key=lambda r: (priority_rank[r.priority], -r.email.received_at.timestamp())
    )
    return results
