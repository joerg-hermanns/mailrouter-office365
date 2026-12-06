"""Mail recipients for reminders: kept by administrators, usable by all or chosen users, active/inactive."""
import re
import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import recipients as rc  # noqa: E402
from mailrouter import reminder_templates as rt  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


def test_store_rules(tmp_path):
    r = rc.normalize({"email": "a@x.de", "name": " Anna   M ", "visibility": "users", "users": ["ben", "Carl"]})
    assert r["name"] == "Anna M" and r["active"] is True
    assert rc.usable_by(r, "ben") and rc.usable_by(r, "CARL") and not rc.usable_by(r, "dora")
    assert rc.usable_by(r, "dora", admin=True)
    assert not rc.usable_by({**r, "active": False}, "ben", admin=True)          # inactive: offered to nobody
    assert rc.normalize({"email": "a@x.de", "visibility": "all", "users": ["x"]})["users"] == []
    assert len(rc.validate(rc.normalize({"email": "nope", "name": ""}), [])) == 2
    path = tmp_path / rc.FILE_NAME
    saved = rc.upsert(path, r)
    assert rc.validate(rc.normalize({"email": "A@X.DE", "name": "x"}), rc.load(path)) == ["A@X.DE is already in the list"]
    assert rc.delete(path, saved["id"])["email"] == "a@x.de" and rc.load(path) == []


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de]\n", encoding="utf-8")
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    # the "Standard" template created on the first start (default for new reminders) – with a short test text
    std = rt.load(tmp_path / rt.FILE_NAME)[0]
    rt.upsert(tmp_path / rt.FILE_NAME, {**std, "body": "Hallo {username}\n{instructions}"})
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


def add(admin, email, name, **kw):
    return admin.post("/reminders/recipients/new", data={"_csrf": admin.csrf, "email": email, "name": name,
                                                          "active": "on", "visibility": "all", **kw})


def ids(tmp_path):
    return {r["name"]: r["id"] for r in rc.load(tmp_path / rc.FILE_NAME)}


def reminder_form(c, **kw):
    target = (rm.today_local() + timedelta(days=20)).isoformat()
    return {"_csrf": c.csrf, "mailbox": "a@x.de", "name": "SSL", "target": target, "span": "20", "send_time": "08:00",
            "start": "30", "step_before": ["30", "14", "7", "", ""], "step_every": ["7", "3", "1", "", ""], 
            "template_id": c.application.config["STD_TEMPLATE"], "active": "on", **kw}


@pytest.fixture
def setup(app, tmp_path):
    admin = login(app, "admin", "secret")
    make_user(admin, "pu", "poweruser")
    make_user(admin, "pu2", "poweruser")
    assert add(admin, "team@x.de", "Team").status_code == 302                              # all users
    assert add(admin, "boss@x.de", "Boss", visibility="users", users=["pu"]).status_code == 302
    assert add(admin, "gone@x.de", "Gone", active="").status_code == 302                  # inactive
    assert add(admin, "secret@x.de", "Secret", visibility="users").status_code == 302     # admins only
    return admin


def test_only_admins_keep_the_list(app, setup, tmp_path):
    admin = setup
    assert add(admin, "TEAM@x.de", "Dup").status_code == 400
    page = admin.get("/reminders/recipients").get_data(as_text=True)
    assert all(n in page for n in ("Team", "Boss", "Gone", "Secret")) and "administrators only" in page
    nav = re.search(r"<nav>(.*?)</nav>", page, re.S).group(1)
    assert "Mail recipients" in nav
    pu = login(app, "pu", "password1")
    assert pu.get("/reminders/recipients").status_code == 403
    assert add(pu, "x@x.de", "X").status_code == 403
    assert "Mail recipients" not in re.search(r"<nav>(.*?)</nav>", pu.get("/reminders").get_data(as_text=True), re.S).group(1)


