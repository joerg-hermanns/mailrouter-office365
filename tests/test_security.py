"""Security fixes of 3.35.0 – one test per finding of the security review."""
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import netguard, regexguard  # noqa: E402
from mailrouter.graph import automatic_mail  # noqa: E402
from mailrouter.rules import (build_ruleset, entry_regex_risks, migrate_mailboxes, new_entry,  # noqa: E402
                              normalize_entry, read_entries, read_table_entries, save_entries)
from mailrouter.web import local_path  # noqa: E402
from test_users import admin, app, login, make_user  # noqa: E402,F401


def rule_form(c, **kw):
    return {"_csrf": c.csrf, "name": "R", "priority": "5", "active": "on", "senders": "*", "actions": ["move"],
            "target_folder": "Z", "mailbox": "a@x.de", **kw}


def names(tmp_path):
    return [(e["name"], e["mailbox"]) for e in read_entries(tmp_path / "rules.json")]


# ---------------------------------------------------------------- rules in foreign mailboxes
def test_poweruser_cannot_spread_a_rule_into_foreign_mailboxes(app, admin, tmp_path):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    assert pu.post("/rules/new", data=rule_form(pu, name="Split", mailbox="a@x.de;b@x.de")).status_code == 400
    r = pu.post("/rules/new", data=rule_form(pu, name="Nobox", mailbox="", force="1"))
    assert r.status_code == 200 and "choose a mailbox" in r.get_data(as_text=True)
    assert not [n for n in names(tmp_path) if n[0] in ("Split", "Nobox") or n[0].startswith("Split")]


