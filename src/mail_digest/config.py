from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from .models import (
    AccountConfig,
    AppConfig,
    GeneralConfig,
    LLMConfig,
    NotifyConfig,
    RulesConfig,
)

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def load_dotenv(env_path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ without overwriting existing vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_env(item) for item in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


def load_config(config_path: Path, env_path: Path | None = None) -> AppConfig:
    if env_path is None:
        env_path = config_path.parent / ".env"
    load_dotenv(env_path)

    if not config_path.is_file():
        raise FileNotFoundError(
            f"配置文件不存在: {config_path}\n"
            f"请先复制 config.example.toml 为 config.toml 并配置 .env。"
        )

    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    data = _expand_env(raw)

    general_raw = data.get("general", {})
    general = GeneralConfig(
        lookback_hours=int(general_raw.get("lookback_hours", 24)),
        max_emails_per_account=int(general_raw.get("max_emails_per_account", 50)),
        body_preview_chars=int(general_raw.get("body_preview_chars", 1200)),
        report_dir=str(general_raw.get("report_dir", "reports")),
        state_file=str(general_raw.get("state_file", "data/state.json")),
        archive_dir=str(
            general_raw.get("archive_dir", "~/.local/share/mail-skills/archive")
        ),
    )

    llm_raw = data.get("llm", {})
    llm = LLMConfig(
        enabled=bool(llm_raw.get("enabled", True)),
        api_base=str(llm_raw.get("api_base", "")).strip(),
        api_key=str(llm_raw.get("api_key", "")).strip(),
        model=str(llm_raw.get("model", "")).strip(),
        timeout_seconds=int(llm_raw.get("timeout_seconds", 30)),
        user_context=str(llm_raw.get("user_context", LLMConfig.user_context)),
    )

    rules_raw = data.get("rules", {})
    rules = RulesConfig(
        vip_senders=[str(x) for x in rules_raw.get("vip_senders", [])],
        vip_keywords=[str(x) for x in rules_raw.get("vip_keywords", [])],
        ignore_senders=[str(x) for x in rules_raw.get("ignore_senders", [])],
        ignore_keywords=[str(x) for x in rules_raw.get("ignore_keywords", [])],
    )

    notify_raw = data.get("notify", {})
    notify = NotifyConfig(
        macos_notification=bool(notify_raw.get("macos_notification", True)),
        wecom_webhook_url=str(notify_raw.get("wecom_webhook_url", "")).strip(),
        only_notify_when_attention_needed=bool(
            notify_raw.get("only_notify_when_attention_needed", True)
        ),
    )

    accounts: list[AccountConfig] = []
    for item in data.get("accounts", []):
        accounts.append(
            AccountConfig(
                name=str(item["name"]),
                label=str(item.get("label", item["name"])),
                provider=str(item.get("provider", "imap")),
                enabled=bool(item.get("enabled", True)),
                host=str(item.get("host", "")),
                port=int(item.get("port", 993)),
                use_ssl=bool(item.get("use_ssl", True)),
                username=str(item.get("username", "")).strip(),
                password=str(item.get("password", "")).strip(),
                folders=[str(f) for f in item.get("folders", ["INBOX"])],
                timeout_seconds=int(item.get("timeout_seconds", 30)),
            )
        )

    return AppConfig(
        general=general,
        llm=llm,
        rules=rules,
        notify=notify,
        accounts=accounts,
    )
