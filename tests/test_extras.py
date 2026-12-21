"""2.20: attachment / time conditions, categories / flag / importance, rule statistics and history, simulation,
reminder escalation / history / calendar / import, dashboard tile, backup / restore, PRTG monitoring."""
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import monitoring as mon  # noqa: E402
from mailrouter import recipients as rc  # noqa: E402
from mailrouter import reminder_templates as rt  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter import rule_history as rh  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.processor import Processor, describe_changes  # noqa: E402
from mailrouter.rules import (MailView, build_ruleset, describe_time, new_cond, new_entry, new_group,  # noqa: E402
                              normalize_entry, read_entries, save_entries, time_matches)
from mailrouter.web import create_app  # noqa: E402
from mailrouter.web.extras import build_ics, parse_date  # noqa: E402


def view(subject="Hello", has_att=False, names=None, received="2026-11-30T10:00:00Z"):
    raw = {"hasAttachments": has_att}
    if names is not None:
        raw["_attachment_names"] = names
    return MailView(id="m", sender="a@b.de", sender_name="", subject=subject, body="", received=received, raw=raw)


def rules(*entries):
    return build_ruleset([normalize_entry(e) for e in entries], get_actions(), known_mailboxes=["box@x.de"])


BASE = dict(mailbox="box@x.de", actions=["move"], target_folder="Done", senders=["*"])


# ------------------------------------------------------------------ conditions
def test_attachment_conditions_simple_and_detailed():
    pdf = rules(new_entry(name="P", attachment_names=["*.pdf"], **BASE))
    assert pdf.errors == []
    assert pdf.first_match(view(has_att=True, names=["Rechnung.PDF"]), "box@x.de")
    assert not pdf.first_match(view(has_att=True, names=["bild.png"]), "box@x.de")
    assert not pdf.first_match(view(has_att=False), "box@x.de")
    none = rules(new_entry(name="N", attachment="no", **BASE))
    assert none.first_match(view(), "box@x.de") and not none.first_match(view(has_att=True, names=["a"]), "box@x.de")
    # the names are loaded lazily – only when a pattern has to be checked
    calls = []
    m = view(has_att=True)
    m.raw.pop("_attachment_names", None)
    m.attachments_loader = lambda: calls.append(1) or ["INV-42.pdf"]
    assert rules(new_entry(name="Y", attachment="yes", **BASE)).first_match(m, "box@x.de") and calls == []
    assert rules(new_entry(name="R", attachment_names=["re:^inv-\\d+"], **BASE)).first_match(m, "box@x.de")
    assert calls == [1]
    # detailed: per sub-rule
    tree = new_group("and", [new_cond(senders=["*"]), new_cond(attachment_names=["*.xlsx"])])
    det = rules(new_entry(name="D", mode="detailed", condition=json.dumps(tree), **BASE))
    assert det.errors == [] and det.first_match(view(has_att=True, names=["a.xlsx"]), "box@x.de")
    assert not det.first_match(view(has_att=True, names=["a.pdf"]), "box@x.de")
    bad = rules(new_entry(name="B", attachment="no", attachment_names=["*.pdf"], **BASE))
    assert "contradict" in bad.errors[0]


def test_time_conditions():
    mon_10 = datetime(2026, 11, 30, 10, 0).astimezone()          # a Monday
    assert time_matches(["mon", "tue"], "", "", mon_10) and not time_matches(["sat"], "", "", mon_10)
    assert time_matches([], "08:00", "17:00", mon_10) and not time_matches([], "18:00", "24:00", mon_10)
    assert time_matches([], "18:00", "07:00", datetime(2026, 11, 30, 23, 0).astimezone())       # over midnight
    assert time_matches([], "18:00", "07:00", datetime(2026, 11, 30, 6, 59).astimezone())
    assert not time_matches([], "18:00", "07:00", mon_10)
    assert describe_time(["mon", "tue", "wed", "thu", "fri"], "18:00", "07:00") == "Mon–Fri 18:00–07:00"
    assert describe_time(["sat", "sun"], "", "") == "Sat, Sun"
    rs = rules(new_entry(name="T", days=["sat", "sun"], **BASE))
    local = lambda d: d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert rs.first_match(view(received=local(datetime(2026, 11, 29, 12, 0).astimezone())), "box@x.de")   # Sunday
    assert not rs.first_match(view(received=local(datetime(2026, 11, 30, 12, 0).astimezone())), "box@x.de")
    errs = rules(new_entry(name="X", time_from="25:00", days=["xyz"], **BASE)).errors[0]
    assert "not a time" in errs and "unknown weekday" in errs


