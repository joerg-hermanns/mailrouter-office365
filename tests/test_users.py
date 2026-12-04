"""User management: administrators, power users and read-only users with assigned mailboxes."""
import io
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import state as st  # noqa: E402
from mailrouter.rules import new_entry, read_entries, save_entries  # noqa: E402
from mailrouter.users import UserStore  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, b@x.de]\n", encoding="utf-8")
    (tmp_path / "mailrouter.log").write_text(
        "2026-11-28 10:00:00,000 INFO    mailrouter.processor: [a@x.de] Rule 'A' matches 'Hi'\n"
        "2026-11-28 10:00:01,000 INFO    mailrouter.processor: [b@x.de] Rule 'B' matches 'Secret'\n"
        "2026-11-28 10:00:02,000 INFO    mailrouter.processor: Run finished\n", encoding="utf-8")
    save_entries(tmp_path / "rules.json", [
        {**new_entry(), "name": "Rule A", "mailbox": "a@x.de", "actions": ["move"], "target_folder": "Z", "priority": 1},
        {**new_entry(), "name": "Rule B", "mailbox": "b@x.de", "actions": ["move"], "target_folder": "Z", "priority": 2},
    ])
    s = st.StateStore(tmp_path / "mailrouter_state.sqlite")
    s.set("m-a", st.FAILED_MOVED, mailbox="a@x.de", subject="Mail for A")
    s.set("m-b", st.FAILED_MOVED, mailbox="b@x.de", subject="Mail for B")
    s.conn.close()
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    return a


def login(app, user, pw):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"username": user, "password": pw, "_csrf": token})
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    c.ok = r.status_code == 302
    return c


@pytest.fixture
def admin(app):
    return login(app, "admin", "secret")


def make_user(admin, name, role, mailboxes, pw="password1"):
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": name, "role": role, "active": "on",
                                       "mailboxes": mailboxes, "password": pw, "password2": pw})
    assert r.status_code == 302, r.get_data(as_text=True)


def rule_id(tmp_path, name):
    return next(e["id"] for e in read_entries(tmp_path / "rules.json") if e["name"] == name)


def test_admin_creates_users_and_they_can_log_in(app, admin, tmp_path):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    data = json.loads((tmp_path / "users.json").read_text())
    assert data["users"][0]["username"] == "pu" and data["users"][0]["mailboxes"] == ["a@x.de"]
    assert "password1" not in (tmp_path / "users.json").read_text()       # only the hash is stored
    assert "pu" in admin.get("/users").get_data(as_text=True)
    assert login(app, "pu", "password1").ok
    assert not login(app, "pu", "wrong-password").ok
    # the built-in name cannot be taken, short passwords are rejected
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": "admin", "role": "readonly",
                                       "password": "password1", "password2": "password1"})
    assert r.status_code == 400 and "built-in administrator" in r.get_data(as_text=True)
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": "x1", "role": "readonly",
                                       "password": "short", "password2": "short"})
    assert r.status_code == 400 and "at least 8" in r.get_data(as_text=True)


def test_poweruser_only_manages_rules_of_assigned_mailboxes(app, admin, tmp_path):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    page = pu.get("/rules").get_data(as_text=True)
    assert "Rule A" in page and "Rule B" not in page
    assert pu.get(f"/rules/{rule_id(tmp_path, 'Rule B')}").status_code == 404
    # own mailbox: create, toggle
    form = {"_csrf": pu.csrf, "name": "New A", "priority": "5", "active": "on", "senders": "*",
            "actions": ["move"], "target_folder": "Z", "mailbox": "a@x.de"}
    assert pu.post("/rules/new", data=form).status_code == 302
    assert pu.post(f"/rules/{rule_id(tmp_path, 'Rule A')}/toggle", data={"_csrf": pu.csrf}).status_code == 302
    # foreign mailbox: forbidden
    assert pu.post("/rules/new", data={**form, "name": "Sneaky", "mailbox": "b@x.de"}).status_code == 403
    assert pu.post(f"/rules/{rule_id(tmp_path, 'Rule B')}/delete", data={"_csrf": pu.csrf}).status_code == 404
    names = [e["name"] for e in read_entries(tmp_path / "rules.json")]
    assert "Sneaky" not in names and "Rule B" in names
    # no admin areas
    for url in ("/settings", "/users", "/cleanup"):
        assert pu.get(url).status_code == 403, url
    assert pu.post("/run", data={"_csrf": pu.csrf}).status_code == 403
    assert pu.get("/").status_code == 302                                    # dashboard -> rules
    # the rule form only offers the own mailbox
    html = pu.get("/rules/new").get_data(as_text=True)
    assert 'value="a@x.de"' in html and 'value="b@x.de"' not in html


