"""E-mail notifications to administrators: every login (successful or failed) and errors.

Events are collected for a short time and sent as one mail, so a password-guessing attack or a mailbox that
fails in every run does not flood the inbox:
  - logins: one mail per LOGIN_WINDOW seconds at most,
  - errors: one mail per ERROR_WINDOW seconds at most; the same error is reported at most once per
    ERROR_REPEAT seconds (repeats are counted and mentioned).
Errors are taken from the log (level ERROR and above), so every error MailRouter logs is covered.
Mails are sent via Microsoft Graph from the configured sender mailbox.

Wiring: the web package creates one Notifier, passes Settings.from_config of the current Config as `settings` and
a Graph send function as `send` and calls login() from the login routes; __main__ adds log_handler() to the
root logger. A background thread (flush every 5 s) sends the collected events. Nothing here keeps state on disk:
collected events are lost on a hard crash, stop() sends them on a normal shutdown.
"""
from __future__ import annotations

import logging
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from .branding import app_name

log = logging.getLogger(__name__)

LOGIN_WINDOW = 30
ERROR_WINDOW = 120
ERROR_REPEAT = 3600
MAX_ITEMS = 200            # per mail; the rest is only counted


@dataclass
class Settings:
    """The notification part of the Config (Settings page → E-mail notifications), incl. the daily status mail."""
    sender: str | None = None
    login_enabled: bool = False
    login_to: list[str] = field(default_factory=list)
    error_enabled: bool = False
    error_to: list[str] = field(default_factory=list)
    status_enabled: bool = False
    status_to: list[str] = field(default_factory=list)
    status_time: str = "07:00"

    @classmethod
    def from_config(cls, c) -> "Settings":
        """From a Config; without an explicit sender the first mailbox sends. None (config invalid) = all off."""
        if c is None:
            return cls()
        return cls(sender=c.notify_sender or (c.mailbox if c.mailboxes else None),
                   login_enabled=c.login_notify_enabled, login_to=list(c.login_notify_to),
                   error_enabled=c.error_notify_enabled, error_to=list(c.error_notify_to),
                   status_enabled=c.status_notify_enabled, status_to=list(c.status_notify_to),
                   status_time=c.status_notify_time)


@dataclass
class _Bucket:
    """Events waiting for the next mail of one kind; `first` = clock time of the oldest."""
    items: list = field(default_factory=list)
    first: float | None = None
    dropped: int = 0


def instance_name() -> str:
    """Readable name of this MailRouter for mails: MAILROUTER_INSTANCE_NAME, else the host of MAILROUTER_BASE_URL
    (e.g. mailrouter.company.com), else the host name (in Docker only the container ID)."""
    name = (os.environ.get("MAILROUTER_INSTANCE_NAME") or "").strip()
    if name:
        return name
    base = (os.environ.get("MAILROUTER_BASE_URL") or "").strip()
    if base:
        host = urlsplit(base if "://" in base else "https://" + base).netloc
        if host:
            return host
    return socket.gethostname()


def base_url() -> str | None:
    """MAILROUTER_BASE_URL without the trailing slash – for links in mails; None if not set."""
    return (os.environ.get("MAILROUTER_BASE_URL") or "").strip().rstrip("/") or None


def _tz() -> ZoneInfo:
    """Time zone for times in mails: the container's TZ, Europe/Berlin by default, UTC if TZ is invalid."""
    try:
        return ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
    except Exception:
        return ZoneInfo("UTC")


def _now_text() -> str:
    return datetime.now(timezone.utc).astimezone(_tz()).strftime("%Y-%m-%d %H:%M:%S")


def _error_key(logger: str, message: str) -> str:
    """Same error with other numbers/IDs (mail IDs, counts) = same key."""
    first = message.splitlines()[0] if message else ""
    first = re.sub(r"[A-Za-z0-9_\-=]{24,}", "…", first)       # Graph IDs, tokens
    return logger + "|" + re.sub(r"\d+", "#", first)[:300]


