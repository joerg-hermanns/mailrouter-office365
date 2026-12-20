"""Deduplicator (4.4.0): keep only the newest few of similar mails in a folder, move the rest to another folder.

Status and error mails often arrive many times in a short time ("Backup job 4711 failed at 03:12", "… 4712 failed at
03:41"). A dedup entry looks at the mails of one folder received in the last `days` days, puts similar mails into
groups and leaves only the newest `keep` mails of every group in the folder; the others are moved to `target`.
Nothing is deleted, and the read state is not touched.

The entries are kept in dedup.json next to the rules file:

    {"version": 1, "entries": [
        {"id": "…", "no": 10, "mailbox": "box@x.de", "folder": "Inbox", "similarity": 90, "keep": 1,
         "target": "Inbox/Duplicates", "days": 7, "interval": 15, "subfolders": false, "active": true}]}

With "subfolders" every folder below `folder` is deduplicated as well, each on its own (mails of different folders
are never grouped); the duplicates of all of them go to `target`, which is itself never checked (nor anything below
it) when it lies inside `folder`.

Similarity (0–100 %)
--------------------
* The sender must be the same (address, case-insensitive) – mails of different senders are never grouped.
* Subject and text are normalized first (normalize()): lower case, quoted replies and "-----Original Message-----"
  parts cut off, links / mail addresses / GUIDs / hex ids replaced, and every word that contains a digit (dates,
  times, counters, job numbers, sizes) becomes "#". What is left is the "template" of the message.
* Each text becomes a set of words and word pairs; similarity = shared / all (Jaccard). Subject counts 40 %, text
  60 % (only the subject if both texts are empty).
* Grouping, newest mail first: a mail joins the group whose newest mail is most similar to it (same sender, at least
  `similarity` %), otherwise it starts a new group. The first `keep` mails of a group (the newest) stay.

How it runs
-----------
The worker (worker.py) checks every pass whether an active entry is due (its own `interval` in minutes since its last
run) – always right after a mailbox run, so the rules have seen the mails first. Mails whose rule actions are still
pending (state action_ok / action_failed / error) are left alone. "Run now" in the web UI starts one entry at once,
"Preview" shows the groups without moving anything and can try another similarity. The last HISTORY_KEEP runs are
kept in the meta table of the state database (like the clean-up, see cleanup.py).
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import numbering
from .graph import same_folder

log = logging.getLogger(__name__)

FILE_NAME = "dedup.json"
VERSION = 1
SIMILARITY_MIN, SIMILARITY_MAX, SIMILARITY_DEFAULT = 50, 100, 90
KEEP_MIN, KEEP_MAX, KEEP_DEFAULT = 1, 100, 1
DAYS_MIN, DAYS_MAX, DAYS_DEFAULT = 1, 90, 7
INTERVAL_MIN, INTERVAL_MAX, INTERVAL_DEFAULT = 5, 1440, 15
DEFAULT_SUBFOLDER = "Duplicates"           # the target is "<folder to check>/<subfolder>" unless chosen otherwise
DEFAULT_TARGET = f"Inbox/{DEFAULT_SUBFOLDER}"
SUBFOLDER_MAX = 60
SETTINGS_KEY = "dedup_defaults"            # settings.json: defaults for new entries (Settings → Processing)
MAX_MAILS = 2000              # mails read per entry and run – the newest ones; a bigger folder is only partly compared
SUBJECT_WEIGHT = 0.4
HISTORY_META = "dedup_history"
LAST_RUN_META = "dedup_last_runs"          # JSON {entry id: ISO time of the last automatic or manual run}
HISTORY_KEEP = 20
SAMPLE_GROUPS = 50                         # groups shown in a preview


def dedup_path(config) -> Path:
    """dedup.json lives next to the rules file (data folder)."""
    return Path(config.rules_file).parent / FILE_NAME


# ------------------------------------------------------------------ entries
def new_entry(defaults: dict | None = None) -> dict:
    """An empty entry with defaults (Inbox, 90 %, keep 1, last 7 days, every 15 minutes); `defaults` from
    load_defaults() – the values set under Settings → Processing – take their place."""
    d = defaults or builtin_defaults()
    return {"id": uuid.uuid4().hex[:12], "no": None, "mailbox": "", "folder": "Inbox",
            "similarity": d["similarity"], "keep": d["keep"], "target": f"Inbox/{d['subfolder']}",
            "days": d["days"], "interval": INTERVAL_DEFAULT, "subfolders": False, "active": False}  # off until switched on


# ------------------------------------------------------- defaults (settings)
def builtin_defaults() -> dict:
    return {"subfolder": DEFAULT_SUBFOLDER, "similarity": SIMILARITY_DEFAULT, "days": DAYS_DEFAULT,
            "keep": KEEP_DEFAULT}


def normalize_defaults(raw) -> dict:
    """Defaults from settings.json or the settings form; invalid values fall back to the built-in ones."""
    d = builtin_defaults()
    if not isinstance(raw, dict):
        return d
    sub = str(raw.get("subfolder") or "").strip().strip("/")
    if sub and len(sub) <= SUBFOLDER_MAX:
        d["subfolder"] = sub
    for key, lo, hi in (("similarity", SIMILARITY_MIN, SIMILARITY_MAX), ("days", DAYS_MIN, DAYS_MAX),
                        ("keep", KEEP_MIN, KEEP_MAX)):
        n = _int(raw.get(key), d[key])
        if lo <= n <= hi:
            d[key] = n
    return d


def validate_defaults(raw: dict) -> list[str]:
    """Problems of the values typed in the settings form (empty list = ok)."""
    problems = []
    sub = str(raw.get("subfolder") or "").strip().strip("/")
    if not sub:
        problems.append("the name of the duplicates folder must not be empty")
    elif len(sub) > SUBFOLDER_MAX:
        problems.append(f"the name of the duplicates folder may have at most {SUBFOLDER_MAX} characters")
    for key, lo, hi, text in (("similarity", SIMILARITY_MIN, SIMILARITY_MAX, "similarity must be between {} and {} %"),
                              ("days", DAYS_MIN, DAYS_MAX, "the time window must be between {} and {} days"),
                              ("keep", KEEP_MIN, KEEP_MAX, "mails to keep must be between {} and {}")):
        if not lo <= _int(raw.get(key), 0) <= hi:
            problems.append(text.format(lo, hi))
    return problems


def _int(v, default: int) -> int:
    """A whole number from the file or a form; 0 for text that is no number (reported by validate_entry)."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    try:
        return int(float(str(v).strip()))
    except ValueError:
        return 0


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


