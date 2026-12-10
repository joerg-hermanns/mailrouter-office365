"""Executor action: several executor instances in config.yaml, rule fields, signed call, results."""
import base64
import hashlib
import hmac
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter.actions import ActionContext, ActionError, executor as ex, get_actions  # noqa: E402
from mailrouter.config import Config, ConfigError, ExecutorTarget  # noqa: E402
from mailrouter.rules import MailView, load_rules, new_entry  # noqa: E402

SECRET = "k" * 43
FP = "12:73:78:54:CA:9F:F4:35:3E:7F:F9:94:6D:01:43:93:83:92:7A:C3:3B:A7:83:D8:60:EC:A7:15:3C:C2:0E:78"


def write_config(tmp_path, executors: str) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n" + executors,
                 encoding="utf-8")
    return p


def test_several_executors_in_config(tmp_path, monkeypatch):
    monkeypatch.setenv("EXEC_B_SECRET", SECRET)
    cfg = Config.load(write_config(tmp_path, f"""
executors:
  fileserver: {{url: "https://fs.example.com/", client_id: mr-prod, secret: "{SECRET}", fingerprint: "{FP}"}}
  workstation-7:
    url: https://ws7.example.com:8443
    client_id: mr-prod
    secret: ${{EXEC_B_SECRET}}
    fingerprint: "{FP.replace(':', '').lower()}"
    timeout: 30
"""))
    assert set(cfg.executors) == {"fileserver", "workstation-7"}
    fs = cfg.executors["fileserver"]
    assert fs.url == "https://fs.example.com" and fs.fingerprint == FP.replace(":", "").lower() and fs.timeout == 120
    assert cfg.executors["workstation-7"].timeout == 30 and cfg.executors["workstation-7"].secret == SECRET


@pytest.mark.parametrize("entry,msg", [
    ('{url: "http://x", client_id: a, secret: "%s"}' % SECRET, "https://"),
    ('{url: "https://x", client_id: "a b", secret: "%s"}' % SECRET, "client_id"),
    ('{url: "https://x", client_id: a, secret: short}', "secret"),
    ('{url: "https://x", client_id: a, secret: "%s", fingerprint: "AB:CD"}' % SECRET, "fingerprint"),
])
def test_invalid_executor_config(tmp_path, entry, msg):
    with pytest.raises(ConfigError, match=msg):
        Config.load(write_config(tmp_path, f"executors:\n  x: {entry}\n"))


def rules(tmp_path, **kw):
    p = tmp_path / "rules.json"
    p.write_text(json.dumps([new_entry(name="Run", senders=["*"], mailbox="box@x.de", target_folder="Done",
                                       actions=["executor"], **kw)]), encoding="utf-8")
    return load_rules(p, get_actions())


def test_rule_fields_and_validation(tmp_path):
    rs = rules(tmp_path, executor="fileserver", executor_command="ticket-import",
               extra={"params": {"queue": "{searchregex1}"}})
    assert not rs.errors, rs.errors
    assert rs.rules[0].params["executor"] == "fileserver" and rs.rules[0].params["executor_command"] == "ticket-import"
    rs = rules(tmp_path, executor="", executor_command="")
    assert rs.errors and "Executor" in rs.errors[0]


class FakeGraph:
    def __init__(self):
        self.mime_calls = []

    def get_mime(self, message_id):
        self.mime_calls.append(message_id)
        return b"Subject: Order 4711\r\n\r\nHello"


def context(params: dict, graph=None):
    target = ExecutorTarget("fileserver", "https://fs.example.com", "mr-prod", SECRET, "ab" * 32, 60)
    cfg = types.SimpleNamespace(executors={"fileserver": target})
    rule = types.SimpleNamespace(name="Run", params={"executor": "fileserver", "executor_command": "import",
                                                     "message": "", **params})
    mail = MailView(id="M1", sender="a@b.de", sender_name="A", subject="Order 4711", body="text",
                    received="2026-12-09T10:00:00Z", raw={"internetMessageId": "<x@y>"})
    return ActionContext(mail=mail, rule=rule, graph=graph or FakeGraph(), config=cfg,
                         template_vars={"mailbox": "box@x.de", "subject": "Order 4711", "link": "L"}, http=None)


