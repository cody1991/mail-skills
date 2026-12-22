from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .archive import MailArchive
from .models import AccountConfig, AppConfig, EmailMessage
from .providers import create_provider
from .providers.imap import ImapMailProvider
from .rules import apply_rules
from .state import FolderCursor


@dataclass(slots=True)
class SyncAccountResult:
    account: str
    account_label: str
    account_email: str = ""
    lookback_hours: int = 0
    fetched_count: int = 0
    new_count: int = 0
    new_messages: list[EmailMessage] = field(default_factory=list)
    status: str = "ok"
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "account_label": self.account_label,
            "account_email": self.account_email,
            "lookback_hours": self.lookback_hours,
            "fetched_count": self.fetched_count,
            "new_count": self.new_count,
            "status": self.status,
            "error": self.error,
        }


def _persist_batch(
    cfg: AppConfig,
    archive: MailArchive,
    acc: AccountConfig,
    folder: str,
    msgs: list[EmailMessage],
    apply_local_rules: bool,
) -> tuple[int, list[EmailMessage]]:
    existing_before = archive.get_existing_uids(acc.name, folder)
    new_msgs = [m for m in msgs if m.uid not in existing_before]
    new_count = archive.upsert_messages(msgs)
    if apply_local_rules:
        for msg in msgs:
            existing = archive.get_message_by_uid(acc.name, msg.uid, folder)
            if existing and existing.get("priority"):
                continue
            rule_hit = apply_rules(msg, cfg.rules)
            if rule_hit is not None:
                archive.save_triage(
                    account_name=acc.name,
                    folder=folder,
                    uid=msg.uid,
                    priority=rule_hit.priority,
                    summary=rule_hit.summary,
                    reason=rule_hit.reason,
                    action=rule_hit.action,
                    status="open",
                )
    return new_count, new_msgs


def _compute_auto_window_hours(
    archive: MailArchive,
    account_name: str,
    now: datetime,
    base_hours: int = 1,
    max_hours: int = 168,
) -> int:
    last_ok = archive.last_ok_sync_time(account_name)
    if last_ok is None:
        return max(base_hours, 2)
    elapsed_hours = max(0.0, (now - last_ok).total_seconds() / 3600.0)
    # Add 1h overlap buffer so boundary emails are never missed; if previous run(s) failed, window grows automatically
    needed = max(base_hours + 1, int(math.ceil(max(0.0, elapsed_hours - 0.02))) + 1)
    return min(needed, max_hours)


def sync_accounts(
    cfg: AppConfig,
    archive: MailArchive,
    accounts: list[AccountConfig],
    hours: int = 72,
    since_dt: datetime | None = None,
    max_emails: int | None = None,
    apply_local_rules: bool = False,
    skip_existing: bool = False,
    show_progress: bool = False,
    auto_window: bool = False,
) -> list[SyncAccountResult]:
    """Fetch emails from each account and upsert them into the local SQLite archive."""
    now = datetime.now().astimezone()
    limit = max_emails if max_emails is not None else cfg.general.max_emails_per_account
    results: list[SyncAccountResult] = []

    for acc in accounts:
        started = datetime.now().astimezone()
        if since_dt is not None:
            cutoff_dt = since_dt
            acc_hours = max(1, int(math.ceil((now - since_dt).total_seconds() / 3600.0)))
        elif auto_window:
            acc_hours = _compute_auto_window_hours(archive, acc.name, now, base_hours=max(hours, 1))
            cutoff_dt = now - timedelta(hours=acc_hours)
        else:
            acc_hours = hours
            cutoff_dt = now - timedelta(hours=hours)

        res = SyncAccountResult(
            account=acc.name,
            account_label=acc.label,
            account_email=acc.username,
            lookback_hours=acc_hours,
        )
        try:
            provider = create_provider(acc)
            for folder in acc.folders:
                effective_skip = skip_existing or auto_window
                skip_uids = archive.get_existing_uids(acc.name, folder) if effective_skip else None
                folder_fetched = 0
                folder_new = 0
                folder_new_msgs: list[EmailMessage] = []

                if isinstance(provider, ImapMailProvider):
                    def _on_batch(batch_msgs: list[EmailMessage], done: int, total: int) -> None:
                        nonlocal folder_fetched, folder_new
                        added, added_msgs = _persist_batch(
                            cfg, archive, acc, folder, batch_msgs, apply_local_rules
                        )
                        folder_fetched += len(batch_msgs)
                        folder_new += added
                        folder_new_msgs.extend(added_msgs)
                        if show_progress:
                            print(
                                f"  [{acc.username or acc.label}] {done}/{total} 已处理（本批入档 {added}）",
                                file=sys.stderr,
                                flush=True,
                            )

                    provider.fetch_folder(
                        folder=folder,
                        cursor=FolderCursor(),
                        cutoff_dt=cutoff_dt,
                        max_emails=limit,
                        body_preview_chars=cfg.general.body_preview_chars,
                        ignore_cursor=True,
                        skip_uids=skip_uids,
                        batch_size=25,
                        on_batch=_on_batch,
                    )
                else:
                    batch = provider.fetch_folder(
                        folder=folder,
                        cursor=FolderCursor(),
                        cutoff_dt=cutoff_dt,
                        max_emails=limit,
                        body_preview_chars=cfg.general.body_preview_chars,
                        ignore_cursor=True,
                    )
                    folder_new, folder_new_msgs = _persist_batch(
                        cfg, archive, acc, folder, batch.messages, apply_local_rules
                    )
                    folder_fetched = len(batch.messages)

                res.fetched_count += folder_fetched
                res.new_count += folder_new
                res.new_messages.extend(folder_new_msgs)
                archive.record_sync_run(
                    account_name=acc.name,
                    account_label=acc.label,
                    folder=folder,
                    started_at=started,
                    finished_at=datetime.now().astimezone(),
                    fetched_count=folder_fetched,
                    new_count=folder_new,
                    status="ok",
                )
        except Exception as exc:
            res.status = "error"
            res.error = str(exc)
            archive.record_sync_run(
                account_name=acc.name,
                account_label=acc.label,
                folder=acc.folders[0] if acc.folders else "INBOX",
                started_at=started,
                finished_at=datetime.now().astimezone(),
                fetched_count=res.fetched_count,
                new_count=res.new_count,
                status="error",
                error_message=str(exc),
            )
        results.append(res)

    return results
