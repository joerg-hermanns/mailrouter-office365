"""Reminders: schedule, subject/body, 'Done', sending, web UI permissions – and the per-user light/dark mode."""
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import customers as cs  # noqa: E402
from mailrouter import recipients as rc  # noqa: E402
from mailrouter import reminder_templates as rt  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter.users import UserStore  # noqa: E402
from mailrouter.web import create_app  # noqa: E402

TODAY = date(2026, 11, 28)


TEXT = ("subject", "body", "format")


def entry(**kw):
    """A reminder based on template "t1" – subject, body and format given here are what that template would supply
    (as rm.resolve() returns it), so the render functions can be tested directly."""
    e = rm.normalize_entry({"mailbox": "a@x.de", "name": "Zertifikat", "target": (TODAY + timedelta(days=10)).isoformat(),
                            "span": 30, "recipients": "it@x.de, boss@x.de", "template_id": "t1",
                            **{k: v for k, v in kw.items() if k not in TEXT}})
    e.update(subject=kw.get("subject", ""), body=kw.get("body", rm.DEFAULT_BODY), format=kw.get("format", "text"))
    return e


def templates(tmp_path, *items):
    """reminder_templates.json next to the reminders: default one template "t1" with the built-in text."""
    items = items or ({"id": "t1", "name": "T1", "body": rm.DEFAULT_BODY},)
    rt.save(tmp_path / rt.FILE_NAME, [{"format": "text", "owner": "admin", "visibility": "all", **t} for t in items])


# ------------------------------------------------------------------ rules
def test_old_reminders_keep_the_former_fixed_schedule():
    e = entry(span=200)                                   # saved before 2.14: no own schedule
    assert e["start"] == 200 and [(s["before"], s["every"]) for s in e["steps"]] == \
        [(200, 14), (60, 7), (30, 3), (14, 2), (7, 1)]
    assert [rm.interval(e, n) for n in (200, 61, 60, 31, 30, 15, 14, 8, 7, 1, 0, -5)] == \
        [14, 14, 7, 7, 3, 3, 2, 2, 1, 1, 1, 1]
    assert [(s["before"], s["every"]) for s in entry(span=20)["steps"]] == [(14, 2), (7, 1)]
    assert [(s["before"], s["every"]) for s in entry(span=3)["steps"]] == [(3, 1)]


def test_own_schedule_per_reminder():
    e = rm.normalize_entry({"name": "x", "start": 45, "steps": [(40, 10), (20, 5), (5, 1)]})
    # from start until the first row: first row's interval; after the due date: the last row's
    assert [rm.interval(e, n) for n in (45, 41, 40, 21, 20, 6, 5, 0, -3)] == [10, 10, 10, 10, 5, 5, 1, 1, 1]
    assert not rm.in_window({**e, "target": (TODAY + timedelta(days=46)).isoformat()}, TODAY)
    assert rm.in_window({**e, "target": (TODAY + timedelta(days=45)).isoformat()}, TODAY)
    new = rm.new_entry(TODAY)                             # sensible defaults for new reminders
    assert new["start"] == 60 and len(new["steps"]) == 5 and rm.validate_steps(new["start"], new["steps"]) == []


def test_schedule_is_saved_from_the_form_and_checked(app, tmp_path):
    admin = login(app, "admin", "secret")
    new = admin.get("/reminders/new").get_data(as_text=True)
    assert 'name="start"' in new and 'value="60"' in new and new.count('name="step_before"') == 5
    r = admin.post("/reminders/new", data=form(admin, name="Own", start="45", step_before=["40", "20", "", "5", ""],
                                               step_every=["10", "5", "", "1", ""]))
    assert r.status_code == 302
    e = next(x for x in reminders(tmp_path) if x["name"] == "Own")
    assert e["start"] == 45 and e["steps"] == [{"before": 40, "every": 10}, {"before": 20, "every": 5},
                                               {"before": 5, "every": 1}]
    bad = admin.post("/reminders/new", data=form(admin, name="Bad", start="30", step_before=["10", "20"],
                                                 step_every=["3", "1"]))
    assert bad.status_code == 400 and "must be smaller than interval 1" in bad.get_data(as_text=True)
    late = admin.post("/reminders/new", data=form(admin, name="Late", start="10", step_before=["20"], step_every=["2"]))
    assert late.status_code == 400 and "earlier than “start sending”" in late.get_data(as_text=True)


def test_subject_and_clickable_placeholders_in_the_forms(app, tmp_path):
    admin = login(app, "admin", "secret")
    tpage = admin.get("/reminders/templates/new").get_data(as_text=True)
    subj = re.search(r'<div class="ph-chips" data-field="subject">(.*?)</div>', tpage, re.S).group(1)
    assert re.findall(r'data-ph="\{(\w+)\}"', subj) == ["name", "customer", "days", "target", "status", "appinstance"]
    body = re.search(r'<div class="ph-chips" data-field="body">(.*?)</div>', tpage, re.S).group(1)
    assert {"name", "customer", "username", "link", "instructions"} <= set(re.findall(r'data-ph="\{(\w+)\}"', body))
    page = admin.get("/reminders/new").get_data(as_text=True)
    instr = re.search(r'<div class="ph-chips" data-field="instructions">(.*?)</div>', page, re.S).group(1)
    found = set(re.findall(r'data-ph="\{(\w+)\}"', instr))
    assert {"name", "customer", "username", "link"} <= found and "instructions" not in found
    assert 'name="subject"' not in page and 'name="body"' not in page          # both come from the template

    r = admin.post("/reminders/templates/new", data={"_csrf": admin.csrf, "tpl_name": "Subj", "visibility": "all",
                                                      "subject": "{customer} – {name} [{status}]", "format": "text",
                                                      "body": "Text {instructions}"})
    assert r.status_code == 302
    tid = next(t["id"] for t in rt.load(tmp_path / rt.FILE_NAME) if t["name"] == "Subj")
    admin.post("/reminders/new", data=form(admin, name="Subj", customer="ACME", template_id=tid))
    e = next(x for x in reminders(tmp_path) if x["name"] == "Subj")
    assert e["template_id"] == tid and "subject" not in e
    assert "ACME – Subj [noch 20 Tage]" in admin.get(f"/reminders/{e['id']}").get_data(as_text=True)
    d = admin.post("/reminders/preview", data=form(admin, name="Subj", customer="ACME", template_id=tid,
                                                   instructions="nur {customer}")).get_json()
    assert d["subject"] == "ACME – Subj [noch 20 Tage]" and "Text nur ACME" in d["body"]