def normalize_entry(raw: dict) -> dict:
    """Entry from the file or the web form -> dict with all keys. Never raises: invalid numbers become 0 and are
    reported by validate_entry()."""
    e = new_entry()
    e["id"] = str(raw.get("id") or e["id"])
    e["no"] = _number(raw.get("no"))
    e["mailbox"] = str(raw.get("mailbox") or "").strip().lower()
    e["folder"] = str(raw.get("folder") or "").strip().strip("/")
    e["target"] = str(raw.get("target") or "").strip().strip("/")
    e["similarity"] = _int(raw.get("similarity"), SIMILARITY_DEFAULT)
    e["keep"] = _int(raw.get("keep"), KEEP_DEFAULT)
    e["days"] = _int(raw.get("days"), DAYS_DEFAULT)
    e["interval"] = _int(raw.get("interval"), INTERVAL_DEFAULT)
    e["subfolders"] = _bool(raw.get("subfolders", False))
    e["active"] = _bool(raw.get("active", True))
    return e


def validate_entry(e: dict, known_mailboxes: list[str] | None = None) -> list[str]:
    """Problems of a normalized entry (empty list = ok); known_mailboxes=None skips the mailbox check."""
    problems = []
    if not e.get("mailbox"):
        problems.append("no mailbox selected")
    elif known_mailboxes is not None and e["mailbox"] not in {m.lower() for m in known_mailboxes}:
        problems.append(f"mailbox {e['mailbox']} is not configured")
    if not e.get("folder"):
        problems.append("no folder selected")
    if not e.get("target"):
        problems.append("no target folder for the duplicates")
    elif e.get("folder") and same_folder(e["target"], e["folder"]):
        problems.append("the target folder must be another folder")
    checks = (("similarity", SIMILARITY_MIN, SIMILARITY_MAX, "similarity must be between {} and {} %"),
              ("keep", KEEP_MIN, KEEP_MAX, "mails to keep must be between {} and {}"),
              ("days", DAYS_MIN, DAYS_MAX, "the time window must be between {} and {} days"),
              ("interval", INTERVAL_MIN, INTERVAL_MAX, "the interval must be between {} and {} minutes"))
    for key, lo, hi, text in checks:
        if not lo <= int(e.get(key) or 0) <= hi:
            problems.append(text.format(lo, hi))
    return problems


