"""Reminder templates: visibility (only me / chosen users / all), who may edit, template picker in the reminder form."""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import reminder_templates as rt  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


# ------------------------------------------------------------------ store
def tpl(**kw):
    return rt.normalize({"name": "T", "body": "Hallo {name}", "format": "markdown", "owner": "anna", **kw})


def test_visibility_rules():
    private = tpl(visibility="private")
    some = tpl(visibility="users", users=["Ben", "carl"])
    everyone = tpl(visibility="all")
    assert rt.visible_to(private, "anna") and rt.visible_to(private, "ANNA")          # owner
    assert not rt.visible_to(private, "ben") and rt.visible_to(private, "ben", admin=True)
    assert rt.visible_to(some, "ben") and rt.visible_to(some, "Carl") and not rt.visible_to(some, "dora")
    assert rt.visible_to(everyone, "dora")
    assert rt.editable_by(everyone, "anna") and not rt.editable_by(everyone, "dora")
    assert rt.editable_by(everyone, "dora", admin=True)
    assert tpl(visibility="all", users=["x"])["users"] == []                           # users only for "users"
    assert tpl(visibility="weird")["visibility"] == "private"


def test_validation_and_store(tmp_path):
    assert rt.validate(tpl()) == []
    p = rt.validate(tpl(name="", body=" ", format="rtf", visibility="users"))
    assert len(p) == 4
    path = tmp_path / rt.FILE_NAME
    t = rt.upsert(path, tpl())
    assert t["created"] and t["updated"]
    t2 = rt.upsert(path, {**t, "name": "Renamed"})
    assert t2["created"] == t["created"] and [x["name"] for x in rt.load(path)] == ["Renamed"]
    assert rt.delete(path, t["id"]) and rt.load(path) == [] and not rt.delete(path, t["id"])


# ------------------------------------------------------------------ web UI
@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, b@x.de]\n", encoding="utf-8")
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    return a


def login(app, user, pw):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"username": user, "password": pw, "_csrf": token})
    assert r.status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def make_user(admin, name, role, mailboxes=("a@x.de",)):
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": name, "role": role, "active": "on",
                                       "mailboxes": list(mailboxes), "password": "password1",
                                       "password2": "password1"})
    assert r.status_code == 302


def save_tpl(c, **kw):
    data = {"_csrf": c.csrf, "tpl_name": "Zertifikat", "body": "**{name}** – {status}", "format": "markdown",
            "visibility": "private", **kw}
    return c.post(kw.pop("_url", "/reminders/templates/new"), data=data)


def templates(tmp_path):
    return {t["name"]: t for t in rt.load(tmp_path / rt.FILE_NAME)}


@pytest.fixture
def people(app):
    admin = login(app, "admin", "secret")
    for name, role in (("anna", "poweruser"), ("ben", "poweruser"), ("carl", "poweruser"), ("ro", "readonly")):
        make_user(admin, name, role)
    return {"admin": admin, **{n: login(app, n, "password1") for n in ("anna", "ben", "carl", "ro")}}


