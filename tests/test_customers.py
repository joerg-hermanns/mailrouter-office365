"""Customer list for reminders: kept by administrators, used by everybody; {customer} placeholder."""
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import customers as cs  # noqa: E402
from mailrouter import reminder_templates as rt  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


def test_placeholder_customer_in_text_and_html():
    e = rm.normalize_entry({"mailbox": "a@x.de", "name": "Wartung", "customer": "  ACME   <Ltd> ",
                            "target": (date(2026, 11, 29) + timedelta(days=3)).isoformat(), "span": 30,
                            "recipients": "a@x.de"})
    e.update(subject="", body="Kunde: {customer}", format="text")          # as rm.resolve() gives it
    assert e["customer"] == "ACME <Ltd>"                                    # spaces normalised
    assert rm.render_body(e, date(2026, 11, 29)) == "Kunde: ACME <Ltd>\n"
    html = rm.render_html({**e, "format": "markdown"}, date(2026, 11, 29))
    assert "Kunde: ACME &lt;Ltd&gt;" in html                                 # escaped in HTML mails
    assert "customer" in rm.PLACEHOLDERS


def test_store_validation_and_rename(tmp_path):
    path = tmp_path / cs.FILE_NAME
    acme, _ = cs.upsert(path, cs.normalize({"name": "ACME", "note": "No. 4711"}))
    assert cs.validate(cs.normalize({"name": "acme"}), cs.load(path)) == ["the customer “acme” already exists"]
    assert cs.validate(cs.normalize({"name": " "}), []) == ["the customer needs a name"]
    renamed, old = cs.upsert(path, {**acme, "name": "ACME Ltd"})
    assert old == "ACME" and [c["name"] for c in cs.load(path)] == ["ACME Ltd"]
    rpath = tmp_path / rm.FILE_NAME
    rm.save(rpath, {"entries": [rm.normalize_entry({"name": "A", "customer": "acme"}),
                                rm.normalize_entry({"name": "B", "customer": "Other"})]})
    assert rm.rename_customer(rpath, "ACME", "ACME Ltd") == 1
    assert [e["customer"] for e in rm.load(rpath)["entries"]] == ["ACME Ltd", "Other"]
    assert cs.delete(path, acme["id"])["name"] == "ACME Ltd" and cs.load(path) == []


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de]\n", encoding="utf-8")
    from mailrouter import recipients as rc
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "it@x.de", "name": "IT", "visibility": "all"}])
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    # the "Standard" template created on the first start (default for new reminders) – with a short test text
    std = rt.load(tmp_path / rt.FILE_NAME)[0]
    rt.upsert(tmp_path / rt.FILE_NAME, {**std, "body": "Für {customer}\n{instructions}"})
    a.config["STD_TEMPLATE"] = std["id"]
    return a


def login(app, user, pw):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": user, "password": pw, "_csrf": token}).status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def make_user(admin, name, role):
    assert admin.post("/users/new", data={"_csrf": admin.csrf, "username": name, "role": role, "active": "on",
                                          "mailboxes": ["a@x.de"], "password": "password1",
                                          "password2": "password1"}).status_code == 302


def reminder_form(c, **kw):
    target = (rm.today_local() + timedelta(days=20)).isoformat()
    return {"_csrf": c.csrf, "mailbox": "a@x.de", "name": "SSL", "target": target, "span": "20", "send_time": "08:00",
            "start": "30", "step_before": ["30", "14", "7", "", ""], "step_every": ["7", "3", "1", "", ""], 
            "recipient_ids": "r1", "template_id": c.application.config["STD_TEMPLATE"], "active": "on", **kw}


