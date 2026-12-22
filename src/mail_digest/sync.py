from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .archive import MailArchive
from .models import AccountConfig, AppConfig
from .providers import create_provider
from .rules import apply_rules
from .state import FolderCursor


@dataclass(slots=True)
class SyncAccountResult:
    account: str
    account_label: str
    fetched_count: int = 0
    new_count: int = 0
    status: str = "ok"
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "account_label": self.account_label,
            "fetched_count": self.fetched_count,
            "new_count": self.new_count,
            "status": self.status,
            "error": self.error,
        }


def sync_accounts(
    cfg: AppConfig,
    archive: MailArchive,
    accounts: list[AccountConfig],
    hours: int = 72,
    max_emails: int | None = None,
    apply_local_rules: bool = True,
) -> list[SyncAccountResult]:
    """Fetch recent emails from each account and upsert them into the local SQLite archive."""
    now = datetime.now().astimezone()
    cutoff_dt = now - timedelta(hours=hours)
    limit = max_emails if max_emails is not None else cfg.general.max_emails_per_account
    results: list[SyncAccountResult] = []

    for acc in accounts:
        started = datetime.now().astimezone()
        res = SyncAccountResult(account=acc.name, account_label=acc.label)
        try:
            provider = create_provider(acc)
            for folder in acc.folders:
                batch = provider.fetch_folder(
                    folder=folder,
                    cursor=FolderCursor(),
                    cutoff_dt=cutoff_dt,
                    max_emails=limit,
                    body_preview_chars=cfg.general.body_preview_chars,
                    ignore_cursor=True,
                )
                new_count = archive.upsert_messages(batch.messages)
                res.fetched_count += len(batch.messages)
                res.new_count += new_count

                if apply_local_rules:
                    for msg in batch.messages:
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

                archive.record_sync_run(
                    account_name=acc.name,
                    account_label=acc.label,
                    folder=folder,
                    started_at=started,
                    finished_at=datetime.now().astimezone(),
                    fetched_count=len(batch.messages),
                    new_count=new_count,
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
                fetched_count=0,
                new_count=0,
                status="error",
                error_message=str(exc),
            )
        results.append(res)

    return results
