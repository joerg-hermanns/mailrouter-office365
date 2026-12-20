"""Web pages of the deduplicator (4.4.0, see dedup.py): list, form, preview, run now.

Registered by create_app via register(app, h) like extras.py; ``h`` carries the permission helpers and file
locations of create_app.

Rights: everybody sees the entries of the mailboxes they may see (and may open a preview there – it only reads);
administrators and power users create, change, run and remove entries of the mailboxes they may edit.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import SimpleNamespace

from flask import abort, flash, redirect, render_template, request, url_for

from .. import dedup as dd
from ..graph import same_folder

log = logging.getLogger(__name__)


def register(app, h: SimpleNamespace) -> None:
    lock = threading.Lock()                 # one writer of dedup.json at a time

    def dedup_file() -> Path:
        c = h.cfg()
        return dd.dedup_path(c) if c else h.data_dir / dd.FILE_NAME

    def history() -> list:
        s = h.store()
        return dd.Deduplicator(None, s, dedup_file(), []).history() if s else []

    def find(entry_id: str) -> tuple[dict, dict]:
        """(file data, entry) – 404 for an unknown entry or one of a mailbox the user may not see."""
        data = dd.load(dedup_file())
        e = next((x for x in data["entries"] if x["id"] == entry_id), None)
        if e is None or not h.can_see(e["mailbox"]):
            abort(404)
        return data, e

    @app.route("/dedup")
    @h.login_required
    def dedup_page():
        """Entries grouped by mailbox (only mailboxes the user may see), next run and last result per entry."""
        known = h.mailbox_addresses()
        entries = sorted((e for e in dd.load(dedup_file())["entries"] if h.can_see(e["mailbox"])), key=dd.sort_key)
        problems = {e["id"]: dd.validate_entry(e, known) for e in entries}
        runs = history()
        last_per_entry: dict[str, tuple] = {}
        for run in reversed(runs):                     # newest wins
            for r in run.results:
                last_per_entry[r.entry_id] = (run, r)
        groups = [{"mailbox": m.lower(), "configured": True, "editable": h.can_edit(m),
                   "entries": [e for e in entries if e["mailbox"] == m.lower()]} for m in h.visible_mailboxes()]
        known_l = {m.lower() for m in known}
        for m in sorted({e["mailbox"] for e in entries if e["mailbox"] not in known_l}):
            groups.append({"mailbox": m, "configured": False, "editable": h.is_admin(),
                           "entries": [e for e in entries if e["mailbox"] == m]})
        s = h.store()
        d = dd.Deduplicator(None, s, dedup_file(), []) if s else None
        next_runs = {e["id"]: d.next_run(e) for e in entries} if d else {}
        visible_ids = {e["id"] for e in entries}
        runs = [r for r in runs if any(x.entry_id in visible_ids for x in r.results)] if not h.is_admin() else runs
        w = h.worker
        return render_template("dedup.html", groups=groups, entries=entries, problems=problems,
                               last_per_entry=last_per_entry, next_runs=next_runs, history=runs[:10],
                               visible_ids=visible_ids, busy=bool(w and w.status.dedup_busy),
                               paused=bool(w and w.status.paused), max_mails=dd.MAX_MAILS)

    def _form(e: dict, is_new: bool, problems: list[str] | None = None):
        return render_template("dedup_form.html", e=e, is_new=is_new, problems=problems or [],
                               all_mailboxes=h.editable_mailboxes(), dd=dd,
                               subfolder=h.dedup_defaults()["subfolder"])

    @app.route("/dedup/new", methods=["GET", "POST"])
    @app.route("/dedup/<entry_id>", methods=["GET", "POST"])
    @h.writer_required
    def dedup_edit(entry_id: str | None = None):
        """Create / change an entry (administrators, power users for their mailboxes)."""
        path = dedup_file()
        with lock:
            data = dd.load(path)
            existing = next((x for x in data["entries"] if x["id"] == entry_id), None) if entry_id else None
            if entry_id and (existing is None or not h.can_see(existing["mailbox"])):
                abort(404)
            if existing and not h.can_edit(existing["mailbox"]):
                abort(403)
            if request.method == "GET":
                e = existing or dd.new_entry(h.dedup_defaults())
                boxes = [m.lower() for m in h.editable_mailboxes()]
                pre = (request.args.get("mailbox") or "").lower()
                if not existing and (pre in boxes or len(boxes) == 1):
                    e["mailbox"] = pre if pre in boxes else boxes[0]
                return _form(e, existing is None)
            f = request.form
            e = dd.normalize_entry({"id": entry_id or None, "no": existing["no"] if existing else None,
                                    "mailbox": f.get("mailbox"), "folder": f.get("folder"),
                                    "target": f.get("target"), "similarity": f.get("similarity"),
                                    "keep": f.get("keep"), "days": f.get("days"), "interval": f.get("interval"),
                                    "subfolders": f.get("subfolders") == "on",
                                    "active": f.get("active") == "on"})
            problems = dd.validate_entry(e, h.mailbox_addresses())
            if e["mailbox"] and not h.can_edit(e["mailbox"]):
                problems.append("you may not change entries of this mailbox")
            dup = next((x for x in data["entries"] if x["id"] != e["id"] and x["mailbox"] == e["mailbox"]
                        and same_folder(x["folder"], e["folder"])), None)
            if dup:
                problems.append("this folder already has a dedup entry in this mailbox – edit that one instead")
            if problems:
                return _form(e, existing is None, problems), 400
            if e["no"] is None or (existing and existing["mailbox"] != e["mailbox"]):
                e["no"] = dd.next_number([x for x in data["entries"] if x["id"] != e["id"]], e["mailbox"],
                                         *h.start_step(e["mailbox"]))
            if existing:
                data["entries"] = [e if x["id"] == e["id"] else x for x in data["entries"]]
            else:
                data["entries"].append(e)
            dd.save(path, data)
        log.info("[%s] Deduplication %s by %s: '%s'%s -> '%s', %d %%, keep %d, %d days, every %d min%s", e["mailbox"],
                 "changed" if existing else "added", h.current_user()["username"], e["folder"],
                 " with subfolders" if e["subfolders"] else "", e["target"],
                 e["similarity"], e["keep"], e["days"], e["interval"], "" if e["active"] else " (disabled)")
        flash(f"Deduplication for “{e['folder']}” saved. Use “Preview” to see which mails it would move.", "ok")
        return redirect(url_for("dedup_page") + f"#group-{e['mailbox']}")

    @app.route("/dedup/<entry_id>/preview")
    @h.login_required
    def dedup_preview(entry_id: str):
        """Groups of one entry without moving anything; ?similarity= tries another value (not saved)."""
        _data, e = find(entry_id)
        try_sim = request.args.get("similarity", "").strip()
        sim = None
        if try_sim:
            try:
                sim = min(dd.SIMILARITY_MAX, max(dd.SIMILARITY_MIN, int(try_sim)))
            except ValueError:
                sim = None
        result, error = None, None
        if h.worker is None:
            error = "The background service is not running."
        else:
            run = h.worker.dedup_preview(e, sim)
            result = run.results[0] if run.results else None
            error = run.error or (result.error if result else None)
        return render_template("dedup_preview.html", e=e, result=result, error=error,
                               similarity=sim if sim is not None else e["similarity"], tried=sim is not None,
                               editable=h.can_edit(e["mailbox"]), dd=dd)

    @app.post("/dedup/<entry_id>/<op>")
    @h.writer_required
    def dedup_op(entry_id: str, op: str):
        """toggle / delete (removes only the entry, no mails) / run (once now, in the worker) / similarity (take the
        value tried in the preview)."""
        path = dedup_file()
        with lock:
            data, e = find(entry_id)
            if not h.can_edit(e["mailbox"]):
                abort(403)
            if op == "toggle":
                e["active"] = not e["active"]
                msg = f"Deduplication for “{e['folder']}” {'enabled' if e['active'] else 'disabled'}."
            elif op == "delete":
                data["entries"] = [x for x in data["entries"] if x["id"] != entry_id]
                msg = f"Deduplication entry for “{e['folder']}” removed (no mails were moved or deleted)."
            elif op == "similarity":
                try:
                    e["similarity"] = int(request.form.get("similarity", ""))
                except ValueError:
                    abort(400)
                if dd.validate_entry(e, None):
                    abort(400)
                msg = f"Similarity for “{e['folder']}” set to {e['similarity']} %."
            elif op == "run":
                msg = None
            else:
                abort(404)
            if msg:
                dd.save(path, data)
        if op == "run":
            if h.worker is None:
                flash("The background service is not running.", "err")
            else:
                h.worker.trigger_dedup(entry_id)
                msg = f"Deduplication of “{e['folder']}” started – the result appears below in a moment."
        log.info("[%s] Deduplication '%s': %s by %s", e["mailbox"], e["folder"], op, h.current_user()["username"])
        if msg:
            flash(msg, "ok")
        if op == "similarity":
            return redirect(url_for("dedup_preview", entry_id=entry_id))
        return redirect(url_for("dedup_page") + f"#group-{e['mailbox']}")