def test_admin_keeps_the_list_everybody_uses_it(app, tmp_path):
    admin = login(app, "admin", "secret")
    assert admin.post("/reminders/customers", data={"_csrf": admin.csrf, "name": "ACME", "note": "4711"}).status_code == 302
    assert admin.post("/reminders/customers", data={"_csrf": admin.csrf, "name": "acme"}).status_code == 400
    admin.post("/reminders/customers", data={"_csrf": admin.csrf, "name": "Globex"})
    make_user(admin, "pu", "poweruser")
    make_user(admin, "ro", "readonly")
    pu, ro = login(app, "pu", "password1"), login(app, "ro", "password1")

    # only administrators keep the list
    for c in (pu, ro):
        assert c.get("/reminders/customers").status_code == 403
        assert c.post("/reminders/customers", data={"_csrf": c.csrf, "name": "X"}).status_code == 403
    assert "Customers" not in re.search(r"<nav>(.*?)</nav>", pu.get("/reminders").get_data(as_text=True), re.S).group(1)

    # ... but power users pick from it (and can type any other name)
    form = pu.get("/reminders/new").get_data(as_text=True)
    assert '<datalist id="customer-list"><option value="ACME">4711</option><option value="Globex">' in form
    assert pu.post("/reminders/new", data=reminder_form(pu, customer="ACME")).status_code == 302
    assert pu.post("/reminders/new", data=reminder_form(pu, name="Free", customer="Not in list GmbH")).status_code == 302
    saved = {e["name"]: e for e in rm.load(tmp_path / rm.FILE_NAME)["entries"]}
    assert saved["SSL"]["customer"] == "ACME" and saved["Free"]["customer"] == "Not in list GmbH"
    page = ro.get("/reminders").get_data(as_text=True)
    assert "👤 <strong>ACME</strong>" in page and "acme" in re.search(r'data-search="([^"]*ssl[^"]*)"', page).group(1)

    # preview fills {customer}
    d = pu.post("/reminders/preview", data=reminder_form(pu, customer="ACME")).get_json()
    assert d["body"] == "Für ACME\n"

    # usage count, rename with reminders, delete keeps reminders
    lst = admin.get("/reminders/customers").get_data(as_text=True)
    acme = next(c for c in cs.load(tmp_path / cs.FILE_NAME) if c["name"] == "ACME")
    assert 'data-tags="used all"' in lst and 'data-tags="unused all"' in lst
    assert 'href="/reminders?customer=acme"' in lst                      # 3.33.1: opens the filtered list
    assert "1 reminder(s)" in admin.get(f"/reminders/customers/{acme['id']}").get_data(as_text=True)
    admin.post(f"/reminders/customers/{acme['id']}", data={"_csrf": admin.csrf, "name": "ACME Ltd", "note": "4711",
                                                           "rename_reminders": "on"})
    assert {e["name"]: e["customer"] for e in rm.load(tmp_path / rm.FILE_NAME)["entries"]}["SSL"] == "ACME Ltd"
    admin.post(f"/reminders/customers/{acme['id']}/delete", data={"_csrf": admin.csrf})
    assert [c["name"] for c in cs.load(tmp_path / cs.FILE_NAME)] == ["Globex"]
    assert {e["name"]: e["customer"] for e in rm.load(tmp_path / rm.FILE_NAME)["entries"]}["SSL"] == "ACME Ltd"


def test_admins_decide_who_may_pick_a_customer(app, tmp_path):
    assert cs.usable_by(cs.normalize({"name": "X", "visibility": "users", "users": ["Ben"]}), "ben")
    assert not cs.usable_by(cs.normalize({"name": "X", "visibility": "users"}), "ben")
    assert cs.usable_by(cs.normalize({"name": "X", "visibility": "users"}), "ben", admin=True)
    assert cs.normalize({"name": "Old"})["visibility"] == "all"               # entries from before: all users

    admin = login(app, "admin", "secret")
    make_user(admin, "pu", "poweruser")
    make_user(admin, "pu2", "poweruser")
    admin.post("/reminders/customers", data={"_csrf": admin.csrf, "name": "Public"})
    r = admin.post("/reminders/customers", data={"_csrf": admin.csrf, "name": "Private", "visibility": "users"})
    priv = next(c for c in cs.load(tmp_path / cs.FILE_NAME) if c["name"] == "Private")
    assert r.headers["Location"].endswith(f"/reminders/customers/{priv['id']}")   # straight to choosing users
    edit = admin.get(r.headers["Location"]).get_data(as_text=True)
    assert 'name="users" value="pu"' in edit and "only administrators may pick" in edit
    admin.post(f"/reminders/customers/{priv['id']}", data={"_csrf": admin.csrf, "name": "Private", "note": "",
                                                           "visibility": "users", "users": ["pu"]})
    assert next(c for c in cs.load(tmp_path / cs.FILE_NAME) if c["name"] == "Private")["users"] == ["pu"]
    lst = admin.get("/reminders/customers").get_data(as_text=True)
    assert "1 user" in lst and 'value="tag:users"' in lst

    datalist = lambda c: re.search(r'<datalist id="customer-list">(.*?)</datalist>',
                                   c.get("/reminders/new").get_data(as_text=True), re.S).group(1)
    assert "Private" in datalist(login(app, "pu", "password1")) and "Public" in datalist(login(app, "pu", "password1"))
    assert "Private" not in datalist(login(app, "pu2", "password1")) and "Public" in datalist(login(app, "pu2", "password1"))
    assert "Private" in datalist(admin)


