"""MailRouter Executor: starts a command on a Windows machine (server or workstation) and sends the mail along.

Several executor instances can be configured in config.yaml:

    executors:
      fileserver:
        url: https://fileserver.example.com          # port 443 by default
        client_id: mailrouter-prod                   # as created with "python -m executor add-client" there
        secret: ${EXECUTOR_FILESERVER_SECRET}
        fingerprint: "12:73:…:0E:78"                 # SHA-256 of the executor's TLS certificate
        timeout: 120                                 # seconds to wait for the command

The rule names the executor and the command (configured on the executor – MailRouter cannot send arbitrary command
lines unless the executor explicitly allows it for this client). Extra JSON:
    {"params": {"queue": "{searchregex1}"}}   values for {param:NAME} on the executor (placeholders are filled)
    {"send_eml": false}                       do not send the complete mail (MIME) – metadata only
    {"inline": {"run": ["C:\\\\Tools\\\\x.exe", "{eml}"]}}   own command line (only if allow_inline is set there)

Security: HTTPS with the executor's certificate pinned (checked in the TLS handshake, before anything is sent),
every request signed with HMAC-SHA256 (client id, timestamp, one-time nonce, body hash), the answer signed too.
The protocol is described in the executor project (executor/security.py).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import warnings

import requests
import urllib3
from requests.adapters import HTTPAdapter

_Session = requests.Session      # own reference: the demo replaces requests.Session with a fake

from ..templating import render
from . import ActionContext, ActionError, register

PATH = "/v1/execute"


def sign_request(secret: str, client: str, method: str, path: str, body: bytes,
                 ts: int | None = None, nonce: str | None = None) -> dict[str, str]:
    ts_s = str(int(time.time() if ts is None else ts))
    nonce = nonce or secrets.token_hex(16)
    msg = "\n".join(["MRX1", client, ts_s, nonce, method.upper(), path, hashlib.sha256(body).hexdigest()])
    mac = hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
    return {"X-MRX-Client": client, "X-MRX-Timestamp": ts_s, "X-MRX-Nonce": nonce, "X-MRX-Signature": f"v1={mac}"}


def response_signature(secret: str, nonce: str, status: int, body: bytes) -> str:
    msg = "\n".join(["MRX1-RESPONSE", nonce, str(status), hashlib.sha256(body).hexdigest()])
    return "v1=" + hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


class PinnedAdapter(HTTPAdapter):
    """Accepts only the certificate with this SHA-256 fingerprint (checked during the TLS handshake)."""

    def __init__(self, fingerprint: str, **kw):
        self.fingerprint = fingerprint
        super().__init__(**kw)

    def init_poolmanager(self, *args, **kw):
        kw.update(assert_fingerprint=self.fingerprint, cert_reqs="CERT_NONE", assert_hostname=False)
        return super().init_poolmanager(*args, **kw)

    def cert_verify(self, conn, url, verify, cert):
        conn.cert_reqs = "CERT_NONE"
        conn.assert_fingerprint = self.fingerprint
        conn.assert_hostname = False


def call(target, path: str, payload: dict) -> tuple[int, dict]:
    """Signed request to one executor; returns (HTTP status, answer). Raises ActionError on transport problems."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = sign_request(target.secret, target.client_id, "POST", path, body)
    headers["Content-Type"] = "application/json"
    s = _Session()
    if target.fingerprint:
        s.mount("https://", PinnedAdapter(target.fingerprint))
    try:
        with warnings.catch_warnings():       # verify=False is intended: the fingerprint is checked instead
            warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
            resp = s.post(target.url + path, data=body, headers=headers, timeout=(10, target.timeout + 15),
                          verify=not target.fingerprint)
    except requests.exceptions.SSLError as exc:
        raise ActionError(f"executor '{target.name}': TLS check failed (fingerprint wrong or certificate "
                          f"renewed?): {exc}") from exc
    except requests.RequestException as exc:
        raise ActionError(f"executor '{target.name}' not reachable: {exc}") from exc
    finally:
        s.close()
    if resp.status_code == 401:
        raise ActionError(f"executor '{target.name}': not authorised – check client_id / secret and the clock "
                          "of both machines")
    # success answers must be signed; errors before authentication (413 …) cannot be and only fail anyway
    if resp.status_code < 300 and resp.headers.get("X-MRX-Signature") != response_signature(
            target.secret, headers["X-MRX-Nonce"], resp.status_code, resp.content):
        raise ActionError(f"executor '{target.name}': answer is not signed correctly – not the executor?")
    try:
        data = resp.json()
    except ValueError:
        data = {"error": resp.text[:300]}
    return resp.status_code, data if isinstance(data, dict) else {"answer": data}


