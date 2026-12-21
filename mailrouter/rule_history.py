"""Change history of the rules: who created, changed or deleted which rule when – with the full rule as it was,
so any earlier version (also of a deleted rule) can be restored.

Stored as JSON lines next to the rules file (`rule_history.jsonl`), newest last; the oldest entries are dropped
above MAX_ENTRIES. One line per created / changed / deleted rule:

    {"hid": "…", "ts": "2026-…Z", "user": "anna", "source": "web UI", "note": "…", "action": "changed",
     "rule_id": "…", "name": "…", "mailbox": "…", "changed": ["keywords", …], "before": {rule}, "after": {rule}}

"before" is null for "created", "after" is null for "deleted". The web UI calls record_diff() whenever it saves the
rules (rules.py also does once for a format upgrade) and shows / restores entries via load() and find().
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

FILE_NAME = "rule_history.jsonl"
MAX_ENTRIES = 5000
LOCK = threading.RLock()

# fields that are not worth a history entry on their own
IGNORED = {"_split"}
# rule field -> label in the history view; the order here is also the order of the changed fields in an entry
LABELS = {
    "active": "active", "priority": "priority", "name": "name", "note": "note", "senders": "senders", "keywords": "keywords",
    "search_in": "search in", "keyword_logic": "keyword logic", "inbox_tab": "inbox tab", "actions": "actions",
    "recipients": "recipients", "subject": "subject", "message": "message", "teams_webhook": "Teams channel",
    "send_mail_recipients": "send_mail recipients", "send_mail_subject": "send_mail subject",
    "send_mail_message": "send_mail message", "forward_recipients": "forward recipients",
    "forward_message": "forward message", "reply_message": "reply message", "teams_subject": "teams title",
    "teams_message": "teams message", "webhook_message": "webhook message", "executor_message": "executor message",
    "webhook_url": "webhook", "target_folder": "target folder", "error_folder": "error folder", "extra": "extra JSON",
    "mailbox": "mailbox", "delete_mode": "delete mode", "newsletter_only": "newsletters only",
    "mark_read": "mark as read", "mode": "simple/detailed", "condition": "sub-rules", "attachment": "attachments",
    "attachment_names": "attachment names", "days": "weekdays", "time_from": "time from", "time_to": "time to",
    "categories": "categories", "flag": "flag", "flag_days": "flag due", "importance": "importance",
    "search_regex": "search regex", "search_regex_id": "search regex (library)", "search_regex_in": "search regex in", "limits": "limits", "executor": "executor", "executor_command": "executor command",
    "executor_ignore_errors": "ignore executor errors",
    "messagerouter_recipients": "Message Router recipients", "messagerouter_subject": "Message Router title",
    "messagerouter_message": "Message Router text", "messagerouter_severity": "Message Router severity",
    "messagerouter_timeout": "Message Router display time", "watch": "watch",
}


def history_path(rules_file: Path) -> Path:
    """rule_history.jsonl next to the rules file."""
    return Path(rules_file).parent / FILE_NAME


def changed_fields(before: dict | None, after: dict | None) -> list[str]:
    """Fields that differ between two versions of a rule (without id and IGNORED), in LABELS order – unknown fields
    last. [] if one side is missing (created / deleted)."""
    if not before or not after:
        return []
    keys = (set(before) | set(after)) - IGNORED - {"id"}
    return sorted((k for k in keys if before.get(k) != after.get(k)), key=lambda k: list(LABELS).index(k)
                  if k in LABELS else 999)


def _clean(e: dict | None) -> dict | None:
    return {k: v for k, v in e.items() if k not in IGNORED} if e else None


def record_diff(path: Path, before: list[dict], after: list[dict], user: str, source: str = "web UI",
                note: str = "") -> int:
    """Compare two rule lists (by id) and write one history entry per created / changed / deleted rule.
    Rules without a change get no entry. Returns the number of entries written."""
    old = {e["id"]: e for e in before}
    new = {e["id"]: e for e in after}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    items = []
    for rid, e in new.items():
        prev = old.get(rid)
        if prev is None:
            items.append(("created", None, e))
        elif changed_fields(prev, e):
            items.append(("changed", prev, e))
    for rid, prev in old.items():
        if rid not in new:
            items.append(("deleted", prev, None))
    lines = []
    for action, prev, cur in items:
        ref = cur or prev
        lines.append({"hid": uuid.uuid4().hex[:12], "ts": now, "user": user, "source": source, "note": note,
                      "action": action, "rule_id": ref["id"], "name": ref.get("name", ""),
                      "mailbox": ref.get("mailbox", ""), "changed": changed_fields(prev, cur),
                      "before": _clean(prev), "after": _clean(cur)})
    if lines:
        append(path, lines)
    return len(lines)


def append(path: Path, entries: list[dict]) -> None:
    """Append entries as JSON lines, then trim the file to MAX_ENTRIES."""
    with LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        _trim(path)


def _trim(path: Path) -> None:
    """Keep only the newest MAX_ENTRIES lines – rewritten atomically (temp file + os.replace). Called under LOCK."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) <= MAX_ENTRIES:
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".history-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines[-MAX_ENTRIES:]) + "\n")
    os.replace(tmp, path)


def load(path: Path, rule_id: str | None = None, limit: int | None = None) -> list[dict]:
    """History entries, newest first – only those of rule_id if given, at most limit. Broken lines are skipped."""
    if not path.exists():
        return []
    out = []
    with LOCK:
        text = path.read_text(encoding="utf-8")
    for line in reversed(text.splitlines()):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if rule_id and e.get("rule_id") != rule_id:
            continue
        out.append(e)
        if limit and len(out) >= limit:
            break
    return out


def find(path: Path, hid: str) -> dict | None:
    """One history entry by its id "hid" (for "restore this version")."""
    return next((e for e in load(path) if e.get("hid") == hid), None)
