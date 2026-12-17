"""Additional pages of the web UI (registered by create_app):

* rule history (all changes, restore an earlier version or a deleted rule) and the rule simulation on real mails
* reminders: calendar export (.ics) and import from CSV / Excel
* backup / restore of all settings and lists (administrators)
* monitoring: PRTG endpoint (HTTP Data Advanced), plain health JSON, settings for the PRTG push sensor
"""
from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import os
import re
import shutil
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from flask import Response, abort, flash, jsonify, redirect, render_template, request, send_file, url_for

from .. import __version__
from .. import access as acc
from .. import cleanup as fc
from .. import customers as cu_store
from .. import messagerouter as mr
from .. import monitoring as mon
from .. import recipients as rc
from .. import reminder_templates as rt
from .. import reminders as rm
from .. import rule_history as rh
from .. import search_regexes as srx
from ..config import Config, ConfigError
from ..templating import DEFAULT_OPEN_MODE, OPEN_MODES, resolve_open_link
from ..users import FILE_NAME as USERS_FILE
from .. import branding
from ..branding import app_name

log = logging.getLogger(__name__)

SIMULATE_MAX = 50
IMPORT_MAX_ROWS = 1000
# reminder import: column header (lower case, German or English) -> field
IMPORT_COLUMNS = {
    "mailbox": "mailbox", "postfach": "mailbox", "name": "name", "bezeichnung": "name",
    "customer": "customer", "kunde": "customer", "due": "target", "due date": "target", "target": "target",
    "zieldatum": "target", "fällig": "target", "faellig": "target", "fälligkeit": "target",
    "span": "span", "time span": "span", "zeitraum": "span", "intervall": "span",
    "send time": "send_time", "send_time": "send_time", "uhrzeit": "send_time", "sendezeit": "send_time",
    "recipients": "recipients", "empfänger": "recipients", "empfaenger": "recipients",
    "start": "start", "start sending": "start", "vorlauf": "start", "active": "active", "aktiv": "active",
    "template": "template", "vorlage": "template",
    "instructions": "instructions", "anweisungen": "instructions", "hinweise": "instructions",
    # since 3.0 subject and text come from the template: a former text column becomes the instructions
    "text": "instructions", "body": "instructions", "nachricht": "instructions",
    "subject": "subject", "betreff": "subject", "format": "format",            # ignored (reported once)
}
SAMPLE_CSV = ("mailbox;name;customer;due;span;send time;recipients;start;template;instructions\n"
              "it@company.com;SSL certificate shop.company.com;ACME GmbH;31.03.2027;365;08:00;anna@company.com;60;;"
              "Renew via the DigiCert portal, then install it on both web servers.\n"
              "it@company.com;Microsoft 365 licences;;2027-01-15;365;09:30;anna@company.com, ben@company.com;;;\n")