def test_visibility_in_the_web_ui(people, tmp_path):
    anna, ben, carl = people["anna"], people["ben"], people["carl"]
    assert save_tpl(anna, tpl_name="Private").status_code == 302
    assert save_tpl(anna, tpl_name="For Ben", visibility="users", users=["ben"]).status_code == 302
    assert save_tpl(anna, tpl_name="For all", visibility="all").status_code == 302
    t = templates(tmp_path)
    assert t["Private"]["owner"] == "anna" and t["For Ben"]["users"] == ["ben"]

    page = lambda c: c.get("/reminders/templates").get_data(as_text=True)
    assert all(n in page(anna) for n in ("Private", "For Ben", "For all"))
    assert "For Ben" in page(ben) and "For all" in page(ben) and "Private" not in page(ben)
    assert "For Ben" not in page(carl) and "For all" in page(carl)
    assert all(n in page(people["admin"]) for n in ("Private", "For Ben", "For all"))   # admins see everything

    # not visible -> 404; visible but not own -> read-only view, saving/deleting forbidden
    assert carl.get(f"/reminders/templates/{t['Private']['id']}").status_code == 404
    view = ben.get(f"/reminders/templates/{t['For Ben']['id']}").get_data(as_text=True)
    assert "belongs to anna" in view and '<fieldset class="plain" disabled>' in view
    assert save_tpl(ben, _url=f"/reminders/templates/{t['For Ben']['id']}", tpl_name="hacked").status_code == 403
    assert ben.post(f"/reminders/templates/{t['For all']['id']}/delete", data={"_csrf": ben.csrf}).status_code == 403
    # ... but ben may duplicate it – the copy is his own
    copy = ben.get(f"/reminders/templates/new?copy={t['For Ben']['id']}").get_data(as_text=True)
    assert 'value="For Ben (copy)"' in copy
    # admins may change foreign templates; the owner stays
    r = save_tpl(people["admin"], _url=f"/reminders/templates/{t['For all']['id']}", tpl_name="For all v2",
                 visibility="all")
    assert r.status_code == 302 and templates(tmp_path)["For all v2"]["owner"] == "anna"
    # "chosen users" needs at least one user; same name twice for one owner is refused
    assert save_tpl(anna, tpl_name="X", visibility="users").status_code == 400
    assert save_tpl(anna, tpl_name="private").status_code == 400
    assert anna.post(f"/reminders/templates/{t['Private']['id']}/delete", data={"_csrf": anna.csrf}).status_code == 302
    assert "Private" not in templates(tmp_path)


def test_readonly_users_have_no_templates(people):
    ro = people["ro"]
    assert ro.get("/reminders/templates").status_code == 403
    assert ro.get("/reminders/templates/new").status_code == 403
    assert save_tpl(ro).status_code == 403


def test_template_picker_in_reminder_form_shows_only_usable_templates(people, tmp_path):
    anna, ben = people["anna"], people["ben"]
    save_tpl(anna, tpl_name="Anna private", body="secret <b>text</b>")
    save_tpl(anna, tpl_name="Shared", visibility="all", body="Bitte {name} erledigen", format="text")
    form = ben.get("/reminders/new").get_data(as_text=True)
    data = json.loads(re.search(r'<script type="application/json" id="tpl-data">(.*?)</script>', form, re.S).group(1))
    # "Standard" (created on the first start, available to all) and anna's shared one – not her private one
    assert [t["name"] for t in data] == ["Shared", "Standard"] and data[0]["format"] == "text"
    assert 'id="template-select"' in form and "Anna private" not in form
    own = anna.get("/reminders/new").get_data(as_text=True)
    raw = re.search(r'id="tpl-data">(.*?)</script>', own, re.S).group(1)
    assert "<b>" not in raw and "Anna private" in raw                     # HTML inside JSON is escaped


def test_template_preview_uses_example_values(people):
    anna = people["anna"]
    form = anna.get("/reminders/templates/new").get_data(as_text=True)
    hidden = dict(re.findall(r'<input type="hidden" name="(name|target|span|mailbox|recipients)" value="([^"]*)"', form))
    r = anna.post("/reminders/preview", data={"_csrf": anna.csrf, **hidden, "tpl_name": "Z", "format": "markdown",
                                              "body": "**{name}** – {status}"})
    d = r.get_json()
    assert r.status_code == 200 and d["html"] and "<strong>Example reminder</strong> – noch 10 Tage" in d["body"]


# ------------------------------------------------- template link and bulk update (2.22)
from mailrouter import recipients as rc  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402


def put_reminders(tmp_path, *entries):
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [rm.normalize_entry({"target": "2099-01-01", **x}) for x in entries]})


def reminders(tmp_path):
    return {e["name"]: e for e in rm.load(tmp_path / rm.FILE_NAME)["entries"]}


def test_template_subject_is_stored_and_offered(people, tmp_path):
    anna = people["anna"]
    assert save_tpl(anna, tpl_name="Cert", subject="  Zertifikat   {name} ").status_code == 302
    t = templates(tmp_path)["Cert"]
    assert t["subject"] == "Zertifikat {name}"
    copy = anna.get(f"/reminders/templates/new?copy={t['id']}").get_data(as_text=True)
    assert 'value="Zertifikat {name}"' in copy
    form = anna.get("/reminders/new").get_data(as_text=True)
    data = json.loads(re.search(r'id="tpl-data">(.*?)</script>', form, re.S).group(1))
    assert data[0]["subject"] == "Zertifikat {name}"
    assert '<select name="template_id" id="template-select" required>' in form


