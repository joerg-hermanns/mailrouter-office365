"""Message Router action (3.23): protocol against a small fake server, action, settings page."""
import hashlib
import json
import re
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import messagerouter as mr  # noqa: E402


class FakeServer:
    """The server side of the Message Router protocol – enough for register / send / unknown key."""

    def __init__(self, approve=True):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.spki = mr._spki(self.key.public_key())
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.approve = approve
        self.registered: dict[bytes, dict] = {}      # key id -> {"spki", "status", "identity"}
        self.sent: list[dict] = []
        self.forget = False
        self._stop = False
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    @property
    def fingerprint(self):
        return mr.group_fp(hashlib.sha256(self.spki).hexdigest())

    def close(self):
        self._stop = True
        self.sock.close()

    def answer(self, key_id, pk, request, body, to):
        body = {"t": body.pop("t"), "id": "a" + request["id"][:20], "re": request["id"],
                "ts": request["ts"], **body}
        header = mr.MAGIC + bytes([mr.SEALED, mr.TO_CLIENT]) + key_id + bytes(range(12))
        self.sock.sendto(header + AESGCM(pk).encrypt(header[-12:], json.dumps(body).encode(), header), to)

    def loop(self):
        while not self._stop:
            try:
                data, frm = self.sock.recvfrom(65536)
            except OSError:
                return
            if data[:4] != mr.MAGIC or data[5] != mr.TO_SERVER:
                continue
            kind = data[4]
            if kind == mr.HELLO and len(data) >= 128:
                self.sock.sendto(mr.MAGIC + bytes([mr.HELLO_REPLY, mr.TO_CLIENT]) + self.spki, frm)
            elif kind == mr.SEALED_WITH_KEY:
                n = int.from_bytes(data[6:8], "big")
                spki = data[8:8 + n]
                hl = 8 + n + 12
                pk = mr.derive_key(self.key, spki, spki, self.spki)
                msg = json.loads(AESGCM(pk).decrypt(data[hl - 12:hl], data[hl:], data[:hl]))
                assert list(msg)[0] == "t" and msg["t"] == "register" and msg["kind"] == "sender"
                kid = hashlib.sha256(spki).digest()[:16]
                reg = self.registered.setdefault(kid, {"spki": spki, "status": "approved" if self.approve else "pending",
                                                       "identity": msg["identity"]})
                self.answer(kid, pk, msg, {"t": "status", "status": reg["status"],
                                           "text": None if reg["status"] == "approved" else "Waiting"}, frm)
            elif kind == mr.SEALED:
                kid = data[6:22]
                reg = None if self.forget else self.registered.get(kid)
                if not reg:
                    self.forget = False
                    self.sock.sendto(mr.MAGIC + bytes([mr.UNKNOWN_KEY, mr.TO_CLIENT]) + kid, frm)
                    continue
                pk = mr.derive_key(self.key, reg["spki"], reg["spki"], self.spki)
                hl = 6 + 16 + 12
                msg = json.loads(AESGCM(pk).decrypt(data[hl - 12:hl], data[hl:], data[:hl]))
                if msg["t"] == "send":
                    if reg["status"] != "approved":
                        self.answer(kid, pk, msg, {"t": "sendResult", "ok": False,
                                                   "error": "not yet approved – on the server: MessageRouterServer approve X"}, frm)
                    elif any(t == "@nope" for t in msg["to"]):
                        self.answer(kid, pk, msg, {"t": "sendResult", "ok": False, "error": "Unknown group(s): @nope"}, frm)
                    else:
                        self.sent.append(msg)
                        self.answer(kid, pk, msg, {"t": "sendResult", "ok": True, "msgId": "m1",
                                                   "recipients": ["max@x.de"], "unknownUsers": [], "onlineClients": 1}, frm)


@pytest.fixture
def server():
    s = FakeServer()
    yield s
    s.close()


def cfg(server, **kw):
    return mr.settings({"messagerouter": {"enabled": True, "server": f"127.0.0.1:{server.port}", **kw}})


def test_keys_and_packets(tmp_path):
    k = mr.SenderKey.load_or_create(tmp_path / mr.KEY_FILE)
    k2 = mr.SenderKey.load_or_create(tmp_path / mr.KEY_FILE)
    assert k.spki == k2.spki and len(k.short_id) == 16 and k.short_id == k.key_id[:8].hex().upper()
    assert len(mr.normalize_fp(k.fingerprint)) == 64
    assert len(mr.hello_packet()) == 128
    assert mr.server_address({"server": "mr.local", "port": 1}) == ("mr.local", 1)
    assert mr.server_address({"server": "mr.local:5000", "port": 1}) == ("mr.local", 5000)
    assert mr.server_address({"server": "[::1]:7", "port": 1}) == ("::1", 7)
    m = mr.message("send", to=["@it"])
    assert list(m)[:3] == ["t", "id", "ts"] and len(m["id"]) == 24