# --------------------------------------------------------- marking the mail
def test_categories_flag_importance_are_set_before_moving():
    e = normalize_entry(new_entry(name="M", mark_read=True, categories="Invoice; Supplier", flag="due", flag_days=3,
                                  importance="high", **BASE))
    rule = rules(e).rules[0]
    mail = view()
    mail.raw["categories"] = ["Existing", "Invoice"]
    ch = Processor.mark_changes(mail, rule, today=date(2026, 11, 30))
    assert ch["isRead"] is True and ch["importance"] == "high"
    assert ch["categories"] == ["Existing", "Invoice", "Supplier"]                     # existing kept, no duplicates
    assert ch["flag"]["dueDateTime"]["dateTime"] == "2026-12-03T12:00:00"
    assert describe_changes(ch) == "marked as read; categories Existing, Invoice, Supplier; importance high; " \
                                   "flagged, due 2026-12-03"
    deleting = rules(new_entry(name="D", mailbox="box@x.de", actions=["delete"], senders=["*"], categories="X")).rules[0]
    assert Processor.mark_changes(mail, deleting) == {}
    assert "must be 0" in rules(new_entry(name="F", flag="due", flag_days=999, **BASE)).errors[0]


# -------------------------------------------------------------- statistics
def test_rule_stats(tmp_path):
    s = st.StateStore(tmp_path / "s.sqlite")
    now = datetime.now(timezone.utc)
    s.record_hit("r1", when=now)
    s.record_hit("r1", failed=True, when=now)
    s.record_hit("r1", when=now - timedelta(days=40))
    s.record_hit("r2", when=now - timedelta(days=40))
    stats = s.rule_stats(30)
    assert stats["r1"]["hits"] == 2 and stats["r1"]["failed"] == 1 and stats["r1"]["total"] == 3
    assert stats["r2"]["hits"] == 0 and stats["r2"]["total"] == 1
    assert sum(s.rule_hits_per_day(14).values()) == 2


# ---------------------------------------------------------------- web app
@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [box@x.de]\n", encoding="utf-8")
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "it@x.de", "name": "IT Team", "visibility": "all"},
                                       {"id": "r2", "email": "boss@x.de", "name": "Boss", "visibility": "all"}])
    mon.clear_cache()
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    return a


def login(app):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token}).status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def rule_form(c, **kw):
    return {"_csrf": c.csrf, "name": "Invoices", "priority": "1", "active": "on", "mode": "simple", "senders": "*",
            "keywords": "", "search_in": "subject+body", "keyword_logic": "ANY", "inbox_tab": "any",
            "actions": ["move"], "target_folder": "Done", "mailbox": "box@x.de", **kw}


