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


# ------------------------------------------------------------------ 3.22: runs, system checks
from mailrouter import system_checks as sc  # noqa: E402
from mailrouter.graph import GraphClient, GraphError  # noqa: E402


def test_run_summary(tmp_path):
    s = st.StateStore(tmp_path / "s.sqlite")
    now = (time.time() // 3600) * 3600 + 1800         # middle of an hour: both runs in the last bucket
    s.record_run(now - 2, 2.5, checked=3, throttled=2)
    s.record_run(now - 1, 0.5, error=True)
    s.record_run(now - 30, 99.0, dry_run=True)                  # dry runs: not in the durations
    s.record_run(now - 3 * 86400, 1.0, throttled=1)
    s.record_run(now - 40 * 86400, 1.0)
    assert s.purge_run_log(now) == 1
    r = dash.run_summary(s.runs_since(now - 7 * 86400), now)
    assert r["runs"] == 2 and r["max"] == 2.5 and r["avg"] == 1.5 and r["throttled"] == 2 and r["errors"] == 1
    assert r["throttled_7d"] == 3 and r["runs_7d"] == 4
    assert r["buckets"][-1]["runs"] == 2 and r["buckets"][-1]["throttled"] == 2 and r["peak"] == 2.5


def test_parse_version_and_update_state():
    assert sc.parse_version("v3.21.0") == (3, 21, 0) and sc.parse_version("x") == ()
    assert sc.update_state({"update": {"latest": "3.22.1"}}, "3.22.0")["newer"]
    assert not sc.update_state({"update": {"latest": "3.9.9"}}, "3.22.0")["newer"]
    assert not sc.update_state({}, "3.22.0")["newer"]


def test_check_update():
    class Resp:
        def __init__(self, code, data):
            self.status_code, self._d = code, data

        def json(self):
            return self._d
    seen = {}

    class Http:
        def __init__(self, resp):
            self.resp = resp

        def get(self, url, timeout, headers):
            seen.update(url=url, headers=headers)
            if isinstance(self.resp, Exception):
                raise self.resp
            return self.resp
    assert sc.check_update(Http(Resp(200, {"tag_name": "v3.30.0", "html_url": "https://x/r"}))) == {
        "latest": "3.30.0", "url": "https://x/r", "name": ""}
    assert seen["url"] == sc.LATEST_API and seen["headers"]["User-Agent"] == "MailRouter"
    assert "HTTP 403" in sc.check_update(Http(Resp(403, {})))["error"]
    assert "not reachable" in sc.check_update(Http(OSError("down")))["error"]


def test_secret_expiry_from_graph():
    g = GraphClient.__new__(GraphClient)
    calls = []
    g.request = lambda method, url, params=None, **k: calls.append((url, params)) or {"value": [{
        "displayName": "MailRouter", "passwordCredentials": [
            {"hint": "abc", "endDateTime": "2027-05-01T10:00:00Z", "displayName": "current"},
            {"hint": "zzz", "endDateTime": "2026-01-01T10:00:00Z", "displayName": "old"}]}]}
    r = g.secret_expiry("cid", "abcdef")
    assert r == {"expires": "2027-05-01T10:00:00Z", "name": "current", "matched": True, "app": "MailRouter"}
    assert calls[0][1]["$filter"] == "appId eq 'cid'"
    assert g.secret_expiry("cid", "nomatch")["name"] == "old"            # no hint matches: the one expiring first

    def forbidden(*a, **k):
        raise GraphError("403 Authorization_RequestDenied", 403)
    g.secret_expiry = forbidden
    assert sc.check_secret(g, "cid", "x")["forbidden"]


def test_secret_state_levels():
    today = date(2026, 12, 12)
    assert sc.secret_state({}, {}, today)["level"] == "unknown"
    st_ = sc.secret_state({}, {"secret_expires": "2027-01-01", "secret_warn_days": 30}, today)
    assert (st_["level"], st_["days_left"], st_["source"]) == ("warn", 20, "settings")
    assert sc.secret_state({}, {"secret_expires": "2026-12-01"}, today)["level"] == "err"
    graph = sc.secret_state({"secret": {"expires": "2028-01-01T00:00:00Z", "name": "n"}},
                            {"secret_expires": "2026-12-01"}, today)
    assert graph["level"] == "ok" and graph["source"] == "Entra ID"     # Entra ID wins over the entered date


def test_system_checks_run_and_due(tmp_path):
    s = st.StateStore(tmp_path / "s.sqlite")
    assert sc.due(s)
    cfg = SimpleNamespace(client_id="cid", client_secret="abc")
    graph = SimpleNamespace(secret_expiry=lambda cid, sec: {"expires": "2027-01-01T00:00:00Z", "name": "", "matched": True})

    class Http:
        def get(self, *a, **k):
            return SimpleNamespace(status_code=200, json=lambda: {"tag_name": "9.0.0"})
    r = sc.run(s, graph, cfg, {"update_check": True}, http=Http())
    assert r["secret"]["expires"] and r["update"]["latest"] == "9.0.0" and not sc.due(s)
    assert sc.load(s)["update"]["latest"] == "9.0.0"
    assert "update" not in sc.run(s, graph, cfg, {"update_check": False}, http=Http())