def test_check_pending_then_approved_and_pin(tmp_path, server):
    server.approve = False
    st = mr.check(cfg(server), tmp_path)
    assert st["reachable"] and st["status"] == "pending" and not st["ok"] and st["short_id"] in st["error"]
    assert st["server_fingerprint"] == server.fingerprint
    next(iter(server.registered.values()))["status"] = "approved"
    st = mr.check(cfg(server, fingerprint=server.fingerprint), tmp_path)
    assert st["ok"] and st["error"] == ""
    st = mr.check(cfg(server, fingerprint="AB" * 32), tmp_path)
    assert not st["ok"] and "server key has changed" in st["error"]


def test_send_and_reregister(tmp_path, server):
    s = cfg(server)
    res = mr.send(s, tmp_path, ["@it", "max@x.de"], "Titel äöü", "Zeile 1\nZeile 2", "HIGH", 30, "Max")
    assert res["ok"] and res["msgId"] == "m1"
    sent = server.sent[-1]
    assert sent["to"] == ["@it", "max@x.de"] and sent["title"] == "Titel äöü" and sent["text"] == "Zeile 1\nZeile 2"
    assert sent["severity"] == "High" and sent["timeoutSeconds"] == 30 and sent["fromLabel"] == "Max"
    server.forget = True                       # server lost the registration: UNKNOWN_KEY → register again → send
    assert mr.send(s, tmp_path, ["@it"], "t", "x")["ok"] and len(server.sent) == 2
    with pytest.raises(mr.MessageRouterError, match="Unknown group"):
        mr.send(s, tmp_path, ["@nope"], "t", "x")


def test_send_not_approved(tmp_path, server):
    server.approve = False
    with pytest.raises(mr.NotApproved):
        mr.send(cfg(server), tmp_path, ["@it"], "t", "x")


def test_unreachable(tmp_path):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))                       # a port nobody answers on
    port = s.getsockname()[1]
    st = mr.check(mr.settings({"messagerouter": {"server": f"127.0.0.1:{port}"}}), tmp_path, timeout=1.5)
    s.close()
    assert not st["reachable"] and "not responding" in st["error"]


def test_remember_pin(tmp_path):
    from mailrouter.config import Config
    cp = tmp_path / "config.yaml"
    Config.write_overrides(cp, {"messagerouter": {"enabled": True, "server": "x"}})
    s = mr.settings(Config.read_overrides(cp))
    assert mr.remember_pin(cp, s, {"reachable": True, "server_fingerprint": "AB12 " * 16})
    assert Config.read_overrides(cp)["messagerouter"]["fingerprint"] == "AB12" * 16
    assert not mr.remember_pin(cp, mr.settings(Config.read_overrides(cp)), {"reachable": True, "server_fingerprint": "CD"})


