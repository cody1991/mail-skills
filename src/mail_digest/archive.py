from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import EmailMessage

_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_name TEXT NOT NULL,
    account_label TEXT NOT NULL,
    folder TEXT NOT NULL,
    uid INTEGER NOT NULL,
    message_id TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '',
    sender_email TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    received_ts REAL NOT NULL,
    is_unread INTEGER NOT NULL DEFAULT 1,
    snippet TEXT NOT NULL DEFAULT '',
    body_full TEXT NOT NULL DEFAULT '',
    body_html TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT '',
    triage_summary TEXT NOT NULL DEFAULT '',
    triage_reason TEXT NOT NULL DEFAULT '',
    triage_action TEXT NOT NULL DEFAULT '',
    triage_status TEXT NOT NULL DEFAULT 'open',
    synced_at TEXT NOT NULL,
    UNIQUE(account_name, folder, uid)
);

CREATE INDEX IF NOT EXISTS idx_messages_received_ts ON messages(received_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_account_ts ON messages(account_name, received_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_priority ON messages(priority, received_ts DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    subject,
    sender_name,
    sender_email,
    snippet,
    body_full,
    triage_summary,
    content='messages',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, subject, sender_name, sender_email, snippet, body_full, triage_summary)
    VALUES (new.id, new.subject, new.sender_name, new.sender_email, new.snippet, new.body_full, new.triage_summary);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, subject, sender_name, sender_email, snippet, body_full, triage_summary)
    VALUES ('delete', old.id, old.subject, old.sender_name, old.sender_email, old.snippet, old.body_full, old.triage_summary);
END;

CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, subject, sender_name, sender_email, snippet, body_full, triage_summary)
    VALUES ('delete', old.id, old.subject, old.sender_name, old.sender_email, old.snippet, old.body_full, old.triage_summary);
    INSERT INTO messages_fts(rowid, subject, sender_name, sender_email, snippet, body_full, triage_summary)
    VALUES (new.id, new.subject, new.sender_name, new.sender_email, new.snippet, new.body_full, new.triage_summary);
