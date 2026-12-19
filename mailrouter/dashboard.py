"""Statistics for the dashboard (3.21): top / problem / idle rules, mails without a rule, activity per mailbox,
actions per type, rules at their rate limit, week comparison, heat map and the reminder timeline.

Everything here only reads – from the state database (state.StateStore), the rule entries and the reminders.
The functions are pure helpers called by the dashboard route of the web package; they return plain dicts / lists
that the template dashboard.html renders. Rule statistics are keyed by the rule's "id" (older rules: name), see
_key. Times in the database are UTC ISO strings; everything shown is converted to local (container) time.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone

from . import state as st

log = logging.getLogger(__name__)

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
IDLE_CHOICES = (30, 60, 90)          # "no hit for N days" – switchable on the dashboard
HEATMAP_DAYS = 28
TIMELINE_DAYS = 30
TREND_DAYS = 14
QUIET_HOURS = 48               # a mailbox without any processed mail this long is marked "quiet"


def _key(entry: dict) -> str:
    """The key rule_stats / action_log use for a rule entry: its id, or the name for entries without one."""
    return entry.get("id") or entry.get("name", "")


def _local(iso: str | None) -> datetime | None:
    """ISO string (naive = UTC) -> local datetime; None if empty or unreadable."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone()


def top_rules(entries: list[dict], stats7: dict, stats30: dict, by_day: dict, today: date,
              limit: int = 10) -> list[dict]:
    """The rules with the most hits in the last 30 days (7 days as second column), with a 14-day trend."""
    days = [(today - timedelta(days=TREND_DAYS - 1 - i)).isoformat() for i in range(TREND_DAYS)]
    rows = []
    for e in entries:
        k = _key(e)
        h30 = (stats30.get(k) or {}).get("hits", 0)
        if not h30:
            continue
        trend = [by_day.get(k, {}).get(d, 0) for d in days]
        rows.append({"e": e, "hits7": (stats7.get(k) or {}).get("hits", 0), "hits30": h30,
                     "failed30": (stats30.get(k) or {}).get("failed", 0), "trend": trend, "trend_max": max(trend)})
    rows.sort(key=lambda r: (-r["hits30"], -r["hits7"], r["e"]["name"].lower()))
    return rows[:limit]


def problem_rules(entries: list[dict], stats30: dict) -> list[dict]:
    """Rules with failed runs in the last 30 days, highest error rate first."""
    rows = []
    for e in entries:
        s = stats30.get(_key(e)) or {}
        if s.get("failed"):
            rows.append({"e": e, "failed": s["failed"], "hits": s["hits"],
                         "rate": round(100 * s["failed"] / s["hits"]) if s["hits"] else 100,
                         "last_hit": s.get("last_hit")})
    rows.sort(key=lambda r: (-r["rate"], -r["failed"], r["e"]["name"].lower()))
    return rows


def idle_rules(entries: list[dict], stats_all: dict, now: datetime | None = None) -> list[dict]:
    """Active rules without a hit for at least the smallest IDLE_CHOICES days (or never) – candidates for a clean-up
    or a sign that a sender / subject changed. "days" is None if the rule never matched (hits are kept 400 days)."""
    now = now or datetime.now().astimezone()
    rows = []
    for e in entries:
        if not e.get("active"):
            continue
        last = _local((stats_all.get(_key(e)) or {}).get("last_hit"))
        days = (now - last).days if last else None
        if days is None or days >= IDLE_CHOICES[0]:
            rows.append({"e": e, "days": days, "last": last})
    rows.sort(key=lambda r: (r["days"] is not None, -(r["days"] or 0), r["e"]["name"].lower()))
    return rows


def results(counts: dict) -> list[dict]:
    """Status counts grouped for the stacked bar: done, deleted, no rule, loop ignored, failed."""
    parts = [("done", "Moved", counts.get(st.DONE, 0) + counts.get(st.ACTION_OK, 0), "ok"),
             ("deleted", "Deleted", counts.get(st.DELETED, 0), "del"),
             ("no_match", "No rule", counts.get(st.NO_MATCH, 0), "muted"),
             ("loop", "Loop ignored", counts.get(st.LOOP, 0), "loop"),
             ("failed", "Failed", counts.get(st.FAILED_MOVED, 0) + counts.get(st.ACTION_FAILED, 0)
              + counts.get(st.ERROR, 0), "err")]
    total = sum(p[2] for p in parts)
    return [{"key": k, "label": label, "n": n, "cls": cls, "pct": (100 * n / total) if total else 0}
            for k, label, n, cls in parts]


def mailboxes(addresses: list[str], activity: dict) -> list[dict]:
    """One row per configured mailbox (also without any entry), then mailboxes only found in the history."""
    rows, seen = [], set()
    for a in addresses:
        seen.add(a.lower())
        rows.append({"mailbox": a, "configured": True, **_activity(activity.get(a.lower()))})
    for m, act in sorted(activity.items()):
        if m and m not in seen:
            rows.append({"mailbox": m, "configured": False, **_activity(act)})
    return rows


def _activity(act: dict | None) -> dict:
    """Template values of one mailbox row; age_warn = nothing processed for QUIET_HOURS."""
    act = act or {}
    last = _local(act.get("last"))
    return {"done": act.get("done", 0), "failed": act.get("failed", 0), "no_match": act.get("no_match", 0),
            "total": act.get("total", 0), "last": last,
            "age_warn": bool(last and datetime.now().astimezone() - last > timedelta(hours=QUIET_HOURS))}


