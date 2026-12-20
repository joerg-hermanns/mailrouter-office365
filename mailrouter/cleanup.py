"""Folder clean-up: delete mails older than N days from chosen folders, per mailbox.

The list of folders is kept in folder_cleanup.json next to the rules file:

    {"version": 2, "run_hour": 3, "entries": [
        {"id": "…", "no": 10, "mailbox": "box@x.de", "folder": "Inbox/Monitoring", "days": 30,
         "mode": "trash", "subfolders": false, "active": true}]}

"no" is the running number inside the mailbox: the folders of a mailbox are cleaned up in this order (3.3).

The job runs once a day (at run_hour, container time) from the worker thread and can be started from the web UI,
also as a preview that only counts. Age = received time of the mail.

Deleting uses Graph JSON batching (GraphClient.delete_messages). "trash" moves to Deleted Items, "permanent" purges
(not recoverable by the user). The day of the last automatic run and the last HISTORY_KEEP runs (shown in the web
UI) are kept in the meta table of the state database.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import numbering

log = logging.getLogger(__name__)

FILE_NAME = "folder_cleanup.json"
VERSION = 2                    # 2 (3.3): running number per mailbox
MODES = {"trash": "move to Deleted Items (recoverable)", "permanent": "delete permanently"}
DAYS_MIN, DAYS_MAX = 1, 3650
DEFAULT_RUN_HOUR = 3
# per folder entry (subfolders included) and run – a huge backlog is worked off over several days / button presses
MAX_PER_FOLDER = 5000
HISTORY_META = "folder_cleanup_history"
LAST_DAY_META = "folder_cleanup_last_day"
HISTORY_KEEP = 20


def cleanup_path(config) -> Path:
    """folder_cleanup.json lives next to the rules file (data folder)."""
    return Path(config.rules_file).parent / FILE_NAME


# ------------------------------------------------------------------ entries
def new_entry() -> dict:
    """An empty folder entry with defaults (90 days, to Deleted Items, without subfolders, inactive – switched on by hand after a look at the preview)."""
    return {"id": uuid.uuid4().hex[:12], "no": None, "mailbox": "", "folder": "", "days": 90, "mode": "trash",
            "subfolders": False, "active": False}


def normalize_entry(raw: dict) -> dict:
    """Entry from the file or the web form -> clean dict with all keys. Never raises: invalid values are kept in a
    form validate_entry() reports (days 0, unknown mode)."""
    e = new_entry()
    e["id"] = str(raw.get("id") or e["id"])
    e["no"] = _number(raw.get("no"))
    e["mailbox"] = str(raw.get("mailbox") or "").strip().lower()
    e["folder"] = str(raw.get("folder") or "").strip().strip("/")
    try:
        e["days"] = int(str(raw.get("days", 90)).strip())
    except ValueError:
        e["days"] = 0                                      # reported by validate_entry
    mode = str(raw.get("mode") or "trash").strip().lower()
    e["mode"] = mode if mode in MODES else mode or "trash"
    e["subfolders"] = _bool(raw.get("subfolders", False))
    e["active"] = _bool(raw.get("active", True))
    return e


def _number(v) -> int | None:
    if isinstance(v, bool):
        return None
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 10**9 else None


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "x")


def validate_entry(e: dict, known_mailboxes: list[str] | None = None) -> list[str]:
    """Problems of a normalized entry (empty list = ok); known_mailboxes=None skips the mailbox check."""
    problems = []
    if not e.get("mailbox"):
        problems.append("no mailbox selected")
    elif known_mailboxes is not None and e["mailbox"] not in {m.lower() for m in known_mailboxes}:
        problems.append(f"mailbox {e['mailbox']} is not configured")
    if not e.get("folder"):
        problems.append("no folder selected")
    if not (DAYS_MIN <= int(e.get("days") or 0) <= DAYS_MAX):
        problems.append(f"age must be between {DAYS_MIN} and {DAYS_MAX} days")
    if e.get("mode") not in MODES:
        problems.append(f"unknown mode {e.get('mode')!r}")
    return problems


def load(path: Path) -> dict:
    """folder_cleanup.json with defaults ({"version", "run_hour", "entries"}); a missing file is an empty list.
    A file without "version" counts as version 1 (before the running numbers)."""
    data = {"version": VERSION, "run_hour": DEFAULT_RUN_HOUR, "entries": []}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8") or "{}")
        data["version"] = raw.get("version", 1) if isinstance(raw.get("version"), int) else 1
        data["run_hour"] = _hour(raw.get("run_hour", DEFAULT_RUN_HOUR))
        data["entries"] = [normalize_entry(e) for e in raw.get("entries", []) if isinstance(e, dict)]
    return data


def _hour(v) -> int:
    try:
        h = int(v)
    except (TypeError, ValueError):
        return DEFAULT_RUN_HOUR
    return h if 0 <= h <= 23 else DEFAULT_RUN_HOUR


def save(path: Path, data: dict) -> None:
    """Write the file atomically (temp file in the same folder + os.replace), always as the current VERSION."""
    out = {"version": VERSION, "run_hour": _hour(data.get("run_hour")),
           "entries": [normalize_entry(e) for e in data.get("entries", [])]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".cleanup-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def sort_key(e: dict):
    """Inside a mailbox: by running number; without one (not yet numbered) by folder name, after the numbered."""
    no = e.get("no")
    return (e.get("mailbox", ""), no if isinstance(no, int) else 10**12, e.get("folder", "").lower())


def next_number(entries: list[dict], mailbox: str, start: int = numbering.DEFAULT_START,
                step: int = numbering.DEFAULT_STEP) -> int:
    return numbering.next_number(entries, mailbox, "no", start, step)


def renumber(entries: list[dict], start_step: numbering.StartStep = numbering.defaults,
             mailboxes: list[str] | None = None) -> int:
    """Number the folders of every mailbox (or only of `mailboxes`) in their current order."""
    return numbering.renumber(entries, "no", start_step, mailboxes,
                              tiebreak=lambda e: e.get("folder", "").lower())


def migrate_numbering(path: Path, start_step: numbering.StartStep = numbering.defaults) -> int:
    """3.3: clean-up folders have a running number. Once (file < version 2): the folders of every mailbox are
    numbered in their previous order (by folder name). Returns the number of numbered entries."""
    if not path.exists():
        return 0
    data = load(path)
    if data["version"] >= VERSION:
        return 0
    n = renumber(data["entries"], start_step)
    save(path, data)
    return n


# --------------------------------------------------------------------- runs
@dataclass
class FolderResult:
    """Result of one folder entry in one run (also stored in the run history, hence a plain dataclass)."""
    entry_id: str
    mailbox: str
    folder: str
    days: int
    mode: str
    found: int = 0
    deleted: int = 0
    failed: int = 0
    folders: int = 0
    more: bool = False             # limit per run reached – the rest follows in the next run
    error: str | None = None
    errors: list[str] = field(default_factory=list)

    def summary(self, dry_run: bool) -> str:
        if self.error:
            return f"error: {self.error}"
        if dry_run:
            s = f"{self.found} mail(s) would be deleted"
        else:
            s = f"{self.deleted} deleted" + (f", {self.failed} failed" if self.failed else "")
        if self.folders > 1:
            s += f" (in {self.folders} folders)"
        if self.more:
            s += f" – limit of {MAX_PER_FOLDER} reached, more follow in the next run"
        return s


@dataclass
class CleanupRun:
    """One clean-up run (scheduled, button or preview) with the results of all its folder entries."""
    started: str
    trigger: str
    dry_run: bool = False
    finished: str | None = None
    results: list[FolderResult] = field(default_factory=list)
    error: str | None = None

    @property
    def total_found(self) -> int:
        return sum(r.found for r in self.results)

    @property
    def total_deleted(self) -> int:
        return sum(r.deleted for r in self.results)

    @property
    def total_failed(self) -> int:
        return sum(r.failed for r in self.results) + sum(1 for r in self.results if r.error)

    def summary(self) -> str:
        if self.error:
            return f"error: {self.error}"
        if not self.results:
            return "no active folders"
        if self.dry_run:
            s = f"preview: {self.total_found} mail(s) in {len(self.results)} folder entries would be deleted"
        else:
            s = f"{self.total_deleted} mail(s) deleted in {len(self.results)} folder entries"
        return s + (f", {self.total_failed} problem(s)" if self.total_failed else "")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "CleanupRun":
        results = [FolderResult(**r) for r in d.get("results", [])]
        return cls(started=d["started"], trigger=d.get("trigger", ""), dry_run=d.get("dry_run", False),
                   finished=d.get("finished"), results=results, error=d.get("error"))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FolderCleaner:
    """Runs the folder clean-up. Created by the worker; `mailboxes` are the configured mailbox addresses (their
    order is the group order of the run, entries of other mailboxes are skipped as "not configured")."""

    def __init__(self, graph, store, path: Path, mailboxes: list[str], max_per_folder: int = MAX_PER_FOLDER):
        self.graph = graph
        self.store = store
        self.path = path
        self.mailboxes = mailboxes
        self.max_per_folder = max_per_folder

    # ----------------------------------------------------------- schedule
    def is_due(self, now_local: datetime | None = None) -> bool:
        """Due once per calendar day (container time) from run_hour on – also catches up after a downtime.

        The very first time (no run recorded yet) nothing happens right away: the first automatic run is at the next
        run_hour, so freshly added folders can be checked with 'Preview' first."""
        now_local = now_local or datetime.now().astimezone()
        data = load(self.path)
        if not any(e["active"] for e in data["entries"]):
            return False
        last = self.store.get_meta(LAST_DAY_META)
        if not last:
            first = now_local.date() if now_local.hour < data["run_hour"] else now_local.date() + timedelta(days=1)
            self.store.set_meta(LAST_DAY_META, (first - timedelta(days=1)).isoformat())
            log.info("Folder clean-up: first automatic run on %s at %02d:00", first, data["run_hour"])
            return False
        if now_local.hour < data["run_hour"]:
            return False
        return last != now_local.date().isoformat()

    def next_run(self, now_local: datetime | None = None) -> datetime | None:
        """When the next automatic run happens (for the web UI); None if no folder is active."""
        now_local = now_local or datetime.now().astimezone()
        data = load(self.path)
        if not any(e["active"] for e in data["entries"]):
            return None
        last = self.store.get_meta(LAST_DAY_META)
        today = now_local.replace(hour=data["run_hour"], minute=0, second=0, microsecond=0)
        done_today = bool(last) and last >= now_local.date().isoformat()
        if done_today:
            return today + timedelta(days=1)
        if now_local < today:
            return today
        return now_local if last else today + timedelta(days=1)   # catching up now / very first time: tomorrow

    def mark_done(self, now_local: datetime | None = None) -> None:
        """Remember that today's automatic run happened (called by the worker after a scheduled run)."""
        now_local = now_local or datetime.now().astimezone()
        self.store.set_meta(LAST_DAY_META, now_local.date().isoformat())

    def history(self) -> list[CleanupRun]:
        """The last runs, newest first ([] if the stored history is unreadable)."""
        raw = self.store.get_meta(HISTORY_META)
        try:
            return [CleanupRun.from_dict(d) for d in json.loads(raw)] if raw else []
        except (ValueError, TypeError, KeyError):
            return []

    def _remember(self, run: CleanupRun) -> None:
        runs = [run.to_dict()] + [r.to_dict() for r in self.history()]
        self.store.set_meta(HISTORY_META, json.dumps(runs[:HISTORY_KEEP], ensure_ascii=False))

    # ---------------------------------------------------------------- run
    def run(self, dry_run: bool = False, trigger: str = "schedule", entry_id: str | None = None) -> CleanupRun:
        """Clean up all active entries (or only `entry_id` – then also an inactive one, started by hand).
        dry_run only counts. Never raises: errors end up in the result, which is added to the history."""
        run = CleanupRun(started=datetime.now(timezone.utc).isoformat(timespec="seconds"), trigger=trigger,
                         dry_run=dry_run)
        try:
            entries = load(self.path)["entries"]
            if entry_id:
                entries = [e for e in entries if e["id"] == entry_id]
            else:
                entries = [e for e in entries if e["active"]]
            rank = {m.lower(): i for i, m in enumerate(self.mailboxes)}     # group order = mailbox order
            for e in sorted(entries, key=lambda e: (rank.get(e.get("mailbox", ""), len(rank)), sort_key(e))):
                run.results.append(self._run_entry(e, dry_run))
        except Exception as exc:              # e.g. broken JSON file
            log.exception("Folder clean-up failed: %s", exc)
            run.error = str(exc)
        run.finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        log.info("Folder clean-up%s finished: %s", " (preview)" if dry_run else "", run.summary())
        self._remember(run)
        return run

    def _run_entry(self, e: dict, dry_run: bool) -> FolderResult:
        """One folder entry: find mails received before now - days (optionally in all subfolders), at most
        max_per_folder per run, and delete them in batches."""
        res = FolderResult(entry_id=e["id"], mailbox=e["mailbox"], folder=e["folder"], days=e["days"], mode=e["mode"])
        problems = validate_entry(e, self.mailboxes)
        if problems:
            res.error = "; ".join(problems)
            log.warning("[%s] Clean-up of '%s' skipped: %s", e["mailbox"], e["folder"], res.error)
            return res
        g = self.graph.for_mailbox(e["mailbox"])
        cutoff = _iso(datetime.now(timezone.utc) - timedelta(days=e["days"]))
        try:
            root = g.resolve_folder(e["folder"], create=False)
            folder_ids = [root] + (g.list_subfolder_ids(root) if e["subfolders"] else [])
            res.folders = len(folder_ids)
            ids: list[str] = []
            for fid in folder_ids:
                for m in g.list_messages_before(fid, cutoff):
                    if len(ids) >= self.max_per_folder:
                        res.more = True
                        break
                    ids.append(m["id"])
                if res.more:
                    break
            res.found = len(ids)
            if ids and not dry_run:
                res.deleted, res.errors = g.delete_messages(ids, permanent=e["mode"] == "permanent")
                res.failed = len(ids) - res.deleted
                res.errors = res.errors[:10]
        except Exception as exc:
            res.error = str(exc)
            log.error("[%s] Clean-up of '%s' failed: %s", e["mailbox"], e["folder"], exc)
            return res
        if dry_run:
            log.info("[%s] Clean-up preview '%s' (older than %d days): %s", e["mailbox"], e["folder"], e["days"],
                     res.summary(True))
        elif res.found:
            log.info("[%s] Clean-up '%s' (older than %d days, %s): %s", e["mailbox"], e["folder"], e["days"],
                     e["mode"], res.summary(False))
            for err in res.errors:
                log.warning("[%s] Clean-up '%s': %s", e["mailbox"], e["folder"], err)
        return res