def test_run_sends_mail_and_params(monkeypatch):
    sent = {}

    def fake_call(target, path, payload, **kw):
        sent.update(target=target, path=path, payload=payload)
        return 200, {"status": "finished", "exit_code": 0, "job_id": "J1"}

    monkeypatch.setattr(ex, "call", fake_call)
    g = FakeGraph()
    result = ex.Executor().run(context({"params": {"queue": "Q-{subject}"}}, g))
    assert "exit 0" in result and sent["path"] == "/v1/execute" and g.mime_calls == ["M1"]
    p = sent["payload"]
    assert p["command"] == "import" and p["params"] == {"queue": "Q-Order 4711"}
    assert base64.b64decode(p["eml"]).startswith(b"Subject: Order 4711")
    assert p["mail"]["subject"] == "Order 4711" and p["mail"]["internet_message_id"] == "<x@y>"


def test_named_groups_are_sent_as_params(monkeypatch):
    sent = {}
    monkeypatch.setattr(ex, "call", lambda t, p, payload, **kw: (sent.update(payload) or
                                                           (200, {"status": "finished", "exit_code": 0})))
    ex.Executor().run(context({"search_regex": r"(?P<word>t\w+)(?P<none>z)?",
                               "params": {"regex-none": "explicit", "q": "1"}, "send_eml": False}))
    assert sent["params"] == {"regex-word": "text", "regex-none": "explicit", "q": "1"}   # explicit params win


def test_run_without_eml_and_results(monkeypatch):
    answers = iter([(202, {"status": "started", "job_id": "J2"}),
                    (200, {"status": "finished", "exit_code": 2, "stderr": "boom", "job_id": "J3"}),
                    (200, {"status": "timeout", "exit_code": 1, "job_id": "J4"}),
                    (403, {"error": "client may not run 'import'"})])
    monkeypatch.setattr(ex, "call", lambda t, p, payload, **kw: next(answers))
    g = FakeGraph()
    assert "started" in ex.Executor().run(context({"send_eml": False}, g)) and not g.mime_calls
    with pytest.raises(ActionError, match="exit code 2.*boom"):
        ex.Executor().run(context({}))
    with pytest.raises(ActionError, match="timeout"):
        ex.Executor().run(context({}))
    with pytest.raises(ActionError, match="403"):
        ex.Executor().run(context({}))
    with pytest.raises(ActionError, match="not configured"):
        ex.Executor().run(context({"executor": "nope"}))


def test_signature_matches_protocol():
    h = ex.sign_request(SECRET, "mr-prod", "POST", "/v1/execute", b"{}", ts=1700000000, nonce="ab" * 16)
    msg = "MRX1\nmr-prod\n1700000000\n" + "ab" * 16 + "\nPOST\n/v1/execute\n" + hashlib.sha256(b"{}").hexdigest()
    assert h["X-MRX-Signature"] == "v1=" + hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()


def test_rule_form_offers_configured_executors(tmp_path, monkeypatch):
    import re
    from mailrouter.web import create_app
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    path = write_config(tmp_path, f"""executors:
  fileserver: {{url: "https://fs.example.com", client_id: mr, secret: "{SECRET}", fingerprint: "{FP}"}}
  ws7: {{url: "https://ws7.example.com", client_id: mr, secret: "{SECRET}"}}
""")
    app = create_app(path)
    app.config["TESTING"] = True
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token}).status_code == 302
    html = c.get("/rules/new").get_data(as_text=True)
    assert 'value="executor"' in html and 'name="executor_command"' in html
    assert '<option value="fileserver">' in html and '<option value="ws7">' in html
    assert "fs.example.com" not in html and SECRET not in html              # nothing secret in the page


