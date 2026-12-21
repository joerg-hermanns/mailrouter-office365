"""Watch (4.11): alert when a rule has seen no mail for too long.

A rule normally acts when a mail arrives. With the watch switched on it also notices the opposite: the backup system
sends "[Success]" every night – if that mail has not come for N hours, something is wrong. The rule then runs its
*alert actions* (send mail, Teams, webhook, executor, Message Router – nothing that needs a mail), repeats them every M
hours while the silence lasts and, optionally, sends a "back again" message over the same channels when the next mail
arrives.

Settings – the entry key "watch" (a dict, see new_watch):
  enabled, hours (alert after), repeat_hours (0 = alert once), days / time_from / time_to (alerts only go out in this
  window; outside it they wait for its start – the hours count all the time), actions (WATCH_ACTIONS), params
  (action -> its own fields, WATCH_FIELDS), back (send "back again"), back_subject, back_message.

State – one meta key "watch:<rule id>" per rule in the state database (JSON):
  armed_at     when the first mail after switching on was seen (the hours never count from before that)
  last_seen    receivedDateTime of the newest mail the rule matched – the received time, not the processing time, so
               mails processed late after a MailRouter downtime do not cause a false alarm
  alert_first / alert_last / alerts   the alarm that is running (empty = none)
  alert_seen   last_seen when the alarm started – a newer mail ends the alarm ("back again")
  retry_at     all alert actions failed: try again from then on
  last_error   the error of the last alert (shown in the rule list)
A detailed rule whose sub-rules have a *watch label* (4.12) is watched per labelled sub-rule instead: one state per
sub-rule ("watch:<rule id>#<label>"), its own alarm, repeat and "back again"; the label is {watch_label} in the texts
and a sub-rule may have its own hours (watch_hours, 0 = the rule's). Without labels the rule is watched as a whole.
A rule (sub-rule) without state is "waiting for the first mail". The state is removed when the watch or the rule is switched off
(or the rule becomes invalid), so switching it on again waits for the first mail again.

MailRouter's own problems win: the check runs after a processing run and leaves out the mailboxes that could not be
read or still have unprocessed mails in that run; the restart floor (mails before it are never processed after a
downtime) also counts as "seen". While the service is paused there are no scheduled runs and so no checks.
"""
from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .processor import Processor
    from .rules import Rule, RuleSet

log = logging.getLogger(__name__)

# actions an alert may use: everything that does not need a mail (no forward / reply / delete / filing)
WATCH_ACTIONS = ("send_mail", "teams", "webhook", "executor", "messagerouter")
# the fields of each alert action (stored under watch.params[action][field], given to the action under that name)
WATCH_FIELDS = {
    "send_mail": ("recipients", "subject", "message"),
    "teams": ("teams_webhook", "subject", "message"),
    "webhook": ("webhook_url", "message"),
    "executor": ("executor", "executor_command", "message"),
    "messagerouter": ("recipients", "subject", "message", "messagerouter_severity", "messagerouter_timeout"),
}
PLACEHOLDERS = ["watch_label", "rule", "mailbox", "last_seen", "silent_hours", "threshold", "appinstance"]
ALERT_SUBJECT = "No mail for {silent_hours} h: {watch_label}"
ALERT_MESSAGE = ("\"{watch_label}\" ({mailbox}) has not received a mail since {last_seen} – {silent_hours} hours "
                 "(alert after {threshold} hours).")
BACK_SUBJECT = "Mail arrived again: {watch_label}"
BACK_MESSAGE = "\"{watch_label}\" ({mailbox}) received a mail again ({last_seen}) after {silent_hours} hours without mail."
HOURS_DEFAULT = 24
HOURS_MAX = 8760                      # one year
RETRY_MINUTES = 15                    # all alert actions failed: next try
META_PREFIX = "watch:"


