"""Search regex library (search_regexes.json next to the rules file) – kept by administrators (3.25).

    {"version": 1, "regexes": [
        {"id": "…", "name": "Ticket number", "pattern": "Ticket[ #]+(?P<ticket>\\d+)", "description": "…",
         "visibility": "all" | "users", "users": ["ben"], "created": "…", "updated": "…"}]}

A rule refers to a library regex by id (field search_regex_id): the pattern is taken from the library when the rules
are loaded, so a changed regex applies to all its rules. Who may pick a regex in a rule: all users, or only the chosen
users (administrators always). Only administrators can write their own regex directly into a rule.
A regex that is still used by a rule cannot be deleted.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import regexguard

FILE_NAME = "search_regexes.json"
NAME_MAX = 200
DESCRIPTION_MAX = 2000
PATTERN_MAX = 4096                     # like SEARCH_REGEX_MAX in rules.py
VISIBILITY = {"all": "all users", "users": "only chosen users"}
LOCK = threading.Lock()


def library_path(rules_file) -> Path:
    return Path(rules_file).parent / FILE_NAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(raw: dict) -> dict:
    vis = str(raw.get("visibility") or "all").strip().lower()
    vis = vis if vis in VISIBILITY else "all"
    users = raw.get("users") or []
    if isinstance(users, str):
        users = users.replace(";", ",").split(",")
    return {"id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "name": " ".join(str(raw.get("name") or "").split())[:NAME_MAX],
            # multi-line only for reading – line breaks are not part of the pattern (as in the rule form)
            "pattern": re.sub(r"[\r\n]+", "", str(raw.get("pattern") or "")).strip(),
            "description": str(raw.get("description") or "").replace("\r\n", "\n").strip()[:DESCRIPTION_MAX],
            "visibility": vis,
            "users": sorted({str(u).strip() for u in users if str(u).strip()}, key=str.lower) if vis == "users" else [],
            "created": raw.get("created") or None,
            "updated": raw.get("updated") or None}


def validate(r: dict, others: list[dict]) -> list[str]:
    problems = []
    if not r.get("name"):
        problems.append("the regex needs a name")
    elif any(o["id"] != r["id"] and o["name"].lower() == r["name"].lower() for o in others):
        problems.append(f"there is already a regex named “{r['name']}”")
    if not r.get("pattern"):
        problems.append("the pattern is empty")
    elif len(r["pattern"]) > PATTERN_MAX:
        problems.append(f"the pattern is too long ({len(r['pattern'])} characters, at most {PATTERN_MAX})")
    else:
        try:
            regexguard.check(r["pattern"])
        except re.error as exc:
            problems.append(f"invalid regex: {exc}")
    return problems


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    items = [normalize(r) for r in raw.get("regexes", []) if isinstance(r, dict)]
    return sorted(items, key=lambda r: r["name"].lower())


def save(path: Path, items: list[dict]) -> None:
    out = {"version": 1, "regexes": [normalize(r) for r in items]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".regexes-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def index(items: list[dict]) -> dict[str, dict]:
    return {r["id"]: r for r in items}


def usable_by(r: dict, username: str, admin: bool = False) -> bool:
    """May this user pick the regex in a rule?"""
    if admin or r.get("visibility") == "all":
        return True
    return username.lower() in {u.lower() for u in r.get("users", [])}


def upsert(path: Path, r: dict) -> dict:
    with LOCK:
        items = load(path)
        old = next((x for x in items if x["id"] == r["id"]), None)
        r = normalize({**r, "created": (old or {}).get("created") or _now(), "updated": _now()})
        items = [r if x["id"] == r["id"] else x for x in items] if old else items + [r]
        save(path, items)
        return r


def delete(path: Path, regex_id: str) -> dict | None:
    with LOCK:
        items = load(path)
        gone = next((x for x in items if x["id"] == regex_id), None)
        if gone:
            save(path, [x for x in items if x["id"] != regex_id])
        return gone
