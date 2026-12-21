"""Background worker: runs mailbox processing at an interval, controllable from the web UI.

Created by `python -m mailrouter serve` (__main__.cmd_serve) and handed to the Flask app (web.create_app), which
calls its methods from request threads (buttons: run now, dry run, pause, reprocess inbox, clean-up, test mails …).

Threads
-------
- "mailrouter-worker" (_loop): every few seconds it looks at what is due – button requests (_pending,
  _pending_cleanup), the scheduled folder clean-up, reminders and the status mail, a mailbox run every
  poll_interval_seconds, the PRTG push and the daily system checks. A button sets _wake so it reacts at once.
- "executor-watch" (_exec_loop): pings the executors and checks the Message Router.
- "system-checks": a short-lived thread per daily check (client secret expiry, update check).

Locking: self._lock makes sure only one thing touches the mailboxes at a time – a run, a clean-up, the reminder
service, or the diagnostics (inspect / simulate / requeue) started from the web UI. SQLite connections are not
shared between threads: the extra threads open their own StateStore.

Settings changed in the web UI apply without a restart: run_now() / run_cleanup() reload the configuration first,
and the processor reads the rules again at the start of every run.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import cleanup as fc
from . import dedup as dd
from . import messagerouter as mr
from . import monitoring as mon
from . import reminders as rm
from . import notify as nt
from . import recipients as rc
from . import status_report as sr
from . import system_checks as sc
from .config import Config, ConfigError
from .graph import GraphClient, throttle_count
from .processor import Processor, RunStats
from .state import ACTION_FAILED, ACTION_OK, ERROR, StateStore

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class RunRecord:
    """One run as shown on the dashboard (the last 20 are kept in memory, every run in the state store's run log)."""
    started: datetime
    finished: datetime | None = None
    dry_run: bool = False
    stats: RunStats | None = None
    error: str | None = None                  # the run itself failed (not single mails – those are in stats)
    trigger: str = "schedule"                 # schedule / manual / dry run … (label shown on the dashboard)


@dataclass
class WorkerStatus:
    """What the dashboard and the monitoring (PRTG) show about the background service."""
    running: bool = False                     # the worker thread is alive
    busy: bool = False                        # a mailbox run is in progress
    paused: bool = False                      # automatic processing paused (stored as meta "paused", survives restarts)
    cleanup_busy: bool = False
    cleanup_started: datetime | None = None
    dedup_busy: bool = False                  # a deduplication run is in progress (4.4)
    next_run: datetime | None = None
    last: RunRecord | None = None
    history: list[RunRecord] = field(default_factory=list)
    executors: list = field(default_factory=list)    # ExecutorHealth of the active executors (regular ping)


class Worker:
    """The background service: owns the configuration, the Graph client, the state store and the processor."""

    def __init__(self, config_path: str | Path):
        self.config_path = Path(config_path)
        self.config = Config.load(self.config_path)
        self.graph = GraphClient(self.config.tenant_id, self.config.client_id, self.config.client_secret,
                                 self.config.mailbox, self.config.http_timeout_seconds)
        self.store = StateStore(self.config.state_db)
        self.processor = Processor(self.config, self.graph, self.store)
        self.status = WorkerStatus(paused=self.store.get_meta("paused") == "1")
        self._lock = threading.Lock()          # only one run at a time
        self._wake = threading.Event()         # set by buttons: the loop reacts at once instead of after its wait
        self._stop = threading.Event()
        # requested run: (trigger label, dry_run, mailboxes for a dry-run full scan) – set by trigger()
        self._pending: tuple[str, bool] | None = None
        self._pending_cleanup: tuple[bool, str | None] | None = None   # (dry_run, entry id) – trigger_cleanup()
        self._pending_dedup: list[str] = []                             # entry ids – trigger_dedup()
        self._thread: threading.Thread | None = None
        self._next_reminder_check = 0.0
        self.pusher = mon.Pusher()
        self.exec_watch = mon.ExecutorWatch()
        self._exec_wake = threading.Event()
        self._checks_busy = False
        self._checks_force = False
        self._checks_not_before = time.monotonic() + 60   # not right at the start (startup, tests)
        self._mr_next = time.monotonic() + 20              # Message Router check (3.23)
        self._mr_store: StateStore | None = None

    # -------------------------------------------------------------- control
    def start(self) -> None:
        """Apply the restart policy (how far back to catch up) and start the worker and executor-watch threads."""
        if self.config.reprocess_inbox_on_start:
            log.warning("The option 'reprocess the whole source folder on start' was removed in 2.6 – use the button "
                        "'Reprocess inbox' on the dashboard instead. Nothing is reprocessed automatically.")
        self.processor.apply_restart_policy()
        # a full scan started via the button before a restart simply continues
        self._thread = threading.Thread(target=self._loop, name="mailrouter-worker", daemon=True)
        self._thread.start()
        threading.Thread(target=self._exec_loop, name="executor-watch", daemon=True).start()

    def stop(self) -> None:
        """Ask both threads to end (a run in progress is finished first)."""
        self._stop.set()
        self._wake.set()
        self._exec_wake.set()

    def check_executors(self) -> None:
        """Ping every active executor once (regularly from _exec_loop) and keep the result for monitoring."""
        s = self.monitoring_settings()
        self.exec_watch.check(self.config.executors, s["exec_fail_threshold"])
        self.status.executors = self.exec_watch.snapshot()
        mon.clear_cache()

    def recheck_executors(self) -> None:
        """Check right away (after executors or the monitoring settings were changed)."""
        self._exec_wake.set()

    def check_messagerouter(self) -> dict | None:
        """Connection + approval at the Message Router (every CHECK_SECONDS, from the executor-watch thread)."""
        try:
            overrides = Config.read_overrides(self.config_path)
        except ConfigError:
            overrides = {}
        s = mr.settings(overrides)
        if not s["enabled"] or not s["server"]:
            return None
        state = mr.check(s, self.config_path.parent)
        if self._mr_store is None:
            self._mr_store = StateStore(self.config.state_db)      # own connection for this thread
        before = mr.load_state(self._mr_store)
        mr.save_state(self._mr_store, state)
        mr.remember_pin(self.config_path, s, state)
        if state["ok"] != before.get("ok", True) or state["status"] != before.get("status", state["status"]):
            if state["ok"]:
                log.info("Message Router %s: connected, MailRouter is approved", s["server"])
            else:
                log.warning("Message Router %s: %s", s["server"], state["error"])
        mon.clear_cache()
        return state

    def _exec_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_executors()
            except Exception as exc:  # must never end the thread
                log.warning("Executor check failed: %s", exc)
            if time.monotonic() >= self._mr_next:
                self._mr_next = time.monotonic() + mr.CHECK_SECONDS
                try:
                    self.check_messagerouter()
                except Exception as exc:  # noqa: BLE001
                    log.warning("Message Router check failed: %s", exc)
            self._exec_wake.wait(timeout=self.monitoring_settings()["exec_check_interval"])
            self._exec_wake.clear()

    def recheck_system(self) -> None:
        """Run the daily system checks (client secret, update) at the next loop – after the settings changed."""
        self._checks_force = True
        self._wake.set()

    def _system_checks_if_due(self) -> None:
        if self._checks_busy or (not self._checks_force and (time.monotonic() < self._checks_not_before
                                                             or not sc.due(self.store))):
            return
        self._checks_busy, self._checks_force = True, False

        def work():
            try:
                store = StateStore(self.config.state_db)          # own connection for this thread
                sc.run(store, self.graph, self.config, self.monitoring_settings())
                mon.clear_cache()
            except Exception as exc:  # noqa: BLE001 – must never end anything
                log.warning("System checks failed: %s", exc)
            finally:
                self._checks_busy = False
        threading.Thread(target=work, name="system-checks", daemon=True).start()

    def set_paused(self, paused: bool) -> None:
        self.status.paused = paused
        self.store.set_meta("paused", "1" if paused else "0")
        log.info("Automatic processing %s", "paused" if paused else "resumed")
        self._wake.set()

    def trigger(self, dry_run: bool = False, full_scan: list[str] | None = None) -> None:
        """Start a run right away (in the worker thread). full_scan = mailboxes to reprocess completely – only used
        by a dry run (preview of "Reprocess inbox"); a real full scan is requested with start_full_scan()."""
        label = ("dry run" if dry_run else "manual") + (" – full scan" if full_scan else "")
        self._pending = (label, dry_run, full_scan or [])
        self._wake.set()

    @property
    def cleaner(self) -> fc.FolderCleaner:
        """A new FolderCleaner with the current settings (built on every use, so changed settings apply)."""
        return fc.FolderCleaner(self.graph, self.store, fc.cleanup_path(self.config),
                                [m.address for m in self.config.mailboxes])

    def trigger_cleanup(self, dry_run: bool = False, entry_id: str | None = None) -> None:
        """'Run clean-up now' / 'Preview' buttons: run the folder clean-up in the worker thread."""
        self._pending_cleanup = (dry_run, entry_id)
        self._wake.set()

    def run_cleanup(self, dry_run: bool = False, trigger: str = "manual", entry_id: str | None = None) -> fc.CleanupRun:
        """Folder clean-up (delete old mails in configured folders) under the lock; entry_id = only that folder."""
        with self._lock:
            self.status.cleanup_busy, self.status.cleanup_started = True, _now()
            try:
                try:
                    self.reload_config()
                except ConfigError as exc:
                    log.error("Settings invalid, keeping the previous ones: %s", exc)
                return self.cleaner.run(dry_run=dry_run, trigger=trigger, entry_id=entry_id)
            finally:
                self.status.cleanup_busy = False

    def _cleanup_if_due(self) -> None:
        try:
            cleaner = self.cleaner
            if cleaner.is_due():
                cleaner.mark_done()            # also on errors: once a day is enough, the button is always there
                self.run_cleanup(trigger="schedule")
        except Exception as exc:
            log.exception("Scheduled folder clean-up failed: %s", exc)

    # ------------------------------------------------------ deduplicator
    def _pending_mail(self, message_id: str) -> bool:
        """True if MailRouter still has to finish this mail (actions done but not moved, failed, error) – the
        deduplicator leaves such mails alone."""
        row = self.store.get(message_id)
        return bool(row) and row.get("status") in (ACTION_OK, ACTION_FAILED, ERROR)

    @property
    def deduper(self) -> dd.Deduplicator:
        """A new Deduplicator with the current settings (built on every use, so changed settings apply)."""
        return dd.Deduplicator(self.graph, self.store, dd.dedup_path(self.config),
                               [m.address for m in self.config.mailboxes], pending=self._pending_mail)

    def trigger_dedup(self, entry_id: str) -> None:
        """'Run now' button: deduplicate one entry in the worker thread."""
        if entry_id not in self._pending_dedup:
            self._pending_dedup.append(entry_id)
        self._wake.set()

    def dedup_preview(self, entry: dict, similarity: int | None = None) -> dd.DedupRun:
        """'Preview' on the dedup page: find the groups of one entry (optionally with another similarity) without
        moving anything. Runs in the calling (web) thread under the lock, like the rule simulation."""
        with self._lock:
            return self.deduper.run([entry], dry_run=True, trigger="preview", similarity_override=similarity)

    def run_dedup(self, entry_ids: list[str] | None = None, trigger: str = "manual") -> dd.DedupRun | None:
        """Deduplicate the given entries (None = the due active ones) under the lock; None if nothing to do."""
        with self._lock:
            self.status.dedup_busy = True
            try:
                d = self.deduper
                if entry_ids is None:
                    entries = d.due_entries()
                else:
                    entries = [e for e in dd.load(d.path)["entries"] if e["id"] in entry_ids]
                return d.run(entries, trigger=trigger) if entries else None
            finally:
                self.status.dedup_busy = False

    def _dedup_if_due(self) -> None:
        try:
            self.run_dedup(trigger="schedule")
        except Exception as exc:
            log.exception("Scheduled deduplication failed: %s", exc)

    @property
    def reminders(self) -> rm.ReminderService:
        """A new ReminderService with the current settings and recipient list (built on every use)."""
        rpath = rc.recipients_path(self.config)
        return rm.ReminderService(self.graph, self.store, rm.reminders_path(self.config),
                                  [m.address for m in self.config.mailboxes],
                                  recipients=lambda: rc.index(rc.load(rpath)))

    def _reminders_if_due(self) -> None:
        """Every minute: send reminders whose send time (set per reminder) has come."""
        if time.monotonic() < self._next_reminder_check:
            return
        self._next_reminder_check = time.monotonic() + rm.CHECK_EVERY
        try:
            with self._lock:
                self.reminders.run(datetime.now().astimezone())
        except Exception as exc:
            log.exception("Reminder check failed: %s", exc)
        self._status_mail_if_due()          # piggybacks on the reminder check: once a minute, not while paused

    # ------------------------------------------------------- status mail
    def status_report(self, now: datetime | None = None) -> tuple[list[str], str, str, str | None]:
        """(recipients, subject, text, sender) of the status mail for the period since the last one."""
        now = now or datetime.now().astimezone()
        s = nt.Settings.from_config(self.config)
        last = self.status.last
        service = "paused" if self.status.paused else ("running" if self.status.running else "not running")
        rep = sr.collect(self.store, self.config.log_file, rm.reminders_path(self.config),
                         sr.period_start(self.store, now), now, service=service,
                         last_run=last.finished.astimezone().strftime("%d.%m. %H:%M") if last and last.finished else None,
                         last_run_error=last.error if last else None)
        subject, text = sr.render(rep)
        return s.status_to, subject, text, s.sender

    def send_status_mail(self, now: datetime | None = None, remember: bool = True) -> str:
        """Send the status mail now (raises on failure). remember=False (test button) keeps the period."""
        now = now or datetime.now().astimezone()
        to, subject, text, sender = self.status_report(now)
        if not to:
            raise ValueError("no recipient for the status mail")
        if not sender:
            raise ValueError("no sender mailbox")
        self.graph.send_mail(list(to), subject, text, sender=sender)
        if remember:
            self.store.set_meta(sr.LAST_SENT_META, now.isoformat(timespec="seconds"))
        log.info("Status mail sent to %s: %s", ", ".join(to), subject)
        return ", ".join(to)

    def _status_mail_if_due(self) -> None:
        """Send the daily status mail if it is due (time and recipients in the notification settings)."""
        now = datetime.now().astimezone()
        try:
            if not sr.is_due(nt.Settings.from_config(self.config), self.store, now):
                return
            self.store.set_meta(sr.LAST_ATTEMPT_META, now.date().isoformat())   # once a day, also on failure
            self.send_status_mail(now)
        except Exception as exc:          # WARNING only – an ERROR would trigger an error mail about a mail
            log.warning("Status mail could not be sent: %s", exc)

    # ------------------------------------------------------- PRTG push
    def monitoring_settings(self) -> dict:
        """Monitoring settings (PRTG push, executor checks) read fresh from the settings overrides file."""
        try:
            return mon.settings(Config.read_overrides(self.config_path))
        except ConfigError:
            return mon.settings({})

    def metrics(self, use_cache: bool = True) -> mon.Metrics:
        """Health figures for monitoring (PRTG push and the monitoring pages) – see monitoring.collect."""
        return mon.collect(self.config, self.store, self.status, use_cache=use_cache)

    def push_metrics(self, s: dict | None = None) -> None:
        """Send the PRTG JSON now (raises on failure)."""
        s = s or self.monitoring_settings()
        payload = mon.prtg_json(self.metrics(), self.config.poll_interval_seconds)
        self.pusher.push(self.processor.http, s, payload, timeout=min(30, self.config.http_timeout_seconds))

    def _push_if_due(self) -> None:
        s = self.monitoring_settings()
        if not self.pusher.due(s):
            return
        try:
            self.push_metrics(s)
        except Exception:
            pass                                 # logged once per failure streak by the pusher

    def start_full_scan(self, mailboxes: list[str] | None) -> list[str]:
        """'Reprocess inbox' button: mark the mailboxes and start right away."""
        with self._lock:
            boxes = self.processor.request_full_scan(mailboxes)
        self.trigger()
        return boxes

    def reload_config(self) -> None:
        """Apply settings changed in the web UI (no restart needed)."""
        cfg = Config.load(self.config_path)
        self.config = cfg
        self.processor.config = cfg

    # the following wrappers only call the processor under the lock, so they never overlap with a run
    def cleanup(self) -> int:
        """History clean-up now (retention) – returns the number of removed entries."""
        with self._lock:
            return self.processor.cleanup(force=True) or 0

    def cancel_full_scan(self, reason: str) -> list[str]:
        with self._lock:
            return self.processor.cancel_full_scan(reason)

    def inspect(self, mailbox: str, top: int = 50) -> dict:
        with self._lock:
            return self.processor.inspect(mailbox, top)

    def simulate(self, mailbox: str, top: int = 25) -> dict:
        with self._lock:
            return self.processor.simulate(mailbox, top)

    def mail_text(self, mailbox: str, message_id: str, rule_name: str | None = None) -> dict:
        """Processed mails → Text (4.17.1): see processor.Processor.mail_text."""
        with self._lock:
            return self.processor.mail_text(mailbox, message_id, rule_name)

    def requeue(self, message_id: str) -> None:
        with self._lock:
            self.processor.requeue(message_id)

    # ------------------------------------------------------------------ run
    def run_now(self, dry_run: bool = False, trigger: str = "manual", preview_full: list[str] | None = None) -> RunRecord:
        """One processing run over all mailboxes (see processor.Processor.run_once) under the lock.

        Reloads the settings first (invalid settings: the previous ones stay), switches the processor into dry-run
        mode for this run only and always switches it back. Records the run for the dashboard (history, run log with
        duration and Graph throttling). Never raises – a failure is stored in RunRecord.error."""
        rec = RunRecord(started=_now(), dry_run=dry_run, trigger=trigger)
        throttled_before, t0 = throttle_count(), time.monotonic()
        with self._lock:
            self.status.busy = True
            try:
                try:
                    self.reload_config()
                except ConfigError as exc:
                    log.error("Settings invalid, keeping the previous ones: %s", exc)
                self.processor.dry_run = dry_run
                self.processor.preview_full_scan = {m.lower() for m in (preview_full or [])} if dry_run else set()
                rec.stats = self.processor.run_once()
            except Exception as exc:
                log.exception("Run failed: %s", exc)
                rec.error = str(exc)
            finally:
                self.processor.dry_run = False
                self.processor.preview_full_scan = set()
                self.status.busy = False
                rec.finished = _now()
        self.status.last = rec
        self.status.history = ([rec] + self.status.history)[:20]
        try:                                                    # dashboard: duration and Graph throttling per run
            self.store.record_run(rec.started.timestamp(), time.monotonic() - t0,
                                  checked=rec.stats.checked if rec.stats else 0,
                                  failed=rec.stats.failed if rec.stats else 0,
                                  throttled=throttle_count() - throttled_before, error=bool(rec.error),
                                  dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            log.debug("Run log not written: %s", exc)
        return rec

    def _loop(self) -> None:
        """Main loop of the worker thread (see the module doc). Order per pass: requested clean-up, scheduled
        clean-up and reminders (not while paused), requested or scheduled run, PRTG push, system checks, wait."""
        self.status.running = True
        # 4.17: the first scheduled run only after one interval – after a restart there is time to switch off a rule
        # that stalls the processing (Run now still works at once). Monotonic clock: not affected by clock changes.
        next_at = time.monotonic() + self.config.poll_interval_seconds
        log.info("Worker started for %s – first run in %s s (interval)",
                 ", ".join(m.address for m in self.config.active_mailboxes), self.config.poll_interval_seconds)
        while not self._stop.is_set():
            # take the requests and clear them – a button pressed meanwhile is seen in the next pass
            pending, self._pending = self._pending, None
            pending_cleanup, self._pending_cleanup = self._pending_cleanup, None
            pending_dedup, self._pending_dedup = self._pending_dedup, []
            if pending_cleanup:
                dry, entry = pending_cleanup
                self.run_cleanup(dry_run=dry, trigger=("preview" if dry else "manual") + (" – one folder" if entry else ""),
                                 entry_id=entry)
            if not self.status.paused:
                self._cleanup_if_due()
                self._reminders_if_due()
            if pending:                                # a button run does not move the schedule
                self.run_now(dry_run=pending[1], trigger=pending[0], preview_full=pending[2])
            elif not self.status.paused and time.monotonic() >= next_at:
                self.run_now(trigger="schedule")
                next_at = time.monotonic() + self.config.poll_interval_seconds
                self._dedup_if_due()           # right after a run: the rules have seen the new mails first
            if pending_dedup:
                self.run_dedup(pending_dedup, trigger="manual")
            self._push_if_due()                  # also while paused – PRTG should see that
            self._system_checks_if_due()
            if self.status.paused:
                self.status.next_run = None
            else:
                wait = max(0.0, next_at - time.monotonic())
                self.status.next_run = datetime.fromtimestamp(time.time() + wait, timezone.utc)
            # wake up at least every 5 s: reminders, push and system checks have their own schedules
            self._wake.wait(timeout=min(5.0, max(0.5, next_at - time.monotonic())) if not self.status.paused else 5.0)
            self._wake.clear()
        self.status.running = False
        log.info("Worker stopped")
