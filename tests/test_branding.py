"""Configurable name, logo and favicon; placeholders {appinstance} and {applogo} (2.23)."""
import io
import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mailrouter import __version__, branding  # noqa: E402
from mailrouter import reminder_templates as rt  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter import templating  # noqa: E402
from mailrouter.web import create_app  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
TODAY = date(2026, 11, 28)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de]\n", encoding="utf-8")
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    yield a
    branding.set_app_name(None)
    branding.set_data_dir(None)


def login(app, user="admin", pw="secret"):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": user, "password": pw, "_csrf": token}).status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def entry(**kw):
    """subject/body/format: what the reminder's template supplies (as rm.resolve() gives it)."""
    text = {k: kw.pop(k) for k in ("subject", "body", "format") if k in kw}
    e = rm.normalize_entry({"id": "r1", "name": "Zertifikat", "mailbox": "a@x.de", "target": "2026-12-08",
                            "span": 30, **kw})
    return {**e, **text} if text else e


def save(c, **data):
    return c.post("/settings/branding", data={"_csrf": c.csrf, **data}, content_type="multipart/form-data")


def test_name_is_configurable_and_used_everywhere(app, tmp_path):
    admin = login(app)
    assert "<title>Dashboard · MailRouter</title>" in admin.get("/").get_data(as_text=True)
    assert save(admin, app_name="  ACME   Mail  ").status_code == 302
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["app_name"] == "ACME Mail"
    page = admin.get("/").get_data(as_text=True)
    assert "· ACME Mail</title>" in page and "<strong>ACME Mail</strong>" in page      # title and side menu
    assert f"MailRouter {__version__}" in page                                          # version below the name
    assert "ACME Mail" in app.test_client().get("/login").get_data(as_text=True)
    # placeholders: reminders (subject and text) and rule actions
    e = entry(subject="{appinstance}: {name}", body="Gesendet von {appinstance}")
    assert rm.subject(e, TODAY) == "ACME Mail: Zertifikat"
    assert "Gesendet von ACME Mail" in rm.render_body(e, TODAY)
    assert "appinstance" in templating.PLACEHOLDERS and templating.render("{appinstance}", {"appinstance": "X"}) == "X"
    assert "{appinstance}" in rm.DEFAULT_BODY
    # empty = default again, the key disappears
    save(admin, app_name="")
    assert "app_name" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert branding.app_name() == "MailRouter"