def new_watch(**overrides: Any) -> dict:
    """The watch settings of a new rule (switched off)."""
    w = {"enabled": False, "hours": HOURS_DEFAULT, "repeat_hours": 0, "days": [], "time_from": "", "time_to": "",
         "actions": [], "params": {}, "back": False, "back_subject": "", "back_message": ""}
    w.update(overrides)
    return w


def _bool(v: Any) -> bool:
    from .rules import TRUE_VALUES
    return v if isinstance(v, bool) else str(v or "").strip().lower() in TRUE_VALUES


def _int(v: Any, default: int) -> Any:
    if v in (None, ""):
        return default
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return v                                         # reported by watch_problems


def normalize_watch(raw: Any) -> dict:
    """Bring the watch settings into shape (JSON text from a table import accepted); like normalize_entry it does not
    validate – watch_problems does."""
    from .rules import WEEKDAYS, _list_field
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return new_watch(_invalid=raw)
    if not isinstance(raw, dict):
        raw = {}
    w = new_watch()
    w["enabled"] = _bool(raw.get("enabled", False))
    w["back"] = _bool(raw.get("back", False))
    w["hours"] = _int(raw.get("hours"), HOURS_DEFAULT)
    w["repeat_hours"] = _int(raw.get("repeat_hours"), 0)
    days = [str(d).strip().lower()[:3] for d in _list_field(raw.get("days"))]
    w["days"] = [d for d in WEEKDAYS if d in days] + [d for d in days if d not in WEEKDAYS]
    if len(w["days"]) == 7:
        w["days"] = []
    for k in ("time_from", "time_to"):
        w[k] = str(raw.get(k) or "").strip()
    for k in ("back_subject", "back_message"):
        w[k] = str(raw.get(k) or "").strip()
    w["actions"] = [a for a in dict.fromkeys(str(a).strip().lower() for a in _list_field(raw.get("actions"))) if a]
    params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
    w["params"] = {}
    for a, fs in WATCH_FIELDS.items():
        p = params.get(a) if isinstance(params.get(a), dict) else {}
        vals = {}
        for f in fs:
            if f == "recipients":
                vals[f] = _list_field(p.get(f))
            elif f == "messagerouter_timeout":
                vals[f] = _int(p.get(f), 0)
            elif f == "messagerouter_severity":
                vals[f] = str(p.get(f) or "LOW").strip().upper()
            else:
                vals[f] = str(p.get(f) or "").strip()
        if any(v for k, v in vals.items() if k != "messagerouter_severity") or a in w["actions"]:
            w["params"][a] = vals                        # unused, empty actions are not stored
    return w


def action_params(w: dict, action: str) -> dict:
    """The parameters an alert action works with (its fields; executor without the .eml – there is no mail)."""
    p = {f: ([] if f == "recipients" else "") for f in WATCH_FIELDS.get(action, ())}
    p.update((w.get("params") or {}).get(action) or {})
    if action == "executor":
        p["send_eml"] = False
    return p


