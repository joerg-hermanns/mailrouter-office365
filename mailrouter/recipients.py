"""Mail recipients for reminders (reminder_recipients.json next to the rules file) – kept by administrators.

    {"version": 1, "recipients": [
        {"id": "…", "email": "anna@x.de", "name": "Anna Muster", "active": true,
         "visibility": "all" | "users", "users": ["ben"], "created": "…"}]}

Reminders refer to recipients by id, so a changed address or name applies to all reminders. Inactive recipients are
not offered in the reminder form and get no mails. Who may pick a recipient: all users, or only the chosen users
(administrators always).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .reminders import LOCK

FILE_NAME = "reminder_recipients.json"
NAME_MAX = 200
VISIBILITY = {"all": "all users", "users": "only chosen users"}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def recipients_path(config) -> Path:
    return Path(config.rules_file).parent / FILE_NAME


def normalize(raw: dict) -> dict:
    vis = str(raw.get("visibility") or "all").strip().lower()
    vis = vis if vis in VISIBILITY else "all"
    users = raw.get("users") or []
    if isinstance(users, str):
        users = users.replace(";", ",").split(",")
    return {"id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "email": str(raw.get("email") or "").strip(),
            "name": " ".join(str(raw.get("name") or "").split())[:NAME_MAX],
            "active": raw.get("active", True) in (True, "on", "1", 1, "true"),
            "visibility": vis,
            "users": sorted({str(u).strip() for u in users if str(u).strip()}, key=str.lower) if vis == "users" else [],
            "created": raw.get("created") or None}


def validate(r: dict, others: list[dict]) -> list[str]:
    problems = []
    if not _EMAIL.match(r.get("email") or ""):
        problems.append("please enter a valid e-mail address")
    elif any(o["id"] != r["id"] and o["email"].lower() == r["email"].lower() for o in others):
        problems.append(f"{r['email']} is already in the list")
    if not r.get("name"):
        problems.append("please enter a display name (it is inserted for {username})")
    return problems


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    items = [normalize(r) for r in raw.get("recipients", []) if isinstance(r, dict)]
    return sorted(items, key=lambda r: (r["name"].lower(), r["email"].lower()))


def save(path: Path, items: list[dict]) -> None:
    out = {"version": 1, "recipients": [normalize(r) for r in items]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".recipients-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def index(items: list[dict]) -> dict[str, dict]:
    return {r["id"]: r for r in items}


def usable_by(r: dict, username: str, admin: bool = False) -> bool:
    """May this user pick the recipient in a reminder? (inactive ones are never offered)"""
    if not r.get("active"):
        return False
    if admin or r.get("visibility") == "all":
        return True
    return username.lower() in {u.lower() for u in r.get("users", [])}


def upsert(path: Path, r: dict) -> dict:
    with LOCK:
        items = load(path)
        old = next((x for x in items if x["id"] == r["id"]), None)
        r = normalize({**r, "created": (old or {}).get("created")
                       or datetime.now(timezone.utc).isoformat(timespec="seconds")})
        items = [r if x["id"] == r["id"] else x for x in items] if old else items + [r]
        save(path, items)
        return r


def delete(path: Path, recipient_id: str) -> dict | None:
    with LOCK:
        items = load(path)
        gone = next((x for x in items if x["id"] == recipient_id), None)
        if gone:
            save(path, [x for x in items if x["id"] != recipient_id])
        return gone
