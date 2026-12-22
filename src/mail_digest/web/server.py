from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..archive import MailArchive
from ..config import load_config
from ..providers import create_provider
from ..sync import sync_accounts

_STATIC_DIR = Path(__file__).resolve().parent / "static"


class _MailWebContext:
    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.cfg = load_config(config_path)
        self.archive = MailArchive(Path(self.cfg.general.archive_dir))
        self.sync_lock = threading.Lock()

    def reload_config(self) -> None:
        self.cfg = load_config(self.config_path)


def _make_handler(ctx: _MailWebContext) -> type[BaseHTTPRequestHandler]:
    class MailRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, path: Path) -> None:
            raw = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._send_html(_STATIC_DIR / "index.html")
                return

            if path == "/api/overview":
                self._handle_overview()
                return

            if path == "/api/messages":
                self._handle_messages(qs)
                return

            if path.startswith("/api/accounts/"):
                parts = path.strip("/").split("/")
                # /api/accounts/<account>/uid/<uid>
                if len(parts) == 5 and parts[3] == "uid" and parts[4].isdigit():
                    fetch_full = qs.get("fetch", ["0"])[0] == "1"
                    self._handle_message_detail_by_uid(
                        parts[2], int(parts[4]), fetch_full=fetch_full
                    )
                    return

            if path.startswith("/api/messages/"):
                rest = path[len("/api/messages/") :].strip("/")
                if rest.isdigit():
                    fetch_full = qs.get("fetch", ["0"])[0] == "1"
                    self._handle_message_detail(int(rest), fetch_full=fetch_full)
                    return

            if path == "/api/notes":
                limit = int(qs.get("limit", ["30"])[0] or "30")
                self._send_json({"notes": ctx.archive.list_notes(limit=limit)})
                return

            if not path.startswith("/api/"):
                self._send_html(_STATIC_DIR / "index.html")
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/sync":
                body = self._read_json_body()
                self._handle_sync(body)
                return

            if path == "/api/notes":
                body = self._read_json_body()
                title = str(body.get("title", "")).strip()
                content = str(body.get("content", "")).strip()
                scope = str(body.get("account_scope", "all")).strip() or "all"
                if not title or not content:
                    self._send_json({"error": "title 和 content 不能为空"}, status=400)
                    return
                note_id = ctx.archive.add_note(title=title, content=content, account_scope=scope)
                self._send_json({"id": note_id, "ok": True})
                return

            if path.startswith("/api/accounts/") and path.endswith("/read"):
                parts = path.strip("/").split("/")
                # /api/accounts/<account>/uid/<uid>/read
                if len(parts) == 6 and parts[3] == "uid" and parts[4].isdigit():
                    msg = ctx.archive.get_message_by_uid(parts[2], int(parts[4]))
                    if not msg:
                        self._send_json({"error": "邮件不存在"}, status=404)
                        return
                    acc_cfg = next(
                        (a for a in ctx.cfg.accounts if a.name == msg["account"]), None
                    )
                    if acc_cfg is None:
                        self._send_json({"error": "未找到对应邮箱配置"}, status=404)
                        return
                    body = self._read_json_body()
                    is_read = bool(body.get("is_read", True))
                    try:
                        provider = create_provider(acc_cfg)
                        provider.set_read_status(msg["folder"], int(msg["uid"]), is_read)
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, status=502)
                        return
                    ctx.archive.update_read_status(
                        msg["account"], msg["folder"], int(msg["uid"]), is_unread=not is_read
                    )
                    self._send_json(
                        {"ok": True, "message": ctx.archive.get_message_by_id(int(msg["id"]))}
                    )
                    return

            if path.startswith("/api/accounts/") and path.endswith("/triage"):
                parts = path.strip("/").split("/")
                # /api/accounts/<account>/uid/<uid>/triage
                if len(parts) == 6 and parts[3] == "uid" and parts[4].isdigit():
                    msg = ctx.archive.get_message_by_uid(parts[2], int(parts[4]))
                    if not msg:
                        self._send_json({"error": "邮件不存在"}, status=404)
                        return
                    body = self._read_json_body()
                    ctx.archive.update_triage_by_id(
                        msg_id=int(msg["id"]),
                        priority=body.get("priority"),
                        triage_status=body.get("triage_status"),
                        triage_summary=body.get("triage_summary"),
                        triage_action=body.get("triage_action"),
                    )
                    self._send_json(
                        {"ok": True, "message": ctx.archive.get_message_by_id(int(msg["id"]))}
                    )
                    return

            if path.startswith("/api/messages/") and path.endswith("/triage"):
                parts = path.strip("/").split("/")
                if len(parts) == 4 and parts[2].isdigit():
                    msg_id = int(parts[2])
                    body = self._read_json_body()
                    ok = ctx.archive.update_triage_by_id(
                        msg_id=msg_id,
                        priority=body.get("priority"),
                        triage_status=body.get("triage_status"),
                        triage_summary=body.get("triage_summary"),
                        triage_action=body.get("triage_action"),
                    )
                    if not ok:
                        self._send_json({"error": "邮件不存在或无更新字段"}, status=404)
                        return
                    self._send_json({"ok": True, "message": ctx.archive.get_message_by_id(msg_id)})
                    return

            self._send_json({"error": "Not found"}, status=404)

        def _handle_overview(self) -> None:
            stats_by_name = {s["account"]: s for s in ctx.archive.account_stats()}
            accounts_out: list[dict[str, Any]] = []
            seen: set[str] = set()

            for acc in ctx.cfg.accounts:
                seen.add(acc.name)
                st = stats_by_name.get(acc.name, {})
                accounts_out.append(
                    {
                        "name": acc.name,
                        "label": acc.label,
                        "email": acc.username,
                        "provider": acc.provider,
                        "enabled": acc.enabled,
                        "total_count": st.get("total_count", 0),
                        "unread_count": st.get("unread_count", 0),
                        "high_count": st.get("high_count", 0),
                        "latest_received_at": st.get("latest_received_at", ""),
                        "last_sync": st.get("last_sync"),
                    }
                )

            for name, st in stats_by_name.items():
                if name not in seen:
                    accounts_out.append(
                        {
                            "name": name,
                            "label": st.get("account_label", name),
                            "provider": "archive",
                            "enabled": False,
                            "total_count": st.get("total_count", 0),
                            "unread_count": st.get("unread_count", 0),
                            "high_count": st.get("high_count", 0),
                            "latest_received_at": st.get("latest_received_at", ""),
                            "last_sync": st.get("last_sync"),
                        }
                    )

            total_messages = sum(a["total_count"] for a in accounts_out)
            total_unread = sum(a["unread_count"] for a in accounts_out)
            total_high = sum(a["high_count"] for a in accounts_out)

            self._send_json(
                {
                    "archive_db": str(ctx.archive.db_path),
                    "total_messages": total_messages,
                    "total_unread": total_unread,
                    "total_high": total_high,
                    "accounts": accounts_out,
                    "notes_count": len(ctx.archive.list_notes(limit=100)),
                }
            )

        def _handle_messages(self, qs: dict[str, list[str]]) -> None:
            account = qs.get("account", [""])[0].strip()
            accounts = [a.strip() for a in account.split(",") if a.strip()] if account and account != "all" else None
            priority = qs.get("priority", [""])[0].strip() or None
            unread_only = qs.get("unread", ["0"])[0] in ("1", "true", "yes")
            q = qs.get("q", [""])[0].strip() or None
            days_raw = qs.get("days", [""])[0].strip()
            days = int(days_raw) if days_raw.isdigit() else None
            limit = min(int(qs.get("limit", ["60"])[0] or "60"), 200)
            offset = max(int(qs.get("offset", ["0"])[0] or "0"), 0)

            items, total = ctx.archive.query_messages(
                accounts=accounts,
                days=days,
                unread_only=unread_only,
                priority=priority,
                query=q,
                limit=limit,
                offset=offset,
            )
            self._send_json(
                {
                    "total": total,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + len(items) < total,
                    "messages": items,
                }
            )

        def _handle_message_detail(self, msg_id: int, fetch_full: bool = False) -> None:
            msg = ctx.archive.get_message_by_id(msg_id)
            if not msg:
                self._send_json({"error": "邮件不存在"}, status=404)
                return
            self._finish_message_detail(msg, fetch_full=fetch_full)

        def _handle_message_detail_by_uid(
            self, account_name: str, uid: int, fetch_full: bool = False
        ) -> None:
            msg = ctx.archive.get_message_by_uid(account_name, uid)
            if not msg:
                self._send_json({"error": "邮件不存在"}, status=404)
                return
            self._finish_message_detail(msg, fetch_full=fetch_full)

        def _finish_message_detail(
            self, msg: dict[str, Any], fetch_full: bool = False
        ) -> None:
            msg_id = int(msg["id"])
            if fetch_full and (not msg.get("body_full") or not msg.get("body_html")):
                acc_cfg = next((a for a in ctx.cfg.accounts if a.name == msg["account"]), None)
                if acc_cfg is not None:
                    try:
                        provider = create_provider(acc_cfg)
                        fetched = provider.fetch_by_uid(
                            folder=msg["folder"],
                            uid=int(msg["uid"]),
                            max_chars=16000,
                        )
                        if fetched and (fetched.snippet or fetched.body_html):
                            ctx.archive.update_full_body(
                                msg["account"],
                                msg["folder"],
                                int(msg["uid"]),
                                fetched.snippet,
                                fetched.body_html,
                            )
                            msg = ctx.archive.get_message_by_id(msg_id) or msg
                    except Exception as exc:
                        self._send_json({"message": msg, "fetch_error": str(exc)})
                        return

            self._send_json({"message": msg})

        def _handle_sync(self, body: dict[str, Any]) -> None:
            if not ctx.sync_lock.acquire(blocking=False):
                self._send_json({"error": "已有同步任务正在进行中，请稍候"}, status=409)
                return
            try:
                ctx.reload_config()
                account_filter = str(body.get("account", "")).strip()
                hours = int(body.get("hours", 72) or 72)
                if account_filter and account_filter != "all":
                    wanted = {x.strip().lower() for x in account_filter.split(",") if x.strip()}
                    targets = [a for a in ctx.cfg.accounts if a.name.lower() in wanted]
                else:
                    targets = [a for a in ctx.cfg.accounts if a.enabled]

                results = sync_accounts(ctx.cfg, ctx.archive, targets, hours=hours)
                self._send_json(
                    {
                        "ok": True,
                        "results": [r.to_dict() for r in results],
                    }
                )
            finally:
                ctx.sync_lock.release()

    return MailRequestHandler


def serve_web(config_path: Path, host: str = "127.0.0.1", port: int = 8766) -> None:
    ctx = _MailWebContext(config_path)
    server = ThreadingHTTPServer((host, port), _make_handler(ctx))
    print(f"Mail Archive 本地浏览服务已启动: http://{host}:{port}")
    print(f"本地归档数据库: {ctx.archive.db_path}")
    print("按 Ctrl+C 停止服务。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        server.server_close()
