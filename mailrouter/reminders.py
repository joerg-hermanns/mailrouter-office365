"""Reminders: mails to freely chosen recipients before a due date – the closer the date, the more often.

How it fits in: the web UI (mailrouter/web) lists, edits, previews and marks reminders as done; the worker
(mailrouter/worker.py) builds a ReminderService and calls ReminderService.run() every CHECK_EVERY seconds, which sends
the due mails through the Graph client (graph.send_mail, sender = the reminder's mailbox). Related lists, all JSON
files next to the rules file: reminder_templates.json (subject/text/format – reminder_templates.py),
reminder_recipients.json (who gets mails – recipients.py) and customers.json (contact placeholders – customers.py).

The reminders are kept in reminders.json next to the rules file (see new_entry() for every field and its default):

    {"version": 3, "entries": [
        {"id": "…", "mailbox": "box@x.de", "name": "SSL certificate", "customer": "ACME Ltd",
         "target": "2027-03-01", "span": 30,                        # due date (ISO) and normal interval in days
         "start": 60, "steps": [{"before": 30, "every": 7}, …],      # send schedule (see below)
         "send_time": "08:00", "recipient_ids": ["…"], "recipients": [],   # ids of the recipient list / pre-2.13
         "template_id": "…", "instructions": "…", "legacy": null, "active": true,
         "escalate_after": 0, "escalate_ids": [],                    # escalation (0 = off)
         "done_notify_ids": [], "done_subject": "", "done_body": "",  # done notification
         "last_sent": "2027-02-20", "last_attempt": "2027-02-20", "sent_count": 3, "last_error": null,
         "done_at": null, "done_by": null, "created": "…", "created_by": "anna",
         "history": [{"ts": "…", "event": "sent", "text": "…", "by": ""}, …]}]}   # newest first, at most HISTORY_MAX

Rule of a reminder:
  * target = due date, span = time span used by "Done" (new due date = today + span).
  * start = from how many days before the due date mails are sent at all; steps = up to 5 rows "from <before> days
    before the due date: every <every> days" (strictly decreasing <before>). At most one mail per day. After the
    due date the last row applies until someone presses "Done".
  * "Done" sets a new due date: today + span. The span is the normal interval of the task – it does not change when
    somebody moves the due date (3.32.0; before, changing the due date in the form set the span to the days left).
  * Done notification (3.32.0): when somebody presses "Done", the recipients in "done_notify_ids" (recipient list) get
    a mail from the reminder's mailbox – subject "done_subject" and text "done_body" with placeholders (DONE_PLACEHOLDERS),
    empty = the built-in text. No recipients = no notification.
  * The sender is the mailbox of the reminder. Subject, text and text format always come from the reminder's template
    (reminder_templates.json) at the moment the mail is sent – changing a template changes all its reminders. What is
    specific to one reminder goes into its "instructions", used in the template with the placeholder {instructions}.
    A template without subject means the built-in one "<name> [Noch N Tage]".
  * Reminders from before 3.0 had their own subject and text. On load, a reminder whose text was identical to its
    linked template simply keeps the template; all others lose the link, keep their former text in "legacy" (shown in
    the form) and send nothing until somebody chooses a template.

  * Escalation: from "escalate_after" days after the due date the mails also go to the recipients in
    "escalate_ids", with the subject prefix ESCALATION_PREFIX (0 = off).
  * History: every send, failure, escalation, "Done" and done notification is noted in "history" (add_history()).

When a mail is due (is_due()): the reminder is active, today is within "start" days before the due date (or later),
the send time is reached, there was no failed attempt today, and at least interval() days have passed since
"last_sent". Every reminder has its own send time (container time, i.e. the TZ of the container). The worker checks
every minute; a due reminder goes out at the first check from its send time on (also later that day, e.g. after a
downtime). A failed mail is retried the next day (or with the ✉ button).

Rendering: every recipient gets an own mail ({username} = their display name). Format "text" fills the placeholders
into the template text (render_body()); format "markdown" fills them HTML-escaped, converts Markdown to HTML and wraps
it in HTML_FRAME (render_html()), with {applogo} as inline image. Placeholders: PLACEHOLDERS (+ the {customer_…} ones
of CUSTOMER_PLACEHOLDERS) in the text, SUBJECT_PLACEHOLDERS in the subject, DONE_PLACEHOLDERS /
DONE_SUBJECT_PLACEHOLDERS in the done notification (always plain text). {name:N} cuts a value to N characters
(placeholder_fill.fill()).
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import branding
from .branding import app_name
from .placeholder_fill import fill

log = logging.getLogger(__name__)

FILE_NAME = "reminders.json"
SPAN_MIN, SPAN_MAX = 1, 3650
DEFAULT_SPAN = 30
DEFAULT_SEND_TIME = "08:00"
CHECK_EVERY = 60                 # seconds between two checks in the worker
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
NAME_MAX = 200
# Per reminder: "start" = from how many days before the due date mails are sent at all, and up to MAX_STEPS rows
# "from <before> days before the due date: every <every> days" with strictly decreasing <before>.
MAX_STEPS = 5
EVERY_MAX = 365
DEFAULT_START = 60
DEFAULT_STEPS = [(60, 14), (30, 7), (14, 3), (7, 2), (3, 1)]       # new reminders
# reminders from before 2.14 (one fixed schedule): >60 days 14, >30 7, >14 3, >7 2, else daily – reproduced exactly
OLD_STEPS = [(60, 7), (30, 3), (14, 2), (7, 1)]
DEFAULT_BODY = (
    "Hallo,\n\n"
    "dies ist eine Erinnerung an „{name}“.\n\n"
    "Zieldatum: {target} – {status}.\n\n"
    "{instructions}\n\n"
    "Sobald die Aufgabe erledigt ist, bitte in {appinstance} bei dieser Erinnerung auf „Erledigt“ klicken. "
    "Das nächste Zieldatum ist dann in {span} Tagen.\n"
    "{link}\n\n"
    "Diese Nachricht wurde automatisch von {appinstance} gesendet."
)
FORMATS = {"text": "Plain text", "markdown": "Markdown (sent as HTML mail)"}
MD_EXTENSIONS = ["extra", "nl2br", "sane_lists"]     # tables, fenced code …; a single line break stays a line break
HTML_FRAME = ('<!doctype html><html><head><meta charset="utf-8"><style>'
              'table{border-collapse:collapse;margin:8px 0}th,td{border:1px solid #d1d5db;padding:4px 10px;text-align:left}'
              'th{background:#f3f4f6}blockquote{margin:8px 0;padding-left:12px;border-left:3px solid #d1d5db;color:#4b5563}'
              '</style></head>'
              '<body style="font-family:Segoe UI,Calibri,Arial,sans-serif;font-size:14px;line-height:1.5;color:#1f2937">'
              '{content}</body></html>')
PLACEHOLDERS = {
    "name": "name of the reminder",
    "customer": "customer of the reminder",
    "username": "display name of the mail recipient (every recipient gets an own mail)",
    "target": "due date (DD.MM.YYYY – format: Settings → Reminder defaults)",
    "days": "days left (negative when overdue)",
    "status": "days left as text – “noch 5 Tage” / “heute fällig” / “seit 2 Tagen überfällig” (wording: Settings → Reminder defaults)",
    "span": "normal interval in days (Done: next due date = day of Done + interval)",
    "mailbox": "mailbox (sender)",
    "link": "link to this reminder in the app, with the “Done” button (needs MAILROUTER_BASE_URL)",
    "appinstance": "name of this application (Settings → General, default “MailRouter”)",
    "instructions": "the instructions entered in the reminder – its own text (may contain the other placeholders)",
    "applogo": "logo of this application as image – Markdown only, needs an uploaded logo (Settings)",
}
# contact person of the customer (3.32.0): placeholder -> field of the customer list (empty for free-typed customers)
CUSTOMER_PLACEHOLDERS = {
    "customer_lastname": ("last_name", "last name of the customer's contact person (customer list)"),
    "customer_firstname": ("first_name", "first name of the customer's contact person"),
    "customer_position": ("position", "position of the contact person in the company"),
    "customer_phone": ("phone", "phone number of the customer's contact person"),
    "customer_mobile": ("mobile", "mobile number of the customer's contact person"),
    "customer_email": ("email", "e-mail address of the customer's contact person"),
}
PLACEHOLDERS.update({k: v[1] for k, v in CUSTOMER_PLACEHOLDERS.items()})
SUBJECT_PLACEHOLDERS = ["name", "customer", "days", "target", "status", "appinstance"]   # allowed in the subject
# done notification (3.32.0): mail to chosen recipients when somebody marks the reminder as done
DONE_PLACEHOLDERS = {
    "name": "name of the reminder",
    "customer": "customer of the reminder",
    "username": "display name of the recipient of this notification",
    "done_by": "who pressed “Done” (display name)",
    "done_at": "date and time of “Done” (DD.MM.YYYY HH:MM)",
    "old_target": "the due date before “Done”",
    "old_status": "how it stood at “Done” – “noch 5 Tage” / “heute fällig” / “seit 2 Tagen überfällig”",
    "target": "the new due date (day of “Done” + normal interval)",
    "span": "normal interval in days",
    "mailbox": "mailbox (sender)",
    "link": "link to this reminder in the app (needs MAILROUTER_BASE_URL)",
    "appinstance": "name of this application",
    "instructions": "the instructions of the reminder (with its placeholders filled in)",
    **{k: v[1] for k, v in CUSTOMER_PLACEHOLDERS.items()},
}
DONE_SUBJECT_PLACEHOLDERS = ["name", "customer", "done_by", "done_at", "old_target", "old_status", "target", "span",
                             "appinstance"]
DEFAULT_DONE_SUBJECT = "Erledigt: {name}"
DEFAULT_DONE_BODY = (
    "Hallo {username},\n\n"
    "{done_by} hat die Aufgabe „{name}“ am {done_at} als erledigt markiert.\n\n"
    "Bisheriges Zieldatum: {old_target} ({old_status})\n"
    "Neues Zieldatum: {target} (in {span} Tagen)\n\n"
    "{link}\n\n"
    "Diese Nachricht wurde automatisch von {appinstance} gesendet."
)
SUBJECT_MAX = 255
INSTRUCTIONS_MAX = 10000
TEMPLATES_FILE = "reminder_templates.json"      # same name as reminder_templates.FILE_NAME (no import: circular)

LOCK = threading.RLock()        # web UI and worker both write the file – always load/modify/save under this lock


def reminders_path(config) -> Path:
    """reminders.json next to the rules file of the configuration."""
    return Path(config.rules_file).parent / FILE_NAME


def today_local() -> date:
    """Today in the local time zone of the container (TZ) – due dates and send times are local, not UTC."""
    return datetime.now().astimezone().date()


# ------------------------------------------------------------------ entries
def new_entry(today: date | None = None) -> dict:
    """A new reminder with all fields and their defaults (due date in DEFAULT_SPAN days, DEFAULT_STEPS schedule).
    Also the base of normalize_entry(), so this is the complete list of stored fields."""
    today = today or today_local()
    return {"id": uuid.uuid4().hex[:12], "mailbox": "", "name": "", "customer": "",
            "target": (today + timedelta(days=DEFAULT_SPAN)).isoformat(),
            "span": DEFAULT_SPAN, "start": DEFAULT_START,
            "steps": [{"before": b, "every": n} for b, n in DEFAULT_STEPS],
            "send_time": DEFAULT_SEND_TIME, "recipients": [], "recipient_ids": [],
            "instructions": "", "legacy": None,
            "active": True, "last_sent": None, "last_attempt": None, "sent_count": 0, "last_error": None,
            "done_at": None, "done_by": None, "created": None, "created_by": "",
            "escalate_after": 0, "escalate_ids": [], "template_id": "", "history": [],
            "done_notify_ids": [], "done_subject": "", "done_body": ""}


# escalation: from N days after the due date the reminder mails also go to these recipients (0 = off)
ESCALATE_MAX = 365
ESCALATION_PREFIX = "⚠ Eskalation: "
HISTORY_MAX = 100


def add_history(e: dict, event: str, text: str = "", by: str = "", when: datetime | None = None) -> None:
    """Remember what happened to a reminder (sent, failed, done, escalated, changed …) – newest first."""
    item = {"ts": (when or datetime.now().astimezone()).isoformat(timespec="seconds"), "event": event,
            "text": text, "by": by}
    e["history"] = ([item] + list(e.get("history") or []))[:HISTORY_MAX]


def escalated(e: dict, today: date) -> bool:
    """Is the reminder overdue by at least "escalate_after" days (and has escalation recipients)?"""
    after = int(e.get("escalate_after") or 0)
    left = days_left(e, today)
    return bool(after > 0 and e.get("escalate_ids") and left is not None and -left >= after)


def parse_time(v) -> str | None:
    """'8:00' / '08:00' / '08:00:00' -> '08:00'; None if invalid."""
    m = _TIME.match(str(v or "").strip()[:5].rstrip(":"))
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def send_time_of(e: dict) -> time:
    """Send time of the reminder as time object (DEFAULT_SEND_TIME if the stored one is invalid)."""
    t = parse_time(e.get("send_time")) or DEFAULT_SEND_TIME
    return time(int(t[:2]), int(t[3:]))


# small parsers for values from JSON or form fields (strings, numbers, booleans mixed)
def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "x")


def _date(v) -> str | None:
    try:
        return date.fromisoformat(str(v).strip()[:10]).isoformat() if v else None
    except ValueError:
        return None


def _int(v, default: int | None = None) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def parse_steps(raw) -> list[dict]:
    """[{"before": 30, "every": 7}, …] or [(30, 7), …]; rows with both fields empty are dropped, invalid numbers
    become -1 (reported by validate_entry). Order is kept – validate_entry checks it."""
    out = []
    for s in raw or []:
        b, n = (s.get("before"), s.get("every")) if isinstance(s, dict) else (list(s) + [None, None])[:2]
        if str(b if b is not None else "").strip() == "" and str(n if n is not None else "").strip() == "":
            continue
        out.append({"before": _int(b, -1), "every": _int(n, -1)})
    return out


def old_steps(start: int) -> list[dict]:
    """The fixed schedule before 2.14 expressed as rows (for reminders saved before)."""
    rows = [(b, n) for b, n in OLD_STEPS if b <= start]
    if start > OLD_STEPS[0][0]:
        rows.insert(0, (start, 14))
    return [{"before": b, "every": n} for b, n in rows] or [{"before": max(start, 0), "every": 1}]


def validate_steps(start: int, steps: list[dict]) -> list[str]:
    """Problems of a send schedule as messages for the form (empty list = valid): start within SPAN_MIN..SPAN_MAX,
    1..MAX_STEPS rows, every row valid and <before> strictly decreasing, the first row not before "start"."""
    problems = []
    if not (SPAN_MIN <= (start or 0) <= SPAN_MAX):
        problems.append(f"“start sending” must be between {SPAN_MIN} and {SPAN_MAX} days before the due date")
    if not steps:
        problems.append("at least one send interval is needed")
    if len(steps) > MAX_STEPS:
        problems.append(f"at most {MAX_STEPS} send intervals")
    prev = None
    for i, s in enumerate(steps, 1):
        if s["before"] < 0 or s["every"] < 1 or s["every"] > EVERY_MAX:
            problems.append(f"interval {i}: enter the days before the due date (0 or more) and how often "
                            f"(every 1–{EVERY_MAX} days)")
            continue
        if i == 1 and start and s["before"] > start:
            problems.append(f"interval 1: {s['before']} days is earlier than “start sending” ({start} days) – "
                            "it would never apply")
        if prev is not None and s["before"] >= prev:
            problems.append(f"interval {i}: {s['before']} days must be smaller than interval {i - 1} "
                            f"({prev} days)")
        prev = s["before"]
    return problems


def describe_steps(e: dict) -> str:
    """The schedule as one line of text (web UI)."""
    rows = " · ".join(f"from {s['before']} d: every {s['every']} d" for s in e.get("steps", []))
    return f"from {e.get('start')} days before: {rows}"


def parse_recipients(value) -> list[str]:
    """Free-typed addresses (list or text separated by , ; or blanks) without duplicates (case-insensitive).
    Only for the field "recipients" of reminders from before 2.13 – newer ones use the recipient list."""
    items = value if isinstance(value, list) else re.split(r"[,;\s]+", str(value or ""))
    out: list[str] = []
    for a in items:
        a = str(a).strip()
        if a and a.lower() not in {x.lower() for x in out}:
            out.append(a)
    return out


def normalize_entry(raw: dict, default_time: str = DEFAULT_SEND_TIME) -> dict:
    """A reminder from the file or the form in the current shape: all fields present, types and lengths fixed, older
    formats converted (pre-2.14 schedule, pre-3.0 own texts -> "legacy"). Invalid values are kept in a form that
    validate_entry() reports (e.g. span 0, step -1) instead of being silently replaced. default_time = send time for
    entries without one (version-1 files: the former global send hour)."""
    e = new_entry()
    st = raw.get("send_time")
    e["send_time"] = default_time if st is None else (parse_time(st) or str(st))   # invalid -> validate_entry
    e["id"] = str(raw.get("id") or e["id"])
    e["mailbox"] = str(raw.get("mailbox") or "").strip().lower()
    e["name"] = str(raw.get("name") or "").strip()[:NAME_MAX]
    e["customer"] = " ".join(str(raw.get("customer") or "").split())[:NAME_MAX]
    e["target"] = _date(raw.get("target")) or ""
    try:
        e["span"] = int(str(raw.get("span", DEFAULT_SPAN)).strip())
    except ValueError:
        e["span"] = 0                                      # reported by validate_entry
    # schedule: reminders from before 2.14 have none -> start = time span, old fixed intervals
    if raw.get("start") in (None, "") and "steps" not in raw:
        e["start"] = e["span"]
        e["steps"] = old_steps(e["span"])
    else:
        e["start"] = _int(raw.get("start"), 0)
        e["steps"] = parse_steps(raw.get("steps"))
    e["recipients"] = parse_recipients(raw.get("recipients"))          # addresses typed in before 2.13
    ids = raw.get("recipient_ids") or []
    e["recipient_ids"] = list(dict.fromkeys(str(i).strip() for i in ids if str(i).strip()))
    e["instructions"] = str(raw.get("instructions") or "").replace("\r\n", "\n")[:INSTRUCTIONS_MAX]
    e["active"] = _bool(raw.get("active", True))
    e["last_sent"] = _date(raw.get("last_sent"))
    e["last_attempt"] = _date(raw.get("last_attempt"))
    try:
        e["sent_count"] = max(0, int(raw.get("sent_count") or 0))
    except (TypeError, ValueError):
        e["sent_count"] = 0
    e["last_error"] = raw.get("last_error") or None
    e["done_at"] = raw.get("done_at") or None
    e["done_by"] = raw.get("done_by") or None
    e["created"] = raw.get("created") or None
    e["created_by"] = str(raw.get("created_by") or "").strip()
    e["escalate_after"] = _int(raw.get("escalate_after"), -1) if raw.get("escalate_after") not in (None, "") else 0
    ids = raw.get("escalate_ids") or []
    e["escalate_ids"] = list(dict.fromkeys(str(i).strip() for i in ids if str(i).strip()))
    e["template_id"] = str(raw.get("template_id") or "").strip()    # subject, text and format come from it
    ids = raw.get("done_notify_ids") or []
    e["done_notify_ids"] = list(dict.fromkeys(str(i).strip() for i in ids if str(i).strip()))
    e["done_subject"] = " ".join(str(raw.get("done_subject") or "").split())[:SUBJECT_MAX]
    e["done_body"] = str(raw.get("done_body") or "").replace("\r\n", "\n")[:INSTRUCTIONS_MAX]
    lg = raw.get("legacy")
    if isinstance(lg, dict) and str(lg.get("body") or "").strip():
        e["legacy"] = _legacy(lg)
    elif "instructions" not in raw and "body" in raw:               # saved before 3.0: own subject and text
        e["legacy"] = _legacy({**raw, "template_id": e["template_id"]})
        e["_migrate"] = True                                          # decided in load() against the templates
    hist = raw.get("history") or []
    e["history"] = [h for h in hist if isinstance(h, dict)][:HISTORY_MAX]
    return e


def _legacy(raw: dict) -> dict:
    """Subject and text a reminder had before 3.0 (kept for reference until a template is chosen)."""
    return {"subject": " ".join(str(raw.get("subject") or "").split())[:SUBJECT_MAX],
            "body": str(raw.get("body") or "").replace("\r\n", "\n"),
            "format": str(raw.get("format") or "text").strip().lower(),
            "template_id": str(raw.get("template_id") or "").strip()}


def with_customer(e: dict, path: Path) -> dict:
    """The reminder with the contact fields of its customer (customers.json next to the reminders file) for the
    {customer_…} placeholders."""
    from . import customers as cu                    # imports this module – so not at the top
    try:
        c = cu.find(Path(path).parent / cu.FILE_NAME, e.get("customer"))
    except Exception as exc:                         # a broken customer list must not stop the reminder mails
        log.warning("Customer list could not be read: %s", exc)
        c = None
    return {**e, "customer_info": c or {}}


def templates_index(path: Path) -> dict[str, dict]:
    """{id: template} of reminder_templates.json next to the reminders file."""
    from . import reminder_templates as rt           # imports this module – so not at the top
    return {t["id"]: t for t in rt.load(Path(path).parent / TEMPLATES_FILE)}


def resolve(e: dict, templates: dict[str, dict] | None) -> dict:
    """The reminder with subject, text and format of its template – what render_mail() / subject() need.
    Without (existing) template: empty text."""
    t = (templates or {}).get(e.get("template_id") or "")
    if t is None:
        return {**e, "subject": "", "body": "", "format": "text"}
    return {**e, "subject": t.get("subject") or "", "body": t.get("body") or "", "format": t.get("format") or "text"}


def template_problem(e: dict, templates: dict[str, dict] | None) -> str | None:
    """Why the reminder cannot be sent because of its template (none chosen / deleted) – None if fine."""
    if not e.get("template_id"):
        return "no template chosen – every reminder mail is based on a template"
    if templates is not None and e["template_id"] not in templates:
        return "its template no longer exists – choose another one"
    return None


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def resolve_recipients(e: dict, recipients: dict[str, dict] | None) -> list[tuple[str, str]]:
    """(address, display name) of everybody who gets this reminder: the active entries of the recipient list it
    refers to, plus addresses typed in before 2.13 (their display name is the address)."""
    out: list[tuple[str, str]] = []
    for rid in e.get("recipient_ids", []):
        r = (recipients or {}).get(rid)
        if r and r.get("active") and r.get("email"):
            out.append((r["email"], r.get("name") or r["email"]))
    out += [(a, a) for a in e.get("recipients", [])]
    seen, unique = set(), []
    for addr, name in out:
        if addr.lower() not in seen:
            seen.add(addr.lower())
            unique.append((addr, name))
    return unique


def validate_entry(e: dict, known_mailboxes: list[str] | None = None,
                   recipients: dict[str, dict] | None = None, templates: dict[str, dict] | None = None) -> list[str]:
    """Problems of a reminder as messages for the form and the send log (empty list = valid). Also checked right
    before every mail (ReminderService.send()), so a reminder that became invalid is not sent.
    known_mailboxes / recipients = {id: recipient} / templates = {id: template}: checked against these if given
    (None: only that a value is set)."""
    problems = []
    if not e.get("mailbox"):
        problems.append("no mailbox selected")
    elif known_mailboxes is not None and e["mailbox"] not in {m.lower() for m in known_mailboxes}:
        problems.append(f"mailbox {e['mailbox']} is not configured")
    if not e.get("name"):
        problems.append("the reminder needs a name (it identifies it in the list and in {name})")
    if not e.get("target"):
        problems.append("please enter a valid due date")
    if not (SPAN_MIN <= int(e.get("span") or 0) <= SPAN_MAX):
        problems.append(f"the time span must be between {SPAN_MIN} and {SPAN_MAX} days")
    problems += validate_steps(e.get("start") or 0, e.get("steps") or [])
    if not parse_time(e.get("send_time")):
        problems.append("please enter a valid send time (HH:MM)")
    if not e.get("recipients") and not e.get("recipient_ids"):
        problems.append("at least one recipient is needed")
    elif recipients is not None and not resolve_recipients(e, recipients):
        problems.append("none of the recipients is active any more")
    bad = [a for a in e.get("recipients", []) if not _EMAIL.match(a)]
    if bad:
        problems.append("not a valid e-mail address: " + ", ".join(bad))
    tp = template_problem(e, templates)
    if tp:
        problems.append(tp)
    esc = e.get("escalate_after") or 0
    if not 0 <= esc <= ESCALATE_MAX:
        problems.append(f"escalation: enter 0 (off) to {ESCALATE_MAX} days after the due date")
    elif esc and not e.get("escalate_ids"):
        problems.append("escalation: choose at least one recipient for the escalation (or set 0 days = off)")
    return problems


def escalation_recipients(e: dict, recipients: dict[str, dict] | None, field: str = "escalate_ids") -> list[tuple[str, str]]:
    """(address, display name) of the active recipients whose ids are in e[field] – the escalation recipients, or with
    field="done_notify_ids" those of the done notification."""
    out = []
    for rid in e.get(field, []):
        r = (recipients or {}).get(rid)
        if r and r.get("active") and r.get("email"):
            out.append((r["email"], r.get("name") or r["email"]))
    return out


# ------------------------------------------------------------------ file
def load(path: Path) -> dict:
    """{"version": n, "entries": [normalized reminders]} of reminders.json (empty if missing). "version" is the one
    in the file, so migrate_file() can tell whether it still has to be rewritten. Callers that modify and save hold
    LOCK around load() + save()."""
    data = {"version": 2, "entries": []}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8") or "{}")
        # version 1 had one global send hour – reminders without their own time take it over
        try:
            old = f"{int(raw['send_hour']):02d}:00" if 0 <= int(raw.get("send_hour", -1)) <= 23 else DEFAULT_SEND_TIME
        except (TypeError, ValueError):
            old = DEFAULT_SEND_TIME
        data["entries"] = [normalize_entry(e, old) for e in raw.get("entries", []) if isinstance(e, dict)]
        data["version"] = raw.get("version", 1)
        pending = [e for e in data["entries"] if e.pop("_migrate", False)]
        if pending:
            _migrate(pending, templates_index(path))
    return data


def _migrate(entries: list[dict], templates: dict[str, dict]) -> None:
    """Reminders from before 3.0: identical to the linked template -> keep it; otherwise no template (manual)."""
    for e in entries:
        lg, t = e["legacy"], templates.get(e["template_id"])
        if t and (t["subject"], t["body"].strip(), t["format"]) == (lg["subject"], lg["body"].strip(), lg["format"]):
            e["legacy"] = None
        else:
            e["template_id"] = ""


def migrate_file(path: Path) -> int:
    """Write reminders.json in the 3.0 format once (load() migrates on the fly anyway). Returns how many reminders
    need a template now."""
    with LOCK:
        if not Path(path).exists():
            return 0
        data = load(path)
        if data.get("version", 1) >= 3:
            return 0
        save(path, data)
        n = sum(1 for e in data["entries"] if not e["template_id"])
        log.info("Reminders converted to version 3 (texts come from templates): %d of %d need a template",
                 n, len(data["entries"]))
        return n


def save(path: Path, data: dict) -> None:
    """Write reminders.json atomically (temp file + os.replace), always in the current format (version 3).
    Not locked itself – call it under LOCK."""
    out = {"version": 3, "entries": [normalize_entry(e) for e in data.get("entries", [])]}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".reminders-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def remove_recipient(path: Path, recipient_id: str) -> int:
    """A recipient was deleted from the list: drop it from all reminders – as recipient, escalation recipient and
    done-notification recipient. Returns how many reminders changed."""
    with LOCK:
        data = load(path)
        n = 0
        for e in data["entries"]:
            changed = False
            for key in ("recipient_ids", "escalate_ids", "done_notify_ids"):
                ids = e.get(key) or []
                if recipient_id in ids:
                    e[key] = [i for i in ids if i != recipient_id]
                    changed = True
            n += changed
        if n:
            save(path, data)
        return n


def rename_customer(path: Path, old: str, new: str) -> int:
    """After renaming a customer in the list: change the reminders that use the old name. Returns how many."""
    with LOCK:
        data = load(path)
        n = 0
        for e in data["entries"]:
            if e["customer"] and e["customer"].lower() == old.lower():
                e["customer"], n = new, n + 1
        if n:
            save(path, data)
        return n


def sort_key(e: dict):
    """Order of the reminder list: by due date (none last), then by name."""
    return (e.get("target") or "9999", e.get("name", "").lower())


# ----------------------------------------------------------------- schedule
def days_left(e: dict, today: date) -> int | None:
    """Days until the due date (0 = due today, negative = overdue); None without a valid due date."""
    t = _date(e.get("target"))
    return (date.fromisoformat(t) - today).days if t else None


def interval(e: dict, left: int) -> int:
    """Days between two mails at <left> days before the due date: the row with the smallest 'before' that is still
    >= left. Between 'start' and the first row the first row applies; when overdue, the last row."""
    steps = [s for s in e.get("steps") or [] if s.get("every", 0) >= 1]
    if not steps:
        return 1
    every = steps[0]["every"]
    for s in steps:                     # <before> is strictly decreasing, so the last match is the smallest one
        if s["before"] >= left:
            every = s["every"]
    return every


def in_window(e: dict, today: date) -> bool:
    """Is today at most "start" days before the due date (or after it)? Before that no mails are sent."""
    left = days_left(e, today)
    return left is not None and left <= int(e.get("start") or 0)


def is_due(e: dict, today: date, now_time: time | None = None) -> bool:
    """Should a reminder go out on this day (and, with now_time, already now – i.e. is its send time reached)?"""
    if not e.get("active") or not in_window(e, today):
        return False
    if now_time is not None and now_time < send_time_of(e):
        return False
    if e.get("last_error") and _date(e.get("last_attempt")) == today.isoformat():
        return False                                    # failed today – next try tomorrow (or the ✉ button)
    last = _date(e.get("last_sent"))
    if not last:
        return True
    # the interval of the row that applies today – so the mails get more frequent as the due date comes closer
    return (today - date.fromisoformat(last)).days >= interval(e, days_left(e, today))


def next_send(e: dict, now: datetime) -> datetime | None:
    """When the next mail goes out (for the web UI) – None if disabled or invalid. Simulates is_due() day by day,
    assuming nothing is sent in between (last_sent stays as it is)."""
    today = now.date()
    if not e.get("active") or days_left(e, today) is None or not e.get("start"):
        return None
    at = send_time_of(e)
    for i in range(0, SPAN_MAX + 400):      # start <= SPAN_MAX days before the due date – plus a margin
        d = today + timedelta(days=i)
        if is_due(e, d):
            # today and the send time already passed: it goes out at the next worker check, i.e. "now"
            return datetime.combine(d, at) if i or now.time() < at else now.replace(second=0, microsecond=0)
    return None


# ------------------------------------------------------------------ wording of the days left
# Settings → Reminder defaults → "Wording of the days left" (settings.json key "reminder_wording"), so reminders can be
# sent in another language. {n} = number of days. "status" = placeholder {status} (and history / web UI), "subject" =
# the tag of the built-in subject "<name> [<tag>]". Empty = built-in (German) text.
WORDING_CASES = [            # case, label, built-in {status}, built-in subject tag, English suggestion ({status}, tag)
    ("days", "Several days left", "noch {n} Tage", "Noch {n} Tage", "{n} days left", "{n} days left"),
    ("day", "One day left", "noch 1 Tag", "Noch 1 Tag", "1 day left", "1 day left"),
    ("today", "Due today", "heute fällig", "Heute fällig", "due today", "Due today"),
    ("overdue_day", "Overdue by one day", "seit 1 Tag überfällig", "Überfällig seit 1 Tag",
     "overdue by 1 day", "Overdue by 1 day"),
    ("overdue_days", "Overdue by several days", "seit {n} Tagen überfällig", "Überfällig seit {n} Tagen",
     "overdue by {n} days", "Overdue by {n} days"),
]
WORDING_KINDS = ("status", "subject")
WORDING_MAX = 80
# date format of the placeholder {target} in reminder mails (same settings key, "date_format")
DATE_FORMATS = {"%d.%m.%Y": "DD.MM.YYYY", "%d/%m/%Y": "DD/MM/YYYY", "%d-%m-%Y": "DD-MM-YYYY",
                "%m/%d/%Y": "MM/DD/YYYY", "%Y-%m-%d": "YYYY-MM-DD (ISO 8601)", "%Y/%m/%d": "YYYY/MM/DD"}
DEFAULT_DATE_FORMAT = "%d.%m.%Y"
_wording: dict[str, str] = {}


def wording_defaults() -> dict[str, str]:
    """Built-in texts, keys "status_days", "subject_days", … and "date_format"."""
    out = {}
    for case, _label, status, tag, _es, _et in WORDING_CASES:
        out[f"status_{case}"], out[f"subject_{case}"] = status, tag
    out["date_format"] = DEFAULT_DATE_FORMAT
    return out


def wording_english() -> dict[str, str]:
    """English suggestions for the wording (button in the settings form) – same keys as wording_defaults()."""
    out = {}
    for case, _label, _s, _t, status, tag in WORDING_CASES:
        out[f"status_{case}"], out[f"subject_{case}"] = status, tag
    return out


def clean_wording(raw) -> dict[str, str]:
    """Only known keys with a non-empty value that differs from the built-in text; whitespace collapsed."""
    raw = raw if isinstance(raw, dict) else {}
    defaults = wording_defaults()
    out = {}
    for key, default in defaults.items():
        v = " ".join(str(raw.get(key) or "").split())[:WORDING_MAX]
        if key == "date_format" and v not in DATE_FORMATS:
            continue
        if v and v != default:
            out[key] = v
    return out


def set_wording(raw) -> dict[str, str]:
    """Set the own wording (from settings.json); returns the cleaned own values."""
    global _wording
    _wording = clean_wording(raw)
    return dict(_wording)


def wording() -> dict[str, str]:
    """All texts in effect: own ones, otherwise the built-in ones."""
    return {**wording_defaults(), **_wording}


def wording_custom() -> bool:
    """Is an own wording set (Settings shows "built-in" otherwise)?"""
    return bool(_wording)


def _case(left: int) -> str:
    """Which WORDING_CASES row applies to this number of days left."""
    if left > 1:
        return "days"
    if left == 1:
        return "day"
    if left == 0:
        return "today"
    return "overdue_day" if left == -1 else "overdue_days"


def _worded(kind: str, left: int) -> str:
    """Text of kind "status" or "subject" for <left> days, {n} = number of days (always positive)."""
    return wording()[f"{kind}_{_case(left)}"].replace("{n}", str(abs(left)))


def status_text(left: int) -> str:
    """“noch 5 Tage” / “heute fällig” / “seit 2 Tagen überfällig” – or the own wording."""
    return _worded("status", left)


def format_date(d: date) -> str:
    """Due date as in reminder mails ({target}) – in the date format in effect."""
    return d.strftime(wording()["date_format"])


def default_subject_hint() -> str:
    """For input placeholders: "{name} [Noch N Tage]" in the wording in effect."""
    return "{name} [" + wording()["subject_days"].replace("{n}", "N") + "]"


def subject(e: dict, today: date) -> str:
    """Subject of the reminder mail: the subject of its template (e = resolve()d reminder) with the
    SUBJECT_PLACEHOLDERS filled in – or, if empty, the built-in "<name> [Noch N Tage]" in the wording in effect."""
    left = days_left(e, today) or 0
    own = " ".join(str(e.get("subject") or "").split())
    if own:
        values = {k: v for k, v in _values(e, today, None).items() if k in SUBJECT_PLACEHOLDERS}
        return _fill(own, values)[:SUBJECT_MAX]
    return f"{e['name']} [{_worded('subject', left)}]"


# ------------------------------------------------------------------ placeholders and rendering
def _values(e: dict, today: date, base_url: str | None) -> dict:
    """{placeholder: value} of all PLACEHOLDERS for this reminder on this day (plain text, not escaped)."""
    left = days_left(e, today) or 0
    target = format_date(date.fromisoformat(e["target"])) if e.get("target") else "–"
    # "user_display" is not stored – it is the recipient's name, set per mail when sending / previewing
    values = {"name": e.get("name", ""), "customer": e.get("customer", ""),
              "username": e.get("user_display") or "", "target": target, "days": str(left), "status": status_text(left),
              "span": str(e.get("span", "")), "mailbox": e.get("mailbox", ""), "appinstance": app_name(), "applogo": "",
              "link": f"{base_url.rstrip('/')}/reminders/{e.get('id', '')}" if base_url else "", "instructions": ""}
    info = e.get("customer_info") or {}             # not stored – set by with_customer() before sending / previewing
    values.update({k: str(info.get(field) or "") for k, (field, _d) in CUSTOMER_PLACEHOLDERS.items()})
    values["instructions"] = _instructions(e, values)
    return values


_default_instructions = ""


def set_default_instructions(text) -> str:
    """Settings → Reminder defaults: used for {instructions} of every reminder whose own instructions are empty
    (settings.json key "reminder_default_instructions")."""
    global _default_instructions
    _default_instructions = str(text or "").replace("\r\n", "\n")[:INSTRUCTIONS_MAX].strip()
    return _default_instructions


def default_instructions() -> str:
    """The default instructions of the settings ("" if none)."""
    return _default_instructions


def effective_instructions(e: dict) -> str:
    """The reminder's own instructions – or, if empty, the default instructions."""
    return str(e.get("instructions") or "").strip() or _default_instructions