def test_table_import_splits_before_the_mailbox_check(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text("name;mailbox;sender;action;target folder\nX;a@x.de, b@x.de;*;move;Z\n", encoding="utf-8")
    assert sorted(e["mailbox"] for e in read_table_entries(p)) == ["a@x.de", "b@x.de"]


def test_current_rule_without_mailbox_is_not_spread_at_start(tmp_path):
    p = tmp_path / "rules.json"
    save_entries(p, [{**new_entry(), "name": "Empty", "mailbox": "", "actions": ["move"], "target_folder": "Z"}])
    assert migrate_mailboxes(p, ["a@x.de", "b@x.de"]) == []
    assert [e["mailbox"] for e in read_entries(p)] == [""]
    old = tmp_path / "old.json"                                   # files from before 3.2 still get "all mailboxes"
    old.write_text(json.dumps([{"name": "Old", "actions": "move", "target_folder": "Z"}]), encoding="utf-8")
    assert len(migrate_mailboxes(old, ["a@x.de", "b@x.de"])) == 1


# ---------------------------------------------------------------- Extra JSON
def test_extra_json_cannot_override_the_search_regex():
    e = normalize_entry({**new_entry(), "name": "X", "mailbox": "a@x.de", "senders": "*", "actions": "move",
                         "target_folder": "Z", "extra": json.dumps({"search_regex": "(a+)+$"})})
    from mailrouter.actions import get_actions
    rs = build_ruleset([e], get_actions(), offset=1)
    assert rs.rules and not rs.rules[0].params.get("search_regex")


def test_poweruser_extra_json_limits(app, admin, tmp_path):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    for extra, text in ((json.dumps({"inline": {"run": ["x.exe"]}}), "inline"),
                        (json.dumps({"from": "b@x.de"}), "b@x.de is not one")):
        r = pu.post("/rules/new", data=rule_form(pu, name="E", extra=extra, force="1"))
        assert r.status_code == 200 and text in r.get_data(as_text=True)
    assert pu.post("/rules/new", data=rule_form(pu, name="Own", extra=json.dumps({"from": "a@x.de"}))
                   ).status_code == 302
    # administrators may
    assert admin.post("/rules/new", data=rule_form(admin, name="Adm", extra=json.dumps({"from": "b@x.de"}))
                      ).status_code == 302


def test_poweruser_webhook_to_internal_address_is_refused(app, admin, monkeypatch):
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    pu = login(app, "pu", "password1")
    monkeypatch.setattr(netguard.socket, "getaddrinfo",
                        lambda host, *a, **k: [(2, 1, 6, "", ("169.254.169.254" if "meta" in host else "52.1.2.3", 443))])
    r = pu.post("/rules/new", data=rule_form(pu, name="W", actions=["webhook"],
                                             webhook_url="https://meta.example/x", force="1"))
    assert r.status_code == 200 and "internal address" in r.get_data(as_text=True)
    assert pu.post("/rules/new", data=rule_form(pu, name="W2", actions=["webhook"],
                                                webhook_url="https://hooks.example/x")).status_code == 302


def test_internal_target_and_safe_error(monkeypatch):
    monkeypatch.setattr(netguard.socket, "getaddrinfo", lambda h, *a, **k: [(2, 1, 6, "", ({
        "lan": "192.168.1.5", "loop": "127.0.0.1", "pub": "20.1.2.3"}[h.split(".")[0]], 443))])
    assert netguard.internal_target("https://lan.x/") and netguard.internal_target("https://loop.x/")
    assert netguard.internal_target("http://pub.x/")                        # https only
    assert netguard.internal_target("https://pub.x/hook") is None
    import requests
    exc = requests.ConnectionError("HTTPSConnectionPool(host='h.x', port=443): Max retries exceeded with url: "
                                   "/workflows/1?sig=SECRETKEY", request=requests.Request("POST", "https://h.x/w?sig=SECRETKEY").prepare())
    assert "SECRETKEY" not in netguard.safe_error(exc) and "h.x" in netguard.safe_error(exc)


# ---------------------------------------------------------------- ReDoS
@pytest.mark.parametrize("pattern,risky", [
    ("(a+)+$", True), (r"(\w+\s?)*$", True), ("(.*)*x", True), (r"(\d+)*", True),
    (r"(\w+\.)+com", False), (r"Auftrag\s*:?\s*(\d+)", False), ("(foo|bar)+", False),
    (r"[\w.+-]+@[\w-]+(\.[\w-]+)+", False), (r"^(?P<order>\d{5,8})\b", False)])
def test_regex_risk(pattern, risky):
    assert bool(regexguard.regex_risk(pattern)) is risky


def test_risky_patterns_in_a_rule_are_refused(app, admin):
    e = {**new_entry(), "senders": ["re:(a+)+@x"], "keywords": ["{regex-x}=re:(\\d+)*"]}
    assert len(entry_regex_risks(e)) == 2
    r = admin.post("/rules/new", data=rule_form(admin, name="Slow", keywords="re:(\\w+\\s?)*$", force="1"))
    assert r.status_code == 200 and "nested repetition" in r.get_data(as_text=True)
    r = admin.post("/rules/regex-test", data={"_csrf": admin.csrf, "pattern": "(a+)+$", "text": "a" * 40 + "!"})
    assert "nested repetition" in r.get_json()["error"]


def test_readonly_may_not_use_the_regex_test(app, admin):
    make_user(admin, "ro", "readonly", ["a@x.de"])
    ro = login(app, "ro", "password1")
    assert ro.post("/rules/regex-test", data={"_csrf": ro.csrf, "pattern": "a", "text": "a"}).status_code == 403


# ---------------------------------------------------------------- XSS, redirects, headers, cookies
def test_names_are_not_put_into_inline_javascript(app, admin, tmp_path):
    assert admin.post("/rules/new", data=rule_form(admin, name="x');alert(1);('")).status_code == 302
    html = admin.get("/rules").get_data(as_text=True)
    assert "onsubmit=\"return confirm('Really delete rule" not in html
    assert 'data-confirm="Really delete rule “x&#39;);alert(1);(&#39;”?"' in html


@pytest.mark.parametrize("target,ok", [("/rules?x=1", True), ("/", True), ("//evil.com", False),
                                       ("/\\evil.com", False), ("/\t/evil.com", False), ("https://evil.com", False),
                                       ("evil.com", False), ("", False)])
def test_local_path(target, ok):
    assert local_path(target) is ok


def test_login_does_not_redirect_to_other_sites(app):
    c = app.test_client()
    import re
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login?next=/%5Cevil.com", data={"username": "admin", "password": "secret", "_csrf": token})
    assert r.status_code == 302 and "evil" not in r.headers["Location"]


def test_security_headers_and_secure_cookie(app, monkeypatch):
    r = app.test_client().get("/login")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    c = app.test_client()
    r = c.get("/login", base_url="https://mr.example")
    assert "Secure" in r.headers.get("Set-Cookie", "")
    r = app.test_client().get("/login", base_url="http://mr.example")
    assert "Secure" not in r.headers.get("Set-Cookie", "")


def test_login_lock_per_user_name_whatever_the_ip(app):
    import re
    c = app.test_client()
    for i in range(30):
        token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
        c.post("/login", data={"username": "admin", "password": "wrong", "_csrf": token},
               environ_base={"REMOTE_ADDR": f"10.0.{i // 9}.{i % 9 + 1}"})
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token},
               environ_base={"REMOTE_ADDR": "10.9.9.9"})
    assert r.status_code == 429


def test_builtin_admin_session_ends_with_a_new_password(tmp_path, monkeypatch):
    from mailrouter.web import create_app
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de]\n",
                                          encoding="utf-8")
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "old-secret")
    a1 = create_app(tmp_path / "config.yaml")
    c = login(a1, "admin", "old-secret")
    assert c.ok and c.get("/settings").status_code == 200
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "new-secret")
    a2 = create_app(tmp_path / "config.yaml")                          # same secret key, new password
    c2 = a2.test_client()
    with c.session_transaction() as s:
        cookie = dict(s)
    with c2.session_transaction() as s:
        s.update(cookie)
    assert c2.get("/settings").status_code == 302                       # back to the login