def watch_problems(w: dict, known_actions: dict[str, Any], condition: dict | None = None) -> list[str]:
    """What is wrong with switched-on watch settings ([] if switched off). condition: the tree of a detailed rule –
    its watch labels must be unique, their own hours valid."""
    from .rules import WEEKDAYS, _HHMM
    if "_invalid" in w:
        return [f"watch: invalid JSON '{w['_invalid']}'"]
    if not w.get("enabled"):
        return []
    problems = []
    if not isinstance(w["hours"], int) or not 1 <= w["hours"] <= HOURS_MAX:
        problems.append(f"watch: 'alert after' must be 1 – {HOURS_MAX} hours")
    if not isinstance(w["repeat_hours"], int) or not 0 <= w["repeat_hours"] <= HOURS_MAX:
        problems.append(f"watch: 'repeat every' must be 0 – {HOURS_MAX} hours")
    unknown = [d for d in w["days"] if d not in WEEKDAYS]
    if unknown:
        problems.append(f"watch: unknown weekday(s) {', '.join(unknown)} (mon … sun)")
    for k, label in (("time_from", "from"), ("time_to", "to")):
        if w[k] and not _HHMM.match(w[k]):
            problems.append(f"watch: time {label} '{w[k]}' is not a time (HH:MM)")
    if w["time_from"] and w["time_from"] == w["time_to"]:
        problems.append("watch: the time window is empty (from = to)")
    if not w["actions"]:
        problems.append("watch: choose at least one alert action")
    for a in w["actions"]:
        if a not in WATCH_ACTIONS:
            problems.append(f"watch: '{a}' cannot be used for an alert ({', '.join(WATCH_ACTIONS)})")
            continue
        validator = getattr(known_actions.get(a), "validate", None)
        if validator:
            problems.extend(f"watch {a}: {p}" for p in validator(action_params(w, a)))
    from .rules import condition_leaves
    seen: dict[str, int] = {}
    for k, leaf in enumerate(condition_leaves(condition), 1):
        name = str(leaf.get("watch_label") or "")
        if not name:
            continue
        if name.lower() in seen:
            problems.append(f"watch: sub-rules {seen[name.lower()]} and {k} have the same watch label '{name}'")
        seen.setdefault(name.lower(), k)
        h = leaf.get("watch_hours", 0)
        if not isinstance(h, int) or not 0 <= h <= HOURS_MAX:
            problems.append(f"watch: sub-rule {k}: own hours must be 0 (= the rule's) – {HOURS_MAX}")
    return problems


def targets(rule_id: str, w: dict, condition: dict | None) -> list[dict]:
    """What is watched: every sub-rule with a watch label, or – without labels – the rule as a whole.
    [{"key": state key, "label": "" for the whole rule, "hours": threshold, "leaf": sub-rule or None}]"""
    from .rules import condition_leaves
    hours = w.get("hours") if isinstance(w.get("hours"), int) else HOURS_DEFAULT
    out = []
    for leaf in condition_leaves(condition):
        name = str(leaf.get("watch_label") or "")
        if name:
            own = leaf.get("watch_hours")
            out.append({"key": f"{rule_id}#{name.lower()}", "label": name, "leaf": leaf,
                        "hours": own if isinstance(own, int) and own > 0 else hours})
    return out or [{"key": rule_id, "label": "", "hours": hours, "leaf": None}]


def rule_targets(rule: "Rule") -> list[dict]:
    return targets(rule.id, rule.watch or {}, rule.condition)


def entry_targets(e: dict) -> list[dict]:
    return targets(e["id"], e.get("watch") or {}, e.get("condition") if e.get("mode") == "detailed" else None)


def describe(w: dict) -> str:
    """'alert after 26 h, every 12 h, Mon–Fri 07:00–18:00' – for the rule list and the log."""
    from .rules import describe_time
    if not w or not w.get("enabled"):
        return ""
    parts = [f"alert after {w['hours']} h"]
    if w.get("repeat_hours"):
        parts.append(f"repeat every {w['repeat_hours']} h")
    when = describe_time(w.get("days") or [], w.get("time_from") or "", w.get("time_to") or "")
    if when:
        parts.append(f"only {when}")
    return ", ".join(parts)


# ------------------------------------------------------------------ state
def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_state(store, rule_id: str) -> dict | None:
    raw = store.get_meta(META_PREFIX + rule_id)
    if not raw:
        return None
    try:
        st = json.loads(raw)
    except ValueError:
        return None
    return st if isinstance(st, dict) else None


def load_states(store) -> dict[str, dict]:
    """{rule id: state} of every rule that has one."""
    out = {}
    for key, raw in store.meta_with_prefix(META_PREFIX).items():
        try:
            st = json.loads(raw) if raw else None
        except ValueError:
            st = None
        if isinstance(st, dict):
            out[key[len(META_PREFIX):]] = st
    return out