def _instructions(e: dict, values: dict) -> str:
    """The instructions in effect with the other placeholders filled in ({instructions} itself stays empty)."""
    return _fill(effective_instructions(e), {**values, "instructions": ""}).strip()


def _de(iso: str | None) -> str:
    """ISO date -> DD.MM.YYYY (fixed, for the history – not the configurable date format); "–" if invalid."""
    try:
        return date.fromisoformat(str(iso)[:10]).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return "–"


def _fill(template: str, values: dict) -> str:
    """{name} or with a maximum length {name:N}; unknown placeholders stay."""
    return fill(template, values)


def render_body(e: dict, today: date, base_url: str | None = None) -> str:
    """The text with the placeholders filled in (plain text – also the source for Markdown)."""
    text = _fill(e.get("body") or "", _values(e, today, base_url))
    # empty placeholders (no instructions, no link …) leave blank lines – at most one empty line in a row
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def render_html(e: dict, today: date, base_url: str | None = None, logo_src: str | None = None) -> str:
    """Markdown -> HTML mail. Placeholder values are escaped (a '<' in a name stays text), the link is clickable.
    {applogo} becomes the uploaded logo – by default as inline image (cid:), logo_src overrides it (preview)."""
    import html as html_mod
    import markdown
    def esc(s: str) -> str:
        return html_mod.escape(s, quote=True)       # also safe inside attributes of raw HTML in a template

    # values are shortened ({name:N}) as text and escaped afterwards; these ones already are HTML
    values = _values(e, today, base_url)
    html_values = {"applogo": ""}
    if values["link"]:
        html_values["link"] = f"<{esc(values['link'])}>"            # Markdown autolink
    if branding.image_path("logo") is not None:
        src = logo_src or f"cid:{branding.LOGO_CID}"
        html_values["applogo"] = (f'<img src="{html_mod.escape(src)}" alt="{html_mod.escape(app_name())}" '
                                  'style="max-height:64px;max-width:240px;border:0">')
    # instructions are Markdown too: escaped like a value, then filled with the (escaped) values
    html_values["instructions"] = fill(esc(effective_instructions(e)), values, escape=esc,
                                       html_values={**html_values, "instructions": ""}).strip()
    source = re.sub(r"\n{3,}", "\n\n", fill(e.get("body") or "", values, escape=esc,
                                             html_values=html_values)).strip()
    return HTML_FRAME.replace("{content}", markdown.markdown(source, extensions=MD_EXTENSIONS))


