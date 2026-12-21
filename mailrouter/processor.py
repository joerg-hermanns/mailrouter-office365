"""Core logic: read mailboxes, apply rules, run actions, move or delete mails.

Who calls it: worker.Worker (web UI / Docker, under the worker's lock) and `python -m mailrouter run` (CLI).
What it calls: rules (matching), actions (send_mail, forward, teams, webhook …), graph.GraphClient (Microsoft
Graph, one client per mailbox) and state.StateStore (SQLite: what happened to every mail).

One run (run_once) = all active mailboxes, one after the other
---------------------------------------------------------------
1. History clean-up (at most once a day), then the rules are read again (load_rules) – a broken rules file keeps
   the last good version.
2. Per mailbox (_run_mailbox), an error in one mailbox (e.g. no permission) does not stop the others:
   - list the IDs of the mails in the source folder received since `since()` (oldest first, cheap request);
   - skip mails the state store already settled (is_settled) – this happens locally, so mails nobody has a rule for
     can stay in the inbox without being read again and again;
   - process at most max_messages_per_run mails; the rest follow in the next run.
3. Life of one mail (_process):
   a) read the full message (text body, immutable ID – the ID stays the same when the mail is moved);
      if Graph gives no usable sender address, the internet headers are read;
   b) known mail with a pending final step (ACTION_OK / ACTION_FAILED): only retry the move/delete;
   c) loop protection: a mail carrying the header X-MailRouter (sent by a MailRouter) is never processed (LOOP);
   d) first matching rule (RuleSet.first_match) – none: NO_MATCH, optionally moved to the "unmatched" folder;
   e) run the rule's actions in order (rate limits may skip one); all must succeed;
   f) success: mark the mail (read, categories, flag, importance), state ACTION_OK, then the final step (_finish):
      move to the target folder or delete -> DONE / DELETED;
      failure: state ACTION_FAILED, move to the error folder (rule's or mailbox's) -> FAILED_MOVED, Teams card.
   ACTION_OK / ACTION_FAILED are written *before* the final step, so a failed move is retried in the next run
   without running the actions again. An unexpected exception (Graph down, broken mail) is recorded as ERROR and
   retried up to state.MAX_ATTEMPTS times.

Dry run (dry_run=True): the same matching, but no actions, no moving and nothing written to the state store – the
dashboard's "Dry run" button and `run --dry-run`. simulate() / inspect() are read-only diagnostics for the web UI.

Full scan ("Reprocess inbox"): the date limit is lifted for one mailbox and earlier final results of mails still in
the source folder are ignored, until the whole folder was handled once (stored in the meta key full_scan:<mailbox>,
so it survives restarts).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

import requests

from . import saferegex
from . import state as st
from . import watch
from .actions import ActionContext, get_actions
from .actions.teams import adaptive_card, post_card
from .config import Config, MailboxConfig
from .graph import LOOP_HEADER, GraphClient, GraphError, has_loop_header
from .rules import (LIMIT_MINUTES_MAX, LIMITED_ACTIONS, MailView, Rule, RuleSet, actions_text, extract_sender,
                    load_rules)
from .templating import context_for, mail_link
from .branding import app_name

log = logging.getLogger(__name__)

# final states: these mails are not touched again, even if they are (back) in the source folder
SETTLED = {st.NO_MATCH, st.LOOP, st.DONE, st.FAILED_MOVED, st.DELETED}


def is_settled(prev: dict | None, scan_started: str | None) -> bool:
    """Should this mail be skipped in the current run?

    Normal run: final states and mails that failed unexpectedly MAX_ATTEMPTS times are skipped.
    Full scan:  everything that was already handled *during this scan* is skipped – including mails that
                failed in this scan, so a scan always comes to an end.
    """
    if not prev:
        return False
    status = prev["status"]
    if scan_started:
        return status in SETTLED | {st.ERROR} and prev["updated_at"] >= scan_started
    return status in SETTLED or (status == st.ERROR and (prev.get("attempts") or 0) >= st.MAX_ATTEMPTS)


@dataclass
class RunStats:
    """Counters of one run (all mailboxes) – logged, shown on the dashboard; details = one line per mail."""
    checked: int = 0
    skipped: int = 0
    no_match: int = 0
    success: int = 0
    failed: int = 0
    move_errors: int = 0
    mailbox_errors: int = 0
    details: list[str] = field(default_factory=list)
    # 4.11: mailboxes the watch must not judge after this run – not readable or mails left for the next run
    unsure_mailboxes: set[str] = field(default_factory=set)

    def __str__(self) -> str:
        s = (f"checked={self.checked} skipped={self.skipped} no_match={self.no_match} "
             f"succeeded={self.success} failed={self.failed} move_errors={self.move_errors}")
        return s + (f" mailbox_errors={self.mailbox_errors}" if self.mailbox_errors else "")


@dataclass
class Box:
    """Working context for one mailbox during a run."""
    cfg: MailboxConfig
    graph: GraphClient            # client bound to this mailbox (for_mailbox)
    source: str                   # source folder path (usually the inbox)
    error: str                    # default error folder (a rule may name its own)
    unmatched: str | None         # folder for mails without a rule – None: they stay in the source folder

    @property
    def address(self) -> str:
        return self.cfg.address


class Processor:
    """Processes the mailboxes of one configuration. Not thread-safe – the worker serialises all calls with its
    lock; dry_run and preview_full_scan are switched by the worker for a single run."""

    def __init__(self, config: Config, graph: GraphClient, store: st.StateStore,
                 http: requests.Session | None = None, dry_run: bool = False):
        self.config = config
        self.graph = graph
        self.store = store
        self.http = http or requests.Session()
        self.dry_run = dry_run
        self.actions = get_actions()
        self._rules: RuleSet | None = None
        self.preview_full_scan: set[str] = set()   # mailboxes for which a dry run simulates a full scan

    # ------------------------------------------------------------- rules
    def reload_rules(self) -> RuleSet:
        """Re-read the rules on every run. If the file is broken, keep using the last good version."""
        try:
            rules = load_rules(self.config.rules_file, self.actions,
                               known_mailboxes=[m.address for m in self.config.mailboxes])
        except Exception as exc:
            if self._rules is None:
                raise
            log.error("Rules could not be read (%s) – using the last valid version", exc)
            return self._rules
        if self._rules is None or rules.fingerprint != self._rules.fingerprint:
            log.info("Rules loaded: %d active rules", len(rules.rules))
            for err in rules.errors:
                log.error("Rule skipped: %s", err)
        self._rules = rules
        return rules

    def box(self, mbx: MailboxConfig) -> Box:
        """Box for a mailbox: its Graph client and folders (test doubles without for_mailbox share one client)."""
        graph = self.graph.for_mailbox(mbx.address) if hasattr(self.graph, "for_mailbox") else self.graph
        c = self.config
        return Box(mbx, graph, c.source_for(mbx), c.error_for(mbx), c.unmatched_for(mbx))

    # ------------------------------------------------------------------ run
    def since(self, mailbox: str, create: bool = True) -> str | None:
        """Mails received before this point are ignored (except during a full scan).

        It is the latest of: the first start (or process_since), the retention floor and the restart floor. The
        retention floor makes sure that mails whose history was removed by the retention clean-up are not mistaken
        for new mails; the restart floor is set by apply_restart_policy. All values are UTC ISO strings, compared
        as text."""
        candidates = [self._base_since(mailbox, create), self.store.get_meta("retention_floor"),
                      self.store.get_meta("restart_floor")]
        candidates = [c for c in candidates if c]
        return max(candidates) if candidates else None

    def _base_since(self, mailbox: str, create: bool) -> str | None:
        """process_since from the settings, else the first run of this mailbox (set now if create and not stored
        yet – a new mailbox does not process its old mails). A dry run does not store it."""
        if self.config.process_since:
            return self.config.process_since
        key = f"first_run:{mailbox.lower()}"
        since = self.store.get_meta(key)
        if not since and mailbox.lower() == self.config.mailbox.lower():
            since = self.store.get_meta("first_run")  # version 1.0 (single mailbox)
        if not since and create:
            since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if not self.dry_run:
                self.store.set_meta(key, since)
            log.info("[%s] First run: only mails received from %s on are processed (older ones are left alone)",
                     mailbox, since)
        return since

    # ------------------------------------------------------------ full scan
    def request_full_scan(self, mailboxes: list[str] | None = None) -> list[str]:
        """Reprocess the complete source folder of the given (default: all active) mailboxes in the next run(s):
        no date limit, earlier results for mails in the source folder are ignored. Survives restarts."""
        started = st._now()
        boxes = [m.address for m in self.config.active_mailboxes
                 if not mailboxes or m.address.lower() in {x.lower() for x in mailboxes}]
        for address in boxes:
            self.store.set_meta(f"full_scan:{address.lower()}", started)
        log.warning("Full scan requested for %s: the complete source folder will be reprocessed", ", ".join(boxes))
        return boxes

    def apply_restart_policy(self) -> None:
        """Called once when the service starts: how far back should mails that arrived during a downtime be
        processed? 'all' = everything since the last processing, 'days' = at most N days, 'none' = only new mails."""
        mode = self.config.catch_up
        if mode == "all":
            self.store.set_meta("restart_floor", "")
            return
        delta = timedelta(days=self.config.catch_up_days) if mode == "days" else timedelta(0)
        floor = (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.store.set_meta("restart_floor", floor)
        log.info("After the restart, mails received before %s are not processed (setting 'after a downtime': %s)",
                 floor, "only new mails" if mode == "none" else f"catch up at most {self.config.catch_up_days} days")

    def full_scan_pending(self, mailbox: str) -> str | None:
        """Start time of a requested full scan of this mailbox (UTC ISO), None if there is none."""
        return self.store.get_meta(f"full_scan:{mailbox.lower()}") or None

    def cancel_full_scan(self, reason: str) -> list[str]:
        """Drop pending full scans (e.g. because the option was switched off). Returns the affected mailboxes."""
        cancelled = []
        for mbx in self.config.mailboxes:
            if self.full_scan_pending(mbx.address):
                self.store.set_meta(f"full_scan:{mbx.address.lower()}", "")
                cancelled.append(mbx.address)
        if cancelled:
            log.warning("Full scan cancelled for %s (%s)", ", ".join(cancelled), reason)
        return cancelled

    # ------------------------------------------------------------ retention
    def cleanup(self, force: bool = False) -> int | None:
        """Remove history entries older than retention_days (at most once a day unless forced).
        Returns the number of removed entries, or None if it was not due yet."""
        now = datetime.now(timezone.utc)
        last = self.store.get_meta("last_cleanup")
        if not force and last and last > (now - timedelta(hours=24)).isoformat():
            return None
        cutoff = now - timedelta(days=self.config.retention_days)
        removed = self.store.purge(cutoff.isoformat())
        try:
            self.store.purge_rule_stats()
            self.store.purge_action_log(time.time() - LIMIT_MINUTES_MAX * 60)
            self.store.purge_run_log()
        except Exception as exc:
            log.warning("Old rule statistics could not be removed: %s", exc)
        # never look at mails again that were received before the cutoff – their history may be gone now
        floor = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
        old_floor = self.store.get_meta("retention_floor")
        if not old_floor or floor > old_floor:
            self.store.set_meta("retention_floor", floor)
        self.store.set_meta("last_cleanup", now.isoformat())
        if removed:
            log.info("History clean-up: %d entries older than %d days removed", removed, self.config.retention_days)
            if removed >= 1000 or force:
                try:
                    self.store.compact()
                except Exception as exc:  # e.g. database briefly locked by the web UI – next time
                    log.warning("Database could not be compacted: %s", exc)
        return removed

    def run_once(self) -> RunStats:
        """One run over all active mailboxes (see the module doc). Never raises for a single mailbox or mail."""
        if not self.dry_run:
            try:
                self.cleanup()
            except Exception as exc:
                log.error("History clean-up failed: %s", exc)
        rules = self.reload_rules()
        stats = RunStats()
        boxes = self.config.active_mailboxes
        if not boxes:
            log.warning("No active mailbox configured")
        for mbx in boxes:
            try:
                self._run_mailbox(self.box(mbx), rules, stats)
            except Exception as exc:  # a mailbox without permission must not block the others
                stats.mailbox_errors += 1
                stats.unsure_mailboxes.add(mbx.address.lower())
                stats.details.append(f"✗ Mailbox {mbx.address}: {exc}")
                log.error("[%s] Mailbox could not be processed: %s", mbx.address, exc)
        log.info("Run finished: %s", stats)
        if not self.dry_run:
            try:                                          # 4.11: rules that have seen no mail for too long
                stats.details.extend(watch.check(self, rules, stats.unsure_mailboxes))
            except Exception as exc:  # noqa: BLE001 – the watch must never break processing
                log.exception("Watch check failed: %s", exc)
        return stats

    def _run_mailbox(self, box: Box, rules: RuleSet, stats: RunStats) -> None:
        """Process the open mails of one mailbox's source folder (oldest first, at most max_messages_per_run).
        Errors of single mails are recorded and do not abort; errors listing the folder propagate to run_once."""
        source_id = box.graph.resolve_folder(box.source)
        scan_started = self.full_scan_pending(box.address)
        if not scan_started and self.dry_run and box.address.lower() in self.preview_full_scan:
            scan_started = st._now()  # dry run of a full scan: shows what "Reprocess inbox" would do
        since = None if scan_started else self.since(box.address)
        if scan_started:
            log.info("[%s] Full scan: processing all mails in folder '%s'", box.address, box.source)

        # Collect all IDs first (moving while paging would shift the pages) and skip settled mails
        # locally – so unmatched mails left in the folder never block new mails.
        pending = []
        for item in box.graph.list_message_ids(source_id, since):
            if is_settled(self.store.get(item["id"]), scan_started):
                stats.skipped += 1
                continue
            pending.append(item["id"])
        limit = self.config.max_messages_per_run
        remaining = len(pending) > limit
        if remaining:
            log.info("[%s] %d open mails, processing the oldest %d in this run", box.address, len(pending), limit)
            pending = pending[:limit]
            stats.unsure_mailboxes.add(box.address.lower())     # the watch waits until all mails are processed

        for message_id in pending:
            stats.checked += 1
            try:
                msg = box.graph.get_message(message_id)
                mail = MailView.from_graph(msg)
                if not mail.sender and hasattr(box.graph, "get_headers"):
                    # Graph gave no usable SMTP address (empty or Exchange-internal) -> look at the internet headers
                    msg["internetMessageHeaders"] = box.graph.get_headers(message_id)
                    mail = MailView.from_graph(msg)
                    log.info("[%s] Sender of '%s' not in Graph 'from' – %s", box.address, mail.subject,
                             f"taken from {mail.sender_source}: {mail.sender}" if mail.sender
                             else f"no address found (name: {mail.sender_name or '–'})")
                self._attach_loaders(mail, box)
                self._process(mail, rules, stats, box, fresh_since=scan_started)
            except Exception as exc:  # a broken mail must not abort the run (nor block the others forever)
                stats.failed += 1
                if self.dry_run:
                    log.warning("[%s] Unexpected error for mail %s: %s", box.address, message_id, exc)
                    continue
                attempts = self.store.record_error(message_id, box.address, f"{type(exc).__name__}: {exc}")
                if attempts >= st.MAX_ATTEMPTS:
                    log.error("[%s] Mail %s failed %d times and is now skipped: %s", box.address, message_id,
                              attempts, exc)
                else:
                    log.exception("[%s] Unexpected error for mail %s (attempt %d of %d): %s", box.address,
                                  message_id, attempts, st.MAX_ATTEMPTS, exc)

        # the scan is finished once a run saw no more open mails than it could process
        if scan_started and not remaining and not self.dry_run:
            self.store.set_meta(f"full_scan:{box.address.lower()}", "")
            # afterwards continue normally: only new mails from now on
            self.store.set_meta(f"first_run:{box.address.lower()}", scan_started[:19] + "Z")
            stats.details.append(f"✓ Full scan for {box.address} completed")
            log.info("[%s] Full scan completed", box.address)

    @staticmethod
    def _attach_loaders(mail: MailView, box: Box) -> None:
        """Headers (newsletter detection) and attachment names are only read if a rule gets that far."""
        if hasattr(box.graph, "get_headers"):
            mail.headers_loader = lambda mid=mail.id, g=box.graph: g.get_headers(mid)
        if hasattr(box.graph, "list_attachment_names"):
            mail.attachments_loader = lambda mid=mail.id, g=box.graph: g.list_attachment_names(mid)

    @staticmethod
    def mark_changes(mail: MailView, rule: Rule, today: date | None = None) -> dict:
        """What is changed on the mail before it is moved: read, categories, flag, importance."""
        changes: dict = {}
        if not rule.marks:
            return changes
        if rule.mark_read:
            changes["isRead"] = True
        if rule.categories:
            changes["categories"] = list(dict.fromkeys([*(mail.raw.get("categories") or []), *rule.categories]))
        if rule.importance:
            changes["importance"] = rule.importance
        if rule.flag:
            flag: dict = {"flagStatus": "flagged"}
            if rule.flag == "due":
                start = today or datetime.now().astimezone().date()
                due = start + timedelta(days=rule.flag_days)
                # midday UTC: the same calendar day in every time zone from UTC-11 to UTC+11
                flag["startDateTime"] = {"dateTime": f"{start.isoformat()}T12:00:00", "timeZone": "UTC"}
                flag["dueDateTime"] = {"dateTime": f"{due.isoformat()}T12:00:00", "timeZone": "UTC"}
            changes["flag"] = flag
        return changes

    def _process(self, mail: MailView, rules: RuleSet, stats: RunStats, box: Box,
                 fresh_since: str | None = None) -> None:
        """Steps b) to f) of the module doc for one mail. fresh_since: start of a running full scan – results
        older than that are ignored. Side effects (not in a dry run): actions, Graph changes, state store."""
        saferegex.reset_timeouts()                       # 4.17: regexes stopped by the time limit for this mail
        prev = self.store.get(mail.id)
        if prev and prev["status"] == st.ERROR:
            prev = None  # an earlier unexpected error – just try again
        if prev and fresh_since and prev["status"] in SETTLED and prev["updated_at"] < fresh_since:
            prev = None  # full scan: ignore the old result and evaluate the mail again
            if not self.dry_run:
                self.store.delete(mail.id)
        meta = dict(mailbox=box.address, internet_id=mail.raw.get("internetMessageId"),
                    subject=mail.subject, sender=mail.sender, sender_name=mail.sender_name)
        tag = f"[{box.address}]"
        tab = f" ({mail.inbox_tab})" if mail.inbox_tab else ""

        # 1) known mails: only finish a pending move/delete
        if prev:
            status = prev["status"]
            if status in (st.ACTION_OK, st.ACTION_FAILED):
                log.info("%s Finishing pending step for '%s' (%s)", tag, mail.subject, status)
                ok = status == st.ACTION_OK
                self._finish(box, mail, prev["target"], st.DONE if ok else st.FAILED_MOVED, stats,
                             error=prev.get("error"))
            else:
                stats.skipped += 1
            return

        # 2) mails sent by a MailRouter (own notification, forward, reply …) are never processed: no loops
        sent_by = has_loop_header(mail.raw)
        if sent_by:
            stats.skipped += 1
            stats.details.append(f"– ignored (sent by MailRouter: {sent_by}): {tag} {mail.sender} | {mail.subject}")
            log.info("%s Ignored '%s' from %s – sent by MailRouter (%s: %s), no rules applied to avoid a loop",
                     tag, mail.subject, mail.sender, LOOP_HEADER, sent_by)
            if not self.dry_run:
                self.store.set(mail.id, st.LOOP, **meta)
            return

        # 3) find a rule
        rule = rules.first_match(mail, box.address)
        if rule is None:
            stats.no_match += 1
            stats.details.append(f"– no rule: {tag} {mail.sender} | {mail.subject}{tab}")
            log.info("%s No rule for '%s' from %s%s", tag, mail.subject, mail.sender, tab)
            if self.dry_run:
                return
            if box.unmatched:
                # stored only once the move worked (in _finish): if it fails, nothing is stored, so the next run
                # looks at the mail again and retries the move – a stored NO_MATCH would be skipped for good
                self._finish(box, mail, box.unmatched, st.NO_MATCH, stats, meta=meta, error=self._regex_note())
            else:
                self.store.set(mail.id, st.NO_MATCH, error=self._regex_note(), **meta)
            return

        target = (st.DELETE_HARD if rule.delete_mode == "permanent" else st.DELETE_SOFT) if rule.deletes \
            else rule.target_for(mail)
        nl = f" (newsletter: {'; '.join(mail.newsletter_reasons)})" if rule.newsletter_only else ""
        labels = ", ".join(rule.match_labels(mail))      # 4.13: labels of the sub-rules that matched
        shown = rule.name + (f" [{labels}]" if labels else "")
        log.info("%s Rule '%s' matches '%s' from %s%s%s -> %s",
                 tag, shown, mail.subject, mail.sender, tab, nl, actions_text(rule.actions))
        if self.dry_run:
            stats.success += 1
            stats.details.append(f"[DRY RUN] {tag} {mail.sender} | {mail.subject}{tab} -> rule '{shown}' "
                                 f"-> {actions_text(rule.actions)} -> {_label(target)}")
            return

        if rule.watch:                                   # 4.11: the watch counts every mail the rule matched
            try:
                watch.record_hit(self.store, rule, mail)
            except Exception as exc:  # noqa: BLE001
                log.warning("Watch of rule '%s' could not be updated: %s", rule.name, exc)

        # 4) run the actions (all must succeed); moving/deleting is the final step
        error = self._run_actions(mail, rule, box)
        try:
            self.store.record_hit(rule.id or rule.name, failed=error is not None)
        except Exception as exc:  # statistics must never disturb processing
            log.warning("Rule statistics could not be updated: %s", exc)
        if error is None:
            changes = self.mark_changes(mail, rule)
            if changes:
                # before the move, so a move that has to be retried later needs nothing extra;
                # a failure here is only a warning – it must not send the mail to the error folder
                try:
                    box.graph.update_message(mail.id, changes)
                    log.info("[%s]   OK %s", box.address, describe_changes(changes))
                except Exception as exc:  # noqa: BLE001 – never fail the rule because of this
                    log.warning("[%s]   changing the mail (%s) failed: %s", box.address, describe_changes(changes), exc)
            self.store.set(mail.id, st.ACTION_OK, rule=rule.name, target=target, match_label=labels, **meta)
            self._finish(box, mail, target, st.DONE, stats, error=self._regex_note())
            stats.success += 1
            limited = f" (limit reached, skipped: {', '.join(self._limited)})" if self._limited else ""
            stats.details.append(f"✓ {shown}: {tag} {mail.sender} | {mail.subject} -> {_label(target)}{limited}")
        else:
            err_folder = rule.error_folder or box.error
            error = self._regex_note(error)
            self.store.set(mail.id, st.ACTION_FAILED, rule=rule.name, target=err_folder, error=error,
                           match_label=labels, **meta)
            self._finish(box, mail, err_folder, st.FAILED_MOVED, stats, error=error)
            stats.failed += 1
            stats.details.append(f"✗ {shown}: {tag} {mail.sender} | {mail.subject} -> {err_folder}: {error}")
            self._notify_error(mail, rule, error, box)

    @staticmethod
    def _regex_note(error: str | None = None) -> str | None:
        """4.17: the error text plus the regexes stopped by the time limit while this mail was processed (shown in
        Processed mails, also for a mail that was otherwise handled fine); None if there is nothing."""
        stopped = saferegex.last_timeouts()
        if not stopped:
            return error
        return "; ".join(([error] if error else []) + stopped)

    def _run_actions(self, mail: MailView, rule: Rule, box: Box) -> str | None:
        """Run the rule's actions in order; stop at the first failure. Returns None on success, else the error text
        (with the actions already done – they are not undone). Terminal actions (delete) are left to _finish;
        actions over their rate limit are skipped and collected in self._limited. Each action gets the rule with
        its own params (params_for) and the placeholder values of the mail (templating.context_for)."""
        ctx = ActionContext(mail=mail, rule=rule, graph=box.graph, config=self.config,
                            template_vars=context_for(mail, rule, box.address), http=self.http)
        done: list[str] = []
        self._limited = []
        key = rule.id or rule.name
        for name in rule.actions:
            action = self.actions[name]
            if getattr(action, "terminal", False):
                continue  # e.g. delete – happens in _finish
            limit = (rule.limits or {}).get(name)
            if limit and self._limit_reached(key, name, limit, rule, box):
                self._limited.append(name)
                continue                                     # counts as done – moving / deleting still happens
            try:
                result = action.run(replace(ctx, rule=replace(rule, params=rule.params_for(name))))
                log.info("[%s]   OK %s: %s", box.address, name, result)
                done.append(name)
                if name in LIMITED_ACTIONS:
                    try:
                        self.store.record_action(key, name)
                    except Exception as exc:  # noqa: BLE001 – the limit must never break processing
                        log.warning("Rate limit counter could not be updated: %s", exc)
            except Exception as exc:
                msg = f"action '{name}' failed: {exc}"
                if done:
                    msg += f" (already done: {', '.join(done)})"
                log.error("[%s]   FAILED %s", box.address, msg)
                return msg
        return None

    _limited: list[str] = []          # actions skipped by a rate limit for the current mail (reset per mail)

    def _limit_reached(self, key: str, name: str, limit: tuple[int, int], rule: Rule, box: Box) -> bool:
        """"At most <max> per <minutes> minutes" for this action of this rule (sliding window)."""
        max_count, minutes = limit
        try:
            used = self.store.count_actions(key, name, time.time() - minutes * 60)
        except Exception as exc:  # noqa: BLE001 – without the counter the action runs
            log.warning("Rate limit for %s could not be checked: %s", name, exc)
            return False
        if used < max_count:
            return False
        log.warning("[%s]   LIMIT %s skipped - limit of rule '%s' reached (%d of max. %d in %d min); the mail is still "
                    "moved", box.address, name, rule.name, used, max_count, minutes)
        return True

    def _finish(self, box: Box, mail: MailView, target: str, final_status: str, stats: RunStats,
                error: str | None = None, meta: dict | None = None) -> None:
        """Final step: move to a folder or delete, then store final_status.

        target is a folder path or one of the markers st.DELETE_SOFT / st.DELETE_HARD. A missing folder is created
        if create_missing_folders is on. A GraphError is only counted and logged – the stored state stays as it is;
        for ACTION_OK / ACTION_FAILED that means the step is retried in the next run (see _process, step 1), for a
        mail without a rule (nothing stored yet) the whole mail is looked at again. meta: extra columns to store
        (sender, subject … – only needed when nothing was stored for the mail before)."""
        try:
            if target == st.DELETE_SOFT:
                box.graph.delete_message(mail.id)
                final_status = st.DELETED if final_status == st.DONE else final_status
                log.info("[%s]   deleted: moved to 'Deleted Items'", box.address)
            elif target == st.DELETE_HARD:
                box.graph.permanent_delete_message(mail.id)
                final_status = st.DELETED if final_status == st.DONE else final_status
                log.info("[%s]   deleted permanently", box.address)
            else:
                folder_id = box.graph.resolve_folder(target, create=self.config.create_missing_folders)
                try:
                    box.graph.move_message(mail.id, folder_id)
                except GraphError as exc:
                    if exc.status not in (400, 404) or not hasattr(box.graph, "clear_folder_cache"):
                        raise
                    # the folder may have been renamed/deleted in Outlook since its ID was cached – look it up again
                    box.graph.clear_folder_cache()
                    folder_id = box.graph.resolve_folder(target, create=self.config.create_missing_folders)
                    box.graph.move_message(mail.id, folder_id)
                log.info("[%s]   moved to '%s'", box.address, target)
            self.store.set(mail.id, final_status, target=target, error=error, **(meta or {}))
        except GraphError as exc:
            stats.move_errors += 1
            log.error("[%s]   %s failed (will be retried in the next run): %s", box.address, _label(target), exc)

    # ------------------------------------------------------------ operations
    def requeue(self, message_id: str) -> None:
        """Put a mail back into the source folder and forget its state so it is processed again."""
        rec = self.store.get(message_id)
        if not rec:
            return
        if rec["status"] == st.ACTION_OK:
            raise ValueError("the actions succeeded, only the final step is pending – that happens automatically")
        if rec["status"] == st.DELETED and rec.get("target") == st.DELETE_HARD:
            raise ValueError("the mail was deleted permanently and cannot be processed again")
        box = self.box(self.config.mailbox_config(rec.get("mailbox")))
        moved_away = rec["status"] in (st.FAILED_MOVED, st.DONE, st.DELETED) or \
            (rec["status"] == st.NO_MATCH and rec.get("target"))
        if moved_away:
            box.graph.move_message(message_id, box.graph.resolve_folder(box.source))
        self.store.delete(message_id)
        log.info("[%s] Mail %s will be processed again in the next run", box.address, message_id)

    def inspect(self, mailbox: str, top: int = 50) -> dict:
        """Diagnostics: the newest mails in the source folder and how MailRouter sees each of them."""
        box = self.box(self.config.mailbox_config(mailbox))
        folder_id = box.graph.resolve_folder(box.source)
        since = self.since(box.address, create=False)
        scan = self.full_scan_pending(box.address)
        rules = self.reload_rules()
        rows = []
        for m in box.graph.list_recent(folder_id, top):
            rec = self.store.get(m["id"])
            sender, sender_name, source = extract_sender(m)
            received = m.get("receivedDateTime") or ""
            if rec:
                state = rec["status"]
            elif scan:
                state = "pending_full_scan"
            elif since and received < since:
                state = "before_start"
            else:
                state = "not_yet_processed"
            if not sender and rec and rec.get("sender"):
                sender, source = rec["sender"], "header (stored)"   # found via headers when it was processed
            preview = MailView(id=m["id"], sender=sender, sender_name=sender_name, sender_source=source,
                               subject=m.get("subject") or "", body="", received=received, raw=m,
                               inbox_tab=(m.get("inferenceClassification") or "").lower())
            would = rules.first_match(preview, box.address)  # subject/sender only – body is not loaded here
            rows.append({"id": m["id"], "received": received, "sender": preview.sender, "sender_name": sender_name,
                         "sender_source": source, "subject": preview.subject,
                         "tab": preview.inbox_tab, "state": state, "rule": rec["rule"] if rec else None,
                         "would_match": would.name if would else None, "error": rec["error"] if rec else None})
        return {"mailbox": box.address, "folder": box.source, "since": since, "full_scan": scan, "rows": rows}

    def simulate(self, mailbox: str, top: int = 25) -> dict:
        """Test run on the newest real mails of the source folder: which rule would match each of them – with the
        full body, headers and attachment names like a real run. Changes nothing (no actions, no moving, no state)."""
        box = self.box(self.config.mailbox_config(mailbox))
        folder_id = box.graph.resolve_folder(box.source)
        rules = self.reload_rules()
        rows = []
        for m in box.graph.list_recent(folder_id, top):
            row = {"id": m["id"], "received": m.get("receivedDateTime") or "", "subject": m.get("subject") or "",
                   "sender": "", "rule": None, "others": [], "actions": [], "target": None, "changes": "",
                   "state": None, "error": None}
            try:
                msg = box.graph.get_message(m["id"])
                mail = MailView.from_graph(msg)
                if not mail.sender and hasattr(box.graph, "get_headers"):
                    msg["internetMessageHeaders"] = box.graph.get_headers(m["id"])
                    mail = MailView.from_graph(msg)
                self._attach_loaders(mail, box)
                row["sender"], row["sender_name"], row["tab"] = mail.sender, mail.sender_name, mail.inbox_tab
                row["attachments"] = mail.has_attachments
                matches = [r for r in rules.rules if r.matches(mail, box.address)]
                rec = self.store.get(m["id"])
                row["state"] = rec["status"] if rec else None
                if matches:
                    first = matches[0]
                    row.update(rule=first.name, rule_id=first.id, others=[r.name for r in matches[1:]],
                               actions=first.actions,
                               target=(st.DELETE_HARD if first.delete_mode == "permanent" else st.DELETE_SOFT)
                               if first.deletes else first.target_for(mail),
                               changes=describe_changes(self.mark_changes(mail, first)))
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
            rows.append(row)
        return {"mailbox": box.address, "folder": box.source, "rows": rows, "rule_errors": rules.errors}

    def mail_text(self, mailbox: str, message_id: str, rule_name: str | None = None) -> dict:
        """4.17.1, Processed mails → "Text": the text of a mail exactly as the rules see it (Graph's text version,
        read live wherever the mail is now) and – if the rule that handled it has a search regex – the values the
        regex finds in it, with the time it took. Changes nothing."""
        import time as _time
        from .templating import search_named, search_text
        box = self.box(self.config.mailbox_config(mailbox))
        mail = MailView.from_graph(box.graph.get_message(message_id))
        out = {"subject": mail.subject, "sender": mail.sender, "body": mail.body, "rule": rule_name, "regex": None}
        rule = next((r for r in self.reload_rules().rules
                     if r.name == rule_name and (r.mailbox or "").lower() == box.address.lower()), None)
        pattern = str(rule.params.get("search_regex") or "") if rule else ""
        if pattern:
            where = str(rule.params.get("search_regex_in") or "body")
            saferegex.reset_timeouts()
            started = _time.monotonic()
            values = search_named(pattern, search_text(mail, where))
            out["regex"] = {"where": where, "values": list(values.items()),
                            "matched": any(values.values()), "seconds": round(_time.monotonic() - started, 3),
                            "timeout": "; ".join(saferegex.last_timeouts()) or None}
        return out

    def _notify_error(self, mail: MailView, rule: Rule, error: str, box: Box) -> None:
        """Teams card about a failed action to error_notification_webhook (a URL or the name of a configured
        Teams webhook) – if one is set. Failures here are only logged."""
        from .actions.teams import resolve_url
        url = resolve_url(self.config.error_notification_webhook or "", self.config.teams_webhooks)
        if not url:
            return
        try:
            card = adaptive_card(f"⚠️ {app_name()}: action failed", error,
                                 [("Mailbox", box.address), ("Rule", rule.name), ("From", mail.sender),
                                  ("Subject", mail.subject)], mail_link(mail, box.address) or None)
            post_card(self.http, url, card, self.config.http_timeout_seconds)
        except Exception as exc:
            log.warning("Error notification could not be sent: %s", exc)


def describe_changes(changes: dict) -> str:
    """Readable text of mark_changes() for the log and the simulation ("marked as read; flagged, due …")."""
    parts = []
    if changes.get("isRead"):
        parts.append("marked as read")
    if changes.get("categories"):
        parts.append("categories " + ", ".join(changes["categories"]))
    if changes.get("importance"):
        parts.append(f"importance {changes['importance']}")
    if changes.get("flag"):
        due = changes["flag"].get("dueDateTime")
        parts.append(f"flagged, due {due['dateTime'][:10]}" if due else "flagged")
    return "; ".join(parts)


def _label(target: str) -> str:
    """A target for messages: folder path as is, a delete marker ("::deleted …") without the leading colons."""
    return target.lstrip(":") if target.startswith("::") else target
