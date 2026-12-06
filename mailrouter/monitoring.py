"""Monitoring for PRTG (or any other system that reads JSON / XML).

* Pull:  GET /api/prtg?token=…            – for the PRTG sensor "HTTP Data Advanced" (JSON, or &format=xml)
* Push:  the worker POSTs the same JSON to a PRTG "HTTP Push Data Advanced" sensor
         (http(s)://<probe>:5050/<sensor token>) at a set interval.

Both deliver the PRTG format {"prtg": {"result": [channels…], "text": "…"}}. The channel "Health" is 0 = OK,
1 = warning, 2 = error, with limits so the sensor turns yellow / red by itself (PRTG takes the limits over when a
channel is created). Settings live in settings.json under "monitoring".
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

from . import reminders as rm
from . import status_report as sr
from .branding import app_name

log = logging.getLogger(__name__)

PUSH_MIN, PUSH_MAX, PUSH_DEFAULT = 30, 3600, 60
CACHE_SECONDS = 25                 # the log file is only read again after this time (PRTG may poll every 30 s)
OK, WARNING, ERROR = 0, 1, 2
HEALTH_TEXT = {OK: "OK", WARNING: "Warning", ERROR: "Error"}
DEFAULTS = {"token": "", "push_enabled": False, "push_url": "", "push_interval": PUSH_DEFAULT, "push_verify_tls": True}

_cache: dict[str, tuple[float, "Metrics"]] = {}
_cache_lock = threading.Lock()


def settings(overrides: dict) -> dict:
    """The "monitoring" part of settings.json with defaults."""
    raw = overrides.get("monitoring") if isinstance(overrides.get("monitoring"), dict) else {}
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    try:
        s["push_interval"] = min(PUSH_MAX, max(PUSH_MIN, int(s["push_interval"])))
    except (TypeError, ValueError):
        s["push_interval"] = PUSH_DEFAULT
    s["push_enabled"], s["push_verify_tls"] = bool(s["push_enabled"]), bool(s["push_verify_tls"])
    s["token"], s["push_url"] = str(s["token"] or ""), str(s["push_url"] or "").strip()
    return s


def new_token() -> str:
    return secrets.token_urlsafe(24)


@dataclass
class Metrics:
    health: int = OK
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    service_running: int = 0
    paused: int = 0
    last_run_age: int = -1                # seconds since the last run finished, -1 = none yet
    mails_processed: int = 0              # last 24 hours
    mails_deleted: int = 0
    mails_no_rule: int = 0
    mails_failed: int = 0
    mails_pending: int = 0
    rule_hits_today: int = 0
    errors_logged: int = 0                # last 24 hours
    warnings_logged: int = 0
    mailboxes_active: int = 0
    mailbox_errors: int = 0               # in the last run
    rules_active: int = 0
    rules_with_errors: int = 0
    reminders_active: int = 0
    reminders_overdue: int = 0
    reminders_due_7d: int = 0
    reminders_failed: int = 0
    reminders_escalated: int = 0
    cleanup_problems: int = 0
    db_size_mb: float = 0.0
    version: str = ""
    instance: str = ""
    collected: str = ""

    @property
    def text(self) -> str:
        head = HEALTH_TEXT[self.health]
        if self.problems or self.warnings:
            head += ": " + "; ".join(self.problems + self.warnings)
        else:
            head += f" – {self.mails_processed} mails processed, {self.reminders_overdue} reminders overdue (24 h)"
        return f"{head} · {app_name()} {self.version} ({self.instance})"[:2000]


def collect(config, store, status=None, config_error: str | None = None, now: datetime | None = None,
            use_cache: bool = True) -> Metrics:
    """Everything PRTG shows. status = WorkerStatus (None = background service not running)."""
    key = str(getattr(config, "settings_file", "") or id(config))
    if use_cache:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                return hit[1]
    m = _collect(config, store, status, config_error, now or datetime.now().astimezone())
    with _cache_lock:
        _cache[key] = (time.monotonic(), m)
    return m


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _collect(config, store, status, config_error, now: datetime) -> Metrics:
    from . import __version__
    from .actions import get_actions
    from .notify import instance_name
    from .rules import load_rules

    m = Metrics(version=__version__, instance=instance_name(), collected=now.isoformat(timespec="seconds"))
    if config_error or config is None:
        m.health = ERROR
        m.problems.append(f"configuration invalid: {config_error or 'not loaded'}")
        return m

    # service state
    last = status.last if status else None
    m.service_running = int(bool(status and status.running))
    m.paused = int(bool(status and status.paused))
    if last and last.finished:
        m.last_run_age = int((now - last.finished.astimezone()).total_seconds())
    if last and last.stats:
        m.mailbox_errors = last.stats.mailbox_errors

    # mails, log, reminders of the last 24 hours (same source as the daily status mail)
    rep = sr.collect(store, config.log_file, rm.reminders_path(config), now - timedelta(hours=24), now,
                     service="running" if m.service_running else "not running")
    m.mails_processed, m.mails_deleted, m.mails_no_rule = rep.processed, rep.deleted, rep.no_rule
    m.mails_failed, m.mails_pending = rep.failed, rep.pending
    m.errors_logged, m.warnings_logged, m.cleanup_problems = rep.errors, rep.warnings, rep.cleanup_problems
    if store is not None:
        try:
            m.rule_hits_today = int(store.rule_hits_per_day(1).get(now.date().isoformat(), 0))
            m.db_size_mb = round(store.info()["size_bytes"] / 1024 / 1024, 2)
        except Exception as exc:
            log.debug("monitoring: database figures not available: %s", exc)

    m.mailboxes_active = len(config.active_mailboxes)
    try:
        rs = load_rules(config.rules_file, get_actions(), known_mailboxes=[b.address for b in config.mailboxes])
        m.rules_active, m.rules_with_errors = len(rs.rules), len(rs.errors)
    except Exception as exc:
        m.rules_with_errors = 1
        m.warnings.append(f"rules could not be read: {exc}")

    try:
        today = now.date()
        for e in rm.load(rm.reminders_path(config))["entries"]:
            if not e["active"]:
                continue
            m.reminders_active += 1
            left = rm.days_left(e, today)
            if left is not None and left < 0:
                m.reminders_overdue += 1
            elif left is not None and left <= 7:
                m.reminders_due_7d += 1
            if e.get("last_error"):
                m.reminders_failed += 1
            if rm.escalated(e, today):
                m.reminders_escalated += 1
    except Exception as exc:
        m.warnings.append(f"reminders could not be read: {exc}")

    # verdict
    poll = int(getattr(config, "poll_interval_seconds", 300) or 300)
    if not m.service_running:
        m.problems.append("background service not running")
    elif last and last.error:
        m.problems.append(f"last run failed: {last.error[:150]}")
    elif not m.paused and m.last_run_age > max(3 * poll, poll + 600):
        m.problems.append(f"no run for {m.last_run_age // 60} minutes")
    if m.paused:
        m.warnings.append("automatic processing paused")
    if m.mailbox_errors:
        m.warnings.append(f"{m.mailbox_errors} mailbox(es) could not be read")
    if m.mails_failed:
        m.warnings.append(f"{m.mails_failed} mail(s) failed (24 h)")
    if m.errors_logged:
        m.warnings.append(f"{m.errors_logged} error(s) logged (24 h)")
    if m.reminders_failed:
        m.warnings.append(f"{m.reminders_failed} reminder mail(s) failed")
    if m.rules_with_errors:
        m.warnings.append(f"{m.rules_with_errors} rule(s) with errors")
    if m.cleanup_problems:
        m.warnings.append(f"{m.cleanup_problems} clean-up problem(s)")
    m.health = ERROR if m.problems else WARNING if m.warnings else OK
    return m


# ---------------------------------------------------------------- PRTG format
def _ch(name: str, value, unit: str = "Count", **extra) -> dict:
    c = {"channel": name, "value": value, "unit": unit}
    if isinstance(value, float):
        c["float"] = 1
        c["decimalmode"] = "2"
    c.update(extra)
    return c


def channels(m: Metrics, poll_seconds: int = 300) -> list[dict]:
    age_limit = max(3 * poll_seconds, poll_seconds + 600)
    return [
        _ch("Health", m.health, "Custom", customunit="0=OK 1=Warn 2=Err", limitmode=1, limitmaxwarning=0,
            limitmaxerror=1, limitwarningmsg=f"{app_name()} needs attention", limiterrormsg=f"{app_name()} has a problem"),
        _ch("Service running", m.service_running, "Custom", customunit="1=yes", limitmode=1, limitminerror=0.5,
            limiterrormsg="background service not running"),
        _ch("Paused", m.paused, "Custom", customunit="1=yes", limitmode=1, limitmaxwarning=0),
        _ch("Last run age", m.last_run_age, "TimeSeconds", limitmode=1, limitmaxerror=age_limit,
            limiterrormsg="no processing run for too long"),
        _ch("Mails processed 24h", m.mails_processed),
        _ch("Mails deleted 24h", m.mails_deleted),
        _ch("Mails without rule 24h", m.mails_no_rule),
        _ch("Mails failed 24h", m.mails_failed, limitmode=1, limitmaxwarning=0),
        _ch("Mails waiting to be moved", m.mails_pending),
        _ch("Rule hits today", m.rule_hits_today),
        _ch("Errors logged 24h", m.errors_logged, limitmode=1, limitmaxwarning=0),
        _ch("Warnings logged 24h", m.warnings_logged),
        _ch("Active mailboxes", m.mailboxes_active),
        _ch("Mailbox errors", m.mailbox_errors, limitmode=1, limitmaxwarning=0),
        _ch("Active rules", m.rules_active),
        _ch("Rules with errors", m.rules_with_errors, limitmode=1, limitmaxwarning=0),
        _ch("Reminders active", m.reminders_active),
        _ch("Reminders overdue", m.reminders_overdue),
        _ch("Reminders due in 7 days", m.reminders_due_7d),
        _ch("Reminders escalated", m.reminders_escalated),
        _ch("Reminder mails failed", m.reminders_failed, limitmode=1, limitmaxwarning=0),
        _ch("Clean-up problems 24h", m.cleanup_problems, limitmode=1, limitmaxwarning=0),
        _ch("Database size", float(m.db_size_mb), "Custom", customunit="MB"),
    ]


def prtg_json(m: Metrics, poll_seconds: int = 300) -> dict:
    return {"prtg": {"result": channels(m, poll_seconds), "text": m.text}}


def prtg_xml(m: Metrics, poll_seconds: int = 300) -> str:
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', "<prtg>"]
    for c in channels(m, poll_seconds):
        parts.append("  <result>")
        for k, v in c.items():
            tag = {"channel": "Channel", "value": "Value", "unit": "Unit"}.get(k, k[:1].upper() + k[1:])
            tag = {"Customunit": "CustomUnit", "Limitmode": "LimitMode", "Limitmaxwarning": "LimitMaxWarning",
                   "Limitmaxerror": "LimitMaxError", "Limitminerror": "LimitMinError",
                   "Limitwarningmsg": "LimitWarningMsg", "Limiterrormsg": "LimitErrorMsg",
                   "Decimalmode": "DecimalMode"}.get(tag, tag)
            parts.append(f"    <{tag}>{escape(str(v))}</{tag}>")
        parts.append("  </result>")
    parts.append(f"  <text>{escape(m.text)}</text>")
    parts.append("</prtg>")
    return "\n".join(parts)


def health_json(m: Metrics) -> dict:
    """Plain JSON (not PRTG-specific) – e.g. for Uptime Kuma's keyword monitor or scripts."""
    data = {k: v for k, v in m.__dict__.items() if k not in ("problems", "warnings")}
    return {"status": HEALTH_TEXT[m.health].lower(), "problems": m.problems, "warnings": m.warnings, **data}