# ---------------------------------------------------------------- customers, mails, limits
def test_hidden_customer_contact_not_in_the_preview(app, admin, tmp_path):
    from mailrouter import customers as cu
    cu.upsert(tmp_path / cu.FILE_NAME, {"name": "Secret Ltd", "phone": "0800 SECRET", "visibility": "users",
                                         "users": ["someone"]})
    make_user(admin, "ro", "readonly", ["a@x.de"])
    ro = login(app, "ro", "password1")
    r = ro.post("/reminders/preview", data={"_csrf": ro.csrf, "customer": "Secret Ltd", "body": "Tel {customer_phone}",
                                            "format": "text", "target": "2099-01-01", "mailbox": "a@x.de"})
    assert "SECRET" not in r.get_data(as_text=True)


def test_automatic_mails_get_no_reply():
    h = lambda n, v: {"internetMessageHeaders": [{"name": n, "value": v}]}    # noqa: E731
    assert automatic_mail(h("Auto-Submitted", "auto-replied"))
    assert automatic_mail(h("Precedence", "bulk"))
    assert automatic_mail({"from": {"emailAddress": {"address": "MAILER-DAEMON@x.de"}}})
    assert automatic_mail(h("Auto-Submitted", "no")) is None
    assert automatic_mail({"from": {"emailAddress": {"address": "kunde@x.de"}}}) is None


def test_html_send_mail_escapes_mail_values():
    from types import SimpleNamespace
    from mailrouter.actions.mail import SendMail
    sent = {}
    graph = SimpleNamespace(send_mail=lambda to, subject, body, **k: sent.update(body=body))
    ctx = SimpleNamespace(rule=SimpleNamespace(params={"recipients": ["x@x.de"], "subject": "S", "html": True,
                                                       "message": "<b>Neu:</b> {subject}"}, importance=""),
                          template_vars={"subject": '<a href="https://evil">Freigeben</a>'}, graph=graph,
                          config=SimpleNamespace(send_as=None))
    SendMail().run(ctx)
    assert sent["body"].startswith("<b>Neu:</b> &lt;a href=")


def test_backup_restore_refuses_zip_bombs(app, admin):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", "{}")
        z.writestr("rules.json", b" " * (201 * 1024 * 1024))
    r = admin.post("/settings/restore", data={"_csrf": admin.csrf, "file": (io.BytesIO(buf.getvalue()), "b.zip")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "larger than 200 MB" in r.get_data(as_text=True)


def test_log_lines_parameter(app, admin):
    assert admin.get("/api/logs?lines=abc").status_code == 200
    assert admin.get("/api/logs?lines=999999999999").status_code == 200


def test_messagerouter_markup_defused_in_placeholder_values():
    from mailrouter.actions.messagerouter import defuse_markup
    from mailrouter.templating import render
    out = render("Alarm: {subject}", {"subject": "**fake** [red]x[/red]\n# head"}, escape=defuse_markup)
    assert "**" not in out and "[red]" not in out and "\n# " not in out
    assert out.replace("\u200b", "") == "Alarm: **fake** [red]x[/red]\n# head"


def test_graph_retry_after_seconds_date_and_cap():
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone
    from mailrouter.graph import MAX_RETRY_WAIT, retry_after

    class R:
        def __init__(self, v):
            self.headers = {"Retry-After": v} if v is not None else {}
    assert retry_after(R("7"), 0) == 7
    assert retry_after(R(None), 3) == 8
    assert retry_after(R("99999"), 0) == MAX_RETRY_WAIT
    assert retry_after(R("garbage"), 1) == 2
    later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    assert 20 <= retry_after(R(later), 0) <= 30


def test_prtg_push_error_does_not_keep_token():
    from mailrouter.monitoring import Pusher

    class Http:
        def post(self, url, **kw):
            raise RuntimeError(f"connection failed for url: {url}")
    p = Pusher()
    s = {"push_url": "https://prtg.example/SECRETTOKEN123", "push_interval": 60, "push_verify_tls": True}
    with pytest.raises(RuntimeError):
        p.push(Http(), s, {})
    assert "SECRETTOKEN123" not in p.last_error


def test_proxy_hops_not_a_number(monkeypatch):
    from mailrouter.web.proxy import TrustedProxyMiddleware
    monkeypatch.setenv("MAILROUTER_PROXY_HOPS", "two")
    assert TrustedProxyMiddleware(lambda e, s: [], trusted="none").hops == 1


def test_requeue_redirect_and_unknown_id(app, admin):
    r = admin.post("/messages/m-a/requeue", data={"_csrf": admin.csrf},
                   headers={"Referer": "https://evil.example/phish"})
    assert r.status_code == 302 and "evil.example" not in r.headers["Location"]
    r = admin.post("/messages/m-a/requeue", data={"_csrf": admin.csrf},
                   headers={"Referer": "http://localhost/messages?status=failed"})
    assert r.headers["Location"].endswith("/messages?status=failed")
    assert admin.post("/messages/unknown/requeue", data={"_csrf": admin.csrf}).status_code == 404


def test_bad_page_number_is_no_server_error(app, admin):
    assert admin.get("/messages?page=abc").status_code == 200
    assert admin.get("/logs/data?lines=x").status_code in (200, 404)