def test_rule_form_new_fields_list_stats_and_history_restore(app, tmp_path):
    c = login(app)
    r = c.post("/rules/new", data=rule_form(c, attachment_names="*.pdf", days=["mon", "fri"], time_from="08:00",
                                            time_to="17:00", categories="Invoice", flag="due", flag_days="2",
                                            importance="high", mark_read="on"))
    assert r.status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert (e["attachment_names"], e["days"], e["time_from"], e["categories"], e["flag"], e["flag_days"]) == \
        (["*.pdf"], ["mon", "fri"], "08:00", ["Invoice"], "due", 2)
    st.StateStore(tmp_path / "mailrouter_state.sqlite").record_hit(e["id"])
    page = c.get("/rules").get_data(as_text=True)
    assert "🕒 Mon, Fri 08:00–17:00" not in page and "🏷 Invoice" in page     # 4.16: no condition in the list
    assert "🚩 due in 2 d" in page and 'data-tags=""' in page and "<strong>1</strong>" in page     # 1 hit
    # change, then delete -> history; restore the deleted rule
    c.post(f"/rules/{e['id']}", data=rule_form(c, name="Invoices 2"))
    c.post(f"/rules/{e['id']}/delete", data={"_csrf": c.csrf})
    hist = rh.load(tmp_path / rh.FILE_NAME)
    assert [h["action"] for h in hist] == ["deleted", "changed", "created"]
    assert "name" in hist[1]["changed"] and hist[1]["user"] == "admin"
    assert "Invoices 2" in c.get("/rules/history").get_data(as_text=True)
    assert c.post(f"/rules/history/{hist[0]['hid']}/restore", data={"_csrf": c.csrf}).status_code == 302
    back = read_entries(tmp_path / "rules.json")
    assert [x["name"] for x in back] == ["Invoices 2"] and back[0]["id"] == e["id"]
    assert rh.load(tmp_path / rh.FILE_NAME)[0]["action"] == "created"
    edit = c.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'id="history"' in edit and "↺ Restore" in edit
    # simulation page works without the background service (shows a message)
    assert "not running" in c.get("/rules/simulate?run=1&mailbox=box@x.de").get_data(as_text=True)


class SimGraph:
    def __init__(self):
        self.msgs = {"1": {"id": "1", "subject": "Invoice 7", "from": {"emailAddress": {"address": "a@sup.de"}},
                           "body": {"content": "text"}, "receivedDateTime": "2026-11-30T09:00:00Z",
                           "hasAttachments": True},
                     "2": {"id": "2", "subject": "Hello", "from": {"emailAddress": {"address": "b@x.de"}},
                           "body": {"content": ""}, "receivedDateTime": "2026-11-30T09:01:00Z"}}
        self.changed = []

    def resolve_folder(self, path, create=False):
        return path

    def list_recent(self, folder, top=50):
        return list(self.msgs.values())[:top]

    def get_message(self, mid):
        return dict(self.msgs[mid])

    def list_attachment_names(self, mid):
        return ["inv.pdf"]

    def update_message(self, mid, ch):
        self.changed.append(mid)


def test_simulation_changes_nothing(tmp_path):
    from mailrouter.config import Config
    rules_file = tmp_path / "rules.json"
    save_entries(rules_file, [normalize_entry(new_entry(name="PDF", attachment_names=["*.pdf"], categories="X",
                                                        **BASE))])
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de", rules_file=rules_file,
                 state_db=tmp_path / "s.sqlite", log_file=None)
    g = SimGraph()
    store = st.StateStore(cfg.state_db)
    res = Processor(cfg, g, store).simulate("box@x.de", 10)
    rows = {r["id"]: r for r in res["rows"]}
    assert rows["1"]["rule"] == "PDF" and rows["1"]["changes"] == "categories X" and rows["1"]["target"] == "Done"
    assert rows["2"]["rule"] is None
    assert g.changed == [] and store.get("1") is None and store.rule_stats() == {}


# --------------------------------------------------------------- reminders
class FakeGraph:
    def __init__(self):
        self.sent = []

    def send_mail(self, to, subject, body, html=False, sender=None):
        self.sent.append((tuple(to), subject))