# ------------------------------------------------------------------ pushing
class Pusher:
    """Sends the PRTG JSON to an HTTP Push Data Advanced sensor at the set interval (called from the worker loop)."""

    def __init__(self):
        self.next_at = 0.0
        self.last_ok: datetime | None = None
        self.last_attempt: datetime | None = None
        self.last_error: str | None = None

    def due(self, s: dict) -> bool:
        return bool(s["push_enabled"] and s["push_url"]) and time.monotonic() >= self.next_at

    def push(self, http, s: dict, payload: dict, timeout: int = 15) -> None:
        """Raises on failure. Remembers the result for the settings page."""
        self.next_at = time.monotonic() + s["push_interval"]
        self.last_attempt = datetime.now(timezone.utc)
        try:
            resp = http.post(s["push_url"], json=payload, timeout=timeout, verify=s["push_verify_tls"],
                             headers={"Content-Type": "application/json"})
            if resp.status_code >= 300:
                raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
        except Exception as exc:
            first = self.last_error is None
            self.last_error = str(exc)[:300]
            if first:          # log once per failure streak, not every minute
                log.warning("PRTG push to %s failed: %s", _safe(s["push_url"]), exc)
            raise
        if self.last_error:
            log.info("PRTG push works again (%s)", _safe(s["push_url"]))
        self.last_error = None
        self.last_ok = self.last_attempt


def _safe(url: str) -> str:
    """The URL without its last path part (the sensor token) – for log lines."""
    head, _, _tail = url.rstrip("/").rpartition("/")
    return f"{head}/…" if head else url


def mask(url: str) -> str:
    return _safe(url) if url else ""