def test_reminder_remembers_its_template(people, tmp_path):
    anna, ben = people["anna"], people["ben"]
    save_tpl(anna, tpl_name="Cert", subject="S")
    save_tpl(anna, tpl_name="Secret")
    tid, secret = templates(tmp_path)["Cert"]["id"], templates(tmp_path)["Secret"]["id"]
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "it@x.de", "name": "IT Team", "visibility": "all"}])
    base = {"_csrf": anna.csrf, "name": "R1", "mailbox": "a@x.de", "target": "2099-01-01", "span": "30",
            "send_time": "08:00", "start": "30", "step_before": ["30"], "step_every": ["7"],
            "instructions": "nur für R1", "active": "on", "recipient_ids": "r1"}
    r = anna.post("/reminders/new", data={**base, "template_id": tid})
    assert r.status_code == 302, r.get_data(as_text=True)
    e = reminders(tmp_path)["R1"]
    assert e["template_id"] == tid and e["instructions"] == "nur für R1"
    page = anna.get(f"/reminders/{e['id']}").get_data(as_text=True)
    assert f'<option value="{tid}" selected>Cert' in page and "Open the chosen template" in page
    # a template is required, and a template the user may not use cannot be chosen
    r = anna.post("/reminders/new", data={**base, "name": "R0", "template_id": ""})
    assert r.status_code == 400 and "no template chosen" in r.get_data(as_text=True)
    r = ben.post("/reminders/new", data={**base, "_csrf": ben.csrf, "name": "R2", "template_id": secret})
    assert r.status_code == 400 and "R2" not in reminders(tmp_path)


def test_changed_template_changes_all_its_reminders_and_cannot_be_deleted_while_used(people, tmp_path):
    from datetime import date
    anna, admin = people["anna"], people["admin"]
    save_tpl(anna, tpl_name="Cert", subject="New {name}", body="Text: {instructions}", format="text", visibility="all")
    t = templates(tmp_path)["Cert"]
    put_reminders(tmp_path,
                  {"name": "A", "mailbox": "a@x.de", "template_id": t["id"], "instructions": "A {customer}",
                   "customer": "ACME"},
                  {"name": "B", "mailbox": "b@x.de", "template_id": t["id"]},
                  {"name": "C", "mailbox": "a@x.de", "template_id": ""})
    mail = lambda e: rm.render_body(rm.resolve(e, rm.templates_index(tmp_path / rm.FILE_NAME)), date(2098, 12, 1))
    subj = lambda e: rm.subject(rm.resolve(e, rm.templates_index(tmp_path / rm.FILE_NAME)), date(2098, 12, 1))
    a = reminders(tmp_path)["A"]
    assert mail(a) == "Text: A ACME\n" and subj(a) == "New A"
    page = anna.get(f"/reminders/templates/{t['id']}").get_data(as_text=True)
    assert 'id="linked"' in page and ">A</a>" in page and ">B</a>" not in page   # anna can't see b@x.de
    assert "A ACME" not in page and "A {customer}" in page and "Update" not in page and "apply right away" in page
    assert anna.post(f"/reminders/templates/{t['id']}/apply", data={"_csrf": anna.csrf}).status_code in (404, 405)
    # changing the template changes the next mail of every reminder based on it
    r = save_tpl(admin, _url=f"/reminders/templates/{t['id']}", tpl_name="Cert", subject="V2 {name}",
                 body="V2 – {instructions}", format="text", visibility="all")
    assert r.status_code == 302
    got = reminders(tmp_path)
    assert mail(got["A"]) == "V2 – A ACME\n" and subj(got["B"]) == "V2 B" and "subject" not in got["A"]
    # a template in use cannot be deleted
    r = anna.post(f"/reminders/templates/{t['id']}/delete", data={"_csrf": anna.csrf}, follow_redirects=True)
    assert "is used by 2 reminders" in r.get_data(as_text=True) and "Cert" in templates(tmp_path)
    put_reminders(tmp_path, {"name": "C", "mailbox": "a@x.de", "template_id": ""})
    assert anna.post(f"/reminders/templates/{t['id']}/delete", data={"_csrf": anna.csrf}).status_code == 302
    assert "Cert" not in templates(tmp_path)
    # the list shows how many reminders use a template
    std = templates(tmp_path)["Standard"]
    put_reminders(tmp_path, {"name": "D", "mailbox": "a@x.de", "template_id": std["id"]})
    assert f"/reminders/templates/{std['id']}#linked" in anna.get("/reminders/templates").get_data(as_text=True)