def limited_rules(store, rules: list, now: float | None = None) -> list[dict]:
    """Active rules that reached a switched-on rate limit right now (the action is skipped until the window frees)."""
    now = now or time.time()
    rows = []
    for r in rules:
        for action, (max_count, minutes) in (r.limits or {}).items():
            try:
                used = store.count_actions(r.id or r.name, action, now - minutes * 60)
            except Exception as exc:  # noqa: BLE001
                log.warning("Dashboard: rate limit of %s could not be read: %s", r.name, exc)
                continue
            if used >= max_count:
                rows.append({"rule": r, "action": action, "used": used, "max": max_count, "minutes": minutes})
    return rows


def week_compare(store, today: date, now: datetime | None = None) -> dict:
    """This week (today and the 6 days before) against the 7 days before that."""
    now = now or datetime.now(timezone.utc)
    this = store.hits_between((today - timedelta(days=6)).isoformat(), today.isoformat())
    last = store.hits_between((today - timedelta(days=13)).isoformat(), (today - timedelta(days=7)).isoformat())
    iso = lambda d: d.isoformat(timespec="seconds")  # noqa: E731
    c_this = store.counts_between(iso(now - timedelta(days=7)), iso(now + timedelta(minutes=1)))
    c_last = store.counts_between(iso(now - timedelta(days=14)), iso(now - timedelta(days=7)))
    failed = lambda c: c.get(st.FAILED_MOVED, 0) + c.get(st.ACTION_FAILED, 0) + c.get(st.ERROR, 0)  # noqa: E731
    act_this = sum(store.action_counts(now.timestamp() - 7 * 86400).values())
    return {
        "hits": _cmp(this[0], last[0]),
        "failed": _cmp(failed(c_this), failed(c_last), up_is_bad=True),
        "no_match": _cmp(c_this.get(st.NO_MATCH, 0), c_last.get(st.NO_MATCH, 0), up_is_bad=True),
        "actions": act_this,
    }


def _cmp(now_n: int, before: int, up_is_bad: bool = False) -> dict:
    """One comparison tile: difference, percentage (None if there was nothing before), arrow and colour class."""
    diff = now_n - before
    pct = round(100 * diff / before) if before else None
    good = diff == 0 or ((diff < 0) if up_is_bad else (diff > 0))
    return {"now": now_n, "before": before, "diff": diff, "pct": pct,
            "arrow": "→" if diff == 0 else ("↑" if diff > 0 else "↓"), "cls": "" if diff == 0 else
            ("ok-text" if good else "err-text")}


def heatmap(times: list[str]) -> dict:
    """Mails per weekday and hour (local time) – rows Mon..Sun, 24 columns."""
    grid = [[0] * 24 for _ in range(7)]
    for iso in times:
        dt = _local(iso)
        if dt:
            grid[dt.weekday()][dt.hour] += 1
    peak = max((max(row) for row in grid), default=0)
    return {"rows": [{"day": WEEKDAYS[i], "cells": grid[i], "sum": sum(grid[i])} for i in range(7)],
            "max": peak, "total": sum(sum(r) for r in grid), "days": HEATMAP_DAYS}


def reminder_timeline(entries: list[dict], today: date, days_left, escalated, days: int = TIMELINE_DAYS) -> dict:
    """Active reminders that are overdue or due within `days` days: one slot per day (index 0 = today) plus the
    overdue ones in front."""
    slots = [{"date": today + timedelta(days=i), "items": []} for i in range(days + 1)]
    overdue = []
    for e in entries:
        if not e.get("active"):
            continue
        left = days_left(e, today)
        if left is None or left > days:
            continue
        item = {"e": e, "left": left, "escalated": escalated(e, today)}
        (overdue if left < 0 else slots[left]["items"]).append(item)
    peak = max([len(s["items"]) for s in slots] + [len(overdue)])
    return {"slots": slots, "overdue": sorted(overdue, key=lambda i: i["left"]), "max": peak,
            "count": len(overdue) + sum(len(s["items"]) for s in slots), "days": days}


def run_summary(runs: list[dict], now: float | None = None) -> dict:
    """Runs of the last 24 hours (one bucket per hour: count, longest run, Graph throttling) and of 7 days.
    runs = StateStore.runs_since(now - 7 days); dry runs are left out of the durations."""
    now = now or time.time()
    day = [r for r in runs if r["ts"] >= now - 86400 and not r["dry_run"]]
    hour0 = datetime.fromtimestamp(now).astimezone().replace(minute=0, second=0, microsecond=0)
    buckets = [{"start": hour0 - timedelta(hours=23 - i), "runs": 0, "max": 0.0, "throttled": 0, "errors": 0}
               for i in range(24)]
    first = buckets[0]["start"].timestamp()
    for r in day:
        i = int((r["ts"] - first) // 3600)
        if 0 <= i < 24:
            b = buckets[i]
            b["runs"] += 1
            b["max"] = max(b["max"], r["duration"])
            b["throttled"] += r["throttled"]
            b["errors"] += r["error"]
    durations = [r["duration"] for r in day]
    peak = max((b["max"] for b in buckets), default=0.0)
    return {"buckets": buckets, "peak": peak, "runs": len(day),
            "avg": (sum(durations) / len(durations)) if durations else 0.0, "max": max(durations, default=0.0),
            "throttled": sum(r["throttled"] for r in day), "errors": sum(r["error"] for r in day),
            "throttled_7d": sum(r["throttled"] for r in runs), "runs_7d": len(runs)}


def rule_backups(rules_file) -> dict:
    """The automatic copies of the rules file (backups/<name>-*.json, one per change, the last 20 kept)."""
    try:
        files = sorted(rules_file.parent.joinpath("backups").glob(f"{rules_file.stem}-*.json"))
    except Exception:  # noqa: BLE001
        files = []
    last = datetime.fromtimestamp(files[-1].stat().st_mtime).astimezone() if files else None
    return {"count": len(files), "last": last}
