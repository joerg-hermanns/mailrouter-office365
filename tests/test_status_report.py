"""Daily status mail and the readable instance name in notification mails."""
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import notify as nt  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter import status_report as sr  # noqa: E402

NOW = datetime(2026, 11, 30, 7, 0).astimezone()


# ----------------------------------------------------------- instance name
def test_instance_name_is_readable(monkeypatch):
    monkeypatch.delenv("MAILROUTER_INSTANCE_NAME", raising=False)
    monkeypatch.setenv("MAILROUTER_BASE_URL", "https://mailrouter.company.com/")
    assert nt.instance_name() == "mailrouter.company.com"
    monkeypatch.setenv("MAILROUTER_INSTANCE_NAME", "MailRouter Produktion")
    assert nt.instance_name() == "MailRouter Produktion"
    monkeypatch.delenv("MAILROUTER_INSTANCE_NAME")
    monkeypatch.delenv("MAILROUTER_BASE_URL")
    import socket
    assert nt.instance_name() == socket.gethostname()                     # last resort


def test_login_mail_names_the_instance_and_links_it(monkeypatch):
    monkeypatch.delenv("MAILROUTER_INSTANCE_NAME", raising=False)
    monkeypatch.setenv("MAILROUTER_BASE_URL", "https://mailrouter.company.com")
    sent = []
    n = nt.Notifier(lambda: nt.Settings(sender="s@x.de", login_enabled=True, login_to=["a@x.de"]),
                    lambda *a: sent.append(a), background=False)
    n.login(True, "anna", "1.2.3.4", "password")
    n.flush(force=True)
    body = sent[0][3]
    assert "Logins to MailRouter (mailrouter.company.com):" in body and "MailRouter: https://mailrouter.company.com" in body


