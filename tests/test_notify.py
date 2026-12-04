"""E-mail notifications: logins (successful/failed) and errors, batching, de-duplication, settings page."""
import logging
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import notify as nt  # noqa: E402
from mailrouter.config import Config  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Outbox(list):
    def __call__(self, sender, to, subject, body):
        self.append({"from": sender, "to": list(to), "subject": subject, "body": body})


def notifier(**kw):
    s = nt.Settings(sender="box@x.de", login_enabled=True, login_to=["admin@x.de"], error_enabled=True,
                    error_to=["it@x.de"])
    for k, v in kw.items():
        setattr(s, k, v)
    out, clock = Outbox(), Clock()
    return nt.Notifier(lambda: s, out, background=False, clock=clock), out, clock, s


def test_logins_are_collected_into_one_mail():
    n, out, clock, _ = notifier()
    n.login(True, "max", "203.0.113.5", "password")
    n.flush()
    assert out == []                                              # still inside the window
    n.login(False, "eve", "198.51.100.9", "password", "wrong user name or password")
    clock.t += nt.LOGIN_WINDOW
    n.flush()
    assert len(out) == 1 and out[0]["to"] == ["admin@x.de"] and out[0]["from"] == "box@x.de"
    assert out[0]["subject"] == "MailRouter: 2 logins (1 failed)"
    assert "OK      max  from 203.0.113.5" in out[0]["body"] and "FAILED  eve  from 198.51.100.9" in out[0]["body"]
    n.login(False, "eve", "198.51.100.9", "password")
    n.flush(force=True)
    assert out[1]["subject"] == "MailRouter: FAILED login eve from 198.51.100.9"


def test_switched_off_or_no_recipient_sends_nothing():
    n, out, _, s = notifier(login_enabled=False, error_to=[])
    n.login(True, "max", "1.2.3.4", "password")
    n.error("mailrouter.processor", "ERROR", "boom")
    n.flush(force=True)
    assert out == []


def test_errors_deduplicated_and_repeats_counted():
    n, out, clock, _ = notifier()
    for mid in ("AAMkAGI2THVSAAA1111111111111111", "AAMkAGI2THVSAAA2222222222222222"):
        n.error("mailrouter.processor", "ERROR", f"[a@x.de] Mail {mid} failed 3 times and is now skipped")
    n.error("mailrouter.cleanup", "ERROR", "[a@x.de] Clean-up of 'Inbox/Old' failed: 403")
    clock.t += nt.ERROR_WINDOW
    n.flush()
    assert len(out) == 1 and out[0]["to"] == ["it@x.de"] and out[0]["subject"] == "MailRouter: 2 errors"
    assert "occurred 1 more times" in out[0]["body"]
    # the same error again within the hour: not mailed, only counted
    for _ in range(5):
        n.error("mailrouter.cleanup", "ERROR", "[a@x.de] Clean-up of 'Inbox/Old' failed: 403")
    clock.t += nt.ERROR_WINDOW
    n.flush()
    assert len(out) == 1
    clock.t += nt.ERROR_REPEAT
    n.error("mailrouter.cleanup", "ERROR", "[a@x.de] Clean-up of 'Inbox/Old' failed: 403")
    n.flush(force=True)
    assert len(out) == 2 and out[1]["subject"].startswith("MailRouter: error – [a@x.de] Clean-up")
    assert "occurred 5 more times" in out[1]["body"]


def test_log_handler_and_failed_sending_does_not_loop(caplog):
    n, out, _, _ = notifier()
    handler = n.log_handler()
    logger = logging.getLogger("mailrouter.test_notify")
    logger.addHandler(handler)
    try:
        logger.warning("only a warning")
        try:
            raise ValueError("bad")
        except ValueError:
            logger.exception("Run failed: bad")
        logging.getLogger("mailrouter.notify").error("own error")     # ignored -> no loop
    finally:
        logger.removeHandler(handler)
    n.flush(force=True)
    assert len(out) == 1 and "Run failed: bad" in out[0]["body"] and "ValueError: bad" in out[0]["body"]
    assert "only a warning" not in out[0]["body"] and "own error" not in out[0]["body"]

    def broken(*a):
        raise RuntimeError("ErrorSendAsDenied")
    n.send = broken
    n.login(True, "max", "1.2.3.4", "password")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="mailrouter.notify"):
        n.flush(force=True)
    assert any(r.levelno == logging.WARNING and "ErrorSendAsDenied" in r.getMessage() for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records if r.name == "mailrouter.notify")