class Notifier:
    """settings(): current Settings; send(sender, to, subject, body) sends one mail (raises on failure)."""

    def __init__(self, settings: Callable[[], Settings], send: Callable[[str, list, str, str], None] | None,
                 background: bool = True, clock: Callable[[], float] = time.monotonic):
        self.settings, self.send, self.clock = settings, send, clock
        self.background = background
        self._lock = threading.Lock()
        self._login, self._errors = _Bucket(), _Bucket()
        self._error_sent: dict[str, float] = {}       # key -> last time reported
        self._error_repeats: dict[str, int] = {}      # key -> suppressed repeats since then
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.host = instance_name()

    # ------------------------------------------------------------ events
    def login(self, ok: bool, username: str, ip: str, method: str, detail: str = "") -> None:
        """Collect one login attempt (method: password / SSO …) if login notifications are on."""
        s = self.settings()
        if not (s.login_enabled and s.login_to):
            return
        self._add(self._login, {"time": _now_text(), "ok": ok, "user": username or "(empty)", "ip": ip,
                                "method": method, "detail": detail})

    def error(self, logger: str, level: str, message: str) -> None:
        """Collect one logged error; repeats of the same error (see _error_key) are only counted."""
        s = self.settings()
        if not (s.error_enabled and s.error_to):
            return
        key = _error_key(logger, message)
        now = self.clock()
        with self._lock:
            last = self._error_sent.get(key)
            if last is not None and now - last < ERROR_REPEAT:
                self._error_repeats[key] = self._error_repeats.get(key, 0) + 1
                return
            if any(i["key"] == key for i in self._errors.items):          # already waiting in this mail
                self._error_repeats[key] = self._error_repeats.get(key, 0) + 1
                return
        self._add(self._errors, {"time": _now_text(), "level": level, "logger": logger, "message": message,
                                 "key": key})

    def _add(self, bucket: _Bucket, item: dict) -> None:
        with self._lock:
            if bucket.first is None:
                bucket.first = self.clock()
            if len(bucket.items) < MAX_ITEMS:
                bucket.items.append(item)
            else:
                bucket.dropped += 1
        self._ensure_thread()

    # ------------------------------------------------------------ sending
    def flush(self, force: bool = False) -> None:
        """Send every bucket whose window is over (force: all at once). Sending happens outside the lock."""
        now = self.clock()
        with self._lock:                                   # forget errors not seen for a long time
            for k in [k for k, t in self._error_sent.items() if now - t > 2 * ERROR_REPEAT]:
                self._error_sent.pop(k, None)
                self._error_repeats.pop(k, None)
        for bucket, window, build in ((self._login, LOGIN_WINDOW, self._login_mail),
                                      (self._errors, ERROR_WINDOW, self._error_mail)):
            with self._lock:
                if bucket.first is None or (not force and now - bucket.first < window):
                    continue
                items, dropped = bucket.items, bucket.dropped
                bucket.items, bucket.first, bucket.dropped = [], None, 0
                repeats = {}
                if bucket is self._errors:
                    for i in items:
                        self._error_sent[i["key"]] = now
                        repeats[i["key"]] = self._error_repeats.pop(i["key"], 0)
            if items:
                to, subject, body = build(items, dropped, repeats)
                self._deliver(to, subject, body)

    def _deliver(self, to: list[str], subject: str, body: str) -> None:
        s = self.settings()
        if not to or not s.sender or self.send is None:
            log.warning("Notification not sent (%s): no sender mailbox / background service", subject)
            return
        try:
            self.send(s.sender, to, subject, body)
            log.info("Notification sent to %s: %s", ", ".join(to), subject)
        except Exception as exc:           # WARNING only – an ERROR here would trigger the next error mail
            log.warning("Notification could not be sent to %s: %s", ", ".join(to), exc)

    def _login_mail(self, items: list[dict], dropped: int, _repeats) -> tuple[list[str], str, str]:
        failed = sum(not i["ok"] for i in items)
        if len(items) == 1:
            i = items[0]
            subject = f"{app_name()}: {'login' if i['ok'] else 'FAILED login'} {i['user']} from {i['ip']}"
        else:
            subject = f"{app_name()}: {len(items) + dropped} logins ({failed + dropped} failed)" if failed or dropped \
                else f"{app_name()}: {len(items)} logins"
        lines = [f"Logins to {app_name()} ({self.host}):", ""]
        for i in items:
            lines.append(f"{i['time']}  {'OK    ' if i['ok'] else 'FAILED'}  {i['user']}  from {i['ip']}  "
                         f"({i['method']}){'  – ' + i['detail'] if i['detail'] else ''}")
        if dropped:
            lines.append(f"… and {dropped} more attempts (not listed).")
        if base_url():
            lines += ["", f"{app_name()}: {base_url()}"]
        lines += ["", f"You get this mail because login notifications are switched on in {app_name()} → Settings."]
        return self.settings().login_to, subject, "\n".join(lines)

    def _error_mail(self, items: list[dict], dropped: int, repeats: dict) -> tuple[list[str], str, str]:
        n = len(items) + dropped
        first = items[0]["message"].splitlines()[0] if items else ""
        subject = f"{app_name()}: error – {first[:120]}" if n == 1 else f"{app_name()}: {n} errors"
        lines = [f"Errors in {app_name()} ({self.host}):", ""]
        for i in items:
            lines.append(f"{i['time']}  {i['level']}  {i['logger']}")
            lines += ["    " + ln for ln in i["message"].splitlines()[:40]]
            if repeats.get(i["key"]):
                lines.append(f"    (occurred {repeats[i['key']]} more times)")
            lines.append("")
        if dropped:
            lines.append(f"… and {dropped} more errors – see the log.")
        logs = f"{base_url()}/logs" if base_url() else f"the Logs page in {app_name()}"
        lines += [f"The same error is reported at most once per {ERROR_REPEAT // 60} minutes. Details: {logs}",
                  f"You get this mail because error notifications are switched on in {app_name()} → Settings."]
        return self.settings().error_to, subject, "\n".join(lines)

    def send_test(self, which: str) -> str:
        """Send a test mail right away (raises on failure). Returns the recipients."""
        s = self.settings()
        to = s.login_to if which == "login" else s.error_to
        if not to:
            raise ValueError("no recipient entered")
        if not s.sender or self.send is None:
            raise ValueError("no sender mailbox / background service not running")
        kind = "login" if which == "login" else "error"
        self.send(s.sender, to, f"{app_name()}: test – {kind} notification",
                  f"This is a test of the {kind} notification of {app_name()} ({self.host}, {_now_text()}).\n"
                  "If you can read this, the notification works.")
        return ", ".join(to)

    # ------------------------------------------------------------ thread
    def _loop(self) -> None:
        while not self._stop.wait(5):
            try:
                self.flush()
            except Exception as exc:
                log.warning("Notification flush failed: %s", exc)

    def _ensure_thread(self) -> None:
        if self.background and self._thread is None:
            with self._lock:
                if self._thread is None:
                    self._thread = threading.Thread(target=self._loop, name="notify", daemon=True)
                    self._thread.start()

    def stop(self) -> None:
        """Send what is waiting (e.g. on shutdown)."""
        self._stop.set()
        self.flush(force=True)

    def log_handler(self) -> logging.Handler:
        """A logging handler that feeds ERROR/CRITICAL records into error()."""
        return _ErrorHandler(self)


class _ErrorHandler(logging.Handler):
    """Passes every ERROR/CRITICAL log record to the notifier (except its own)."""

    def __init__(self, notifier: Notifier):
        super().__init__(level=logging.ERROR)
        self.notifier = notifier

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(__name__):      # own records: a failing error mail must not report itself
            return
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)
            self.notifier.error(record.name, record.levelname, msg)
        except Exception:                         # a logging handler must never raise
            pass
