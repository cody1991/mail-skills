from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from .models import NotifyConfig, TriageResult
from .report import render_wecom_markdown


def send_macos_notification(title: str, subtitle: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    script = (
        "on run argv\n"
        "  display notification (item 3 of argv) with title (item 1 of argv) subtitle (item 2 of argv)\n"
        "end run"
    )
    try:
        subprocess.run(
            ["osascript", "-e", script, title, subtitle, message],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except Exception as exc:
        print(f"[warn] macOS 系统通知发送失败: {exc}", file=sys.stderr)


def send_wecom_webhook(webhook_url: str, markdown_content: str) -> None:
    payload = {
        "msgtype": "markdown",
        "markdown": {"content": markdown_content},
    }
    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"[warn] 企业微信 Webhook 推送失败: {exc}", file=sys.stderr)


def dispatch_notifications(
    notify_cfg: NotifyConfig,
    run_time: datetime,
    results: list[TriageResult],
    report_path: Path | None = None,
) -> None:
    high = [r for r in results if r.priority == "high"]
    attention_count = len(high)

    if notify_cfg.only_notify_when_attention_needed and attention_count == 0:
        return

    if notify_cfg.macos_notification:
        if attention_count > 0:
            top_subject = high[0].email.subject
            subtitle = f"发现 {attention_count} 封需关注邮件"
            msg = f"首要: {top_subject}" if attention_count == 1 else f"首要: {top_subject} 等 {attention_count} 封"
        else:
            subtitle = f"共扫描 {len(results)} 封新邮件"
            msg = "暂无需要立即处理的邮件"
        send_macos_notification("每日邮箱简报", subtitle, msg)

    if notify_cfg.wecom_webhook_url:
        md = render_wecom_markdown(run_time, results, report_path)
        send_wecom_webhook(notify_cfg.wecom_webhook_url, md)