def test_schedule_validation():
    ok = [{"before": 30, "every": 7}, {"before": 7, "every": 1}]
    assert rm.validate_steps(30, ok) == []
    assert any("smaller than interval 1" in p for p in rm.validate_steps(30, [ok[0], {"before": 30, "every": 1}]))
    assert any("smaller than interval 1" in p for p in rm.validate_steps(60, [ok[1], ok[0]]))   # wrong order
    assert any("earlier than “start sending”" in p for p in rm.validate_steps(20, ok))
    assert rm.validate_steps(30, []) == ["at least one send interval is needed"]
    assert any("at most 5" in p for p in rm.validate_steps(90, [{"before": 80 - i * 10, "every": 1} for i in range(6)]))
    assert any("every 1–365" in p for p in rm.validate_steps(30, [{"before": 10, "every": 0}]))
    assert rm.parse_steps([("30", "7"), ("", ""), ("x", "2")]) == [{"before": 30, "every": 7}, {"before": -1, "every": 2}]


def test_is_due_window_and_spacing():
    e = entry(target=(TODAY + timedelta(days=40)).isoformat(), span=30)
    assert not rm.is_due(e, TODAY)                                  # 40 days left, window is 30
    e = entry(target=(TODAY + timedelta(days=20)).isoformat(), span=30)
    assert rm.is_due(e, TODAY)                                      # never sent -> now
    e["last_sent"] = (TODAY - timedelta(days=2)).isoformat()
    assert not rm.is_due(e, TODAY)                                  # 20 left -> every 3 days
    e["last_sent"] = (TODAY - timedelta(days=3)).isoformat()
    assert rm.is_due(e, TODAY)
    e = entry(target=(TODAY - timedelta(days=3)).isoformat(), last_sent=(TODAY - timedelta(days=1)).isoformat())
    assert rm.is_due(e, TODAY)                                      # overdue -> daily
    e["last_sent"] = TODAY.isoformat()
    assert not rm.is_due(e, TODAY)                                  # at most once a day
    assert not rm.is_due(entry(active=False), TODAY)


def test_next_send_is_shown_for_the_ui():
    now = datetime(2026, 11, 28, 10, 0)
    e = entry(target=(TODAY + timedelta(days=100)).isoformat(), span=30, send_time="07:30")
    assert rm.next_send(e, now) == datetime(2027, 2, 6, 7, 30)        # when the window opens, at its time
    e = entry(target=(TODAY + timedelta(days=20)).isoformat(), last_sent=TODAY.isoformat())
    assert rm.next_send(e, now) == datetime(2026, 12, 1, 8, 0)
    e = entry(send_time="14:15")
    assert rm.next_send(e, now) == datetime(2026, 11, 28, 14, 15)     # due today, later
    assert rm.next_send(entry(send_time="09:00"), now) == now          # time passed, not sent yet -> right away
    assert rm.next_send(entry(active=False), now) is None


def test_send_time_per_reminder():
    e = entry(send_time="14:30")
    assert not rm.is_due(e, TODAY, datetime(2026, 11, 28, 14, 29).time())
    assert rm.is_due(e, TODAY, datetime(2026, 11, 28, 14, 30).time())
    assert rm.is_due(e, TODAY, datetime(2026, 11, 28, 23, 0).time())  # later that day (e.g. after a downtime)
    assert rm.parse_time("8:05") == "08:05" and rm.parse_time("08:05:00") == "08:05" and rm.parse_time("24:00") is None
    assert any("send time" in p for p in rm.validate_entry(entry(send_time="25:00")))


def test_old_global_send_hour_is_taken_over(tmp_path):
    path = tmp_path / rm.FILE_NAME
    path.write_text(json.dumps({"version": 1, "send_hour": 6, "entries": [
        {"mailbox": "a@x.de", "name": "Old", "target": "2027-01-01", "span": 30, "recipients": ["a@x.de"]},
        {"mailbox": "a@x.de", "name": "Own", "target": "2027-01-01", "span": 30, "recipients": ["a@x.de"],
         "send_time": "17:45"}]}), encoding="utf-8")
    assert [e["send_time"] for e in rm.load(path)["entries"]] == ["06:00", "17:45"]
    rm.save(path, rm.load(path))
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "send_hour" not in raw and raw["entries"][0]["send_time"] == "06:00"


def test_subject_and_body():
    assert rm.subject(entry(), TODAY) == "Zertifikat [Noch 10 Tage]"
    assert rm.subject(entry(target=(TODAY + timedelta(days=1)).isoformat()), TODAY) == "Zertifikat [Noch 1 Tag]"
    assert rm.subject(entry(target=TODAY.isoformat()), TODAY) == "Zertifikat [Heute fällig]"
    assert rm.subject(entry(target=(TODAY - timedelta(days=4)).isoformat()), TODAY) == "Zertifikat [Überfällig seit 4 Tagen]"
    body = rm.render_body(entry(id="abc123", body="{name} bis {target}: {status} ({days}/{span}) {unknown} {link}"),
                          TODAY, "https://mr.example/")
    assert body == "Zertifikat bis 08.12.2026: noch 10 Tage (10/30) {unknown} https://mr.example/reminders/abc123\n"
    assert "{link}" not in rm.render_body(entry(), TODAY, None)