# ------------------------------------------------------------------ action
def test_action_validate_and_run(tmp_path, server, monkeypatch):
    from mailrouter.actions import ActionContext, get_actions
    from mailrouter.config import Config
    from mailrouter.rules import build_ruleset, new_entry
    act = get_actions()["messagerouter"]
    assert act.validate({"recipients": [], "messagerouter_severity": "LOW", "messagerouter_timeout": 0})
    assert "UPNs" in act.validate({"recipients": ["no spaces allowed"], "messagerouter_timeout": 0})[0]
    assert act.validate({"recipients": ["@it", "max@x.de", "{searchregex1}"], "messagerouter_severity": "critical",
                         "messagerouter_timeout": 0}) == []
    assert act.validate({"recipients": ["@it"], "messagerouter_severity": "LOUD", "messagerouter_timeout": -1})

    rs = build_ruleset([new_entry(name="Pop", senders=["*"], actions=["messagerouter", "move"], target_folder="Z",
                                  mailbox="box@x.de", messagerouter_recipients=["@it"],
                                  messagerouter_subject="Alarm: {subject}", messagerouter_severity="high",
                                  messagerouter_timeout="60")], get_actions())
    assert not rs.errors, rs.errors
    rule = rs.rules[0]
    params = rule.params_for("messagerouter")
    assert params["recipients"] == ["@it"] and params["messagerouter_severity"].upper() == "HIGH"

    Config.write_overrides(tmp_path / "config.yaml", {"messagerouter": {
        "enabled": True, "server": f"127.0.0.1:{server.port}", "from_label": "{sender_name}"}})
    from dataclasses import replace
    mail = SimpleNamespace(subject="Disk full", body="C: 99 %\n*not bold*", sender="mon@x.de")
    ctx = ActionContext(mail=mail, rule=replace(rule, params=params),
                        graph=None, config=SimpleNamespace(settings_file=tmp_path / "settings.json"),
                        template_vars={"subject": "Disk full", "sender_name": "Monitoring"}, http=None)
    out = act.run(ctx)
    assert "pop-up m1 sent to 1 user(s), 1 client(s) online" in out
    sent = server.sent[-1]
    assert sent["title"] == "Alarm: Disk full" and sent["text"] == "C: 99 %\n*not bold*" and sent["format"] == "plain"
    assert sent["severity"] == "High" and sent["timeoutSeconds"] == 60 and sent["fromLabel"] == "Monitoring"

    ctx.rule = replace(rule, params={**params, "message": "**{subject}**"})
    act.run(ctx)
    assert server.sent[-1]["text"] == "**Disk full**" and server.sent[-1]["format"] == "markup"

    Config.write_overrides(tmp_path / "config.yaml", {"messagerouter": {"enabled": False, "server": "x"}})
    with pytest.raises(Exception, match="switched off"):
        act.run(ctx)
    Config.write_overrides(tmp_path / "config.yaml", {"messagerouter": {"enabled": False, "server": "x",
                                                                        "ignore_errors": True}})
    assert act.run(ctx).startswith("pop-up failed – error ignored: Message Router is switched off")
    Config.write_overrides(tmp_path / "config.yaml", {"messagerouter": {
        "enabled": True, "server": f"127.0.0.1:{server.port}", "ignore_errors": True}})
    ctx.rule = replace(rule, params={**params, "recipients": ["@nope"]})
    assert "error ignored: Message Router: Unknown group" in act.run(ctx)


# ------------------------------------------------------------------ settings page
def test_settings_page(tmp_path, monkeypatch, server):
    from test_web import csrf_of
    from mailrouter.web import create_app
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n",
                                          encoding="utf-8")
    app = create_app(tmp_path / "config.yaml")
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        token = s["csrf"]
    html = c.get("/settings").get_data(as_text=True)
    assert 'id="messagerouter-card"' in html and "not set up yet" not in html
    r = c.post("/settings/messagerouter", data={"_csrf": token, "op": "save", "enabled": "on", "server": ""},
               follow_redirects=True).get_data(as_text=True)
    assert "enter the server or switch it off" in r
    server.approve = False
    r = c.post("/settings/messagerouter", data={"_csrf": token, "op": "check", "enabled": "on",
                                                 "server": f"127.0.0.1:{server.port}", "port": "47800",
                                                 "name": "MailRouter Test", "from_label": "{sender_name}",
                                                 "ignore_errors": "on"},
               follow_redirects=True).get_data(as_text=True)
    assert "waiting for approval: ID" in r
    ov = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["messagerouter"]
    assert ov["fingerprint"] == mr.normalize_fp(server.fingerprint) and ov["name"] == "MailRouter Test"   # remembered
    assert ov["ignore_errors"] is True and 'name="ignore_errors" checked' in r
    key = mr.own_key(tmp_path)
    assert key and key.short_id in r and next(iter(server.registered.values()))["identity"] == "MailRouter Test"
    next(iter(server.registered.values()))["status"] = "approved"
    r = c.post("/settings/messagerouter", data={"_csrf": token, "op": "check", "enabled": "on",
                                                 "server": f"127.0.0.1:{server.port}", "port": "47800",
                                                 "name": "MailRouter Test", "fingerprint": ov["fingerprint"]},
               follow_redirects=True).get_data(as_text=True)
    assert "approved" in r and "connected · approved" in r
    assert "Message Router" in c.get("/").get_data(as_text=True).split('id="dash-actions"')[1]
    form = c.get("/rules/new").get_data(as_text=True)
    assert 'name="messagerouter_severity"' in form and "Message Router not set up yet" not in form
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(c.get("/settings/backup.zip").data))
    assert mr.KEY_FILE in z.namelist()
    r = c.post("/settings/messagerouter", data={"_csrf": token, "op": "new_key"}, follow_redirects=True)
    assert mr.own_key(tmp_path).short_id != key.short_id and "New key created" in r.get_data(as_text=True)
    assert re.search(r"fingerprint must|64 hex", c.post("/settings/messagerouter", data={
        "_csrf": token, "op": "save", "server": "x", "fingerprint": "abc"}, follow_redirects=True).get_data(as_text=True))
