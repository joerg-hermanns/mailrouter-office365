"""4.11: the watch – alert when a rule has seen no mail for too long."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import monitoring as mon  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter import watch as wt  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import build_ruleset, new_entry, normalize_entry, save_entries  # noqa: E402
from test_mailrouter import FakeGraph, FakeHttp, mail, make_config  # noqa: E402

T0 = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)          # received time of mail() is 2026-11-28T10:00:00Z


def backup_rule(**watch):
    w = {"enabled": True, "hours": 24, "actions": ["send_mail", "teams"],
         "params": {"send_mail": {"recipients": ["it@x.de"], "subject": "Backup missing: {rule}",
                                  "message": "since {last_seen}, {silent_hours} h"},
                    "teams": {"teams_webhook": "IT"}},
         "back": True, **watch}
    return new_entry(id="bk", name="Backup OK", priority=10, mailbox="box@x.de", keywords=["[Success]"],
                     actions=["delete"], watch=w)


def setup(tmp_path, entry, messages):
    p = tmp_path / "rules.json"
    save_entries(p, [normalize_entry(entry)])
    cfg = make_config(tmp_path, p)
    graph, http = FakeGraph(messages), FakeHttp(200)
    store = st.StateStore(cfg.state_db)
    return Processor(cfg, graph, store, http=http), graph, http, store


def arm(store, at="2026-11-28T10:00:00Z"):
    """run_once() armed the watch now (the real clock) – move it to the mail's time for the test clock."""
    store.set_meta("watch:bk", json.dumps({**wt.load_state(store, "bk"), "armed_at": at}))


def check(proc, at, skip=()):
    return wt.check(proc, proc.reload_rules(), set(skip), now=at)


def test_normalize_and_validate():
    w = wt.normalize_watch({"enabled": "yes", "hours": "26", "repeat_hours": "", "days": "mon;tue",
                            "actions": ["send_mail", "forward"], "params": {"send_mail": {"recipients": "a@x.de"}}})
    assert w["enabled"] and w["hours"] == 26 and w["repeat_hours"] == 0 and w["days"] == ["mon", "tue"]
    assert w["params"]["send_mail"]["recipients"] == ["a@x.de"]
    problems = wt.watch_problems(w, get_actions())
    assert any("'forward' cannot be used" in p for p in problems)
    assert any("send_mail: 'Subject' is empty" in p for p in problems)
    assert wt.watch_problems(wt.normalize_watch({"enabled": True, "hours": 0, "actions": []}), get_actions()) == [
        "watch: 'alert after' must be 1 – 8760 hours", "watch: choose at least one alert action"]
    assert wt.watch_problems(wt.new_watch(), get_actions()) == []                    # switched off: no checks
    rs = build_ruleset([normalize_entry(backup_rule())], get_actions())
    assert not rs.errors and rs.rules[0].watch["hours"] == 24
    assert build_ruleset([normalize_entry(backup_rule(enabled=False))], get_actions()).rules[0].watch is None


def test_waiting_until_the_first_mail(tmp_path):
    proc, graph, http, store = setup(tmp_path, backup_rule(), [])
    proc.run_once()
    assert wt.load_state(store, "bk") is None
    assert check(proc, T0 + timedelta(days=10)) == [] and graph.sent == []          # never armed: no alarm


def test_alert_repeat_and_back_again(tmp_path):
    proc, graph, http, store = setup(tmp_path, backup_rule(repeat_hours=12),
                                     [mail(subject="Backup [Success]", body="ok")])
    proc.run_once()
    state = wt.load_state(store, "bk")
    assert state["last_seen"] == "2026-11-28T10:00:00Z" and graph.folder["m1"] == "deleteditems"
    arm(store)

    assert check(proc, T0 + timedelta(hours=23)) == []                             # not yet
    out = check(proc, T0 + timedelta(hours=25))
    assert len(out) == 1 and "alert via send_mail, teams" in out[0]
    assert graph.sent == [(["it@x.de"], "Backup missing: Backup OK", graph.sent[0][2])]
    assert "25 h" in graph.sent[0][2]
    card = http.calls[0][1]
    assert "No mail for 25 h: Backup OK" in json.dumps(card)                       # Teams: default title
    assert check(proc, T0 + timedelta(hours=30)) == []                             # repeat only after 12 h
    assert len(check(proc, T0 + timedelta(hours=37))) == 1 and len(graph.sent) == 2
    assert wt.load_state(store, "bk")["alerts"] == 2

    # the next backup mail arrives: "back again", the alarm ends
    later = mail(subject="Backup [Success]", body="ok", id_="m2")
    later["receivedDateTime"] = "2026-11-30T02:00:00Z"
    graph.messages["m2"], graph.folder["m2"] = later, "inbox"
    proc.run_once()
    s = wt.load_state(store, "bk")
    assert "alert_first" not in s and s["last_seen"] == "2026-11-30T02:00:00Z"
    assert graph.sent[-1][1] == "Mail arrived again: Backup OK" and "40 hours" in graph.sent[-1][2]