def test_markdown_is_sent_as_html():
    e = entry(id="r1", name="A <b> & B", format="markdown",
              body="# Hinweis\n**{name}** ist {status}.\nZweite Zeile\n\n- eins\n- zwei\n\n[Öffnen]({link}) oder {link}")
    body, is_html = rm.render_mail(e, TODAY, "https://mr.example")
    assert is_html and body.startswith("<!doctype html>")
    assert "<h1>Hinweis</h1>" in body and "<strong>A &lt;b&gt; &amp; B</strong> ist noch 10 Tage." in body
    assert "<br />" in body                                              # single line break kept
    assert "<li>eins</li>" in body
    assert '<a href="https://mr.example/reminders/r1">Öffnen</a>' in body
    assert '<a href="https://mr.example/reminders/r1">https://mr.example/reminders/r1</a>' in body
    text, is_html = rm.render_mail(entry(body="**{name}**"), TODAY)
    assert not is_html and text == "**Zertifikat**\n"                   # plain text stays as it is
    assert any("no template chosen" in p for p in rm.validate_entry(entry(template_id="")))
    assert any("no longer exists" in p for p in rm.validate_entry(entry(template_id="gone"), templates={}))


def test_service_sends_markdown_as_html(tmp_path):
    path = tmp_path / rm.FILE_NAME
    templates(tmp_path, {"id": "t1", "name": "MD", "format": "markdown", "body": "**fett**\n\n{instructions}"})
    rm.save(path, {"entries": [entry(instructions="- *{name}*")]})
    graph = FakeGraph()
    rm.ReminderService(graph, FakeStore(), path, ["a@x.de"], base_url="").run(datetime(2026, 11, 28, 9, 0))
    assert graph.html is True and "<strong>fett</strong>" in graph.sent[0][3]
    assert "<li><em>Zertifikat</em></li>" in graph.sent[0][3]                 # instructions are Markdown too
    assert "format" not in rm.load(path)["entries"][0]                         # comes from the template


def test_own_subject_with_placeholders():
    e = entry(customer="ACME", subject="  {customer}: {name} – {status} ({days} Tage, bis {target}) {link} {username} ")
    # only name, customer, days, target and status are filled in the subject; spaces are tidied
    assert rm.subject(e, TODAY) == "ACME: Zertifikat – noch 10 Tage (10 Tage, bis 08.12.2026) {link} {username}"
    assert rm.subject(entry(subject=""), TODAY) == "Zertifikat [Noch 10 Tage]"            # empty = built-in
    assert rm.subject(entry(subject="x" * 300), TODAY) == "x" * 255
    assert rm.SUBJECT_PLACEHOLDERS == ["name", "customer", "days", "target", "status", "appinstance"]


def test_done_sets_new_due_date_from_today_plus_span():
    e = rm.mark_done(entry(target=(TODAY - timedelta(days=2)).isoformat(), span=45), TODAY, "anna")
    assert e["target"] == (TODAY + timedelta(days=45)).isoformat() and e["done_by"] == "anna"
    assert not rm.is_due(e, TODAY)                                  # no mail on the day it was done


def test_validation():
    assert rm.validate_entry(entry(), ["a@x.de"]) == []
    p = rm.validate_entry(entry(name="", span=0, recipients="nope", mailbox="c@x.de"), ["a@x.de"])
    # name, time span, "start sending" (taken over from the time span 0), address, mailbox
    assert len(p) == 5 and any("not configured" in x for x in p) and any("nope" in x for x in p)


class FakeStore:
    def __init__(self):
        self.meta = {}

    def get_meta(self, k):
        return self.meta.get(k)

    def set_meta(self, k, v):
        self.meta[k] = v


class FakeGraph:
    def __init__(self, fail_for=()):
        self.sent, self.fail_for = [], set(fail_for)

    def send_mail(self, to, subject, body, html=False, sender=None):
        if sender in self.fail_for:
            raise RuntimeError("403 Forbidden")
        self.sent.append((sender, tuple(to), subject, body))
        self.html = html


def test_service_sends_due_reminders_from_the_mailbox_and_records_state(tmp_path, caplog):
    path = tmp_path / rm.FILE_NAME
    templates(tmp_path)
    due = entry(name="Due")
    later = entry(name="Later", target=(TODAY + timedelta(days=300)).isoformat())
    broken = entry(name="Broken", mailbox="b@x.de")
    rm.save(path, {"entries": [due, later, broken]})
    graph = FakeGraph(fail_for={"b@x.de"})
    svc = rm.ReminderService(graph, FakeStore(), path, ["a@x.de", "b@x.de"], base_url="")
    res = svc.run(datetime(2026, 11, 28, 9, 0))
    assert [(r.name, r.ok) for r in res] == [("Due", True), ("Broken", False)]        # in mailbox order
    assert [s[:3] for s in graph.sent] == [("a@x.de", ("it@x.de",), "Due [Noch 10 Tage]"),           # one mail
                                           ("a@x.de", ("boss@x.de",), "Due [Noch 10 Tage]")]          # per recipient
    saved = {e["name"]: e for e in rm.load(path)["entries"]}
    assert saved["Due"]["last_sent"] == TODAY.isoformat() and saved["Due"]["sent_count"] == 1
    assert saved["Broken"]["last_error"] == "it@x.de: 403 Forbidden; boss@x.de: 403 Forbidden"
    assert saved["Broken"]["last_sent"] is None
    assert "[b@x.de] Reminder 'Broken' could not be sent" in caplog.text
    assert saved["Broken"]["last_attempt"] == TODAY.isoformat()
    assert svc.run(datetime(2026, 11, 28, 9, 1)) == []              # checked every minute: nothing twice a day,
    assert len(graph.sent) == 2                                     # failed one waits until tomorrow
    assert [r.name for r in svc.run(datetime(2026, 11, 29, 9, 0))] == ["Broken"]


def test_service_respects_each_reminders_send_time(tmp_path):
    path = tmp_path / rm.FILE_NAME
    templates(tmp_path)
    rm.save(path, {"entries": [entry(name="Early", send_time="07:00"), entry(name="Late", send_time="16:30")]})
    graph = FakeGraph()
    svc = rm.ReminderService(graph, FakeStore(), path, ["a@x.de"], base_url="")
    assert svc.run(datetime(2026, 11, 28, 6, 59)) == []
    assert [r.name for r in svc.run(datetime(2026, 11, 28, 7, 0))] == ["Early"]
    assert svc.run(datetime(2026, 11, 28, 16, 29)) == []
    assert [r.name for r in svc.run(datetime(2026, 11, 28, 16, 30))] == ["Late"]
    assert svc.run(datetime(2026, 11, 28, 18, 0)) == [] and len(graph.sent) == 4     # 2 reminders x 2 recipients