# ------------------------------------------------------------------ web UI: manage executors
def admin_client(tmp_path, monkeypatch, executors: str = ""):
    import re
    from mailrouter.web import create_app
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    app = create_app(write_config(tmp_path, executors))
    app.config["TESTING"] = True
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token}).status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def test_executors_page_create_edit_rename_delete(tmp_path, monkeypatch):
    from mailrouter.rules import read_entries, save_entries
    c = admin_client(tmp_path, monkeypatch, f"""executors:
  legacy: {{url: "https://legacy.example.com", client_id: mr, secret: "{SECRET}", fingerprint: "{FP}"}}
""")
    page = c.get("/executors").get_data(as_text=True)
    assert "legacy" in page and "config.yaml" in page and SECRET not in page
    assert c.get("/executors/legacy/edit").status_code == 302                   # config.yaml entries are read-only

    form = {"_csrf": c.csrf, "name": "fileserver", "url": "https://fs.example.com:8443/", "client_id": "mr-prod",
            "secret": SECRET, "fingerprint": FP.replace(":", " "), "timeout": "60", "active": "on"}
    r = c.post("/executors/new", data={**form, "secret": "short"})
    assert r.status_code == 400 and "secret missing or shorter than 32 characters" in r.get_data(as_text=True).lower()
    r = c.post("/executors/new", data={**form, "name": "bad name"})
    assert r.status_code == 400 and "letters, digits" in r.get_data(as_text=True)
    assert c.post("/executors/new", data={**form, "name": "legacy"}).status_code == 400     # name taken
    assert c.post("/executors/new", data=form).status_code == 302
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["executors"]["fileserver"]
    assert saved == {"url": "https://fs.example.com:8443", "client_id": "mr-prod", "secret": SECRET,
                     "fingerprint": FP, "timeout": 60, "active": True}
    cfg = Config.load(tmp_path / "config.yaml")
    assert set(cfg.executors) == {"legacy", "fileserver"} and cfg.executors["fileserver"].timeout == 60

    edit = c.get("/executors/fileserver/edit").get_data(as_text=True)
    assert "fs.example.com:8443" in edit and SECRET not in edit and "unchanged" in edit

    # a rule uses it; renaming (secret left empty = kept) moves the rule along, deleting is refused while used
    save_entries(tmp_path / "rules.json", [new_entry(name="Import", mailbox="box@x.de", senders=["*"],
                                                     actions=["executor"], executor="fileserver",
                                                     executor_command="ticket-import", target_folder="Done")])
    assert c.post("/executors/fileserver/edit", data={**form, "name": "fs1", "secret": ""}).status_code == 302
    assert Config.load(tmp_path / "config.yaml").executors["fs1"].secret == SECRET
    assert read_entries(tmp_path / "rules.json")[0]["executor"] == "fs1"
    c.post("/executors/fs1/delete", data={"_csrf": c.csrf})
    assert "fs1" in Config.load(tmp_path / "config.yaml").executors                # still used -> kept
    save_entries(tmp_path / "rules.json", [])
    c.post("/executors/fs1/delete", data={"_csrf": c.csrf})
    assert set(Config.load(tmp_path / "config.yaml").executors) == {"legacy"}
    assert "executors" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))


def test_executor_connection_test_and_fingerprint(tmp_path, monkeypatch):
    c = admin_client(tmp_path, monkeypatch, f"""executors:
  fs: {{url: "https://fs.example.com", client_id: mr, secret: "{SECRET}", fingerprint: "{FP}"}}
""")
    seen = []

    def fake_call(target, path, payload, **kw):
        seen.append((target.name, target.secret, path))
        return 200, {"status": "ok", "version": "1.0.0", "client": target.client_id, "commands": ["archive"]}

    monkeypatch.setattr(ex, "call", fake_call)
    r = c.post("/executors/test", data={"_csrf": c.csrf, "name": "fs"}).get_json()
    assert r["ok"] and r["commands"] == ["archive"] and r["pinned"] and seen[-1] == ("fs", SECRET, "/v1/ping")
    # unsaved form values
    r = c.post("/executors/test", data={"_csrf": c.csrf, "name": "new", "url": "https://n.example.com",
                                        "client_id": "mr", "secret": SECRET, "fingerprint": "", "timeout": "30"})
    assert r.get_json()["ok"] and r.get_json()["pinned"] is False
    r = c.post("/executors/test", data={"_csrf": c.csrf, "url": "http://x", "client_id": "mr", "secret": SECRET})
    assert r.status_code == 400 and "https" in r.get_json()["message"]

    def failing(target, path, payload, **kw):
        raise ActionError("executor 'fs' not reachable: timed out")
    monkeypatch.setattr(ex, "call", failing)
    r = c.post("/executors/test", data={"_csrf": c.csrf, "name": "fs"})
    assert r.status_code == 502 and "not reachable" in r.get_json()["message"]

    with pytest.raises(ActionError, match="URL first"):
        ex.fetch_fingerprint("fs.example.com")
    monkeypatch.setattr(ex, "fetch_fingerprint", lambda url: FP)
    assert c.post("/executors/fingerprint", data={"_csrf": c.csrf, "url": "https://fs.example.com"}).get_json() \
        == {"ok": True, "fingerprint": FP}


