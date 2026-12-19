"""Web UI users: administrators, power users and read-only users with assigned mailboxes (users.json).

The login from the environment (MAILROUTER_WEB_USER / MAILROUTER_WEB_PASSWORD) always exists as the built-in
administrator, so nobody can lock themselves out. All other logins are created in the web UI and stored here.

Two kinds of users: local ones (salted werkzeug password hash) and Microsoft accounts (sso=True, signed
in via Entra ID, see sso.py – no password, identified by their object ID "oid"). The web package decides what a
role may do; this module only stores users and checks passwords. The file is written atomically with mode 600.
User names are compared case-insensitively everywhere.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

ADMIN, POWERUSER, READONLY = "admin", "poweruser", "readonly"
ROLES = {
    ADMIN: "Administrator",
    POWERUSER: "Power user",
    READONLY: "Read-only",
}
ROLE_HINTS = {
    ADMIN: "everything: all mailboxes, settings, users, clean-up, runs",
    POWERUSER: "create and change rules for the assigned mailboxes",
    READONLY: "only view rules, processed mails and logs of the assigned mailboxes",
}
THEMES = {"auto": "Automatic (like the system)", "light": "Light", "dark": "Dark"}
FILE_NAME = "users.json"
PASSWORD_MIN = 8
_USERNAME = re.compile(r"^[A-Za-z0-9._@-]{2,64}$")


_DUMMY: list[str] = []


def _dummy_hash() -> str:
    """A password hash of a random password – compared for unknown users so they take as long as known ones."""
    if not _DUMMY:
        _DUMMY.append(generate_password_hash(os.urandom(16).hex()))
    return _DUMMY[0]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_username(name: str) -> str | None:
    """Error text for an invalid user name, None if it is fine."""
    if not _USERNAME.match(name or ""):
        return "user name: 2–64 characters, letters, digits and . _ @ - only"
    return None


def validate_password(pw: str) -> str | None:
    """Error text for a too short password, None if it is fine."""
    if len(pw or "") < PASSWORD_MIN:
        return f"password: at least {PASSWORD_MIN} characters"
    return None


class UserStore:
    """users.json: {"users": [{username, password_hash, role, mailboxes, active, created, theme,
    sso, oid, name, entra_admin, last_login}], "builtin": {"theme": …}}.

    Changes are read-modify-write under a lock (one process); load() always reads the file fresh, so edits by
    another thread or by hand are seen at once."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> list[dict]:
        """All users, normalized (unknown role -> read-only, mailboxes lower case). Raises on broken JSON."""
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        users = []
        for u in data.get("users", []):
            users.append({
                "username": str(u.get("username", "")),
                "password_hash": str(u.get("password_hash", "")),
                "role": u.get("role") if u.get("role") in ROLES else READONLY,
                "mailboxes": sorted({str(m).strip().lower() for m in u.get("mailboxes") or [] if str(m).strip()}),
                "active": bool(u.get("active", True)),
                "created": u.get("created"),
                # single sign-on (Entra ID): object ID, display name, admin via Entra group, last login
                "sso": bool(u.get("sso", False)),
                "oid": (u.get("oid") or None),
                "name": u.get("name") or "",
                "entra_admin": bool(u.get("entra_admin", False)),
                "last_login": u.get("last_login"),
                "theme": u.get("theme") if u.get("theme") in THEMES else "auto",
            })
        return users

    def _raw(self) -> dict:
        """The file as it is ({} if missing or broken) – for the "builtin" part."""
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except ValueError:
            return {}

    def builtin_theme(self) -> str:
        """Appearance of the built-in administrator (it has no entry in the user list)."""
        t = (self._raw().get("builtin") or {}).get("theme")
        return t if t in THEMES else "auto"

    def set_theme(self, username: str | None, theme: str) -> None:
        """username=None: the built-in administrator."""
        if theme not in THEMES:
            raise ValueError(f"unknown appearance {theme!r}")
        with self._lock:
            users = self.load()
            if username is None:
                self._save(users, builtin={"theme": theme})
                return
            u = next((x for x in users if x["username"].lower() == username.lower()), None)
            if u is None:
                raise KeyError(username)
            u["theme"] = theme
            self._save(users)

    def display_name(self, username: str | None) -> str:
        """Display name for {username}: for Microsoft accounts the name from Entra ID (Office 365, refreshed at every
        login), otherwise – and for the built-in administrator – the user name."""
        if not username:
            return ""
        u = self.get(username)
        return (u.get("name") or u["username"]) if u else username

    @staticmethod
    def effective_role(u: dict) -> str:
        """Members of the Entra admin group are administrators, whatever role is set here."""
        return ADMIN if u.get("sso") and u.get("entra_admin") else u["role"]

    def get_by_oid(self, oid: str) -> dict | None:
        """The Microsoft account with this Entra object ID, or None."""
        oid = (oid or "").lower()
        return next((u for u in self.load() if oid and (u["oid"] or "").lower() == oid), None) if oid else None

    def sso_login(self, oid: str, username: str, name: str, entra_admin: bool) -> tuple[dict, bool]:
        """Find the SSO user (by object ID, else by user name, e.g. created in advance) or create it as read-only
        without mailboxes. Returns (user, created). The caller checks 'active'."""
        with self._lock:
            users = self.load()
            u = next((x for x in users if x["oid"] and x["oid"].lower() == oid.lower()), None) \
                or next((x for x in users if not x["oid"] and x["username"].lower() == username.lower()), None)
            created = u is None
            if created:
                u = {"username": username, "password_hash": "", "role": READONLY, "mailboxes": [], "active": True,
                     "created": _now()}
                users.append(u)
            elif u["username"].lower() != username.lower() and \
                    any(x is not u and x["username"].lower() == username.lower() for x in users):
                raise ValueError(f"user name {username} is already used by another user")
            u.update(username=username, sso=True, oid=oid.lower(), name=name, entra_admin=entra_admin,
                     password_hash="", last_login=_now())
            self._save(users)
            return u, created

    def _save(self, users: list[dict], builtin: dict | None = None) -> None:
        """Write all users (temp file + os.replace, mode 600 – it holds password hashes). Call with the lock held."""
        out = {"users": users}
        builtin = builtin if builtin is not None else self._raw().get("builtin")
        if builtin:
            out["builtin"] = builtin
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    def get(self, username: str) -> dict | None:
        """The user with this name (case-insensitive), or None."""
        name = (username or "").lower()
        return next((u for u in self.load() if u["username"].lower() == name), None)

    def check(self, username: str, password: str) -> dict | None:
        """Password login: the user if name and password are right and the user is active and local, else None."""
        u = self.get(username)
        if u and u["active"] and not u["sso"] and u["password_hash"]:
            return u if check_password_hash(u["password_hash"], password) else None
        check_password_hash(_dummy_hash(), password)    # same time as a known user – names cannot be guessed
        return None

    def upsert(self, username: str, role: str, mailboxes: list[str], active: bool,
               password: str | None = None, original: str | None = None, sso: bool = False,
               theme: str | None = None) -> dict:
        """Create (original=None) or update a user. A new local user needs a password, an SSO user none."""
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        with self._lock:
            users = self.load()
            key = (original or username).lower()
            existing = next((u for u in users if u["username"].lower() == key), None)
            if original is None and existing:
                raise ValueError(f"user {username} already exists")
            if original is not None and existing is None:
                raise KeyError(original)
            clash = next((u for u in users if u["username"].lower() == username.lower() and u is not existing), None)
            if clash:
                raise ValueError(f"user {username} already exists")
            u = existing or {"created": _now(), "password_hash": "", "sso": sso, "oid": None}
            if existing and existing.get("oid") and existing["username"].lower() != username.lower():
                raise ValueError("the user name of a Microsoft account comes from Entra ID and cannot be changed")
            u.update(username=username, role=role, active=active,
                     mailboxes=sorted({m.strip().lower() for m in mailboxes if m.strip()}))
            if theme in THEMES:
                u["theme"] = theme
            u.setdefault("theme", "auto")
            if u.get("sso"):
                u["password_hash"] = ""
            else:
                if password:
                    u["password_hash"] = generate_password_hash(password)
                if not u["password_hash"]:
                    raise ValueError("a password is required for a new user")
            if existing is None:
                users.append(u)
            self._save(users)
            return u

    def set_password(self, username: str, password: str) -> None:
        """Set a new password (the caller validates it). KeyError for an unknown user."""
        with self._lock:
            users = self.load()
            u = next((x for x in users if x["username"].lower() == username.lower()), None)
            if u is None:
                raise KeyError(username)
            u["password_hash"] = generate_password_hash(password)
            self._save(users)

    def delete(self, username: str) -> bool:
        """Remove a user; False if there was none with that name."""
        with self._lock:
            users = self.load()
            rest = [u for u in users if u["username"].lower() != username.lower()]
            if len(rest) == len(users):
                return False
            self._save(rest)
            return True