def test_poweruser_import_replace_keeps_foreign_rules(app, admin, tmp_path):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    payload = json.dumps({"version": 2, "rules": [
        {**new_entry(), "name": "Imp A", "mailbox": "a@x.de", "actions": ["move"], "target_folder": "Z"},
        {**new_entry(), "name": "Imp B", "mailbox": "b@x.de", "actions": ["move"], "target_folder": "Z"}]}).encode()
    pu.post("/rules/import", data={"_csrf": pu.csrf, "mode": "replace", "assign_mailbox": "a@x.de",
                                   "file": (io.BytesIO(payload), "r.json")}, content_type="multipart/form-data")
    names = sorted(e["name"] for e in read_entries(tmp_path / "rules.json"))
    assert names == ["Imp A", "Rule B"]
    exported = json.loads(pu.get("/rules/export.json").data)
    assert [e["name"] for e in exported["rules"]] == ["Imp A"]


def test_readonly_sees_but_cannot_change(app, admin, tmp_path):
    make_user(admin, "ro", "readonly", ["b@x.de"])
    ro = login(app, "ro", "password1")
    page = ro.get("/rules").get_data(as_text=True)
    assert "Rule B" in page and "Rule A" not in page and "+ New rule" not in page
    html = ro.get(f"/rules/{rule_id(tmp_path, 'Rule B')}").get_data(as_text=True)
    assert "Read-only" in html and "disabled" in html
    assert ro.get("/rules/new").status_code == 403
    assert ro.post(f"/rules/{rule_id(tmp_path, 'Rule B')}/toggle", data={"_csrf": ro.csrf}).status_code == 403
    assert ro.post(f"/rules/{rule_id(tmp_path, 'Rule B')}", data={"_csrf": ro.csrf, "name": "x",
                                                                  "mailbox": "b@x.de"}).status_code == 403
    assert ro.post("/messages/m-b/requeue", data={"_csrf": ro.csrf}).status_code == 403
    msgs = ro.get("/messages").get_data(as_text=True)
    assert "Mail for B" in msgs and "Mail for A" not in msgs and "Process again" not in msgs
    assert "Mail for A" not in ro.get("/messages?mailbox=a@x.de").get_data(as_text=True)


def test_logs_are_filtered_by_mailbox(app, admin):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    msgs = [e["message"] for e in pu.get("/api/logs?level=DEBUG").get_json()["entries"]]
    assert msgs == ["[a@x.de] Rule 'A' matches 'Hi'"]
    dl = pu.get("/logs/download").get_data(as_text=True)
    assert "[a@x.de]" in dl and "b@x.de" not in dl and "Run finished" not in dl
    assert len(admin.get("/api/logs?level=DEBUG").get_json()["entries"]) == 3
    make_user(admin, "nobody", "readonly", [])
    assert login(app, "nobody", "password1").get("/api/logs").get_json()["entries"] == []


def test_changes_apply_immediately_and_password_change(app, admin, tmp_path):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    # admin demotes the user -> the next request already uses the new role
    admin.post("/users/pu", data={"_csrf": admin.csrf, "username": "pu", "role": "readonly",
                                  "mailboxes": ["a@x.de"], "active": "on"})
    assert pu.get("/rules/new").status_code == 403
    # admin sets a new password -> the old session ends
    admin.post("/users/pu", data={"_csrf": admin.csrf, "username": "pu", "role": "readonly", "active": "on",
                                  "mailboxes": ["a@x.de"], "password": "password2", "password2": "password2"})
    assert pu.get("/rules").status_code == 302
    # own password change
    pu = login(app, "pu", "password2")
    r = pu.post("/account", data={"_csrf": pu.csrf, "current": "password2", "password": "password3",
                                  "password2": "password3"}, follow_redirects=True)
    assert "Password changed" in r.get_data(as_text=True)
    assert pu.get("/rules").status_code == 200                               # session stays valid
    assert login(app, "pu", "password3").ok
    # disabled and deleted users cannot log in
    admin.post("/users/pu", data={"_csrf": admin.csrf, "username": "pu", "role": "readonly", "mailboxes": []})
    assert not login(app, "pu", "password3").ok
    admin.post("/users/pu/delete", data={"_csrf": admin.csrf})
    assert UserStore(tmp_path / "users.json").get("pu") is None


def test_second_admin_sees_everything_but_cannot_demote_itself(app, admin):
    make_user(admin, "boss", "admin", [])
    boss = login(app, "boss", "password1")
    assert "Rule B" in boss.get("/rules").get_data(as_text=True)
    assert boss.get("/settings").status_code == 200 and boss.get("/users").status_code == 200
    r = boss.post("/users/boss", data={"_csrf": boss.csrf, "username": "boss", "role": "readonly", "active": "on"})
    assert r.status_code == 400 and "own administrator rights" in r.get_data(as_text=True)
    boss.post("/users/boss/delete", data={"_csrf": boss.csrf})
    assert boss.get("/users").status_code == 200                              # still there
