"""Text templates for reminders (reminder_templates.json next to the rules file).

    {"version": 1, "templates": [
        {"id": "…", "name": "Certificate", "subject": "…", "body": "…", "format": "markdown", "owner": "anna",
         "visibility": "private" | "users" | "all", "users": ["ben"], "created": "…", "updated": "…"}]}

Who sees a template (and may use it in a reminder): the owner, administrators, and – depending on the visibility –
everybody or the chosen users. Only the owner and administrators may change or delete it.

Every reminder is based on exactly one template: subject, text and format are taken from it when a mail is sent, so a
changed template changes all its reminders. A template that is still used by a reminder cannot be deleted (checked
by the web UI before it calls delete()). An empty subject means the built-in one "<name> [Noch N Tage]"; format is a
key of reminders.FORMATS ("text" or "markdown"). Placeholders: see reminders.PLACEHOLDERS.

Shares reminders.LOCK, so templates and reminders are never written at the same time.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .reminders import FORMATS, LOCK, SUBJECT_MAX

FILE_NAME = "reminder_templates.json"
NAME_MAX = 200
VISIBILITY = {
    "private": "only me",
    "users": "me and chosen users",
    "all": "all users",
}


def templates_path(config) -> Path:
    """reminder_templates.json next to the rules file of the configuration."""
    return Path(config.rules_file).parent / FILE_NAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_template(owner: str = "") -> dict:
    """A new, empty template (Markdown, private to its owner) – also the complete list of stored fields."""
    return {"id": uuid.uuid4().hex[:12], "name": "", "subject": "", "body": "", "format": "markdown", "owner": owner,
            "visibility": "private", "users": [], "created": None, "updated": None}


def normalize(raw: dict) -> dict:
    """A template from the file or the form in its stored shape (types, lengths, known visibility; "users" only
    kept for visibility "users"). An unknown format is kept – validate() reports it."""
    t = new_template()
    t["id"] = str(raw.get("id") or t["id"])
    t["name"] = str(raw.get("name") or "").strip()[:NAME_MAX]
    t["subject"] = " ".join(str(raw.get("subject") or "").split())[:SUBJECT_MAX]   # empty = default subject
    t["body"] = str(raw.get("body") or "").replace("\r\n", "\n")
    t["format"] = str(raw.get("format") or "text").strip().lower()
    t["owner"] = str(raw.get("owner") or "").strip()
    vis = str(raw.get("visibility") or "private").strip().lower()
    t["visibility"] = vis if vis in VISIBILITY else "private"
    users = raw.get("users") or []
    if isinstance(users, str):
        users = users.replace(";", ",").split(",")
    t["users"] = sorted({str(u).strip() for u in users if str(u).strip()}, key=str.lower) \
        if t["visibility"] == "users" else []
    t["created"] = raw.get("created") or None
    t["updated"] = raw.get("updated") or None
    return t


def validate(t: dict) -> list[str]:
    """Problems of a template as messages for the form (empty list = valid)."""
    problems = []
    if not t.get("name"):
        problems.append("the template needs a name")
    if not str(t.get("body") or "").strip():
        problems.append("the text is empty")
    if t.get("format") not in FORMATS:
        problems.append(f"unknown text format {t.get('format')!r}")
    if t.get("visibility") == "users" and not t.get("users"):
        problems.append("choose at least one user – or make the template private or available to all users")
    return problems


def load(path: Path) -> list[dict]:
    """All templates of the file (normalized, file order); [] if it does not exist."""
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    return [normalize(t) for t in raw.get("templates", []) if isinstance(t, dict)]


def save(path: Path, templates: list[dict]) -> None:
    """Write the file atomically (temp file + os.replace). Not locked itself – upsert() / delete() hold LOCK."""
    out = {"version": 1, "templates": [normalize(t) for t in templates]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".templates-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


# ------------------------------------------------------------------ permissions
# (user names are compared case-insensitively)
def is_owner(t: dict, username: str) -> bool:
    return bool(username) and t.get("owner", "").lower() == username.lower()


def visible_to(t: dict, username: str, admin: bool = False) -> bool:
    """May this user see the template and use it in a reminder?"""
    if admin or is_owner(t, username):
        return True
    if t.get("visibility") == "all":
        return True
    return t.get("visibility") == "users" and username.lower() in {u.lower() for u in t.get("users", [])}


def editable_by(t: dict, username: str, admin: bool = False) -> bool:
    """May this user change or delete the template? (owner and administrators only)"""
    return admin or is_owner(t, username)


def upsert(path: Path, t: dict) -> dict:
    """Create or replace a template (by id) – keeps 'created', sets 'updated'."""
    with LOCK:
        items = load(path)
        old = next((x for x in items if x["id"] == t["id"]), None)
        t = normalize({**t, "created": (old or {}).get("created") or _now(), "updated": _now()})
        items = [t if x["id"] == t["id"] else x for x in items] if old else items + [t]
        save(path, items)
        return t


def delete(path: Path, template_id: str) -> bool:
    """Remove a template; False if there was none with this id. Does not check whether reminders still use it."""
    with LOCK:
        items = load(path)
        rest = [x for x in items if x["id"] != template_id]
        if len(rest) == len(items):
            return False
        save(path, rest)
        return True


def sort_key(t: dict):
    return t.get("name", "").lower()


STANDARD_NAME = "Standard"


def create_standard(path: Path, owner: str, subject: str, body: str, fmt: str) -> dict:
    """The template "Standard" (available to all users) – created once when reminders switched to templates (3.0),
    from the former default text of the settings or the built-in one."""
    name, n = STANDARD_NAME, 2
    names = {t["name"].lower() for t in load(path)}
    while name.lower() in names:
        name, n = f"{STANDARD_NAME} {n}", n + 1
    return upsert(path, {**new_template(owner), "name": name, "subject": subject, "body": body,
                         "format": fmt if fmt in FORMATS else "text", "visibility": "all"})