def test_escalation_and_history(tmp_path):
    path = tmp_path / rm.FILE_NAME
    today = date(2026, 11, 30)
    rt.save(tmp_path / rt.FILE_NAME, [{"id": "t1", "name": "T", "body": rm.DEFAULT_BODY, "owner": "admin"}])
    e = rm.normalize_entry({"mailbox": "box@x.de", "name": "SSL", "target": (today - timedelta(days=3)).isoformat(),
                            "span": 30, "recipient_ids": ["r1"], "escalate_after": 3, "escalate_ids": ["r2"],
                            "template_id": "t1"})
    assert rm.validate_entry(e) == []
    assert "choose at least one" in " ".join(rm.validate_entry({**e, "escalate_ids": []}))
    rm.save(path, {"entries": [e]})
    index = {"r1": {"id": "r1", "email": "it@x.de", "name": "IT", "active": True},
             "r2": {"id": "r2", "email": "boss@x.de", "name": "Boss", "active": True}}
    g = FakeGraph()
    svc = rm.ReminderService(g, None, path, ["box@x.de"], base_url="", recipients=lambda: index)
    assert svc.send_one(e, today).ok
    assert g.sent == [(("it@x.de",), "SSL [Überfällig seit 3 Tagen]"),
                      (("boss@x.de",), "⚠ Eskalation: SSL [Überfällig seit 3 Tagen]")]
    saved = rm.load(path)["entries"][0]
    assert saved["history"][0]["event"] == "escalated" and "boss@x.de" in saved["history"][0]["text"]
    g.sent.clear()
    svc.send_one(saved, today - timedelta(days=1))                     # only 2 days overdue: no escalation
    assert [s[0] for s in g.sent] == [("it@x.de",)]
    rm.mark_done(saved, today, "anna")
    assert saved["history"][0]["event"] == "done" and "27.11.2026" in saved["history"][0]["text"]


