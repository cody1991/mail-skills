from __future__ import annotations

import email
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mail_digest.analyzer import _extract_json_array, triage_emails
from mail_digest.archive import MailArchive
from mail_digest.config import load_config
from mail_digest.html_sanitize import sanitize_email_html
from mail_digest.models import EmailMessage, LLMConfig, RulesConfig
from mail_digest.providers.imap import (
    decode_mime_header,
    extract_body_snippet,
    html_to_text,
)
from mail_digest.report import AccountScanSummary, render_markdown_report, save_report
from mail_digest.rules import apply_rules
from mail_digest.state import StateStore
from mail_digest.sync import _compute_auto_window_hours


def _make_email(
    subject: str = "测试邮件",
    sender_email: str = "alice@example.com",
    sender_name: str = "Alice",
    snippet: str = "这是一封测试邮件正文。",
    is_unread: bool = True,
) -> EmailMessage:
    return EmailMessage(
        account_name="qq",
        account_label="QQ邮箱",
        folder="INBOX",
        uid=101,
        message_id="<101@example.com>",
        subject=subject,
        sender_name=sender_name,
        sender_email=sender_email,
        received_at=datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc),
        snippet=snippet,
        is_unread=is_unread,
    )


class TestMailDigestCore(unittest.TestCase):
    def test_decode_mime_header_gb2312_and_utf8(self) -> None:
        raw_utf8 = "=?UTF-8?B?5rWL6K+V5Li76aKY?="  # 测试主题
        self.assertEqual(decode_mime_header(raw_utf8), "测试主题")

        gb_bytes = "账单提醒".encode("gb18030")
        import base64

        raw_gb = f"=?gb2312?B?{base64.b64encode(gb_bytes).decode('ascii')}?="
        self.assertEqual(decode_mime_header(raw_gb), "账单提醒")

    def test_html_to_text_and_snippet(self) -> None:
        raw = (
            b"From: test@qq.com\r\n"
            b"Subject: HTML Test\r\n"
            b"Content-Type: text/html; charset=utf-8\r\n\r\n"
            b"<html><head><style>body{color:red;}</style></head>"
            b"<body><p>Hello&nbsp;World</p><div>\xe4\xbd\xa0\xe5\xa5\xbd</div></body></html>"
        )
        msg = email.message_from_bytes(raw)
        snippet = extract_body_snippet(msg, 100)
        self.assertIn("Hello", snippet)
        self.assertIn("你好", snippet)
        self.assertNotIn("color:red", snippet)

        self.assertEqual(html_to_text("<script>alert(1)</script><p>Line 1</p><p>Line 2</p>"), "Line 1\nLine 2")

    def test_rules_vip_and_ignore(self) -> None:
        rules = RulesConfig(
            vip_senders=["boss@company.com"],
            vip_keywords=["账单", "urgent"],
            ignore_senders=["newsletter@"],
            ignore_keywords=["验证码"],
        )

        r1 = apply_rules(_make_email(subject="12月信用卡账单"), rules)
        self.assertIsNotNone(r1)
        assert r1 is not None
        self.assertEqual(r1.priority, "high")
        self.assertTrue(r1.needs_attention)

        r2 = apply_rules(_make_email(subject="您的登录验证码是 123456"), rules)
        self.assertIsNotNone(r2)
        assert r2 is not None
        self.assertEqual(r2.priority, "low")
        self.assertFalse(r2.needs_attention)

        r3 = apply_rules(_make_email(subject="周末一起吃饭吗"), rules)
        self.assertIsNone(r3)

    def test_triage_fallback_without_llm(self) -> None:
        rules = RulesConfig(vip_keywords=["发票"], ignore_keywords=["验证码"])
        llm = LLMConfig(enabled=True, api_base="", api_key="", model="")
        emails = [
            _make_email(subject="电子发票开具成功"),
            _make_email(subject="您的验证码 8888"),
            _make_email(subject="项目同步会议纪要", is_unread=True),
        ]
        results = triage_emails(emails, rules, llm)
        self.assertEqual(len(results), 3)
        by_subj = {r.email.subject: r for r in results}
        self.assertEqual(by_subj["电子发票开具成功"].priority, "high")
        self.assertEqual(by_subj["您的验证码 8888"].priority, "low")
        self.assertEqual(by_subj["项目同步会议纪要"].priority, "medium")
        self.assertEqual(by_subj["项目同步会议纪要"].source, "fallback")

    def test_extract_json_array_with_fences(self) -> None:
        raw = '```json\n[{"id": "m0", "priority": "high", "needs_attention": true}]\n```'
        parsed = _extract_json_array(raw)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["id"], "m0")

    def test_state_store_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            store = StateStore(path)
            self.assertEqual(store.get_cursor("qq", "INBOX").last_uid, 0)

            store.update_cursor("qq", "INBOX", "12345", 999)
            store.save()

            store2 = StateStore(path)
            cur = store2.get_cursor("qq", "INBOX")
            self.assertEqual(cur.uidvalidity, "12345")
            self.assertEqual(cur.last_uid, 999)

    def test_load_config_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / ".env").write_text(
                "QQ_MAIL_USER=12345@qq.com\nQQ_MAIL_AUTH_CODE=secret16\n",
                encoding="utf-8",
            )
            cfg_src = Path(__file__).resolve().parent.parent / "config.example.toml"
            cfg_dst = tmp_path / "config.toml"
            cfg_dst.write_text(cfg_src.read_text(encoding="utf-8"), encoding="utf-8")

            cfg = load_config(cfg_dst)
            self.assertEqual(len(cfg.accounts), 1)
            self.assertEqual(cfg.accounts[0].username, "12345@qq.com")
            self.assertEqual(cfg.accounts[0].password, "secret16")

            run_time = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
            results = triage_emails(
                [_make_email(subject="12月账单")],
                cfg.rules,
                LLMConfig(enabled=False),
            )
            md = render_markdown_report(
                run_time,
                [AccountScanSummary(account_name="qq", account_label="QQ邮箱", fetched_count=1)],
                results,
            )
            self.assertIn("需要关注", md)
            self.assertIn("12月账单", md)

            saved = save_report(tmp_path / "reports", run_time, md)
            self.assertTrue(saved.is_file())

    def test_sqlite_archive_fts_triage_and_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = MailArchive(Path(tmp) / "archive")
            now = datetime.now().astimezone()
            m1 = _make_email(subject="12月信用卡账单提醒", snippet="本期应还金额 2000 元")
            m1.received_at = now
            m2 = _make_email(subject="GitHub Security Alert", sender_email="noreply@github.com", snippet="New login detected")
            m2.uid = 102
            m2.account_name = "gmail_1"
            m2.account_label = "Gmail-1"
            m2.received_at = now

            self.assertEqual(archive.upsert_messages([m1, m2]), 2)
            # Re-upserting same UIDs should not duplicate
            self.assertEqual(archive.upsert_messages([m1, m2]), 0)

            # CJK query
            cjk_res, cjk_total = archive.query_messages(query="信用卡")
            self.assertEqual(cjk_total, 1)
            self.assertEqual(cjk_res[0]["uid"], 101)

            # FTS5 English query
            en_res, en_total = archive.query_messages(query="Security Alert")
            self.assertEqual(en_total, 1)
            self.assertEqual(en_res[0]["account"], "gmail_1")

            # Triage update
            updated = archive.save_triage(
                account_name="qq",
                uid=101,
                priority="high",
                summary="信用卡账单待还",
                reason="涉及还款",
                action="核对账单",
            )
            self.assertEqual(updated, 1)
            high_res, high_total = archive.query_messages(priority="high")
            self.assertEqual(high_total, 1)
            self.assertEqual(high_res[0]["triage_summary"], "信用卡账单待还")

            # Notes
            nid = archive.add_note("2026-12-22 日报", "共 1 封需关注")
            self.assertGreater(nid, 0)
            notes = archive.list_notes()
            self.assertEqual(len(notes), 1)
            self.assertEqual(notes[0]["title"], "2026-12-22 日报")

            # Stats
            stats = archive.account_stats()
            self.assertEqual(len(stats), 2)

    def test_sanitize_email_html(self) -> None:
        dirty = (
            '<div><script>alert(1)</script>'
            '<a href="javascript:evil()" onclick="steal()">Bad</a>'
            '<a href="https://example.com">Good</a>'
            '<img src="https://example.com/a.png" onerror="x()"></div>'
        )
        clean = sanitize_email_html(dirty)
        self.assertNotIn("<script", clean)
        self.assertNotIn("alert(1)", clean)
        self.assertNotIn("javascript:", clean)
        self.assertNotIn("onclick", clean)
        self.assertNotIn("onerror", clean)
        self.assertIn('href="https://example.com"', clean)
        self.assertIn('target="_blank"', clean)
        self.assertIn('src="https://example.com/a.png"', clean)

    def test_auto_window_expands_after_failure_or_sleep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = MailArchive(Path(tmp) / "archive")
            now = datetime.now().astimezone()

            # Normal 1h cycle (last ok 55 min ago) -> 2h window
            t_ok = now - timedelta(minutes=55)
            archive.record_sync_run("qq", "QQ", "INBOX", t_ok, t_ok, 1, 0, "ok")
            self.assertEqual(_compute_auto_window_hours(archive, "qq", now, base_hours=1), 2)

            # Previous run failed, last ok was 2h ago -> 3h window
            t_ok2 = now - timedelta(hours=2)
            t_err = now - timedelta(hours=1)
            archive.record_sync_run("gmail_1", "G1", "INBOX", t_ok2, t_ok2, 1, 0, "ok")
            archive.record_sync_run("gmail_1", "G1", "INBOX", t_err, t_err, 0, 0, "error", "timeout")
            self.assertEqual(_compute_auto_window_hours(archive, "gmail_1", now, base_hours=1), 3)


if __name__ == "__main__":
    unittest.main()
