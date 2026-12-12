"""Dashboard statistics (3.21)."""
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import dashboard as dash  # noqa: E402
from mailrouter import state as st  # noqa: E402


def test_heatmap_local_weekday_and_hour():
    t = datetime(2026, 12, 7, 9, 30).astimezone()          # a Monday, 09:30 local time
    h = dash.heatmap([t.astimezone(timezone.utc).isoformat(), t.isoformat(), "garbage", None])
    assert h["total"] == 2 and h["max"] == 2
    assert h["rows"][0]["day"] == "Mon" and h["rows"][0]["cells"][9] == 2 and h["rows"][0]["sum"] == 2


def test_reminder_timeline():
    today = date(2026, 12, 12)
    entries = [{"id": "a", "name": "late", "active": True, "left": -3},
               {"id": "b", "name": "today", "active": True, "left": 0},
               {"id": "c", "name": "in 5", "active": True, "left": 5},
               {"id": "d", "name": "in 5 esc", "active": True, "left": 5, "esc": True},
               {"id": "e", "name": "far", "active": True, "left": 40},
               {"id": "f", "name": "off", "active": False, "left": 1},
               {"id": "g", "name": "no date", "active": True, "left": None}]
    tl = dash.reminder_timeline(entries, today, lambda e, d: e["left"], lambda e, d: e.get("esc", False))
    assert [i["e"]["name"] for i in tl["overdue"]] == ["late"]
    assert [i["e"]["name"] for i in tl["slots"][0]["items"]] == ["today"]
    assert len(tl["slots"][5]["items"]) == 2 and tl["slots"][5]["items"][1]["escalated"]
    assert tl["count"] == 4 and tl["max"] == 2 and len(tl["slots"]) == 31


def test_week_compare_and_limits(tmp_path):
    s = st.StateStore(tmp_path / "s.sqlite")
    today = datetime.now().astimezone().date()
    for _ in range(3):
        s.record_hit("r1")
    s.record_hit("r1", failed=True, when=datetime.now(timezone.utc) - timedelta(days=9))
    s.record_action("r1", "teams")
    s.record_action("r1", "teams")
    s.set("m1", st.NO_MATCH, mailbox="a@x.de", sender="x@y.de")
    w = dash.week_compare(s, today)
    assert w["hits"]["now"] == 3 and w["hits"]["before"] == 1 and w["hits"]["arrow"] == "↑"
    assert w["hits"]["cls"] == "ok-text" and w["hits"]["pct"] == 200
    assert w["no_match"]["now"] == 1 and w["no_match"]["cls"] == "err-text" and w["no_match"]["pct"] is None
    assert w["actions"] == 2
    rule = SimpleNamespace(id="r1", name="R", limits={"teams": (2, 60), "webhook": (5, 60)})
    assert [(r["action"], r["used"]) for r in dash.limited_rules(s, [rule], time.time())] == [("teams", 2)]


def test_rule_lists():
    today = datetime.now().astimezone().date()
    now = datetime.now().astimezone()
    entries = [{"id": "a", "name": "A", "active": True}, {"id": "b", "name": "B", "active": True},
               {"id": "c", "name": "C", "active": False}, {"id": "d", "name": "D", "active": True}]
    s30 = {"a": {"hits": 10, "failed": 1, "last_hit": now.isoformat()},
           "b": {"hits": 0, "failed": 0, "last_hit": (now - timedelta(days=70)).isoformat()},
           "c": {"hits": 4, "failed": 4, "last_hit": now.isoformat()}}
    top = dash.top_rules(entries, {"a": {"hits": 2}}, s30, {"a": {today.isoformat(): 2}}, today)
    assert [r["e"]["name"] for r in top] == ["A", "C"] and top[0]["trend"][-1] == 2 and top[0]["hits7"] == 2
    assert [(r["e"]["name"], r["rate"]) for r in dash.problem_rules(entries, s30)] == [("C", 100), ("A", 10)]
    idle = dash.idle_rules(entries, s30, now)
    assert [(r["e"]["name"], r["days"]) for r in idle] == [("D", None), ("B", 70)]   # C is switched off


def test_results_and_mailboxes():
    parts = dash.results({st.DONE: 3, st.DELETED: 1, st.FAILED_MOVED: 1, st.ERROR: 1, st.NO_MATCH: 4})
    assert {p["key"]: p["n"] for p in parts} == {"done": 3, "deleted": 1, "no_match": 4, "loop": 0, "failed": 2}
    assert round(sum(p["pct"] for p in parts)) == 100
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    rows = dash.mailboxes(["A@x.de", "b@x.de"], {"a@x.de": {"done": 2, "last": old}, "gone@x.de": {"total": 1}})
    assert [(r["mailbox"], r["configured"], r["age_warn"]) for r in rows] == [
        ("A@x.de", True, True), ("b@x.de", True, False), ("gone@x.de", False, False)]