def _wrapped(inner: BaseException) -> Exception:
    """Like requests: ConnectionError(ProtocolError(msg, inner))."""
    import urllib3
    import requests
    return requests.exceptions.ConnectionError(urllib3.exceptions.ProtocolError("Connection aborted.", inner))


@pytest.mark.parametrize("exc,hint", [
    (_wrapped(BrokenPipeError(32, "Broken pipe")), ex.HINT_CLOSED),                     # Linux / Docker
    (_wrapped(ConnectionAbortedError(10053, "aborted")), ex.HINT_CLOSED),               # Windows
    (_wrapped(ConnectionResetError(104, "Connection reset by peer")), ex.HINT_CLOSED),
    (__import__("requests").exceptions.SSLError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation "
                                                "of protocol"), ex.HINT_CLOSED),
    (_wrapped(ConnectionRefusedError(111, "Connection refused")), ex.HINT_REFUSED),
    (__import__("requests").exceptions.ConnectTimeout("timed out"), ex.HINT_TIMEOUT),
    (__import__("requests").exceptions.ConnectionError("NameResolutionError: Failed to resolve 'x'"), ex.HINT_DNS),
    (__import__("requests").exceptions.SSLError('Fingerprints did not match. Expected "ab", got "cd"'), None),
    (__import__("requests").exceptions.ConnectionError("something else"), None),
])
def test_connection_hints(exc, hint):
    assert ex.connection_hint(exc) == hint


def test_closed_connection_message_points_to_access_list(monkeypatch):
    import requests

    class Boom:
        def mount(self, *a): pass
        def close(self): pass
        def post(self, *a, **k):
            raise _wrapped(BrokenPipeError(32, "Broken pipe"))

    monkeypatch.setattr(ex, "_Session", Boom)
    target = ExecutorTarget("pc-joerg", "https://pc-joerg:44443", "mr", SECRET, "ab" * 32, 30)
    with pytest.raises(ActionError, match="executor 'pc-joerg' not reachable: .*access.txt"):
        ex.call(target, "/v1/execute", {})


# ------------------------------------------------------------------ "ignore executor errors"
def test_ignore_errors_logs_but_succeeds(monkeypatch, caplog):
    import logging
    answers = iter([(200, {"status": "finished", "exit_code": 3, "stderr": "disk full", "job_id": "J5"}),
                    (200, {"status": "finished", "exit_code": 3, "stderr": "disk full", "job_id": "J6"})])
    monkeypatch.setattr(ex, "call", lambda t, p, payload, **kw: next(answers))
    with pytest.raises(ActionError, match="exit code 3"):              # off: the action fails as before
        ex.Executor().run(context({}))
    caplog.set_level(logging.INFO)
    result = ex.Executor().run(context({"executor_ignore_errors": True}))
    assert "error ignored" in result and "disk full" in result
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "[box@x.de]" in errors[0].getMessage() and "exit code 3" in errors[0].getMessage()
    assert "Order 4711" in errors[0].getMessage()

    def unreachable(t, p, payload, **kw):
        raise ActionError("executor 'fileserver' not reachable: timed out")
    monkeypatch.setattr(ex, "call", unreachable)
    assert "not reachable" in ex.Executor().run(context({"executor_ignore_errors": "yes"}))
    # an unknown executor (configuration error) is ignored too, but logged
    assert "not configured" in ex.Executor().run(context({"executor": "nope", "executor_ignore_errors": True}))