def save_state(store, rule_id: str, state: dict | None) -> None:
    if state is None:
        store.delete_meta(META_PREFIX + rule_id)
    else:
        store.set_meta(META_PREFIX + rule_id, json.dumps(state, ensure_ascii=False))


def record_hit(store, rule: "Rule", mail, now: datetime | None = None) -> None:
    """A mail matched the watched rule: remember its received time for the rule – or for every labelled sub-rule
    that matches the mail (the first mail arms the watch)."""
    from .rules import evaluate_condition
    now = now or datetime.now(timezone.utc)
    seen = _parse(getattr(mail, "received", "")) or now
    for t in rule_targets(rule):
        if t["leaf"] is not None:
            try:
                if not evaluate_condition(t["leaf"], mail, rule.regex_values):
                    continue
            except Exception as exc:  # noqa: BLE001 – e.g. attachment names not readable
                log.warning("Watch of rule '%s': sub-rule '%s' could not be checked: %s", rule.name, t["label"], exc)
                continue
        st = load_state(store, t["key"])
        name = rule.name + (f" / {t['label']}" if t["label"] else "")
        if st is None:
            st = {"armed_at": _iso(now), "last_seen": _iso(seen)}
            log.info("Watch of rule '%s' armed – first mail received %s", name, _iso(seen))
        elif seen > (_parse(st.get("last_seen")) or seen - timedelta(seconds=1)):
            st["last_seen"] = _iso(seen)
        else:
            continue
        save_state(store, t["key"], st)


def evaluate(w: dict, state: dict | None, now: datetime, floor: str | None = None, hours: int | None = None) -> dict:
    """How the watch of one rule stands: status off / waiting / ok / alarm, the silence in seconds, overdue …

    The silence counts from the newest of: last mail, arming, restart floor (mails before it were never processed)."""
    if not w or not w.get("enabled"):
        return {"status": "off"}
    if not state:
        return {"status": "waiting"}
    base = max(d for d in (_parse(state.get("last_seen")), _parse(state.get("armed_at")), _parse(floor),
                           datetime(2000, 1, 1, tzinfo=timezone.utc)) if d)
    silent = max(0, int((now - base).total_seconds()))
    if hours is None:
        hours = w["hours"] if isinstance(w.get("hours"), int) else HOURS_DEFAULT
    overdue = silent >= hours * 3600
    return {"status": "alarm" if overdue else "ok", "silent": silent, "overdue": overdue,
            "last_seen": state.get("last_seen") or "", "alerted": bool(state.get("alert_first")),
            "alerts": int(state.get("alerts") or 0), "last_error": state.get("last_error") or "",
            "alert_last": state.get("alert_last") or ""}


def duration(seconds: int) -> str:
    """'45 min', '7 h', '3 d 4 h'."""
    if seconds < 3600:
        return f"{max(1, seconds // 60)} min"
    h = seconds // 3600
    return f"{h} h" if h < 48 else f"{h // 24} d {h % 24} h".replace(" 0 h", "")


def label(ev: dict) -> tuple[str, str]:
    """(css class, text) for the rule list and the dashboard: '' / muted / err."""
    s = ev.get("status")
    if s == "waiting":
        return "muted", "waiting for the first mail"
    if s == "ok":
        return "muted", f"last mail {duration(ev['silent'])} ago"
    if s == "alarm":
        extra = (f" – {ev['alerts']} alert(s) sent" if ev.get("alerted") else " – alert waits for its time window")
        return "err", f"no mail for {duration(ev['silent'])}{extra}"
    return "", ""