def test_users_pick_only_active_recipients_available_to_them(app, setup, tmp_path):
    i = ids(tmp_path)
    pu, pu2 = login(app, "pu", "password1"), login(app, "pu2", "password1")
    form = pu.get("/reminders/new").get_data(as_text=True)
    assert "Team" in form and "Boss" in form and "Gone" not in form and "Secret" not in form
    form2 = pu2.get("/reminders/new").get_data(as_text=True)
    assert "Team" in form2 and "Boss" not in form2
    # pu2 cannot smuggle in a recipient that is not available to them
    assert pu2.post("/reminders/new", data=reminder_form(pu2, recipient_ids=[i["Boss"]])).status_code == 400
    assert pu.post("/reminders/new", data=reminder_form(pu, recipient_ids=[i["Team"], i["Boss"]])).status_code == 302
    e = rm.load(tmp_path / rm.FILE_NAME)["entries"][0]
    assert e["recipient_ids"] == [i["Team"], i["Boss"]]
    # pu2 edits it: Boss stays (shown locked), even though pu2 may not pick it
    view = pu2.get(f"/reminders/{e['id']}").get_data(as_text=True)
    assert "not available to you – stays" in view
    assert pu2.post(f"/reminders/{e['id']}", data=reminder_form(pu2, recipient_ids=[i["Team"]])).status_code == 302
    assert rm.load(tmp_path / rm.FILE_NAME)["entries"][0]["recipient_ids"] == [i["Team"], i["Boss"]]
    # pu removes Boss
    pu.post(f"/reminders/{e['id']}", data=reminder_form(pu, recipient_ids=[i["Team"]]))
    assert rm.load(tmp_path / rm.FILE_NAME)["entries"][0]["recipient_ids"] == [i["Team"]]
    # no recipient at all is refused
    assert pu.post("/reminders/new", data=reminder_form(pu, name="None")).status_code == 400


def test_change_and_delete_apply_to_reminders(app, setup, tmp_path):
    admin, i = setup, ids(tmp_path)
    admin.post("/reminders/new", data=reminder_form(admin, recipient_ids=[i["Team"], i["Boss"]]))
    e = rm.load(tmp_path / rm.FILE_NAME)["entries"][0]
    # rename / new address: the reminder follows (it refers to the id)
    admin.post(f"/reminders/recipients/{i['Team']}", data={"_csrf": admin.csrf, "email": "team-new@x.de",
                                                          "name": "Team Neu", "active": "on", "visibility": "all"})
    d = admin.post("/reminders/preview", data=reminder_form(admin, id=e["id"], recipient_ids=[i["Team"]])).get_json()
    assert d["to"] == "Team Neu <team-new@x.de>" and d["body"] == "Hallo Team Neu\n"
    # delete: removed from the reminder
    admin.post(f"/reminders/recipients/{i['Boss']}/delete", data={"_csrf": admin.csrf})
    assert rm.load(tmp_path / rm.FILE_NAME)["entries"][0]["recipient_ids"] == [i["Team"]]


def test_take_over_typed_in_addresses(app, setup, tmp_path):
    admin = setup
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [
        rm.normalize_entry({"id": "old", "mailbox": "a@x.de", "name": "Old", "target": "2030-01-01", "span": 30,
                            "recipients": "team@x.de, new@x.de", "created_by": "pu2"})]})
    page = admin.get("/reminders/recipients").get_data(as_text=True)
    assert "were typed directly into reminders" in page and "new@x.de" in page
    # the reminder form shows them as "not in the list" and keeps them when saved unchanged
    form = admin.get("/reminders/old").get_data(as_text=True)
    assert 'name="legacy_recipients" value="new@x.de" checked' in form and "not in the list" in form
    admin.post("/reminders/recipients/take-over", data={"_csrf": admin.csrf})
    e = rm.load(tmp_path / rm.FILE_NAME)["entries"][0]
    new = next(r for r in rc.load(tmp_path / rc.FILE_NAME) if r["email"] == "new@x.de")
    assert e["recipients"] == [] and e["recipient_ids"] == [ids(tmp_path)["Team"], new["id"]]
    assert new["visibility"] == "users" and new["users"] == ["pu2"]      # usable by whoever used it before
    assert "were typed directly" not in admin.get("/reminders/recipients").get_data(as_text=True)