END;

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_name TEXT NOT NULL,
    account_label TEXT NOT NULL,
    folder TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error_message TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_sync_runs_account ON sync_runs(account_name, finished_at DESC);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    account_scope TEXT NOT NULL DEFAULT 'all',
    created_at TEXT NOT NULL
);
"""


def _row_to_dict(row: sqlite3.Row, include_html: bool = True) -> dict[str, Any]:
    sender_name = row["sender_name"] or ""
    sender_email = row["sender_email"] or ""
    if sender_name and sender_email and sender_name != sender_email:
        sender_display = f"{sender_name} <{sender_email}>"
    else:
        sender_display = sender_email or sender_name or "(未知发件人)"

    raw_html = row["body_html"] if "body_html" in row.keys() else ""
    return {
        "id": row["id"],
        "account": row["account_name"],
        "account_label": row["account_label"],
        "folder": row["folder"],
        "uid": row["uid"],
        "message_id": row["message_id"],
        "subject": row["subject"],
        "sender_name": sender_name,
        "sender_email": sender_email,
        "sender": sender_display,
        "received_at": row["received_at"],
        "received_ts": row["received_ts"],
        "is_unread": bool(row["is_unread"]),
        "snippet": row["snippet"],
        "body_full": row["body_full"],
        "has_html": bool(raw_html),
        "body_html": raw_html if include_html else "",
        "priority": row["priority"],
        "triage_summary": row["triage_summary"],
        "triage_reason": row["triage_reason"],
        "triage_action": row["triage_action"],
        "triage_status": row["triage_status"],
        "synced_at": row["synced_at"],
    }


def _fts_quote(query: str) -> str:
    tokens = [t.strip().replace('"', '""') for t in query.split() if t.strip()]
    return " AND ".join(f'"{t}"' for t in tokens)


class MailArchive:
    """Local unified SQLite + FTS5 archive for multi-mailbox emails, triage tags, and notes."""

    def __init__(self, archive_dir: Path) -> None:
        self.archive_dir = archive_dir.expanduser()
        self.db_path = self.archive_dir / "mail.db"
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
            if "body_html" not in cols:
                conn.execute("ALTER TABLE messages ADD COLUMN body_html TEXT NOT NULL DEFAULT ''")

    def upsert_messages(self, messages: list[EmailMessage]) -> int:
        if not messages:
            return 0
        now_iso = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        new_count = 0
        with self._connect() as conn:
            for msg in messages:
                received_str = msg.received_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
                received_ts = msg.received_at.timestamp()
                existing = conn.execute(
                    "SELECT id FROM messages WHERE account_name = ? AND folder = ? AND uid = ?",
                    (msg.account_name, msg.folder, msg.uid),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO messages (
                            account_name, account_label, folder, uid, message_id,
                            subject, sender_name, sender_email, received_at, received_ts,
                            is_unread, snippet, body_html, synced_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            msg.account_name,
                            msg.account_label,
                            msg.folder,
                            msg.uid,
                            msg.message_id,
                            msg.subject,
                            msg.sender_name,
                            msg.sender_email,
                            received_str,
                            received_ts,
                            1 if msg.is_unread else 0,
                            msg.snippet,
                            msg.body_html,
                            now_iso,
                        ),
                    )
                    new_count += 1
                else:
                    conn.execute(
                        """
                        UPDATE messages
                        SET account_label = ?, is_unread = ?, synced_at = ?,
                            snippet = CASE WHEN length(?) > length(snippet) THEN ? ELSE snippet END,
                            body_html = CASE WHEN length(?) > length(body_html) THEN ? ELSE body_html END
                        WHERE id = ?
                        """,
                        (
                            msg.account_label,
                            1 if msg.is_unread else 0,
                            now_iso,
                            msg.snippet,
                            msg.snippet,
                            msg.body_html,
                            msg.body_html,
                            existing["id"],
                        ),
                    )
        return new_count

    def update_read_status(
        self,
        account_name: str,
        folder: str,
        uid: int,
        is_unread: bool,
    ) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE messages SET is_unread = ? WHERE account_name = ? AND folder = ? AND uid = ?",
                (1 if is_unread else 0, account_name, folder, uid),
            )
            return cur.rowcount > 0

    def update_full_body(
        self,
        account_name: str,
        folder: str,
        uid: int,
        body_full: str,
        body_html: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE messages
                SET body_full = ?,
                    body_html = CASE WHEN length(?) > 0 THEN ? ELSE body_html END
                WHERE account_name = ? AND folder = ? AND uid = ?
                """,
                (body_full, body_html, body_html, account_name, folder, uid),
            )

    def save_triage(
        self,
        account_name: str,
        uid: int,
        priority: str,
        summary: str = "",
        reason: str = "",
        action: str = "",
        status: str = "open",
        folder: str | None = None,
    ) -> int:
        with self._connect() as conn:
            if folder:
                cur = conn.execute(
                    """
                    UPDATE messages
                    SET priority = ?, triage_summary = ?, triage_reason = ?,
                        triage_action = ?, triage_status = ?
                    WHERE account_name = ? AND folder = ? AND uid = ?
                    """,
                    (priority, summary, reason, action, status, account_name, folder, uid),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE messages
                    SET priority = ?, triage_summary = ?, triage_reason = ?,
                        triage_action = ?, triage_status = ?
                    WHERE account_name = ? AND uid = ?
                    """,
                    (priority, summary, reason, action, status, account_name, uid),
                )
            return cur.rowcount

    def update_triage_by_id(
        self,
        msg_id: int,
        priority: str | None = None,
        triage_status: str | None = None,
        triage_summary: str | None = None,
        triage_action: str | None = None,
    ) -> bool:
        fields: list[str] = []
        params: list[Any] = []
        if priority is not None:
            fields.append("priority = ?")
            params.append(priority)
        if triage_status is not None:
            fields.append("triage_status = ?")
            params.append(triage_status)
        if triage_summary is not None:
            fields.append("triage_summary = ?")
            params.append(triage_summary)
        if triage_action is not None:
            fields.append("triage_action = ?")
            params.append(triage_action)
        if not fields:
            return False
        params.append(msg_id)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE messages SET {', '.join(fields)} WHERE id = ?",
                params,
            )
            return cur.rowcount > 0

    def record_sync_run(
        self,
        account_name: str,
        account_label: str,
        folder: str,
        started_at: datetime,
        finished_at: datetime,
        fetched_count: int,
        new_count: int,
        status: str,
        error_message: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_runs (
                    account_name, account_label, folder, started_at, finished_at,
                    fetched_count, new_count, status, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_name,
                    account_label,
                    folder,
                    started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                    finished_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                    fetched_count,
                    new_count,
                    status,
                    error_message,
                ),
            )

    def query_messages(
        self,
        accounts: list[str] | None = None,
        hours: int | None = None,
        days: int | None = None,
        unread_only: bool = False,
        priority: str | None = None,
        sender: str | None = None,
        subject: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where_clauses: list[str] = []
        params: list[Any] = []
        join_fts = False

        if accounts:
            placeholders = ",".join("?" for _ in accounts)
            where_clauses.append(f"m.account_name IN ({placeholders})")
            params.extend(accounts)

        now = datetime.now().astimezone()
        if hours is not None and hours > 0:
            cutoff_ts = (now - timedelta(hours=hours)).timestamp()
            where_clauses.append("m.received_ts >= ?")
            params.append(cutoff_ts)
        elif days is not None and days > 0:
            cutoff_ts = (now - timedelta(days=days)).timestamp()
            where_clauses.append("m.received_ts >= ?")
            params.append(cutoff_ts)

        if unread_only:
            where_clauses.append("m.is_unread = 1")

        if priority:
            if priority == "attention":
                where_clauses.append("m.priority IN ('high', 'medium')")
            else:
                where_clauses.append("m.priority = ?")
                params.append(priority)

        if sender:
            like = f"%{sender.strip()}%"
            where_clauses.append("(m.sender_name LIKE ? OR m.sender_email LIKE ?)")
            params.extend([like, like])

        if subject:
            where_clauses.append("m.subject LIKE ?")
            params.append(f"%{subject.strip()}%")

        q_clean = (query or "").strip()
        if q_clean:
            # Use LIKE fallback for CJK substrings where unicode61 word boundaries may not split characters
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in q_clean)
            if has_cjk:
                like = f"%{q_clean}%"
                where_clauses.append(
                    "(m.subject LIKE ? OR m.sender_name LIKE ? OR m.sender_email LIKE ? "
                    "OR m.snippet LIKE ? OR m.body_full LIKE ? OR m.triage_summary LIKE ?)"
                )
                params.extend([like, like, like, like, like, like])
            else:
                join_fts = True
                where_clauses.append("messages_fts MATCH ?")
                params.append(_fts_quote(q_clean))

        from_sql = "messages m"
        if join_fts:
            from_sql += " JOIN messages_fts ON messages_fts.rowid = m.id"

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self._connect() as conn:
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {from_sql} {where_sql}",
                    params,
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT m.* FROM {from_sql}
                {where_sql}
                ORDER BY m.received_ts DESC, m.id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

        return [_row_to_dict(r, include_html=False) for r in rows], total

    def last_ok_sync_time(self, account_name: str) -> datetime | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT finished_at FROM sync_runs
                WHERE account_name = ? AND status = 'ok'
                ORDER BY id DESC LIMIT 1
                """,
                (account_name,),
            ).fetchone()
        if not row or not row["finished_at"]:
            return None
        local_tz = datetime.now().astimezone().tzinfo
        try:
            return datetime.strptime(str(row["finished_at"]), "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=local_tz
            )
        except ValueError:
            return None

    def get_existing_uids(self, account_name: str, folder: str) -> set[int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT uid FROM messages WHERE account_name = ? AND folder = ?",
                (account_name, folder),
            ).fetchall()
        return {int(r["uid"]) for r in rows}

    def get_message_by_id(self, msg_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def get_message_by_uid(
        self, account_name: str, uid: int, folder: str | None = None
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            if folder:
                row = conn.execute(
                    "SELECT * FROM messages WHERE account_name = ? AND folder = ? AND uid = ?",
                    (account_name, folder, uid),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM messages WHERE account_name = ? AND uid = ? ORDER BY id DESC LIMIT 1",
                    (account_name, uid),
                ).fetchone()
        return _row_to_dict(row) if row else None

    def account_stats(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    account_name,
                    MAX(account_label) AS account_label,
                    COUNT(*) AS total_count,
                    SUM(CASE WHEN is_unread = 1 THEN 1 ELSE 0 END) AS unread_count,
                    SUM(CASE WHEN priority = 'high' AND triage_status = 'open' THEN 1 ELSE 0 END) AS high_count,
                    MAX(received_at) AS latest_received_at
                FROM messages
                GROUP BY account_name
                ORDER BY account_name
                """
            ).fetchall()
            sync_rows = conn.execute(
                """
                SELECT s1.*
                FROM sync_runs s1
                JOIN (
                    SELECT account_name, MAX(id) AS max_id
                    FROM sync_runs
                    GROUP BY account_name
                ) s2 ON s1.id = s2.max_id
                """
            ).fetchall()

        sync_map = {r["account_name"]: dict(r) for r in sync_rows}
        stats: list[dict[str, Any]] = []
        seen: set[str] = set()
        for r in rows:
            name = r["account_name"]
            seen.add(name)
            last_sync = sync_map.get(name)
            stats.append(
                {
                    "account": name,
                    "account_label": r["account_label"],
                    "total_count": int(r["total_count"] or 0),
                    "unread_count": int(r["unread_count"] or 0),
                    "high_count": int(r["high_count"] or 0),
                    "latest_received_at": r["latest_received_at"] or "",
                    "last_sync": last_sync,
                }
            )
        for name, last_sync in sync_map.items():
            if name not in seen:
                stats.append(
                    {
                        "account": name,
                        "account_label": last_sync["account_label"],
                        "total_count": 0,
                        "unread_count": 0,
                        "high_count": 0,
                        "latest_received_at": "",
                        "last_sync": last_sync,
                    }
                )
        return stats

    def add_note(self, title: str, content: str, account_scope: str = "all") -> int:
        now_iso = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notes (title, content, account_scope, created_at) VALUES (?, ?, ?, ?)",
                (title, content, account_scope, now_iso),
            )
            return int(cur.lastrowid or 0)

    def list_notes(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM notes ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
