"""Processing state per message (SQLite) – the state database (config: state_db, default mailrouter_state.sqlite).

Prevents double processing: if the actions succeeded but moving/deleting failed,
the next run only retries that last step – the actions (e.g. sending a mail) never run twice.

Tables:
  messages    one row per mail ever looked at, keyed by its immutable Graph message ID: mailbox, subject, sender,
              matching rule, status (see the constants below), target folder (or a DELETE_* marker), last error,
              number of unexpected errors (attempts), updated_at (UTC ISO). This is the processing history shown in
              the web UI; finished rows are purged after retention_days (purge), pending ones are kept.
  rule_stats  hits / failures per rule and local day – kept STATS_KEEP_DAYS, independent of the history.
  action_log  one row per executed rate-limited action (rule id, action, time) – for "at most N per M minutes".
  run_log     one row per worker run (duration, mails, failures, Graph throttling) – dashboard, kept RUN_LOG_DAYS.
  meta        small key/value store for other modules (e.g. catch-up floors of the processor, folder clean-up
              history, last status mail, Message Router and system check results).

Used by the processor and worker (writing) and the web UI / monitoring / status mail (reading). Each thread opens
its own StateStore; WAL mode lets the web UI read while the worker writes.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

# status values
NO_MATCH = "no_match"            # no rule matched
LOOP = "loop_ignored"            # sent by a MailRouter (header X-MailRouter) – ignored, stays where it is
ACTION_OK = "action_ok"          # actions succeeded, moving/deleting still pending
ACTION_FAILED = "action_failed"  # an action failed, moving to the error folder still pending
DONE = "done"                    # succeeded + moved to the target folder
DELETED = "deleted"              # succeeded + deleted
FAILED_MOVED = "failed_moved"    # failed + moved to the error folder
ERROR = "error"                  # unexpected error while reading/processing (retried a few times)
MAX_ATTEMPTS = 3                 # after this many unexpected errors a mail is left alone

# target markers for deletion (instead of a folder path)
DELETE_SOFT = "::deleted (Deleted Items)"
DELETE_HARD = "::permanently deleted"
# states that may be removed by the retention clean-up (everything except a pending move/delete)
PURGEABLE = ("no_match", "loop_ignored", "done", "deleted", "failed_moved", "error")

_LEGACY_TARGETS = {"::gelöscht (Gelöschte Elemente)": DELETE_SOFT, "::endgültig gelöscht": DELETE_HARD}


def normalize_target(target: str | None) -> str | None:
    """Translate delete markers written by earlier (German) versions."""
    return _LEGACY_TARGETS.get(target, target) if target else target

KEYS = ["message_id", "mailbox", "internet_id", "subject", "sender", "rule", "status", "target", "error", "updated_at",
        "attempts", "sender_name", "match_label"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class StateStore:
    """Access to the state database. Creates the tables and migrates old files on open; every write commits."""

    def __init__(self, path: Path | str):
        # check_same_thread=False: worker thread and web server use their own instances,
        # WAL allows reading (web) while the worker writes.
        self.conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                message_id   TEXT PRIMARY KEY,
                internet_id  TEXT,
                subject      TEXT,
                sender       TEXT,
                rule         TEXT,
                status       TEXT NOT NULL,
                target       TEXT,
                error        TEXT,
                updated_at   TEXT NOT NULL
            )""")
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(messages)")}
        if "mailbox" not in cols:  # migration from version 1.0 (single mailbox)
            self.conn.execute("ALTER TABLE messages ADD COLUMN mailbox TEXT")
        if "sender_name" not in cols:  # migration from version 2.4
            self.conn.execute("ALTER TABLE messages ADD COLUMN sender_name TEXT")
        if "match_label" not in cols:  # migration from version 4.13 – labels of the sub-rules that matched
            self.conn.execute("ALTER TABLE messages ADD COLUMN match_label TEXT")
        if "attempts" not in cols:  # migration from version 2.0
            self.conn.execute("ALTER TABLE messages ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_messages_updated ON messages(updated_at)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        # hits per rule and day – kept independent of the processing history (which is purged after N days)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS rule_stats (
                rule_id  TEXT NOT NULL,
                day      TEXT NOT NULL,
                hits     INTEGER NOT NULL DEFAULT 0,
                failed   INTEGER NOT NULL DEFAULT 0,
                last_hit TEXT,
                PRIMARY KEY (rule_id, day)
            )""")
        # when a rule last ran an action (send_mail, forward …) – for the rate limits per rule
        self.conn.execute("CREATE TABLE IF NOT EXISTS action_log (rule_id TEXT NOT NULL, action TEXT NOT NULL, "
                          "ts REAL NOT NULL)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_action_log ON action_log(rule_id, action, ts)")
        # one row per run: duration, mails, Graph throttling (HTTP 429) – dashboard, kept RUN_LOG_DAYS days
        self.conn.execute("CREATE TABLE IF NOT EXISTS run_log (ts REAL NOT NULL, duration REAL NOT NULL, "
                          "checked INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, "
                          "throttled INTEGER NOT NULL DEFAULT 0, error INTEGER NOT NULL DEFAULT 0, "
                          "dry_run INTEGER NOT NULL DEFAULT 0)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_run_log ON run_log(ts)")
        self.conn.commit()

    # ------------------------------------------------------------ rate limits
    def record_action(self, rule_id: str, action: str, ts: float | None = None) -> None:
        """Note that a rule ran a rate-limited action now (or at `ts`, epoch seconds)."""
        import time
        self.conn.execute("INSERT INTO action_log (rule_id, action, ts) VALUES (?, ?, ?)",
                          (rule_id, action, time.time() if ts is None else ts))
        self.conn.commit()

    def count_actions(self, rule_id: str, action: str, since: float) -> int:
        """How often the rule ran this action since `since` (epoch seconds) – the sliding rate-limit window."""
        return self.conn.execute("SELECT COUNT(*) FROM action_log WHERE rule_id = ? AND action = ? AND ts >= ?",
                                 (rule_id, action, since)).fetchone()[0]

    def purge_action_log(self, older_than: float) -> int:
        cur = self.conn.execute("DELETE FROM action_log WHERE ts < ?", (older_than,))
        self.conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------ rule stats
    STATS_KEEP_DAYS = 400

    def record_hit(self, rule_id: str, failed: bool = False, when: datetime | None = None) -> None:
        """Count one match of a rule on the local day of `when` (default now); failed = its actions failed."""
        when = when or datetime.now(timezone.utc)
        self.conn.execute("""
            INSERT INTO rule_stats (rule_id, day, hits, failed, last_hit) VALUES (?, ?, 1, ?, ?)
            ON CONFLICT(rule_id, day) DO UPDATE SET hits = hits + 1, failed = failed + excluded.failed,
                                                    last_hit = excluded.last_hit
        """, (rule_id, when.astimezone().date().isoformat(), 1 if failed else 0, when.isoformat(timespec="seconds")))
        self.conn.commit()

    def rule_stats(self, days: int = 30, today: str | None = None) -> dict[str, dict]:
        """{rule_id: {"hits": n, "failed": n (last `days` days), "total": n (all kept days), "last_hit": iso}}"""
        from datetime import date, timedelta
        start = ((date.fromisoformat(today) if today else datetime.now().astimezone().date())
                 - timedelta(days=days - 1)).isoformat()
        out: dict[str, dict] = {}
        for rid, hits, failed, total, last in self.conn.execute("""
                SELECT rule_id, SUM(CASE WHEN day >= ? THEN hits ELSE 0 END),
                       SUM(CASE WHEN day >= ? THEN failed ELSE 0 END), SUM(hits), MAX(last_hit)
                FROM rule_stats GROUP BY rule_id""", (start, start)):
            out[rid] = {"hits": hits or 0, "failed": failed or 0, "total": total or 0, "last_hit": last}
        return out

    def rule_hits_per_day(self, days: int = 30) -> dict[str, int]:
        from datetime import timedelta
        start = (datetime.now().astimezone().date() - timedelta(days=days - 1)).isoformat()
        return dict(self.conn.execute("SELECT day, SUM(hits) FROM rule_stats WHERE day >= ? GROUP BY day ORDER BY day",
                                      (start,)).fetchall())

    def purge_rule_stats(self) -> int:
        from datetime import timedelta
        cutoff = (datetime.now().astimezone().date() - timedelta(days=self.STATS_KEEP_DAYS)).isoformat()
        cur = self.conn.execute("DELETE FROM rule_stats WHERE day < ?", (cutoff,))
        self.conn.commit()
        return cur.rowcount

    def rule_hits_by_day(self, days: int = 14) -> dict[str, dict[str, int]]:
        """{rule_id: {day: hits}} for the last `days` days (dashboard: small trend per rule)."""
        from datetime import timedelta
        start = (datetime.now().astimezone().date() - timedelta(days=days - 1)).isoformat()
        out: dict[str, dict[str, int]] = {}
        for rid, day, hits in self.conn.execute("SELECT rule_id, day, hits FROM rule_stats WHERE day >= ?", (start,)):
            out.setdefault(rid, {})[day] = hits
        return out

    def hits_between(self, first_day: str, last_day: str) -> tuple[int, int]:
        """(hits, failed) of all rules from first_day to last_day (inclusive, local dates)."""
        hits, failed = self.conn.execute("SELECT SUM(hits), SUM(failed) FROM rule_stats WHERE day >= ? AND day <= ?",
                                         (first_day, last_day)).fetchone()
        return hits or 0, failed or 0

    # ------------------------------------------------------------ run log
    RUN_LOG_DAYS = 30

    def record_run(self, ts: float, duration: float, checked: int = 0, failed: int = 0, throttled: int = 0,
                   error: bool = False, dry_run: bool = False) -> None:
        self.conn.execute("INSERT INTO run_log (ts, duration, checked, failed, throttled, error, dry_run) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (ts, duration, checked, failed, throttled, 1 if error else 0, 1 if dry_run else 0))
        self.conn.commit()

    def runs_since(self, since: float) -> list[dict]:
        keys = ("ts", "duration", "checked", "failed", "throttled", "error", "dry_run")
        return [dict(zip(keys, r)) for r in self.conn.execute(
            f"SELECT {', '.join(keys)} FROM run_log WHERE ts >= ? ORDER BY ts", (since,))]

    def purge_run_log(self, now: float | None = None) -> int:
        import time
        cur = self.conn.execute("DELETE FROM run_log WHERE ts < ?",
                                ((now or time.time()) - self.RUN_LOG_DAYS * 86400,))
        self.conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------ dashboard
    def counts_between(self, start_iso: str, end_iso: str) -> dict[str, int]:
        """{status: n} of the history rows changed in [start_iso, end_iso)."""
        return dict(self.conn.execute("SELECT status, COUNT(*) FROM messages WHERE updated_at >= ? AND updated_at < ? "
                                      "GROUP BY status", (start_iso, end_iso)).fetchall())

    def no_match_senders(self, since_iso: str, limit: int = 10) -> list[dict]:
        """The senders whose mails most often matched no rule (per mailbox), with the latest subject."""
        rows = self.conn.execute("""
            SELECT lower(sender) AS s, lower(COALESCE(mailbox, '')) AS m, COUNT(*), MAX(updated_at), MAX(sender_name),
                   (SELECT subject FROM messages x WHERE x.status = ? AND lower(x.sender) = lower(messages.sender)
                    AND lower(COALESCE(x.mailbox, '')) = lower(COALESCE(messages.mailbox, ''))
                    ORDER BY x.updated_at DESC LIMIT 1)
            FROM messages WHERE status = ? AND updated_at >= ? AND COALESCE(sender, '') <> ''
            GROUP BY s, m ORDER BY 3 DESC, 4 DESC LIMIT ?""", (NO_MATCH, NO_MATCH, since_iso, limit)).fetchall()
        return [{"sender": s, "mailbox": m, "count": n, "last": last, "sender_name": name or "", "subject": subj or ""}
                for s, m, n, last, name, subj in rows]

    def mailbox_activity(self, since_iso: str) -> dict[str, dict]:
        """{mailbox: {"done", "failed", "no_match", "total" (since since_iso), "last" (latest entry at all)}}"""
        out: dict[str, dict] = {}
        for m, done, failed, nomatch, total, last in self.conn.execute(f"""
                SELECT lower(COALESCE(mailbox, '')),
                       SUM(CASE WHEN updated_at >= ? AND status IN ('{DONE}', '{DELETED}') THEN 1 ELSE 0 END),
                       SUM(CASE WHEN updated_at >= ? AND status IN ('{FAILED_MOVED}', '{ACTION_FAILED}', '{ERROR}')
                           THEN 1 ELSE 0 END),
                       SUM(CASE WHEN updated_at >= ? AND status = '{NO_MATCH}' THEN 1 ELSE 0 END),
                       SUM(CASE WHEN updated_at >= ? THEN 1 ELSE 0 END), MAX(updated_at)
                FROM messages GROUP BY 1""", (since_iso,) * 4):
            out[m] = {"done": done or 0, "failed": failed or 0, "no_match": nomatch or 0, "total": total or 0,
                      "last": last}
        return out

    def processed_times(self, since_iso: str) -> list[str]:
        """updated_at of the mails processed since since_iso (heat map: when do the mails come in)."""
        return [r[0] for r in self.conn.execute(
            f"SELECT updated_at FROM messages WHERE updated_at >= ? AND status IN "
            f"('{DONE}', '{DELETED}', '{FAILED_MOVED}', '{NO_MATCH}')", (since_iso,))]

    def action_counts(self, since: float) -> dict[str, int]:
        """{action: n} run since the given time (time.time()) – kept at most 7 days (rate limit window)."""
        return dict(self.conn.execute("SELECT action, COUNT(*) FROM action_log WHERE ts >= ? GROUP BY action",
                                      (since,)).fetchall())

    def get(self, message_id: str) -> dict | None:
        """The history row of a mail as a dict (KEYS), or None if the mail was never seen."""
        row = self.conn.execute(f"SELECT {', '.join(KEYS)} FROM messages WHERE message_id = ?",
                                (message_id,)).fetchone()
        if not row:
            return None
        rec = dict(zip(KEYS, row))
        rec["target"] = normalize_target(rec["target"])
        return rec

    def set(self, message_id: str, status: str, *, mailbox: str | None = None, internet_id: str | None = None,
            subject: str | None = None, sender: str | None = None, rule: str | None = None,
            target: str | None = None, error: str | None = None, sender_name: str | None = None,
            match_label: str | None = None) -> None:
        """Insert or update a mail's row. Values passed as None keep the stored ones (COALESCE) – except
        `error`, which is always replaced, so a success clears an earlier error."""
        self.conn.execute("""
            INSERT INTO messages (message_id, mailbox, internet_id, subject, sender, rule, status, target, error,
                                  updated_at, sender_name, match_label)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                match_label = COALESCE(excluded.match_label, messages.match_label),
                sender_name = COALESCE(excluded.sender_name, messages.sender_name),
                mailbox     = COALESCE(excluded.mailbox, messages.mailbox),
                internet_id = COALESCE(excluded.internet_id, messages.internet_id),
                subject     = COALESCE(excluded.subject, messages.subject),
                sender      = COALESCE(excluded.sender, messages.sender),
                rule        = COALESCE(excluded.rule, messages.rule),
                status      = excluded.status,
                target      = COALESCE(excluded.target, messages.target),
                error       = excluded.error,
                updated_at  = excluded.updated_at
        """, (message_id, mailbox, internet_id, subject, sender, rule, status, target, error, _now(), sender_name,
              match_label))
        self.conn.commit()

    def record_error(self, message_id: str, mailbox: str, error: str) -> int:
        """Remember an unexpected error for a mail; returns the number of attempts so far."""
        self.conn.execute("""
            INSERT INTO messages (message_id, mailbox, status, error, updated_at, attempts)
            VALUES (?, ?, ?, ?, ?, 1)
            ON CONFLICT(message_id) DO UPDATE SET
                status = excluded.status, error = excluded.error, updated_at = excluded.updated_at,
                attempts = CASE WHEN messages.status = excluded.status THEN messages.attempts + 1 ELSE 1 END
        """, (message_id, mailbox, ERROR, error[:1000], _now()))
        self.conn.commit()
        return self.conn.execute("SELECT attempts FROM messages WHERE message_id = ?", (message_id,)).fetchone()[0]

    def purge(self, cutoff_iso: str) -> int:
        """Delete finished entries last changed before the cutoff. Pending entries (move/delete still to do)
        are kept regardless of their age."""
        cur = self.conn.execute(
            f"DELETE FROM messages WHERE updated_at < ? AND status IN ({','.join('?' * len(PURGEABLE))})",
            (cutoff_iso, *PURGEABLE))
        self.conn.commit()
        return cur.rowcount

    def compact(self) -> None:
        """Give freed space back to the file system (VACUUM) and shrink the WAL file."""
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.execute("VACUUM")
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def info(self) -> dict:
        """Size and age of the processing history (for the settings page)."""
        count, oldest = self.conn.execute("SELECT COUNT(*), MIN(updated_at) FROM messages").fetchone()
        path = Path(self.conn.execute("PRAGMA database_list").fetchone()[2] or "")
        size = sum(p.stat().st_size for p in (path, Path(f"{path}-wal")) if path.name and p.exists())
        return {"count": count, "oldest": oldest, "size_bytes": size}

    def clear_no_match(self) -> int:
        """Forget all "no rule matched" rows – those mails are evaluated again on the next run."""
        cur = self.conn.execute("DELETE FROM messages WHERE status = ?", (NO_MATCH,))
        self.conn.commit()
        return cur.rowcount

    def get_meta(self, key: str) -> str | None:
        """A value of the meta key/value table (None if missing)."""
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.conn.commit()

    def meta_with_prefix(self, prefix: str) -> dict[str, str]:
        """All meta keys starting with prefix -> value (e.g. the watch states "watch:<rule id>")."""
        return dict(self.conn.execute("SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?",
                                      (len(prefix), prefix)).fetchall())

    def delete_meta(self, key: str) -> None:
        self.conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        self.conn.commit()

    def last_processed_at(self) -> str | None:
        """updated_at of the newest mail MailRouter finished (with or without a rule) – None if there is none."""
        row = self.conn.execute(f"SELECT MAX(updated_at) FROM messages WHERE status IN "
                                f"('{DONE}', '{DELETED}', '{FAILED_MOVED}', '{NO_MATCH}')").fetchone()
        return row[0] if row and row[0] else None

    def delete(self, message_id: str) -> None:
        """Forget one mail – it is evaluated again as if it were new."""
        self.conn.execute("DELETE FROM messages WHERE message_id = ?", (message_id,))
        self.conn.commit()

    def counts(self, since_iso: str | None = None) -> dict[str, int]:
        """{status: n} of the whole history, or of the rows changed since since_iso."""
        sql, args = "SELECT status, COUNT(*) FROM messages", []
        if since_iso:
            sql += " WHERE updated_at >= ?"
            args.append(since_iso)
        return dict(self.conn.execute(sql + " GROUP BY status", args).fetchall())

    def search(self, status: str | None = None, text: str | None = None, limit: int = 100, offset: int = 0,
               mailbox: str | None = None, mailboxes: list[str] | None = None) -> tuple[list[dict], int]:
        """One page of the history, newest first: (rows, total number of matching rows).

        status / mailbox / text filter; text is a substring search in subject, sender, rule and error.
        mailboxes: restrict to these mailboxes (None = no restriction, [] = nothing) – used for users who may only
        see their own mailboxes."""
        where, args = [], []
        if status:
            where.append("status = ?")
            args.append(status)
        if mailbox:
            where.append("lower(mailbox) = lower(?)")
            args.append(mailbox)
        if mailboxes is not None:
            if not mailboxes:
                where.append("0")
            else:
                where.append(f"lower(mailbox) IN ({', '.join('?' * len(mailboxes))})")
                args.extend(m.lower() for m in mailboxes)
        if text:
            where.append("(subject LIKE ? OR sender LIKE ? OR sender_name LIKE ? OR rule LIKE ? OR error LIKE ? "
                         "OR match_label LIKE ?)")
            args.extend([f"%{text}%"] * 6)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.conn.execute(f"SELECT COUNT(*) FROM messages{clause}", args).fetchone()[0]
        rows = self.conn.execute(
            f"SELECT {', '.join(KEYS)} FROM messages{clause} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            [*args, limit, offset]).fetchall()
        out = [dict(zip(KEYS, r)) for r in rows]
        for rec in out:
            rec["target"] = normalize_target(rec["target"])
        return out, total

    def recent(self, limit: int = 50) -> list[dict]:
        return self.search(limit=limit)[0]
