from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .models import TriageResult


@dataclass(slots=True)
class AccountScanSummary:
    account_name: str
    account_label: str
    fetched_count: int = 0
    error: str = ""


def render_markdown_report(
    run_time: datetime,
    summaries: list[AccountScanSummary],
    results: list[TriageResult],
) -> str:
    high = [r for r in results if r.priority == "high"]
    medium = [r for r in results if r.priority == "medium"]
    low = [r for r in results if r.priority == "low"]

    lines: list[str] = [
        f"# 每日邮箱简报 ({run_time.strftime('%Y-%m-%d %H:%M')})",
        "",
        f"共扫描 **{len(results)}** 封新邮件：需关注 **{len(high)}** 封，建议留意 **{len(medium)}** 封，可忽略 **{len(low)}** 封。",
        "",
        "## 邮箱扫描状态",
        "",
        "| 邮箱 | 新邮件数 | 状态 |",
        "| --- | ---: | --- |",
    ]

    for s in summaries:
        status = f"失败: {s.error}" if s.error else "正常"
        lines.append(f"| {s.account_label} (`{s.account_name}`) | {s.fetched_count} | {status} |")

    lines.append("")

    if high:
        lines.extend(["## 需要关注", ""])
        for item in high:
            e = item.email
            read_tag = "未读" if e.is_unread else "已读"
            lines.append(f"### [{e.account_label}] {e.subject}")
            lines.append(
                f"- 发件人: {e.sender_display} | 时间: {e.received_at.strftime('%Y-%m-%d %H:%M')} | 状态: {read_tag}"
            )
            lines.append(f"- 摘要: {item.summary}")
            lines.append(f"- 理由: {item.reason}")
            if item.action:
                lines.append(f"- 建议动作: {item.action}")
            lines.append("")
    else:
        lines.extend(["## 需要关注", "", "本次没有需要立即关注的邮件。", ""])

    if medium:
        lines.extend(["## 建议留意", ""])
        for item in medium:
            e = item.email
            lines.append(
                f"- **[{e.account_label}] {e.subject}** ({e.sender_display}, {e.received_at.strftime('%m-%d %H:%M')})"
            )
            lines.append(f"  摘要: {item.summary}（{item.reason}）")
        lines.append("")

    if low:
        lines.extend(["## 已忽略", ""])
        for item in low:
            e = item.email
            lines.append(
                f"- [{e.account_label}] {e.subject} — {e.sender_email or e.sender_name}（{item.reason}）"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def save_report(report_dir: Path, run_time: datetime, content: str) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{run_time.strftime('%Y-%m-%d')}.md"
    if report_path.exists():
        existing = report_path.read_text(encoding="utf-8").rstrip()
        content = existing + "\n\n---\n\n" + content
    report_path.write_text(content, encoding="utf-8")
    return report_path


def render_wecom_markdown(
    run_time: datetime,
    results: list[TriageResult],
    report_path: Path | None = None,
) -> str:
    high = [r for r in results if r.priority == "high"]
    medium = [r for r in results if r.priority == "medium"]
    low = [r for r in results if r.priority == "low"]

    lines = [
        f"## 每日邮箱简报 ({run_time.strftime('%m-%d %H:%M')})",
        f"新邮件 **{len(results)}** 封：需关注 **{len(high)}** | 留意 **{len(medium)}** | 忽略 **{len(low)}**",
    ]
    if high:
        lines.append("")
        lines.append("**需关注邮件：**")
        for item in high[:8]:
            e = item.email
            lines.append(f"- [{e.account_label}] **{e.subject}** — {item.summary}")
    if medium:
        lines.append("")
        lines.append("**建议留意：**")
        for item in medium[:5]:
            e = item.email
            lines.append(f"- [{e.account_label}] {e.subject}")
    if report_path is not None:
        lines.append("")
        lines.append(f"完整报告已保存至: `{report_path}`")
    return "\n".join(lines)