def test_reminder_form_escalation_history_calendar_import_dashboard(app, tmp_path):
    c = login(app)
    target = (rm.today_local() + timedelta(days=20)).isoformat()
    f = {"_csrf": c.csrf, "mailbox": "box@x.de", "name": "SSL", "customer": "ACME", "target": target, "span": "30",
         "send_time": "08:00", "start": "30", "step_before": ["30", "7"], "step_every": ["7", "1"],
         "recipient_ids": "r1", "escalate_after": "2", "escalate_ids": "r2", "active": "on",
         "template_id": rt.load(tmp_path / rt.FILE_NAME)[0]["id"]}
    assert c.post("/reminders/new", data=f).status_code == 302
    e = rm.load(tmp_path / rm.FILE_NAME)["entries"][0]
    assert e["escalate_after"] == 2 and e["escalate_ids"] == ["r2"] and e["history"][0]["event"] == "created"
    c.post(f"/reminders/{e['id']}", data={**f, "span": "60"})
    e = rm.load(tmp_path / rm.FILE_NAME)["entries"][0]
    assert e["history"][0]["event"] == "changed" and e["history"][0]["text"] == "time span"
    page = c.get(f"/reminders/{e['id']}").get_data(as_text=True)
    assert 'name="escalate_ids" value="r2" checked' in page and "History" in page
    # calendar
    ics = c.get("/reminders/calendar.ics").get_data(as_text=True)
    assert "BEGIN:VCALENDAR" in ics and f"DTSTART;VALUE=DATE:{target.replace('-', '')}" in ics
    assert "SUMMARY:⏰ SSL (ACME)" in ics and "\r\n" in ics
    # 3.33.2: only the reminders shown (ids from the filtered list); "-" = none shown
    assert "SSL" in c.get(f"/reminders/calendar.ics?id={e['id']}").get_data(as_text=True)
    assert "SUMMARY" not in c.get("/reminders/calendar.ics?id=-").get_data(as_text=True)
    page = c.get("/reminders").get_data(as_text=True)
    assert f'data-id="{e["id"]}"' in page and "data-export-rows" in page
    # import: one good row, one with an unknown recipient
    csv_text = ("Postfach;Name;Kunde;Zieldatum;Zeitraum;Empfänger\n"
                f"box@x.de;Domain;Beta;31.12.{date.today().year + 1};365;it@x.de\n"
                "box@x.de;Broken;;01.01.2030;30;nobody@x.de\n")
    r = c.post("/reminders/import", data={"_csrf": c.csrf, "file": (io.BytesIO(csv_text.encode("utf-8")), "r.csv")},
               content_type="multipart/form-data", follow_redirects=True)
    text = r.get_data(as_text=True)
    assert "1 reminder(s) imported" in text and "row 3 (Broken)" in text and "nobody@x.de" in text
    names = {x["name"]: x for x in rm.load(tmp_path / rm.FILE_NAME)["entries"]}
    assert names["Domain"]["customer"] == "Beta" and names["Domain"]["recipient_ids"] == ["r1"]
    assert names["Domain"]["history"][0]["event"] == "imported" and "Broken" not in names
    assert names["Domain"]["template_id"] == f["template_id"]                  # the default template
    sample = c.get("/reminders/import-sample.csv").get_data(as_text=True)
    assert "mailbox;name" in sample and ";template;instructions" in sample
    # template by name, instructions (a former "Text" column becomes them), subject column ignored
    other = rt.upsert(tmp_path / rt.FILE_NAME, {**rt.new_template("admin"), "name": "Lizenz", "body": "L {instructions}",
                                                 "visibility": "all"})
    csv_text = ("Postfach;Name;Zieldatum;Empfänger;Vorlage;Text;Betreff\n"
                f"box@x.de;Lic;31.12.{date.today().year + 1};it@x.de;lizenz;Portal X;egal\n"
                f"box@x.de;Bad;31.12.{date.today().year + 1};it@x.de;Gibt es nicht;;\n")
    r = c.post("/reminders/import", data={"_csrf": c.csrf, "file": (io.BytesIO(csv_text.encode("utf-8")), "r.csv")},
               content_type="multipart/form-data", follow_redirects=True)
    text = r.get_data(as_text=True)
    assert "1 reminder(s) imported" in text and "template “Gibt es nicht” not found" in text
    assert "Betreff ignored" in text
    lic = next(x for x in rm.load(tmp_path / rm.FILE_NAME)["entries"] if x["name"] == "Lic")
    assert lic["template_id"] == other["id"] and lic["instructions"] == "Portal X"
    # dashboard tile: an overdue reminder, grouped by customer
    data = rm.load(tmp_path / rm.FILE_NAME)
    data["entries"][0]["target"] = (rm.today_local() - timedelta(days=1)).isoformat()
    rm.save(tmp_path / rm.FILE_NAME, data)
    dash = c.get("/").get_data(as_text=True)
    assert "1 overdue" in dash and "👤 <strong>ACME</strong>" in dash and "Rule hits – last 14 days" in dash


def test_ics_and_dates():
    assert parse_date("31.03.2027") == "2027-03-31" and parse_date("2027-03-31") == "2027-03-31"
    assert parse_date("1.2.27") == "2027-02-01" and parse_date("bogus") is None
    ics = build_ics([{"id": "x", "name": "A, B; C", "customer": "", "mailbox": "m", "span": 1, "target": "2027-01-01"}],
                    "https://mr.example")
    assert "SUMMARY:⏰ A\\, B\\; C" in ics and "DTEND;VALUE=DATE:20270102" in ics and "URL:https://mr.example/reminders/x" in ics


# ---------------------------------------------------------- backup/restore
def test_backup_and_restore(app, tmp_path):
    c = login(app)
    c.post("/rules/new", data=rule_form(c))
    z = zipfile.ZipFile(io.BytesIO(c.get("/settings/backup.zip").data))
    assert {"manifest.json", "rules.json", rc.FILE_NAME, rh.FILE_NAME} <= set(z.namelist())
    assert "config.yaml" not in z.namelist()
    backup = c.get("/settings/backup.zip").data
    c.post(f"/rules/{read_entries(tmp_path / 'rules.json')[0]['id']}/delete", data={"_csrf": c.csrf})
    assert read_entries(tmp_path / "rules.json") == []
    r = c.post("/settings/restore", data={"_csrf": c.csrf, "file": (io.BytesIO(backup), "b.zip")},
               content_type="multipart/form-data", follow_redirects=True)
    assert "Backup restored" in r.get_data(as_text=True)
    assert [e["name"] for e in read_entries(tmp_path / "rules.json")] == ["Invoices"]
    assert list((tmp_path / "backups").glob("before-restore-*/rules.json"))
    bad = c.post("/settings/restore", data={"_csrf": c.csrf, "file": (io.BytesIO(b"nonsense"), "x.zip")},
                 content_type="multipart/form-data", follow_redirects=True)
    assert "nothing was changed" in bad.get_data(as_text=True)


