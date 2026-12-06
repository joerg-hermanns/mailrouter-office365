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