# ------------------------------------------------------------------ web UI
@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, b@x.de]\n", encoding="utf-8")
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "it@x.de", "name": "IT Team", "visibility": "all"}])
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    # the "Standard" template created on the first start is the default one – with a short text for the tests
    std = rt.load(tmp_path / rt.FILE_NAME)[0]
    rt.upsert(tmp_path / rt.FILE_NAME, {**std, "body": "Bitte {name} erneuern – {status}.\n{instructions}"})
    a.config["STD_TEMPLATE"] = std["id"]
    return a


def login(app, user, pw):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"username": user, "password": pw, "_csrf": token})
    assert r.status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def make_user(admin, name, role, mailboxes):
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": name, "role": role, "active": "on",
                                       "mailboxes": mailboxes, "password": "password1", "password2": "password1"})
    assert r.status_code == 302


def form(c, **kw):
    target = (rm.today_local() + timedelta(days=20)).isoformat()
    return {"_csrf": c.csrf, "mailbox": "a@x.de", "name": "SSL", "target": target, "span": "20", "send_time": "00:00",
            "start": "30", "step_before": ["30", "14", "7", "", ""], "step_every": ["7", "3", "1", "", ""], 
            "recipient_ids": "r1", "template_id": c.application.config["STD_TEMPLATE"], "instructions": "",
            "active": "on", **kw}


def reminders(tmp_path):
    return rm.load(tmp_path / rm.FILE_NAME)["entries"]


def test_admin_creates_edits_toggles_and_deletes(app, tmp_path):
    admin = login(app, "admin", "secret")
    assert admin.post("/reminders/new", data=form(admin)).status_code == 302
    e = reminders(tmp_path)[0]
    assert e["name"] == "SSL" and e["span"] == 20 and e["recipient_ids"] == ["r1"] and e["recipients"] == [] and e["created"]
    page = admin.get("/reminders").get_data(as_text=True)
    assert "SSL" in page and "noch 20 Tage" in page and "today" in page          # in the window -> next mail today
    r = admin.post(f"/reminders/{e['id']}", data=form(admin, span="0"))
    assert r.status_code == 400 and "time span" in r.get_data(as_text=True)
    r = admin.post(f"/reminders/{e['id']}", data=form(admin, target=rm.today_local().isoformat()))
    assert r.status_code == 400 and "future" in r.get_data(as_text=True)
    admin.post(f"/reminders/{e['id']}/toggle", data={"_csrf": admin.csrf})
    assert reminders(tmp_path)[0]["active"] is False
    admin.post(f"/reminders/{e['id']}/delete", data={"_csrf": admin.csrf})
    assert reminders(tmp_path) == []


def test_permissions_poweruser_readonly_and_done(app, tmp_path):
    admin = login(app, "admin", "secret")
    admin.post("/reminders/new", data=form(admin, name="For A"))
    admin.post("/reminders/new", data=form(admin, name="For B", mailbox="b@x.de"))
    ids = {e["name"]: e["id"] for e in reminders(tmp_path)}
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    make_user(admin, "ro", "readonly", ["a@x.de"])

    pu = login(app, "pu", "password1")
    page = pu.get("/reminders").get_data(as_text=True)
    assert "For A" in page and "For B" not in page
    assert pu.get(f"/reminders/{ids['For B']}").status_code == 404
    assert pu.post("/reminders/new", data=form(pu, name="PU B", mailbox="b@x.de")).status_code == 400
    assert pu.post("/reminders/new", data=form(pu, name="PU A")).status_code == 302
    assert pu.post(f"/reminders/{ids['For A']}", data=form(pu, name="For A2")).status_code == 302
    assert pu.post(f"/reminders/{ids['For B']}/delete", data={"_csrf": pu.csrf}).status_code == 404

    ro = login(app, "ro", "password1")
    page = ro.get("/reminders").get_data(as_text=True)
    assert "For A2" in page and "For B" not in page and "+ New reminder" not in page and "✓ Done" in page
    assert ro.get("/reminders/new").status_code == 403
    view = ro.get(f"/reminders/{ids['For A']}").get_data(as_text=True)
    assert "Read-only" in view and "<fieldset class=\"plain\" disabled>" in view
    assert ro.post(f"/reminders/{ids['For A']}", data=form(ro, name="hacked")).status_code == 403
    for op in ("toggle", "delete", "send"):
        assert ro.post(f"/reminders/{ids['For A']}/{op}", data={"_csrf": ro.csrf}).status_code == 403
    assert ro.post(f"/reminders/{ids['For B']}/done", data={"_csrf": ro.csrf}).status_code == 404

    r = ro.post(f"/reminders/{ids['For A']}/done", data={"_csrf": ro.csrf})
    assert r.status_code == 302
    e = next(x for x in reminders(tmp_path) if x["id"] == ids["For A"])
    assert e["target"] == (rm.today_local() + timedelta(days=20)).isoformat() and e["done_by"] == "ro"
    assert e["name"] == "For A2"


def test_reminders_page_has_filter_and_search_data(app, tmp_path):
    today, std = rm.today_local(), app.config["STD_TEMPLATE"]
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [
        entry(id="over", name="Overdue One", target=(today - timedelta(days=2)).isoformat(), recipients="x@x.de",
              template_id=std),
        entry(id="soon", name="Soon One", target=(today + timedelta(days=5)).isoformat(), instructions="Lizenz Text",
              template_id=std),
        entry(id="late", name="Later One", mailbox="b@x.de", target=(today + timedelta(days=200)).isoformat(),
              active=False, template_id=std),
        entry(id="none", name="Without One", template_id="")]})
    admin = login(app, "admin", "secret")
    page = admin.get("/reminders").get_data(as_text=True)
    assert 'id="rule-filter" data-key="mailrouter.reminders.mailboxes" data-noun="reminder|reminders"' in page
    assert 'id="mbx-chips"' in page and 'value="tag:overdue"' in page and "MR.ruleFilter()" in page
    row = lambda name: next(r for r in re.findall(r'<tr class="rule-row.*?>', page, re.S) if name in r)
    assert 'data-tags="overdue window"' in row("overdue one") and 'data-state="active"' in row("overdue one")
    assert 'data-tags="soon window"' in row("soon one") and "lizenz text" in row("soon one")
    assert 'data-tags="later"' in row("later one") and 'data-state="inactive"' in row("later one")
    assert "x@x.de" in row("overdue one") and "notemplate" not in row("soon one")
    assert "notemplate" in row("without one") and 'value="tag:notemplate"' in page
    assert "no template chosen" in page
    assert page.count('class="filter-empty hidden"') == 2                 # one per mailbox with reminders