# --------------------------------------------------------------- monitoring
def test_prtg_endpoint_and_settings(app, tmp_path):
    anon = app.test_client()
    assert anon.get("/api/prtg").status_code == 403                    # no token configured -> off
    c = login(app)
    c.post("/settings/monitoring", data={"_csrf": c.csrf, "op": "token"})
    token = json.loads((tmp_path / "settings.json").read_text())["monitoring"]["token"]
    assert len(token) > 20
    assert anon.get("/api/prtg?token=wrong").status_code == 403
    r = anon.get(f"/api/prtg?token={token}")
    data = r.get_json()["prtg"]
    channels = {ch["channel"]: ch for ch in data["result"]}
    assert channels["Health"]["value"] == 2 and channels["Health"]["limitmaxerror"] == 1     # no worker in tests
    assert data["text"] == "2" and "Reminders overdue" in channels                         # message: only the state
    assert anon.get("/api/prtg?format=xml", headers={"X-MailRouter-Token": token}).data.startswith(b"<?xml")
    h = anon.get(f"/api/health?token={token}")
    assert h.status_code == 503 and h.get_json()["status"] == "error"
    page = c.get("/settings").get_data(as_text=True)
    assert f"/api/prtg?token={token}" in page and 'id="backup-card"' in page
    r = c.post("/settings/monitoring", data={"_csrf": c.csrf, "op": "save", "push_enabled": "on",
                                             "push_url": "http://probe:5050/ABC", "push_interval": "120"},
               follow_redirects=True)
    s = mon.settings(json.loads((tmp_path / "settings.json").read_text()))
    assert s["push_enabled"] and s["push_url"] == "http://probe:5050/ABC" and s["push_interval"] == 120
    assert s["token"] == token                                          # kept
    bad = c.post("/settings/monitoring", data={"_csrf": c.csrf, "op": "save", "push_url": "probe",
                                               "push_interval": "120"}, follow_redirects=True)
    assert "Push URL" in bad.get_data(as_text=True)


class Resp:
    def __init__(self, code):
        self.status_code, self.text = code, ""


class Http:
    def __init__(self, code=200):
        self.code, self.calls = code, []

    def post(self, url, json=None, timeout=None, verify=True, headers=None):
        self.calls.append((url, json))
        return Resp(self.code)


def test_pusher(caplog):
    caplog.set_level("INFO")
    p = mon.Pusher()
    s = mon.settings({"monitoring": {"push_enabled": True, "push_url": "http://probe:5050/SECRET", "push_interval": 5}})
    assert s["push_interval"] == mon.PUSH_MIN and p.due(s)
    payload = mon.prtg_json(mon.Metrics(version="x", instance="i"))
    http = Http()
    p.push(http, s, payload)
    assert http.calls[0][0] == "http://probe:5050/SECRET" and http.calls[0][1]["prtg"]["result"][0]["channel"] == "Health"
    assert p.last_ok and p.last_error is None and not p.due(s)
    with pytest.raises(RuntimeError):
        p.push(Http(500), s, payload)
    with pytest.raises(RuntimeError):
        p.push(Http(500), s, payload)
    assert caplog.text.count("PRTG push to http://probe:5050/… failed") == 1        # once per streak, token hidden
    p.push(http, s, payload)
    assert "works again" in caplog.text and p.last_error is None