def overview(entries: list[dict], store, now: datetime | None = None) -> dict[str, dict]:
    """{rule id: summary} for the active entries with the watch switched on (web UI). The summary has status
    (alarm if one target is in alarm), css, text, detail (one line per target) and targets (evaluate(...) plus
    label, css, text, hours per watched sub-rule – one entry with label "" for a rule watched as a whole)."""
    now = now or datetime.now(timezone.utc)
    states = load_states(store) if store is not None else {}
    floor = store.get_meta("restart_floor") if store is not None else None
    out = {}
    for e in entries:
        w = e.get("watch") or {}
        if not (e.get("active") and w.get("enabled")):
            continue
        evs = []
        for t in entry_targets(e):
            ev = evaluate(w, states.get(t["key"]), now, floor, t["hours"])
            ev["css"], ev["text"] = label(ev)
            ev.update(label=t["label"], hours=t["hours"])
            evs.append(ev)
        alarms = [x for x in evs if x["status"] == "alarm"]
        if len(evs) == 1 and not evs[0]["label"]:
            summary = dict(evs[0])
        else:
            waiting = sum(1 for x in evs if x["status"] == "waiting")
            if alarms:
                text = "no mail: " + ", ".join(f"{x['label']} ({duration(x['silent'])})" for x in alarms)
            else:
                text = f"{len(evs)} sub-rules watched – all received their mails"
            if waiting:
                text += f" · {waiting} waiting for the first mail"
            summary = {"status": "alarm" if alarms else "ok", "css": "err" if alarms else "muted", "text": text,
                       "last_error": "; ".join(f"{x['label']}: {x['last_error']}" for x in evs if x.get("last_error"))}
        summary["targets"] = evs
        summary["detail"] = "\n".join(f"{x['label'] or e.get('name', '')}: {x['text']}" for x in evs)
        out[e["id"]] = summary
    return out


def in_window(w: dict, now: datetime) -> bool:
    from .rules import time_matches
    return time_matches(w.get("days") or [], w.get("time_from") or "", w.get("time_to") or "", now.astimezone())


def _local(iso: str) -> str:
    dt = _parse(iso)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M") if dt else "–"


# ------------------------------------------------------------------ check and alerts
def check(proc: "Processor", rules: "RuleSet", skip_mailboxes: set[str] | None = None,
          now: datetime | None = None) -> list[str]:
    """After a processing run: send due alerts and "back again" messages. Returns one line per message sent (the
    run's details). skip_mailboxes: mailboxes (lower case) that could not be read or still have unprocessed mails
    in this run – their rules are not judged now."""
    now = now or datetime.now(timezone.utc)
    store = proc.store
    skip = {m.lower() for m in (skip_mailboxes or set())}
    active = {m.address.lower() for m in proc.config.active_mailboxes}
    watched = [(r, t) for r in rules.rules if r.watch and r.id for t in rule_targets(r)]
    states = load_states(store)
    # watch, rule or sub-rule label switched off / changed: start again with the next mail
    for key in set(states) - {t["key"] for _, t in watched}:
        save_state(store, key, None)
    floor = store.get_meta("restart_floor") or None
    out: list[str] = []
    for rule, t in watched:
        rid = t["key"]
        st = states.get(rid)
        if st is None or rule.mailbox.lower() in skip or rule.mailbox.lower() not in active:
            continue
        w = rule.watch
        name = rule.name + (f" / {t['label']}" if t["label"] else "")
        seen = _parse(st.get("last_seen"))
        if st.get("alert_first") and seen and seen > (_parse(st.get("alert_seen")) or seen):
            before = _parse(st.get("alert_seen")) or seen
            if w.get("back"):
                _send(proc, rule, t, st, "back", max(0, int((seen - before).total_seconds())), now, out)
            log.info("Watch of rule '%s': mail received again (%s) – alarm ended", name, _local(st["last_seen"]))
            for k in ("alert_first", "alert_last", "alerts", "alert_seen", "retry_at", "last_error"):
                st.pop(k, None)
            save_state(store, rid, st)
            continue
        ev = evaluate(w, st, now, floor, t["hours"])
        if not ev.get("overdue") or not in_window(w, now):
            continue
        last = _parse(st.get("alert_last"))
        retry = _parse(st.get("retry_at"))
        due = (not st.get("alert_first")
               or (retry is not None and now >= retry)
               or (w.get("repeat_hours") and last and now - last >= timedelta(hours=w["repeat_hours"])))
        if not due:
            continue
        ok = _send(proc, rule, t, st, "alert", ev["silent"], now, out)
        if not st.get("alert_first"):
            st["alert_first"] = _iso(now)
            st["alert_seen"] = st.get("last_seen") or ""
        st["alert_last"] = _iso(now)
        st["alerts"] = int(st.get("alerts") or 0) + 1
        if ok:
            st.pop("retry_at", None)
        else:
            st["retry_at"] = _iso(now + timedelta(minutes=RETRY_MINUTES))
        save_state(store, rid, st)
    return out


