from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, timedelta
from email.utils import parseaddr

from ..models import EmailMessage
from ..state import FolderCursor
from .base import FetchBatch, MailProvider

_INVISIBLE_CHARS_RE = re.compile(r"[\u034f\u2007\u200b\u200c\u200d\ufeff]+")
_REC_SEP = "\x1e"
_FIELD_SEP = "\x1f"

_APPLESCRIPT_HELPERS = r"""
on findTargetAccount(accountHint)
  tell application "Mail"
    repeat with a in every account
      if (name of a as string) is accountHint then
        return a
      end if
      try
        set addrs to (email addresses of a as string)
        if addrs contains accountHint then
          return a
        end if
      end try
    end repeat
  end tell
  error "未在 macOS 邮件(Mail.app)中找到账户: " & accountHint
end findTargetAccount

on findTargetMailbox(acct, folderHint)
  tell application "Mail"
    repeat with b in every mailbox of acct
      set bName to (name of b as string)
      if bName is folderHint then
        return b
      end if
      if (folderHint is "INBOX" or folderHint is "inbox") and (bName is "INBOX" or bName is "收件箱") then
        return b
      end if
    end repeat
  end tell
  error "未找到文件夹: " & folderHint
end findTargetMailbox

on formatDate(d)
  set y to year of d as integer
  set m to month of d as integer
  set dy to day of d as integer
  set secs to time of d as integer
  set hh to secs div 3600
  set mm to (secs mod 3600) div 60
  set ss to secs mod 60
  return (y as string) & "-" & my pad2(m) & "-" & my pad2(dy) & " " & my pad2(hh) & ":" & my pad2(mm) & ":" & my pad2(ss)
end formatDate

on pad2(n)
  if n < 10 then
    return "0" & (n as string)
  end if
  return (n as string)
end pad2
"""

_AS_TEST_SCRIPT = _APPLESCRIPT_HELPERS + r"""
on run argv
  set accountHint to item 1 of argv
  set folderHint to item 2 of argv
  set acct to my findTargetAccount(accountHint)
  set box to my findTargetMailbox(acct, folderHint)
  tell application "Mail"
    return (name of acct as string) & (character id 31) & (name of box as string) & (character id 31) & ((count of messages of box) as string)
  end tell
end run
"""

_AS_FETCH_SCRIPT = _APPLESCRIPT_HELPERS + r"""
on run argv
  set accountHint to item 1 of argv
  set folderHint to item 2 of argv
  set maxScan to (item 3 of argv) as integer
  set maxChars to (item 4 of argv) as integer
  set cutoffStr to item 5 of argv
  set maxReturn to (item 6 of argv) as integer
  set fSep to character id 31
  set rSep to character id 30

  set acct to my findTargetAccount(accountHint)
  set box to my findTargetMailbox(acct, folderHint)

  tell application "Mail"
    set totalCount to count of messages of box
    if totalCount is 0 then
      return ""
    end if
    set fetchEnd to maxScan
    if fetchEnd > totalCount then
      set fetchEnd to totalCount
    end if
    set msgList to messages 1 thru fetchEnd of box
    set outLines to {}
    set olderStreak to 0
    repeat with m in msgList
      set dateVal to ""
      try
        set dateVal to my formatDate(date received of m)
      end try
      if cutoffStr is not "" and dateVal is not "" and dateVal < cutoffStr then
        set olderStreak to olderStreak + 1
        if olderStreak ≥ 3 then
          exit repeat
        end if
      else
        set olderStreak to 0
        set uidVal to ""
        try
          set uidVal to (id of m as string)
        end try
        set msgIdVal to ""
        try
          set msgIdVal to (message id of m as string)
        end try
        set subjVal to ""
        try
          set subjVal to (subject of m as string)
        end try
        set senderVal to ""
        try
          set senderVal to (sender of m as string)
        end try
        set readVal to "0"
        try
          if (read status of m) then
            set readVal to "1"
          end if
        end try
        set bodyVal to ""
        if maxChars > 0 then
          try
            set rawBody to (content of m as string)
            if (length of rawBody) > maxChars then
              set bodyVal to (text 1 thru maxChars of rawBody)
            else
              set bodyVal to rawBody
            end if
          end try
        end if
        set end of outLines to uidVal & fSep & msgIdVal & fSep & subjVal & fSep & senderVal & fSep & dateVal & fSep & readVal & fSep & bodyVal
        if maxReturn > 0 and (count of outLines) ≥ maxReturn then
          exit repeat
        end if
      end if
    end repeat
    set AppleScript's text item delimiters to rSep
    return outLines as string
  end tell
end run
"""

_AS_FETCH_UID_SCRIPT = _APPLESCRIPT_HELPERS + r"""
on run argv
  set accountHint to item 1 of argv
  set folderHint to item 2 of argv
  set targetUid to (item 3 of argv) as integer
  set maxChars to (item 4 of argv) as integer
  set fSep to character id 31

  set acct to my findTargetAccount(accountHint)
  set box to my findTargetMailbox(acct, folderHint)

  tell application "Mail"
    set foundMsgs to (every message of box whose id is targetUid)
    if (count of foundMsgs) is 0 then
      return ""
    end if
    set m to item 1 of foundMsgs
    set uidVal to (id of m as string)
    set msgIdVal to ""
    try
      set msgIdVal to (message id of m as string)
    end try
    set subjVal to ""
    try
      set subjVal to (subject of m as string)
    end try
    set senderVal to ""
    try
      set senderVal to (sender of m as string)
    end try
    set dateVal to ""
    try
      set dateVal to my formatDate(date received of m)
    end try
    set readVal to "0"
    try
      if (read status of m) then
        set readVal to "1"
      end if
    end try
    set bodyVal to ""
    try
      set rawBody to (content of m as string)
      if (length of rawBody) > maxChars then
        set bodyVal to (text 1 thru maxChars of rawBody)
      else
        set bodyVal to rawBody
      end if
    end try
    return uidVal & fSep & msgIdVal & fSep & subjVal & fSep & senderVal & fSep & dateVal & fSep & readVal & fSep & bodyVal
  end tell
end run
"""