def test_metrics_verdict(tmp_path):
    from mailrouter.config import Config
    from mailrouter.worker import RunRecord, WorkerStatus
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de", rules_file=tmp_path / "r.json",
                 state_db=tmp_path / "s.sqlite", log_file=None, poll_interval_seconds=60)
    store = st.StateStore(cfg.state_db)
    now = datetime.now().astimezone()
    status = WorkerStatus(running=True, last=RunRecord(started=now, finished=now - timedelta(seconds=30)))
    m = mon.collect(cfg, store, status, now=now, use_cache=False)
    assert m.health == mon.OK and m.last_run_age == 30 and m.text == "0"
    status.paused = True
    assert mon.collect(cfg, store, status, now=now, use_cache=False).health == mon.WARNING
    status.paused, status.last = False, RunRecord(started=now, finished=now - timedelta(hours=2))
    m = mon.collect(cfg, store, status, now=now, use_cache=False)
    assert m.health == mon.ERROR and any("no run for 120 minutes" in p for p in m.problems)


# ------------------------------------------------------------------ executor watch (regular ping)
def _target(name, active=True):
    from mailrouter.config import ExecutorTarget
    return ExecutorTarget(name, f"https://{name}.example.com", "mr", "s" * 40, "ab" * 32, 60, active)


def test_executor_watch_counts_failures_and_recovers(caplog):
    caplog.set_level("INFO")
    answers = {"fs": [], "db": []}

    def ping(t):
        a = answers[t.name].pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    w = mon.ExecutorWatch(ping=ping)
    execs = {"fs": _target("fs"), "db": _target("db"), "off": _target("off", active=False)}
    answers["fs"] = [RuntimeError("not reachable: timed out")] * 3 + [{"status": "ok", "version": "1.2.0"}]
    answers["db"] = [{"status": "ok", "version": "1.1.0"}] * 4
    w.check(execs, 3)
    snap = {h.name: h for h in w.snapshot()}
    assert set(snap) == {"fs", "db"}                                  # inactive ones are not checked
    assert snap["fs"].failures == 1 and not snap["fs"].down and snap["db"].version == "1.1.0"
    assert "did not answer the check (1/3)" in caplog.text
    w.check(execs, 3)
    assert not any(r.levelname == "ERROR" for r in caplog.records)
    w.check(execs, 3)                                                 # 3rd failure in a row → down, logged once
    fs = {h.name: h for h in w.snapshot()}["fs"]
    assert fs.down and fs.failures == 3 and "timed out" in fs.last_error and fs.down_since
    assert sum(r.levelname == "ERROR" for r in caplog.records) == 1
    w.check(execs, 3)                                                 # answers again
    fs = {h.name: h for h in w.snapshot()}["fs"]
    assert not fs.down and fs.failures == 0 and fs.version == "1.2.0" and "reachable again" in caplog.text
    del execs["db"]
    answers["fs"] = [{"status": "ok"}]
    w.check(execs, 3)
    assert [h.name for h in w.snapshot()] == ["fs"]                   # removed executors are forgotten


def test_executor_down_is_a_prtg_error(tmp_path):
    from mailrouter.config import Config
    from mailrouter.worker import RunRecord, WorkerStatus
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de", rules_file=tmp_path / "r.json",
                 state_db=tmp_path / "s.sqlite", log_file=None, poll_interval_seconds=60)
    cfg.executors = {"fs": _target("fs"), "db": _target("db"), "off": _target("off", active=False)}
    store = st.StateStore(cfg.state_db)
    now = datetime.now().astimezone()
    status = WorkerStatus(running=True, last=RunRecord(started=now, finished=now - timedelta(seconds=30)))
    w = mon.ExecutorWatch(ping=lambda t: (_ for _ in ()).throw(RuntimeError("refused")) if t.name == "fs" else {})
    w.check(cfg.executors, 2)
    status.executors = w.snapshot()
    m = mon.collect(cfg, store, status, now=now, use_cache=False)
    assert m.health == mon.WARNING and m.executors_active == 2 and m.executors_down == 0  # 1 failure < threshold
    assert "executor 'fs' did not answer 1 check(s) in a row: refused" in m.warnings
    w.check(cfg.executors, 2)
    status.executors = w.snapshot()
    m = mon.collect(cfg, store, status, now=now, use_cache=False)
    assert m.health == mon.ERROR and m.executors_down == 1
    assert any("executor 'fs' not reachable (2× in a row" in p and "refused" in p for p in m.problems)
    ch = {c["channel"]: c for c in mon.channels(m)}
    assert ch["Executors not reachable"]["value"] == 1 and ch["Executors not reachable"]["limitmaxerror"] == 0
    assert ch["Executors active"]["value"] == 2


