"""Web UI: manage rules, control runs, view processed mails, inbox diagnostics, logs and settings.

`create_app()` is the Flask app factory; `__main__` calls it with the running background `worker`
(mailrouter.worker – it holds the loaded `Config`, the Graph client and the run status). Without a worker
(invalid config.yaml) the UI still starts so that an administrator can see and fix the error.

Everything lives inside `create_app()` as closures, so all helpers and routes share the same `config_path`,
`worker`, user store, locks and caches without globals. Map of the function, in file order:

  * app setup – session cookie (`_SessionInterface`: Secure flag automatic behind HTTPS), secret key in
    data/.secret_key, `TrustedProxyMiddleware` (real client IP from X-Forwarded-For), 5 MB request limit,
    12 h session lifetime, the built-in administrator from MAILROUTER_WEB_USER / _PASSWORD(_HASH)
  * helpers – `cfg()` (worker config, or config.yaml read again), rules file I/O (`load_entries`,
    `save_rules` with change history), `store()` (StateStore per request in `g`), mailbox numbering
  * guards – `guard_regex` (who may set which search regex) and `guard_rule` (what a non-administrator may not
    save: inline commands, foreign senders, internal webhook targets, risky regexes)
  * login – local users (data/users.json), the built-in emergency administrator and optional single sign-on
    with Entra ID (`SsoClient`); failed-login throttling per IP and per user name; e-mail notifications
  * permission model – `current_user`, `is_admin`, `can_write`, `can_see`, `can_edit` and the route decorators
    `login_required` / `writer_required` / `admin_required` (see the comment at "users / roles")
  * request hooks – access list (data/access.txt, runs first), CSRF token check for every POST, security
    headers, template context
  * route groups (section headers below): branding/health/login/SSO, dashboard + run control, rules,
    processed mails, inbox diagnostics, logs, settings, folder clean-up, executors, access list, users/account,
    reminders, reminder templates, search regex library, mail recipients, customers, …

More routes (open mail in Outlook, rule history/restore/simulation, reminder ICS feed and import, backup /
restore, messagerouter/monitoring settings, the PRTG and health APIs) live in web/extras.py. At the end
`create_app()` hands the helpers those routes need to `extras.register(app, SimpleNamespace(...))`, so they
use the same permission checks and state as the routes here.
"""
from __future__ import annotations

import hmac
import io
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask.sessions import SecureCookieSessionInterface
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, send_file,
                   session, url_for)
from markupsafe import escape
from werkzeug.security import check_password_hash

from .. import __version__, build_date
from .. import cleanup as fc
from .. import dedup as dd
from .. import state as st
from .. import text_defaults as td
from .. import watch as wt
from ..actions import get_actions
from ..config import (EXECUTOR_NAME, EXECUTOR_TIMEOUT_MAX, EXECUTOR_TIMEOUT_MIN, format_fingerprint, parse_executor,
                      yaml_executor_names, _EMAIL, CATCH_UP_DAYS_MAX, parse_addresses, CATCH_UP_DAYS_MIN, CATCH_UP_MODES, FOLDER_DEPTH_MAX,
                      FOLDER_DEPTH_MIN, RETENTION_MAX, RETENTION_MIN, Config, ConfigError)
from ..rules import (ATTACHMENT, COND_MAX_DEPTH, COND_MAX_LEAVES, NOTE_MAX, DELETE_MODES, FLAGS, IMPORTANCE, INBOX_TABS,
                     KEYWORD_LOGIC, LIMIT_MAX_DEFAULT, LIMIT_MAX_MAX, LIMIT_MINUTES_DEFAULT, LIMIT_MINUTES_MAX,
                     LIMITED_ACTIONS, ACTION_TEXT_FIELDS, ACTION_TEXT_KEYS, RULE_MODES, SEARCH_IN_LABELS, SEARCH_REGEX_MAX, SEARCH_REGEX_IN_LABELS, WEEKDAYS, MailView, build_ruleset,
                     condition_leaves, describe_condition, describe_time, migrate_action_texts, migrate_numbering, new_entry, next_number,
                     normalize_entry, read_entries, read_table_entries, save_entries, entry_regex_risks, extra_dict)
from ..graph import folder_aliases, same_folder
from ..netguard import internal_target
from ..regexguard import check as regex_check
from .. import numbering
from .. import saferegex
from .. import rule_history as rh
from ..templating import PLACEHOLDERS, SEARCH_FLAGS, search_named
from .. import access as acc
from .. import notify as nt
from ..sso import SsoClient, SsoError, SsoSettings
from .. import reminders as rm
from .. import reminder_templates as rt
from .. import customers as cu_store
from .. import recipients as rc
from .. import status_report as sr
from .. import monitoring as mon
from .. import dashboard as dash
from .. import system_checks as sc
from .. import messagerouter as mr
from .. import search_regexes as srx
from ..users import (ADMIN, FILE_NAME as USERS_FILE, POWERUSER, ROLE_HINTS, ROLES, THEMES, UserStore,
                     validate_password, validate_username)
from .logs import LEVELS, read_entries as read_log_entries
from .proxy import TrustedProxyMiddleware
from .. import branding
from ..branding import app_name
from ..branding import image_path as branding_image

log = logging.getLogger(__name__)


class _SessionInterface(SecureCookieSessionInterface):
    """Session cookie with the Secure flag also when MAILROUTER_COOKIE_SECURE is not set but the page came via
    HTTPS – so it never travels unencrypted once HTTPS is used, and plain-HTTP access in the LAN still works."""

    def get_cookie_secure(self, app) -> bool:
        mode = str(app.config.get("SESSION_COOKIE_SECURE") or "").strip().lower()
        if mode in ("1", "true", "yes", "on"):
            return True
        if mode in ("0", "false", "no", "off"):
            return False
        try:
            return request.is_secure
        except RuntimeError:                              # outside of a request
            return False


def int_arg(value, default: int, lo: int, hi: int) -> int:
    """A number from a query parameter, limited to lo..hi – the default for anything that is not a number (instead
    of a 500 error for ?page=abc)."""
    try:
        return min(max(int(value), lo), hi)
    except (TypeError, ValueError):
        return default


def referrer_path(default: str) -> str:
    """Where to go back after a form: the path of the Referer if it is a page of this server, otherwise default."""
    from urllib.parse import urlsplit
    ref = urlsplit(request.referrer or "")
    if ref.netloc and ref.netloc != request.host:
        return default
    target = (ref.path or "") + (f"?{ref.query}" if ref.query else "")
    return target if local_path(target) else default


def local_path(target: str) -> bool:
    """A redirect target on this server: "/rules?x=1" yes – "//evil.com", "/\\evil.com" (browsers read the
    backslash as a slash), "https://…" and anything with control characters no."""
    from urllib.parse import urlsplit
    t = str(target or "")
    if not t.startswith("/") or t.startswith("//") or "\\" in t or any(ord(c) < 32 or ord(c) == 127 for c in t):
        return False
    parts = urlsplit(t)
    return not parts.scheme and not parts.netloc

# processing state of a mail (state.py) -> (label, CSS class of the status pill)
STATUS_LABELS = {
    st.DONE: ("Done", "ok"),
    st.DELETED: ("Deleted", "ok"),
    st.FAILED_MOVED: ("Error", "err"),
    st.NO_MATCH: ("No rule", "muted"),
    st.LOOP: ("Ignored – sent by MailRouter", "muted"),
    st.ACTION_OK: ("Move pending", "warn"),
    st.ACTION_FAILED: ("Error, move pending", "err"),
    st.ERROR: ("Could not be read", "err"),
}
# extra states shown only on the inbox diagnostics page
INSPECT_LABELS = {
    **STATUS_LABELS,
    "not_yet_processed": ("Not processed yet", "warn"),
    "before_start": ("Ignored – received before start date", "muted"),
    "pending_full_scan": ("Waiting for full scan", "warn"),
}
TAB_LABELS = {"focused": "Focused", "other": "Other"}
RULE_STATS_DAYS = 30
# reminder fields shown in the history when they were changed in the form
REMINDER_FIELDS = {"name": "name", "mailbox": "mailbox", "customer": "customer",
                   "target": "due date", "span": "time span", "start": "start sending", "steps": "intervals",
                   "send_time": "send time", "recipient_ids": "recipients", "recipients": "recipients (typed in)",
                   "template_id": "template", "instructions": "instructions", "active": "active",
                   "escalate_after": "escalation", "escalate_ids": "escalation recipients",
                   "done_notify_ids": "done notification recipients", "done_subject": "done notification subject",
                   "done_body": "done notification text"}
REMINDER_EVENTS = {"created": "created", "changed": "changed", "sent": "sent", "partly": "partly sent",
                   "failed": "failed", "escalated": "escalated", "done": "done", "enabled": "enabled",
                   "disabled": "disabled", "imported": "imported", "notified": "done notification",
                   "notify_partly": "done notification partly sent", "notify_failed": "done notification failed"}


def sender_label(address: str | None, name: str | None = None) -> str:
    """'Name <address>' – or whatever part is known."""
    address, name = (address or "").strip(), (name or "").strip()
    if address and name and name.lower() != address.lower():
        return f"{name} <{address}>"
    if address:
        return address
    if name:
        return f"{name} (no address)"
    return "(no sender)"


def target_label(target: str | None) -> str:
    """Target folder for display; a target starting with "::" is a delete mode (shown with a bin icon)."""
    if not target:
        return "–"
    return "🗑 " + target.lstrip(":") if target.startswith("::") else target


def _tz() -> ZoneInfo:
    """Display time zone (TZ of the container, default Europe/Berlin; UTC if the name is unknown)."""
    try:
        return ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
    except Exception:
        return ZoneInfo("UTC")


def _secret_key(data_dir: Path) -> str:
    """Key that signs the session cookie: MAILROUTER_SECRET_KEY, else data/.secret_key (created once, mode 600) –
    so sessions survive a container restart."""
    if os.environ.get("MAILROUTER_SECRET_KEY"):
        return os.environ["MAILROUTER_SECRET_KEY"]
    f = data_dir / ".secret_key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        f.chmod(0o600)
    return f.read_text().strip()


BUILD = build_date()      # once per process: shown in the footer