def test_reminders_page_groups_and_filters_by_customer(app, tmp_path):
    today = rm.today_local().isoformat()
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [
        entry(id="z1", name="Zeta Lizenz", customer="Zeta GmbH", target=today),
        entry(id="n1", name="No Customer", target=today),
        entry(id="a1", name="Alpha SSL", customer="Alpha AG", target=today),
        entry(id="a2", name="Alpha Domain", customer="alpha ag ", target=today)]})
    cs.save(tmp_path / cs.FILE_NAME, [cs.normalize({"name": "Alpha AG"})])   # spelling from the customer list
    page = login(app, "admin", "secret").get("/reminders").get_data(as_text=True)
    # filter: one option per customer (case-insensitive, first spelling), plus "without customer"
    assert '<option value="alpha ag">Alpha AG (2)</option>' in page
    assert '<option value="zeta gmbh">Zeta GmbH (1)</option>' in page
    assert '<option value="-">without customer (1)</option>' in page
    # groups in alphabetical order, reminders without customer last, each row tagged with its group
    heads = re.findall(r'<tr class="sub-head" data-customer="([^"]+)"', page)
    assert heads == ["alpha ag", "zeta gmbh", "-"]
    rows = re.findall(r'<tr class="rule-row.*?data-customer="([^"]+)".*?<strong>([^<]+)</strong>', page, re.S)
    assert [c for c, _ in rows] == ["alpha ag", "alpha ag", "zeta gmbh", "-"]
    assert "Without customer" in page


def test_link_in_mail_leads_to_the_reminder_after_login(app, tmp_path):
    admin = login(app, "admin", "secret")
    admin.post("/reminders/new", data=form(admin))
    e = reminders(tmp_path)[0]
    assert rm.render_body({**e, "body": "{link}"}, TODAY, "https://mr.example") == \
        f"https://mr.example/reminders/{e['id']}\n"
    c = app.test_client()
    r = c.get(f"/reminders/{e['id']}")
    assert r.status_code == 302 and f"next=/reminders/{e['id']}" in r.headers["Location"]
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get(r.headers["Location"]).get_data(as_text=True)).group(1)
    r = c.post(r.headers["Location"], data={"username": "admin", "password": "secret", "_csrf": token})
    assert r.headers["Location"].endswith(f"/reminders/{e['id']}")


def md_template(tmp_path, body, name="MD", fmt="markdown", subject=""):
    return rt.upsert(tmp_path / rt.FILE_NAME, {**rt.new_template("admin"), "name": name, "format": fmt, "body": body,
                                                "subject": subject, "visibility": "all"})


def test_preview_of_the_unsaved_form(app, tmp_path):
    admin = login(app, "admin", "secret")
    md = md_template(tmp_path, "**{name}** – {status}\n{link}\n\n{instructions}")
    r = admin.post("/reminders/preview", data=form(admin, template_id=md["id"], id="abc",
                                                   instructions="*bis {target}*"))
    d = r.get_json()
    assert r.status_code == 200 and d["html"] is True
    assert d["subject"] == "SSL [Noch 20 Tage]" and d["sender"] == "a@x.de" and d["to"] == "IT Team <it@x.de>"
    assert "<strong>SSL</strong> – noch 20 Tage" in d["body"] and "/reminders/abc" in d["body"]
    assert "<em>bis " in d["body"]                                       # instructions: Markdown with placeholders
    assert "MAILROUTER_BASE_URL" in d["link_note"]
    plain = md_template(tmp_path, "**{name}**", name="Plain", fmt="text")
    d = admin.post("/reminders/preview", data=form(admin, template_id=plain["id"], instructions="x")).get_json()
    assert d["html"] is False and d["body"] == "**SSL**\n" and "does not contain {instructions}" in d["link_note"]
    assert admin.post("/reminders/preview", data=form(admin, target="")).status_code == 400
    assert admin.post("/reminders/preview", data=form(admin, template_id="")).status_code == 400
    assert reminders(tmp_path) == []                                     # preview saves nothing
    # the template is stored with the reminder and selected in the form
    admin.post("/reminders/new", data=form(admin, template_id=md["id"], instructions="Nur hier"))
    e = reminders(tmp_path)[0]
    assert e["template_id"] == md["id"] and e["instructions"] == "Nur hier"
    page = admin.get(f"/reminders/{e['id']}").get_data(as_text=True)
    assert f'<option value="{md["id"]}" selected>' in page and ">Nur hier</textarea>" in page


def test_send_now_without_background_service(app, tmp_path):
    admin = login(app, "admin", "secret")
    admin.post("/reminders/new", data=form(admin))
    e = reminders(tmp_path)[0]
    r = admin.post(f"/reminders/{e['id']}/send", data={"_csrf": admin.csrf}, follow_redirects=True)
    assert "not running" in r.get_data(as_text=True)


def test_send_time_is_stored_per_reminder(app, tmp_path):
    admin = login(app, "admin", "secret")
    admin.post("/reminders/new", data=form(admin, name="Morning", send_time="06:15"))
    admin.post("/reminders/new", data=form(admin, name="Evening", send_time="18:45"))
    assert {e["name"]: e["send_time"] for e in reminders(tmp_path)} == {"Morning": "06:15", "Evening": "18:45"}
    r = admin.post("/reminders/new", data=form(admin, name="Bad", send_time="99:00"))
    assert r.status_code == 400 and "send time" in r.get_data(as_text=True)
    e = next(x for x in reminders(tmp_path) if x["name"] == "Evening")
    assert 'value="18:45"' in admin.get(f"/reminders/{e['id']}").get_data(as_text=True)
    page = admin.get("/reminders").get_data(as_text=True)
    assert "Checked daily at" not in page and "18:45" in page


