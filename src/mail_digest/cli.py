from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .analyzer import triage_emails
from .config import load_config
from .models import AccountConfig, EmailMessage
from .notifier import dispatch_notifications
from .providers import create_provider
from .report import AccountScanSummary, render_markdown_report, save_report
from .state import FolderCursor, StateStore

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config.toml"


def _resolve_path(base_dir: Path, path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (base_dir / p)


def _select_accounts(
    accounts: list[AccountConfig],
    account_filter: str | None,
) -> list[AccountConfig]:
    if account_filter:
        wanted = {x.strip().lower() for x in account_filter.split(",") if x.strip()}
        matched = [
            a for a in accounts
            if a.name.lower() in wanted or a.label.lower() in wanted
        ]
        if not matched:
            available = ", ".join(f"{a.name}({a.label})" for a in accounts) or "(无)"
            raise ValueError(f"未找到邮箱账号 '{account_filter}'，可选账号: {available}")
        return matched
    return [a for a in accounts if a.enabled]


def _email_to_dict(msg: EmailMessage) -> dict[str, Any]:
    return {
        "account": msg.account_name,
        "account_label": msg.account_label,
        "folder": msg.folder,
        "uid": msg.uid,
        "subject": msg.subject,
        "sender_name": msg.sender_name,
        "sender_email": msg.sender_email,
        "sender": msg.sender_display,
        "received_at": msg.received_at.strftime("%Y-%m-%d %H:%M:%S"),
        "is_unread": msg.is_unread,
        "snippet": msg.snippet,
    }


def _print_emails_markdown(
    messages: list[EmailMessage],
    errors: list[dict[str, str]],
    title: str,
) -> None:
    print(f"# {title}\n")
    print(f"共找到 **{len(messages)}** 封邮件。\n")
    if errors:
        print("## 拉取异常")
        for err in errors:
            print(f"- {err['account_label']} (`{err['account']}`): {err['error']}")
        print()
    for msg in messages:
        read_tag = "未读" if msg.is_unread else "已读"
        print(
            f"- **[{msg.account_label}] {msg.subject}** "
            f"(`uid={msg.uid}`, {read_tag}, {msg.received_at.strftime('%Y-%m-%d %H:%M')})"
        )
        print(f"  发件人: {msg.sender_display}")
        if msg.snippet:
            first_line = msg.snippet.replace("\n", " ")[:180]
            print(f"  摘要: {first_line}")


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.config).resolve().parent
    pairs = [
        (root / "config.example.toml", Path(args.config).resolve()),
        (root / ".env.example", root / ".env"),
    ]
    for src, dst in pairs:
        if not src.exists():
            print(f"[skip] 模板不存在: {src}")
            continue
        if dst.exists():
            print(f"[keep] 已存在，未覆盖: {dst}")
        else:
            shutil.copyfile(src, dst)
            print(f"[created] {dst}")
    print("\n下一步：编辑 .env 填入凭据，然后运行 test-conn 测试连接。")
    return 0


def cmd_accounts(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config).resolve())
    items = [
        {
            "name": a.name,
            "label": a.label,
            "provider": a.provider,
            "enabled": a.enabled,
            "folders": a.folders,
        }
        for a in cfg.accounts
    ]
    if args.json:
        print(json.dumps({"accounts": items}, ensure_ascii=False, indent=2))
    else:
        for a in items:
            state = "启用" if a["enabled"] else "停用"
            print(f"- {a['name']} | {a['label']} | {a['provider']} | {state} | {','.join(a['folders'])}")
    return 0