def load(path: Path) -> dict:
    """dedup.json ({"version", "entries"}); a missing file is an empty list."""
    data = {"version": VERSION, "entries": []}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8") or "{}")
        data["entries"] = [normalize_entry(e) for e in raw.get("entries", []) if isinstance(e, dict)]
    return data


def save(path: Path, data: dict) -> None:
    """Write the file atomically (temp file in the same folder + os.replace)."""
    out = {"version": VERSION, "entries": [normalize_entry(e) for e in data.get("entries", [])]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".dedup-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def sort_key(e: dict):
    """Inside a mailbox: by running number, then by folder name."""
    no = e.get("no")
    return (e.get("mailbox", ""), no if isinstance(no, int) else 10**12, e.get("folder", "").lower())


def next_number(entries: list[dict], mailbox: str, start: int = numbering.DEFAULT_START,
                step: int = numbering.DEFAULT_STEP) -> int:
    return numbering.next_number(entries, mailbox, "no", start, step)


# --------------------------------------------------------------- similarity
_QUOTE_START = re.compile(
    r"^\s*(-{2,}\s*(original message|ursprüngliche nachricht|weitergeleitete nachricht|forwarded message)"
    r"|(von|from):\s.+\n\s*(gesendet|sent|an|to|date|datum):)", re.I | re.M)
_URL = re.compile(r"(https?://|www\.)\S+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_GUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", re.I)
_WORD = re.compile(r"[^\W_]+|#", re.UNICODE)


def normalize(text: str) -> str:
    """The "template" of a message: lower case, without quoted replies, with links, addresses, ids and every word
    containing a digit replaced by "#" (see the module doc). Used for subject and text alike."""
    text = (text or "").replace("\r\n", "\n")
    m = _QUOTE_START.search(text)
    if m and m.start() > 0:
        text = text[:m.start()]
    text = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith(">"))
    text = _URL.sub(" url ", text)
    text = _EMAIL.sub(" email ", text)
    text = _GUID.sub(" # ", text)
    text = _HEX.sub(" # ", text)
    words = []
    for w in _WORD.findall(text.lower()):
        w = "#" if any(c.isdigit() for c in w) else w
        if not (w == "#" and words and words[-1] == "#"):          # "03 12 2026" -> one "#"
            words.append(w)
    return " ".join(words)


def features(text: str) -> frozenset:
    """Words and word pairs of a normalized text – the set the similarity is computed on."""
    words = text.split()
    return frozenset(words + [f"{a} {b}" for a, b in zip(words, words[1:])])


def jaccard(a: frozenset, b: frozenset) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


@dataclass
class Mail:
    """One mail as the deduplicator sees it (from Graph: id, from, subject, body, receivedDateTime)."""
    id: str
    sender: str
    subject: str
    received: str
    subject_f: frozenset
    body_f: frozenset

    @classmethod
    def from_graph(cls, m: dict) -> "Mail":
        addr = (((m.get("from") or {}).get("emailAddress") or {}).get("address") or "").lower()
        body = (m.get("body") or {}).get("content") or m.get("bodyPreview") or ""
        subject = m.get("subject") or ""
        return cls(id=m["id"], sender=addr, subject=subject, received=m.get("receivedDateTime") or "",
                   subject_f=features(normalize(subject)), body_f=features(normalize(body)))