def test_flood_is_capped():
    n, out, _, _ = notifier()
    for i in range(nt.MAX_ITEMS + 50):
        n.login(False, "admin", f"10.0.{i // 250}.{i % 250}", "password")
    n.flush(force=True)
    assert len(out) == 1 and "and 50 more attempts" in out[0]["body"]
    assert out[0]["subject"] == f"MailRouter: {nt.MAX_ITEMS + 50} logins ({nt.MAX_ITEMS + 50} failed)"


# ------------------------------------------------------------------ web
@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, b@x.de]\n"
        "notifications: {login_enabled: true, login_to: 'admin@x.de', error_enabled: true, error_to: it@x.de}\n",
        encoding="utf-8")
    out = Outbox()
    n = nt.Notifier(lambda: nt.Settings.from_config(Config.load(tmp_path / "config.yaml")), out, background=False)
    app = create_app(tmp_path / "config.yaml", notifier=n)
    return app, n, out, tmp_path


def login(app, user, pw, ip="203.0.113.5"):
    c = app.test_client()
    c.environ_base["REMOTE_ADDR"] = ip
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"username": user, "password": pw, "_csrf": token})
    with c.session_transaction() as s:
        c.csrf = s.get("csrf")
    return c, r


def test_login_events_from_the_web(web):
    app, n, out, _ = web
    login(app, "admin", "wrong", ip="198.51.100.7")
    login(app, "admin", "secret")
    n.flush(force=True)
    body = out[0]["body"]
    assert out[0]["from"] == "a@x.de" and out[0]["to"] == ["admin@x.de"]     # default sender: first mailbox
    assert "FAILED  admin  from 198.51.100.7  (password)  – wrong user name or password" in body
    assert "OK      admin  from 203.0.113.5  (password)  – built-in administrator" in body
    assert "secret" not in body and "wrong" not in body.split("–")[0]       # passwords never in the mail


def test_settings_save_validate_and_test_mail(web):
    app, n, out, tmp_path = web
    c, _ = login(app, "admin", "secret")
    n.flush(force=True)
    out.clear()
    base = {"_csrf": c.csrf, "source": "Inbox", "error": "Errors", "poll_interval_seconds": "300",
            "max_messages_per_run": "200", "mbx_address": ["a@x.de", "b@x.de"], "mbx_source": ["", ""],
            "mbx_error": ["", ""], "mbx_unmatched": ["", ""], "mbx_active": ["0", "1"]}
    html = c.get("/settings").get_data(as_text=True)
    assert 'name="login_notify_enabled" checked' in html and 'value="admin@x.de"' in html
    bad = c.post("/settings", data={**base, "login_notify_enabled": "on", "login_notify_to": "",
                                     "error_notify_to": "not-an-address"}, follow_redirects=True)
    text = bad.get_data(as_text=True)
    assert "Login notification: enter a recipient" in text and "invalid address not-an-address" in text
    r = c.post("/settings", data={**base, "notify_sender": "b@x.de", "login_notify_enabled": "on",
                                   "login_notify_to": "a1@x.de; a2@x.de", "error_notify_to": "it@x.de"})
    assert r.status_code == 302
    cfg = Config.load(tmp_path / "config.yaml")
    assert cfg.notify_sender == "b@x.de" and cfg.login_notify_to == ["a1@x.de", "a2@x.de"]
    assert cfg.login_notify_enabled and not cfg.error_notify_enabled and cfg.error_notify_to == ["it@x.de"]
    r = c.post("/settings/test-notification", data={"_csrf": c.csrf, "which": "login"}).get_json()
    assert r["ok"] and out[-1]["to"] == ["a1@x.de", "a2@x.de"] and out[-1]["from"] == "b@x.de"
    assert "test" in out[-1]["subject"]
    # error mails are switched off now -> nothing collected
    n.error("mailrouter.processor", "ERROR", "boom")
    n.flush(force=True)
    assert not any("boom" in m["body"] for m in out)