def cmd_test_conn(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号，请检查 config.toml 中的 enabled = true 配置。")
        return 1

    has_error = False
    for acc in targets:
        try:
            provider = create_provider(acc)
            msg = provider.test_connection()
            print(f"[OK] {acc.label} ({acc.name}): {msg}")
        except Exception as exc:
            has_error = True
            print(f"[FAIL] {acc.label} ({acc.name}): {exc}", file=sys.stderr)
    return 1 if has_error else 0


def cmd_list(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号。", file=sys.stderr)
        return 1

    now = datetime.now().astimezone()
    cutoff_dt = now - timedelta(hours=args.hours)
    all_messages: list[EmailMessage] = []
    errors: list[dict[str, str]] = []

    for acc in targets:
        try:
            provider = create_provider(acc)
            for folder in acc.folders:
                batch = provider.fetch_folder(
                    folder=folder,
                    cursor=FolderCursor(),
                    cutoff_dt=cutoff_dt,
                    max_emails=args.limit,
                    body_preview_chars=args.snippet_chars,
                    ignore_cursor=True,
                )
                for msg in batch.messages:
                    if args.unread_only and not msg.is_unread:
                        continue
                    all_messages.append(msg)
        except Exception as exc:
            errors.append(
                {"account": acc.name, "account_label": acc.label, "error": str(exc)}
            )

    all_messages.sort(key=lambda m: m.received_at, reverse=True)
    if args.limit > 0 and len(all_messages) > args.limit * len(targets):
        all_messages = all_messages[: args.limit * len(targets)]

    if args.json:
        print(
            json.dumps(
                {
                    "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "hours": args.hours,
                    "count": len(all_messages),
                    "errors": errors,
                    "messages": [_email_to_dict(m) for m in all_messages],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_emails_markdown(all_messages, errors, f"最近 {args.hours} 小时邮件列表")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号。", file=sys.stderr)
        return 1

    now = datetime.now().astimezone()
    cutoff_dt = now - timedelta(days=args.days)
    sender_q = (args.sender or "").strip().lower()
    subject_q = (args.subject or "").strip().lower()
    query_q = (args.query or "").strip().lower()

    matched: list[EmailMessage] = []
    errors: list[dict[str, str]] = []

    for acc in targets:
        try:
            provider = create_provider(acc)
            for folder in acc.folders:
                batch = provider.fetch_folder(
                    folder=folder,
                    cursor=FolderCursor(),
                    cutoff_dt=cutoff_dt,
                    max_emails=args.scan_limit,
                    body_preview_chars=args.snippet_chars,
                    ignore_cursor=True,
                )
                for msg in batch.messages:
                    if args.unread_only and not msg.is_unread:
                        continue
                    if sender_q and sender_q not in f"{msg.sender_name} {msg.sender_email}".lower():
                        continue
                    if subject_q and subject_q not in msg.subject.lower():
                        continue
                    if query_q:
                        haystack = f"{msg.subject} {msg.sender_name} {msg.sender_email} {msg.snippet}".lower()
                        if query_q not in haystack:
                            continue
                    matched.append(msg)
        except Exception as exc:
            errors.append(
                {"account": acc.name, "account_label": acc.label, "error": str(exc)}
            )

    matched.sort(key=lambda m: m.received_at, reverse=True)
    if args.limit > 0:
        matched = matched[: args.limit]

    if args.json:
        print(
            json.dumps(
                {
                    "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "days": args.days,
                    "count": len(matched),
                    "errors": errors,
                    "messages": [_email_to_dict(m) for m in matched],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_emails_markdown(matched, errors, f"最近 {args.days} 天邮件搜索结果")
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    acc = targets[0]
    folder = args.folder or (acc.folders[0] if acc.folders else "INBOX")

    provider = create_provider(acc)
    msg = provider.fetch_by_uid(folder=folder, uid=args.uid, max_chars=args.max_chars)
    if msg is None:
        print(f"未找到邮件: account={acc.name}, folder={folder}, uid={args.uid}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(_email_to_dict(msg), ensure_ascii=False, indent=2))
    else:
        print(f"# [{msg.account_label}] {msg.subject}\n")
        print(f"- 发件人: {msg.sender_display}")
        print(f"- 时间: {msg.received_at.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"- 状态: {'未读' if msg.is_unread else '已读'}")
        print(f"- UID: {msg.uid}\n")
        print(msg.snippet)
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    base_dir = config_path.parent
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号，请检查 config.toml。")
        return 1

    run_time = datetime.now().astimezone()
    lookback_hours = (
        args.lookback_hours if args.lookback_hours is not None else cfg.general.lookback_hours
    )
    ignore_cursor = bool(args.ignore_cursor or args.lookback_hours is not None)
    cutoff_dt = run_time - timedelta(hours=lookback_hours)

    state_path = _resolve_path(base_dir, cfg.general.state_file)
    report_dir = _resolve_path(base_dir, cfg.general.report_dir)
    store = StateStore(state_path)

    all_messages: list[EmailMessage] = []
    summaries: list[AccountScanSummary] = []

    for acc in targets:
        summary = AccountScanSummary(account_name=acc.name, account_label=acc.label)
        try:
            provider = create_provider(acc)
            for folder in acc.folders:
                cursor = store.get_cursor(acc.name, folder)
                batch = provider.fetch_folder(
                    folder=folder,
                    cursor=cursor,
                    cutoff_dt=cutoff_dt,
                    max_emails=cfg.general.max_emails_per_account,
                    body_preview_chars=cfg.general.body_preview_chars,
                    ignore_cursor=ignore_cursor,
                )
                all_messages.extend(batch.messages)
                summary.fetched_count += len(batch.messages)
                if not args.dry_run and batch.highest_uid > 0:
                    store.update_cursor(
                        acc.name,
                        folder,
                        batch.uidvalidity,
                        batch.highest_uid,
                    )
        except Exception as exc:
            summary.error = str(exc)
            print(f"[error] 扫描 {acc.label} ({acc.name}) 失败: {exc}", file=sys.stderr)
        summaries.append(summary)

    results = triage_emails(all_messages, cfg.rules, cfg.llm)
    report_md = render_markdown_report(run_time, summaries, results)

    saved_path: Path | None = None
    if not args.dry_run:
        store.save()
        if all_messages or any(s.error for s in summaries):
            saved_path = save_report(report_dir, run_time, report_md)

    print(report_md)
    if saved_path:
        print(f"报告已保存: {saved_path}")
    elif args.dry_run:
        print("[dry-run] 未写入状态文件与报告，未发送外部通知。")

    if not args.dry_run and not args.no_notify:
        dispatch_notifications(cfg.notify, run_time, results, saved_path)

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mail-digest",
        description="多邮箱只读查询、搜索与每日关注简报工具",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=str(_DEFAULT_CONFIG_PATH),
        help="配置文件路径（默认: 项目根目录下的 config.toml）",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="从模板初始化 config.toml 和 .env")
    p_init.set_defaults(func=cmd_init)

    p_acc = sub.add_parser("accounts", help="列出已配置的邮箱账号")
    p_acc.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_acc.set_defaults(func=cmd_accounts)

    p_test = sub.add_parser("test-conn", help="测试已配置邮箱的连接")
    p_test.add_argument("--account", help="仅测试指定账号（支持逗号分隔）")
    p_test.set_defaults(func=cmd_test_conn)

    p_list = sub.add_parser("list", help="只读拉取最近邮件（适合 Agent 直接分析，不改动游标或已读状态）")
    p_list.add_argument("--account", help="指定账号名或标签，支持逗号分隔（如 qq,gmail_1,work_m365）")
    p_list.add_argument("--hours", type=int, default=24, help="回溯小时数（默认: 24）")
    p_list.add_argument("--unread-only", action="store_true", help="仅返回未读邮件")
    p_list.add_argument("--limit", type=int, default=30, help="每个邮箱最多返回条数（默认: 30）")
    p_list.add_argument("--snippet-chars", type=int, default=600, help="正文预览截断字数（默认: 600）")
    p_list.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_list.set_defaults(func=cmd_list)

    p_search = sub.add_parser("search", help="按发件人、主题或关键词搜索最近邮件")
    p_search.add_argument("--account", help="指定账号名或标签，支持逗号分隔")
    p_search.add_argument("--sender", help="发件人姓名或邮箱子串")
    p_search.add_argument("--subject", help="主题关键词子串")
    p_search.add_argument("--query", help="全文关键词（匹配主题/发件人/正文预览）")
    p_search.add_argument("--days", type=int, default=30, help="搜索最近 N 天（默认: 30）")
    p_search.add_argument("--unread-only", action="store_true", help="仅搜索未读邮件")
    p_search.add_argument("--limit", type=int, default=20, help="最多返回条数（默认: 20）")
    p_search.add_argument("--scan-limit", type=int, default=100, help="每个邮箱最多拉取候选数（默认: 100）")
    p_search.add_argument("--snippet-chars", type=int, default=600, help="正文预览截断字数（默认: 600）")
    p_search.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_search.set_defaults(func=cmd_search)

    p_read = sub.add_parser("read", help="按 UID 只读查看单封邮件完整正文")
    p_read.add_argument("--account", required=True, help="账号名（如 qq / gmail_1 / work_m365）")
    p_read.add_argument("--uid", type=int, required=True, help="邮件 UID")
    p_read.add_argument("--folder", help="文件夹名（默认取该账号第一个文件夹）")
    p_read.add_argument("--max-chars", type=int, default=8000, help="正文最大字符数（默认: 8000）")
    p_read.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_read.set_defaults(func=cmd_read)

    p_scan = sub.add_parser("scan", help="增量扫描新邮件并生成每日关注简报")
    p_scan.add_argument("--account", help="仅扫描指定账号名称（支持逗号分隔）")
    p_scan.add_argument(
        "--lookback-hours",
        type=int,
        default=None,
        help="忽略游标，直接回溯最近 N 小时邮件（适合测试）",
    )
    p_scan.add_argument(
        "--ignore-cursor",
        action="store_true",
        help="忽略历史 UID 游标，按 lookback_hours 重新拉取",
    )
    p_scan.add_argument(
        "--dry-run",
        action="store_true",
        help="演练模式：只打印结果，不更新游标、不保存报告、不推送通知",
    )
    p_scan.add_argument(
        "--no-notify",
        action="store_true",
        help="本次扫描不触发系统通知或 Webhook 推送",
    )
    p_scan.set_defaults(func=cmd_scan)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