def test_template_preview_has_example_customer(app):
    admin = login(app, "admin", "secret")
    form = admin.get("/reminders/templates/new").get_data(as_text=True)
    assert 'name="customer" value="Example Customer Ltd"' in form and "{customer}" in form


# ------------------------------------------------------------------ 3.32.0: contact person, done notification
def test_contact_fields_are_placeholders(tmp_path):
    cs.upsert(tmp_path / cs.FILE_NAME, cs.normalize({"name": "ACME", "first_name": "Erika", "last_name": "Muster",
                                                     "position": "  Leitung   IT ", "phone": "0202 123",
                                                     "mobile": "0170 456", "email": "erika@acme.de"}))
    assert cs.validate(cs.normalize({"name": "X", "email": "nope"}), []) == ["not a valid e-mail address: nope"]
    e = rm.normalize_entry({"mailbox": "a@x.de", "name": "Wartung", "customer": "acme", "target": "2030-01-01"})
    e.update(subject="", format="text", body="{customer_firstname} {customer_lastname}, {customer_position}, "
                                             "{customer_phone} / {customer_mobile} / {customer_email}")
    assert rm.render_body(rm.with_customer(e, tmp_path / rm.FILE_NAME), date(2029, 12, 1)) == \
        "Erika Muster, Leitung IT, 0202 123 / 0170 456 / erika@acme.de\n"
    free = rm.with_customer({**e, "customer": "Unbekannt"}, tmp_path / rm.FILE_NAME)      # not in the list: empty
    assert rm.render_body(free, date(2029, 12, 1)) == ", ,  /  /\n"
    assert {"customer_firstname", "customer_email"} <= set(rm.PLACEHOLDERS) and "customer_info" not in rm.normalize_entry(free)


def test_customer_form_saves_contact_fields(app, tmp_path):
    admin = login(app, "admin", "secret")
    r = admin.post("/reminders/customers", data={"_csrf": admin.csrf, "name": "ACME"})
    assert r.status_code == 302 and "/reminders/customers/" in r.headers["Location"]       # straight to the details
    cid = cs.load(tmp_path / cs.FILE_NAME)[0]["id"]
    assert 'name="first_name"' in admin.get(f"/reminders/customers/{cid}").get_data(as_text=True)
    assert admin.post(f"/reminders/customers/{cid}", data={"_csrf": admin.csrf, "name": "ACME", "visibility": "all",
                                                           "first_name": "Erika", "last_name": "Muster",
                                                           "email": "erika@acme.de"}).status_code == 302
    c = cs.load(tmp_path / cs.FILE_NAME)[0]
    assert (c["first_name"], c["last_name"], c["email"], c["phone"]) == ("Erika", "Muster", "erika@acme.de", "")
    assert "Erika Muster" in admin.get("/reminders/customers").get_data(as_text=True)


def test_interval_is_independent_and_done_notification(app, tmp_path):
    admin = login(app, "admin", "secret")
    target = (rm.today_local() + timedelta(days=5)).isoformat()
    assert admin.post("/reminders/new", data=reminder_form(admin, target=target, span="365", customer="ACME",
                                                           done_notify_ids="r1", done_subject="Erledigt: {name}",
                                                           done_body=rm.DEFAULT_DONE_BODY)).status_code == 302
    e = rm.load(tmp_path / rm.FILE_NAME)["entries"][0]
    assert e["target"] == target and e["span"] == 365                    # the interval is not the days left
    assert e["done_notify_ids"] == ["r1"] and e["done_body"] == "" and e["done_subject"] == ""   # built-in = empty
    # no background service in the test app: "Done" works, the notification is reported as not sent
    r = admin.post(f"/reminders/{e['id']}/done", data={"_csrf": admin.csrf}, follow_redirects=True)
    assert "done notification was not sent" in r.get_data(as_text=True)
    assert rm.load(tmp_path / rm.FILE_NAME)["entries"][0]["target"] == \
        (rm.today_local() + timedelta(days=365)).isoformat()