# ------------------------------------------------------ {username} placeholder
def test_username_is_the_recipients_display_name_one_mail_each(app, tmp_path):
    rc.save(tmp_path / rc.FILE_NAME, [
        {"id": "r1", "email": "it@x.de", "name": "IT Team", "visibility": "all"},
        {"id": "r2", "email": "anna@x.de", "name": "Anna Muster", "visibility": "all"},
        {"id": "r3", "email": "old@x.de", "name": "Old Contact", "visibility": "all", "active": False}])
    admin = login(app, "admin", "secret")
    hallo = md_template(tmp_path, "Hallo {username}", name="Hallo", fmt="text")
    d = admin.post("/reminders/preview", data=form(admin, recipient_ids=["r2", "r1"],
                                                   template_id=hallo["id"])).get_json()
    assert d["body"] == "Hallo Anna Muster\n" and d["to"] == "Anna Muster <anna@x.de>, IT Team <it@x.de>"
    assert "own mail" in d["link_note"]
    admin.post("/reminders/new", data=form(admin, name="Both", recipient_ids=["r1", "r2", "r3"],
                                           template_id=hallo["id"]))
    e = next(x for x in reminders(tmp_path) if x["name"] == "Both")
    assert e["recipient_ids"] == ["r1", "r2"]                       # inactive recipients can't be picked
    # sending: one mail per active recipient, each with their own name; the name is looked up when sending
    rc.upsert(tmp_path / rc.FILE_NAME, {"id": "r2", "email": "anna@x.de", "name": "Anna Muster-Neu", "visibility": "all"})

    class G:
        sent = []

        def send_mail(self, to, subject, body, html=False, sender=None):
            self.sent.append((tuple(to), body))
    svc = rm.ReminderService(G(), None, tmp_path / rm.FILE_NAME, ["a@x.de"], base_url="",
                             recipients=lambda: rc.index(rc.load(tmp_path / rc.FILE_NAME)))
    assert svc.send_one(e).ok
    assert G.sent == [(("it@x.de",), "Hallo IT Team\n"), (("anna@x.de",), "Hallo Anna Muster-Neu\n")]
    assert "user_display" not in reminders(tmp_path)[0]                      # never stored
    # inactive recipient: no mail; the reminder list says so
    rc.upsert(tmp_path / rc.FILE_NAME, {"id": "r2", "email": "anna@x.de", "name": "Anna", "visibility": "all",
                                        "active": False})
    G.sent.clear()
    assert svc.send_one(e).ok and G.sent == [(("it@x.de",), "Hallo IT Team\n")]
    assert "inactive, no mails: Anna" in admin.get("/reminders").get_data(as_text=True)
    # templates and the settings page preview with an example recipient
    d = admin.post("/reminders/preview", data={"_csrf": admin.csrf, "sample": "1", "name": "X", "target": "2030-01-01",
                                               "span": "30", "body": "Hallo {username}", "format": "text"}).get_json()
    assert d["body"] == "Hallo Example Recipient\n"


def test_partial_failure_counts_as_sent_and_is_reported(tmp_path, caplog):
    class G:
        def send_mail(self, to, subject, body, html=False, sender=None):
            if to == ["boss@x.de"]:
                raise RuntimeError("550 mailbox unavailable")
    path = tmp_path / rm.FILE_NAME
    templates(tmp_path)
    rm.save(path, {"entries": [entry(id="p1")]})
    res = rm.ReminderService(G(), None, path, ["a@x.de"], base_url="").send_one(rm.load(path)["entries"][0], TODAY)
    saved = rm.load(path)["entries"][0]
    assert not res.ok and "boss@x.de: 550" in res.error
    assert saved["last_sent"] == TODAY.isoformat() and "boss@x.de" in saved["last_error"]
    assert "sent to it@x.de, but not to boss@x.de" in caplog.text


def test_old_reminders_without_creator_get_the_next_editor(app, tmp_path):
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [entry(id="old1", name="Old", mailbox="a@x.de",
                                                        template_id=app.config["STD_TEMPLATE"])]})
    admin = login(app, "admin", "secret")
    assert "unknown – set when the reminder is saved" in admin.get("/reminders/old1").get_data(as_text=True)
    admin.post("/reminders/old1", data=form(admin, name="Old"))
    assert reminders(tmp_path)[0]["created_by"] == "admin"


# --------------------------------------------- default template (Settings)
def test_default_template_is_chosen_in_settings(app, tmp_path):
    admin = login(app, "admin", "secret")
    std = app.config["STD_TEMPLATE"]
    page = admin.get("/settings").get_data(as_text=True)
    assert 'id="reminder-default"' in page and f'<option value="{std}" selected>Standard' in page
    assert f'<option value="{std}" selected>' in admin.get("/reminders/new").get_data(as_text=True)

    other = md_template(tmp_path, "Andere {instructions}", name="Other", fmt="text")
    r = admin.post("/settings/reminder-template", data={"_csrf": admin.csrf, "template_id": other["id"]})
    assert r.status_code == 302 and r.headers["Location"].endswith("/settings#reminder-default")
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_default_template"] == other["id"]
    assert f'<option value="{other["id"]}" selected>' in admin.get("/reminders/new").get_data(as_text=True)
    # saving the main settings form keeps it
    r = admin.post("/settings", data={"_csrf": admin.csrf, "source": "inbox", "error": "Inbox/Errors",
                                      "mbx_address": ["a@x.de", "b@x.de"], "mbx_source": ["", ""],
                                      "mbx_error": ["", ""], "mbx_unmatched": ["", ""], "mbx_active": ["0", "1"],
                                      "poll_interval_seconds": "120", "max_messages_per_run": "200",
                                      "log_level": "INFO"})
    assert r.status_code == 302
    after = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert after["poll_interval_seconds"] == 120 and after["reminder_default_template"] == other["id"]
    # unknown template refused, empty = none
    admin.post("/settings/reminder-template", data={"_csrf": admin.csrf, "template_id": "nope"})
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_default_template"] == other["id"]
    # the default template cannot be deleted
    r = admin.post(f"/reminders/templates/{other['id']}/delete", data={"_csrf": admin.csrf}, follow_redirects=True)
    assert "default template" in r.get_data(as_text=True) and any(t["id"] == other["id"]
                                                                  for t in rt.load(tmp_path / rt.FILE_NAME))
    admin.post("/settings/reminder-template", data={"_csrf": admin.csrf, "template_id": ""})
    assert "reminder_default_template" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert '<option value="" selected>' not in admin.get("/reminders/new").get_data(as_text=True)
    assert 'selected>' not in re.search(r'<select name="template_id".*?</select>',
                                        admin.get("/reminders/new").get_data(as_text=True), re.S).group(0)
    # administrators only
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    assert pu.post("/settings/reminder-template", data={"_csrf": pu.csrf, "template_id": ""}).status_code == 403