def render_mail(e: dict, today: date, base_url: str | None = None, preview: bool = False) -> tuple[str, bool]:
    """(body, is_html) as it is sent. preview: the logo is embedded (data: URI) instead of referenced as cid:."""
    if e.get("format") == "markdown":
        return render_html(e, today, base_url, branding.logo_data_uri() if preview else None), True
    return render_body(e, today, base_url), False


def uses_logo(e: dict) -> bool:
    """Does the text (directly or through the instructions it includes) contain {applogo}?"""
    ph, body = "{" + branding.LOGO_PLACEHOLDER + "}", e.get("body") or ""
    return ph in body or ("{instructions}" in body and ph in effective_instructions(e))


def mail_attachments(e: dict) -> list[dict]:
    """Inline attachments a reminder mail needs: the logo, if the Markdown text uses {applogo}."""
    if e.get("format") == "markdown" and uses_logo(e):
        logo = branding.logo_attachment()
        return [logo] if logo else []
    return []


# ------------------------------------------------------------------ done
def mark_done(e: dict, today: date, by: str) -> dict:
    """'Done': new due date = today + span. Today counts as notified, the next mail follows the schedule.
    Changes e in place (and returns it) and notes it in the history; the caller saves the file and then sends the
    done notification (ReminderService.send_done_notice() with the old due date)."""
    old = e.get("target")
    e["target"] = (today + timedelta(days=int(e["span"]))).isoformat()
    left = days_left({"target": old}, today) if old else None
    when = "" if left is None else (" (" + status_text(left) + ")")
    add_history(e, "done", f"due date {_de(old)}{when} → {_de(e['target'])}", by)
    e["done_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    e["done_by"] = by
    e["last_sent"] = today.isoformat()
    e["last_error"] = None
    return e


def done_notice_recipients(e: dict, recipients: dict[str, dict] | None) -> list[tuple[str, str]]:
    """(address, display name) of the active recipients of the done notification."""
    return escalation_recipients(e, recipients, "done_notify_ids")


def done_notice(e: dict, old_target: str | None, done_by: str, done_at: datetime, today: date,
                recipient: str = "", base_url: str | None = None) -> tuple[str, str]:
    """(subject, text) of the done notification – e is the reminder after "Done" (its target is the new due date).
    Always plain text: own done_subject / done_body of the reminder, or DEFAULT_DONE_SUBJECT / DEFAULT_DONE_BODY."""
    values = _values({**e, "user_display": recipient}, today, base_url)
    left = days_left({"target": old_target}, today) if old_target else None
    values.update({"done_by": done_by or "–", "done_at": done_at.strftime("%d.%m.%Y %H:%M"),
                   "old_target": format_date(date.fromisoformat(old_target[:10])) if old_target else "–",
                   "old_status": status_text(left) if left is not None else "–"})
    subj_values = {k: v for k, v in values.items() if k in DONE_SUBJECT_PLACEHOLDERS}
    subj = _fill(e.get("done_subject") or DEFAULT_DONE_SUBJECT, subj_values)
    body = _fill(str(e.get("done_body") or "").strip() or DEFAULT_DONE_BODY, values)
    return " ".join(subj.split())[:SUBJECT_MAX], re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"


# ------------------------------------------------------------------ sending
class PartialSend(Exception):
    """The mail went to some recipients (sent) but not to others (failed = error text)."""

    def __init__(self, sent: list[str], failed: str):
        super().__init__(failed)
        self.sent, self.failed = sent, failed


@dataclass
class SendResult:
    """Outcome of one reminder in a run (ok also for a partial send; error then names the failed recipients)."""
    entry_id: str
    name: str
    mailbox: str
    ok: bool
    error: str | None = None


class ReminderService:
    """Sends reminder mails and done notifications through Graph and writes the result back to reminders.json.

    Created by the worker (run() every minute) and by the web UI (✉ "send now", done notification) – a new instance
    each time, so a changed configuration applies at once.
    graph = GraphClient (send_mail), path = reminders.json, mailboxes = configured mailboxes (a reminder of a mailbox
    that is no longer configured is not sent), base_url = for {link} (default: env MAILROUTER_BASE_URL).
    """

    def __init__(self, graph, store, path: Path, mailboxes: list[str], base_url: str | None = None,
                 recipients=None, templates=None):
        self.graph = graph
        self.store = store
        self.path = Path(path)
        self.mailboxes = mailboxes
        # () -> {id: recipient} of the recipient list (read fresh for every reminder, so changes apply right away)
        self.recipients = recipients or (lambda: {})
        # () -> {id: template}, also read fresh for every reminder: a changed template applies to the next mail
        self.templates = templates or (lambda: templates_index(self.path))
        self.base_url = base_url if base_url is not None else (os.environ.get("MAILROUTER_BASE_URL") or "").strip() or None
        self.last_escalated: list[str] = []     # escalation addresses of the last send() – for log and history

    def send(self, e: dict, today: date) -> list[str]:
        """One mail per recipient ({username} = their display name). Returns the addresses it went to; raises if it
        went to nobody, PartialSend if it went to some. Does not write the file (send_one() does)."""
        index, tindex = self.recipients(), self.templates()
        problems = validate_entry(e, self.mailboxes, index, tindex)
        if problems:
            raise ValueError("; ".join(problems))
        e = with_customer(resolve(e, tindex), self.path)
        if not e["body"].strip():
            raise ValueError("the text of the template is empty")
        sent, failed = [], []
        targets = [(a, n, False) for a, n in resolve_recipients(e, index)]
        if escalated(e, today):              # overdue long enough: the escalation recipients get it too
            have = {a.lower() for a, _n, _x in targets}
            targets += [(a, n, True) for a, n in escalation_recipients(e, index) if a.lower() not in have]
        self.last_escalated = [a for a, _n, esc in targets if esc]
        for addr, display, esc in targets:
            body, is_html = render_mail({**e, "user_display": display}, today, self.base_url)
            subj = (ESCALATION_PREFIX if esc else "") + subject(e, today)
            extra = {"attachments": files} if (files := mail_attachments(e)) else {}
            try:
                self.graph.send_mail([addr], subj[:SUBJECT_MAX], body, html=is_html, sender=e["mailbox"], **extra)
                sent.append(addr)
            except Exception as exc:
                failed.append(f"{addr}: {exc}")
        if failed and not sent:
            raise RuntimeError("; ".join(failed))
        if failed:
            raise PartialSend(sent, "; ".join(failed))
        return sent

    def _record(self, entry_id: str, today: date, error: str | None, sent: bool,
                history: tuple[str, str, str] | None = None) -> None:
        """Write the send state back – reload first so edits made in the meantime are kept."""
        with LOCK:
            data = load(self.path)
            for x in data["entries"]:
                if x["id"] == entry_id:
                    x["last_error"] = error
                    x["last_attempt"] = today.isoformat()
                    if sent:
                        x["last_sent"] = today.isoformat()
                        x["sent_count"] = int(x.get("sent_count") or 0) + 1
                    if history:
                        add_history(x, *history)
            save(self.path, data)

    def send_one(self, e: dict, today: date | None = None, by: str = "") -> SendResult:
        """Send one reminder now (no is_due() check), log it and record state and history in reminders.json.
        by = user who pressed ✉ ("" for the worker). Never raises – the error is in the result."""
        today = today or today_local()
        res = SendResult(entry_id=e["id"], name=e["name"], mailbox=e["mailbox"], ok=False)
        sent = False
        self.last_escalated = []
        status = status_text(days_left(e, today) or 0)
        try:
            to = self.send(e, today)
            res.ok = sent = True
            log.info("[%s] Reminder '%s' sent to %s – %s", e["mailbox"], e["name"], ", ".join(to), status)
            hist = ("sent", f"to {', '.join(to)} – {status}", by)
        except PartialSend as exc:        # some got it: counts as sent (no repeat for them), the rest is reported
            sent = True
            res.error = f"not sent to {exc.failed}"
            log.error("[%s] Reminder '%s' sent to %s, but not to %s", e["mailbox"], e["name"], ", ".join(exc.sent),
                      exc.failed)
            hist = ("partly", f"to {', '.join(exc.sent)}, failed: {exc.failed}", by)
        except Exception as exc:
            res.error = str(exc)
            log.error("[%s] Reminder '%s' could not be sent: %s", e["mailbox"], e["name"], exc)
            hist = ("failed", str(exc)[:500], by)
        if sent and self.last_escalated:
            log.warning("[%s] Reminder '%s' escalated to %s – %s", e["mailbox"], e["name"],
                        ", ".join(self.last_escalated), status)
            hist = ("escalated", hist[1] + f" (escalation: {', '.join(self.last_escalated)})", by)
        self._record(e["id"], today, res.error, sent, hist)
        return res

    def send_done_notice(self, e: dict, old_target: str | None, done_by: str, by: str = "",
                         now: datetime | None = None) -> tuple[list[str], str | None]:
        """After "Done": one mail per recipient of the done notification. Returns (addresses sent to, error text or
        None) and notes the result in the history of the reminder."""
        now = now or datetime.now().astimezone()
        targets = done_notice_recipients(e, self.recipients())
        if not targets:
            return [], None
        e = with_customer(e, self.path)
        sent, failed = [], []
        for addr, display in targets:
            subj, body = done_notice(e, old_target, done_by, now, now.date(), display, self.base_url)
            try:
                self.graph.send_mail([addr], subj, body, html=False, sender=e["mailbox"])
                sent.append(addr)
            except Exception as exc:
                failed.append(f"{addr}: {exc}")
        error = "; ".join(failed) or None
        if sent:
            log.info("[%s] Reminder '%s': done notification sent to %s", e["mailbox"], e["name"], ", ".join(sent))
        if error:
            log.error("[%s] Reminder '%s': done notification not sent to %s", e["mailbox"], e["name"], error)
        text = (f"to {', '.join(sent)}" if sent else "") + (("; " if sent else "") + f"failed: {error}" if error else "")
        with LOCK:                          # reload: the web UI saved the "Done" change just before
            data = load(self.path)
            for x in data["entries"]:
                if x["id"] == e["id"]:
                    add_history(x, "notified" if not error else ("notify_partly" if sent else "notify_failed"),
                                text[:500], by)
            save(self.path, data)
        return sent, error

    def run(self, now: datetime | None = None) -> list[SendResult]:
        """Send every reminder whose day has come and whose send time is reached (called every minute)."""
        now = now or datetime.now().astimezone()
        today = now.date()
        try:
            entries = load(self.path)["entries"]
        except Exception as exc:
            log.error("Reminders could not be read (%s): %s", self.path.name, exc)
            return []
        rank = {m.lower(): i for i, m in enumerate(self.mailboxes)}         # group order = mailbox order
        # one at a time, synchronously – the worker calls this under its own lock, so a slow Graph call also delays
        # the next mail processing run
        results = [self.send_one(e, today)
                   for e in sorted(entries, key=lambda e: (rank.get((e.get("mailbox") or "").lower(), len(rank)),
                                                           sort_key(e)))
                   if is_due(e, today, now.time().replace(tzinfo=None))]
        if results:
            log.info("Reminders: %d sent, %d failed", sum(r.ok for r in results), sum(not r.ok for r in results))
        return results