def similarity(a: Mail, b: Mail) -> float:
    """0 … 100: how similar two mails are (0 for different senders)."""
    if a.sender != b.sender:
        return 0.0
    s = jaccard(a.subject_f, b.subject_f)
    if not a.body_f and not b.body_f:
        return round(100 * s, 1)
    return round(100 * (SUBJECT_WEIGHT * s + (1 - SUBJECT_WEIGHT) * jaccard(a.body_f, b.body_f)), 1)


@dataclass
class Group:
    """Similar mails, newest first: `kept` stay in the folder, `moved` go to the target (with their similarity to
    the newest mail of the group)."""
    sender: str
    subject: str
    folder: str = ""               # path of the folder the group is in (option subfolders: each folder on its own)
    kept: list[dict] = field(default_factory=list)
    moved: list[dict] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.kept) + len(self.moved)


def group_mails(mails: list[Mail], threshold: float, keep: int) -> list[Group]:
    """Group the mails (see the module doc); returns only groups with more mails than `keep`, biggest first."""
    mails = sorted(mails, key=lambda m: m.received, reverse=True)
    heads: list[tuple[Mail, Group]] = []                 # (newest mail, group)
    by_sender: dict[str, list[int]] = {}
    for m in mails:
        best, best_sim = None, -1.0
        for i in by_sender.get(m.sender, []):
            sim = similarity(heads[i][0], m)
            if sim >= threshold and sim > best_sim:
                best, best_sim = i, sim
        info = {"id": m.id, "subject": m.subject, "received": m.received}
        if best is None:
            g = Group(sender=m.sender, subject=m.subject, kept=[{**info, "similarity": 100.0}])
            by_sender.setdefault(m.sender, []).append(len(heads))
            heads.append((m, g))
            continue
        g = heads[best][1]
        (g.kept if len(g.kept) < keep else g.moved).append({**info, "similarity": best_sim})
    groups = [g for _m, g in heads if g.moved]
    return sorted(groups, key=lambda g: g.size, reverse=True)


# --------------------------------------------------------------------- runs
@dataclass
class EntryResult:
    """Result of one dedup entry in one run (stored in the history; `groups` only for a preview)."""
    entry_id: str
    mailbox: str
    folder: str
    target: str
    similarity: int
    keep: int
    read: int = 0                  # mails compared
    groups: int = 0                # groups with duplicates
    found: int = 0                 # mails that are (or would be) moved
    moved: int = 0
    failed: int = 0
    skipped: int = 0               # mails left alone because their rule actions are still pending
    folders: int = 1               # folders checked (more than 1 with the option subfolders)
    more: bool = False             # MAX_MAILS reached – only the newest mails were compared
    error: str | None = None
    errors: list[str] = field(default_factory=list)
    details: list[dict] = field(default_factory=list)   # preview: the groups (asdict(Group) + size)

    def summary(self, dry_run: bool) -> str:
        if self.error:
            return f"error: {self.error}"
        if not self.found:
            s = f"no duplicates among {self.read} mail(s)"
        elif dry_run:
            s = f"{self.found} of {self.read} mail(s) would be moved ({self.groups} group(s))"
        else:
            s = f"{self.moved} of {self.read} mail(s) moved ({self.groups} group(s))" + \
                (f", {self.failed} failed" if self.failed else "")
        if self.folders > 1:
            s += f" in {self.folders} folders"
        if self.more:
            s += f" – only the newest {MAX_MAILS} per folder compared"
        return s