def test_ignore_errors_field_in_rules_and_form(tmp_path, monkeypatch):
    from mailrouter.rules import normalize_entry, read_entries
    assert normalize_entry({"executor_ignore_errors": "ja"})["executor_ignore_errors"] is True
    assert normalize_entry({})["executor_ignore_errors"] is False
    c = admin_client(tmp_path, monkeypatch, f"""executors:
  fs: {{url: "https://fs.example.com", client_id: mr, secret: "{SECRET}", fingerprint: "{FP}"}}
""")
    form = {"_csrf": c.csrf, "name": "Import", "priority": "10", "active": "on", "senders": "*", "mailbox": "box@x.de",
            "actions": ["executor"], "executor": "fs", "executor_command": "import", "target_folder": "Done",
            "executor_ignore_errors": "on"}
    assert c.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["executor_ignore_errors"] is True
    rs = load_rules(tmp_path / "rules.json", get_actions(), ["box@x.de"])
    assert rs.rules[0].params["executor_ignore_errors"] is True
    assert 'name="executor_ignore_errors"' in c.get(f"/rules/{e['id']}").get_data(as_text=True)
    c.post(f"/rules/{e['id']}", data={k: v for k, v in form.items() if k != "executor_ignore_errors"})
    assert read_entries(tmp_path / "rules.json")[0]["executor_ignore_errors"] is False


# ------------------------------------------------------------------ "executor active"
def test_inactive_executor_is_skipped_and_noted(monkeypatch, caplog):
    import logging
    called = []
    monkeypatch.setattr(ex, "call", lambda *a: called.append(a) or (200, {"status": "finished", "exit_code": 0}))
    ctx = context({})
    ctx.config.executors["fileserver"].active = False
    caplog.set_level(logging.INFO)
    g = ctx.graph
    result = ex.Executor().run(ctx)
    assert "inactive" in result and not called and not g.mime_calls          # nothing sent, no .eml fetched
    notes = [r for r in caplog.records if "inactive" in r.getMessage()]
    assert len(notes) == 1 and notes[0].levelno == logging.WARNING
    assert "[box@x.de]" in notes[0].getMessage() and "'import' not run" in notes[0].getMessage()


def test_active_flag_in_config_and_web(tmp_path, monkeypatch):
    cfg = Config.load(write_config(tmp_path, f"""executors:
  a: {{url: "https://a.example.com", client_id: mr, secret: "{SECRET}"}}
  b: {{url: "https://b.example.com", client_id: mr, secret: "{SECRET}", active: false}}
"""))
    assert cfg.executors["a"].active is True and cfg.executors["b"].active is False
    c = admin_client(tmp_path, monkeypatch)
    form = {"_csrf": c.csrf, "name": "fs", "url": "https://fs.example.com", "client_id": "mr", "secret": SECRET,
            "fingerprint": FP, "timeout": "60"}                                  # checkbox not ticked
    assert c.post("/executors/new", data=form).status_code == 302
    assert Config.load(tmp_path / "config.yaml").executors["fs"].active is False
    page = c.get("/executors").get_data(as_text=True)
    assert ">inactive<" in page and ">Activate<" in page
    c.post("/executors/fs/toggle", data={"_csrf": c.csrf})
    assert Config.load(tmp_path / "config.yaml").executors["fs"].active is True
    assert "checked" in c.get("/executors/fs/edit").get_data(as_text=True).split('name="active"')[1][:20]
    c.post("/executors/fs/toggle", data={"_csrf": c.csrf})
    assert Config.load(tmp_path / "config.yaml").executors["fs"].active is False
    assert c.post("/executors/nope/toggle", data={"_csrf": c.csrf}).status_code == 404