def _vars(rule: "Rule", t: dict, st: dict, silent: int) -> dict[str, str]:
    from .branding import app_name
    return {"watch_label": t["label"] or rule.name, "rule": rule.name, "mailbox": rule.mailbox,
            "last_seen": _local(st.get("last_seen") or ""), "silent_hours": str(silent // 3600),
            "threshold": str(t["hours"]), "appinstance": app_name()}


def _send(proc: "Processor", rule: "Rule", t: dict, st: dict, kind: str, silent: int, now: datetime,
          out: list[str]) -> bool:
    """Run the alert actions ("alert" or "back"). Each action runs on its own – one failing does not stop the
    others. Returns True if at least one succeeded; errors are logged and stored in the state (last_error)."""
    from .actions import ActionContext
    from .rules import MailView
    from .templating import render
    w = rule.watch
    v = _vars(rule, t, st, silent)
    name_ = rule.name + (f" / {t['label']}" if t["label"] else "")
    box = proc.box(proc.config.mailbox_config(rule.mailbox))
    errors, done = [], []
    for name in w.get("actions") or []:
        action = proc.actions.get(name)
        if action is None or name not in WATCH_ACTIONS:
            continue
        p = action_params(w, name)
        if kind == "back":
            p["subject"], p["message"] = w.get("back_subject") or BACK_SUBJECT, w.get("back_message") or BACK_MESSAGE
        else:
            p["subject"] = p.get("subject") or ALERT_SUBJECT
            p["message"] = p.get("message") or ALERT_MESSAGE
        subject, text = render(p["subject"], v), render(p["message"], v)
        mail = MailView(id="", sender="", sender_name="", subject=subject, body=text,
                        received=st.get("last_seen") or "", raw={})
        ctx = ActionContext(mail=mail, rule=replace(rule, params=p), graph=box.graph, config=proc.config,
                            template_vars={**v, "subject": subject, "body": text, "preview": text[:250],
                                           "sender": "", "sender_name": "", "received": v["last_seen"], "link": ""},
                            http=proc.http, watch={"event": "watch_" + kind, **v})
        try:
            result = action.run(ctx)
            done.append(name)
            log.warning("[%s] Watch of rule '%s': %s sent via %s (%s)", rule.mailbox, name_,
                        "alert" if kind == "alert" else "'back again'", name, result)
        except Exception as exc:  # noqa: BLE001 – every channel gets its chance
            errors.append(f"{name}: {exc}")
            log.error("[%s] Watch of rule '%s': %s via %s failed: %s", rule.mailbox, name_,
                      "alert" if kind == "alert" else "'back again'", name, exc)
    if errors:
        st["last_error"] = "; ".join(errors)[:500]
    else:
        st.pop("last_error", None)
    line = (f"⚠ Watch '{name_}': no mail for {v['silent_hours']} h – alert" if kind == "alert"
            else f"✓ Watch '{name_}': mail again after {v['silent_hours']} h")
    out.append(f"{line} via {', '.join(done) or '–'}" + (f" (failed: {'; '.join(errors)})" if errors else ""))
    return bool(done) or not (w.get("actions") or [])