@dataclass
class DedupRun:
    """One run (scheduled, button or preview) with the results of its entries."""
    started: str
    trigger: str
    dry_run: bool = False
    finished: str | None = None
    results: list[EntryResult] = field(default_factory=list)
    error: str | None = None

    def summary(self) -> str:
        if self.error:
            return f"error: {self.error}"
        if not self.results:
            return "nothing to do"
        moved = sum(r.moved for r in self.results)
        found = sum(r.found for r in self.results)
        probs = sum(1 for r in self.results if r.error or r.failed)
        s = f"preview: {found} mail(s) would be moved" if self.dry_run else f"{moved} mail(s) moved"
        return s + f" ({len(self.results)} entr{'y' if len(self.results) == 1 else 'ies'})" + \
            (f", {probs} problem(s)" if probs else "")

    def to_dict(self) -> dict:
        d = asdict(self)
        for r in d["results"]:
            r["details"] = []                   # group details are only shown once (preview), not kept
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "DedupRun":
        return cls(started=d["started"], trigger=d.get("trigger", ""), dry_run=d.get("dry_run", False),
                   finished=d.get("finished"), results=[EntryResult(**r) for r in d.get("results", [])],
                   error=d.get("error"))


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Deduplicator:
    """Runs the dedup entries. Created by the worker on every use; `mailboxes` are the configured addresses,
    `pending(mail id) -> bool` says whether MailRouter still has to finish a mail (it is then left alone)."""

    def __init__(self, graph, store, path: Path, mailboxes: list[str],
                 pending: Callable[[str], bool] | None = None, max_mails: int = MAX_MAILS):
        self.graph = graph
        self.store = store
        self.path = path
        self.mailboxes = mailboxes
        self.pending = pending or (lambda _id: False)
        self.max_mails = max_mails

    # ----------------------------------------------------------- schedule
    def _last_runs(self) -> dict:
        try:
            return json.loads(self.store.get_meta(LAST_RUN_META) or "{}")
        except (ValueError, TypeError):
            return {}

    def last_run(self, entry_id: str) -> datetime | None:
        v = self._last_runs().get(entry_id)
        try:
            return datetime.fromisoformat(v) if v else None
        except ValueError:
            return None

    def mark_run(self, entry_id: str, now: datetime | None = None) -> None:
        runs = self._last_runs()
        runs[entry_id] = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        self.store.set_meta(LAST_RUN_META, json.dumps(runs))

    def next_run(self, e: dict, now: datetime | None = None) -> datetime | None:
        """When an active entry runs next (None if disabled). An entry that never ran waits one interval first, so a
        new entry can be checked with "Preview" before it moves anything."""
        if not e.get("active"):
            return None
        now = now or datetime.now(timezone.utc)
        last = self.last_run(e["id"])
        if last is None:
            self.mark_run(e["id"], now)
            last = now
        return last + timedelta(minutes=max(INTERVAL_MIN, int(e.get("interval") or INTERVAL_DEFAULT)))

    def due_entries(self, now: datetime | None = None) -> list[dict]:
        now = now or datetime.now(timezone.utc)
        out = []
        for e in load(self.path)["entries"]:
            nxt = self.next_run(e, now)
            if nxt is not None and nxt <= now:
                out.append(e)
        return out

    def history(self) -> list[DedupRun]:
        raw = self.store.get_meta(HISTORY_META)
        try:
            return [DedupRun.from_dict(d) for d in json.loads(raw)] if raw else []
        except (ValueError, TypeError, KeyError):
            return []

    def _remember(self, run: DedupRun) -> None:
        runs = [run.to_dict()] + [r.to_dict() for r in self.history()]
        self.store.set_meta(HISTORY_META, json.dumps(runs[:HISTORY_KEEP], ensure_ascii=False))

    # ---------------------------------------------------------------- run
    def run(self, entries: list[dict], dry_run: bool = False, trigger: str = "schedule",
            similarity_override: int | None = None) -> DedupRun:
        """Run the given entries (dry_run: only find the groups). Never raises – errors end up in the result. A real
        run is added to the history and counts as the entry's last run; a preview with another similarity is not."""
        run = DedupRun(started=datetime.now(timezone.utc).isoformat(timespec="seconds"), trigger=trigger,
                       dry_run=dry_run)
        try:
            for e in sorted(entries, key=sort_key):
                run.results.append(self._run_entry(e, dry_run, similarity_override))
                if not dry_run:
                    self.mark_run(e["id"])
        except Exception as exc:  # noqa: BLE001
            log.exception("Deduplication failed: %s", exc)
            run.error = str(exc)
        run.finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if not dry_run or similarity_override is None:
            self._remember(run)
        return run

    def _folders(self, g, e: dict) -> list[tuple[str, str]]:
        """(id, path) of the folders an entry checks: the folder itself and – option subfolders – every folder below
        it, except the target folder and the folders below the target (if it lies inside the checked folder)."""
        root = g.resolve_folder(e["folder"], create=False)
        folders = [(root, e["folder"])]
        if not e.get("subfolders"):
            return folders
        try:
            target_id = g.resolve_folder(e["target"], create=False)
        except Exception:                      # not created yet -> nothing to leave out
            target_id = None
        subs = g.list_subfolders(root)
        skip = next((p for fid, p in subs if fid == target_id), None)
        for fid, rel in subs:
            if skip is not None and (rel == skip or rel.startswith(skip + "/")):
                continue
            folders.append((fid, f"{e['folder']}/{rel}"))
        return folders

    def _read(self, g, folder_id: str, since: str, res: EntryResult) -> list[Mail]:
        mails = []
        for m in g.list_messages_since(folder_id, since):
            if len(mails) >= self.max_mails:
                res.more = True
                break
            if self.pending(m["id"]):
                res.skipped += 1
                continue
            mails.append(Mail.from_graph(m))
        return mails

    def _run_entry(self, e: dict, dry_run: bool, similarity_override: int | None) -> EntryResult:
        threshold = similarity_override if similarity_override is not None else e["similarity"]
        res = EntryResult(entry_id=e["id"], mailbox=e["mailbox"], folder=e["folder"], target=e["target"],
                          similarity=threshold, keep=e["keep"])
        problems = validate_entry(e, self.mailboxes)
        if problems:
            res.error = "; ".join(problems)
            log.warning("[%s] Deduplication of '%s' skipped: %s", e["mailbox"], e["folder"], res.error)
            return res
        g = self.graph.for_mailbox(e["mailbox"])
        try:
            since = _iso(datetime.now(timezone.utc) - timedelta(days=e["days"]))
            groups: list[Group] = []
            folders = self._folders(g, e)
            res.folders = len(folders)
            for folder_id, path in folders:
                mails = self._read(g, folder_id, since, res)
                res.read += len(mails)
                for grp in group_mails(mails, threshold, e["keep"]):   # every folder on its own
                    grp.folder = path
                    groups.append(grp)
            groups.sort(key=lambda grp: grp.size, reverse=True)
            res.groups = len(groups)
            ids = [m["id"] for grp in groups for m in grp.moved]
            res.found = len(ids)
            if dry_run:
                res.details = [{**asdict(grp), "size": grp.size} for grp in groups[:SAMPLE_GROUPS]]
            elif ids:
                target_id = g.resolve_folder(e["target"], create=True)
                res.moved, errors = g.move_messages(ids, target_id)
                res.failed = len(ids) - res.moved
                res.errors = errors[:10]
        except Exception as exc:  # noqa: BLE001 – one entry must not stop the others
            res.error = str(exc)
            log.error("[%s] Deduplication of '%s' failed: %s", e["mailbox"], e["folder"], exc)
            return res
        if dry_run:
            log.info("[%s] Deduplication preview '%s' (%d %%, keep %d): %s", e["mailbox"], e["folder"], threshold,
                     e["keep"], res.summary(True))
        elif res.found:
            log.info("[%s] Deduplication '%s' -> '%s' (%d %%, keep %d): %s", e["mailbox"], e["folder"], e["target"],
                     threshold, e["keep"], res.summary(False))
            for err in res.errors:
                log.warning("[%s] Deduplication '%s': %s", e["mailbox"], e["folder"], err)
        return res
