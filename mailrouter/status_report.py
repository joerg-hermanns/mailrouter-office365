"""Daily status mail for an administrator: a few lines that show at a glance whether MailRouter runs normally.

Sources: the processing history (StateStore), the log file (errors, warnings, logins, reminders, clean-up) and the
reminders file (overdue reminders). The period is "since the last status mail" (at most 7 days, default 24 hours).

collect() is also used by monitoring.py (PRTG, last 24 hours). The worker checks is_due() and sends the mail;
the period and the "once a day" marker are kept in the meta table of the state database.

Note: logins, reminders and clean-up runs are counted by matching the *texts* of log lines (e.g. "Web UI login",
"Folder clean-up finished:"). When such a log message is reworded elsewhere, adjust the patterns in collect().
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import reminders as rm
from . import state as st
from .notify import base_url, instance_name
from .branding import app_name

log = logging.getLogger(__name__)

LAST_SENT_META = "status_report_last_sent"         # local ISO time of the last status mail (period start)
LAST_ATTEMPT_META = "status_report_last_attempt"   # local date of the last attempt (once per day, also on failure)
MAX_LOG_LINES = 200_000
TOP_ERRORS = 3


@dataclass
class Report:
    """The figures of one period; `problems` decides between "all normal" and "needs attention"."""
    since: datetime
    until: datetime
    processed: int = 0
    deleted: int = 0
    no_rule: int = 0
    failed: int = 0
    pending: int = 0
    errors: int = 0
    warnings: int = 0
    top_errors: list[tuple[int, str]] = field(default_factory=list)
    logins_ok: int = 0
    logins_failed: int = 0
    reminders_sent: int = 0
    reminders_failed: int = 0
    overdue: int = 0
    cleanup_runs: int = 0
    cleanup_deleted: int = 0
    cleanup_problems: int = 0
    service: str = "running"           # running / paused / not running
    last_run: str | None = None
    last_run_error: str | None = None

    @property
    def problems(self) -> list[str]:
        out = []
        if self.service != "running":
            out.append(f"service {self.service}")
        if self.errors:
            out.append(f"{self.errors} error{'s' if self.errors != 1 else ''} logged")
        if self.failed:
            out.append(f"{self.failed} mail{'s' if self.failed != 1 else ''} could not be processed")
        if self.reminders_failed:
            out.append(f"{self.reminders_failed} reminder mail{'s' if self.reminders_failed != 1 else ''} failed")
        if self.cleanup_problems:
            out.append(f"{self.cleanup_problems} clean-up problem{'s' if self.cleanup_problems != 1 else ''}")
        if self.last_run_error:
            out.append("last run failed")
        return out

    @property
    def ok(self) -> bool:
        return not self.problems


def _key(message: str) -> str:
    """Groups the same error with other numbers / IDs (as notify._error_key) – for the most frequent errors."""
    first = message.splitlines()[0] if message else ""
    first = re.sub(r"[A-Za-z0-9_\-=]{24,}", "…", first)
    return re.sub(r"\d+", "#", first)[:200]


def collect(store, log_file: Path | None, reminders_file: Path | None, since: datetime, until: datetime,
            service: str = "running", last_run: str | None = None, last_run_error: str | None = None) -> Report:
    """Figures for the period since … until (aware local datetimes). Reads the last MAX_LOG_LINES lines of the log
    file; a log line without a time stamp belongs to the entry above it (tracebacks)."""
    from .web.logs import LINE_RE, tail_lines         # lazy: the web package imports this module too
    r = Report(since=since, until=until, service=service, last_run=last_run, last_run_error=last_run_error)

    # mails processed in the period (processing history, UTC timestamps)
    if store is not None:
        counts = store.counts(since.astimezone(timezone.utc).isoformat(timespec="microseconds"))
        r.processed = counts.get(st.DONE, 0)
        r.deleted = counts.get(st.DELETED, 0)
        r.no_rule = counts.get(st.NO_MATCH, 0)
        r.failed = counts.get(st.FAILED_MOVED, 0) + counts.get(st.ERROR, 0) + counts.get(st.ACTION_FAILED, 0)
        r.pending = counts.get(st.ACTION_OK, 0)

    # log file (local time stamps without zone)
    lo = since.astimezone().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    hi = until.astimezone().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    errors: dict[str, list] = {}
    entries: list[dict] = []
    for line in tail_lines(log_file, MAX_LOG_LINES) if log_file else []:
        m = LINE_RE.match(line)
        if m:
            entries.append({"time": m.group(1), "level": m.group(2), "logger": m.group(3), "msg": m.group(4)})
        elif entries:
            entries[-1]["msg"] += "\n" + line
    for e in entries:
        if not (lo <= e["time"] <= hi):
            continue
        msg, level = e["msg"], e["level"]
        if level in ("ERROR", "CRITICAL"):
            r.errors += 1
            k = _key(msg)
            errors.setdefault(k, [0, msg.splitlines()[0]])[0] += 1
        elif level == "WARNING":
            r.warnings += 1
        if msg.startswith("Web UI login"):
            r.logins_ok += 1
        elif msg.startswith(("Failed login", "SSO login refused", "SSO sign-in failed")):
            r.logins_failed += 1
        if "] Reminder '" in msg:
            if " could not be sent" in msg or ", but not to " in msg:
                r.reminders_failed += 1
            if " sent to " in msg:
                r.reminders_sent += 1
        if msg.startswith("Folder clean-up finished:"):
            r.cleanup_runs += 1
            m = re.search(r"(\d+) mail\(s\) deleted", msg)
            r.cleanup_deleted += int(m.group(1)) if m else 0
            m = re.search(r"(\d+) problem", msg)
            r.cleanup_problems += int(m.group(1)) if m else (1 if "error:" in msg else 0)
    r.top_errors = sorted(((n, text) for n, text in errors.values()), key=lambda x: -x[0])[:TOP_ERRORS]

    # reminders that are overdue right now
    if reminders_file and Path(reminders_file).exists():
        try:
            today = until.astimezone().date()
            r.overdue = sum(1 for e in rm.load(Path(reminders_file))["entries"]
                            if e["active"] and (rm.days_left(e, today) or 0) < 0)
        except Exception as exc:
            log.warning("Status mail: reminders could not be read: %s", exc)
    return r


def render(r: Report) -> tuple[str, str]:
    """(subject, text) – short on purpose."""
    host = instance_name()
    fmt = "%d.%m.%Y %H:%M"
    if r.ok:
        subject = f"{app_name()} ({host}): ✅ all normal"
        verdict = "✅ Everything normal."
    else:
        subject = f"{app_name()} ({host}): ⚠ {', '.join(r.problems[:2])}"
        verdict = "⚠ Needs attention: " + "; ".join(r.problems) + "."
    lines = [f"{app_name()} status – {host}",
             f"Period: {r.since.strftime(fmt)} – {r.until.strftime(fmt)}", "", verdict, ""]

    def row(label: str, text: str) -> None:
        lines.append(f"{label:<14}{text}")

    mails = f"{r.processed} processed · {r.deleted} deleted · {r.no_rule} without rule · {r.failed} failed"
    if r.pending:
        mails += f" · {r.pending} waiting to be moved"
    row("Mails:", mails)
    row("Reminders:", f"{r.reminders_sent} sent · {r.reminders_failed} failed · {r.overdue} overdue now")
    row("Clean-up:", f"{r.cleanup_deleted} mails deleted in {r.cleanup_runs} run(s)"
        + (f" · {r.cleanup_problems} problem(s)" if r.cleanup_problems else "") if r.cleanup_runs else "no run")
    row("Logins:", f"{r.logins_ok} successful · {r.logins_failed} failed")
    row("Log:", f"{r.errors} errors · {r.warnings} warnings")
    service = r.service + (f", last run {r.last_run}" if r.last_run else "")
    if r.last_run_error:
        service += f" – failed: {r.last_run_error[:120]}"
    row("Service:", service)
    if r.top_errors:
        lines += ["", "Most frequent errors:"]
        lines += [f"  {n}× {text[:140]}" for n, text in r.top_errors]
    if base_url():
        lines += ["", f"Details: {base_url()}/logs" if r.errors else f"{app_name()}: {base_url()}"]
    lines += ["", f"You get this mail because the daily status mail is switched on in {app_name()} → Settings."]
    return subject, "\n".join(lines)


def is_due(settings, store, now: datetime) -> bool:
    """Once a day from the configured time on (also later that day, e.g. after a downtime).
    settings = notify.Settings; `now` is local time. The attempt marker is set by the caller, also when sending
    fails, so a broken mail setup does not retry every minute."""
    if not (settings.status_enabled and settings.status_to and settings.sender):
        return False
    hh, mm = (int(x) for x in (settings.status_time or "07:00").split(":"))
    if (now.hour, now.minute) < (hh, mm):
        return False
    return store.get_meta(LAST_ATTEMPT_META) != now.date().isoformat()


def period_start(store, now: datetime) -> datetime:
    """Since the last status mail – at most 7 days back, 24 hours if there was none."""
    raw = store.get_meta(LAST_SENT_META) if store is not None else None
    try:
        since = datetime.fromisoformat(raw) if raw else None
    except ValueError:
        since = None
    if since is None or since.tzinfo is None:
        since = now - timedelta(hours=24)
    return max(since, now - timedelta(days=7))