# ------------------------------------------------------------------ test run with a dummy mail
def test_test_mail_is_a_real_eml():
    import email
    mail, eml = ex.test_mail(subject="Order 4711", sender="x@y.de", body="Ticket 12", app="Demo")
    assert mail["subject"] == "Order 4711" and mail["sender"] == "x@y.de" and mail["test"] is True
    m = email.message_from_bytes(eml)
    assert m["Subject"] == "Order 4711" and m["From"] == "x@y.de"
    parts = [p.get_filename() for p in m.walk() if p.get_filename()]
    assert parts == ["test-attachment.txt"]
    d, _ = ex.test_mail(app="Demo")                        # defaults
    assert d["subject"] == "MailRouter test – Demo" and "test mail" in d["body"]


def test_run_test_endpoint(tmp_path, monkeypatch):
    c = admin_client(tmp_path, monkeypatch)
    assert c.post("/executors/new", data={"_csrf": c.csrf, "name": "fs", "url": "https://fs.example.com",
                                          "client_id": "mr", "secret": SECRET, "fingerprint": FP,
                                          "timeout": "60"}).status_code == 302          # saved inactive
    sent = {}

    def fake_call(target, path, payload, **kw):
        sent.update(target=target, path=path, payload=payload)
        return 200, {"status": "finished", "exit_code": 0, "stdout": "imported 1", "seconds": 0.4, "job_id": "J9"}

    monkeypatch.setattr(ex, "call", fake_call)
    base = {"_csrf": c.csrf, "orig": "fs", "name": "fs", "url": "https://fs.example.com", "client_id": "mr",
            "secret": "", "fingerprint": FP, "timeout": "60"}
    r = c.post("/executors/run-test", data={**base, "command": "import", "params": "queue=Q-{subject:5}\n\nprio = high",
                                             "subject": "Order 4711", "send_eml": "on"}).get_json()
    assert r.get("ok"), r
    assert r["exit_code"] == 0 and r["stdout"] == "imported 1"
    assert sent["target"].secret == SECRET                 # empty secret field → the saved one, inactive is fine
    p = sent["payload"]
    assert sent["path"] == "/v1/execute" and p["command"] == "import"
    assert p["params"] == {"queue": "Q-Orde…", "prio": "high"} and p["mail"]["subject"] == "Order 4711"
    assert base64.b64decode(p["eml"]).startswith(b"Subject: Order 4711")
    assert p["mail"]["link"].startswith("https://example.invalid/mailrouter-test/test-") and p["mail"]["message"] == ""
    c.post("/executors/run-test", data={**base, "command": "import"})
    assert "eml" not in sent["payload"]                    # checkbox off
    # link and message: entered values, placeholders filled from the dummy mail, also usable in parameters
    r = c.post("/executors/run-test", data={**base, "command": "import", "subject": "Order 4711",
                                             "link": "https://outlook.example/x", "message": "New: {subject} ({link})",
                                             "params": "m={message:6}" + chr(10) + "l={link}"}).get_json()
    m = sent["payload"]["mail"]
    assert m["link"] == "https://outlook.example/x" and m["message"] == "New: Order 4711 (https://outlook.example/x)"
    assert sent["payload"]["params"] == {"m": "New:…", "l": "https://outlook.example/x"}
    assert r["link"] == m["link"] and r["message"] == m["message"]
    # validation, failures, refusals
    assert c.post("/executors/run-test", data={**base, "command": ""}).status_code == 400
    assert "line 1" in c.post("/executors/run-test", data={**base, "command": "x", "params": "nope"}).get_json()["message"]
    monkeypatch.setattr(ex, "call", lambda *a: (200, {"status": "finished", "exit_code": 2, "stderr": "boom"}))
    r = c.post("/executors/run-test", data={**base, "command": "import"}).get_json()
    assert r["done"] and not r["ok"] and r["exit_code"] == 2 and r["stderr"] == "boom"
    monkeypatch.setattr(ex, "call", lambda *a: (404, {"error": "unknown command 'x'"}))
    r = c.post("/executors/run-test", data={**base, "command": "x"}).get_json()
    assert not r.get("done") and "unknown command" in r["message"]

    def down(*a):
        raise ActionError("not reachable")
    monkeypatch.setattr(ex, "call", down)
    assert c.post("/executors/run-test", data={**base, "command": "x"}).status_code == 502
    assert "Run test command" in c.get("/executors/fs/edit").get_data(as_text=True)
