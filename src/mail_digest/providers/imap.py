from __future__ import annotations

import base64
import email
import html
import imaplib
import re
import ssl
from datetime import datetime, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Callable

from ..html_sanitize import sanitize_email_html
from ..models import EmailMessage
from ..state import FolderCursor
from .base import FetchBatch, MailProvider

_IMAP_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_UID_RE = re.compile(rb"UID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in ("script", "style", "head"):
            self._skip_depth += 1
        elif tag.lower() in ("br", "p", "div", "li", "tr"):
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "head") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        text = html.unescape("".join(self._chunks))
        text = re.sub(r"[ \t\r\f\v]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text)
        return text.strip()


_INVISIBLE_CHARS_RE = re.compile(r"[\u034f\u2007\u200b\u200c\u200d\ufeff]+")
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")


def html_to_text(raw_html: str) -> str:
    cleaned = _HTML_COMMENT_RE.sub("", raw_html)
    parser = _HTMLTextExtractor()
    parser.feed(cleaned)
    parser.close()
    text = _INVISIBLE_CHARS_RE.sub("", parser.get_text())
    return re.sub(r"[ \t]+", " ", text).strip()


def _normalize_charset(charset: str | None) -> str:
    if not charset:
        return "utf-8"
    lowered = charset.lower().strip().strip('"').strip("'")
    if lowered in ("gb2312", "gbk", "cp936"):
        return "gb18030"
    if lowered in ("unknown-8bit", "x-unknown", "default"):
        return "utf-8"
    return lowered


def decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            encoding = _normalize_charset(charset)
            try:
                parts.append(chunk.decode(encoding, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _decode_payload(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return raw if isinstance(raw, str) else ""
    encoding = _normalize_charset(part.get_content_charset())
    try:
        return payload.decode(encoding, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


_MAX_INLINE_CID_BYTES = 512 * 1024
_ALLOWED_INLINE_IMG_TYPES = frozenset({"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"})


def extract_body_parts(msg: Message, max_chars: int) -> tuple[str, str]:
    """Return (plain_snippet, sanitized_html) with small inline cid: images embedded as data URIs."""
    plain_parts: list[str] = []
    html_parts: list[str] = []
    cid_map: dict[str, str] = {}

    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            ctype = part.get_content_type().lower()
            content_id = str(part.get("Content-ID") or "").strip().strip("<>")
            if content_id and ctype in _ALLOWED_INLINE_IMG_TYPES:
                payload = part.get_payload(decode=True)
                if payload and len(payload) <= _MAX_INLINE_CID_BYTES:
                    b64 = base64.b64encode(payload).decode("ascii")
                    cid_map[content_id] = f"data:{ctype};base64,{b64}"
                continue

            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            if ctype == "text/plain":
                text = _decode_payload(part).strip()
                if text:
                    plain_parts.append(text)
            elif ctype == "text/html":
                raw_html = _decode_payload(part).strip()
                if raw_html:
                    html_parts.append(raw_html)
    else:
        ctype = msg.get_content_type().lower()
        content = _decode_payload(msg).strip()
        if ctype == "text/html":
            html_parts.append(content)
        else:
            plain_parts.append(content)

    raw_html_combined = "\n".join(html_parts).strip()
    if raw_html_combined and cid_map:
        for cid, data_uri in cid_map.items():
            raw_html_combined = raw_html_combined.replace(f"cid:{cid}", data_uri)
    sanitized_html = sanitize_email_html(raw_html_combined) if raw_html_combined else ""

    if plain_parts:
        text = "\n".join(plain_parts)
    elif raw_html_combined:
        text = html_to_text(raw_html_combined)
    else:
        text = ""

    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "..."
    return text, sanitized_html


def extract_body_snippet(msg: Message, max_chars: int) -> str:
    snippet, _ = extract_body_parts(msg, max_chars)
    return snippet


def parse_received_at(date_header: object | None) -> datetime:
    if date_header:
        try:
            dt = parsedate_to_datetime(str(date_header))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone()
        except (TypeError, ValueError, IndexError):
            pass
    return datetime.now().astimezone()


def _format_imap_since(dt: datetime) -> str:
    return f"{dt.day:02d}-{_IMAP_MONTHS[dt.month - 1]}-{dt.year}"


class ImapMailProvider(MailProvider):
    def _connect(self) -> imaplib.IMAP4:
        if not self.account.username or not self.account.password:
            raise ValueError(
                f"账号 [{self.account.name}] 缺少用户名或密码/授权码，请检查 .env 与 config.toml。"
            )
        if self.account.use_ssl:
            ctx = ssl.create_default_context()
            conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                self.account.host,
                self.account.port,
                ssl_context=ctx,
                timeout=self.account.timeout_seconds,
            )
        else:
            conn = imaplib.IMAP4(
                self.account.host,
                self.account.port,
                timeout=self.account.timeout_seconds,
            )
        conn.login(self.account.username, self.account.password)
        return conn

    def test_connection(self) -> str:
        conn = self._connect()
        try:
            folder = self.account.folders[0] if self.account.folders else "INBOX"
            status, data = conn.select(folder, readonly=True)
            if status != "OK":
                raise RuntimeError(f"无法打开文件夹 {folder}: {data}")
            total = data[0].decode("utf-8", errors="replace") if data and data[0] else "?"
            return f"连接成功 ({self.account.host}, {folder} 共 {total} 封邮件)"
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    def _parse_fetched_item(
        self,
        folder: str,
        uid: int,
        raw_email: bytes,
        is_unread: bool,
        body_preview_chars: int,
        cutoff_dt: datetime | None = None,
    ) -> EmailMessage | None:
        parsed = email.message_from_bytes(raw_email)
        received_at = parse_received_at(parsed.get("Date"))
        if cutoff_dt is not None and received_at < cutoff_dt:
            return None

        subject = decode_mime_header(str(parsed.get("Subject") or "")) or "(无主题)"
        raw_from = str(parsed.get("From") or "")
        sender_name_raw, sender_email = parseaddr(raw_from)
        sender_name = decode_mime_header(sender_name_raw)
        message_id = str(parsed.get("Message-ID") or "").strip()
        snippet, body_html = extract_body_parts(parsed, body_preview_chars)

        return EmailMessage(
            account_name=self.account.name,
            account_label=self.account.label,
            folder=folder,
            uid=uid,
            message_id=message_id,
            subject=subject,
            sender_name=sender_name,
            sender_email=sender_email.lower(),
            received_at=received_at,
            snippet=snippet,
            is_unread=is_unread,
            body_html=body_html,
        )

    def fetch_folder(
        self,
        folder: str,
        cursor: FolderCursor,
        cutoff_dt: datetime,
        max_emails: int,
        body_preview_chars: int,
        ignore_cursor: bool = False,
        skip_uids: set[int] | None = None,
        batch_size: int = 25,
        on_batch: Callable[[list[EmailMessage], int, int], None] | None = None,
    ) -> FetchBatch:
        conn = self._connect()
        try:
            status, _ = conn.select(folder, readonly=True)
            if status != "OK":
                raise RuntimeError(f"无法以只读模式打开文件夹: {folder}")

            _, uv_data = conn.response("UIDVALIDITY")
            uidvalidity: str | None = None
            if uv_data and uv_data[0]:
                uidvalidity = uv_data[0].decode("utf-8", errors="replace").strip()

            use_cursor = (
                not ignore_cursor
                and cursor.last_uid > 0
                and (cursor.uidvalidity is None or cursor.uidvalidity == uidvalidity)
            )

            if use_cursor:
                search_criteria = f"UID {cursor.last_uid + 1}:*"
                status, search_data = conn.uid("SEARCH", None, search_criteria)
            else:
                since_str = _format_imap_since(cutoff_dt)
                status, search_data = conn.uid("SEARCH", None, "SINCE", since_str)

            if status != "OK":
                raise RuntimeError(f"IMAP SEARCH 失败 ({folder}): {search_data}")

            raw_uids = search_data[0].split() if search_data and search_data[0] else []
            uids = sorted(int(u) for u in raw_uids if u.isdigit())

            if use_cursor:
                uids = [u for u in uids if u > cursor.last_uid]

            highest_uid = max(uids[-1] if uids else 0, cursor.last_uid if use_cursor else 0)

            if skip_uids:
                uids = [u for u in uids if u not in skip_uids]

            if max_emails > 0 and len(uids) > max_emails:
                uids = uids[-max_emails:]

            # Fetch newest batches first so recent emails appear immediately
            uids_desc = list(reversed(uids))
            total_to_fetch = len(uids_desc)
            effective_cutoff = None if use_cursor else cutoff_dt
            messages: list[EmailMessage] = []
            processed = 0

            for start in range(0, total_to_fetch, max(batch_size, 1)):
                chunk_uids = uids_desc[start : start + max(batch_size, 1)]
                uid_csv = ",".join(str(u) for u in chunk_uids)
                chunk_msgs: list[EmailMessage] = []

                try:
                    status, msg_data = conn.uid("FETCH", uid_csv, "(UID FLAGS BODY.PEEK[])")
                except Exception:
                    status, msg_data = "NO", []

                if status == "OK" and msg_data:
                    for item in msg_data:
                        if isinstance(item, tuple) and len(item) >= 2:
                            meta, body_bytes = item[0], item[1]
                            if not isinstance(meta, bytes) or not isinstance(body_bytes, bytes):
                                continue
                            uid_m = _UID_RE.search(meta)
                            if not uid_m:
                                continue
                            uid = int(uid_m.group(1))
                            is_unread = True
                            flags_m = _FLAGS_RE.search(meta)
                            if flags_m and b"\\Seen" in flags_m.group(1):
                                is_unread = False
                            parsed_msg = self._parse_fetched_item(
                                folder=folder,
                                uid=uid,
                                raw_email=body_bytes,
                                is_unread=is_unread,
                                body_preview_chars=body_preview_chars,
                                cutoff_dt=effective_cutoff,
                            )
                            if parsed_msg is not None:
                                chunk_msgs.append(parsed_msg)
                else:
                    # Fallback to single-UID fetch if batch failed
                    for uid in chunk_uids:
                        try:
                            s1, d1 = conn.uid("FETCH", str(uid), "(FLAGS BODY.PEEK[])")
                        except Exception:
                            continue
                        if s1 != "OK" or not d1:
                            continue
                        for item in d1:
                            if isinstance(item, tuple) and len(item) >= 2:
                                meta, body_bytes = item[0], item[1]
                                if not isinstance(body_bytes, bytes):
                                    continue
                                is_unread = True
                                if isinstance(meta, bytes):
                                    flags_m = _FLAGS_RE.search(meta)
                                    if flags_m and b"\\Seen" in flags_m.group(1):
                                        is_unread = False
                                parsed_msg = self._parse_fetched_item(
                                    folder=folder,
                                    uid=uid,
                                    raw_email=body_bytes,
                                    is_unread=is_unread,
                                    body_preview_chars=body_preview_chars,
                                    cutoff_dt=effective_cutoff,
                                )
                                if parsed_msg is not None:
                                    chunk_msgs.append(parsed_msg)
                                break

                processed += len(chunk_uids)
                if on_batch is not None:
                    on_batch(chunk_msgs, processed, total_to_fetch)
                else:
                    messages.extend(chunk_msgs)

            messages.sort(key=lambda m: m.received_at, reverse=True)
            return FetchBatch(
                messages=messages,
                uidvalidity=uidvalidity,
                highest_uid=highest_uid,
            )
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    def fetch_by_uid(
        self,
        folder: str,
        uid: int,
        max_chars: int = 8000,
    ) -> EmailMessage | None:
        conn = self._connect()
        try:
            status, _ = conn.select(folder, readonly=True)
            if status != "OK":
                raise RuntimeError(f"无法以只读模式打开文件夹: {folder}")

            status, msg_data = conn.uid("FETCH", str(uid), "(FLAGS BODY.PEEK[])")
            if status != "OK" or not msg_data:
                return None

            raw_email: bytes | None = None
            is_unread = True
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2:
                    meta, body_bytes = item[0], item[1]
                    if isinstance(meta, bytes):
                        flags_match = _FLAGS_RE.search(meta)
                        if flags_match and b"\\Seen" in flags_match.group(1):
                            is_unread = False
                    if isinstance(body_bytes, bytes):
                        raw_email = body_bytes
                        break

            if raw_email is None:
                return None

            parsed = email.message_from_bytes(raw_email)
            received_at = parse_received_at(parsed.get("Date"))
            subject = decode_mime_header(str(parsed.get("Subject") or "")) or "(无主题)"
            raw_from = str(parsed.get("From") or "")
            sender_name_raw, sender_email = parseaddr(raw_from)
            sender_name = decode_mime_header(sender_name_raw)
            message_id = str(parsed.get("Message-ID") or "").strip()
            snippet, body_html = extract_body_parts(parsed, max_chars)

            return EmailMessage(
                account_name=self.account.name,
                account_label=self.account.label,
                folder=folder,
                uid=uid,
                message_id=message_id,
                subject=subject,
                sender_name=sender_name,
                sender_email=sender_email.lower(),
                received_at=received_at,
                snippet=snippet,
                is_unread=is_unread,
                body_html=body_html,
            )
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    def set_read_status(self, folder: str, uid: int, is_read: bool) -> None:
        conn = self._connect()
        try:
            status, data = conn.select(folder, readonly=False)
            if status != "OK":
                raise RuntimeError(f"无法以可写模式打开文件夹 {folder}: {data}")
            op = "+FLAGS.SILENT" if is_read else "-FLAGS.SILENT"
            status, resp = conn.uid("STORE", str(uid), op, r"(\Seen)")
            if status != "OK":
                raise RuntimeError(f"同步修改已读状态失败 (uid={uid}): {resp}")
        finally:
            try:
                conn.logout()
            except Exception:
                pass