def test_switch_to_templates_in_3_0(tmp_path, monkeypatch):
    """Reminders with an own text identical to their template keep it; all others need a template (manual);
    the former default text of the settings becomes the template "Standard"."""
    import json
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de]\n", encoding="utf-8")
    (tmp_path / "settings.json").write_text(json.dumps({"reminder_default": {
        "subject": "Def {name}", "body": "Default text", "format": "markdown"}}), encoding="utf-8")
    rt.save(tmp_path / rt.FILE_NAME, [{"id": "t1", "name": "Cert", "subject": "S", "body": "Same text\n",
                                       "format": "text", "owner": "anna", "visibility": "all"}])
    rc.save(tmp_path / rc.FILE_NAME, [{"id": "r1", "email": "it@x.de", "name": "IT Team", "visibility": "all"}])
    old = {"mailbox": "a@x.de", "target": "2099-01-01", "span": 30, "recipient_ids": ["r1"], "start": 30,
           "steps": [{"before": 30, "every": 7}]}
    (tmp_path / rm.FILE_NAME).write_text(json.dumps({"version": 2, "entries": [
        {**old, "id": "x", "name": "Same", "subject": "S", "body": "Same text", "format": "text", "template_id": "t1"},
        {**old, "id": "y", "name": "Differs", "subject": "S", "body": "Own text", "format": "text", "template_id": "t1"},
        {**old, "id": "z", "name": "Free", "subject": "", "body": "Free text", "format": "markdown"}]}),
        encoding="utf-8")
    app = create_app(tmp_path / "config.yaml")
    app.config["TESTING"] = True

    settings = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    std = templates(tmp_path)["Standard"]
    assert (std["subject"], std["body"], std["format"], std["visibility"]) == ("Def {name}", "Default text",
                                                                               "markdown", "all")
    assert settings["reminder_default_template"] == std["id"] and "reminder_default" not in settings
    raw = json.loads((tmp_path / rm.FILE_NAME).read_text(encoding="utf-8"))
    assert raw["version"] == 3 and all("body" not in e for e in raw["entries"])
    got = reminders(tmp_path)
    assert got["Same"]["template_id"] == "t1" and got["Same"]["legacy"] is None
    assert got["Differs"]["template_id"] == "" and got["Differs"]["legacy"]["body"] == "Own text"
    assert got["Differs"]["legacy"]["template_id"] == "t1"
    assert got["Free"]["template_id"] == "" and got["Free"]["legacy"]["format"] == "markdown"

    admin = login(app, "admin", "secret")
    page = admin.get("/reminders").get_data(as_text=True)
    assert page.count("no template chosen") == 2
    form = admin.get("/reminders/y").get_data(as_text=True)
    assert 'id="legacy-text"' in form and "Own text" in form and "/reminders/templates/t1" in form
    r = admin.post("/reminders/y", data={"_csrf": admin.csrf, "name": "Differs", "mailbox": "a@x.de",
                                         "target": "2099-01-01", "span": "30", "send_time": "08:00", "start": "30",
                                         "step_before": ["30"], "step_every": ["7"], "recipient_ids": "r1",
                                         "active": "on", "template_id": "t1", "instructions": "Own text"})
    assert r.status_code == 302
    got = reminders(tmp_path)["Differs"]
    assert got["template_id"] == "t1" and got["legacy"] is None and got["instructions"] == "Own text"
    assert "template" in got["history"][0]["text"] and "instructions" in got["history"][0]["text"]
    # a second start changes nothing
    create_app(tmp_path / "config.yaml")
    assert [t["name"] for t in rt.load(tmp_path / rt.FILE_NAME)].count("Standard") == 1
    assert reminders(tmp_path)["Differs"]["template_id"] == "t1"