def test_logo_and_favicon_upload(app, tmp_path):
    admin = login(app)
    assert app.test_client().get("/branding/logo").status_code == 404
    r = save(admin, logo=(io.BytesIO(PNG), "logo.png"), favicon=(io.BytesIO(b"\x00\x00\x01\x00" + b"\x00" * 20), "f.ico"))
    assert r.status_code == 302
    assert (tmp_path / "branding" / "logo.png").read_bytes() == PNG
    page = admin.get("/").get_data(as_text=True)
    assert 'class="logo-img" src="/branding/logo?v=' in page and 'rel="icon" href="/branding/favicon?v=' in page
    r = app.test_client().get("/branding/logo")                            # login page needs it without login
    assert r.status_code == 200 and r.mimetype == "image/png" and "sandbox" in r.headers["Content-Security-Policy"]
    # wrong type / fake content / too big are refused, the old logo stays
    for name, data in (("x.exe", PNG), ("x.png", b"GIF89a..."), ("x.png", PNG + b"\x00" * 600_000)):
        save(admin, logo=(io.BytesIO(data), name))
        assert (tmp_path / "branding" / "logo.png").read_bytes() == PNG
    # a new type replaces the old file
    save(admin, logo=(io.BytesIO(b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>'), "l.svg"))
    assert not (tmp_path / "branding" / "logo.png").exists() and (tmp_path / "branding" / "logo.svg").exists()
    save(admin, remove_logo="on", remove_favicon="on")
    assert branding.image_path("logo") is None and branding.image_path("favicon") is None
    assert '<span class="logo">✉</span>' in admin.get("/").get_data(as_text=True)


def test_only_admins_change_branding(app):
    admin = login(app)
    admin.post("/users/new", data={"_csrf": admin.csrf, "username": "pu", "role": "poweruser", "active": "on",
                                   "mailboxes": ["a@x.de"], "password": "password1", "password2": "password1"})
    pu = login(app, "pu", "password1")
    assert save(pu, app_name="hacked").status_code == 403


def test_logo_placeholder_in_reminders(app, tmp_path):
    admin = login(app)
    e = entry(format="markdown", body="{applogo}\n\nHallo")
    assert "<img" not in rm.render_html(e, TODAY) and rm.mail_attachments(e) == []    # no logo yet
    save(admin, logo=(io.BytesIO(PNG), "logo.png"))
    html = rm.render_html(e, TODAY)
    assert '<img src="cid:applogo" alt="MailRouter"' in html
    att = rm.mail_attachments(e)
    assert len(att) == 1 and att[0]["isInline"] and att[0]["contentId"] == "applogo" and att[0]["contentType"] == "image/png"
    assert 'src="data:image/png;base64,' in rm.render_mail(e, TODAY, preview=True)[0]    # preview embeds it
    # plain text: the placeholder stays empty, no attachment
    t = entry(format="text", body="{applogo}Hallo")
    assert rm.render_body(t, TODAY).startswith("Hallo") and rm.mail_attachments(t) == []

    sent = []

    class Graph:
        def send_mail(self, to, subject, body, **kw):
            sent.append(kw)

    logo_t = rt.upsert(tmp_path / rt.FILE_NAME, {**rt.new_template("admin"), "name": "Logo", "format": "markdown",
                                                  "body": "{applogo}\n\nHallo"})
    plain_t = rt.upsert(tmp_path / rt.FILE_NAME, {**rt.new_template("admin"), "name": "Plain", "format": "markdown",
                                                   "body": "ohne Logo"})
    svc = rm.ReminderService(Graph(), None, tmp_path / "x.json", ["a@x.de"], recipients=lambda: {"x": {"id": "x", "email": "it@x.de",
                                                                             "name": "IT", "active": True}})
    svc.send({**entry(template_id=logo_t["id"]), "recipient_ids": ["x"]}, TODAY)
    svc.send({**entry(template_id=plain_t["id"]), "recipient_ids": ["x"]}, TODAY)
    # {applogo} in the instructions counts too (when the template contains {instructions})
    assert rm.uses_logo({"body": "{instructions}", "instructions": "{applogo}"})
    assert not rm.uses_logo({"body": "x", "instructions": "{applogo}"})
    assert sent[0]["attachments"][0]["contentId"] == "applogo" and "attachments" not in sent[1]


def test_done_button_in_the_save_bar(app, tmp_path):
    admin = login(app)
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [entry()]})
    page = admin.get("/reminders/r1").get_data(as_text=True)
    assert 'form="done-form"' in page and 'id="done-form"' in page
    assert 'form="done-form"' not in admin.get("/reminders/new").get_data(as_text=True)


def test_default_send_schedule_in_settings(app, tmp_path):
    admin = login(app)
    page = admin.get("/settings").get_data(as_text=True)
    assert "Reminder defaults" in page and 'id="reminder-schedule"' in page and "built-in schedule" in page
    form = {"_csrf": admin.csrf, "action": "save", "start": "45",
            "step_before": ["45", "10", "", "", ""], "step_every": ["10", "2", "", "", ""]}
    assert admin.post("/settings/reminder-schedule", data=form).status_code == 302
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_schedule"]
    assert saved == {"start": 45, "steps": [{"before": 45, "every": 10}, {"before": 10, "every": 2}]}
    new = admin.get("/reminders/new").get_data(as_text=True)
    assert 'id="sched-start" min="1"' in new and 'value="45" required' in new and 'value="10" class="inline-num"' in new
    # invalid order is refused and the saved schedule stays
    bad = {**form, "step_before": ["5", "10", "", "", ""]}
    admin.post("/settings/reminder-schedule", data=bad)
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["reminder_schedule"]["start"] == 45
    admin.post("/settings/reminder-schedule", data={"_csrf": admin.csrf, "action": "reset"})
    assert "reminder_schedule" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert f'value="{rm.DEFAULT_START}" required' in admin.get("/reminders/new").get_data(as_text=True)


def test_logo_is_part_of_the_backup(app, tmp_path):
    import zipfile
    admin = login(app)
    save(admin, logo=(io.BytesIO(PNG), "logo.png"))
    backup = admin.get("/settings/backup.zip").data
    assert "branding/logo.png" in zipfile.ZipFile(io.BytesIO(backup)).namelist()
    save(admin, logo=(io.BytesIO(b'<svg xmlns="http://www.w3.org/2000/svg"/>'), "l.svg"))
    r = admin.post("/settings/restore", data={"_csrf": admin.csrf, "file": (io.BytesIO(backup), "b.zip")},
                   content_type="multipart/form-data")
    assert r.status_code == 302
    assert (tmp_path / "branding" / "logo.png").read_bytes() == PNG and not (tmp_path / "branding" / "logo.svg").exists()