def test_mailrouter_problems_win(tmp_path):
    proc, graph, http, store = setup(tmp_path, backup_rule(), [mail(subject="[Success]")])
    proc.run_once()
    arm(store)
    assert check(proc, T0 + timedelta(hours=30), skip={"box@x.de"}) == []          # mailbox not read / backlog
    store.set_meta("restart_floor", "2026-11-29T08:00:00Z")                         # downtime: not seen before
    assert check(proc, T0 + timedelta(hours=30)) == []
    assert len(check(proc, T0 + timedelta(hours=47))) == 1


def test_schedule_window_and_switching_off(tmp_path):
    # alerts only Mon–Fri 08:00–17:00 local time; 2026-11-29 is a Sunday
    entry = backup_rule(days=["mon", "tue", "wed", "thu", "fri"], time_from="08:00", time_to="17:00")
    proc, graph, http, store = setup(tmp_path, entry, [mail(subject="[Success]")])
    proc.run_once()
    arm(store)
    sunday = datetime(2026, 11, 29, 12, 0).astimezone()
    monday = datetime(2026, 11, 30, 8, 5).astimezone()
    assert check(proc, sunday) == []
    assert len(check(proc, monday)) == 1

    entry["watch"]["enabled"] = False                                               # switched off: state removed
    save_entries(proc.config.rules_file, [normalize_entry(entry)])
    check(proc, monday)
    assert wt.load_state(store, "bk") is None


def test_failed_alert_is_retried(tmp_path):
    proc, graph, http, store = setup(tmp_path, backup_rule(actions=["send_mail"]), [mail(subject="[Success]")])
    proc.run_once()
    arm(store)
    graph.fail_send = True
    out = check(proc, T0 + timedelta(hours=30))
    assert "failed" in out[0] and "ErrorSendAsDenied" in wt.load_state(store, "bk")["last_error"]
    assert check(proc, T0 + timedelta(hours=30, minutes=5)) == []
    graph.fail_send = False
    assert len(check(proc, T0 + timedelta(hours=30, minutes=16))) == 1 and len(graph.sent) == 1
    assert "last_error" not in wt.load_state(store, "bk")


def test_monitoring_channels_do_not_touch_health(tmp_path):
    proc, graph, http, store = setup(tmp_path, backup_rule(hours=1), [mail(subject="[Success]")])
    proc.run_once()
    arm(store)
    m = mon.collect(proc.config, store, None, use_cache=False)
    assert m.watch_alarms == 1                                     # 2026-11-28 is long ago
    assert m.last_mail_age >= 0
    names = {c["channel"]: c for c in mon.channels(m)}
    assert names["Watch alarms"] == {"channel": "Watch alarms", "value": 1, "unit": "Count"}
    assert "limitmode" not in names["Time since last mail"]
    assert not any("watch" in t.lower() for t in m.problems + m.warnings)


def customer_rule(**watch):
    """4.12: one detailed rule, one sub-rule per customer system – each watched on its own."""
    from mailrouter.rules import new_cond, new_group
    tree = new_group("or", [
        new_cond(senders=["backup@acme.example"], keywords=["[Success]"], label="ACME Fileserver"),
        new_cond(senders=["backup@muster.example"], keywords=["[Success]"], label="Muster NAS", watch_hours=170),
        new_cond(senders=["backup@other.example"], keywords=["[Success]"])])           # no label: not watched
    e = backup_rule(**watch)
    e.update(mode="detailed", condition=tree, keywords=[],
             watch={**e["watch"], "params": {**e["watch"]["params"],
                                             "send_mail": {"recipients": ["it@x.de"], "subject": "Missing: {match_label}"}}})
    return e