# --------------------------------------------------------------- side menu (top menu before 3.29)
def test_menu_structure_per_role(app):
    admin = login(app, "admin", "secret")
    nav = re.search(r"<nav>(.*?)</nav>", admin.get("/reminders").get_data(as_text=True), re.S).group(1)
    labels = re.findall(r'>([A-Z][A-Za-z -]+?)</(?:a|div)>', nav)
    assert labels == ["Dashboard", "Mail-Rules", "Rules", "Processed mails", "Inbox check", "Regex library", "Clean-up",
                      "Deduplicate", "Mail-Reminders", "Reminders", "Templates", "Customers", "Mail recipients", "App-Settings",
                      "Settings", "Logs", "Users", "Access", "Executors"]
    # the group of the current page is highlighted
    nav = re.search(r"<nav>(.*?)</nav>", admin.get("/messages").get_data(as_text=True), re.S).group(1)
    assert nav.count("nav-section active") == 1 and nav.count("nav-item active") == 1   # 3.29: side menu

    make_user(admin, "ro", "readonly", ["a@x.de"])
    ro = login(app, "ro", "password1")
    nav = re.search(r"<nav>(.*?)</nav>", ro.get("/reminders").get_data(as_text=True), re.S).group(1)
    labels = re.findall(r'>([A-Z][A-Za-z -]+?)</(?:a|div)>', nav)
    assert labels == ["Mail-Rules", "Rules", "Processed mails", "Inbox check", "Deduplicate", "Mail-Reminders", "Reminders",
                      "App-Settings", "Logs"]


# ------------------------------------------------------------- dark mode
def test_theme_is_stored_per_user_and_set_by_admin(app, tmp_path):
    admin = login(app, "admin", "secret")
    assert 'data-theme="auto"' in admin.get("/reminders").get_data(as_text=True)
    admin.post("/theme", data={"_csrf": admin.csrf, "theme": "dark", "next": "/reminders"})
    assert 'data-theme="dark"' in admin.get("/reminders").get_data(as_text=True)     # built-in admin
    assert admin.post("/theme", data={"_csrf": admin.csrf, "theme": "pink"}).status_code == 400

    make_user(admin, "ro", "readonly", [])
    ro = login(app, "ro", "password1")
    assert 'data-theme="auto"' in ro.get("/account").get_data(as_text=True)
    ro.post("/theme", data={"_csrf": ro.csrf, "theme": "light"})
    assert UserStore(tmp_path / "users.json").get("ro")["theme"] == "light"
    admin.post("/users/ro", data={"_csrf": admin.csrf, "username": "ro", "role": "readonly", "active": "on",
                                  "theme": "dark"})
    assert 'data-theme="dark"' in ro.get("/account").get_data(as_text=True)
    # the built-in admin's choice survives saving users
    assert json.loads((tmp_path / "users.json").read_text(encoding="utf-8"))["builtin"]["theme"] == "dark"


# ------------------------------------------------------------------ wording of the days left
@pytest.fixture
def reset_wording():
    yield
    rm.set_wording(None)


def test_own_wording_of_the_days_left(reset_wording):
    assert rm.status_text(5) == "noch 5 Tage" and rm.status_text(-1) == "seit 1 Tag überfällig"
    own = rm.set_wording({**rm.wording_english(), "status_today": "  due   today ", "unknown": "x",
                          "subject_day": "Noch 1 Tag"})          # same as built-in -> not stored
    assert "unknown" not in own and "subject_day" not in own and own["status_today"] == "due today"
    assert [rm.status_text(n) for n in (5, 1, 0, -1, -3)] == \
        ["5 days left", "1 day left", "due today", "overdue by 1 day", "overdue by 3 days"]
    assert rm.subject(entry(), TODAY) == "Zertifikat [10 days left]"
    assert rm.subject(entry(target=(TODAY + timedelta(days=1)).isoformat()), TODAY) == "Zertifikat [Noch 1 Tag]"
    assert rm.subject(entry(target=(TODAY - timedelta(days=4)).isoformat()), TODAY) == "Zertifikat [Overdue by 4 days]"
    assert rm.subject(entry(subject="{name}: {status}"), TODAY) == "Zertifikat: 10 days left"
    assert "10 days left" in rm.render_body(entry(body="{status}"), TODAY)
    assert rm.default_subject_hint() == "{name} [N days left]"
    rm.set_wording({"status_days": ""})                          # empty = built-in
    assert rm.status_text(5) == "noch 5 Tage" and not rm.wording_custom()