def test_ping_uses_a_short_timeout(monkeypatch):
    from mailrouter.actions import executor as ex
    seen = {}

    class FakeSession:
        def mount(self, *a): pass
        def close(self): pass
        def post(self, url, **kw):
            seen.update(kw)
            raise ex.requests.exceptions.ConnectTimeout("timed out")
    monkeypatch.setattr(ex, "_Session", FakeSession)
    target = _target("fs")
    target.timeout = 600
    with pytest.raises(ex.ActionError):
        ex.ping(target)
    assert seen["timeout"] == (ex.CONNECT_TIMEOUT, ex.PING_READ_TIMEOUT)   # not 600 + 15
    with pytest.raises(ex.ActionError):
        ex.call(target, "/v1/execute", {})
    assert seen["timeout"] == (ex.CONNECT_TIMEOUT, 615)


def test_executor_check_settings(app, tmp_path):
    c = login(app)
    assert mon.settings({})["exec_check_interval"] == 60 and mon.settings({})["exec_fail_threshold"] == 3
    c.post("/settings/monitoring", data={"_csrf": c.csrf, "op": "executors", "exec_check_interval": "120",
                                         "exec_fail_threshold": "5"})
    s = mon.settings(json.loads((tmp_path / "settings.json").read_text()))
    assert s["exec_check_interval"] == 120 and s["exec_fail_threshold"] == 5
    bad = c.post("/settings/monitoring", data={"_csrf": c.csrf, "op": "executors", "exec_check_interval": "5",
                                               "exec_fail_threshold": "3"}, follow_redirects=True)
    assert "Executor check: every" in bad.get_data(as_text=True)
    assert 'name="exec_fail_threshold"' in c.get("/settings").get_data(as_text=True)


def test_metrics_client_secret_expiry(tmp_path):
    """3.22: a client secret expiring soon is a warning, an expired one an error (PRTG)."""
    import json as _json
    from mailrouter import system_checks as sc
    from mailrouter.config import Config
    from mailrouter.worker import RunRecord, WorkerStatus
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de", rules_file=tmp_path / "r.json",
                 state_db=tmp_path / "s.sqlite", log_file=None, poll_interval_seconds=60,
                 settings_file=tmp_path / "settings.json")
    store = st.StateStore(cfg.state_db)
    now = datetime.now().astimezone()
    status = WorkerStatus(running=True, last=RunRecord(started=now, finished=now))
    soon = (now + timedelta(days=10)).date().isoformat()
    (tmp_path / "settings.json").write_text(_json.dumps({"monitoring": {"secret_expires": soon}}), encoding="utf-8")
    m = mon.collect(cfg, store, status, now=now, use_cache=False)
    assert m.health == mon.WARNING and m.secret_days_left == 10 and any("client secret expires in 10 day(s)" in w for w in m.warnings) and m.text == "1"
    store.set_meta(sc.META_KEY, _json.dumps({"secret": {"expires": (now - timedelta(days=1)).isoformat()}}))
    m = mon.collect(cfg, store, status, now=now, use_cache=False)
    assert m.health == mon.ERROR and any("client secret expired" in p for p in m.problems)