PING_PATH = "/v1/ping"


def ping(target) -> dict:
    """Connection test: TLS (fingerprint), access list, client id / secret and clock of both machines.
    Returns the executor's answer (version, commands this client may run); ActionError if anything fails."""
    status, data = call(target, PING_PATH, {})
    if status != 200 or data.get("status") != "ok":
        raise ActionError(f"executor '{target.name}' answered {status}: {data.get('error', data)}")
    return data


def fetch_fingerprint(url: str, timeout: float = 10) -> str:
    """SHA-256 fingerprint (AA:BB:…) of the certificate the server at `url` presents – to fill in the field.
    Not a check: compare it with what "python -m executor fingerprint" shows on that machine."""
    import socket
    import ssl
    from urllib.parse import urlsplit
    p = urlsplit(url.strip())
    if p.scheme.lower() != "https" or not p.hostname:
        raise ActionError("enter the URL first (https://host[:port])")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                  # self-signed – only reading it here
    try:
        with socket.create_connection((p.hostname, p.port or 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=p.hostname) as tls:
                der = tls.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError) as exc:
        raise ActionError(f"{p.hostname}:{p.port or 443} not reachable ({exc}) – is the service running, the "
                          "port open and this server's address in the executor's access.txt?") from exc
    if not der:
        raise ActionError("the server sent no certificate")
    fp = hashlib.sha256(der).hexdigest().upper()
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))


@register
class Executor:
    name = "executor"
    label = "Run a command on a MailRouter Executor (Windows)"
    fields = ["executor", "executor_command", "message"]

    def validate(self, params: dict) -> list[str]:
        problems = []
        if not str(params.get("executor") or "").strip():
            problems.append("'Executor' is empty")
        if not str(params.get("executor_command") or "").strip() and not params.get("inline"):
            problems.append("'Executor command' is empty")
        if params.get("params") is not None and not isinstance(params.get("params"), dict):
            problems.append("extra 'params' must be an object {\"name\": \"value\"}")
        return problems

    def run(self, ctx: ActionContext) -> str:
        p = ctx.rule.params
        name = str(p.get("executor") or "").strip()
        target = ctx.config.executors.get(name)
        if target is None:
            raise ActionError(f"executor '{name}' is not configured (config.yaml → executors:)")
        v = ctx.template_vars
        payload: dict = {
            "command": str(p.get("executor_command") or "").strip(),
            "params": {str(k): render(str(val), v) for k, val in (p.get("params") or {}).items()},
            "mail": {
                "rule": ctx.rule.name,
                "mailbox": v.get("mailbox"),
                "id": ctx.mail.id,
                "internet_message_id": ctx.mail.raw.get("internetMessageId"),
                "sender": ctx.mail.sender,
                "sender_name": ctx.mail.sender_name,
                "subject": ctx.mail.subject,
                "received": ctx.mail.received,
                "body": ctx.mail.body,
                "has_attachments": ctx.mail.has_attachments,
                "link": v.get("link"),
                "message": render(p.get("message", ""), v),
            },
        }
        if p.get("inline"):
            payload["inline"] = p["inline"]
        if p.get("send_eml", True) not in (False, "false", "no", 0):
            payload["eml"] = base64.b64encode(ctx.graph.get_mime(ctx.mail.id)).decode("ascii")
        status, data = call(target, PATH, payload)
        if status == 202:
            return f"executor {name}: {payload['command'] or 'inline'} started (job {data.get('job_id')})"
        if status != 200:
            raise ActionError(f"executor '{name}' answered {status}: {data.get('error', data)}")
        if data.get("status") != "finished" or data.get("exit_code") != 0:
            detail = (data.get("stderr") or data.get("stdout") or "").strip()[-300:]
            raise ActionError(f"executor '{name}': command '{payload['command']}' {data.get('status')}, "
                              f"exit code {data.get('exit_code')} (job {data.get('job_id')})"
                              + (f": {detail}" if detail else ""))
        return f"executor {name}: {payload['command'] or 'inline'} exit 0 (job {data.get('job_id')})"