def test_wording_is_saved_in_the_settings_and_used_everywhere(app, tmp_path, reset_wording):
    admin = login(app, "admin", "secret")
    page = admin.get("/settings").get_data(as_text=True)
    assert 'id="reminder-wording"' in page and 'placeholder="noch {n} Tage"' in page and "built-in (German)" in page
    r = admin.post("/settings/reminder-wording", data={"_csrf": admin.csrf, "action": "save", **rm.wording_english()})
    assert r.status_code == 302 and r.headers["Location"].endswith("#reminder-wording")
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_wording"]
    assert saved["status_days"] == "{n} days left" and saved["subject_overdue_days"] == "Overdue by {n} days"
    assert rm.status_text(2) == "2 days left"
    new = admin.get("/reminders/new").get_data(as_text=True)
    assert "N days left" in admin.get("/reminders/templates/new").get_data(as_text=True)
    assert "days left" in new                                                      # data-wording for the preview
    admin.post("/reminders/new", data=form(admin, name="Worded"))
    e = next(x for x in reminders(tmp_path) if x["name"] == "Worded")
    assert "Worded [20 days left]" in admin.get(f"/reminders/{e['id']}").get_data(as_text=True)

    create_app(tmp_path / "config.yaml")                         # restart: wording is read again from settings.json
    assert rm.status_text(0) == "due today"
    admin.post("/settings/reminder-wording", data={"_csrf": admin.csrf, "action": "reset"})
    assert "reminder_wording" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert rm.status_text(0) == "heute fällig"


def test_date_format_of_the_due_date(app, tmp_path, reset_wording):
    e = entry(body="{target}", subject="{name} bis {target}")
    assert rm.render_body(e, TODAY).strip() == "08.12.2026" and rm.subject(e, TODAY) == "Zertifikat bis 08.12.2026"
    rm.set_wording({"date_format": "%m/%d/%Y"})
    assert rm.render_body(e, TODAY).strip() == "12/08/2026" and rm.subject(e, TODAY) == "Zertifikat bis 12/08/2026"
    assert rm.set_wording({"date_format": "%A %H"}) == {}          # only the offered formats
    assert rm.render_body(e, TODAY).strip() == "08.12.2026"

    admin = login(app, "admin", "secret")
    page = admin.get("/settings").get_data(as_text=True)
    assert '<option value="%Y-%m-%d" >2026-12-31 – YYYY-MM-DD (ISO 8601)</option>' in page
    admin.post("/settings/reminder-wording", data={"_csrf": admin.csrf, "action": "save", "date_format": "%Y-%m-%d"})
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_wording"] == \
        {"date_format": "%Y-%m-%d"}
    assert rm.render_body(e, TODAY).strip() == "2026-12-08"
    assert '"date_format": "%Y-%m-%d"' in admin.get("/reminders/new").get_data(as_text=True).replace("&#34;", '"')


# ------------------------------------------------ default instructions (fallback)
def test_default_instructions_only_when_the_reminder_has_none(app, tmp_path):
    try:
        assert rm.render_body(entry(body="I: {instructions}"), TODAY) == "I:\n"
        rm.set_default_instructions("  Keine ")
        assert rm.render_body(entry(body="I: {instructions}"), TODAY) == "I: Keine\n"                   # empty -> default
        assert rm.render_body(entry(body="I: {instructions}", instructions="Portal X"), TODAY) == "I: Portal X\n"
        assert "<p>I: Keine</p>" in rm.render_html(entry(body="I: {instructions}", format="markdown"), TODAY)
    finally:
        rm.set_default_instructions(None)

    admin = login(app, "admin", "secret")
    std = app.config["STD_TEMPLATE"]
    r = admin.post("/settings/reminder-template", data={"_csrf": admin.csrf, "template_id": std,
                                                         "instructions": "Keine"})
    assert r.status_code == 302
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_default_instructions"] == "Keine"
    assert ">Keine</textarea>" in admin.get("/settings").get_data(as_text=True)
    new = admin.get("/reminders/new").get_data(as_text=True)
    assert "></textarea>" in new and "default instructions from the settings" in new and "<code>Keine</code>" in new
    # the field stays empty in the reminder; the mail (preview) uses the default
    admin.post("/reminders/new", data=form(admin, name="Leer"))
    admin.post("/reminders/new", data=form(admin, name="Eigen", instructions="Portal X"))
    got = {e["name"]: e for e in reminders(tmp_path)}
    assert got["Leer"]["instructions"] == "" and got["Eigen"]["instructions"] == "Portal X"
    d = admin.post("/reminders/preview", data=form(admin, name="Leer")).get_json()
    assert d["body"].endswith("Keine\n")
    d = admin.post("/reminders/preview", data=form(admin, name="Eigen", instructions="Portal X")).get_json()
    assert d["body"].endswith("Portal X\n") and "Keine" not in d["body"]
    assert "default: Keine" in admin.get(f"/reminders/templates/{std}").get_data(as_text=True)
    # after a restart it is read again; empty removes it
    create_app(tmp_path / "config.yaml")
    assert rm.default_instructions() == "Keine"
    admin.post("/settings/reminder-template", data={"_csrf": admin.csrf, "template_id": std, "instructions": " "})
    assert "reminder_default_instructions" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert rm.default_instructions() == ""


def test_placeholder_max_length_in_reminders():
    e = entry(name="Zertifikat erneuern", customer="ACME <Holding> & Co", subject="{customer:6}: {name:10}",
              body="{name:10} – {customer:12}", instructions="Bei {customer:4} anrufen")
    assert rm.subject(e, TODAY) == "ACME…: Zertifika…"
    assert rm.render_body(e, TODAY) == "Zertifika… – ACME <Holdi…\n"
    html = rm.render_html({**e, "format": "markdown", "body": "{customer:12} / {instructions:8} / {instructions}"},
                          TODAY)
    assert "ACME &lt;Holdi… / Bei ACM… / Bei ACM… anrufen" in html            # cut as text, then escaped


def test_removed_recipient_disappears_everywhere(tmp_path):
    path = tmp_path / "reminders.json"
    e = rm.normalize_entry({"id": "r1", "mailbox": "a@x.de", "name": "N", "recipient_ids": ["x", "y"],
                            "escalate_after": 2, "escalate_ids": ["x"], "done_notify_ids": ["x", "y"]})
    rm.save(path, {"entries": [e]})
    assert rm.remove_recipient(path, "x") == 1
    e = rm.load(path)["entries"][0]
    assert e["recipient_ids"] == ["y"] and e["escalate_ids"] == [] and e["done_notify_ids"] == ["y"]
    assert rm.remove_recipient(path, "x") == 0