def test_sub_rules_are_watched_one_by_one(tmp_path):
    def m(id_, sender, when):
        x = mail(sender=sender, subject="Backup [Success]", id_=id_)
        x["receivedDateTime"] = when
        return x
    proc, graph, http, store = setup(tmp_path, customer_rule(), [
        m("a1", "backup@acme.example", "2026-11-28T10:00:00Z"),
        m("m1", "backup@muster.example", "2026-11-28T10:00:00Z"),
        m("o1", "backup@other.example", "2026-11-28T10:00:00Z")])
    proc.run_once()
    states = wt.load_states(store)
    assert set(states) == {"bk#acme fileserver", "bk#muster nas"}                  # the unlabelled one is not watched
    for k, s in states.items():
        store.set_meta("watch:" + k, json.dumps({**s, "armed_at": "2026-11-28T10:00:00Z"}))
    out = check(proc, T0 + timedelta(hours=30))
    assert len(out) == 1 and "Backup OK / ACME Fileserver" in out[0]             # Muster has 170 h of its own
    assert graph.sent[0][1] == "Missing: ACME Fileserver"
    assert "No mail for 30 h: Backup OK – ACME Fileserver" in json.dumps(http.calls[0][1], ensure_ascii=False)
    assert check(proc, T0 + timedelta(hours=171))[0].startswith("⚠ Watch 'Backup OK / Muster NAS'")

    ov = wt.overview(read_rules(proc), store, now=T0 + timedelta(hours=171))["bk"]
    assert ov["status"] == "alarm" and ov["text"].startswith("no mail: ACME Fileserver (7 d 3 h), Muster NAS")
    m_ = mon.collect(proc.config, store, None, use_cache=False)
    assert m_.watch_alarms == 2

    # ACME sends again: "back again" only for ACME
    graph.messages["a2"] = m("a2", "backup@acme.example", "2026-12-05T10:00:00Z")
    graph.folder["a2"] = "inbox"
    proc.run_once()
    assert graph.sent[-1][1] == "Mail arrived again: Backup OK – ACME Fileserver"
    assert "alert_first" in wt.load_state(store, "bk#muster nas")


def test_same_label_counts_together():
    """4.13: one customer with two sender addresses – two sub-rules, one label, one watch."""
    from mailrouter.rules import new_cond, new_group
    e = customer_rule()
    e["condition"] = new_group("or", [new_cond(senders=["a@x"], label="ACME"),
                                      new_cond(senders=["b@x"], label="acme"),
                                      new_cond(senders=["c@x"], label="Other", watch_hours="x")])
    assert [t["key"] for t in wt.entry_targets(normalize_entry(e))] == ["bk#acme", "bk#other"]
    errs = " ".join(build_ruleset([normalize_entry(e)], get_actions()).errors)
    assert "sub-rule 3: own hours" in errs and "same label" not in errs
    e["condition"]["items"][1]["watch_hours"] = 48
    errs = " ".join(build_ruleset([normalize_entry(e)], get_actions()).errors)
    assert "sub-rules 1 and 2 have the same label 'acme' but different own hours" in errs


def test_match_label_in_actions_and_history(tmp_path):
    """4.13: {match_label} names the labelled sub-rules that matched – in every action, and in the history."""
    from mailrouter.rules import new_cond, new_group
    e = new_entry(id="r", name="Backups", priority=1, mailbox="box@x.de", mode="detailed", target_folder="Done",
                  actions=["send_mail", "webhook"], send_mail_recipients=["it@x.de"],
                  send_mail_subject="OK[[: {match_label}]]", send_mail_message="{subject}",
                  webhook_url="https://example.invalid/h",
                  condition=new_group("and", [new_cond(senders=["*@acme.example"], label="ACME"),
                                              new_cond(keywords=["[Success]"], label="Success"),
                                              new_cond(keywords=["nothing-like-this"]), ]))
    e["condition"]["items"][2] = new_group("or", [new_cond(keywords=["Backup"]), new_cond(keywords=["xyz"], label="XYZ")])
    proc, graph, http, store = setup(tmp_path, e, [mail(sender="nas@acme.example", subject="Backup [Success]", id_="m1"),
                                                   mail(sender="nas@acme.example", subject="Backup", id_="m2")])
    proc.run_once()
    assert graph.sent[0][1] == "OK: ACME, Success"                                 # XYZ did not match
    assert http.calls[0][1]["match_label"] == "ACME, Success"
    assert store.get("m1")["match_label"] == "ACME, Success"
    assert store.search(text="acme, succ")[1] == 1                                  # the history search finds labels


def test_old_watch_label_is_taken_over():
    from mailrouter.rules import normalize_condition
    c = normalize_condition({"type": "group", "op": "or", "items": [{"type": "cond", "senders": ["a@x"],
                                                                      "watch_label": "Old"}]})
    assert c["items"][0]["label"] == "Old" and "watch_label" not in c["items"][0]


def read_rules(proc):
    from mailrouter.rules import read_entries
    return read_entries(proc.config.rules_file)


def test_monitoring_with_a_running_service(tmp_path):
    """4.12.1: the new channel must not overwrite the last run (PRTG answered HTTP 500 while the service ran)."""
    from mailrouter.worker import RunRecord, WorkerStatus
    proc, graph, http, store = setup(tmp_path, backup_rule(), [mail(subject="[Success]")])
    stats = proc.run_once()
    now = datetime.now(timezone.utc)
    status = WorkerStatus(running=True, last=RunRecord(started=now, finished=now, stats=stats))
    m = mon.collect(proc.config, store, status, use_cache=False)
    assert m.service_running == 1 and m.last_run_age >= 0 and m.last_mail_age >= 0
    assert not any("last run failed" in p for p in m.problems)
    assert mon.prtg_json(m)["prtg"]["text"] == str(m.health)
