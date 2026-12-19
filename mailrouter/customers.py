"""Customer list for reminders (customers.json next to the rules file) – kept by administrators.

    {"version": 1, "customers": [{"id": "…", "name": "ACME Ltd", "note": "contract 4711",
                                  "last_name": "…", "first_name": "…", "position": "…", "phone": "…",
                                  "mobile": "…", "email": "…",
                                  "visibility": "all" | "users", "users": ["ben"], "created": "…"}]}

The contact fields (3.32.0) are placeholders in reminder texts: {customer_lastname}, {customer_firstname} … (see
reminders.CUSTOMER_PLACEHOLDERS) – filled from the customer of the list whose name the reminder has.

Who may pick a customer from the list: all users, or only the chosen users (administrators always).

A reminder stores the customer *name* as text (it can also be typed in freely), so deleting a customer from the list
never changes reminders. Renaming can optionally update the reminders that use the old name
(upsert() returns the old name, the web UI then calls reminders.rename_customer()). When a reminder mail is sent,
reminders.with_customer() looks the name up here with find().

Shares reminders.LOCK for writing, like the other reminder lists.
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

FILE_NAME = "customers.json"
NAME_MAX = 200
NOTE_MAX = 500
FIELD_MAX = 200
# contact person of the customer (3.32.0) – field: label
CONTACT_FIELDS = {"last_name": "Last name", "first_name": "First name", "position": "Position in the company",
                  "phone": "Phone", "mobile": "Mobile", "email": "E-mail address"}


def customers_path(config) -> Path:
    """customers.json next to the rules file of the configuration."""
    return Path(config.rules_file).parent / FILE_NAME


VISIBILITY = {"all": "all users", "users": "only chosen users"}


def normalize(raw: dict) -> dict:
    """A customer from the file or the form in its stored shape: whitespace collapsed, lengths cut, unknown visibility
    -> "all", "users" only kept for visibility "users" (also accepted as text separated by , or ;)."""
    vis = str(raw.get("visibility") or "all").strip().lower()
    vis = vis if vis in VISIBILITY else "all"
    users = raw.get("users") or []
    if isinstance(users, str):
        users = users.replace(";", ",").split(",")
    return {"id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "name": " ".join(str(raw.get("name") or "").split())[:NAME_MAX],
            "note": str(raw.get("note") or "").strip()[:NOTE_MAX],
            **{k: " ".join(str(raw.get(k) or "").split())[:FIELD_MAX] for k in CONTACT_FIELDS},
            "visibility": vis,
            "users": sorted({str(u).strip() for u in users if str(u).strip()}, key=str.lower) if vis == "users" else [],
            "created": raw.get("created") or None}


def usable_by(c: dict, username: str, admin: bool = False) -> bool:
    """May this user pick the customer from the list? (all users, or only the chosen ones; administrators always)"""
    if admin or c.get("visibility", "all") == "all":
        return True
    return username.lower() in {u.lower() for u in c.get("users", [])}


def validate(c: dict, others: list[dict]) -> list[str]:
    """Problems as messages for the form (empty = valid). Names must be unique (case-insensitive), because reminders
    refer to the customer by name."""
    problems = []
    if not c.get("name"):
        problems.append("the customer needs a name")
    elif any(o["id"] != c["id"] and o["name"].lower() == c["name"].lower() for o in others):
        problems.append(f"the customer “{c['name']}” already exists")
    if c.get("email") and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", c["email"]):
        problems.append(f"not a valid e-mail address: {c['email']}")
    return problems


def load(path: Path) -> list[dict]:
    """All customers, normalized and sorted by name; [] if the file does not exist."""
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    return sorted((normalize(c) for c in raw.get("customers", []) if isinstance(c, dict)), key=lambda c: c["name"].lower())


def save(path: Path, customers: list[dict]) -> None:
    """Write the file atomically (temp file + os.replace). Not locked itself – upsert() / delete() hold LOCK."""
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


def find(path: Path, name: str | None) -> dict | None:
    """The customer of the list with this name (case does not matter) – None for free-typed names."""
    key = " ".join(str(name or "").split()).lower()
    if not key:
        return None
    return next((c for c in load(path) if c["name"].lower() == key), None)


def delete(path: Path, customer_id: str) -> dict | None:
    """Remove a customer; returns it (None if unknown). Reminders keep the name as free text."""
    with LOCK:
        items = load(path)
        gone = next((x for x in items if x["id"] == customer_id), None)
        if gone:
            save(path, [x for x in items if x["id"] != customer_id])
        return gone
