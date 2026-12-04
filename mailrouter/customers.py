"""Customer list for reminders (customers.json next to the rules file) – kept by administrators.

    {"version": 1, "customers": [{"id": "…", "name": "ACME Ltd", "note": "contract 4711",
                                  "visibility": "all" | "users", "users": ["ben"], "created": "…"}]}

Who may pick a customer from the list: all users, or only the chosen users (administrators always).

A reminder stores the customer *name* as text (it can also be typed in freely), so deleting a customer from the list
never changes reminders. Renaming can optionally update the reminders that use the old name.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .reminders import LOCK

FILE_NAME = "customers.json"
NAME_MAX = 200
NOTE_MAX = 500


def customers_path(config) -> Path:
    return Path(config.rules_file).parent / FILE_NAME


VISIBILITY = {"all": "all users", "users": "only chosen users"}


def normalize(raw: dict) -> dict:
    vis = str(raw.get("visibility") or "all").strip().lower()
    vis = vis if vis in VISIBILITY else "all"
    users = raw.get("users") or []
    if isinstance(users, str):
        users = users.replace(";", ",").split(",")
    return {"id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "name": " ".join(str(raw.get("name") or "").split())[:NAME_MAX],
            "note": str(raw.get("note") or "").strip()[:NOTE_MAX],
            "visibility": vis,
            "users": sorted({str(u).strip() for u in users if str(u).strip()}, key=str.lower) if vis == "users" else [],
            "created": raw.get("created") or None}


def usable_by(c: dict, username: str, admin: bool = False) -> bool:
    """May this user pick the customer from the list? (all users, or only the chosen ones; administrators always)"""
    if admin or c.get("visibility", "all") == "all":
        return True
    return username.lower() in {u.lower() for u in c.get("users", [])}


def validate(c: dict, others: list[dict]) -> list[str]:
    problems = []
    if not c.get("name"):
        problems.append("the customer needs a name")
    elif any(o["id"] != c["id"] and o["name"].lower() == c["name"].lower() for o in others):
        problems.append(f"the customer “{c['name']}” already exists")
    return problems


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    return sorted((normalize(c) for c in raw.get("customers", []) if isinstance(c, dict)), key=lambda c: c["name"].lower())


def save(path: Path, customers: list[dict]) -> None:
    out = {"version": 1, "customers": [normalize(c) for c in customers]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".customers-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def upsert(path: Path, c: dict) -> tuple[dict, str | None]:
    """Create or change a customer. Returns (customer, previous name if it was renamed)."""
    with LOCK:
        items = load(path)
        old = next((x for x in items if x["id"] == c["id"]), None)
        c = normalize({**c, "created": (old or {}).get("created") or datetime.now(timezone.utc).isoformat(timespec="seconds")})
        items = [c if x["id"] == c["id"] else x for x in items] if old else items + [c]
        save(path, items)
        return c, (old["name"] if old and old["name"] != c["name"] else None)


def delete(path: Path, customer_id: str) -> dict | None:
    with LOCK:
        items = load(path)
        gone = next((x for x in items if x["id"] == customer_id), None)
        if gone:
            save(path, [x for x in items if x["id"] != customer_id])
        return gone