def test_done_notification_mail(tmp_path):
    from datetime import datetime
    from mailrouter import recipients as rc
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "boss@x.de", "name": "Chefin", "visibility": "all"},
                                      {"id": "r2", "email": "off@x.de", "name": "Off", "visibility": "all",
                                       "active": False}])
    cs.upsert(tmp_path / cs.FILE_NAME, cs.normalize({"name": "ACME", "first_name": "Erika"}))
    path = tmp_path / rm.FILE_NAME
    e = rm.normalize_entry({"id": "e1", "mailbox": "a@x.de", "name": "SSL", "customer": "ACME", "target": "2026-12-10",
                            "span": 365, "done_notify_ids": ["r1", "r2"],
                            "done_body": "Hallo {username}: {done_by} hat {name} für {customer_firstname} erledigt "
                                         "({old_target}, {old_status}) – neu {target}"})
    rm.save(path, {"entries": [e]})
    now = datetime(2026, 12, 15, 10, 30).astimezone()
    old = e["target"]
    rm.mark_done(e, now.date(), "anna")

    class G:
        sent = []

        def send_mail(self, to, subject, body, html=False, sender=None):
            self.sent.append((sender, tuple(to), subject, body, html))
    svc = rm.ReminderService(G(), None, path, ["a@x.de"], base_url="",
                             recipients=lambda: rc.index(rc.load(tmp_path / rc.FILE_NAME)))
    sent, error = svc.send_done_notice(e, old, "Anna Beispiel", "anna", now=now)
    assert sent == ["boss@x.de"] and error is None                       # inactive recipients get nothing
    assert G.sent == [("a@x.de", ("boss@x.de",), "Erledigt: SSL",
                       "Hallo Chefin: Anna Beispiel hat SSL für Erika erledigt (10.12.2026, seit 5 Tagen überfällig)"
                       " – neu 15.12.2027\n", False)]
    assert rm.load(path)["entries"][0]["history"][0]["event"] == "notified"
    subj, body = rm.done_notice({**e, "done_body": ""}, old, "Anna", now, now.date(), "Chefin")
    assert "Anna hat die Aufgabe „SSL“ am 15.12.2026 10:30 als erledigt markiert" in body   # built-in text
    assert rm.ReminderService(G(), None, path, ["a@x.de"], recipients=lambda: {}).send_done_notice(e, old, "x") == ([], None)


# ------------------------------------------------------------------ 3.33.0: recipients see their reminders
def test_recipients_see_their_reminders_read_only_and_may_mark_done(app, tmp_path):
    from mailrouter import recipients as rc
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "it@x.de", "name": "IT", "visibility": "all"},
                                      {"id": "r2", "email": "Erika@X.de", "name": "Erika", "visibility": "all"}])
    admin = login(app, "admin", "secret")
    for name in ("erika@x.de", "otto@x.de"):              # no mailbox at all, only a login
        assert admin.post("/users/new", data={"_csrf": admin.csrf, "username": name, "role": "readonly",
                                              "active": "on", "password": "password1",
                                              "password2": "password1"}).status_code == 302
    admin.post("/reminders/new", data=reminder_form(admin, name="Mine", recipient_ids=["r1", "r2"]))
    admin.post("/reminders/new", data=reminder_form(admin, name="Other", recipient_ids=["r1"]))
    ids = {e["name"]: e["id"] for e in rm.load(tmp_path / rm.FILE_NAME)["entries"]}
    erika, otto = login(app, "erika@x.de", "password1"), login(app, "otto@x.de", "password1")
    page = erika.get("/reminders").get_data(as_text=True)
    assert "Mine" in page and "Other" not in page and "where you are a recipient" in page
    assert "✉ Send now" not in page                                     # read-only: no sending, no editing
    form = erika.get(f"/reminders/{ids['Mine']}").get_data(as_text=True)
    assert "Read-only" in form and "send-form" not in form
    assert erika.get(f"/reminders/{ids['Other']}").status_code == 404
    assert erika.post(f"/reminders/{ids['Mine']}", data=reminder_form(erika, name="Changed")).status_code == 403
    for op in ("send", "toggle", "delete"):
        assert erika.post(f"/reminders/{ids['Mine']}/{op}", data={"_csrf": erika.csrf}).status_code == 403
    assert erika.post(f"/reminders/{ids['Mine']}/done", data={"_csrf": erika.csrf}).status_code == 302
    mine = next(e for e in rm.load(tmp_path / rm.FILE_NAME)["entries"] if e["name"] == "Mine")
    assert mine["done_by"] == "erika@x.de" and mine["target"] == (rm.today_local() + timedelta(days=20)).isoformat()
    assert "Mine" in erika.get("/reminders/calendar.ics").get_data(as_text=True)
    assert "Mine" not in otto.get("/reminders").get_data(as_text=True)  # not a recipient: sees nothing
    assert otto.get(f"/reminders/{ids['Mine']}").status_code == 404
    # editors get "Send now" in the list and in the form; from the form it returns to the form
    assert "✉ Send now" in admin.get("/reminders").get_data(as_text=True)
    assert 'id="send-form"' in admin.get(f"/reminders/{ids['Mine']}").get_data(as_text=True)
    r = admin.post(f"/reminders/{ids['Mine']}/send", data={"_csrf": admin.csrf, "back": "form"})
    assert r.headers["Location"].endswith(f"/reminders/{ids['Mine']}")