def _run_applescript(script: str, args: list[str], timeout: int) -> str:
    if sys.platform != "darwin":
        raise RuntimeError("apple_mail 仅支持 macOS 系统")
    try:
        proc = subprocess.run(
            ["osascript", "-e", script, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"读取 macOS 邮件(Mail.app)超时（>{timeout}s），可能正在同步中") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"读取 macOS 邮件(Mail.app)失败: {err}")
    return proc.stdout.rstrip("\r\n")


def _clean_snippet(text: str, max_chars: int) -> str:
    cleaned = _INVISIBLE_CHARS_RE.sub("", text)
    cleaned = re.sub(r"\r\n?", "\n", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "..."
    return cleaned


def _parse_local_datetime(date_str: str) -> datetime:
    local_tz = datetime.now().astimezone().tzinfo
    if date_str:
        try:
            return datetime.strptime(date_str.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=local_tz)
        except ValueError:
            pass
    return datetime.now().astimezone()


class AppleMailProvider(MailProvider):
    """Read-only provider backed by macOS Mail.app (ideal for Microsoft 365 / Exchange)."""

    def _account_hint(self) -> str:
        return self.account.username or self.account.host or self.account.label

    def test_connection(self) -> str:
        folder = self.account.folders[0] if self.account.folders else "INBOX"
        raw = _run_applescript(
            _AS_TEST_SCRIPT,
            [self._account_hint(), folder],
            timeout=self.account.timeout_seconds,
        )
        parts = raw.split(_FIELD_SEP)
        acct_name = parts[0] if len(parts) > 0 else self._account_hint()
        box_name = parts[1] if len(parts) > 1 else folder
        total = parts[2] if len(parts) > 2 else "?"
        return f"连接成功 (Mail.app 账户: {acct_name}, {box_name} 共 {total} 封邮件)"

    def fetch_folder(
        self,
        folder: str,
        cursor: FolderCursor,
        cutoff_dt: datetime,
        max_emails: int,
        body_preview_chars: int,
        ignore_cursor: bool = False,
    ) -> FetchBatch:
        use_cursor = not ignore_cursor and cursor.last_uid > 0
        cutoff_str = "" if use_cursor else (cutoff_dt - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        max_scan = max(max_emails * 2, 30) if max_emails > 0 else 50
        raw = _run_applescript(
            _AS_FETCH_SCRIPT,
            [
                self._account_hint(),
                folder,
                str(max_scan),
                str(body_preview_chars),
                cutoff_str,
                str(max_emails),
            ],
            timeout=max(self.account.timeout_seconds, 45),
        )

        highest_uid = cursor.last_uid if use_cursor else 0
        messages: list[EmailMessage] = []

        if raw:
            for record in raw.split(_REC_SEP):
                fields = record.split(_FIELD_SEP)
                if len(fields) < 7:
                    continue
                uid_str, msg_id, subject, raw_sender, date_str, read_flag, raw_body = fields[:7]
                uid = int(uid_str) if uid_str.isdigit() else 0
                if uid > highest_uid:
                    highest_uid = uid

                dt = _parse_local_datetime(date_str)
                if use_cursor:
                    if uid <= cursor.last_uid:
                        continue
                else:
                    if dt < cutoff_dt - timedelta(minutes=1):
                        continue

                sender_name, sender_email = parseaddr(raw_sender)
                messages.append(
                    EmailMessage(
                        account_name=self.account.name,
                        account_label=self.account.label,
                        folder=folder,
                        uid=uid,
                        message_id=msg_id.strip(),
                        subject=subject.strip() or "(无主题)",
                        sender_name=sender_name.strip(),
                        sender_email=sender_email.lower().strip(),
                        received_at=dt,
                        snippet=_clean_snippet(raw_body, body_preview_chars),
                        is_unread=(read_flag.strip() != "1"),
                    )
                )

        messages.sort(key=lambda m: m.received_at, reverse=True)
        if max_emails > 0 and len(messages) > max_emails:
            messages = messages[:max_emails]

        return FetchBatch(
            messages=messages,
            uidvalidity="apple_mail",
            highest_uid=highest_uid,
        )

    def fetch_by_uid(
        self,
        folder: str,
        uid: int,
        max_chars: int = 8000,
    ) -> EmailMessage | None:
        raw = _run_applescript(
            _AS_FETCH_UID_SCRIPT,
            [self._account_hint(), folder, str(uid), str(max_chars)],
            timeout=self.account.timeout_seconds,
        )
        if not raw:
            return None
        fields = raw.split(_FIELD_SEP)
        if len(fields) < 7:
            return None
        uid_str, msg_id, subject, raw_sender, date_str, read_flag, raw_body = fields[:7]
        sender_name, sender_email = parseaddr(raw_sender)
        return EmailMessage(
            account_name=self.account.name,
            account_label=self.account.label,
            folder=folder,
            uid=int(uid_str) if uid_str.isdigit() else uid,
            message_id=msg_id.strip(),
            subject=subject.strip() or "(无主题)",
            sender_name=sender_name.strip(),
            sender_email=sender_email.lower().strip(),
            received_at=_parse_local_datetime(date_str),
            snippet=_clean_snippet(raw_body, max_chars),
            is_unread=(read_flag.strip() != "1"),
        )