# ----------------------------------------------------------- status mail
def write_log(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ts(dt):
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S") + ",000"


@pytest.fixture
def data(tmp_path):
    store = st.StateStore(tmp_path / "state.sqlite")
    store.set("m1", st.DONE, mailbox="a@x.de")
    store.set("m2", st.DONE, mailbox="a@x.de")
    store.set("m3", st.NO_MATCH, mailbox="a@x.de")
    store.set("m4", st.FAILED_MOVED, mailbox="a@x.de")
    before, inside = NOW - timedelta(days=2), NOW - timedelta(hours=3)
    write_log(tmp_path / "mailrouter.log", [
        f"{ts(before)} ERROR   mailrouter.processor: old error – not in the period",
        f"{ts(inside)} INFO    mailrouter.web: Web UI login: anna (1.2.3.4)",
        f"{ts(inside)} WARNING mailrouter.web: Failed login from 5.6.7.8",
        f"{ts(inside)} ERROR   mailrouter.processor: [a@x.de] Moving mail 123 failed: 503",
        f"{ts(inside)} ERROR   mailrouter.processor: [a@x.de] Moving mail 456 failed: 503",
        "Traceback line belonging to the error",
        f"{ts(inside)} INFO    mailrouter.reminders: [a@x.de] Reminder 'SSL' sent to it@x.de – noch 5 Tage",
        f"{ts(inside)} ERROR   mailrouter.reminders: [a@x.de] Reminder 'Lic' could not be sent: 403",
        f"{ts(inside)} INFO    mailrouter.cleanup: Folder clean-up finished: 12 mail(s) deleted in 2 folder entries",
    ])
    rm.save(tmp_path / rm.FILE_NAME, {"entries": [
        rm.normalize_entry({"name": "Late", "target": (NOW.date() - timedelta(days=1)).isoformat(), "span": 10}),
        rm.normalize_entry({"name": "Fine", "target": (NOW.date() + timedelta(days=9)).isoformat(), "span": 10})]})
    return store, tmp_path


def test_collect_counts_only_the_period(data):
    store, tmp = data
    r = sr.collect(store, tmp / "mailrouter.log", tmp / rm.FILE_NAME, NOW - timedelta(hours=24), NOW)
    assert (r.processed, r.no_rule, r.failed) == (2, 1, 1)
    assert (r.errors, r.warnings, r.logins_ok, r.logins_failed) == (3, 1, 1, 1)
    assert (r.reminders_sent, r.reminders_failed, r.overdue) == (1, 1, 1)
    assert (r.cleanup_runs, r.cleanup_deleted, r.cleanup_problems) == (1, 12, 0)
    assert r.top_errors[0] == (2, "[a@x.de] Moving mail 123 failed: 503")      # same error, other numbers
    assert not r.ok and "3 errors logged" in r.problems


def test_render_is_short(data, monkeypatch):
    monkeypatch.setenv("MAILROUTER_BASE_URL", "https://mr.example")
    monkeypatch.delenv("MAILROUTER_INSTANCE_NAME", raising=False)
    store, tmp = data
    subject, text = sr.render(sr.collect(store, tmp / "mailrouter.log", tmp / rm.FILE_NAME,
                                         NOW - timedelta(hours=24), NOW))
    assert subject.startswith("MailRouter (mr.example): ⚠ 3 errors logged")
    assert "⚠ Needs attention" in text and "2× [a@x.de] Moving mail 123 failed" in text
    assert "Mails:        2 processed · 0 deleted · 1 without rule · 1 failed" in text
    assert "Details: https://mr.example/logs" in text
    assert len(text.splitlines()) < 25                                       # a glance, not a list
    ok = sr.render(sr.Report(since=NOW - timedelta(hours=24), until=NOW))
    assert ok[0] == "MailRouter (mr.example): ✅ all normal" and "✅ Everything normal." in ok[1]


def test_once_a_day_from_the_set_time_and_period(data):
    store, _ = data
    s = nt.Settings(sender="s@x.de", status_enabled=True, status_to=["a@x.de"], status_time="07:00")
    assert not sr.is_due(s, store, NOW.replace(hour=6, minute=59))
    assert sr.is_due(s, store, NOW) and sr.is_due(s, store, NOW.replace(hour=15))    # later that day too
    store.set_meta(sr.LAST_ATTEMPT_META, NOW.date().isoformat())
    assert not sr.is_due(s, store, NOW.replace(hour=15))
    assert not sr.is_due(nt.Settings(sender="s@x.de", status_enabled=False, status_to=["a@x.de"]), store, NOW)
    assert sr.period_start(store, NOW) == NOW - timedelta(hours=24)           # none sent yet
    store.set_meta(sr.LAST_SENT_META, (NOW - timedelta(days=3)).isoformat())
    assert sr.period_start(store, NOW) == NOW - timedelta(days=3)
    store.set_meta(sr.LAST_SENT_META, (NOW - timedelta(days=30)).isoformat())
    assert sr.period_start(store, NOW) == NOW - timedelta(days=7)            # at most a week


def test_worker_sends_once_and_remembers_the_period(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod

    class G:
        sent = []

        def send_mail(self, to, subject, body, html=False, sender=None):
            self.sent.append((tuple(to), subject, sender))

        def for_mailbox(self, m):
            return self
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: G())
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\nlogging: {file: null}\n"
        "notifications: {status_enabled: true, status_to: boss@x.de, status_time: '00:00'}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    w._status_mail_if_due()
    w._status_mail_if_due()                                                  # not twice a day
    assert len(G.sent) == 1 and G.sent[0][0] == ("boss@x.de",) and G.sent[0][2] == "box@x.de"
    assert w.store.get_meta(sr.LAST_SENT_META)
    # "send now" from the settings page keeps the period
    before = w.store.get_meta(sr.LAST_SENT_META)
    w.send_status_mail(remember=False)
    assert len(G.sent) == 2 and w.store.get_meta(sr.LAST_SENT_META) == before


def test_settings_page_saves_status_mail(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setenv("MAILROUTER_BASE_URL", "https://mailrouter.company.com")
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de]\n", encoding="utf-8")
    from mailrouter.web import create_app
    app = create_app(tmp_path / "config.yaml")
    app.config["TESTING"] = True
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token})
    with c.session_transaction() as s:
        csrf = s["csrf"]
    page = c.get("/settings").get_data(as_text=True)
    assert "Daily status mail" in page and "mailrouter.company.com" in page
    base = {"_csrf": csrf, "source": "inbox", "error": "Inbox/Errors", "mbx_address": ["a@x.de"], "mbx_source": [""],
            "mbx_error": [""], "mbx_unmatched": [""], "mbx_active": ["0"], "poll_interval_seconds": "300",
            "max_messages_per_run": "200", "log_level": "INFO"}
    r = c.post("/settings", data={**base, "status_notify_enabled": "on", "status_notify_to": "boss@x.de",
                                  "status_notify_time": "06:30"})
    assert r.status_code == 302
    notes = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["notifications"]
    assert notes["status_enabled"] and notes["status_to"] == ["boss@x.de"] and notes["status_time"] == "06:30"
    r = c.post("/settings", data={**base, "status_notify_enabled": "on", "status_notify_to": ""}, follow_redirects=True)
    assert "Status mail: enter a recipient" in r.get_data(as_text=True)
    r = c.post("/settings/test-notification", data={"_csrf": csrf, "which": "status"})
    assert r.status_code == 400 and "background service not running" in r.get_json()["message"]
