from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .analyzer import triage_emails
from .archive import MailArchive
from .config import load_config
from .models import AccountConfig, EmailMessage
from .notifier import (
    dispatch_notifications,
    format_new_mail_wecom_markdown,
    send_wecom_webhook,
)
from .providers import create_provider
from .report import AccountScanSummary, render_markdown_report, save_report
from .state import FolderCursor, StateStore
from .sync import sync_accounts
from .web.server import serve_web

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config.toml"


def _resolve_path(base_dir: Path, path_str: str) -> Path:
    p = Path(path_str).expanduser()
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


def _print_archived_markdown(
    messages: list[dict[str, Any]],
    errors: list[dict[str, str]],
    title: str,
    source: str,
) -> None:
    print(f"# {title}\n")
    print(f"共找到 **{len(messages)}** 封邮件（数据来源: `{source}`）。\n")
    if errors:
        print("## 同步异常")
        for err in errors:
            print(f"- {err['account_label']} (`{err['account']}`): {err['error']}")
        print()
    for msg in messages:
        read_tag = "未读" if msg.get("is_unread") else "已读"
        prio = msg.get("priority")
        prio_tag = f", priority={prio}" if prio else ""
        print(
            f"- **[{msg['account_label']}] {msg['subject']}** "
            f"(`uid={msg['uid']}`, {read_tag}{prio_tag}, {str(msg['received_at'])[:16]})"
        )
        print(f"  发件人: {msg['sender']}")
        preview = msg.get("triage_summary") or msg.get("snippet") or ""
        if preview:
            print(f"  摘要: {str(preview).replace(chr(10), ' ')[:180]}")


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
    archive = MailArchive(Path(cfg.general.archive_dir))
    stats = {s["account"]: s for s in archive.account_stats()}
    items = [
        {
            "name": a.name,
            "label": a.label,
            "provider": a.provider,
            "enabled": a.enabled,
            "folders": a.folders,
            "archived_count": stats.get(a.name, {}).get("total_count", 0),
            "unread_count": stats.get(a.name, {}).get("unread_count", 0),
        }
        for a in cfg.accounts
    ]
    if args.json:
        print(
            json.dumps(
                {"archive_db": str(archive.db_path), "accounts": items},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"本地归档库: {archive.db_path}")
        for a in items:
            state = "启用" if a["enabled"] else "停用"
            print(
                f"- {a['name']} | {a['label']} | {a['provider']} | {state} "
                f"| 已归档 {a['archived_count']} 封（未读 {a['unread_count']}）"
            )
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


def cmd_sync(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号。", file=sys.stderr)
        return 1

    since_dt: datetime | None = None
    if args.since:
        local_tz = datetime.now().astimezone().tzinfo
        since_dt = datetime.strptime(args.since.strip(), "%Y-%m-%d").replace(tzinfo=local_tz)

    archive = MailArchive(Path(cfg.general.archive_dir))
    results = sync_accounts(
        cfg=cfg,
        archive=archive,
        accounts=targets,
        hours=args.hours,
        since_dt=since_dt,
        max_emails=args.limit,
        skip_existing=bool(args.skip_existing or args.since or args.auto_window),
        show_progress=not args.json,
        auto_window=bool(args.auto_window),
    )

    total_new = sum(r.new_count for r in results)
    notified = False
    if args.notify and total_new > 0 and cfg.notify.wecom_webhook_url:
        md = format_new_mail_wecom_markdown(
            datetime.now().astimezone(),
            results,
            web_base_url=args.web_url,
        )
        notified = send_wecom_webhook(cfg.notify.wecom_webhook_url, md)

    if args.json:
        print(
            json.dumps(
                {
                    "archive_db": str(archive.db_path),
                    "hours": args.hours,
                    "since": args.since or "",
                    "auto_window": bool(args.auto_window),
                    "total_new": total_new,
                    "notified": notified,
                    "results": [r.to_dict() for r in results],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for r in results:
            if r.status == "ok":
                print(
                    f"[OK] {r.account_email or r.account_label} ({r.account}, 窗口 {r.lookback_hours}h): "
                    f"拉取 {r.fetched_count} 封，新增入档 {r.new_count} 封"
                )
            else:
                print(f"[FAIL] {r.account_email or r.account_label} ({r.account}): {r.error}", file=sys.stderr)
        if args.notify and total_new > 0:
            print(f"[notify] 企业微信推送{'成功' if notified else '失败'}（共 {total_new} 封新邮件）")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号。", file=sys.stderr)
        return 1

    archive = MailArchive(Path(cfg.general.archive_dir))
    account_names = [a.name for a in targets]
    sync_errors: list[dict[str, str]] = []
    source = "archive"

    # Auto-sync on --fresh, or if archive has no messages for any requested account yet
    stats_map = {s["account"]: s for s in archive.account_stats()}
    needs_initial_sync = all(stats_map.get(n, {}).get("total_count", 0) == 0 for n in account_names)

    if args.fresh or needs_initial_sync:
        sync_res = sync_accounts(
            cfg=cfg,
            archive=archive,
            accounts=targets,
            hours=max(args.hours, 24),
            max_emails=max(args.limit, 30),
        )
        source = "refreshed"
        for r in sync_res:
            if r.status != "ok":
                sync_errors.append(
                    {"account": r.account, "account_label": r.account_label, "error": r.error}
                )

    messages, total = archive.query_messages(
        accounts=account_names,
        hours=args.hours,
        unread_only=args.unread_only,
        priority=args.priority,
        limit=args.limit,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "generated_at": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                    "source": source,
                    "hours": args.hours,
                    "count": len(messages),
                    "total": total,
                    "errors": sync_errors,
                    "messages": messages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_archived_markdown(messages, sync_errors, f"最近 {args.hours} 小时邮件列表", source)
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    if not targets:
        print("没有已启用的邮箱账号。", file=sys.stderr)
        return 1

    archive = MailArchive(Path(cfg.general.archive_dir))
    account_names = [a.name for a in targets]
    sync_errors: list[dict[str, str]] = []
    source = "archive"

    if args.fresh:
        sync_res = sync_accounts(
            cfg=cfg,
            archive=archive,
            accounts=targets,
            hours=args.days * 24,
            max_emails=args.scan_limit,
        )
        source = "refreshed"
        for r in sync_res:
            if r.status != "ok":
                sync_errors.append(
                    {"account": r.account, "account_label": r.account_label, "error": r.error}
                )

    messages, total = archive.query_messages(
        accounts=account_names,
        days=args.days,
        unread_only=args.unread_only,
        sender=args.sender,
        subject=args.subject,
        query=args.query,
        limit=args.limit,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "generated_at": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                    "source": source,
                    "days": args.days,
                    "count": len(messages),
                    "total": total,
                    "errors": sync_errors,
                    "messages": messages,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_archived_markdown(messages, sync_errors, f"最近 {args.days} 天邮件搜索结果", source)
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    cfg = load_config(config_path)
    targets = _select_accounts(cfg.accounts, args.account)
    acc = targets[0]
    folder = args.folder or (acc.folders[0] if acc.folders else "INBOX")

    archive = MailArchive(Path(cfg.general.archive_dir))
    cached = archive.get_message_by_uid(acc.name, args.uid, folder=args.folder)

    if cached and cached.get("body_full") and not args.fresh:
        msg_dict = cached
    else:
        provider = create_provider(acc)
        msg = provider.fetch_by_uid(folder=folder, uid=args.uid, max_chars=args.max_chars)
        if msg is None:
            print(f"未找到邮件: account={acc.name}, folder={folder}, uid={args.uid}", file=sys.stderr)
            return 1
        archive.upsert_messages([msg])
        archive.update_full_body(acc.name, folder, args.uid, msg.snippet, msg.body_html)
        msg_dict = archive.get_message_by_uid(acc.name, args.uid, folder=folder) or {
            "account": msg.account_name,
            "account_label": msg.account_label,
            "folder": msg.folder,
            "uid": msg.uid,
            "subject": msg.subject,
            "sender": msg.sender_display,
            "received_at": msg.received_at.strftime("%Y-%m-%d %H:%M:%S"),
            "is_unread": msg.is_unread,
            "body_full": msg.snippet,
        }

    if args.json:
        print(json.dumps(msg_dict, ensure_ascii=False, indent=2))
    else:
        print(f"# [{msg_dict['account_label']}] {msg_dict['subject']}\n")
        print(f"- 发件人: {msg_dict['sender']}")
        print(f"- 时间: {msg_dict['received_at']}")
        print(f"- 状态: {'未读' if msg_dict.get('is_unread') else '已读'}")
        print(f"- UID: {msg_dict['uid']}\n")
        print(msg_dict.get("body_full") or msg_dict.get("snippet") or "")
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config).resolve())
    archive = MailArchive(Path(cfg.general.archive_dir))
    updated = archive.save_triage(
        account_name=args.account,
        uid=args.uid,
        priority=args.priority,
        summary=args.summary or "",
        reason=args.reason or "",
        action=args.action or "",
        status=args.status,
        folder=args.folder,
    )
    if updated == 0:
        print(f"未在本地归档中找到邮件: account={args.account}, uid={args.uid}", file=sys.stderr)
        return 1
    print(f"已更新本地分拣标记: {args.account} uid={args.uid} -> priority={args.priority}, status={args.status}")
    return 0


def cmd_note(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config).resolve())
    archive = MailArchive(Path(cfg.general.archive_dir))
    if args.note_cmd == "add":
        content = args.content
        if args.file:
            content = Path(args.file).read_text(encoding="utf-8")
        if not content:
            print("请通过 --content 或 --file 提供笔记内容。", file=sys.stderr)
            return 1
        note_id = archive.add_note(
            title=args.title,
            content=content,
            account_scope=args.account or "all",
        )
        print(f"已保存分析笔记 #{note_id}: {args.title}")
        return 0

    notes = archive.list_notes(limit=args.limit)
    if args.json:
        print(json.dumps({"notes": notes}, ensure_ascii=False, indent=2))
    else:
        for n in notes:
            print(f"- #{n['id']} [{n['created_at']}] ({n['account_scope']}) {n['title']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    serve_web(Path(args.config).resolve(), host=args.host, port=args.port)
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
    archive = MailArchive(Path(cfg.general.archive_dir))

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
                if not args.dry_run:
                    archive.upsert_messages(batch.messages)
                    if batch.highest_uid > 0:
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
    if not args.dry_run:
        for r in results:
            archive.save_triage(
                account_name=r.email.account_name,
                folder=r.email.folder,
                uid=r.email.uid,
                priority=r.priority,
                summary=r.summary,
                reason=r.reason,
                action=r.action,
            )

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
        description="多邮箱本地归档、只读检索、网页浏览与每日关注简报工具",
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

    p_acc = sub.add_parser("accounts", help="列出已配置的邮箱账号及归档统计")
    p_acc.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_acc.set_defaults(func=cmd_accounts)

    p_test = sub.add_parser("test-conn", help="测试已配置邮箱的连接")
    p_test.add_argument("--account", help="仅测试指定账号（支持逗号分隔）")
    p_test.set_defaults(func=cmd_test_conn)

    p_sync = sub.add_parser("sync", help="从远程邮箱只读同步邮件到本地 SQLite 归档")
    p_sync.add_argument("--account", help="指定账号名或标签，支持逗号分隔")
    p_sync.add_argument("--hours", type=int, default=72, help="回溯同步小时数（默认: 72）")
    p_sync.add_argument("--since", help="从指定日期开始同步（格式 YYYY-MM-DD，自动跳过已入档 UID，支持断点续传）")
    p_sync.add_argument("--limit", type=int, default=50, help="每个邮箱最多拉取条数（0 表示不限制，默认: 50）")
    p_sync.add_argument("--skip-existing", action="store_true", help="跳过本地归档中已存在的 UID")
    p_sync.add_argument(
        "--auto-window",
        action="store_true",
        help="根据上次成功同步时间自动计算回溯窗口（上次失败或休眠后自动拉长窗口补抓）",
    )
    p_sync.add_argument("--notify", action="store_true", help="如有新增入档邮件，推送企业微信 Webhook 通知")
    p_sync.add_argument("--web-url", default="http://127.0.0.1:8766", help="通知中附带的本地网页地址")
    p_sync.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_sync.set_defaults(func=cmd_sync)

    p_list = sub.add_parser("list", help="查询最近邮件（默认秒读本地归档，加 --fresh 先同步）")
    p_list.add_argument("--account", help="指定账号名或标签，支持逗号分隔")
    p_list.add_argument("--hours", type=int, default=24, help="回溯小时数（默认: 24）")
    p_list.add_argument("--unread-only", action="store_true", help="仅返回未读邮件")
    p_list.add_argument("--priority", choices=["high", "medium", "low", "attention"], help="按关注度筛选")
    p_list.add_argument("--fresh", action="store_true", help="先回源同步最新邮件再读取")
    p_list.add_argument("--limit", type=int, default=50, help="最多返回条数（默认: 50）")
    p_list.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_list.set_defaults(func=cmd_list)

    p_search = sub.add_parser("search", help="跨邮箱全文搜索本地归档（加 --fresh 先同步）")
    p_search.add_argument("--account", help="指定账号名或标签，支持逗号分隔")
    p_search.add_argument("--sender", help="发件人姓名或邮箱子串")
    p_search.add_argument("--subject", help="主题关键词子串")
    p_search.add_argument("--query", help="全文关键词（匹配主题/发件人/正文/摘要）")
    p_search.add_argument("--days", type=int, default=30, help="搜索最近 N 天（默认: 30）")
    p_search.add_argument("--unread-only", action="store_true", help="仅搜索未读邮件")
    p_search.add_argument("--fresh", action="store_true", help="先回源同步再搜索")
    p_search.add_argument("--limit", type=int, default=30, help="最多返回条数（默认: 30）")
    p_search.add_argument("--scan-limit", type=int, default=100, help="--fresh 时每邮箱拉取上限")
    p_search.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_search.set_defaults(func=cmd_search)

    p_read = sub.add_parser("read", help="按 UID 只读查看单封邮件完整正文并缓存到本地归档")
    p_read.add_argument("--account", required=True, help="账号名（如 qq / gmail_1 / work_m365）")
    p_read.add_argument("--uid", type=int, required=True, help="邮件 UID")
    p_read.add_argument("--folder", help="文件夹名（默认取该账号第一个文件夹）")
    p_read.add_argument("--max-chars", type=int, default=16000, help="正文最大字符数（默认: 16000）")
    p_read.add_argument("--fresh", action="store_true", help="忽略本地缓存重新拉取正文")
    p_read.add_argument("--json", action="store_true", help="输出 JSON 格式")
    p_read.set_defaults(func=cmd_read)

    p_triage = sub.add_parser("triage", help="将 Agent 的关注度判断与摘要写入本地归档")
    p_triage.add_argument("--account", required=True, help="账号名")
    p_triage.add_argument("--uid", type=int, required=True, help="邮件 UID")
    p_triage.add_argument("--folder", help="可选文件夹名")
    p_triage.add_argument("--priority", required=True, choices=["high", "medium", "low"])
    p_triage.add_argument("--summary", help="一句话摘要")
    p_triage.add_argument("--reason", help="判定理由")
    p_triage.add_argument("--action", help="建议下一步动作")
    p_triage.add_argument("--status", default="open", choices=["open", "done", "dismissed"])
    p_triage.set_defaults(func=cmd_triage)

    p_note = sub.add_parser("note", help="管理保存在本地归档中的 Agent 简报笔记")
    note_sub = p_note.add_subparsers(dest="note_cmd", required=True)
    p_note_add = note_sub.add_parser("add", help="保存一条分析笔记")
    p_note_add.add_argument("--title", required=True, help="笔记标题")
    p_note_add.add_argument("--content", default="", help="笔记内容")
    p_note_add.add_argument("--file", help="从文件读取笔记内容")
    p_note_add.add_argument("--account", default="all", help="关联账号范围（默认: all）")
    p_note_add.set_defaults(func=cmd_note)
    p_note_list = note_sub.add_parser("list", help="列出已保存的分析笔记")
    p_note_list.add_argument("--limit", type=int, default=20)
    p_note_list.add_argument("--json", action="store_true")
    p_note_list.set_defaults(func=cmd_note)

    p_serve = sub.add_parser("serve", help="启动本地多邮箱归档浏览网页（默认 127.0.0.1:8766）")
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址（默认: 127.0.0.1）")
    p_serve.add_argument("--port", type=int, default=8766, help="监听端口（默认: 8766）")
    p_serve.set_defaults(func=cmd_serve)

    p_scan = sub.add_parser("scan", help="增量扫描新邮件、写入归档并生成每日关注简报")
    p_scan.add_argument("--account", help="仅扫描指定账号名称（支持逗号分隔）")
    p_scan.add_argument("--lookback-hours", type=int, default=None, help="回溯最近 N 小时邮件")
    p_scan.add_argument("--ignore-cursor", action="store_true", help="忽略历史 UID 游标")
    p_scan.add_argument("--dry-run", action="store_true", help="演练模式：不写状态、不发通知")
    p_scan.add_argument("--no-notify", action="store_true", help="不触发系统通知或 Webhook 推送")
    p_scan.set_defaults(func=cmd_scan)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