def create_app(config_path: str | Path, worker=None, config_error: str | None = None,
               sso: SsoClient | None = None, access: "acc.AccessList | None" = None,
               notifier: "nt.Notifier | None" = None) -> Flask:
    """Build the Flask app for the web UI.

    config_path: data/config.yaml – its folder is the data directory (users, access list, secret key, branding).
    worker: the running background service; None when the configuration is invalid (then `config_error` holds
    the message shown to administrators and actions that need the service are refused).
    sso / access / notifier: injected by tests; by default built from the environment / data directory.
    """
    config_path = Path(config_path).resolve()
    data_dir = config_path.parent
    branding.set_data_dir(data_dir)
    try:                                   # name and wording also when config.yaml is invalid (Config.load sets them otherwise)
        _ov = Config.read_overrides(config_path) if config_path.exists() else {}
        branding.set_app_name(_ov.get("app_name"))
        rm.set_wording(_ov.get("reminder_wording"))
        rm.set_default_instructions(_ov.get("reminder_default_instructions"))
    except ConfigError:
        pass
    app = Flask(__name__)
    app.session_interface = _SessionInterface()
    app.wsgi_app = TrustedProxyMiddleware(app.wsgi_app)   # real client IP from X-Forwarded-For of trusted proxies
    app.secret_key = _secret_key(data_dir)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # "1" always, "0" never, empty: whenever the page was opened via HTTPS (also behind a proxy)
        SESSION_COOKIE_SECURE=os.environ.get("MAILROUTER_COOKIE_SECURE", "").strip(),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    )
    rules_lock = threading.Lock()             # one writer of rules.json at a time (read-modify-write in the routes)
    failed_logins: dict[str, deque] = defaultdict(deque)       # per client IP: 10 in 10 minutes
    failed_names: dict[str, deque] = defaultdict(deque)        # per user name: 30 in 10 minutes, whatever the IP
    folder_cache: dict[str, tuple[float, list[str]]] = {}     # mailbox -> (time read, folder paths) for /api/folders
    wk_cache: dict[str, dict[str, str]] = {}                  # mailbox -> real names of Inbox, Archive … (4.5)

    # the built-in administrator: always exists, also with SSO (emergency login); a random password is logged
    # when none is configured, so a fresh installation is never open
    web_user = os.environ.get("MAILROUTER_WEB_USER", "admin")
    pw_hash = os.environ.get("MAILROUTER_WEB_PASSWORD_HASH")
    pw_plain = os.environ.get("MAILROUTER_WEB_PASSWORD")
    if not pw_hash and not pw_plain:
        pw_plain = secrets.token_urlsafe(12)
        log.warning("MAILROUTER_WEB_PASSWORD is not set – temporary password for '%s': %s", web_user, pw_plain)
    # sessions of the built-in administrator end when its password changes
    builtin_pwv = hmac.new(app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key,
                           (pw_hash or pw_plain or "").encode(), "sha256").hexdigest()[:16]

    # ------------------------------------------------------------- helpers
    def cfg() -> Config | None:
        """The current configuration: the worker's (reloaded by it after changes), else config.yaml read now;
        None if it is invalid."""
        if worker is not None:
            return worker.config
        try:
            return Config.load(config_path)
        except ConfigError:
            return None

    def rules_path() -> Path:
        c = cfg()
        return c.rules_file if c else data_dir / "rules.json"

    def load_entries() -> list[dict]:
        p = rules_path()
        return read_entries(p) if p.exists() else []

    def snapshot(entries: list[dict]) -> list[dict]:
        """Deep copy of the rule entries – the "before" state for the change history."""
        return json.loads(json.dumps(entries))

    def save_rules(before: list[dict], after: list[dict], note: str = "") -> None:
        """Save the rules and write the change history (one entry per created / changed / deleted rule)."""
        save_entries(rules_path(), after)
        try:
            rh.record_diff(rh.history_path(rules_path()), before, after, current_user()["username"], note=note)
        except Exception as exc:          # the history must never block saving
            log.warning("Rule history could not be written: %s", exc)

    def store() -> st.StateStore | None:
        """The state database (processed mails, statistics, meta values) – one connection per request, closed in
        `_close`; None without a valid configuration."""
        c = cfg()
        if not c:
            return None
        if "store" not in g:
            g.store = st.StateStore(c.state_db)
        return g.store

    def mailbox_addresses() -> list[str]:
        """Configured mailboxes in group order (number in Settings → General)."""
        c = cfg()
        return [m.address for m in c.mailboxes] if c else []

    def mailbox_numbers() -> dict[str, int]:
        c = cfg()
        return {m.address.lower(): m.no for m in c.mailboxes} if c else {}

    def start_step(mailbox: str) -> tuple[int, int]:
        """Numbering of rules and clean-up folders of a mailbox (Settings → General → Mailboxes)."""
        c = cfg()
        m = c.mailbox_config(mailbox) if c and mailbox else None
        return (m.num_start, m.num_step) if m else (10, 10)

    def ruleset(entries=None):
        """Compile the entries like the worker does – gives the active rules and the problems per entry."""
        entries = load_entries() if entries is None else entries
        return build_ruleset(entries, get_actions(), label="position", offset=1, known_mailboxes=mailbox_addresses(),
                             regexes=regex_index())

    # ------------------------------------------------- search regex library (3.25)
    def regexes_file() -> Path:
        return srx.library_path(rules_path())

    def regex_index() -> dict[str, dict]:
        """All library regexes by id (rules refer to them with search_regex_id)."""
        return srx.index(srx.load(regexes_file()))

    def usable_regexes() -> list[dict]:
        """Library regexes the current user may choose in a rule (shared ones, own ones; all for administrators)."""
        me = current_user()["username"]
        return [r for r in srx.load(regexes_file()) if srx.usable_by(r, me, is_admin())]

    def guard_regex(entry: dict, existing: dict | None) -> dict:
        """Only administrators write search regexes: other users choose a library regex available to them or none;
        an own regex an administrator put into the rule stays as it is. Changes `entry` in place and returns it.

        search_regex_id in the form: "" = none, "_own" = the pattern typed into the rule, else a library id."""
        choice = entry.get("search_regex_id") or ""
        old_id = (existing or {}).get("search_regex_id") or ""
        old_own = "" if old_id else (existing or {}).get("search_regex") or ""
        if choice == "_own":
            entry["search_regex_id"] = ""
            if not is_admin():
                entry["search_regex"] = old_own
        elif choice:
            if not is_admin() and choice != old_id and choice not in {r["id"] for r in usable_regexes()}:
                entry["search_regex_id"], entry["search_regex"] = old_id, old_own    # not allowed: unchanged
            else:
                entry["search_regex"] = ""              # the pattern comes from the library
        else:
            entry["search_regex"] = ""
        return entry

    def guard_rule(entry: dict, existing: dict | None) -> list[str]:
        """What the current user may not save in this rule – these problems cannot be overridden with "save anyway".
        Non-administrators: a mailbox is required; in 'Extra JSON' no own command line (inline) and no sender
        (from) outside their own mailboxes; webhooks / Teams channels only to public addresses. Everybody: no
        pattern that can stall the worker (ReDoS).

        Values that are unchanged against `existing` are accepted – a power user can still save a rule into
        which an administrator put such a value."""
        problems = entry_regex_risks(entry)
        if is_admin():
            return problems
        if not entry["mailbox"]:
            problems.append("choose a mailbox")
        new, old = extra_dict(entry), extra_dict(existing)
        if "inline" in new and new["inline"] != old.get("inline"):
            problems.append("Extra JSON: only administrators may set an own command line ('inline')")
        sender = str(new.get("from") or "").strip().lower()
        if sender and sender != str(old.get("from") or "").strip().lower() and not can_edit(sender):
            problems.append(f"Extra JSON: 'from' may only be a mailbox you may change – {sender} is not one")
        for key, label in (("webhook_url", "Webhook"), ("teams_webhook", "Teams channel")):
            # SSRF guard for the form field and the same key in Extra JSON: a new https:// URL must not point to an
            # internal / private address (names of configured webhooks are not URLs and pass)
            for value, before in ((entry.get(key), (existing or {}).get(key)), (new.get(key), old.get(key))):
                value = str(value or "").strip()
                if value.lower().startswith("https://") and value != str(before or "").strip():
                    why = internal_target(value)
                    if why:
                        problems.append(f"{label}: {why}")
        return problems

    def check_password(user: str, pw: str) -> bool:
        """Credentials of the built-in administrator – constant-time compare, both parts always checked."""
        ok_user = hmac.compare_digest(user.encode(), web_user.encode())
        if pw_hash:
            ok_pw = check_password_hash(pw_hash, pw)
        else:
            ok_pw = hmac.compare_digest(pw.encode(), pw_plain.encode())
        return ok_user and ok_pw

    users = UserStore(data_dir / USERS_FILE)

    # single sign-on with Entra ID: then only Microsoft accounts (+ the built-in emergency admin) can log in
    if sso is None:
        settings_ = SsoSettings.from_env()
        if settings_:
            for p in settings_.problems():
                log.error("Single sign-on: %s – Microsoft logins are refused until this is fixed", p)
            sso = SsoClient(settings_)
    if sso:
        log.info("Single sign-on with Entra ID enabled (login group %s%s)", sso.settings.login_group or "NOT SET",
                 f", admin group {sso.settings.admin_group}" if sso.settings.admin_group else "")

    @app.teardown_appcontext
    def _close(_exc):
        s = g.pop("store", None)
        if s:
            s.conn.close()

    def client_ip() -> str:
        """Client address – the proxy middleware already replaced it with X-Forwarded-For of trusted proxies."""
        return request.remote_addr or "?"

    # ------------------------------------------- e-mail notifications
    # login and error mails to administrators (Settings → Notifications), sent through the worker's Graph client
    def _send_notification(sender: str, to: list, subject: str, body: str) -> None:
        if worker is None:
            raise RuntimeError("background service not running")
        worker.graph.send_mail(list(to), subject, body, sender=sender)

    if notifier is None:
        notifier = nt.Notifier(lambda: nt.Settings.from_config(cfg()), _send_notification)
    app.extensions["mailrouter_notifier"] = notifier     # __main__ attaches its log handler (error mails)

    # ------------------------------------------------------ users / roles
    # Permission model:
    #   * roles (users.py): ADMIN – everything; POWERUSER – may change rules, reminders etc. of the mailboxes
    #     assigned to them; READONLY – may only look at their assigned mailboxes
    #   * mailbox scope: a non-administrator sees only rules, mails, logs and reminders of the mailboxes in their
    #     user entry ("mailboxes", lower case); administrators see all
    #   * helpers: is_admin() – role check; can_write() – admin or power user (any mailbox);
    #     can_see(mbx) – admin, or mbx assigned; can_edit(mbx) – admin, or power user AND mbx assigned
    #   * route decorators: login_required (any logged-in user), writer_required (can_write),
    #     admin_required (is_admin); the per-object check (can_see / can_edit of the rule's / reminder's
    #     mailbox) is done inside the route and answers 403 (abort) or shows the object read-only
    #   * three kinds of login: the built-in administrator (environment variables, always ADMIN), local users
    #     (data/users.json, only without SSO) and Microsoft accounts (SSO, matched by their Entra object id)
    def current_user() -> dict | None:
        """The logged-in user, read again on every request – role and mailbox changes apply immediately.

        Returns {"username", "role", "mailboxes", "builtin", "sso", "theme"} or None. A session ends by itself
        when the password changes ("pwv" = part of the password hash / an HMAC of the built-in password), when
        the user is disabled, or when SSO is switched on (local users) or off (Microsoft users)."""
        if "cu" in g:
            return g.cu
        cu, name = None, session.get("user")
        if name and session.get("builtin"):
            if name == web_user and hmac.compare_digest(str(session.get("pwv") or ""), builtin_pwv):
                cu = {"username": web_user, "role": ADMIN, "mailboxes": [], "builtin": True, "sso": False,
                      "theme": users.builtin_theme()}
        elif name and session.get("oid"):
            u = users.get_by_oid(session["oid"]) if sso else None       # SSO switched off -> session ends
            if u and u["active"]:
                cu = {"username": u["username"], "role": users.effective_role(u), "mailboxes": u["mailboxes"],
                      "builtin": False, "sso": True, "theme": u["theme"]}
        elif name and not sso:                                           # local users only without SSO
            u = users.get(name)
            if u and u["active"] and not u["sso"] and u["password_hash"][-12:] == session.get("pwv"):
                cu = {"username": u["username"], "role": u["role"], "mailboxes": u["mailboxes"], "builtin": False,
                      "sso": False, "theme": u["theme"]}
        g.cu = cu
        return cu

    def is_admin() -> bool:
        """Administrator (built-in, local, or Microsoft user with the role or in the Entra admin group)."""
        cu = current_user()
        return bool(cu and cu["role"] == ADMIN)

    def can_write() -> bool:
        """Administrator or power user – says nothing about a mailbox; combine with can_see / use can_edit."""
        cu = current_user()
        return bool(cu and cu["role"] in (ADMIN, POWERUSER))

    def can_see(mailbox: str | None) -> bool:
        """May the user see rules, mails and logs of this mailbox?"""
        if is_admin():
            return True
        cu = current_user()
        return bool(cu and mailbox and mailbox.lower() in cu["mailboxes"])

    def can_edit(mailbox: str | None) -> bool:
        """May the user create/change rules (and requeue mails) for this mailbox?"""
        return is_admin() or (can_write() and can_see(mailbox))

    def visible_mailboxes() -> list[str]:
        """Configured mailboxes the user may see (all for administrators)."""
        boxes = mailbox_addresses()
        return boxes if is_admin() else [m for m in boxes if can_see(m)]

    def editable_mailboxes() -> list[str]:
        """Configured mailboxes the user may change rules / reminders of (offered in the form dropdowns)."""
        return [m for m in visible_mailboxes() if can_edit(m)]

    # -------------------------------------------------------- login / CSRF
    def _guard(view, check):
        """Decorator core: not logged in -> login page (JSON 401 for /api/), `check` fails -> 403."""
        @wraps(view)
        def wrapped(*a, **kw):
            if not current_user():
                session.pop("user", None)
                if request.path.startswith("/api/"):
                    return jsonify(error="not logged in"), 401
                return redirect(url_for("login", next=request.path))
            if check and not check():
                abort(403)
            return view(*a, **kw)
        return wrapped

    def login_required(view):
        """Any logged-in user (also read-only users)."""
        return _guard(view, None)

    def writer_required(view):
        """Administrators and power users."""
        return _guard(view, can_write)

    def admin_required(view):
        """Administrators only."""
        return _guard(view, is_admin)

    @app.errorhandler(403)
    def _forbidden(_exc):
        if request.path.startswith("/api/") or request.path == "/rules/test":
            return jsonify(error="not allowed for your user"), 403
        return render_template("error.html", title="Not allowed",
                               message="Your user is not allowed to do this – ask an administrator."), 403

    # ------------------------------------------------------- access list
    access = access or acc.AccessList(data_dir / acc.FILE_NAME)
    denied_logged: dict[str, float] = {}

    @app.before_request
    def _access_list():
        """Only addresses from data/access.txt may use the UI (registered first: runs before login and CSRF)."""
        if request.path == "/healthz":                      # Docker health check inside the container
            return None
        ip = client_ip()
        ok, _entry = access.check(ip)
        if ok:
            return None
        now = time.time()
        if now - denied_logged.get(ip, 0) > 600:            # don't flood the log
            denied_logged[ip] = now
            log.warning("Access denied for %s – address is not in the access list (%s)", ip, access.path.name)
        return (f"<!doctype html><title>Access denied</title><h1>Access denied</h1>"
                f"<p>{escape(app_name())} cannot be used from your address ({escape(ip)}).</p>", 403,
                {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"})

    @app.before_request
    def _csrf():
        """CSRF protection: one random token per session; every POST must send it (form field _csrf or the
        X-CSRF-Token header used by fetch() calls). Login and SSO set a new token."""
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        if request.method == "POST":
            # header first: reading request.form parses the body, which an upload with its own size limit must
            # be able to do itself (see rules_regex_file)
            token = request.headers.get("X-CSRF-Token") or request.form.get("_csrf", "")
            if not hmac.compare_digest(token.encode(), session["csrf"].encode()):
                abort(400, "Invalid form token – please reload the page.")

    @app.after_request
    def _security_headers(resp):
        """No framing by other sites (clickjacking), no content sniffing, no full URLs in the Referer."""
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
        return resp

    @app.context_processor
    def _ctx():
        """Values every template gets (layout: user, roles, version, mailbox list, service state, branding)."""
        cu = current_user()
        return {"csrf": session.get("csrf", ""), "version": __version__, "build": BUILD, "user": cu["username"] if cu else None,
                "cu": cu, "is_admin": is_admin(), "can_write": can_write(), "can_edit": can_edit, "ROLES": ROLES,
                "config_error": config_error if is_admin() else None, "STATUS_LABELS": STATUS_LABELS,
                "target_label": target_label, "sender_label": sender_label,
                "subject_hint": rm.default_subject_hint(), "reminder_wording": rm.wording(),
                # only the mailboxes this user may see – every mailbox dropdown is built from this
                "all_mailboxes": visible_mailboxes() if cu else [], "TAB_LABELS": TAB_LABELS,
                "theme": cu["theme"] if cu else "auto", "THEMES": THEMES, "app_name": app_name(),
                "logo_v": branding.version_tag("logo"), "favicon_v": branding.version_tag("favicon"),
                "mailbox_no": mailbox_numbers() if cu else {},
                "numbering_of": start_step,
                "svc": service_pill() if cu and is_admin() else None}

    # ------------------------------------------------------ branding / health / login / SSO
    @app.route("/branding/<kind>")
    def branding_file(kind: str):
        """Uploaded logo / favicon – also on the login page, so no login needed (the access list still applies)."""
        p = branding_image(kind) if kind in branding.IMAGES else None
        if p is None:
            abort(404)
        resp = Response(p.read_bytes(), mimetype=branding.mime_type(p))   # small – no open file handle
        resp.headers["Cache-Control"] = "public, max-age=86400"           # the URL changes with every upload
        # an SVG opened directly must not run scripts on this origin
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    app.add_template_filter(mr.group_fp, "mr_fp")

    @app.template_filter("dt")
    def _fmt_dt(value):
        """ISO string or datetime -> "YYYY-MM-DD HH:MM:SS" in the display time zone (naive values count as UTC)."""
        if not value:
            return "–"
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(_tz()).strftime("%Y-%m-%d %H:%M:%S")

    @app.route("/healthz")
    def healthz():
        """Docker health check – no login and exempt from the access list; 503 when the service is not running."""
        ok = config_error is None and (worker is None or worker.status.running)
        return jsonify(ok=ok), 200 if ok else 503

    @app.route("/login", methods=["GET", "POST"])
    def login():
        """Password login (no login needed). With SSO only the built-in administrator may log in here (emergency
        login); otherwise also local users. Throttled: 10 failures per IP and 30 per user name in 10 minutes."""
        if request.method == "POST":
            ip = client_ip()
            name, pw = request.form.get("username", "").strip(), request.form.get("password", "")
            now = time.time()
            for store_, key in ((failed_logins, ip), (failed_names, name.lower()[:200])):
                for k in [k for k, v in store_.items() if not v or v[-1] < now - 600]:
                    store_.pop(k, None)                  # forget old entries – the dicts must not grow forever
                dq = store_[key]
                while dq and dq[0] < now - 600:
                    dq.popleft()
            q, qn = failed_logins[ip], failed_names[name.lower()[:200]]
            method = "emergency login" if sso else "password"
            if len(q) >= 10 or len(qn) >= 30:
                notifier.login(False, name, ip, method, "blocked – too many failed attempts")
                flash("Too many failed attempts – please wait 10 minutes.", "err")
                return render_template("login.html", sso=bool(sso), emergency=True), 429
            builtin = check_password(name, pw)
            u = None if builtin or sso else users.check(name, pw)    # with SSO: only the emergency admin
            if builtin or u:
                session.clear()                          # new session (no session fixation), new CSRF token
                session["user"] = web_user if builtin else u["username"]
                session["builtin"] = builtin
                session["pwv"] = builtin_pwv if builtin else u["password_hash"][-12:]
                session["csrf"] = secrets.token_hex(16)
                session.permanent = True
                log.info("Web UI login: %s (%s)", session["user"], ip)
                notifier.login(True, session["user"], ip, method, "built-in administrator" if builtin else "")
                nxt = request.args.get("next", "")
                return redirect(nxt if local_path(nxt) else url_for("dashboard"))
            q.append(time.time())
            qn.append(time.time())
            log.warning("Failed login from %s", ip)
            notifier.login(False, name, ip, method, "wrong user name or password")
            time.sleep(1)                                # slows down guessing
            flash("Wrong username or password.", "err")
        return render_template("login.html", sso=bool(sso), emergency=bool(request.args.get("local")))

    def _next_url() -> str:
        """Page to return to after SSO – only a local path (no open redirect)."""
        nxt = session.pop("sso_next", "") or ""
        return nxt if local_path(nxt) else url_for("dashboard")

    @app.route("/auth/login")
    def sso_login():
        """Start the Microsoft sign-in (no login needed; 404 without SSO): the auth-code flow is kept in the session
        and the browser goes to Entra ID. MAILROUTER_BASE_URL, if set, fixes the redirect URI behind a proxy."""
        if not sso:
            abort(404)
        if sso.settings.problems():
            flash("Microsoft sign-in is not configured completely – see the log. Use the emergency login.", "err")
            return redirect(url_for("login", local=1))
        redirect_uri = (sso.settings.base_url + url_for("sso_callback")) if sso.settings.base_url \
            else url_for("sso_callback", _external=True)
        try:
            flow = sso.start(redirect_uri)
        except Exception as exc:
            log.error("SSO: sign-in could not be started: %s", exc)
            flash("Microsoft sign-in is currently not available – see the log.", "err")
            return redirect(url_for("login"))
        session["sso_flow"] = flow
        session["sso_next"] = request.args.get("next", "")
        return redirect(flow["auth_uri"])

    @app.route("/auth/callback")
    def sso_callback():
        """Return from Entra ID: check the answer against the stored flow, create / update the user (login group
        required; admin group -> administrator) and start the session. A new user sees nothing until an
        administrator assigns a role and mailboxes."""
        if not sso:
            abort(404)
        flow = session.pop("sso_flow", None)
        if not flow:
            flash("The sign-in took too long or was started in another window – please try again.", "err")
            return redirect(url_for("login"))
        try:
            ident = sso.finish(flow, request.args.to_dict())
            u, created = users.sso_login(ident.oid, ident.username, ident.name, sso.is_admin(ident))
        except (SsoError, ValueError) as exc:
            notifier.login(False, getattr(exc, "username", "") or "(unknown Microsoft account)", client_ip(),
                           "Microsoft", str(exc))
            flash(str(exc), "err")
            return redirect(url_for("login"))
        if not u["active"]:
            log.warning("SSO login refused for %s: user is disabled in MailRouter", u["username"])
            notifier.login(False, u["username"], client_ip(), "Microsoft", "user is disabled in MailRouter")
            flash(f"The user {u['username']} is disabled in {app_name()}.", "err")
            return redirect(url_for("login"))
        nxt = _next_url()
        session.clear()
        session.update(user=u["username"], oid=u["oid"], builtin=False, csrf=secrets.token_hex(16))
        session.permanent = True
        ip = client_ip()
        log.info("Web UI login (Microsoft): %s (%s)%s", u["username"], ip,
                 " – admin via Entra group" if u["entra_admin"] else "")
        notifier.login(True, u["username"], ip, "Microsoft",
                       "new user" if created else ("admin via Entra group" if u["entra_admin"] else ""))
        if created:
            log.warning("New Microsoft user %s – read-only without mailboxes until an administrator assigns "
                        "a role and mailboxes under Users", u["username"])
        if UserStore.effective_role(u) != ADMIN and not u["mailboxes"]:
            flash("Welcome! No mailbox is assigned to you yet – please ask an administrator.", "warn")
        return redirect(nxt)

    @app.post("/logout")
    def logout():
        """End the session (POST only, with CSRF token – a link on another site cannot log the user out)."""
        session.clear()
        return redirect(url_for("login"))

    # ------------------------------------------------------------ dashboard / run control
    def status_dict() -> dict:
        """State of the background service for the dashboard and /api/status (polled by the page)."""
        s = worker.status if worker else None
        last = s.last if s else None
        return {
            "running": bool(s and s.running), "busy": bool(s and s.busy), "paused": bool(s and s.paused),
            "next_run": _fmt_dt(s.next_run) if s and s.next_run else None,
            "last_run": _fmt_dt(last.finished) if last and last.finished else None,
            "last_stats": str(last.stats) if last and last.stats else None,
            "last_error": last.error if last else None,
            "cleanup_busy": bool(s and s.cleanup_busy),
        }

    def service_pill() -> dict:
        """Top bar (3.29): state of the background service in a few words, for administrators."""
        s = worker.status if worker else None
        if config_error or not s or not s.running:
            return {"cls": "err", "text": "Service stopped"}
        if getattr(s, "paused", False):
            return {"cls": "warn", "text": "Paused"}
        if getattr(s, "busy", False):
            return {"cls": "ok", "text": "Running now …"}
        nxt = _fmt_dt(s.next_run) if getattr(s, "next_run", None) else ""
        return {"cls": "ok", "text": f"Active · next run {nxt[11:16]}" if len(nxt) >= 16 else "Active"}

    def reprocess_ctx(back: str) -> dict:
        """Template values for "Reprocess inbox" (dashboard + rules page): active mailboxes, running scans."""
        c, s = cfg(), store()
        active = [m.address for m in (c.active_mailboxes if c else [])]
        return {"reprocess_boxes": active, "back": back, "max_per_run": c.max_messages_per_run if c else 0,
                "full_scans": [m for m in active if s and s.get_meta(f"full_scan:{m.lower()}")]}

    def _back(default_endpoint: str = "dashboard") -> str:
        """Redirect target from the form field "next" – only a local path, else the default page."""
        nxt = request.form.get("next", "")
        return nxt if local_path(nxt) else url_for(default_endpoint)

    @app.route("/")
    @login_required
    def dashboard():
        """Start page. Login required; only administrators see the dashboard, other users go to the rules list."""
        if not is_admin():
            return redirect(url_for("rules_list"))
        s = store()
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
        counts_24h = s.counts(since) if s else {}
        counts_all = s.counts() if s else {}
        recent_errors = s.search(status=st.FAILED_MOVED, limit=5)[0] if s else []
        rs = ruleset()
        c = cfg()
        # reminders that need attention: overdue or due within 7 days, grouped by customer
        today = rm.today_local()
        due = []
        reminder_entries: list[dict] = []
        try:
            reminder_entries = rm.load(reminders_file())["entries"]
            for e in reminder_entries:
                left = rm.days_left(e, today)
                if e["active"] and left is not None and left <= 7:
                    due.append({"e": e, "left": left, "status": rm.status_text(left),
                                "escalated": rm.escalated(e, today)})
        except Exception as exc:
            log.warning("Dashboard: reminders could not be read: %s", exc)
        due.sort(key=lambda r: (r["left"], r["e"]["name"].lower()))
        by_customer: dict[str, list] = {}
        for r in due:
            by_customer.setdefault(r["e"].get("customer") or "", []).append(r)
        reminder_groups = sorted(by_customer.items(), key=lambda kv: (kv[0] == "", kv[0].lower()))
        hits = s.rule_hits_per_day(14) if s else {}
        stats = _dashboard_stats(s, rs, c, today, reminder_entries)
        return render_template("dashboard.html", **reprocess_ctx(url_for("dashboard")), status=status_dict(),
                               **stats,
                               w=worker.status if worker else None, counts_24h=counts_24h, counts_all=counts_all,
                               recent_errors=recent_errors, rule_errors=rs.errors, active_rules=len(rs.rules), c=c,
                               reminder_groups=reminder_groups, overdue=sum(1 for r in due if r["left"] < 0),
                               due_soon=sum(1 for r in due if r["left"] >= 0),
                               hits_days=[((today - timedelta(days=13 - i)).isoformat(),
                                           hits.get((today - timedelta(days=13 - i)).isoformat(), 0))
                                          for i in range(14)])

    def _mr_settings() -> dict:
        """messagerouter settings (server, enabled …) from settings.json – also when config.yaml is invalid."""
        try:
            return mr.settings(Config.read_overrides(config_path) if config_path.exists() else {})
        except ConfigError:
            return mr.settings({})

    def _dashboard_stats(s, rs, c, today, reminder_entries) -> dict:
        """The statistics widgets (3.21); a widget whose data cannot be read is left out, never the dashboard."""
        ms = _mr_settings()
        out: dict = {"idle_choices": dash.IDLE_CHOICES, "action_labels": {n: a.label for n, a in get_actions().items()},
                     "mr_dash": {"server": ms["server"], "state": mr.load_state(s) if s else {}}
                     if ms["enabled"] and ms["server"] else None,
                     "timeline": dash.reminder_timeline(reminder_entries, today, rm.days_left, rm.escalated)}
        if not s:
            return out
        try:
            entries = load_entries()
            now = datetime.now(timezone.utc)
            iso = lambda d: d.isoformat(timespec="seconds")  # noqa: E731
            stats30, stats7 = s.rule_stats(30), s.rule_stats(7)          # last_hit: over all kept days
            out.update(
                top_rules=dash.top_rules(entries, stats7, stats30, s.rule_hits_by_day(dash.TREND_DAYS), today),
                problem_rules=dash.problem_rules(entries, stats30),
                idle_rules=dash.idle_rules(entries, stats30),
                results_24h=dash.results(s.counts(iso(now - timedelta(hours=24)))),
                results_7d=dash.results(s.counts(iso(now - timedelta(days=7)))),
                no_match_senders=s.no_match_senders(iso(now - timedelta(days=7))),
                mailbox_rows=dash.mailboxes([m.address for m in c.active_mailboxes] if c else [],
                                            s.mailbox_activity(iso(now - timedelta(days=7)))),
                actions_24h=s.action_counts(time.time() - 86400),
                actions_7d=s.action_counts(time.time() - 7 * 86400),
                limited=dash.limited_rules(s, rs.rules),
                week=dash.week_compare(s, today, now),
                heat=dash.heatmap(s.processed_times(iso(now - timedelta(days=dash.HEATMAP_DAYS)))))
        except Exception as exc:  # noqa: BLE001
            log.warning("Dashboard: statistics could not be read: %s", exc)
        try:                                                     # 4.11: watched rules, those in alarm first
            visible = [e for e in load_entries() if can_see(e["mailbox"])]
            ov = wt.overview(visible, s)
            # one row per watched target (the rule, or each labelled sub-rule), those in alarm first
            rows = [{"e": e, **t} for e in visible if e["id"] in ov for t in ov[e["id"]]["targets"]]
            rows.sort(key=lambda r: (r["status"] != "alarm", -(r.get("silent") or 0)))
            out["watch_rows"] = rows
        except Exception as exc:  # noqa: BLE001
            log.warning("Dashboard: watch states could not be read: %s", exc)
        try:                                                     # 3.22: runs, Graph throttling, system state
            ms = mon.settings(Config.read_overrides(config_path)) if config_path.exists() else mon.settings({})
            checks = sc.load(s)
            out.update(
                runs=dash.run_summary(s.runs_since(time.time() - 7 * 86400)),
                system={"db": s.info(), "last_cleanup": s.get_meta("last_cleanup"),
                        "retention": c.retention_days if c else None,
                        "rule_backups": dash.rule_backups(c.rules_file) if c else {"count": 0, "last": None},
                        "last_backup": s.get_meta("last_backup_download"),
                        "secret": sc.secret_state(checks, ms), "release": sc.update_state(checks, __version__,
                                                                                         ms["update_check"])})
        except Exception as exc:  # noqa: BLE001
            log.warning("Dashboard: system state could not be read: %s", exc)
        return out

    @app.route("/api/status")
    @admin_required
    def api_status():
        """Administrators: service state as JSON (dashboard refresh)."""
        return jsonify(status_dict())

    def _require_worker():
        """True if the background service exists; else flash an error (the caller just redirects)."""
        if worker is None:
            flash("The background service is not running (configuration error).", "err")
            return False
        return True

    @app.post("/run")
    @admin_required
    def run():
        """Administrators: start a run now (or a dry run that changes nothing)."""
        if _require_worker():
            dry = request.form.get("dry_run") == "1"
            worker.trigger(dry_run=dry)
            flash("Dry run started – nothing will be changed." if dry else "Run started.", "ok")
        return redirect(url_for("dashboard"))

    @app.post("/full-scan/cancel")
    @admin_required
    def full_scan_cancel():
        """Administrators: stop all running full scans ("Reprocess inbox")."""
        if _require_worker():
            cancelled = worker.cancel_full_scan("cancelled in the web UI")
            flash(f"Full scan stopped for {', '.join(cancelled)}." if cancelled else "No full scan was running.", "ok")
        return redirect(_back())

    @app.post("/full-scan/start")
    @admin_required
    def full_scan_start():
        """Administrators: 'Reprocess inbox' – all active mailboxes or one; as a dry run (preview) or for real.
        A real full scan marks the mailboxes in the worker and may take several runs (max_messages_per_run)."""
        if _require_worker():
            mbx = request.form.get("mailbox", "")
            active = [m.address for m in worker.config.active_mailboxes]
            boxes = active if not mbx else [m for m in active if m.lower() == mbx.lower()]
            if not boxes:
                flash("No active mailbox selected.", "err")
            elif request.form.get("dry_run") == "1":
                worker.trigger(dry_run=True, full_scan=boxes)
                flash(f"Dry run of a full scan started for {', '.join(boxes)} – nothing is changed. "
                      "The result appears under “Last run” on the dashboard.", "ok")
            else:
                started = worker.start_full_scan(boxes)
                log.info("Full scan started via the web UI for %s by %s", ", ".join(started),
                         current_user()["username"])
                flash(f"Full scan started for {', '.join(started)}.", "ok")
        return redirect(_back())

    @app.post("/pause")
    @admin_required
    def pause():
        """Administrators: pause / resume the automatic runs (manual runs still work)."""
        if _require_worker():
            paused = request.form.get("paused") == "1"
            worker.set_paused(paused)
            flash("Automatic processing paused." if paused else "Automatic processing resumed.", "ok")
        return redirect(url_for("dashboard"))

    # ---------------------------------------------------------------- rules
    @app.route("/rules")
    @login_required
    def rules_list():
        """Rule list grouped by mailbox. Login required; shows only rules of mailboxes the user can_see."""
        entries = load_entries()
        rs = ruleset(entries)                      # compiled over all rules – positions stay the worker's
        entries = [e for e in entries if can_see(e["mailbox"])]
        entries.sort(key=lambda e: (e["priority"] if isinstance(e["priority"], int) else 10**9, e["name"].lower()))
        # one group per mailbox (configured order, also empty ones), then rules whose mailbox is gone / missing
        groups = [{"mailbox": m.lower(), "label": m, "configured": True,
                   "entries": [e for e in entries if e["mailbox"] == m.lower()]} for m in visible_mailboxes()]
        known = {g_["mailbox"] for g_ in groups}
        for mbx in sorted({e["mailbox"] for e in entries if e["mailbox"] not in known}):
            groups.append({"mailbox": mbx, "label": mbx or "no mailbox", "configured": False,
                           "entries": [e for e in entries if e["mailbox"] == mbx]})
        s = store()
        try:
            stats = s.rule_stats(RULE_STATS_DAYS) if s else {}
        except Exception as exc:
            log.warning("Rule statistics could not be read: %s", exc)
            stats = {}
        try:
            watches = wt.overview(entries, s)
        except Exception as exc:  # noqa: BLE001
            log.warning("Watch states could not be read: %s", exc)
            watches = {}
        return render_template("rules.html", groups=groups, total=len(entries), watches=watches,
                               watch_describe=wt.describe,
                               problems=rs.entry_errors, actions=get_actions(),
                               inbox_tabs=INBOX_TABS, describe_condition=describe_condition,
                               condition_leaves=condition_leaves, describe_time=describe_time,
                               stats=stats, stats_days=RULE_STATS_DAYS,
                               **(reprocess_ctx(url_for("rules_list")) if is_admin() else {}))

    def _form_to_entry(form, entry_id: str | None) -> dict:
        """The rule form (rule_form.html) as a normalized rule entry – the same shape as in rules.json."""
        return normalize_entry({
            "id": entry_id,
            "active": form.get("active") == "on",
            "priority": form.get("priority", "").strip(),
            "name": form.get("name", ""),
            "senders": form.get("senders", ""),
            "keywords": form.get("keywords", ""),
            "search_in": form.get("search_in", "subject+body"),
            "keyword_logic": form.get("keyword_logic", "ANY"),
            "inbox_tab": form.get("inbox_tab", "any"),
            "newsletter_only": form.get("newsletter_only") == "on",
            "mark_read": form.get("mark_read") == "on",
            "mode": form.get("mode", "simple"),
            "condition": form.get("condition", ""),
            "actions": form.getlist("actions"),
            **{k: form.get(k, "") for k in ACTION_TEXT_KEYS},
            # the shared fields before 3.20 (scripts posting the old form) – copied into the chosen actions
            **{k: form.get(k) for k in ("recipients", "subject", "message") if form.get(k)},
            "search_regex": form.get("search_regex", ""),
            # "" = none, "_own" = the pattern typed into the rule (administrators), else the id of a library regex;
            # without the field (scripts, older forms) a typed pattern counts as own regex
            "search_regex_id": form.get("search_regex_id", "_own" if form.get("search_regex") else ""),
            "search_regex_in": form.get("search_regex_in", "body"),
            "teams_webhook": form.get("teams_webhook", ""),
            "webhook_url": form.get("webhook_url", ""),
            "executor": form.get("executor", ""),
            "executor_command": form.get("executor_command", ""),
            "executor_ignore_errors": form.get("executor_ignore_errors") == "on",
            "messagerouter_severity": form.get("messagerouter_severity", "LOW"),
            "messagerouter_timeout": form.get("messagerouter_timeout", "0"),
            "target_folder": form.get("target_folder", ""),
            "error_folder": form.get("error_folder", ""),
            "note": form.get("note", ""),
            "extra": form.get("extra", "").strip(),
            "mailbox": form.get("mailbox", ""),
            "delete_mode": form.get("delete_mode", "trash"),
            "attachment": form.get("attachment", "any"),
            "attachment_names": form.get("attachment_names", ""),
            "days": form.getlist("days") if len(form.getlist("days")) < 7 else [],   # all 7 = no restriction
            "time_from": form.get("time_from", ""),
            "time_to": form.get("time_to", ""),
            "categories": form.get("categories", ""),
            "flag": form.get("flag", ""),
            "flag_days": form.get("flag_days", "0") or "0",
            "importance": form.get("importance", ""),
            "limits": {a: {"enabled": form.get(f"limit_{a}_on") == "on", "max": form.get(f"limit_{a}_max", ""),
                           "minutes": form.get(f"limit_{a}_minutes", "")} for a in LIMITED_ACTIONS},
            "watch": {"enabled": form.get("watch_enabled") == "on", "hours": form.get("watch_hours", ""),
                      "repeat_hours": form.get("watch_repeat_hours", ""), "days": form.getlist("watch_days"),
                      "time_from": form.get("watch_time_from", ""), "time_to": form.get("watch_time_to", ""),
                      "actions": form.getlist("watch_actions"), "back": form.get("watch_back") == "on",
                      "back_subject": form.get("watch_back_subject", ""),
                      "back_message": form.get("watch_back_message", ""),
                      "params": {a: {f: form.get(f"watch_{a}_{f}", "") for f in fs}
                                 for a, fs in wt.WATCH_FIELDS.items()}},
        })

    def _render_form(entry: dict, is_new: bool, problems: list[str] | None = None, readonly: bool = False,
                     next_numbers: dict[str, int] | None = None):
        """Render the rule form with all choice lists; `readonly` for users who may only look at the rule."""
        c = cfg()
        return render_template("rule_form.html", e=entry, is_new=is_new, problems=problems or [], readonly=readonly,
                               next_numbers=next_numbers,
                               edit_mailboxes=editable_mailboxes(),
                               actions=get_actions(), search_in=SEARCH_IN_LABELS, keyword_logic=KEYWORD_LOGIC,
                               inbox_tabs=INBOX_TABS, delete_modes=DELETE_MODES, placeholders=PLACEHOLDERS,
                               search_regex_in=SEARCH_REGEX_IN_LABELS, search_regex_max=SEARCH_REGEX_MAX,
                               limited_actions=LIMITED_ACTIONS, action_text_fields=ACTION_TEXT_FIELDS,
                               text_defaults=(tds := text_defaults_now()),
                               limit_defaults={"max": LIMIT_MAX_DEFAULT, "minutes": LIMIT_MINUTES_DEFAULT,
                                               "max_max": LIMIT_MAX_MAX, "minutes_max": LIMIT_MINUTES_MAX},
                               rule_modes=RULE_MODES, cond_max_depth=COND_MAX_DEPTH, cond_max_leaves=COND_MAX_LEAVES, note_max=NOTE_MAX,
                               attachment_modes=ATTACHMENT, weekdays=WEEKDAYS, importance=IMPORTANCE, flags=FLAGS,
                               history=rh.load(rh.history_path(rules_path()), entry.get("id"), limit=50)
                               if not is_new else [], field_labels=rh.LABELS, tz=str(_tz()),
                               teams_names=sorted((c.teams_webhooks if c else {}).keys()),
                               webhook_names=sorted((c.webhooks if c else {}).keys()),
                               executor_names=sorted((c.executors if c else {}).keys()),
                               mr_ready=_mr_settings()["enabled"] and bool(_mr_settings()["server"]),
                               regex_lib=regex_index(), usable_regexes=usable_regexes(),
                               watch_actions=wt.WATCH_ACTIONS, watch_fields=wt.WATCH_FIELDS,
                               watch_placeholders=wt.PLACEHOLDERS, watch_hours_max=wt.HOURS_MAX,
                               watch_alert_subject=tds["watch_alert_subject"],
                               watch_alert_message=tds["watch_alert_message"],
                               watch_back_subject=tds["watch_back_subject"], watch_back_message=tds["watch_back_message"])

    @app.route("/rules/new", methods=["GET", "POST"])
    @app.route("/rules/<rule_id>", methods=["GET", "POST"])
    @login_required
    def rule_edit(rule_id: str | None = None):
        """Show / create / change a rule. Login required; an existing rule needs can_see (else 404) and is shown
        read-only without can_edit; creating needs can_write, saving needs can_edit of the old and the new
        mailbox. guard_regex / guard_rule limit what non-administrators may save; other problems can be
        overridden with "save anyway" (force=1) – the worker then skips the rule until it is fixed."""
        with rules_lock:
            entries = load_entries()
            before = snapshot(entries)
            existing = next((e for e in entries if e["id"] == rule_id), None)
            if rule_id and (not existing or not can_see(existing["mailbox"])):
                abort(404)
            if request.method == "GET":
                if existing:
                    return _render_form(existing, False, ruleset(entries).entry_errors.get(rule_id),
                                        readonly=not can_edit(existing["mailbox"]))
                if not can_write():
                    abort(403)
                boxes = editable_mailboxes()
                wanted = (request.args.get("mailbox") or "").lower()     # "+ New rule" of a mailbox group
                preselect = wanted if wanted in {b.lower() for b in boxes} \
                    else (boxes[0].lower() if len(boxes) == 1 else "")   # only one mailbox -> obvious choice
                # rule numbers count per mailbox: the next free one of the chosen mailbox (the form follows a change)
                sender = (request.args.get("sender") or "").strip()[:320]   # dashboard: "mails without a rule"
                return _render_form(new_entry(priority=next_number(entries, preselect, *start_step(preselect)),
                                              mailbox=preselect, senders=[sender] if sender else [],
                                              name=(request.args.get("name") or "").strip()[:200]), True,
                                    next_numbers={b.lower(): next_number(entries, b, *start_step(b)) for b in boxes})

            if (existing and not can_edit(existing["mailbox"])) or not can_write():
                abort(403)
            entry = guard_regex(_form_to_entry(request.form, rule_id), existing)
            if entry.pop("_split", None):                 # one mailbox per rule – the form never sends several
                abort(400)
            if entry["mailbox"] and not can_edit(entry["mailbox"]):
                abort(403)
            refused = guard_rule(entry, existing)
            if refused:
                return _render_form(entry, rule_id is None, refused)
            # compile the rule alone (as if active) to find its errors – also for a rule saved disabled
            check = build_ruleset([{**entry, "active": True}], get_actions(), offset=1,
                                  known_mailboxes=mailbox_addresses(), regexes=regex_index())
            problems = check.entry_errors.get(entry["id"], [])
            if not entry["name"]:
                problems.insert(0, "rule name missing")
            if problems and request.form.get("force") != "1":
                return _render_form(entry, rule_id is None, problems)
            if existing:
                entries[entries.index(existing)] = entry
            else:
                entries.append(entry)
            save_rules(before, entries)
        log.info("[%s] Rule '%s' %s by %s (web UI)", entry["mailbox"] or "-", entry["name"],
                 "changed" if existing else "created", current_user()["username"])
        flash(f"Rule “{entry['name']}” saved." + (" It has errors and will be skipped until fixed."
                                                  if problems else ""), "warn" if problems else "ok")
        return redirect(url_for("rules_list"))

    @app.post("/rules/<rule_id>/<op>")
    @writer_required
    def rule_op(rule_id: str, op: str):
        """Delete / toggle / duplicate a rule. Writers only, and can_edit of the rule's mailbox (404 if not
        visible). A copy is created disabled with a new id."""
        with rules_lock:
            entries = load_entries()
            before = snapshot(entries)
            entry = next((e for e in entries if e["id"] == rule_id), None)
            if not entry or not can_see(entry["mailbox"]):
                abort(404)
            if not can_edit(entry["mailbox"]):
                abort(403)
            if op == "delete":
                entries.remove(entry)
                msg = f"Rule “{entry['name']}” deleted."
            elif op == "toggle":
                entry["active"] = not entry["active"]
                msg = f"Rule “{entry['name']}” {'enabled' if entry['active'] else 'disabled'}."
            elif op == "duplicate":
                copy = new_entry(**{**entry, "id": None})
                copy["id"] = new_entry()["id"]
                copy["name"] = entry["name"] + " (copy)"
                copy["active"] = False
                entries.append(copy)
                msg = "Copy created (disabled)."
            else:
                abort(404)
            save_rules(before, entries, note=op)
        log.info("[%s] Web UI: %s (by %s)", entry["mailbox"] or "-", msg, current_user()["username"])
        flash(msg, "ok")
        return redirect(url_for("rules_list"))

    @app.post("/rules/renumber")
    @login_required
    def rules_renumber():
        """Number the rules of one mailbox start, start + step, … in their current order (button in the group).
        Login required plus can_edit of that configured mailbox."""
        mbx = (request.form.get("mailbox") or "").strip().lower()
        if not mbx or mbx not in mailbox_numbers() or not can_see(mbx):     # configured mailboxes only
            abort(404)
        if not can_edit(mbx):
            abort(403)
        start, step = start_step(mbx)
        with rules_lock:
            entries = load_entries()
            before = snapshot(entries)
            n = sum(1 for e in entries if e["mailbox"] == mbx)
            changed = numbering.renumber(entries, "priority", lambda _m: (start, step), [mbx])
            if changed:
                save_rules(before, entries, note="renumbered")
        log.info("[%s] Web UI: %d rule(s) renumbered from %d in steps of %d, %d changed (by %s)", mbx, n, start, step,
                 changed, current_user()["username"])
        flash(f"Rules of {mbx} renumbered: {start}, {start + step}, {start + 2 * step} … – {changed} of {n} changed, "
              "the order is the same." if changed else f"The rules of {mbx} are already numbered from {start} in "
              f"steps of {step}.", "ok")
        return redirect(url_for("rules_list") + f"#group-{mbx}")

    @app.post("/rules/test")
    @login_required
    def rules_test():
        """Rule test dialog: which rules would match a made-up mail in a mailbox (JSON). Login required plus
        can_see of the mailbox; nothing is sent or changed. The 403 answer is JSON (see _forbidden)."""
        mail = MailView(id="test", sender=request.form.get("sender", "").strip().lower(), sender_name="",
                        subject=request.form.get("subject", ""), body=request.form.get("body", ""),
                        received="", raw={}, inbox_tab=request.form.get("inbox_tab", ""),
                        newsletter_override=request.form.get("newsletter") == "on")
        rs = ruleset()
        mbx = request.form.get("mailbox") or (visible_mailboxes() or [None])[0]
        if not can_see(mbx):
            abort(403)
        matches = [r for r in rs.rules if r.matches(mail, mbx)]
        first = matches[0] if matches else None
        return jsonify(
            first=({"name": first.name, "id": first.id, "actions": first.actions,
                    "target": (f"🗑 delete ({first.delete_mode})" if first.deletes else first.target_for(mail))}
                   if first else None),
            others=[r.name for r in matches[1:]],
        )

    @app.post("/rules/regex-test")
    @writer_required
    def rules_regex_test():
        """Rule form: what the search regex finds in a sample text ({regex-name} for its named groups). Writers
        only; input sizes are capped and the pattern goes through the ReDoS check first."""
        pattern = re.sub(r"[\r\n]+", "", request.form.get("pattern") or "").strip()[:SEARCH_REGEX_MAX]
        where = request.form.get("where") or "body"
        subject = (request.form.get("subject") or "").replace("\r", " ").replace("\n", " ")[:1000]
        body = (request.form.get("text") or "")[:100_000]
        text = subject if where == "subject" else f"{subject}\n{body}" if where == "subject+body" else body
        if not pattern:
            return jsonify(error="The search regex is empty.", values=[])
        try:
            re.compile(pattern, SEARCH_FLAGS)
            regex_check(pattern)                         # nested repetitions could block this request thread
        except re.error as exc:
            return jsonify(error=f"Invalid regular expression: {exc}", values=[])
        try:                                             # 4.17: with the time limit of the mail processing
            m = saferegex.search(pattern, text, SEARCH_FLAGS, raise_timeout=True)
        except saferegex.RegexTimeout as exc:
            return jsonify(error=f"Too slow: {exc}", values=[])
        return jsonify(error=None, matched=m is not None, warning=saferegex.slow_probe(pattern, text, SEARCH_FLAGS),
                       named=list(search_named(pattern, text).items()))   # list: keeps the order of the groups

    REGEX_FILE_MAX = 30 * 1024 * 1024

    @app.post("/rules/regex-file")
    @writer_required
    def rules_regex_file():
        """Rule form: subject and text of a dropped mail file (.eml, .msg) or text file for the search regex test.
        Writers only; up to 30 MB, the file is only read in memory and not stored."""
        from ..mailtext import mail_file_text
        request.max_content_length = REGEX_FILE_MAX          # larger than the general limit: mails with attachments
        f = request.files.get("file")
        if f is None:
            return jsonify(error="No file received.")
        data = f.read(REGEX_FILE_MAX + 1)
        if not data:
            return jsonify(error="The file is empty.")
        try:
            info = mail_file_text(data, f.filename or "")
        except Exception as exc:  # noqa: BLE001 – a broken file must not give a 500
            return jsonify(error=f"The file could not be read: {exc}")
        return jsonify(error=None, name=f.filename or "", subject=info["subject"][:1000],
                       text=info["text"][:100_000], truncated=len(info["text"]) > 100_000,
                       source=info["source"], sender=info["sender"], format=info["format"])

    @app.route("/rules/export.json")
    @login_required
    def rules_export():
        """JSON export – the rules the user may see (login required, can_see per rule); ?mailbox=… (repeatable)
        limits it to those mailboxes."""
        only = {m.lower() for m in request.args.getlist("mailbox") if m}
        rules = [e for e in load_entries() if can_see(e["mailbox"]) and (not only or e["mailbox"] in only)]
        suffix = f"-{next(iter(only)).split('@')[0]}" if len(only) == 1 else ""
        data = json.dumps({"version": 2, "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "rules": rules}, ensure_ascii=False, indent=2)
        return send_file(io.BytesIO(data.encode()), as_attachment=True, mimetype="application/json",
                         download_name=f"mailrouter-rules{re.sub(r'[^A-Za-z0-9._-]', '', suffix)}"
                                       f"-{datetime.now():%Y%m%d}.json")

    @app.post("/rules/import")
    @writer_required
    def rules_import():
        """Import rules from a JSON export ("append" or "replace"). Writers only; non-administrators import only
        rules of mailboxes they can_edit, "replace" replaces only those, guard_rule applies to every rule and
        search regexes they may not use are removed. Clashing ids get a new id."""
        up = request.files.get("file")
        mode = request.form.get("mode", "append")
        assign = request.form.get("assign_mailbox", "")
        if assign and not can_edit(assign):
            abort(403)
        if not up or not up.filename:
            flash("Please choose a file.", "err")
            return redirect(url_for("rules_list"))
        suffix = Path(up.filename).suffix.lower()
        if suffix not in (".json", ".xlsx", ".csv"):          # Excel/CSV only for files from older versions
            flash("Please choose a JSON file exported from MailRouter (.json).", "err")
            return redirect(url_for("rules_list"))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / f"import{suffix}"
            up.save(p)
            try:
                imported = read_entries(p) if suffix == ".json" else read_table_entries(p)
            except Exception as exc:
                flash(f"File could not be read: {exc}", "err")
                return redirect(url_for("rules_list"))
        assigned = 0
        for e in imported:
            if not e["mailbox"] and assign:
                e["mailbox"] = assign.lower()
                assigned += 1
        # power users only import rules for their own mailboxes – and "replace" only replaces those
        foreign = [e for e in imported if not is_admin() and not can_edit(e["mailbox"])]
        imported = [e for e in imported if e not in foreign]
        if foreign:
            flash(f"{len(foreign)} rule(s) skipped – they belong to a mailbox you may not change"
                  f" or have none: {', '.join(e['name'] for e in foreign[:10])}", "warn")
        refused = [(e, guard_rule(e, None)) for e in imported]
        refused = [(e, why) for e, why in refused if why]
        if refused:
            imported = [e for e in imported if all(e is not r for r, _w in refused)]
            flash(f"{len(refused)} rule(s) skipped – " + "; ".join(f"{e['name']}: {why[0]}" for e, why in refused[:5]),
                  "warn")
        if not is_admin():                     # only administrators write search regexes (3.25)
            usable = {r["id"] for r in usable_regexes()}
            stripped = [e for e in imported if (e.get("search_regex") and not e.get("search_regex_id"))
                        or (e.get("search_regex_id") and e["search_regex_id"] not in usable)]
            for e in stripped:
                e["search_regex"] = e["search_regex_id"] = ""
            if stripped:
                flash(f"Search regex removed from {len(stripped)} rule(s) – only administrators write search regexes "
                      f"and you may only use regexes from the library that are available to you: "
                      f"{', '.join(e['name'] for e in stripped[:10])}", "warn")
        with rules_lock:
            before = load_entries()
            if mode != "replace":
                entries = load_entries()
            elif is_admin():
                entries = []
            else:
                entries = [e for e in load_entries() if not can_edit(e["mailbox"])]
            known = {e["id"] for e in entries}
            for e in imported:
                if e["id"] in known:
                    e["id"] = new_entry()["id"]
                entries.append(e)
            save_rules(before, entries, note=f"import ({mode})")
        rs = ruleset(imported)
        for mbx in sorted({e["mailbox"] or "-" for e in imported}):
            log.info("[%s] Web UI: %d rules imported (%s) by %s", mbx,
                     sum((e["mailbox"] or "-") == mbx for e in imported), mode, current_user()["username"])
        flash(f"{len(imported)} rules imported" + (f" ({assigned} without a mailbox were assigned one)" if assigned else "")
              + (f", {len(rs.errors)} of them with errors – please check." if rs.errors else "."),
              "warn" if rs.errors else "ok")
        return redirect(url_for("rules_list"))

    # ------------------------------------------------------- processed mails
    @app.route("/messages")
    @login_required
    def messages():
        """Processed mails (state database), searchable and paged. Login required; non-administrators see only
        mails of their mailboxes (filter in the SQL query)."""
        s = store()
        status = request.args.get("status") or None
        text = request.args.get("q", "").strip() or None
        mailbox = request.args.get("mailbox") or None
        if mailbox and not can_see(mailbox):
            mailbox = None
        restrict = None if is_admin() else current_user()["mailboxes"]
        page = int_arg(request.args.get("page"), 1, 1, 1_000_000)
        per_page = 50
        rows, total = (s.search(status, text, per_page, (page - 1) * per_page, mailbox=mailbox, mailboxes=restrict)
                       if s else ([], 0))
        return render_template("messages.html", rows=rows, total=total, page=page, mailbox=mailbox,
                               pages=max(1, (total + per_page - 1) // per_page), status=status, q=text or "",
                               hard_delete=st.DELETE_HARD)

    @app.get("/messages/<path:message_id>/text")
    @writer_required
    def message_text(message_id: str):
        """4.17.1: the text of a processed mail as the rules see it, plus what the search regex of its rule finds in
        it (JSON for the dialog in Processed mails). Writers only, plus can_edit of the mail's mailbox – the text is
        read live from the mailbox."""
        s = store()
        rec = s.get(message_id) if s else None
        if not rec:
            abort(404)
        if not can_edit(rec.get("mailbox")):
            abort(403)
        if worker is None:
            return jsonify(error="The background service is not running.")
        try:
            return jsonify(error=None, **worker.mail_text(rec["mailbox"], message_id, rec.get("rule")))
        except Exception as exc:  # noqa: BLE001 – e.g. the mail was deleted meanwhile
            return jsonify(error=f"The mail could not be read: {exc}")

    @app.post("/messages/<path:message_id>/requeue")
    @writer_required
    def message_requeue(message_id: str):
        """Move a processed mail back to the source folder so that the next run processes it again. Writers only,
        plus can_edit of the mail's mailbox."""
        s = store()
        rec = s.get(message_id) if s else None
        if not rec:                                       # unknown mail: nothing to do, and no mailbox to check
            abort(404)
        if not can_edit(rec.get("mailbox")):
            abort(403)
        if _require_worker():
            try:
                worker.requeue(message_id)
                flash("The mail is back in the source folder and will be processed again in the next run.", "ok")
            except Exception as exc:
                flash(f"Not possible: {exc}", "err")
        return redirect(referrer_path(url_for("messages")))

    # ----------------------------------------------------- inbox diagnostics
    @app.route("/inbox")
    @login_required
    def inbox():
        """Inbox diagnostics: the newest mails of a mailbox read live from Graph, each with the state MailRouter
        has for it (processed, not yet, before start date …). Login required plus can_see of the mailbox."""
        mailbox = request.args.get("mailbox") or (visible_mailboxes() or [None])[0]
        if mailbox and not can_see(mailbox):
            abort(403)
        data, error = None, None
        if worker is None:
            error = "The background service is not running (configuration error)."
        elif mailbox:
            try:
                data = worker.inspect(mailbox, top=int_arg(request.args.get("top"), 50, 1, 500))
            except Exception as exc:
                error = str(exc)
        counts = {}
        if data:
            for r in data["rows"]:
                key = (r["tab"] or "unknown", r["state"])
                counts[key] = counts.get(key, 0) + 1
        return render_template("inbox.html", data=data, error=error, mailbox=mailbox, labels=INSPECT_LABELS,
                               counts=counts)

    @app.route("/api/message-sender")
    @login_required
    def api_message_sender():
        """Raw sender information Graph returns for one mail + what MailRouter makes of it (inbox diagnostics).
        Login required plus can_see of the (configured) mailbox; read-only Graph call."""
        from ..rules import detect_newsletter, extract_sender
        if worker is None:
            return jsonify(error="background service not running"), 503
        mbx = (request.args.get("mailbox") or "").lower()
        if not can_see(mbx):                              # first: others must not learn which mailboxes exist
            abort(403)
        if mbx not in {m.address.lower() for m in worker.config.mailboxes}:
            return jsonify(error=f"mailbox {mbx} is not configured"), 404
        try:
            msg = worker.graph.for_mailbox(mbx).get_sender_details(request.args.get("id", ""))
        except Exception as exc:
            return jsonify(error=str(exc)), 502
        wanted = ("from", "sender", "return-path", "reply-to", "x-ms-exchange-organization-authas",
                  "x-ms-exchange-organization-authsource", "received-spf", "authentication-results")
        headers = [h for h in (msg.get("internetMessageHeaders") or []) if h.get("name", "").lower() in wanted]
        address, name, source = extract_sender(msg)

        def ea(field):
            return (msg.get(field) or {}).get("emailAddress") if isinstance(msg.get(field), dict) else None
        return jsonify(subject=msg.get("subject"), graph_from=ea("from"), graph_sender=ea("sender"),
                       graph_reply_to=[r.get("emailAddress") for r in (msg.get("replyTo") or [])],
                       headers=headers, has_headers=bool(msg.get("internetMessageHeaders")),
                       newsletter=detect_newsletter(msg.get("internetMessageHeaders")),
                       result={"address": address, "name": name, "source": source})

    # ----------------------------------------------------------------- logs
    def log_path() -> Path | None:
        """The log file of the service (config log_file; default data/mailrouter.log)."""
        c = cfg()
        return c.log_file if c else data_dir / "mailrouter.log"

    @app.route("/logs")
    @login_required
    def logs():
        """Log viewer page (login required); the entries come from /api/logs."""
        return render_template("logs.html", levels=LEVELS)

    def log_mailboxes() -> list[str] | None:
        """Non-administrators only see log entries tagged with one of their mailboxes ("[address] …")."""
        return None if is_admin() else current_user()["mailboxes"]

    @app.route("/api/logs")
    @login_required
    def api_logs():
        """Log entries as JSON, newest first, filtered by level and text. Login required; non-administrators get
        only entries of their mailboxes (log_mailboxes)."""
        level = request.args.get("level", "INFO")
        lines = int_arg(request.args.get("lines"), 3000, 1, 50_000) * (1 if is_admin() else 5)   # filtered view: look further back
        entries = read_log_entries(log_path(), max_lines=lines, min_level=level, text=request.args.get("q", ""),
                                   limit=1000, mailboxes=log_mailboxes())
        return jsonify(entries=entries)

    @app.route("/logs/download")
    @login_required
    def logs_download():
        """Download the log. Login required; administrators get the file as it is, other users a text file with
        only the entries of their mailboxes."""
        p = log_path()
        if not p or not p.exists():
            abort(404)
        if is_admin():
            return send_file(p, as_attachment=True, download_name="mailrouter.log", mimetype="text/plain")
        entries = read_log_entries(p, max_lines=200_000, limit=10**9, mailboxes=log_mailboxes())
        text = "\n".join(f"{e['time']} {e['level']:<8} {e['logger']}: {e['message']}" for e in reversed(entries))
        return send_file(io.BytesIO((text + "\n").encode()), as_attachment=True, download_name="mailrouter.log",
                         mimetype="text/plain")

    # ------------------------------------------------------------- settings
    # All settings routes are for administrators only. Values set in the UI are stored as "overrides" in
    # data/settings.json (Config.read_overrides / write_overrides) and win over config.yaml; after saving, the
    # worker reloads its configuration (no restart).
    def admin_addresses() -> list[tuple[str, str]]:
        """Administrators with an e-mail address as user name (Microsoft accounts) – offered for the status mail."""
        out = []
        for u in users.load():
            if UserStore.effective_role(u) == ADMIN and u["active"] and _EMAIL.match(u["username"]):
                out.append((u["username"], u.get("name") or u["username"]))
        return sorted(out, key=lambda x: x[1].lower())

    def default_template_id() -> str:
        """Template new reminders and the Excel import start with (Settings → Reminder defaults); "" = none."""
        try:
            tid = str((Config.read_overrides(config_path) if config_path.exists() else {})
                      .get("reminder_default_template") or "")
        except ConfigError:
            tid = ""
        return tid if tid and any(t["id"] == tid for t in rt.load(templates_file())) else ""


    # ---------------------------------------- settings – own forms (branding, reminder defaults)
    @app.post("/settings/branding")
    @admin_required
    def settings_branding():
        """Administrators: name, logo and favicon – an own form (with file uploads) on the settings page.
        branding.save_image checks the file type."""
        f, me = request.form, current_user()["username"]
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        name = branding.clean(f.get("app_name"))
        if name and name != branding.DEFAULT_NAME:
            overrides["app_name"] = name
        else:
            overrides.pop("app_name", None)
        Config.write_overrides(config_path, overrides)
        branding.set_app_name(name)
        if worker:
            try:
                worker.reload_config()
            except ConfigError:
                pass
        changes = [f"name “{app_name()}”"]
        for kind, label in (("logo", "Logo"), ("favicon", "Favicon")):
            if f.get(f"remove_{kind}") == "on":
                if branding.remove_image(kind):
                    changes.append(f"{kind} removed")
                continue
            up = request.files.get(kind)
            if up and up.filename:
                try:
                    branding.save_image(kind, up.filename, up.read())
                    changes.append(f"new {kind}")
                except ValueError as exc:
                    flash(f"{label} not saved: {exc}.", "err")
        log.info("Branding changed by %s: %s", me, ", ".join(changes))
        flash("Name, logo and favicon saved.", "ok")
        return redirect(url_for("settings") + "#branding")

    def reminder_schedule() -> dict:
        """Default send schedule for new reminders: {"start", "steps", "custom"} – custom = set under Settings."""
        try:
            rs = (Config.read_overrides(config_path) if config_path.exists() else {}).get("reminder_schedule") or {}
        except ConfigError:
            rs = {}
        start, steps = rm._int(rs.get("start"), 0), rm.parse_steps(rs.get("steps"))
        if rs and steps and not rm.validate_steps(start, steps):
            return {"start": start, "steps": steps, "custom": True}
        return {"start": rm.DEFAULT_START, "steps": [{"before": b, "every": n} for b, n in rm.DEFAULT_STEPS],
                "custom": False}

    def text_defaults_now() -> dict:
        """4.14: the default texts of the actions and the watch (Settings → Default texts; built-in if not set)."""
        try:
            raw = (Config.read_overrides(config_path) if config_path.exists() else {}).get(td.SETTINGS_KEY)
        except Exception:
            raw = None
        return td.normalize(raw)

    @app.post("/settings/text-defaults")
    @admin_required
    def settings_text_defaults():
        """Administrators: the default texts of the actions and the watch alerts. Own form on the settings page (tab
        Default texts); settings.json keeps only the texts that differ from the built-in ones."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        me = current_user()["username"]
        if request.form.get("action") == "reset":
            overrides.pop(td.SETTINGS_KEY, None)
            msg = "Default texts reset to the built-in ones."
        else:
            diff = td.changed({k: request.form.get(k, "") for k in td.BUILTIN})
            if diff:
                overrides[td.SETTINGS_KEY] = diff
            else:
                overrides.pop(td.SETTINGS_KEY, None)
            msg = "Default texts saved. Existing rules keep their own texts."
        Config.write_overrides(config_path, overrides)
        log.info("Default texts %s by %s", "reset" if request.form.get("action") == "reset" else "changed", me)
        flash(msg, "ok")
        return redirect(url_for("settings") + "#texts")

    def dedup_defaults() -> dict:
        """Defaults for new deduplicate entries (Settings → Processing; built-in values if not set)."""
        try:
            raw = (Config.read_overrides(config_path) if config_path.exists() else {}).get(dd.SETTINGS_KEY)
        except Exception:
            raw = None
        return dd.normalize_defaults(raw)

    @app.post("/settings/dedup-defaults")
    @admin_required
    def settings_dedup_defaults():
        """Administrators: defaults for new deduplicate entries – name of the duplicates subfolder, similarity, time
        window, mails to keep. Own form on the settings page (tab Processing); existing entries keep their values."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        me = current_user()["username"]
        if request.form.get("action") == "reset":
            overrides.pop(dd.SETTINGS_KEY, None)
            Config.write_overrides(config_path, overrides)
            log.info("Deduplicate defaults reset to the built-in ones by %s", me)
            flash("Defaults for new deduplicate entries reset to the built-in ones.", "ok")
            return redirect(url_for("settings") + "#dedup-defaults")
        raw = {k: request.form.get(k, "") for k in ("subfolder", "similarity", "days", "keep")}
        problems = dd.validate_defaults(raw)
        if problems:
            for p in problems:
                flash(f"Deduplicate defaults: {p}.", "err")
        else:
            d = dd.normalize_defaults(raw)
            overrides[dd.SETTINGS_KEY] = d
            Config.write_overrides(config_path, overrides)
            log.info("Deduplicate defaults changed by %s: subfolder '%s', %d %%, %d days, keep %d", me,
                     d["subfolder"], d["similarity"], d["days"], d["keep"])
            flash("Defaults for new deduplicate entries saved. Existing entries keep their values.", "ok")
        return redirect(url_for("settings") + "#dedup-defaults")

    @app.post("/settings/reminder-schedule")
    @admin_required
    def settings_reminder_schedule():
        """Administrators: default 'When mails are sent' – own form on the settings page (tab Reminder defaults)."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        me = current_user()["username"]
        if request.form.get("action") == "reset":
            overrides.pop("reminder_schedule", None)
            Config.write_overrides(config_path, overrides)
            log.info("Default reminder schedule reset to the built-in one by %s", me)
            flash("Default send schedule for new reminders reset to the built-in one.", "ok")
            return redirect(url_for("settings") + "#reminder-schedule")
        start = rm._int(request.form.get("start"), 0)
        steps = rm.parse_steps(list(zip(request.form.getlist("step_before"), request.form.getlist("step_every"))))
        problems = rm.validate_steps(start, steps)
        if problems:
            for p in problems:
                flash(f"Send schedule: {p}.", "err")
        else:
            overrides["reminder_schedule"] = {"start": start, "steps": steps}
            Config.write_overrides(config_path, overrides)
            log.info("Default reminder schedule changed by %s: %s", me,
                     rm.describe_steps({"start": start, "steps": steps}))
            flash("Default send schedule for new reminders saved. Existing reminders keep theirs.", "ok")
        return redirect(url_for("settings") + "#reminder-schedule")

    @app.post("/settings/reminder-wording")
    @admin_required
    def settings_reminder_wording():
        """Administrators: wording of the days left ({status}, built-in subject) and date format ({target}) – own
        form on the settings page (tab Reminder defaults)."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        me = current_user()["username"]
        if request.form.get("action") == "reset":
            overrides.pop("reminder_wording", None)
            Config.write_overrides(config_path, overrides)
            rm.set_wording(None)
            log.info("Wording of the days left in reminders reset to the built-in one by %s", me)
            flash("Wording of the days left and date format reset to the built-in (German) ones.", "ok")
            return redirect(url_for("settings") + "#reminder-wording")
        own = rm.set_wording({k: request.form.get(k) for k in rm.wording_defaults()})
        if own:
            overrides["reminder_wording"] = own
        else:
            overrides.pop("reminder_wording", None)
        Config.write_overrides(config_path, overrides)
        log.info("Wording of the days left in reminders changed by %s (%d own texts)", me, len(own))
        flash("Wording of the days left and date format saved. They apply to all reminders from now on.", "ok")
        return redirect(url_for("settings") + "#reminder-wording")

    @app.post("/settings/reminder-template")
    @admin_required
    def settings_reminder_template():
        """Administrators: default template and instructions for new reminders and the import – own form on the
        settings page."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        tid = (request.form.get("template_id") or "").strip()
        instructions = (request.form.get("instructions") or "").replace("\r\n", "\n")[:rm.INSTRUCTIONS_MAX]
        known = {t["id"]: t for t in rt.load(templates_file())}
        if tid and tid not in known:
            flash("This template does not exist (any more).", "err")
            return redirect(url_for("settings") + "#reminder-default")
        if tid:
            overrides["reminder_default_template"] = tid
        else:
            overrides.pop("reminder_default_template", None)
        if instructions.strip():
            overrides["reminder_default_instructions"] = instructions
        else:
            overrides.pop("reminder_default_instructions", None)
        Config.write_overrides(config_path, overrides)
        rm.set_default_instructions(instructions)
        name = known[tid]["name"] if tid else "none"
        log.info("Defaults for new reminders set by %s: template '%s', instructions %s", current_user()["username"],
                 name, f"“{instructions.strip()[:60]}”" if instructions.strip() else "empty")
        flash(f"Defaults for new reminders saved – template: {name if tid else 'none (chosen every time)'}"
              f", default instructions: {'set' if instructions.strip() else 'none'}.", "ok")
        return redirect(url_for("settings") + "#reminder-default")

    @app.route("/settings", methods=["GET", "POST"])
    @admin_required
    def settings():
        """Administrators: the settings page (several tabs). POST saves the main form – mailboxes, folders, run
        interval, history, webhooks, notifications, log level; the other tabs post to their own routes. All
        values are checked first; with any error nothing is saved."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        if request.method == "POST":
            f = request.form
            errors = []
            try:
                retention = int(f.get("retention_days", "365"))
                if not RETENTION_MIN <= retention <= RETENTION_MAX:
                    errors.append(f"Keep history: {RETENTION_MIN}–{RETENTION_MAX} days.")
            except ValueError:
                errors.append("Keep history must be a number of days.")
                retention = 365
            catch_up = f.get("catch_up", "all")
            if catch_up not in CATCH_UP_MODES:
                errors.append("Unknown setting for 'after a downtime'.")
                catch_up = "all"
            try:
                catch_up_days = int(f.get("catch_up_days", "7") or 7)
                if not CATCH_UP_DAYS_MIN <= catch_up_days <= CATCH_UP_DAYS_MAX:
                    errors.append(f"Catch-up days: {CATCH_UP_DAYS_MIN}–{CATCH_UP_DAYS_MAX}.")
            except ValueError:
                errors.append("Catch-up days must be a number.")
                catch_up_days = 7
            try:
                depth = int(f.get("folder_list_depth", "10"))
                if not FOLDER_DEPTH_MIN <= depth <= FOLDER_DEPTH_MAX:
                    errors.append(f"Folder list depth: {FOLDER_DEPTH_MIN}–{FOLDER_DEPTH_MAX} levels.")
            except ValueError:
                errors.append("Folder list depth must be a number.")
                depth = 10
            try:
                poll = int(f.get("poll_interval_seconds", "300"))
                maxm = int(f.get("max_messages_per_run", "200"))
                if poll < 30:
                    errors.append("The interval must be at least 30 seconds.")
                if not 1 <= maxm <= 5000:
                    errors.append("Max. mails per run: 1–5000.")
            except ValueError:
                errors.append("Interval and max. mails must be numbers.")
            hooks, named = {}, {}
            for kind, target in (("teams", hooks), ("hook", named)):
                for name, url in zip(f.getlist(f"{kind}_name"), f.getlist(f"{kind}_url")):
                    name, url = name.strip(), url.strip()
                    if not name and not url:
                        continue
                    if not name or not url.lower().startswith("https://"):
                        errors.append(f"Webhook “{name or url}”: enter a name and an https URL.")
                        continue
                    target[name] = url
            if not f.get("source", "").strip() or not f.get("error", "").strip():
                errors.append("Default source and error folder must not be empty.")
            # mailbox table: parallel form lists, one row per mailbox; "mbx_active" holds the row indexes
            boxes, seen = [], set()
            addrs, srcs, errs, unms = (f.getlist(k) for k in ("mbx_address", "mbx_source", "mbx_error", "mbx_unmatched"))
            nos, starts, steps = f.getlist("mbx_no"), f.getlist("mbx_start"), f.getlist("mbx_step")
            active_set = set(f.getlist("mbx_active"))
            for i, addr in enumerate(addrs):
                addr = addr.strip()
                if not addr:
                    continue
                if not _EMAIL.match(addr):
                    errors.append(f"Invalid mailbox address: {addr}")
                    continue
                if addr.lower() in seen:
                    errors.append(f"Mailbox listed twice: {addr}")
                    continue
                seen.add(addr.lower())
                raw_no = (nos[i] if i < len(nos) else "").strip()
                no = int(raw_no) if raw_no.isdigit() and 1 <= int(raw_no) <= 9999 else None
                if raw_no and no is None:
                    errors.append(f"Mailbox {addr}: the number must be between 1 and 9999.")
                raw_start = (starts[i] if i < len(starts) else "").strip()
                raw_step = (steps[i] if i < len(steps) else "").strip()
                n_start = int(raw_start) if raw_start.isdigit() else numbering.DEFAULT_START
                n_step = int(raw_step) if raw_step.isdigit() else numbering.DEFAULT_STEP
                if raw_start and not (raw_start.isdigit() and numbering.START_MIN <= n_start <= numbering.START_MAX):
                    errors.append(f"Mailbox {addr}: the start number must be between {numbering.START_MIN} and "
                                  f"{numbering.START_MAX}.")
                if raw_step and not (raw_step.isdigit() and numbering.STEP_MIN <= n_step <= numbering.STEP_MAX):
                    errors.append(f"Mailbox {addr}: the step must be between {numbering.STEP_MIN} and "
                                  f"{numbering.STEP_MAX}.")
                boxes.append({"number": no or (max([b["number"] for b in boxes], default=0) + 1), "address": addr,
                              "source": srcs[i].strip() or None, "error": errs[i].strip() or None,
                              "unmatched": unms[i].strip() or None, "active": str(i) in active_set,
                              "number_start": n_start, "number_step": n_step})
            if not boxes:
                errors.append("Enter at least one mailbox.")
            boxes.sort(key=lambda b: b["number"])          # group order; equal numbers keep the order of the rows
            notes = {"sender": f.get("notify_sender", "").strip() or None,
                     "login_enabled": f.get("login_notify_enabled") == "on",
                     "login_to": parse_addresses(f.get("login_notify_to", "")),
                     "error_enabled": f.get("error_notify_enabled") == "on",
                     "error_to": parse_addresses(f.get("error_notify_to", "")),
                     "status_enabled": f.get("status_notify_enabled") == "on",
                     "status_to": parse_addresses(f.get("status_notify_to", "")),
                     "status_time": (f.get("status_notify_time") or "07:00")[:5]}
            if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", notes["status_time"]):
                errors.append("Status mail: enter a time as HH:MM.")
            for key, label in (("login", "Login notification"), ("error", "Error notification"),
                               ("status", "Status mail")):
                bad = [a for a in notes[f"{key}_to"] if not _EMAIL.match(a)]
                if bad:
                    errors.append(f"{label}: invalid address {', '.join(bad)}")
                elif notes[f"{key}_enabled"] and not notes[f"{key}_to"]:
                    errors.append(f"{label}: enter a recipient or switch it off.")
            if errors:
                for e in errors:
                    flash(e, "err")
            else:
                overrides.pop("mailbox", None)                  # single-mailbox key of old versions
                log_level = str(f.get("log_level") or "INFO").upper()
                if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):   # checked before anything is written
                    log_level = "INFO"
                overrides.update({
                    "mailboxes": boxes,
                    "folders": {"source": f["source"].strip(), "error": f["error"].strip(),
                                "unmatched": f.get("unmatched", "").strip() or None,
                                "create_missing": f.get("create_missing") == "on"},
                    "poll_interval_seconds": poll,
                    "max_messages_per_run": maxm,
                    "reprocess_inbox_on_start": False,          # option removed in 2.6
                    "catch_up": catch_up,
                    "catch_up_days": catch_up_days,
                    "retention_days": retention,
                    "folder_list_depth": depth,
                    "send_as": f.get("send_as", "").strip() or None,
                    "error_notification_webhook": f.get("error_notification_webhook", "").strip() or None,
                    "teams_webhooks": hooks,
                    "webhooks": named,
                    "logging": {"level": log_level},
                    "notifications": notes,
                })
                old_retention = cfg().retention_days if cfg() else retention
                if cfg() and cfg().folder_list_depth != depth:
                    folder_cache.clear()          # folder lists are read again with the new depth
                Config.write_overrides(config_path, overrides)
                try:
                    if worker and retention < old_retention:
                        worker.reload_config()
                        removed = worker.cleanup()
                        flash(f"Keep history shortened to {retention} days – {removed} older entries removed.", "ok")
                    if worker:
                        worker.reload_config()
                        logging.getLogger().setLevel(log_level)
                        if catch_up == "all":
                            worker.store.set_meta("restart_floor", "")   # catch up everything again right away
                    flash("Settings saved and applied.", "ok")
                    log.info("Settings changed via the web UI")
                    known = {b["address"].lower() for b in boxes}
                    orphaned = [e["name"] for e in load_entries() if e["mailbox"] and e["mailbox"] not in known]
                    if orphaned:
                        flash(f"{len(orphaned)} rule(s) only refer to mailboxes that are no longer configured and "
                              f"are skipped until you assign a mailbox: {', '.join(orphaned)}", "warn")
                except ConfigError as exc:
                    flash(f"Saved, but invalid: {exc}", "err")
                return redirect(url_for("settings"))
        s = store()
        return render_template("settings.html", c=cfg(), levels=LEVELS, config_path=str(config_path),
                               default_tpl=default_template_id(), default_instr=rm.default_instructions(),
                               instructions_max=rm.INSTRUCTIONS_MAX, app_name_max=branding.NAME_MAX,
                               all_templates=sorted(rt.load(templates_file()), key=rt.sort_key),
                               rs=reminder_schedule(), dd_defaults=dedup_defaults(), dd=dd,
                               td_groups=td.GROUPS, td_texts=(tdn := text_defaults_now()), td_builtin=td.BUILTIN,
                               td_custom=bool(td.changed(tdn)), td_watch=td.WATCH_KEYS,
                               td_placeholders=PLACEHOLDERS, td_watch_placeholders=wt.PLACEHOLDERS,
                               dd_custom=bool(overrides.get(dd.SETTINGS_KEY)),
                               wording_cases=rm.WORDING_CASES, wording_custom=rm.wording_custom(),
                               wording_max=rm.WORDING_MAX, wording_english=rm.wording_english(),
                               date_formats=rm.DATE_FORMATS, date_sample=date(2026, 12, 31),
                               max_steps=rm.MAX_STEPS, span_max=rm.SPAN_MAX, every_max=rm.EVERY_MAX,
                               span_min=rm.SPAN_MIN,
                               subject_placeholders={k: rm.PLACEHOLDERS[k] for k in rm.SUBJECT_PLACEHOLDERS},
                               admin_addresses=admin_addresses(), instance=nt.instance_name(),
                               status_last=s.get_meta(sr.LAST_SENT_META) if s else None,
                               formats=rm.FORMATS, placeholders=rm.PLACEHOLDERS, preview_sample=True,
                               sample_target=(rm.today_local() + timedelta(days=10)).isoformat(),
                               overrides=overrides, db=s.info() if s else None,
                               last_cleanup=s.get_meta("last_cleanup") if s else None,
                               retention_min=RETENTION_MIN, retention_max=RETENTION_MAX,
                               depth_min=FOLDER_DEPTH_MIN, depth_max=FOLDER_DEPTH_MAX,
                               catch_up_min=CATCH_UP_DAYS_MIN, catch_up_max=CATCH_UP_DAYS_MAX,
                               login_window=nt.LOGIN_WINDOW, error_window=nt.ERROR_WINDOW,
                               error_repeat=nt.ERROR_REPEAT,
                               mon=mon.settings(overrides), push_min=mon.PUSH_MIN, push_max=mon.PUSH_MAX,
                               exec_min=mon.EXEC_CHECK_MIN, exec_max=mon.EXEC_CHECK_MAX,
                               fail_min=mon.EXEC_FAIL_MIN, fail_max=mon.EXEC_FAIL_MAX,
                               exec_health=worker.status.executors if worker else [],
                               sys_secret=sc.secret_state(sc.load(store()) if store() else {}, mon.settings(overrides)),
                               mr_set=mr.settings(overrides), mr_key=mr.own_key(data_dir),
                               mr_state=(mr_state := mr.load_state(store()) if store() else {}),
                               mr_checked=datetime.fromtimestamp(mr_state["checked"]).strftime("%d.%m.%Y %H:%M:%S")
                               if mr_state.get("checked") else "",
                               mr_check_minutes=mr.CHECK_SECONDS // 60,
                               push_state=worker.pusher if worker else None, access_active=access.active,
                               base_url=(os.environ.get("MAILROUTER_BASE_URL") or "").strip().rstrip("/")
                               or request.host_url.rstrip("/"))

    @app.post("/settings/test-notification")
    @admin_required
    def test_notification():
        """Administrators: send a test login / error notification or the real status mail now (JSON answer)."""
        which = request.form.get("which")
        which = which if which in ("login", "error", "status") else "error"
        try:
            if which == "status":                 # the real status mail for the current period – the period stays
                if worker is None:
                    raise ValueError("background service not running")
                to = worker.send_status_mail(remember=False)
            else:
                to = notifier.send_test(which)
            log.info("Test %s notification sent to %s by %s", which, to, current_user()["username"])
            return jsonify(ok=True, message=f"✓ sent to {to}")
        except Exception as exc:
            log.warning("Test %s notification failed: %s", which, exc)
            return jsonify(ok=False, message=f"✗ {exc}"), 400

    @app.post("/settings/cleanup")
    @admin_required
    def cleanup_now():
        """Administrators: remove history entries older than the retention period now."""
        if _require_worker():
            removed = worker.cleanup()
            flash(f"History cleaned up: {removed} entries older than {worker.config.retention_days} days removed.", "ok")
        return redirect(url_for("settings"))

    @app.post("/settings/test-connection")
    @admin_required
    def test_connection():
        """Administrators: for every mailbox resolve the source folder and list the folders via Graph (also fills
        the folder cache for the rule form)."""
        if not _require_worker():
            return redirect(url_for("settings"))
        c = worker.config
        for m in c.mailboxes:
            try:
                g_ = worker.graph.for_mailbox(m.address)
                g_.resolve_folder(c.source_for(m))
                folders = g_.list_folder_paths(max_depth=c.folder_list_depth)
                folder_cache[m.address.lower()] = (time.time(), folders)
                flash(f"{m.address}: connection OK – {len(folders)} folders found"
                      + ("" if m.active else " (mailbox is disabled)") + ".", "ok")
            except Exception as exc:
                flash(f"{m.address}: connection failed – {exc}", "err")
        return redirect(url_for("settings"))

    @app.post("/settings/test-teams")
    @admin_required
    def test_teams():
        """Administrators: post a test card to a Teams channel – a configured channel name or a typed https URL.
        No SSRF check here: only administrators can call it."""
        from ..actions.teams import adaptive_card, post_card
        import requests
        url = request.form.get("url", "").strip()
        c = cfg()
        url = (c.teams_webhooks.get(url) if c else None) or url
        if not url.lower().startswith("https://"):
            return jsonify(ok=False, message="Not a valid URL"), 400
        try:
            post_card(requests.Session(), url, adaptive_card(
                f"✅ {app_name()} test", f"This test message comes from the {app_name()} web UI.",
                [("Sent", datetime.now(_tz()).strftime("%Y-%m-%d %H:%M:%S"))], None), 20)
            return jsonify(ok=True, message="Test message sent")
        except Exception as exc:
            return jsonify(ok=False, message=str(exc)), 502

    # ------------------------------------------------------- folder clean-up
    # Clean-up entries (cleanup.py): per mailbox and folder, remove mails older than N days; run by the worker
    # once a day at run_hour. All clean-up routes are for administrators only.
    cleanup_lock = threading.Lock()             # one writer of the clean-up file at a time

    def cleanup_file() -> Path:
        """The clean-up entries file next to the rules (or in the data folder without a valid config)."""
        c = cfg()
        return fc.cleanup_path(c) if c else data_dir / fc.FILE_NAME

    def cleanup_history() -> list:
        """Past clean-up runs (newest first) from the state database."""
        s = store()
        return fc.FolderCleaner(None, s, cleanup_file(), []).history() if s else []

    @app.route("/cleanup")
    @admin_required
    def cleanup_page():
        """Administrators: clean-up entries grouped by mailbox, last result per entry, recent runs, schedule."""
        data = fc.load(cleanup_file())
        known = mailbox_addresses()
        entries = sorted(data["entries"], key=fc.sort_key)
        problems = {e["id"]: fc.validate_entry(e, known) for e in entries}
        history = cleanup_history()
        last_per_entry: dict[str, tuple] = {}
        for run in reversed(history):                  # newest wins
            for r in run.results:
                last_per_entry[r.entry_id] = (run, r)
        # one group per configured mailbox (also empty ones), then entries whose mailbox no longer exists
        groups = [{"mailbox": m.lower(), "configured": True, "entries": [e for e in entries if e["mailbox"] == m.lower()]}
                  for m in known]
        known_l = {m.lower() for m in known}
        for m in sorted({e["mailbox"] for e in entries if e["mailbox"] not in known_l}):
            groups.append({"mailbox": m, "configured": False, "entries": [e for e in entries if e["mailbox"] == m]})
        s = store()
        busy = bool(worker and worker.status.cleanup_busy)
        nxt = fc.FolderCleaner(None, s, cleanup_file(), []).next_run() if s else None
        return render_template("cleanup.html", next_run=nxt, data=data, entries=entries, groups=groups,
                               problems=problems, history=history[:10],
                               last_per_entry=last_per_entry, modes=fc.MODES, busy=busy,
                               paused=bool(worker and worker.status.paused),
                               last_day=s.get_meta(fc.LAST_DAY_META) if s else None,
                               tz=str(_tz()), max_per_folder=fc.MAX_PER_FOLDER)

    def _cleanup_form(entry: dict, is_new: bool, problems: list[str] | None = None,
                      next_numbers: dict[str, int] | None = None):
        return render_template("cleanup_form.html", e=entry, is_new=is_new, problems=problems or [],
                               modes=fc.MODES, all_mailboxes=mailbox_addresses(),
                               days_min=fc.DAYS_MIN, days_max=fc.DAYS_MAX, next_numbers=next_numbers)

    @app.route("/cleanup/new", methods=["GET", "POST"])
    @app.route("/cleanup/<entry_id>", methods=["GET", "POST"])
    @admin_required
    def cleanup_edit(entry_id: str | None = None):
        """Administrators: create / change a clean-up entry (one per mailbox and folder). An empty number puts it
        after the last folder of the mailbox."""
        path = cleanup_file()
        with cleanup_lock:
            data = fc.load(path)
            existing = next((e for e in data["entries"] if e["id"] == entry_id), None) if entry_id else None
            if entry_id and existing is None:
                abort(404)
            if request.method == "GET":
                e = existing or fc.new_entry()
                if not existing and len(mailbox_addresses()) == 1:
                    e["mailbox"] = mailbox_addresses()[0].lower()
                pre = (request.args.get("mailbox") or "").lower()
                if not existing and pre in {m.lower() for m in mailbox_addresses()}:
                    e["mailbox"] = pre
                nexts = {m.lower(): fc.next_number(data["entries"], m, *start_step(m)) for m in mailbox_addresses()}
                if not existing:
                    e["no"] = nexts.get(e["mailbox"]) or fc.next_number([], "", *start_step(e["mailbox"]))
                return _cleanup_form(e, existing is None, next_numbers=None if existing else nexts)
            f = request.form
            e = fc.normalize_entry({"id": entry_id or None, "no": f.get("no"),
                                    "mailbox": f.get("mailbox"), "folder": f.get("folder"),
                                    "days": f.get("days"), "mode": f.get("mode"),
                                    "subfolders": f.get("subfolders") == "on", "active": f.get("active") == "on"})
            problems = fc.validate_entry(e, mailbox_addresses())
            dup = next((x for x in data["entries"] if x["id"] != e["id"] and x["mailbox"] == e["mailbox"]
                        and same_folder(x["folder"], e["folder"])), None)
            if dup:
                problems.append("this folder already has a clean-up entry in this mailbox – edit that one instead")
            if (f.get("no") or "").strip() and e["no"] is None:
                problems.append("the number must be a whole number of 0 or more")
            if problems:
                return _cleanup_form(e, existing is None, problems), 400
            if e["no"] is None:                       # left empty: after the last folder of the mailbox
                e["no"] = fc.next_number([x for x in data["entries"] if x["id"] != e["id"]], e["mailbox"],
                                         *start_step(e["mailbox"]))
            if existing:
                data["entries"] = [e if x["id"] == e["id"] else x for x in data["entries"]]
            else:
                data["entries"].append(e)
            fc.save(path, data)
        log.info("Folder clean-up %s: %s / %s – older than %d days, %s%s", "changed" if existing else "added",
                 e["mailbox"], e["folder"], e["days"], e["mode"], ", with subfolders" if e["subfolders"] else "")
        flash(f"Clean-up for “{e['folder']}” saved. Use “Preview” to see how many mails it would delete.", "ok")
        return redirect(url_for("cleanup_page"))

    @app.post("/cleanup/renumber")
    @admin_required
    def cleanup_renumber():
        """Administrators: number the clean-up folders of one mailbox start, start + step, … in their current
        order."""
        mbx = (request.form.get("mailbox") or "").strip().lower()
        if mbx not in mailbox_numbers():                                   # configured mailboxes only
            abort(404)
        start, step = start_step(mbx)
        with cleanup_lock:
            data = fc.load(cleanup_file())
            n = sum(1 for e in data["entries"] if e["mailbox"] == mbx)
            changed = fc.renumber(data["entries"], lambda _m: (start, step), [mbx])
            if changed:
                fc.save(cleanup_file(), data)
        log.info("[%s] Web UI: %d clean-up folder(s) renumbered from %d in steps of %d, %d changed (by %s)", mbx, n,
                 start, step, changed, current_user()["username"])
        flash(f"Clean-up folders of {mbx} renumbered: {start}, {start + step}, {start + 2 * step} … – {changed} of {n} "
              "changed, the order is the same." if changed else f"The clean-up folders of {mbx} are already numbered "
              f"from {start} in steps of {step}.", "ok")
        return redirect(url_for("cleanup_page") + f"#group-{mbx}")

    @app.post("/cleanup/<entry_id>/<op>")
    @admin_required
    def cleanup_op(entry_id: str, op: str):
        """Administrators: toggle / delete an entry (deleting the entry deletes no mails), or start a preview /
        real clean-up of just this folder in the worker."""
        path = cleanup_file()
        if op in ("toggle", "delete"):
            with cleanup_lock:
                data = fc.load(path)
                e = next((x for x in data["entries"] if x["id"] == entry_id), None)
                if e is None:
                    abort(404)
                if op == "toggle":
                    e["active"] = not e["active"]
                    msg = f"Clean-up for “{e['folder']}” {'enabled' if e['active'] else 'disabled'}."
                else:
                    data["entries"] = [x for x in data["entries"] if x["id"] != entry_id]
                    msg = f"Clean-up entry for “{e['folder']}” removed (no mails were deleted)."
                fc.save(path, data)
            flash(msg, "ok")
        elif op in ("preview", "run"):
            if _require_worker():
                worker.trigger_cleanup(dry_run=op == "preview", entry_id=entry_id)
                flash("Preview started for this folder – nothing is deleted." if op == "preview"
                      else "Clean-up started for this folder.", "ok")
        else:
            abort(404)
        return redirect(url_for("cleanup_page"))

    @app.post("/cleanup/run")
    @admin_required
    def cleanup_run():
        """Administrators: run the clean-up of all active entries now (or a preview that deletes nothing)."""
        if _require_worker():
            dry = request.form.get("dry_run") == "1"
            worker.trigger_cleanup(dry_run=dry)
            log.info("Folder clean-up %s started via the web UI", "preview" if dry else "run")
            flash("Preview started – nothing is deleted. The result appears below in a moment." if dry
                  else "Clean-up started for all active folders. The result appears below.", "ok")
        return redirect(url_for("cleanup_page"))

    @app.post("/cleanup/schedule")
    @admin_required
    def cleanup_schedule():
        """Administrators: hour of the daily clean-up (0–23, container time)."""
        path = cleanup_file()
        with cleanup_lock:
            data = fc.load(path)
            try:
                hour = int(request.form.get("run_hour", ""))
                assert 0 <= hour <= 23
            except (ValueError, AssertionError):
                flash("Please choose an hour between 0 and 23.", "err")
                return redirect(url_for("cleanup_page"))
            data["run_hour"] = hour
            fc.save(path, data)
        flash(f"The daily clean-up now runs at {hour:02d}:00.", "ok")
        return redirect(url_for("cleanup_page"))

    # ------------------------------------------------------- mailbox folder lists (rule / clean-up forms)
    def read_folders(mailbox: str) -> list[str]:
        """Read the folder tree of a mailbox from Graph (all levels) and refresh all caches."""
        g_ = worker.graph.for_mailbox(mailbox)
        if hasattr(g_, "clear_folder_cache"):
            g_.clear_folder_cache()            # forget folder IDs too (renamed/deleted folders)
        folders = g_.list_folder_paths(max_depth=worker.config.folder_list_depth)
        try:                                   # real names of Inbox, Archive … in the language of the mailbox
            wk_cache[mailbox.lower()] = g_.well_known_names() if hasattr(g_, "well_known_names") else {}
        except Exception as exc:
            log.debug("Well-known folder names of %s not available: %s", mailbox, exc)
            wk_cache[mailbox.lower()] = {}
        folder_cache[mailbox.lower()] = (time.time(), folders)
        return folders

    def folder_answer(mbx: str, folders: list[str], loaded: float):
        """JSON for the folder pickers: the paths plus `aliases` (Inbox / Posteingang / … -> real name of the
        well-known folder in this mailbox) and `inbox` (real name of the inbox, the default parent of new folders)."""
        names = wk_cache.get(mbx, {})
        return jsonify(folders=folders, loaded=loaded, aliases=folder_aliases(names),
                       inbox=names.get("inbox") or "Inbox")

    @app.post("/folders/refresh")
    @writer_required
    def folders_refresh():
        """Writers: read the folder trees of all mailboxes the user can_see again from Graph (read-only)."""
        if _require_worker():
            for m in worker.config.mailboxes:
                if not can_see(m.address):
                    continue
                try:
                    n = len(read_folders(m.address))
                    flash(f"{m.address}: {n} folders read.", "ok")
                except Exception as exc:
                    flash(f"{m.address}: folders could not be read – {exc}", "err")
            log.info("Mailbox folders re-read via the web UI")
        nxt = request.form.get("next", "")
        return redirect(nxt if local_path(nxt) else url_for("rules_list"))

    @app.route("/api/folders")
    @login_required
    def api_folders():
        """Folder paths of a mailbox for the folder pickers (JSON). Login required plus can_see; served from the
        cache for 5 minutes unless ?refresh=1."""
        if worker is None:
            return jsonify(folders=[], error="background service not running")
        mbx = (request.args.get("mailbox") or (visible_mailboxes() or [worker.config.mailbox])[0]).lower()
        if not can_see(mbx):                              # first: others must not learn which mailboxes exist
            abort(403)
        if mbx not in {m.address.lower() for m in worker.config.mailboxes}:
            return jsonify(folders=[], error=f"mailbox {mbx} is not configured"), 404
        cached = folder_cache.get(mbx)
        if cached and cached[0] > time.time() - 300 and request.args.get("refresh") != "1" and mbx in wk_cache:
            return folder_answer(mbx, cached[1], cached[0])
        try:
            folders = read_folders(mbx)
            return folder_answer(mbx, folders, folder_cache[mbx][0])
        except Exception as exc:
            log.debug("Folder list not available: %s", exc)
            return jsonify(folders=[], error=str(exc))

    # ------------------------------------------------------- access list (page helper; the route follows below)
    def _access_page(enabled: bool, rows: list[dict], problems: list[str] | None = None):
        """Render the access list page; it also shows whether the admin's own address is allowed, so that an
        administrator does not lock themselves out."""
        ip = client_ip()
        ok, hit = access.check(ip)
        return render_template("access.html", enabled=enabled, rows=rows, problems=problems or [],
                               file_problems=access.problems, path=str(access.path), my_ip=ip, my_ok=ok,
                               my_entry=hit.value if hit else None, active=access.active,
                               refresh=acc.DNS_REFRESH), (400 if problems else 200)

    # ------------------------------------------------------- executors (MailRouter Executor on Windows / Linux machines)
    # An executor is a small HTTPS service on another machine that runs pre-configured commands for the rule
    # action "executor". Entries come from config.yaml (read-only here) or from the web UI (settings.json, wins
    # by name). The secret never goes back to the browser; the TLS certificate can be pinned by fingerprint.
    # All executor routes are for administrators only.
    def web_executors() -> dict[str, dict]:
        """The executors entered in the web UI (settings.json) – name -> raw settings incl. secret."""
        ex = (Config.read_overrides(config_path) if config_path.exists() else {}).get("executors")
        return dict(ex) if isinstance(ex, dict) else {}

    def save_web_executors(items: dict[str, dict]) -> str | None:
        """Write them and apply them; returns an error text if the configuration cannot be loaded any more."""
        overrides = Config.read_overrides(config_path) if config_path.exists() else {}
        if items:
            overrides["executors"] = items
        else:
            overrides.pop("executors", None)
        Config.write_overrides(config_path, overrides)
        try:
            if worker:
                worker.reload_config()
                worker.recheck_executors()            # monitoring sees new / changed / switched-off executors now
            else:
                Config.load(config_path)
        except ConfigError as exc:
            return str(exc)
        return None

    def executor_usage() -> dict[str, list[str]]:
        """Executor name -> names of the rules whose "executor" action uses it."""
        used: dict[str, list[str]] = defaultdict(list)
        for e in load_entries():
            if "executor" in e["actions"] and e.get("executor"):
                used[e["executor"]].append(e["name"] or e["id"])
        return used

    def _executor_form(x: dict, orig: str | None, problems: list[str] | None = None):
        return render_template("executor_form.html", x=x, orig=orig, problems=problems or [],
                               has_secret=bool(orig and web_executors().get(orig, {}).get("secret")),
                               timeout_min=EXECUTOR_TIMEOUT_MIN, timeout_max=EXECUTOR_TIMEOUT_MAX,
                               used=executor_usage().get(orig or "", [])), (400 if problems else 200)

    @app.route("/executors")
    @admin_required
    def executors_list():
        """Administrators: all executors (config.yaml and web UI) with their health and the rules using them;
        also names used by rules that exist nowhere ("missing")."""
        c = cfg()
        web, yaml_names, used = web_executors(), yaml_executor_names(config_path), executor_usage()
        items = []
        for name, t in sorted((c.executors if c else {}).items(), key=lambda kv: kv[0].lower()):
            items.append({"name": name, "url": t.url, "client_id": t.client_id, "timeout": t.timeout,
                          "active": t.active,
                          "fingerprint": format_fingerprint(t.fingerprint) if t.fingerprint else "",
                          "web": name in web, "yaml": name in yaml_names, "rules": used.get(name, [])})
        for name in sorted(set(web) - {i["name"] for i in items}):       # invalid web entry (config not loaded)
            items.append({"name": name, "url": web[name].get("url", ""), "client_id": web[name].get("client_id", ""),
                          "timeout": web[name].get("timeout", ""), "fingerprint": "", "web": True, "yaml": False,
                          "active": web[name].get("active", True) is not False,
                          "rules": used.get(name, []), "broken": True})
        missing = sorted(n for n in used if n not in {i["name"] for i in items})
        health = {h.name: h for h in (worker.status.executors if worker else [])}
        for i in items:
            i["health"] = health.get(i["name"]) if i.get("active") else None
        return render_template("executors.html", items=items, missing=missing, used=used,
                               watch=mon.settings(Config.read_overrides(config_path)) if worker else None)

    @app.route("/executors/new", methods=["GET", "POST"])
    @app.route("/executors/<name>/edit", methods=["GET", "POST"])
    @admin_required
    def executor_edit(name: str | None = None):
        """Administrators: add / change an executor entered in the web UI (config.yaml entries are changed there).
        An empty secret keeps the saved one; a rename also renames it in all rules."""
        web = web_executors()
        if name is not None and name not in web:
            if name in yaml_executor_names(config_path):
                flash(f"Executor “{name}” is defined in config.yaml – change it there.", "warn")
                return redirect(url_for("executors_list"))
            abort(404)
        if request.method == "GET":
            x = dict(web[name], name=name) if name else {"name": "", "url": "https://", "client_id": "",
                                                          "fingerprint": "", "timeout": 120, "active": True}
            x["active"] = x.get("active", True) is not False
            x.pop("secret", None)                      # never sent back to the browser
            if x.get("fingerprint"):
                x["fingerprint"] = format_fingerprint(x["fingerprint"])
            return _executor_form(x, name)
        f = request.form
        new_name = f.get("name", "").strip()
        x = {"name": new_name, "url": f.get("url", "").strip().rstrip("/"), "client_id": f.get("client_id", "").strip(),
             "fingerprint": f.get("fingerprint", "").strip(), "timeout": f.get("timeout", "").strip() or "120",
             "active": f.get("active") == "on"}
        secret = f.get("secret", "").strip() or (web.get(name, {}).get("secret", "") if name else "")
        problems = []
        if not EXECUTOR_NAME.fullmatch(new_name):
            problems.append("Name: 1–64 characters, letters, digits, dot, dash and underscore only.")
        elif new_name != name and (new_name in web or new_name in yaml_executor_names(config_path)):
            problems.append(f"An executor named “{new_name}” exists already.")
        try:
            timeout = int(x["timeout"])
            if not EXECUTOR_TIMEOUT_MIN <= timeout <= EXECUTOR_TIMEOUT_MAX:
                problems.append(f"Timeout: {EXECUTOR_TIMEOUT_MIN}–{EXECUTOR_TIMEOUT_MAX} seconds.")
        except ValueError:
            problems.append("Timeout must be a number of seconds.")
            timeout = 120
        if not problems:
            try:
                t = parse_executor(new_name, {**x, "secret": secret, "timeout": timeout})
            except ConfigError as exc:
                problems.append(str(exc).split(": ", 1)[-1].capitalize() + ".")
        if problems:
            return _executor_form(x, name, problems)
        entry = {"url": t.url, "client_id": t.client_id, "secret": secret,
                 "fingerprint": format_fingerprint(t.fingerprint) if t.fingerprint else "", "timeout": t.timeout,
                 "active": t.active}
        items = {k: v for k, v in web.items() if k != name}
        items[new_name] = entry
        err = save_web_executors(items)
        renamed = 0
        if name and new_name != name:          # rules follow the new name
            before = load_entries()
            after = [dict(e, executor=new_name) if e.get("executor") == name else e for e in before]
            renamed = sum(1 for a, b in zip(before, after) if a is not b)
            if renamed:
                save_rules(before, after, note=f"executor renamed {name} → {new_name}")
        log.info("Executor %s %s by %s (%s, client %s)%s", new_name, "changed" if name else "added",
                 current_user()["username"], t.url, t.client_id,
                 f" – renamed from {name}, {renamed} rule(s) updated" if name and name != new_name else "")
        if err:
            flash(f"Saved, but the configuration is invalid: {err}", "err")
        else:
            flash(f"Executor “{new_name}” saved" + (f" – {renamed} rule(s) now use the new name." if renamed else ".")
                  + (" Tip: test the connection." if not name else ""), "ok")
        return redirect(url_for("executors_list"))

    @app.post("/executors/<name>/toggle")
    @admin_required
    def executor_toggle(name: str):
        """Administrators: switch a web UI executor on / off (rules using an inactive one skip the command)."""
        web = web_executors()
        if name not in web:
            abort(404)
        active = web[name].get("active", True) is False          # the new state
        web[name] = {**web[name], "active": active}
        err = save_web_executors(web)
        log.info("Executor %s %s by %s", name, "activated" if active else "deactivated", current_user()["username"])
        n = len(executor_usage().get(name, []))
        flash(f"Executor “{name}” " + ("activated." if active else
              f"deactivated – {n} rule(s) using it skip the command (noted in the log)." if n else "deactivated.")
              + (f" Configuration invalid: {err}" if err else ""), "err" if err else "ok")
        return redirect(url_for("executors_list"))

    @app.post("/executors/<name>/delete")
    @admin_required
    def executor_delete(name: str):
        """Administrators: delete a web UI executor – refused while rules use it, unless config.yaml has an entry
        of the same name that then applies again."""
        web = web_executors()
        if name not in web:
            abort(404)
        used = executor_usage().get(name, [])
        in_yaml = name in yaml_executor_names(config_path)
        if used and not in_yaml:
            flash(f"Executor “{name}” is used by {len(used)} rule(s) ({', '.join(used[:5])}"
                  f"{' …' if len(used) > 5 else ''}) – change them first.", "err")
            return redirect(url_for("executors_list"))
        web.pop(name)
        err = save_web_executors(web)
        log.info("Executor %s deleted by %s", name, current_user()["username"])
        flash(f"Executor “{name}” deleted" + (" – the entry from config.yaml applies again." if in_yaml else ".")
              + (f" Configuration invalid: {err}" if err else ""), "err" if err else "ok")
        return redirect(url_for("executors_list"))

    def _executor_target_from_form(f):
        """(target, None) – a saved executor by name (list) or the values of the form (unsaved, an empty secret
        means the saved one); (None, json error response) if that is not possible."""
        c = cfg()
        orig = f.get("orig", "").strip()
        if f.get("url") is None:                      # list: saved executor by name
            target = (c.executors if c else {}).get(f.get("name", ""))
            if target is None:
                return None, (jsonify(ok=False, message="Executor not found – saved configuration invalid?"), 404)
            return target, None
        saved = web_executors().get(orig, {}) if orig else {}
        try:
            return parse_executor(f.get("name", "").strip() or "test", {
                "url": f.get("url", ""), "client_id": f.get("client_id", ""),
                "secret": f.get("secret", "").strip() or saved.get("secret", ""),
                "fingerprint": f.get("fingerprint", ""), "timeout": f.get("timeout") or 120}), None
        except ConfigError as exc:
            return None, (jsonify(ok=False, message=str(exc).split(": ", 1)[-1]), 400)

    @app.post("/executors/run-test")
    @admin_required
    def executor_run_test():
        """Administrators: run a command on the executor with a dummy mail – to test it without waiting for a real
        mail. Also for an inactive executor (manual test). Placeholders in the parameters use the dummy mail."""
        from ..actions import ActionError
        from ..actions.executor import test_mail, test_run
        from ..templating import render
        f = request.form
        target, problem = _executor_target_from_form(f)
        if problem:
            return problem
        command = f.get("command", "").strip()
        if not command:
            return jsonify(ok=False, message="Enter the name of a command configured on the executor."), 400
        params, bad = {}, []
        for n, line in enumerate(f.get("params", "").splitlines(), 1):
            if not line.strip():
                continue
            key, sep, val = line.partition("=")
            if not sep or not key.strip():
                bad.append(str(n))
            else:
                params[key.strip()] = val.strip()
        if bad:
            return jsonify(ok=False, message=f"Parameters: one NAME=value per line (line {', '.join(bad)})."), 400
        mail, eml = test_mail(f.get("subject", ""), f.get("sender", ""), f.get("body", ""), app_name(),
                              link=f.get("link", ""))
        values = {"subject": mail["subject"], "sender": mail["sender"], "sender_name": mail["sender_name"],
                  "received": mail["received"], "body": mail["body"], "preview": mail["body"][:200],
                  "rule": mail["rule"], "mailbox": "", "link": mail["link"], "inbox_tab": "",
                  "appinstance": app_name()}
        mail["message"] = render(f.get("message", "").strip(), values)       # like the rule's "Message" field
        values["message"] = mail["message"]
        params = {k: render(v, values) for k, v in params.items()}
        user = current_user()["username"]
        log.info("Executor %s: test run of '%s' by %s (params %s)", target.name, command, user, ", ".join(params) or "–")
        try:
            status, data = test_run(target, command, params, mail, eml, send_eml=f.get("send_eml") == "on")
        except ActionError as exc:
            log.warning("Executor %s: test run of '%s' failed: %s", target.name, command, exc)
            return jsonify(ok=False, message=str(exc)), 502
        if status not in (200, 202):
            msg = str(data.get("error") or f"HTTP {status}")
            log.warning("Executor %s: test run of '%s' refused (%s): %s", target.name, command, status, msg)
            return jsonify(ok=False, message=f"refused by the executor (HTTP {status}): {msg}"), 200
        state, code = data.get("status"), data.get("exit_code")
        ok = state == "started" or (state == "finished" and code == 0)
        log.log(logging.INFO if ok else logging.WARNING, "Executor %s: test run of '%s' – %s, exit code %s",
                target.name, command, state, code)
        return jsonify(ok=ok, done=True, status=state, exit_code=code, job_id=data.get("job_id", ""),
                       seconds=data.get("seconds"), stdout=data.get("stdout", ""), stderr=data.get("stderr", ""),
                       params=params, link=mail["link"], message=mail["message"])

    @app.post("/executors/test")
    @admin_required
    def executor_test():
        """Administrators: connection test – for a saved executor (name) or the values of the form (unsaved, secret
        optional)."""
        from ..actions import ActionError
        from ..actions.executor import ping
        target, problem = _executor_target_from_form(request.form)
        if problem:
            return problem
        try:
            data = ping(target)
        except ActionError as exc:
            log.info("Executor test %s failed: %s", target.name, exc)
            return jsonify(ok=False, message=str(exc)), 502
        cmds = data.get("commands") or []
        log.info("Executor test %s OK (version %s) by %s", target.name, data.get("version"), current_user()["username"])
        return jsonify(ok=True, version=data.get("version"), commands=cmds, inline=bool(data.get("inline")),
                       pinned=bool(target.fingerprint),
                       message=f"✓ reachable – executor {data.get('version') or '?'}, client "
                               f"“{data.get('client', target.client_id)}”, commands: "
                               + (", ".join(cmds) if cmds else "none allowed"))

    @app.post("/executors/fingerprint")
    @admin_required
    def executor_fingerprint():
        """Administrators: read the certificate fingerprint of an executor URL (to pin it in the form)."""
        from ..actions import ActionError
        from ..actions.executor import fetch_fingerprint
        try:
            return jsonify(ok=True, fingerprint=fetch_fingerprint(request.form.get("url", "")))
        except ActionError as exc:
            return jsonify(ok=False, message=str(exc)), 502

    # ------------------------------------------------------- access list (data/access.txt)
    @app.route("/access", methods=["GET", "POST"])
    @admin_required
    def access_page():
        """Administrators: IP addresses, networks and DNS names that may use the UI. Saving is refused when the
        new list would not allow the admin's own current address (no self lock-out)."""
        if request.method == "GET":
            return _access_page(access.enabled, access.status())
        f = request.form
        enabled = f.get("enabled") == "on"
        entries, problems, rows = [], [], []
        for value, note in zip(f.getlist("acc_value"), f.getlist("acc_note")):
            value, note = value.strip(), note.replace("#", "").strip()
            if not value:
                continue
            rows.append({"value": value, "note": note, "dns": False, "ips": [], "error": None, "age": None})
            e, err = acc.parse_entry(value, note)
            if err:
                problems.append(err)
            elif e and all(x.value != e.value for x in entries):
                entries.append(e)
        me = client_ip()
        if not problems and not access.would_allow(enabled, entries, me):
            problems.append(f"your current address {me} is not covered by the list – you would lock yourself out. "
                            "Add it (“+ My address”) or a DNS name that resolves to it.")
        if problems:
            return _access_page(enabled, rows, problems)
        access.save(enabled, entries)
        log.info("Access list changed by %s: %s, %d entries (%s)", current_user()["username"],
                 "on" if enabled and entries else "off", len(entries), ", ".join(e.value for e in entries) or "-")
        flash("Access list saved." + ("" if enabled and entries else " It is not active (switched off or empty)."),
              "ok")
        return redirect(url_for("access_page"))

    @app.post("/access/refresh")
    @admin_required
    def access_refresh():
        access.refresh_dns()
        flash("DNS names resolved again.", "ok")
        return redirect(url_for("access_page"))

    # ---------------------------------------------------------------- users / own account
    # Users live in data/users.json (users.py). Local users have a password; SSO users are created on their
    # first Microsoft login and only get role, mailboxes and "active" set here. The built-in administrator is
    # not in the file.
    @app.route("/users")
    @admin_required
    def users_list():
        """Administrators: all users with role and mailboxes."""
        return render_template("users.html", users=sorted(users.load(), key=lambda u: u["username"].lower()),
                               builtin_user=web_user, roles=ROLES, hints=ROLE_HINTS, sso=bool(sso),
                               configured={m.lower() for m in mailbox_addresses()})

    def _user_form(u: dict, is_new: bool, problems: list[str] | None = None):
        """Render the user form; mailboxes the user has but that are no longer configured are listed apart."""
        known = mailbox_addresses()
        extra = [m for m in u.get("mailboxes", []) if m not in {k.lower() for k in known}]
        is_sso = bool(u.get("sso")) if not is_new else bool(sso)
        return render_template("user_form.html", u=u, is_new=is_new, problems=problems or [], roles=ROLES,
                               hints=ROLE_HINTS, mailboxes=known, orphaned=extra, is_sso=is_sso,
                               sso=bool(sso)), (400 if problems else 200)

    @app.route("/users/new", methods=["GET", "POST"])
    @app.route("/users/<username>", methods=["GET", "POST"])
    @admin_required
    def user_edit(username: str | None = None):
        """Administrators: create / change a user. With SSO new users are Microsoft users (no password); the
        name of an SSO user comes from Entra ID and cannot be changed. An administrator cannot remove their own
        admin rights or disable themselves (no lock-out); the built-in name is reserved."""
        existing = users.get(username) if username else None
        if username and existing is None:
            abort(404)
        if request.method == "GET":
            return _user_form(existing or {"username": "", "role": "readonly", "mailboxes": [], "active": True,
                                           "theme": "auto"}, existing is None)
        f = request.form
        is_sso = bool(existing["sso"]) if existing else bool(sso)
        u = {"username": f.get("username", "").strip(), "role": f.get("role", ""),
             "mailboxes": f.getlist("mailboxes"), "active": f.get("active") == "on", "sso": is_sso,
             "oid": existing["oid"] if existing else None, "name": existing["name"] if existing else "",
             "entra_admin": existing["entra_admin"] if existing else False,
             "theme": f.get("theme") if f.get("theme") in THEMES else (existing["theme"] if existing else "auto")}
        if existing and existing["oid"]:
            u["username"] = existing["username"]          # comes from Entra ID
        pw = "" if is_sso else f.get("password", "")
        problems = [p for p in (validate_username(u["username"]),
                                validate_password(pw) if not is_sso and (pw or existing is None) else None) if p]
        if u["role"] not in ROLES:
            problems.append("please choose a role")
        if u["username"].lower() == web_user.lower():
            problems.append(f"“{web_user}” is the built-in administrator from the .env file – choose another name")
        if pw and pw != f.get("password2", ""):
            problems.append("the two passwords do not match")
        me = current_user()
        if existing and not me["builtin"] and existing["username"].lower() == me["username"].lower() \
                and (UserStore.effective_role(u) != ADMIN or not u["active"]):
            problems.append("you cannot take away your own administrator rights – ask another administrator")
        if not problems:
            try:
                saved = users.upsert(u["username"], u["role"], u["mailboxes"], u["active"], password=pw or None,
                                     original=existing["username"] if existing else None, sso=is_sso,
                                     theme=u["theme"])
            except ValueError as exc:
                problems.append(str(exc))
        if problems:
            return _user_form(u, existing is None, problems)
        log.info("User '%s' %s by %s: role %s, mailboxes %s%s", saved["username"],
                 "changed" if existing else "created", me["username"], saved["role"],
                 ", ".join(saved["mailboxes"]) or "none", "" if saved["active"] else ", disabled")
        flash(f"User “{saved['username']}” saved.", "ok")
        return redirect(url_for("users_list"))

    @app.post("/users/<username>/delete")
    @admin_required
    def user_delete(username: str):
        """Administrators: delete a user – not the own one. Their sessions end with the next request."""
        me = current_user()
        if not me["builtin"] and username.lower() == me["username"].lower():
            flash("You cannot delete your own user.", "err")
        elif users.delete(username):
            log.info("User '%s' deleted by %s", username, me["username"])
            flash(f"User “{username}” deleted.", "ok")
        else:
            abort(404)
        return redirect(url_for("users_list"))

    @app.route("/account", methods=["GET", "POST"])
    @login_required
    def account():
        """Own account page (login required): role and mailboxes; local users can change their password here
        (the current one is required). The session stays valid because "pwv" is updated."""
        me = current_user()
        if request.method == "POST" and not me["builtin"] and not me["sso"]:
            f = request.form
            pw = f.get("password", "")
            if not users.check(me["username"], f.get("current", "")):
                flash("The current password is wrong.", "err")
            elif validate_password(pw):
                flash(validate_password(pw).capitalize() + ".", "err")
            elif pw != f.get("password2", ""):
                flash("The two passwords do not match.", "err")
            else:
                users.set_password(me["username"], pw)
                session["pwv"] = users.get(me["username"])["password_hash"][-12:]
                log.info("User '%s' changed their password", me["username"])
                flash("Password changed.", "ok")
                return redirect(url_for("account"))
        return render_template("account.html", me=me, hints=ROLE_HINTS,
                               mailboxes=visible_mailboxes())

    @app.post("/theme")
    @login_required
    def set_theme():
        """Light / dark / automatic – stored with the user, every user may change their own."""
        me = current_user()
        theme = request.form.get("theme", "")
        if theme not in THEMES:
            abort(400)
        users.set_theme(None if me["builtin"] else me["username"], theme)
        nxt = request.form.get("next", "")
        return redirect(nxt if local_path(nxt) else url_for("account"))

    # ------------------------------------------------------------- reminders
    # Reminders (reminders.py): mails sent by the worker before a due date to a list of recipients, with
    # optional escalation and a "done" notification. Visibility: can_see of the reminder's mailbox, OR the
    # logged-in user is one of its recipients (3.33.0 – then read-only, but they may mark it as done).
    # Changing needs can_edit of the mailbox.
    def reminders_file() -> Path:
        """reminders.json next to the rules (or in the data folder without a valid config)."""
        c = cfg()
        return rm.reminders_path(c) if c else data_dir / rm.FILE_NAME

    def reminder_service() -> "rm.ReminderService | None":
        """The worker's reminder sender (sends test / immediate mails); None without the background service."""
        if worker is None:
            return None
        return worker.reminders

    def my_address() -> str:
        """E-mail address of the logged-in user: the user name when it is an address (Microsoft accounts: the UPN)."""
        cu = current_user()
        name = (cu or {}).get("username") or ""
        return name.lower() if "@" in name else ""

    def is_reminder_recipient(e: dict, rindex: dict | None = None) -> bool:
        """3.33.0: is the logged-in user a recipient of this reminder (reminder or escalation mails)? Recipients may
        see it (read-only) and mark it as done, even without access to its mailbox."""
        me = my_address()
        if not me:
            return False
        rindex = recipient_index() if rindex is None else rindex
        return any(a.lower() == me for a, _n in rm.resolve_recipients(e, rindex) + rm.escalation_recipients(e, rindex))

    def can_see_reminder(e: dict, rindex: dict | None = None) -> bool:
        """Mailbox access or recipient of the reminder (see the section comment)."""
        return can_see(e["mailbox"]) or is_reminder_recipient(e, rindex)

    def _find_reminder(entry_id: str) -> dict:
        """The reminder with this id – 404 if it does not exist or the user may not see it."""
        e = next((x for x in rm.load(reminders_file())["entries"] if x["id"] == entry_id), None)
        if e is None or not can_see_reminder(e):
            abort(404)
        return e

    @app.route("/reminders")
    @login_required
    def reminders_page():
        """Reminder list grouped by mailbox and customer. Login required; shows reminders the user can see
        (mailbox access or recipient)."""
        data = rm.load(reminders_file())
        now = datetime.now().astimezone().replace(tzinfo=None)
        today = now.date()
        known = mailbox_addresses()
        rindex = recipient_index()
        tindex = {t["id"]: t for t in rt.load(templates_file())}
        entries = [e for e in data["entries"] if can_see_reminder(e, rindex)]
        rows = []
        for e in sorted(entries, key=rm.sort_key):
            left = rm.days_left(e, today)
            rows.append({"e": e, "left": left, "in_window": rm.in_window(e, today),
                         "as_recipient": not can_see(e["mailbox"]),
                         "template": tindex.get(e.get("template_id") or ""),
                         "next": rm.next_send(e, now), "problems": rm.validate_entry(e, known, rindex, tindex),
                         "targets": rm.resolve_recipients(e, rindex),
                         "inactive": [rindex[i]["name"] for i in e["recipient_ids"]
                                      if i in rindex and not rindex[i]["active"]],
                         "status": rm.status_text(left) if left is not None else "–"})
        # customers: grouped case-insensitively, shown with the spelling from the customer list, else the first
        # spelling met; reminders without a customer go last
        names: dict[str, str] = {}
        listed = {c["name"].strip().lower(): c["name"].strip() for c in cu_store.load(customers_file())}
        for r in rows:
            c = (r["e"].get("customer") or "").strip()
            r["ckey"] = c.lower()
            if c:
                names.setdefault(c.lower(), listed.get(c.lower(), c))

        def by_customer(rs: list[dict]) -> list[dict]:
            out = []
            for key in sorted({r["ckey"] for r in rs}, key=lambda k: (k == "", k)):
                out.append({"key": key or "-", "name": names.get(key, ""),
                            "rows": [r for r in rs if r["ckey"] == key]})
            return out

        groups = []
        for m in visible_mailboxes():
            mrows = [r for r in rows if r["e"]["mailbox"] == m.lower()]
            groups.append({"mailbox": m.lower(), "configured": True, "rows": mrows, "customers": by_customer(mrows)})
        known_l = {m.lower() for m in known}
        shown = {g["mailbox"] for g in groups}
        for m in sorted({r["e"]["mailbox"] for r in rows if r["e"]["mailbox"] not in shown}):
            mrows = [r for r in rows if r["e"]["mailbox"] == m]       # not configured, or only as recipient
            groups.append({"mailbox": m, "configured": m in known_l, "rows": mrows, "customers": by_customer(mrows),
                           "as_recipient": all(r["as_recipient"] for r in mrows)})
        customers = [{"key": k, "name": names[k], "count": sum(1 for r in rows if r["ckey"] == k)}
                     for k in sorted(names)]
        without = sum(1 for r in rows if not r["ckey"])
        return render_template("reminders.html", groups=groups, total=len(rows), data=data, today=today,
                               customers=customers, without_customer=without,
                               only_as_recipient=bool(rows) and all(r["as_recipient"] for r in rows),
                               tz=str(_tz()), paused=bool(worker and worker.status.paused))

    def templates_file() -> Path:
        """Reminder templates file next to the rules (or in the data folder without a valid config)."""
        c = cfg()
        return rt.templates_path(c) if c else data_dir / rt.FILE_NAME

    def my_templates() -> list[dict]:
        """Templates the current user may see and use."""
        me = current_user()
        return sorted([t for t in rt.load(templates_file()) if rt.visible_to(t, me["username"], is_admin())],
                      key=rt.sort_key)

    def chosen_ids(f, field_name: str, before: list[str]) -> list[str]:
        """Recipient-list ids from a form field: only usable ones can be added, locked ones already set stay."""
        me, admin = current_user()["username"], is_admin()
        index = recipient_index()
        usable = {rid for rid, r in index.items() if rc.usable_by(r, me, admin)}
        ids = [i for i in f.getlist(field_name) if i in usable]
        ids += [i for i in before if i not in usable and i in index]
        return list(dict.fromkeys(ids))

    def chosen_recipients(f, existing: dict | None) -> tuple[list[str], list[str]]:
        """Recipients from the reminder form. Users can only add recipients they may use; recipients already in the
        reminder that they may not pick (or that became inactive) stay. Typed-in addresses from before 2.13 can
        only be removed, not added."""
        me, admin = current_user()["username"], is_admin()
        index = recipient_index()
        usable = {rid for rid, r in index.items() if rc.usable_by(r, me, admin)}
        before = existing["recipient_ids"] if existing else []
        ids = [i for i in f.getlist("recipient_ids") if i in usable]
        ids += [i for i in before if i not in usable and i in index]           # locked for this user – kept
        legacy_before = {a.lower(): a for a in (existing["recipients"] if existing else [])}
        legacy = [legacy_before[a.lower()] for a in f.getlist("legacy_recipients") if a.lower() in legacy_before]
        return list(dict.fromkeys(ids)), legacy

    def recipient_choices(e: dict) -> list[dict]:
        """List entries shown in the reminder form: the ones this user may use, plus the ones already selected."""
        me, admin = current_user()["username"], is_admin()
        out = []
        for r in rc.load(recipients_file()):
            selected = r["id"] in e.get("recipient_ids", [])
            usable = rc.usable_by(r, me, admin)
            if usable or selected:
                out.append({**r, "selected": selected, "usable": usable})
        return out

    def _reminder_form(e: dict, is_new: bool, problems: list[str] | None = None, readonly: bool = False):
        """Render the reminder form. Lists offer what the user may use, plus what the reminder already has
        (shown locked), so that saving never silently drops a template or recipient."""
        all_t = {t["id"]: t for t in rt.load(templates_file())}
        usable = my_templates()
        linked = all_t.get(e.get("template_id") or "")
        choices = usable + ([linked] if linked and linked["id"] not in {t["id"] for t in usable} else [])
        tpls = [{"id": t["id"], "name": t["name"], "format": t["format"], "subject": t["subject"], "owner": t["owner"],
                 "instructions": "{instructions}" in t["body"], "usable": t in usable} for t in choices]
        legacy_t = all_t.get((e.get("legacy") or {}).get("template_id") or "")
        creator = e.get("created_by") or (current_user()["username"] if is_new else "")
        today = rm.today_local()
        return render_template("reminder_form.html", e=e, is_new=is_new, problems=problems or [], readonly=readonly,
                               templates=tpls, linked_template=linked, legacy_template=legacy_t,
                               instructions_max=rm.INSTRUCTIONS_MAX, default_instr=rm.default_instructions(),
                               customers=[c for c in cu_store.load(customers_file())
                                          if cu_store.usable_by(c, current_user()["username"], is_admin())],
                               rcpts=recipient_choices(e),
                               esc_rcpts=[{**r, "usable": rc.usable_by(r, current_user()["username"], is_admin())}
                                          for r in rc.load(recipients_file())
                                          if rc.usable_by(r, current_user()["username"], is_admin())
                                          or r["id"] in e.get("escalate_ids", [])],
                               notify_rcpts=[{**r, "usable": rc.usable_by(r, current_user()["username"], is_admin())}
                                             for r in rc.load(recipients_file())
                                             if rc.usable_by(r, current_user()["username"], is_admin())
                                             or r["id"] in e.get("done_notify_ids", [])],
                               done_placeholders=rm.DONE_PLACEHOLDERS,
                               done_subject_placeholders=rm.DONE_SUBJECT_PLACEHOLDERS,
                               default_done_subject=rm.DEFAULT_DONE_SUBJECT, default_done_body=rm.DEFAULT_DONE_BODY,
                               escalate_max=rm.ESCALATE_MAX, escalation_prefix=rm.ESCALATION_PREFIX.strip(),
                               history_labels=REMINDER_EVENTS,
                               creator=creator, creator_name=users.display_name(creator),
                               edit_mailboxes=editable_mailboxes(), today=rm.today_local().isoformat(),
                               span_min=rm.SPAN_MIN, span_max=rm.SPAN_MAX,
                               placeholders={k: v for k, v in rm.PLACEHOLDERS.items() if k != "instructions"},
                               max_steps=rm.MAX_STEPS, every_max=rm.EVERY_MAX, tz=str(_tz()), formats=rm.FORMATS,
                               preview_subject=rm.subject(rm.resolve(e, all_t), today)
                               if e.get("name") and e.get("target") else ""), \
            (400 if problems else 200)

    @app.route("/reminders/new", methods=["GET", "POST"])
    @app.route("/reminders/<entry_id>", methods=["GET", "POST"])
    @login_required
    def reminder_edit(entry_id: str | None = None):
        """Show / create / change a reminder. Login required; an existing reminder needs can_see_reminder (else
        404) and is read-only without can_edit of its mailbox; creating and saving need can_edit of the chosen
        mailbox. Templates, recipient lists and customers can only be added if the user may use them – ones
        already in the reminder stay. The send state is taken from the file under rm.LOCK, because the worker
        may have sent a mail while the form was open."""
        path = reminders_file()
        existing = _find_reminder(entry_id) if entry_id else None
        if request.method == "GET":
            if existing:
                return _reminder_form(existing, False, readonly=not can_edit(existing["mailbox"]))
            if not editable_mailboxes():
                abort(403)
            e = rm.new_entry()
            tid = default_template_id()                            # set by administrators under Settings
            e["template_id"] = tid if tid in {t["id"] for t in my_templates()} else ""
            rs = reminder_schedule()
            e["start"], e["steps"] = rs["start"], [dict(s) for s in rs["steps"]]
            pre = (request.args.get("mailbox") or "").lower()
            boxes = [m.lower() for m in editable_mailboxes()]
            e["mailbox"] = pre if pre in boxes else (boxes[0] if len(boxes) == 1 else "")
            return _reminder_form(e, True)
        if existing and not can_edit(existing["mailbox"]):
            abort(403)
        if not existing and not editable_mailboxes():
            abort(403)
        f = request.form
        ids, legacy = chosen_recipients(f, existing)
        esc_ids = chosen_ids(f, "escalate_ids", existing["escalate_ids"] if existing else [])
        notify_ids = chosen_ids(f, "done_notify_ids", existing.get("done_notify_ids", []) if existing else [])
        done_body = (f.get("done_body") or "").replace("\r\n", "\n")
        if done_body.strip() == rm.DEFAULT_DONE_BODY.strip():
            done_body = ""                                # unchanged built-in text: keeps following future versions
        tpl_id = (f.get("template_id") or "").strip()
        if tpl_id and tpl_id != (existing or {}).get("template_id")                 and tpl_id not in {t["id"] for t in my_templates()}:
            tpl_id = ""                                   # only templates this user may use can be linked
        e = rm.normalize_entry({**(existing or {}), "id": entry_id or None, "mailbox": f.get("mailbox"),
                                "escalate_after": f.get("escalate_after") or "0", "escalate_ids": esc_ids,
                                "done_notify_ids": notify_ids, "done_body": done_body,
                                "done_subject": "" if (f.get("done_subject") or "").strip() == rm.DEFAULT_DONE_SUBJECT
                                else f.get("done_subject") or "",
                                "name": f.get("name"), "target": f.get("target"), "span": f.get("span"),
                                "send_time": f.get("send_time") or "",
                                "customer": f.get("customer") or "",
                                "recipient_ids": ids, "recipients": legacy,
                                "instructions": f.get("instructions") or "",
                                "start": f.get("start") or "0",
                                "steps": list(zip(f.getlist("step_before"), f.getlist("step_every"))),
                                "active": f.get("active") == "on", "template_id": tpl_id,
                                # the text from before 3.0 is kept until a template is chosen
                                "legacy": None if tpl_id else (existing or {}).get("legacy")})
        problems = rm.validate_entry(e, mailbox_addresses(), recipient_index(),
                                     {t["id"]: t for t in rt.load(templates_file())})
        if e["mailbox"] and not can_edit(e["mailbox"]):
            problems.append(f"you may not create reminders for {e['mailbox']}")
        if not customer_allowed(e.get("customer"), (existing or {}).get("customer")):
            problems.append(f"the customer “{e['customer']}” is not available to you")
        today = rm.today_local()
        left = rm.days_left(e, today)
        # a new due date must lie in the future; an unchanged one may already be past (overdue reminders stay editable)
        if left is not None and left < 1 and not (existing and existing["target"] == e["target"]):
            problems.append("the due date must be in the future")
        if problems:
            return _reminder_form(e, existing is None, problems)
        me = current_user()["username"]
        if not existing:
            e["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            e["created_by"] = me
            rm.add_history(e, "created", f"due {e['target']}", me)
        with rm.LOCK:
            data = rm.load(path)
            if existing:
                cur = next((x for x in data["entries"] if x["id"] == e["id"]), None)
                if cur:   # keep the send state the worker may have written meanwhile
                    for k in ("last_sent", "last_attempt", "sent_count", "last_error", "done_at", "done_by", "created",
                              "created_by", "history"):
                        e[k] = cur[k]
                    changed = [label for k, label in REMINDER_FIELDS.items() if cur.get(k) != e.get(k)]
                    if changed:
                        rm.add_history(e, "changed", ", ".join(changed), me)
                if not e["created_by"]:                       # reminders from before 2.12.2: whoever saves it
                    e["created_by"] = me
                data["entries"] = [e if x["id"] == e["id"] else x for x in data["entries"]]
            else:
                data["entries"].append(e)
            rm.save(path, data)
        log.info("[%s] Reminder '%s' %s by %s: due %s, time span %d days, sent at %s, to %s%s", e["mailbox"],
                 e["name"], "changed" if existing else "created", current_user()["username"], e["target"], e["span"],
                 e["send_time"],
                 ", ".join(a for a, _n in rm.resolve_recipients(e, recipient_index())) or "-",
                 "" if e["active"] else ", disabled")
        flash(f"Reminder “{e['name']}” saved.", "ok")
        return redirect(url_for("reminders_page"))

    # ---------------------------------------------------- reminder templates
    # Templates (reminder_templates.py) hold subject and body of reminder mails. Each has an owner and a
    # visibility (only me / chosen users / everybody); writers see the templates visible to them, only the owner
    # (and administrators) may change one. All template routes need writer rights.
    def all_usernames() -> list[str]:
        """All user names incl. the built-in administrator (for the "visible to" choices)."""
        return sorted({web_user, *(u["username"] for u in users.load())}, key=str.lower)

    def linked_reminders(template_id: str) -> list[dict]:
        """Reminders based on a template that the current user can see (with 'editable' set per reminder)."""
        return [{**e, "editable": can_edit(e["mailbox"])} for e in rm.load(reminders_file())["entries"]
                if e.get("template_id") == template_id and can_see(e["mailbox"])]

    def _tpl_form(t: dict, is_new: bool, problems: list[str] | None = None, readonly: bool = False):
        """Render the template form with a preview sample and the reminders that use the template."""
        others = [u for u in all_usernames() if u.lower() != (t.get("owner") or "").lower()]
        sample = rm.today_local() + timedelta(days=10)
        return render_template("template_form.html", t=t, is_new=is_new, problems=problems or [],
                               readonly=readonly, formats=rm.FORMATS, visibility=rt.VISIBILITY, usernames=others,
                               preview_sample=True, linked=[] if is_new else sorted(linked_reminders(t["id"]),
                                                                                     key=rm.sort_key),
                               subject_placeholders={k: rm.PLACEHOLDERS[k] for k in rm.SUBJECT_PLACEHOLDERS},
                               placeholders=rm.PLACEHOLDERS, sample_target=sample.isoformat(),
                               default_instr=rm.default_instructions(),
                               sample_mailbox=(editable_mailboxes() or [""])[0]), (400 if problems else 200)

    @app.route("/reminders/templates")
    @writer_required
    def tpl_list():
        """Writers: templates visible to the user, with how many visible reminders use each."""
        me = current_user()["username"]
        entries = rm.load(reminders_file())["entries"]
        rows = [{"t": t, "mine": rt.is_owner(t, me), "can_edit": rt.editable_by(t, me, is_admin()),
                 "linked": sum(1 for e in entries if e.get("template_id") == t["id"] and can_see(e["mailbox"]))}
                for t in my_templates()]
        return render_template("templates.html", rows=rows, visibility=rt.VISIBILITY, formats=rm.FORMATS)

    @app.route("/reminders/templates/new", methods=["GET", "POST"])
    @app.route("/reminders/templates/<template_id>", methods=["GET", "POST"])
    @writer_required
    def tpl_edit(template_id: str | None = None):
        """Writers: show / create / change a template (404 if not visible to the user, read-only unless
        rt.editable_by). ?copy=<id> starts a new template as a copy. Changes apply to the next mail of every
        reminder using it."""
        me = current_user()["username"]
        existing = None
        if template_id:
            existing = next((t for t in rt.load(templates_file()) if t["id"] == template_id), None)
            if existing is None or not rt.visible_to(existing, me, is_admin()):
                abort(404)
        may_edit = existing is None or rt.editable_by(existing, me, is_admin())
        if request.method == "GET":
            if existing is None:
                t = rt.new_template(me)
                src = request.args.get("copy")                         # "Duplicate"
                if src:
                    orig = next((x for x in my_templates() if x["id"] == src), None)
                    if orig:
                        t.update(name=orig["name"] + " (copy)", subject=orig["subject"], body=orig["body"],
                                 format=orig["format"])
                return _tpl_form(t, True)
            return _tpl_form(existing, False, readonly=not may_edit)
        if not may_edit:
            abort(403)
        f = request.form
        t = rt.normalize({"id": template_id or None, "name": f.get("tpl_name"), "body": f.get("body"),
                          "subject": f.get("subject"),
                          "format": f.get("format"), "visibility": f.get("visibility"),
                          "users": f.getlist("users"), "owner": existing["owner"] if existing else me})
        if template_id:
            t["id"] = template_id
        problems = rt.validate(t)
        if not problems and any(x["id"] != t["id"] and x["name"].lower() == t["name"].lower()
                                and rt.is_owner(x, t["owner"]) for x in rt.load(templates_file())):
            problems.append("you already have a template with this name")
        if problems:
            return _tpl_form(t, existing is None, problems)
        saved = rt.upsert(templates_file(), t)
        log.info("Reminder template '%s' %s by %s (%s%s)", saved["name"], "changed" if existing else "created", me,
                 rt.VISIBILITY[saved["visibility"]],
                 f": {', '.join(saved['users'])}" if saved["visibility"] == "users" else "")
        n = sum(1 for e in rm.load(reminders_file())["entries"] if e.get("template_id") == saved["id"])
        flash(f"Template “{saved['name']}” saved." + (f" It applies to the next mail of its {n} reminder"
                                                      f"{'' if n == 1 else 's'}." if existing and n else ""), "ok")
        return redirect(url_for("tpl_list"))

    @app.post("/reminders/templates/<template_id>/delete")
    @writer_required
    def tpl_delete(template_id: str):
        """Writers who may edit the template: delete it – refused while reminders use it or it is the default."""
        me = current_user()["username"]
        t = next((x for x in rt.load(templates_file()) if x["id"] == template_id), None)
        if t is None or not rt.visible_to(t, me, is_admin()):
            abort(404)
        if not rt.editable_by(t, me, is_admin()):
            abort(403)
        used = [e["name"] for e in rm.load(reminders_file())["entries"] if e.get("template_id") == template_id]
        if used:
            flash(f"Template “{t['name']}” is used by {len(used)} reminder{'' if len(used) == 1 else 's'} and cannot "
                  f"be deleted – choose another template there first: {', '.join(sorted(used)[:10])}"
                  + (" …" if len(used) > 10 else ""), "err")
            return redirect(url_for("tpl_edit", template_id=template_id, _anchor="linked"))
        if default_template_id() == template_id:
            flash(f"Template “{t['name']}” is the default template for new reminders and cannot be deleted – "
                  "choose another one under Settings → Reminder defaults first.", "err")
            return redirect(url_for("tpl_list"))
        rt.delete(templates_file(), template_id)
        log.info("Reminder template '%s' deleted by %s", t["name"], me)
        flash(f"Template “{t['name']}” deleted.", "ok")
        return redirect(url_for("tpl_list"))

    # ------------------------------------------------- search regex library pages (3.25)
    # Only administrators write search regexes (ReDoS risk, see guard_regex); the library makes vetted patterns
    # available to other users, per visibility. All library routes are for administrators only.
    def regex_users(regex_id: str) -> list[dict]:
        """Rules that use this library regex (all mailboxes – the pages are admin-only)."""
        return sorted((e for e in load_entries() if e.get("search_regex_id") == regex_id),
                      key=lambda e: (e["mailbox"], e["priority"] if isinstance(e["priority"], int) else 0))

    def _regex_form(r: dict, is_new: bool, problems: list[str] | None = None):
        return render_template("regex_form.html", r=r, is_new=is_new, problems=problems or [],
                               usernames=all_usernames(), visibility=srx.VISIBILITY, pattern_max=srx.PATTERN_MAX,
                               linked=[] if is_new else regex_users(r["id"]),
                               search_regex_in=SEARCH_REGEX_IN_LABELS), \
            (400 if problems else 200)

    @app.route("/rules/regexes")
    @admin_required
    def regex_list():
        """Administrators: the library with usage counts; "own" = rules with a pattern typed into the rule."""
        usage: dict[str, int] = defaultdict(int)
        own = 0
        for e in load_entries():
            if e.get("search_regex_id"):
                usage[e["search_regex_id"]] += 1
            elif e.get("search_regex"):
                own += 1
        return render_template("regexes.html", items=srx.load(regexes_file()), usage=usage, own=own,
                               visibility=srx.VISIBILITY)

    @app.route("/rules/regexes/new", methods=["GET", "POST"])
    @app.route("/rules/regexes/<regex_id>", methods=["GET", "POST"])
    @admin_required
    def regex_edit(regex_id: str | None = None):
        """Administrators: create / change a library regex (srx.validate checks syntax and ReDoS risk). A changed
        pattern applies to all rules using it from the next run. ?copy=<id> duplicates; ?name=&pattern= prefill
        (e.g. "add to library" from a rule)."""
        items = srx.load(regexes_file())
        existing = next((x for x in items if x["id"] == regex_id), None) if regex_id else None
        if regex_id and existing is None:
            abort(404)
        if request.method == "GET":
            if existing:
                return _regex_form(existing, False)
            src = next((x for x in items if x["id"] == request.args.get("copy")), None)   # "Duplicate"
            r = srx.normalize({"name": (src["name"] + " (copy)") if src else request.args.get("name", ""),
                              "pattern": src["pattern"] if src else request.args.get("pattern", ""),
                              "description": src["description"] if src else "",
                              "visibility": src["visibility"] if src else "all", "users": src["users"] if src else []})
            return _regex_form(r, True)
        f = request.form
        r = srx.normalize({"id": regex_id or None, "name": f.get("name"), "pattern": f.get("pattern"),
                          "description": f.get("description"), "visibility": f.get("visibility"),
                          "users": f.getlist("users")})
        if regex_id:
            r["id"] = regex_id
        problems = srx.validate(r, items)
        if problems:
            return _regex_form(r, existing is None, problems)
        saved = srx.upsert(regexes_file(), r)
        n = len(regex_users(saved["id"]))
        log.info("Search regex '%s' %s by %s (%s%s)%s", saved["name"], "changed" if existing else "created",
                 current_user()["username"], srx.VISIBILITY[saved["visibility"]],
                 f": {', '.join(saved['users'])}" if saved["users"] else "",
                 f" – pattern changed: {existing['pattern']!r} → {saved['pattern']!r}"
                 if existing and existing["pattern"] != saved["pattern"] else "")
        flash(f"Regex “{saved['name']}” saved." + (f" It applies to its {n} rule{'' if n == 1 else 's'} from the "
                                                    f"next run." if existing and n else ""), "ok")
        return redirect(url_for("regex_list"))

    @app.post("/rules/regexes/<regex_id>/delete")
    @admin_required
    def regex_delete(regex_id: str):
        """Administrators: delete a library regex – refused while rules use it."""
        r = next((x for x in srx.load(regexes_file()) if x["id"] == regex_id), None)
        if r is None:
            abort(404)
        used = regex_users(regex_id)
        if used:
            flash(f"Regex “{r['name']}” is used by {len(used)} rule{'' if len(used) == 1 else 's'} and cannot be "
                  f"deleted – choose another search regex there first: "
                  f"{', '.join(e['name'] for e in used[:10])}" + (" …" if len(used) > 10 else ""), "err")
            return redirect(url_for("regex_edit", regex_id=regex_id, _anchor="linked"))
        srx.delete(regexes_file(), regex_id)
        log.info("Search regex '%s' deleted by %s", r["name"], current_user()["username"])
        flash(f"Regex “{r['name']}” deleted.", "ok")
        return redirect(url_for("regex_list"))

    # ------------------------------------------------------- mail recipients
    # The recipient list (recipients.py): named addresses that reminders refer to by id ("recipient_ids").
    # Each entry has a visibility (who may pick it); maintained by administrators only. Before 2.13 addresses
    # were typed into each reminder ("recipients"); rcpt_takeover converts them.
    def recipients_file() -> Path:
        """Recipient list file next to the rules (or in the data folder without a valid config)."""
        c = cfg()
        return rc.recipients_path(c) if c else data_dir / rc.FILE_NAME

    def recipient_index() -> dict[str, dict]:
        """All recipient entries by id."""
        return rc.index(rc.load(recipients_file()))

    def legacy_addresses() -> dict[str, set]:
        """Addresses typed into reminders before 2.13 -> user names of the reminders' creators."""
        out: dict[str, set] = {}
        for e in rm.load(reminders_file())["entries"]:
            for a in e["recipients"]:
                out.setdefault(a.lower(), set())
                if e.get("created_by"):
                    out[a.lower()].add(e["created_by"])
        return out

    def _rcpt_form(r: dict, is_new: bool, problems: list[str] | None = None):
        return render_template("recipient_form.html", r=r, is_new=is_new, problems=problems or [],
                               usernames=all_usernames(), visibility=rc.VISIBILITY), (400 if problems else 200)

    @app.route("/reminders/recipients")
    @admin_required
    def rcpt_list():
        """Administrators: the recipient list with usage counts and the typed-in addresses still left."""
        items = rc.load(recipients_file())
        usage: dict[str, int] = defaultdict(int)
        for e in rm.load(reminders_file())["entries"]:
            for rid in e["recipient_ids"]:
                usage[rid] += 1
        return render_template("recipients.html", items=items, usage=usage, visibility=rc.VISIBILITY,
                               legacy=sorted(legacy_addresses()))

    @app.route("/reminders/recipients/new", methods=["GET", "POST"])
    @app.route("/reminders/recipients/<recipient_id>", methods=["GET", "POST"])
    @admin_required
    def rcpt_edit(recipient_id: str | None = None):
        """Administrators: add / change a recipient (address, display name, active, visibility)."""
        items = rc.load(recipients_file())
        existing = next((x for x in items if x["id"] == recipient_id), None) if recipient_id else None
        if recipient_id and existing is None:
            abort(404)
        if request.method == "GET":
            return _rcpt_form(existing or rc.normalize({"email": "", "name": "", "active": True}), existing is None)
        f = request.form
        r = rc.normalize({"id": recipient_id or None, "email": f.get("email"), "name": f.get("name"),
                          "active": f.get("active") == "on", "visibility": f.get("visibility"),
                          "users": f.getlist("users")})
        if recipient_id:
            r["id"] = recipient_id
        problems = rc.validate(r, items)
        if problems:
            return _rcpt_form(r, existing is None, problems)
        saved = rc.upsert(recipients_file(), r)
        log.info("Mail recipient %s <%s> %s by %s (%s, %s)", saved["name"], saved["email"],
                 "changed" if existing else "added", current_user()["username"],
                 "active" if saved["active"] else "inactive",
                 rc.VISIBILITY[saved["visibility"]] + (f": {', '.join(saved['users'])}" if saved["users"] else ""))
        flash(f"Recipient “{saved['name']}” saved.", "ok")
        return redirect(url_for("rcpt_list"))

    @app.post("/reminders/recipients/<recipient_id>/delete")
    @admin_required
    def rcpt_delete(recipient_id: str):
        """Administrators: delete a recipient and remove it from all reminders."""
        gone = rc.delete(recipients_file(), recipient_id)
        if gone is None:
            abort(404)
        n = rm.remove_recipient(reminders_file(), recipient_id)
        log.info("Mail recipient %s <%s> deleted by %s (removed from %d reminders)", gone["name"], gone["email"],
                 current_user()["username"], n)
        flash(f"Recipient “{gone['name']}” deleted" + (f" and removed from {n} reminder(s)." if n else "."), "ok")
        return redirect(url_for("rcpt_list"))

    @app.post("/reminders/recipients/take-over")
    @admin_required
    def rcpt_takeover():
        """Administrators: addresses typed into reminders before 2.13 -> entries in the recipient list (usable by
        the reminders' creators), and the reminders then refer to these entries. Both files are written under
        rm.LOCK so that the worker does not send from a half-converted reminder."""
        legacy = legacy_addresses()
        if not legacy:
            flash("There are no typed-in addresses left in the reminders.", "ok")
            return redirect(url_for("rcpt_list"))
        with rm.LOCK:
            items = rc.load(recipients_file())
            by_mail = {r["email"].lower(): r for r in items}
            added = 0
            for addr, creators in legacy.items():
                if addr not in by_mail:
                    r = rc.normalize({"email": addr, "name": addr, "active": True,
                                      "visibility": "users", "users": sorted(creators)})
                    r["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    items.append(r)
                    by_mail[addr] = r
                    added += 1
            rc.save(recipients_file(), items)
            data = rm.load(reminders_file())
            for e in data["entries"]:
                ids = [by_mail[a.lower()]["id"] for a in e["recipients"] if a.lower() in by_mail]
                e["recipient_ids"] = list(dict.fromkeys(e["recipient_ids"] + ids))
                e["recipients"] = []
            rm.save(reminders_file(), data)
        log.info("Typed-in reminder addresses taken over into the recipient list by %s: %d new entries",
                 current_user()["username"], added)
        flash(f"Taken over: {len(legacy)} address(es), {added} new recipient(s). Please enter the display names "
              "(used for {username}) – new entries can be used by the users who created those reminders.", "ok")
        return redirect(url_for("rcpt_list"))

    # ------------------------------------------------------------- customers
    # The customer list (customers.py): names with a contact person used as placeholders in reminder mails.
    # A reminder stores only the customer *name*; free-typed names are allowed. Maintained by administrators;
    # the visibility decides which users may pick a customer in a reminder.
    def customers_file() -> Path:
        """Customer list file next to the rules (or in the data folder without a valid config)."""
        c = cfg()
        return cu_store.customers_path(c) if c else data_dir / cu_store.FILE_NAME

    def customer_allowed(name: str | None, keep: str | None = None) -> bool:
        """May the current user use this customer (and so its contact person in the mails)? Free-typed names: yes;
        a customer of the list: if it is available to the user – or it is the one the reminder already had."""
        key = " ".join(str(name or "").split()).lower()
        if not key or is_admin() or key == " ".join(str(keep or "").split()).lower():
            return True
        c = cu_store.find(customers_file(), key)
        return c is None or cu_store.usable_by(c, current_user()["username"], False)

    def customer_usage() -> dict[str, int]:
        """How many reminders use each customer name (lower case)."""
        counts: dict[str, int] = defaultdict(int)
        for e in rm.load(reminders_file())["entries"]:
            if e["customer"]:
                counts[e["customer"].lower()] += 1
        return counts

    def _customers_page(new: dict | None = None, problems: list[str] | None = None):
        """Render the customer list with the "add" form (kept filled in when it has problems)."""
        return render_template("customers.html", customers=cu_store.load(customers_file()), usage=customer_usage(),
                               new=new or {"name": "", "note": ""}, problems=problems or []), (400 if problems else 200)

    @app.route("/reminders/customers", methods=["GET", "POST"])
    @admin_required
    def cust_list():
        """Administrators: the customer list; POST adds a customer and continues on its edit page."""
        if request.method == "GET":
            return _customers_page()
        c = cu_store.normalize({"name": request.form.get("name"), "note": request.form.get("note"),
                                "visibility": request.form.get("visibility"),
                                **{k: request.form.get(k) for k in cu_store.CONTACT_FIELDS}})
        problems = cu_store.validate(c, cu_store.load(customers_file()))
        if problems:
            return _customers_page(c, problems)
        c, _ = cu_store.upsert(customers_file(), c)
        log.info("Customer '%s' added by %s (%s)", c["name"], current_user()["username"], cu_store.VISIBILITY[c["visibility"]])
        if c["visibility"] == "users":            # choose the users on the edit page right away
            flash(f"Customer “{c['name']}” added – now tick the users who may pick it.", "ok")
        else:
            flash(f"Customer “{c['name']}” added (available to all users) – enter the contact person if needed.", "ok")
        return redirect(url_for("cust_edit", customer_id=c["id"]))

    @app.route("/reminders/customers/<customer_id>", methods=["GET", "POST"])
    @admin_required
    def cust_edit(customer_id: str):
        """Administrators: change a customer; on a rename the reminders can follow (rename_reminders)."""
        items = cu_store.load(customers_file())
        existing = next((x for x in items if x["id"] == customer_id), None)
        if existing is None:
            abort(404)
        used = customer_usage().get(existing["name"].lower(), 0)
        page = dict(used=used, usernames=all_usernames(), visibility=cu_store.VISIBILITY,
                    contact_fields=cu_store.CONTACT_FIELDS, customer_placeholders=rm.CUSTOMER_PLACEHOLDERS)
        if request.method == "GET":
            return render_template("customer_form.html", c=existing, problems=[], **page)
        f = request.form
        c = cu_store.normalize({"id": customer_id, "name": f.get("name"), "note": f.get("note"),
                                "visibility": f.get("visibility"), "users": f.getlist("users"),
                                **{k: f.get(k) for k in cu_store.CONTACT_FIELDS}})
        problems = cu_store.validate(c, items)
        if problems:
            return render_template("customer_form.html", c=c, problems=problems, **page), 400
        saved, old_name = cu_store.upsert(customers_file(), c)
        msg = f"Customer “{saved['name']}” saved."
        if old_name and request.form.get("rename_reminders") == "on":
            n = rm.rename_customer(reminders_file(), old_name, saved["name"])
            msg += f" {n} reminder(s) changed from “{old_name}” to the new name."
        log.info("Customer '%s' changed by %s%s – %s%s", saved["name"], current_user()["username"],
                 f" (was '{old_name}')" if old_name else "", cu_store.VISIBILITY[saved["visibility"]],
                 f": {', '.join(saved['users'])}" if saved["users"] else "")
        flash(msg, "ok")
        return redirect(url_for("cust_list"))

    @app.post("/reminders/customers/<customer_id>/delete")
    @admin_required
    def cust_delete(customer_id: str):
        """Administrators: remove a customer from the list – reminders keep the name as free text."""
        gone = cu_store.delete(customers_file(), customer_id)
        if gone is None:
            abort(404)
        log.info("Customer '%s' deleted by %s", gone["name"], current_user()["username"])
        flash(f"Customer “{gone['name']}” removed from the list. Reminders keep the name.", "ok")
        return redirect(url_for("cust_list"))

    # ------------------------------------------------------------- reminder preview / actions
    @app.post("/reminders/preview")
    @login_required
    def reminder_preview():
        """The mail as it would be sent today – from the (unsaved) form. Shown in a sandboxed frame.

        Login required; used by the reminder form and the template form ("body" in the form). Nothing is sent.
        The same "may use" rules as when saving apply (template visible, recipients usable, customer contact
        details only for customers available to the user)."""
        f = request.form
        saved = next((x for x in rm.load(reminders_file())["entries"] if x["id"] == f.get("id")), None) \
            if f.get("id") else None
        if saved and not can_see_reminder(saved):           # same visibility as the reminder list
            saved = None
        ids, legacy = chosen_recipients(f, saved)
        e = rm.normalize_entry({"id": f.get("id") or "", "mailbox": f.get("mailbox"), "name": f.get("name"),
                                "customer": f.get("customer") or "", "template_id": f.get("template_id") or "",
                                "recipient_ids": ids, "recipients": legacy,
                                "target": f.get("target"), "span": f.get("span"),
                                "instructions": f.get("instructions") or ""})
        if f.get("id"):
            e["id"] = f["id"]
        if "body" in f:                                    # template form: its unsaved subject and text
            e = {**e, "subject": " ".join((f.get("subject") or "").split())[:rm.SUBJECT_MAX],
                 "body": (f.get("body") or "").replace("\r\n", "\n"), "format": f.get("format") or "text",
                 "instructions": "Example instructions – the text entered in each reminder."}
        else:
            t = next((x for x in rt.load(templates_file()) if x["id"] == e["template_id"]), None)
            if t is None or not (rt.visible_to(t, current_user()["username"], is_admin())
                                 or (saved and saved.get("template_id") == t["id"])):
                return jsonify(error="please choose a template first"), 400
            e = rm.resolve(e, {t["id"]: t})
        # {username}: display name of the (first) recipient – templates and the settings page use an example
        targets = rm.resolve_recipients(e, recipient_index())
        if f.get("sample") == "1" or not targets:
            targets = targets or [("recipient@example.com", "Example Recipient")]
        e["user_display"] = targets[0][1]
        e = rm.with_customer(e, reminders_file())
        if not customer_allowed(e.get("customer"), (saved or {}).get("customer")):
            e["customer_info"] = {}                       # no contact details of customers hidden from the user
        if "body" in f and not e["customer_info"]:        # template form: an example contact person as well
            e["customer_info"] = {"first_name": "Erika", "last_name": "Example", "position": "IT manager",
                                  "phone": "+49 202 123456", "mobile": "+49 170 1234567",
                                  "email": "erika.example@example.com"}
        if not e["target"]:
            return jsonify(error="please enter a due date first"), 400
        if e["format"] not in rm.FORMATS:
            return jsonify(error="unknown text format"), 400
        today = rm.today_local()
        base = (os.environ.get("MAILROUTER_BASE_URL") or "").strip() or request.host_url.rstrip("/")
        try:
            body, is_html = rm.render_mail(e, today, base, preview=True)
        except Exception as exc:
            return jsonify(error=f"the text could not be converted: {exc}"), 400
        notes = []
        if e.get("instructions") and "{instructions}" not in e["body"]:
            notes.append("The template does not contain {instructions} – the instructions are not in the mail.")
        if rm.uses_logo(e):
            if e["format"] != "markdown":
                notes.append("{applogo} only shows the logo in Markdown texts – in plain text it stays empty.")
            elif branding_image("logo") is None:
                notes.append("{applogo} stays empty – no logo uploaded (Settings → General).")
        if not os.environ.get("MAILROUTER_BASE_URL"):
            notes.append("MAILROUTER_BASE_URL is not set – in the real mail {link} stays empty.")
        if len(targets) > 1:
            notes.append(f"Every recipient gets an own mail – shown is the one for {targets[0][1]}.")
        return jsonify(subject=rm.subject(e, today) if e["name"] else "(no name yet)", body=body, html=is_html,
                       sender=e["mailbox"] or "–", to=", ".join(f"{n} <{a}>" if n != a else a for a, n in targets),
                       link_note=" ".join(notes))

    @app.post("/reminders/<entry_id>/<op>")
    @login_required
    def reminder_op(entry_id: str, op: str):
        """done / toggle / delete / send a reminder. Login required and can_see_reminder (else 404); "done" is
        allowed to everybody who sees it (also recipients), the others need can_edit of its mailbox. "done"
        sets the new due date today + span and may send the done notification; "send" sends now via the
        worker."""
        if op not in ("done", "toggle", "delete", "send"):
            abort(404)
        path = reminders_file()
        me = current_user()["username"]
        e = _find_reminder(entry_id)                       # 404 if not visible
        if op != "done" and not can_edit(e["mailbox"]):
            abort(403)                                     # read-only users may only press "Done"
        if op == "send":
            svc = reminder_service()
            if svc is None:
                flash("The background service is not running – nothing was sent.", "err")
            else:
                res = svc.send_one(e, by=me)
                names = ", ".join(n for _a, n in rm.resolve_recipients(e, recipient_index()))
                if res.ok:
                    flash(f"Reminder “{e['name']}” sent to {names} (one mail each).", "ok")
                elif res.error and res.error.startswith("not sent to"):
                    flash(f"Reminder “{e['name']}” sent, but {res.error}", "warn")
                else:
                    flash(f"Reminder “{e['name']}” could not be sent: {res.error}", "err")
            if request.form.get("back") == "form":
                return redirect(url_for("reminder_edit", entry_id=entry_id))
            return redirect(url_for("reminders_page"))
        with rm.LOCK:
            data = rm.load(path)
            cur = next((x for x in data["entries"] if x["id"] == entry_id), None)
            if cur is None:
                abort(404)
            if op == "done":
                old_target = cur.get("target")
                rm.mark_done(cur, rm.today_local(), me)
                msg = (f"“{cur['name']}” marked as done – new due date "
                       f"{datetime.fromisoformat(cur['target']).strftime('%d.%m.%Y')}.")
                log.info("[%s] Reminder '%s' marked as done by %s – new due date %s", cur["mailbox"], cur["name"], me,
                         cur["target"])
            elif op == "toggle":
                cur["active"] = not cur["active"]
                rm.add_history(cur, "enabled" if cur["active"] else "disabled", "", me)
                msg = f"Reminder “{cur['name']}” {'enabled' if cur['active'] else 'disabled'}."
                log.info("[%s] Reminder '%s' %s by %s", cur["mailbox"], cur["name"],
                         "enabled" if cur["active"] else "disabled", me)
            else:
                data["entries"] = [x for x in data["entries"] if x["id"] != entry_id]
                msg = f"Reminder “{cur['name']}” deleted."
                log.info("[%s] Reminder '%s' deleted by %s", cur["mailbox"], cur["name"], me)
            rm.save(path, data)
        flash(msg, "ok")
        if op == "done" and rm.done_notice_recipients(cur, recipient_index()):
            svc = reminder_service()
            if svc is None:
                flash("The background service is not running – the done notification was not sent.", "warn")
            else:
                sent, error = svc.send_done_notice(cur, old_target, users.display_name(me), me)
                if error:
                    flash(f"Done notification {'partly ' if sent else ''}not sent: {error}", "err" if not sent else "warn")
                else:
                    flash(f"Done notification sent to {', '.join(sent)}.", "ok")
        return redirect(url_for("reminders_page"))

    # ------------------------------------------------------------- one-time data migrations at start-up
    # They run every time the app is created but only change something once; errors are logged, never raised.
    def migrate_to_templates() -> None:
        """3.0: every reminder is based on a template. Once: the former default text of the settings (or the
        built-in one, if there are no templates yet) becomes the template "Standard" and the default template;
        reminders.json is written in the new format (see reminders.load for how reminders are converted)."""
        try:
            overrides = Config.read_overrides(config_path) if config_path.exists() else {}
            if not overrides.get("templates_v3"):
                rd = overrides.pop("reminder_default", None) or {}
                std = None
                if str(rd.get("body") or "").strip():
                    std = rt.create_standard(templates_file(), web_user, " ".join(str(rd.get("subject") or "").split()),
                                             str(rd["body"]), str(rd.get("format") or "text"))
                elif not rt.load(templates_file()):
                    std = rt.create_standard(templates_file(), web_user, "", rm.DEFAULT_BODY, "text")
                if std:
                    overrides.setdefault("reminder_default_template", std["id"])
                    log.info("Reminder template '%s' created from the former default text", std["name"])
                overrides["templates_v3"] = True
                Config.write_overrides(config_path, overrides)
            n = rm.migrate_file(reminders_file())
            if n:
                log.warning("%d reminder(s) had an own text and need a template now – they send nothing until one "
                            "is chosen (Mail-Reminders, filter “with errors”)", n)
        except Exception as exc:                            # never block the start of the web UI
            log.error("Switching reminders to templates failed: %s", exc)

    migrate_to_templates()

    try:                                                   # 3.3: clean-up folders get a running number
        _n = fc.migrate_numbering(cleanup_file(), start_step)
        if _n:
            log.info("Clean-up folders now have a running number: %d folder(s) numbered (order unchanged)", _n)
    except Exception as exc:                               # never block the start of the web UI
        log.error("Numbering the clean-up folders failed: %s", exc)

    try:                                                   # 3.2: rule numbers count per mailbox
        _n = migrate_numbering(rules_path())
        if _n:
            log.info("Rule numbers now count per mailbox: %d rule(s) renumbered 10, 20, 30 … (order unchanged)", _n)
        _t = migrate_action_texts(rules_path())            # 3.20 – after the numbering (which checks version 3)
        if _t:
            log.info("Recipients / subject / message are now set per action: copied for %d rule(s)", _t)
    except Exception as exc:                               # never block the start of the web UI
        log.error("Renumbering the rules per mailbox failed: %s", exc)

    # ------------------------------------------------------------- more routes (web/extras.py)
    # extras.py has no access to the closures above, so the helpers it needs are passed as attributes of a
    # SimpleNamespace – the same permission checks, locks and file locations as here.
    from . import extras
    extras.register(app, SimpleNamespace(
        login_required=login_required, writer_required=writer_required, admin_required=admin_required,
        can_see=can_see, can_edit=can_edit, is_admin=is_admin, current_user=current_user,
        can_see_reminder=can_see_reminder,
        visible_mailboxes=visible_mailboxes, editable_mailboxes=editable_mailboxes,
        mailbox_addresses=mailbox_addresses, load_entries=load_entries, snapshot=snapshot, save_rules=save_rules,
        normalize_entry=normalize_entry, rules_lock=rules_lock, rules_path=rules_path, worker=worker, cfg=cfg,
        store=store, reminders_file=reminders_file, recipients_file=recipients_file,
        recipient_index=recipient_index, default_template_id=default_template_id, templates_file=templates_file,
        my_templates=my_templates, reminder_schedule=reminder_schedule, config_path=config_path,
        data_dir=data_dir, access=access, config_error=config_error, customer_allowed=customer_allowed))
    from . import dedup_views                               # Deduplicate pages (4.4)
    dedup_views.register(app, SimpleNamespace(
        login_required=login_required, writer_required=writer_required, can_see=can_see, can_edit=can_edit,
        is_admin=is_admin, current_user=current_user, visible_mailboxes=visible_mailboxes,
        editable_mailboxes=editable_mailboxes, mailbox_addresses=mailbox_addresses, start_step=start_step,
        worker=worker, cfg=cfg, store=store, data_dir=data_dir, dedup_defaults=dedup_defaults))
    return app
