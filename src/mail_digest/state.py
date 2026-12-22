from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(slots=True)
class FolderCursor:
    uidvalidity: str | None = None
    last_uid: int = 0
    updated_at: str = ""


class StateStore:
    """Persist per-account/per-folder scan cursors so each run only processes new emails."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, dict[str, dict[str, object]]] = {}
        self.load()

    def load(self) -> None:
        if self.path.is_file():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self._data = {}
        else:
            self._data = {}

    def get_cursor(self, account_name: str, folder: str) -> FolderCursor:
        raw = self._data.get(account_name, {}).get(folder, {})
        return FolderCursor(
            uidvalidity=str(raw["uidvalidity"]) if raw.get("uidvalidity") is not None else None,
            last_uid=int(raw.get("last_uid", 0)),
            updated_at=str(raw.get("updated_at", "")),
        )

    def update_cursor(
        self,
        account_name: str,
        folder: str,
        uidvalidity: str | None,
        last_uid: int,
    ) -> None:
        self._data.setdefault(account_name, {})[folder] = {
            "uidvalidity": uidvalidity,
            "last_uid": last_uid,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)