def parse_date(value) -> str | None:
    """'31.03.2027', '31.3.27', '2027-03-31' or an Excel date -> ISO; None if invalid."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    s = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def read_table(filename: str, data: bytes) -> list[dict]:
    """CSV (; , or tab, UTF-8 or Windows-1252) or Excel -> rows {header: value}."""
    suffix = Path(filename).suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        rows = []
        for r in wb.worksheets[0].iter_rows(values_only=True):
            rows.append(r)
            if len(rows) > IMPORT_MAX_ROWS + 1:          # header + one too many: enough to refuse the file
                break
        wb.close()
        if not rows:
            return []
        head = [str(h or "").strip() for h in rows[0]]
        return [{head[i]: v for i, v in enumerate(r) if i < len(head) and head[i]} for r in rows[1:]]
    if suffix != ".csv":
        raise ValueError("please choose a .csv or .xlsx file")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    dialect = csv.Sniffer().sniff(lines[0], delimiters=";,\t")
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()}
            for row in csv.DictReader(lines, dialect=dialect)]


def ics_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_fold(line: str) -> str:
    """RFC 5545: lines longer than 75 octets are folded."""
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > 74:
            out.append(cur)
            cur = " " + ch
        else:
            cur += ch
    out.append(cur)
    return "\r\n".join(out)


def build_ics(entries: list[dict], base_url: str | None, name: str = "") -> str:
    name = name or f"{app_name()} reminders"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MailRouter//Reminders//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{ics_escape(name)}"]
    for e in entries:
        if not e.get("target"):
            continue
        d = date.fromisoformat(e["target"])
        title = e["name"] + (f" ({e['customer']})" if e.get("customer") else "")
        desc = [f"Mailbox: {e['mailbox']}", f"Time span: {e['span']} days"]
        if base_url:
            desc.append(f"{base_url.rstrip('/')}/reminders/{e['id']}")
        lines += ["BEGIN:VEVENT", f"UID:{e['id']}@mailrouter", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{d:%Y%m%d}", f"DTEND;VALUE=DATE:{d + timedelta(days=1):%Y%m%d}",
                  f"SUMMARY:{ics_escape('⏰ ' + title)}", f"DESCRIPTION:{ics_escape(chr(10).join(desc))}",
                  "TRANSP:TRANSPARENT"]
        if base_url:
            lines.append(f"URL:{base_url.rstrip('/')}/reminders/{e['id']}")
        if e.get("customer"):
            lines.append(f"CATEGORIES:{ics_escape(e['customer'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(ics_fold(ln) for ln in lines) + "\r\n"


def backup_files(config_path: Path, rules_file: Path) -> dict[str, Path]:
    """Name in the archive -> file. Not included: config.yaml (Graph secret), the session key and the processing
    history database (large, rebuilt by itself)."""
    data_dir = Path(config_path).parent
    base = Path(rules_file).parent
    files = {"settings.json": Config.settings_path(config_path), Path(rules_file).name: Path(rules_file)}
    for name in (rh.FILE_NAME, rm.FILE_NAME, rt.FILE_NAME, cu_store.FILE_NAME, rc.FILE_NAME, fc.FILE_NAME, srx.FILE_NAME):
        files[name] = base / name
    files[USERS_FILE] = data_dir / USERS_FILE
    files[acc.FILE_NAME] = data_dir / acc.FILE_NAME
    files[mr.KEY_FILE] = data_dir / mr.KEY_FILE                   # Message Router sender key (3.23) – no new approval
    for kind, (types, _max) in branding.IMAGES.items():          # uploaded logo / favicon (2.23)
        for ext in types:
            if ext != "jpeg":                                     # stored as .jpg
                name = f"{branding.DIR_NAME}/{kind}.{ext}"
                files[name] = data_dir / name
    return files


def register(app, h: SimpleNamespace) -> None:
    """h: helpers from create_app (login_required, can_see, store, …)."""

    # ------------------------------------------------------ open a mail in Outlook
    @app.route("/open/<mailbox>/<path:message_id>")
    @h.login_required
    def open_mail(mailbox: str, message_id: str):
        """Link from Teams cards and mails ({link}): look up where the mail is *now* and forward to Outlook.
        The webLink Graph gave when the mail was read stops working once MailRouter has moved the mail."""
        mailbox = mailbox.lower()
        if not h.can_see(mailbox) or mailbox not in {m.lower() for m in h.mailbox_addresses()}:
            abort(404)
        if h.worker is None:
            return render_template("error.html", title="Not available",
                                   message="The background service is not running – the mail cannot be looked up."), 503
        graph = h.worker.graph.for_mailbox(mailbox)
        if request.args.get("test") and h.is_admin():
            return _link_test(graph, mailbox, message_id)
        try:
            link = resolve_open_link(graph, open_mode(), mailbox, message_id)
        except Exception as exc:
            status = getattr(exc, "status", None)
            log.warning("[%s] Link to mail could not be resolved (%s): %s", mailbox, status or "error", exc)
            if status == 404:
                return render_template("error.html", title="Mail not found",
                                       message="This mail no longer exists in the mailbox – it was probably deleted "
                                               "permanently."), 404
            return render_template("error.html", title="Mail could not be opened",
                                   message=f"Microsoft 365 could not be asked where the mail is now: {exc}"), 502
        if not link.startswith("https://"):
            abort(404)
        return redirect(link)

    def open_mode() -> str:
        mode = overrides().get("open_mail_link")
        return mode if mode in OPEN_MODES else DEFAULT_OPEN_MODE

    def _link_test(graph, mailbox: str, message_id: str):
        """Administrators: all link variants side by side, to find the one that works in this tenant."""
        variants, cache, failed = [], {}, {}
        for mode, label in OPEN_MODES.items():
            key = mode.partition(":")[2] or "weblink"
            if key in failed:                      # same Graph lookup failed already – don't ask again
                variants.append({"label": label, "mode": mode, "error": failed[key]})
                continue
            try:
                variants.append({"label": label, "mode": mode,
                                 "url": resolve_open_link(graph, mode, mailbox, message_id, cache)})
            except Exception as exc:
                failed[key] = str(exc)
                variants.append({"label": label, "mode": mode, "error": str(exc)})
        try:                                       # for comparison only (2.20.1 and earlier)
            old = graph.get_web_link_immutable(message_id)
            variants.append({"label": "webLink with immutable ID (before 2.20.2, comparison only)", "url": old})
        except Exception as exc:
            variants.append({"label": "webLink with immutable ID (before 2.20.2)", "error": str(exc)})
        return render_template("open_link_test.html", variants=variants, mailbox=mailbox, mode=open_mode(),
                               modes=OPEN_MODES, base_url=(os.environ.get("MAILROUTER_BASE_URL") or "").strip())

    @app.post("/settings/open-link")
    @h.admin_required
    def settings_open_link():
        mode = request.form.get("mode")
        if mode not in OPEN_MODES:
            abort(400)
        ov = overrides()
        ov["open_mail_link"] = mode
        Config.write_overrides(h.config_path, ov)
        log.info("'Open mail' links: %s (changed by %s)", mode, h.current_user()["username"])
        flash(f"“Open mail” links now open {OPEN_MODES[mode]}.", "ok")
        from . import local_path
        back = str(request.form.get("back") or "")
        return redirect(back if local_path(back) else url_for("settings"))

    # ------------------------------------------------------------- rule history
    @app.route("/rules/history")
    @h.login_required
    def rules_history():
        rule_id = request.args.get("rule") or None
        items = [x for x in rh.load(rh.history_path(h.rules_path()), rule_id, limit=None if rule_id else 500)
                 if h.can_see((x.get("after") or x.get("before") or {}).get("mailbox"))]
        if rule_id and not items:
            abort(404)
        user = request.args.get("user") or ""
        action = request.args.get("action") or ""
        if user:
            items = [x for x in items if x.get("user") == user]
        if action:
            items = [x for x in items if x.get("action") == action]
        current = {e["id"] for e in h.load_entries()}
        return render_template("rule_history.html", history=items[:300], rule_id=rule_id, field_labels=rh.LABELS,
                               show_rule=not rule_id, current=current, filter_user=user, filter_action=action,
                               users=sorted({x.get("user", "") for x in items}),
                               rule_name=items[0]["name"] if rule_id and items else "")

    @app.post("/rules/history/<hid>/restore")
    @h.writer_required
    def rules_history_restore(hid: str):
        item = rh.find(rh.history_path(h.rules_path()), hid)
        snap = item and (item.get("after") or item.get("before"))
        if not snap or not h.can_see(snap.get("mailbox")):
            abort(404)
        if not h.can_edit(snap.get("mailbox")):
            abort(403)
        restored = h.normalize_entry(snap)
        restored["id"] = snap["id"]
        with h.rules_lock:
            entries = h.load_entries()
            before = h.snapshot(entries)
            cur = next((e for e in entries if e["id"] == restored["id"]), None)
            if cur and not h.can_edit(cur["mailbox"]):
                abort(403)
            if cur:
                entries[entries.index(cur)] = restored
            else:
                entries.append(restored)
            h.save_rules(before, entries, note=f"restored version of {item['ts'][:16].replace('T', ' ')}")
        log.info("[%s] Rule '%s' restored to the version of %s by %s", restored["mailbox"] or "-", restored["name"],
                 item["ts"], h.current_user()["username"])
        flash(f"Rule “{restored['name']}” restored" + ("" if cur else " (it had been deleted)") + ".", "ok")
        return redirect(url_for("rule_edit", rule_id=restored["id"]))

    # ---------------------------------------------------------- rule simulation
    @app.route("/rules/simulate")
    @h.login_required
    def rules_simulate():
        boxes = h.visible_mailboxes()
        mbx = (request.args.get("mailbox") or (boxes[0] if boxes else "")).lower()
        try:
            top = min(SIMULATE_MAX, max(1, int(request.args.get("top") or 25)))
        except ValueError:
            top = 25
        result, error = None, None
        if request.args.get("run") and mbx:
            if not h.can_see(mbx):
                abort(403)
            if h.worker is None:
                error = "The background service is not running."
            else:
                try:
                    result = h.worker.simulate(mbx, top)
                except Exception as exc:
                    error = f"The mails could not be read: {exc}"
        return render_template("rule_simulate.html", boxes=boxes, mailbox=mbx, top=top, result=result, error=error,
                               simulate_max=SIMULATE_MAX)

    # ----------------------------------------------------- reminders: calendar
    @app.route("/reminders/calendar.ics")
    @h.login_required
    def reminders_ics():
        only = {m.lower() for m in request.args.getlist("mailbox") if m}
        ids = set(request.args.getlist("id"))         # 3.33.2: the reminders shown with the filters set ("-" = none)
        entries = [e for e in rm.load(h.reminders_file())["entries"]
                   if e["active"] and h.can_see_reminder(e) and (not only or e["mailbox"] in only)
                   and (not ids or e["id"] in ids)]
        base = (os.environ.get("MAILROUTER_BASE_URL") or "").strip() or request.host_url.rstrip("/")
        body = build_ics(sorted(entries, key=rm.sort_key), base)
        return Response(body, mimetype="text/calendar",
                        headers={"Content-Disposition": f"attachment; filename=mailrouter-reminders-"
                                                        f"{datetime.now():%Y%m%d}.ics"})

    # ------------------------------------------------------- reminders: import
    @app.route("/reminders/import-sample.csv")
    @h.login_required
    def reminders_import_sample():
        return Response("\ufeff" + SAMPLE_CSV, mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=reminders-import-sample.csv"})

    @app.post("/reminders/import")
    @h.login_required
    def reminders_import():
        boxes = [m.lower() for m in h.editable_mailboxes()]
        if not boxes:
            abort(403)
        up = request.files.get("file")
        if not up or not up.filename:
            flash("Please choose a file.", "err")
            return redirect(url_for("reminders_page"))
        try:
            rows = read_table(up.filename, up.read())
        except Exception as exc:
            flash(f"The file could not be read: {exc}", "err")
            return redirect(url_for("reminders_page"))
        if len(rows) > IMPORT_MAX_ROWS:
            flash(f"At most {IMPORT_MAX_ROWS} rows per import.", "err")
            return redirect(url_for("reminders_page"))
        me, admin = h.current_user()["username"], h.is_admin()
        by_mail = {r["email"].lower(): r for r in rc.load(h.recipients_file()) if rc.usable_by(r, me, admin)}
        index = h.recipient_index()
        usable = h.my_templates()
        by_name: dict[str, dict] = {}
        for t in sorted(usable, key=lambda t: not rt.is_owner(t, me)):      # same name: the user's own one wins
            by_name.setdefault(t["name"].strip().lower(), t)
        default_id = h.default_template_id()
        default_t = next((t for t in usable if t["id"] == default_id), None)
        tindex = {t["id"]: t for t in rt.load(h.templates_file())}
        sched = h.reminder_schedule()
        created, problems, ignored = [], [], set()
        for n, row in enumerate(rows, start=2):
            data = {}
            for k, v in row.items():
                key = IMPORT_COLUMNS.get(str(k or "").strip().lower())
                if key in ("subject", "format"):
                    if str(v or "").strip():
                        ignored.add(str(k).strip())
                elif key:
                    data[key] = v
            if not any(str(v or "").strip() for v in data.values()):
                continue
            row_problems = []
            mailbox = str(data.get("mailbox") or "").strip().lower() or (boxes[0] if len(boxes) == 1 else "")
            if mailbox not in boxes:
                row_problems.append(f"you may not create reminders for mailbox “{mailbox or '(empty)'}”")
            if not h.customer_allowed(data.get("customer")):
                row_problems.append(f"customer “{data.get('customer')}” not available to you")
            target = parse_date(data.get("target"))
            if not target:
                row_problems.append(f"due date “{data.get('target') or ''}” not understood (DD.MM.YYYY)")
            ids, unknown = [], []
            for addr in rm.parse_recipients(str(data.get("recipients") or "")):
                r = by_mail.get(addr.lower())
                (ids.append(r["id"]) if r else unknown.append(addr))
            if unknown:
                row_problems.append("not in the mail recipient list (or not available to you): " + ", ".join(unknown))
            tname = str(data.get("template") or "").strip()
            tpl = by_name.get(tname.lower()) if tname else default_t
            if tname and tpl is None:
                row_problems.append(f"template “{tname}” not found (or not available to you)")
            elif tpl is None:
                row_problems.append("no template – add a column “template” or choose a default template in the settings")
            raw = {"mailbox": mailbox, "name": data.get("name"), "customer": data.get("customer") or "",
                   "target": target or "", "template_id": tpl["id"] if tpl else "",
                   "instructions": str(data.get("instructions") or ""),
                   "span": str(data.get("span") or rm.DEFAULT_SPAN).split(".")[0],
                   "send_time": rm.parse_time(data.get("send_time")) or rm.DEFAULT_SEND_TIME,
                   "recipient_ids": ids,
                   "active": data.get("active", True) if str(data.get("active", "")).strip() != "" else True}
            if str(data.get("start") or "").strip():           # own start: the default intervals up to it
                raw["start"] = str(data["start"]).split(".")[0]
                raw["steps"] = [dict(s) for s in sched["steps"] if s["before"] <= rm._int(raw["start"], 0)] \
                    or [{"before": rm._int(raw["start"], 0), "every": 1}]
            else:                                              # default schedule from the settings
                raw["start"], raw["steps"] = sched["start"], [dict(s) for s in sched["steps"]]
            e = rm.normalize_entry(raw)
            if not row_problems:
                row_problems = rm.validate_entry(e, h.mailbox_addresses(), index, tindex)
            if row_problems:
                problems.append(f"row {n} ({e['name'] or '–'}): {'; '.join(row_problems)}")
                continue
            e["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            e["created_by"] = me
            rm.add_history(e, "imported", f"from {up.filename}, due {e['target']}", me)
            created.append(e)
        if created and request.form.get("dry") != "1":
            with rm.LOCK:
                data = rm.load(h.reminders_file())
                data["entries"].extend(created)
                rm.save(h.reminders_file(), data)
            log.info("%d reminder(s) imported from %s by %s", len(created), up.filename, me)
        if created:
            flash(f"{len(created)} reminder(s) imported.", "ok")
        if problems:
            flash(f"{len(problems)} row(s) skipped: " + " · ".join(problems[:15])
                  + (" …" if len(problems) > 15 else ""), "warn" if created else "err")
        if ignored:
            flash(f"Column(s) {', '.join(sorted(ignored))} ignored – subject and text format come from the template.",
                  "warn")
        if not created and not problems:
            flash("The file contains no reminders.", "warn")
        return redirect(url_for("reminders_page"))

    # ---------------------------------------------------------- backup/restore
    @app.route("/settings/backup.zip")
    @h.admin_required
    def settings_backup():
        files = backup_files(h.config_path, h.rules_path())
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            manifest = {"mailrouter": __version__, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "files": []}
            for name, p in files.items():
                if p.exists():
                    z.write(p, name)
                    manifest["files"].append(name)
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
        log.info("Backup downloaded by %s (%d files)", h.current_user()["username"], len(manifest["files"]))
        try:                                                   # dashboard: "last backup downloaded"
            s = h.store()
            if s:
                s.set_meta("last_backup_download", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        except Exception as exc:  # noqa: BLE001
            log.debug("Backup time not stored: %s", exc)
        buf.seek(0)
        return send_file(buf, mimetype="application/zip", as_attachment=True,
                         download_name=f"mailrouter-backup-{datetime.now():%Y%m%d-%H%M}.zip")

    @app.post("/settings/restore")
    @h.admin_required
    def settings_restore():
        up = request.files.get("file")
        if not up or not up.filename:
            flash("Please choose a backup file (.zip).", "err")
            return redirect(url_for("settings") + "#backup")
        files = backup_files(h.config_path, h.rules_path())
        try:
            z = zipfile.ZipFile(io.BytesIO(up.read()))
            names = [n for n in z.namelist() if n in files]
            if "manifest.json" not in z.namelist() or not names:
                raise ValueError("this is not a MailRouter backup")
            contents = {}
            limit = 200 * 1024 * 1024                    # unpacked – a small zip must not fill the memory
            if sum(z.getinfo(n).file_size for n in names) > limit:
                raise ValueError("the backup is larger than 200 MB unpacked")
            for n in names:
                with z.open(n) as fh:
                    raw = fh.read(limit + 1)
                if len(raw) > limit:
                    raise ValueError("the backup is larger than 200 MB unpacked")
                if n.endswith(".json"):
                    json.loads(raw.decode("utf-8"))                     # must be valid JSON
                elif n.endswith(".jsonl"):
                    for line in raw.decode("utf-8").splitlines():
                        if line.strip():
                            json.loads(line)
                contents[n] = raw
        except Exception as exc:
            flash(f"The backup could not be read – nothing was changed: {exc}", "err")
            return redirect(url_for("settings") + "#backup")
        # keep the current state, then write the files from the backup
        keep = h.data_dir / "backups" / f"before-restore-{datetime.now():%Y%m%d-%H%M%S}"
        keep.mkdir(parents=True, exist_ok=True)
        for n, p in files.items():
            if p.exists():
                (keep / n).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, keep / n)
        locks = [h.rules_lock, rm.LOCK]
        for lk in locks:
            lk.acquire()
        try:
            for n, raw in contents.items():
                target = files[n]
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".restore")
                tmp.write_bytes(raw)
                os.replace(tmp, target)
            for kind in branding.IMAGES:            # a restored logo/favicon replaces one of another file type
                restored = {files[n] for n in contents if n.startswith(f"{branding.DIR_NAME}/{kind}.")}
                if restored:
                    for n, p in files.items():
                        if n.startswith(f"{branding.DIR_NAME}/{kind}.") and p not in restored and p.exists():
                            p.unlink()
        finally:
            for lk in reversed(locks):
                lk.release()
        try:
            if h.worker:
                h.worker.reload_config()
        except ConfigError as exc:
            flash(f"Restored, but the settings are invalid: {exc}", "err")
        try:
            h.access._reload(force=True)            # the access list is read again right away
        except Exception as exc:
            log.warning("Access list could not be read again after the restore: %s", exc)
        mon.clear_cache()
        log.warning("Backup %s restored by %s: %s (previous files kept in %s)", up.filename,
                    h.current_user()["username"], ", ".join(sorted(contents)), keep.name)
        flash(f"Backup restored: {', '.join(sorted(contents))}. The previous files are kept in data/backups/{keep.name}.",
              "ok")
        return redirect(url_for("settings") + "#backup")

    # -------------------------------------------------------------- monitoring
    def overrides() -> dict:
        try:
            return Config.read_overrides(h.config_path) if h.config_path.exists() else {}
        except ConfigError:
            return {}

    def mon_settings() -> dict:
        return mon.settings(overrides())

    # ---------------------------------------------------------- Message Router (3.23)
    @app.post("/settings/messagerouter")
    @h.admin_required
    def settings_messagerouter():
        f = request.form
        ov = overrides()
        s = mr.settings(ov)
        op = f.get("op", "save")
        key_file = mr.key_path(h.data_dir)
        if op == "new_key":
            key_file.unlink(missing_ok=True)
            key = mr.SenderKey.load_or_create(key_file)
            store = h.store()
            if store:
                mr.save_state(store, {})
            log.warning("Message Router: new sender key created by %s (ID %s) – must be approved again",
                        h.current_user()["username"], key.short_id)
            flash(f"New key created – approve ID {key.short_id} on the Message Router (after the next check).", "ok")
            return redirect(url_for("settings") + "#messagerouter")
        server = f.get("server", "").strip()
        if server and not re.match(r"^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.\-:]+)$", server):
            flash("Message Router: enter the server as DNS name or IP address (optionally name:port).", "err")
            return redirect(url_for("settings") + "#messagerouter")
        try:
            port = int(f.get("port") or mr.DEFAULT_PORT)
        except ValueError:
            port = 0
        if not 1 <= port <= 65535:
            flash("Message Router: the port must be 1–65535.", "err")
            return redirect(url_for("settings") + "#messagerouter")
        fp = mr.normalize_fp(f.get("fingerprint"))
        if fp and len(fp) != 64:
            flash("Message Router: the fingerprint is the SHA-256 of the server key (64 hex digits).", "err")
            return redirect(url_for("settings") + "#messagerouter")
        enabled = f.get("enabled") == "on"
        if enabled and not server:
            flash("Message Router: enter the server or switch it off.", "err")
            return redirect(url_for("settings") + "#messagerouter")
        s.update(enabled=enabled, server=server, port=port, fingerprint=fp,
                 name=f.get("name", "").strip()[:200] or mr.DEFAULTS["name"],
                 from_label=f.get("from_label", "").strip()[:100], ignore_errors=f.get("ignore_errors") == "on")
        ov["messagerouter"] = s
        Config.write_overrides(h.config_path, ov)
        log.info("Message Router settings changed by %s", h.current_user()["username"])
        if op == "check" and enabled:
            state = check_messagerouter(s)
            if state["ok"]:
                flash("✓ Message Router reachable, MailRouter is approved.", "ok")
            elif state["status"] == "pending":
                flash(f"Message Router reachable – MailRouter is waiting for approval: ID {state['short_id']}.", "warn")
            else:
                flash(f"Message Router: {state['error']}", "err")
        else:
            flash("Message Router settings saved.", "ok")
        return redirect(url_for("settings") + "#messagerouter")

    def check_messagerouter(s: dict) -> dict:
        state = mr.check(s, h.data_dir)
        store = h.store()
        if store:
            mr.save_state(store, state)
        mr.remember_pin(h.config_path, s, state)
        mon.clear_cache()
        return state

    def metrics() -> mon.Metrics:
        c = h.cfg()
        return mon.collect(c, h.store(), h.worker.status if h.worker else None, h.config_error)

    def token_ok() -> bool:
        token = mon_settings()["token"]
        given = request.args.get("token") or request.headers.get("X-MailRouter-Token") or ""
        return bool(token) and hmac.compare_digest(given.encode(), token.encode())

    @app.route("/api/prtg")
    def api_prtg():
        """PRTG 'HTTP Data Advanced' sensor: GET /api/prtg?token=… (JSON) or …&format=xml."""
        if not token_ok():
            return jsonify(prtg={"error": 1, "text": "MailRouter: monitoring token missing or wrong"}), 403
        m = metrics()
        poll = h.cfg().poll_interval_seconds if h.cfg() else 300
        if request.args.get("format") == "xml":
            return Response(mon.prtg_xml(m, poll), mimetype="application/xml", headers={"Cache-Control": "no-store"})
        return jsonify(mon.prtg_json(m, poll)), 200, {"Cache-Control": "no-store"}

    @app.route("/api/health")
    def api_health():
        """Plain JSON health (status ok / warning / error + all figures). HTTP 503 on error – for simple monitors."""
        if not token_ok():
            return jsonify(error="monitoring token missing or wrong"), 403
        m = metrics()
        return jsonify(mon.health_json(m)), 503 if m.health == mon.ERROR else 200, {"Cache-Control": "no-store"}

    @app.post("/settings/monitoring")
    @h.admin_required
    def settings_monitoring():
        f = request.form
        ov = overrides()
        s = mon_settings()
        op = f.get("op", "save")
        if op == "token":
            s["token"] = mon.new_token()
            flash("New monitoring token created – update it in PRTG.", "ok")
        elif op == "token_off":
            s["token"] = ""
            flash("Monitoring token removed – /api/prtg and /api/health are switched off.", "ok")
        elif op == "test":
            if h.worker is None:
                flash("The background service is not running.", "err")
            elif not s["push_url"]:
                flash("Enter the push URL first.", "err")
            else:
                try:
                    h.worker.push_metrics({**s, "push_enabled": True})
                    flash("✓ Sent to PRTG.", "ok")
                except Exception as exc:
                    flash(f"Sending to PRTG failed: {exc}", "err")
            return redirect(url_for("settings") + "#monitoring")
        elif op == "system":
            expires = f.get("secret_expires", "").strip()
            if expires:
                try:
                    date.fromisoformat(expires)
                except ValueError:
                    flash("Client secret: enter the expiry date as a date.", "err")
                    return redirect(url_for("settings") + "#monitoring")
            try:
                warn = int(f.get("secret_warn_days") or 30)
            except ValueError:
                warn = -1
            if not 1 <= warn <= 180:
                flash("Client secret: warn 1–180 days before it expires.", "err")
                return redirect(url_for("settings") + "#monitoring")
            s.update(secret_expires=expires, secret_warn_days=warn, update_check=f.get("update_check") == "on")
            flash("Client secret and update check saved.", "ok")
        elif op == "executors":
            try:
                interval, threshold = int(f.get("exec_check_interval") or 0), int(f.get("exec_fail_threshold") or 0)
            except ValueError:
                interval = threshold = -1
            if not mon.EXEC_CHECK_MIN <= interval <= mon.EXEC_CHECK_MAX:
                flash(f"Executor check: every {mon.EXEC_CHECK_MIN}–{mon.EXEC_CHECK_MAX} seconds.", "err")
                return redirect(url_for("settings") + "#monitoring")
            if not mon.EXEC_FAIL_MIN <= threshold <= mon.EXEC_FAIL_MAX:
                flash(f"Executor check: error after {mon.EXEC_FAIL_MIN}–{mon.EXEC_FAIL_MAX} failed checks.", "err")
                return redirect(url_for("settings") + "#monitoring")
            s.update(exec_check_interval=interval, exec_fail_threshold=threshold)
            flash("Executor check saved.", "ok")
        else:
            url = f.get("push_url", "").strip()
            if url and not re.match(r"^https?://[^\s/]+(:\d+)?/\S+$", url):
                flash("Push URL: enter it as http(s)://<probe>:<port>/<sensor token>.", "err")
                return redirect(url_for("settings") + "#monitoring")
            try:
                interval = int(f.get("push_interval") or mon.PUSH_DEFAULT)
            except ValueError:
                interval = -1
            if not mon.PUSH_MIN <= interval <= mon.PUSH_MAX:
                flash(f"Push interval: {mon.PUSH_MIN}–{mon.PUSH_MAX} seconds.", "err")
                return redirect(url_for("settings") + "#monitoring")
            enabled = f.get("push_enabled") == "on"
            if enabled and not url:
                flash("Enter the push URL or switch pushing off.", "err")
                return redirect(url_for("settings") + "#monitoring")
            s.update(push_enabled=enabled, push_url=url, push_interval=interval,
                     push_verify_tls=f.get("push_verify_tls") == "on")
            if h.worker:
                h.worker.pusher.next_at = 0.0             # push right away with the new settings
            flash("Monitoring settings saved.", "ok")
        ov["monitoring"] = s
        Config.write_overrides(h.config_path, ov)
        log.info("Monitoring settings changed by %s (%s)", h.current_user()["username"], op)
        if op == "executors" and h.worker:
            h.worker.recheck_executors()
        if op == "system" and h.worker:
            h.worker.recheck_system()
        return redirect(url_for("settings") + "#monitoring")
