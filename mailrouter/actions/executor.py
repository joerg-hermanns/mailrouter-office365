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
    {"params": {"queue": "{regex-queue}"}}   values for {param:NAME} on the executor (placeholders are filled)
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
import logging
import secrets
import time
import warnings

import requests
import urllib3
from requests.adapters import HTTPAdapter

_Session = requests.Session      # own reference: the demo replaces requests.Session with a fake

from ..templating import NAMED_PREFIX, render, search_named, search_text
from . import ActionContext, ActionError, register

PATH = "/v1/execute"
log = logging.getLogger(__name__)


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


HINT_CLOSED = ("the executor closed the connection at once – most likely this MailRouter's address is not in the "
               "executor's access.txt (its executor.log shows 'refused (not in access.txt)' with the address it "
               "sees); also possible: blocked for 15 minutes after 10 failed logins (restarting the service lifts it)")
HINT_REFUSED = "connection refused – the executor service is not running or the port in the URL is wrong"
HINT_TIMEOUT = "no answer – host, port, firewall or routing between MailRouter and the executor"
HINT_DNS = "the host name in the URL cannot be resolved"


def connection_hint(exc: BaseException) -> str | None:
    """Plain-language cause of a failed connection to an executor (the raw errors – "Broken pipe",
    "Connection aborted" – differ between Linux and Windows and say little). None if nothing typical is found."""
    seen: list[BaseException] = []
    todo: list = [exc]
    while todo and len(seen) < 20:                 # walk causes, contexts and wrapped errors (args)
        e = todo.pop()
        if not isinstance(e, BaseException) or any(e is s for s in seen):
            continue
        seen.append(e)
        todo += [e.__cause__, e.__context__, getattr(e, "reason", None), *getattr(e, "args", ())]
    text = " ".join(f"{type(e).__name__} {e}" for e in seen)
    if any(isinstance(e, (requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, TimeoutError))
           for e in seen) or "timed out" in text:
        return HINT_TIMEOUT
    if "NameResolutionError" in text or "getaddrinfo failed" in text or "Name or service not known" in text:
        return HINT_DNS
    if any(isinstance(e, ConnectionRefusedError) for e in seen) or "Connection refused" in text:
        return HINT_REFUSED
    if "Fingerprints did not match" in text:
        return None                                # a real certificate mismatch
    if any(isinstance(e, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)) for e in seen) or any(
            s in text for s in ("RemoteDisconnected", "UNEXPECTED_EOF", "EOF occurred in violation of protocol",
                                "Connection aborted", "Broken pipe", "Connection reset")):
        return HINT_CLOSED
    return None


def call(target, path: str, payload: dict, read_timeout: float | None = None) -> tuple[int, dict]:
    """Signed request to one executor; returns (HTTP status, answer). Raises ActionError on transport problems.
    read_timeout: how long to wait for the answer – default the command timeout of the executor + 15 s."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = sign_request(target.secret, target.client_id, "POST", path, body)
    headers["Content-Type"] = "application/json"
    s = _Session()
    if target.fingerprint:
        s.mount("https://", PinnedAdapter(target.fingerprint))
    try:
        with warnings.catch_warnings():       # verify=False is intended: the fingerprint is checked instead
            warnings.simplefilter("ignore", urllib3.exceptions.InsecureRequestWarning)
            resp = s.post(target.url + path, data=body, headers=headers, timeout=(CONNECT_TIMEOUT, read_timeout or target.timeout + 15),
                          verify=not target.fingerprint)
    except requests.exceptions.SSLError as exc:
        hint = connection_hint(exc)
        if hint:                       # the executor hung up during the handshake – not a certificate problem
            raise ActionError(f"executor '{target.name}' not reachable: {hint} ({exc})") from exc
        raise ActionError(f"executor '{target.name}': TLS check failed (fingerprint wrong or certificate "
                          f"renewed?): {exc}") from exc
    except requests.RequestException as exc:
        hint = connection_hint(exc)
        raise ActionError(f"executor '{target.name}' not reachable: "
                          + (f"{hint} ({exc})" if hint else str(exc))) from exc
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
CONNECT_TIMEOUT = 10
# the ping does not run a command – it must not wait as long as one (the regular check and *Test* would hang for
# the full command timeout if a host accepts the connection but never answers)
PING_READ_TIMEOUT = 20


def ping(target) -> dict:
    """Connection test: TLS (fingerprint), access list, client id / secret and clock of both machines.
    Returns the executor's answer (version, commands this client may run); ActionError if anything fails."""
    status, data = call(target, PING_PATH, {}, read_timeout=PING_READ_TIMEOUT)
    if status != 200 or data.get("status") != "ok":
        raise ActionError(f"executor '{target.name}' answered {status}: {data.get('error', data)}")
    return data


TEST_SUBJECT = "MailRouter test – {app}"
TEST_BODY = ("This is a test mail sent by {app} from the executor settings.\n"
             "It was not received by any mailbox – the command is only run to test the executor.\n")


TEST_LINK = "https://example.invalid/mailrouter-test/{id}"


def test_mail(subject: str = "", sender: str = "", body: str = "", app: str = "MailRouter", link: str = "",
              message: str = "") -> tuple[dict, bytes]:
    """A dummy mail for a test run: the "mail" part of the payload and a matching .eml (MIME, with a small text
    attachment), so a command gets the same kind of input as from a real rule. `link` empty → a dummy link;
    `message` is used as it is (placeholders are filled by the caller)."""
    from email.message import EmailMessage
    from email.utils import format_datetime, make_msgid
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).replace(microsecond=0)
    subject = subject.strip() or TEST_SUBJECT.format(app=app)
    sender = sender.strip() or "test@example.invalid"
    body = body if body.strip() else TEST_BODY.format(app=app)
    msg_id = make_msgid(domain="mailrouter.test")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, "executor-test@example.invalid"
    msg["Date"], msg["Message-ID"] = format_datetime(now), msg_id
    msg.set_content(body)
    msg.add_attachment(b"MailRouter executor test attachment\r\n", maintype="text", subtype="plain",
                       filename="test-attachment.txt")
    mail_id = "test-" + secrets.token_hex(6)
    mail = {"rule": "(executor test)", "mailbox": "", "id": mail_id,
            "internet_message_id": msg_id, "sender": sender, "sender_name": sender.split("@")[0],
            "subject": subject, "received": now.isoformat().replace("+00:00", "Z"), "body": body,
            "has_attachments": True, "link": link.strip() or TEST_LINK.format(id=mail_id), "message": message,
            "test": True}
    return mail, bytes(msg)


def test_run(target, command: str, params: dict[str, str] | None = None, mail: dict | None = None,
             eml: bytes = b"", send_eml: bool = True) -> tuple[int, dict]:
    """Runs `command` on the executor with a dummy mail (from test_mail; default: one with test values) – also if
    the executor is switched off (manual test). Returns (HTTP status, answer: status / exit_code / stdout /
    stderr / job_id …); ActionError on transport problems."""
    if mail is None:
        mail, eml = test_mail()
    payload: dict = {"command": command.strip(), "params": {str(k): str(v) for k, v in (params or {}).items()},
                     "mail": mail}
    if send_eml:
        payload["eml"] = base64.b64encode(eml).decode("ascii")
    return call(target, PATH, payload)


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


def _truthy(value) -> bool:
    return value is True or str(value or "").strip().lower() in ("1", "true", "yes", "on")


@register
class Executor:
    name = "executor"
    label = "Run a command on a MailRouter Executor (Windows)"
    fields = ["executor", "executor_command", "executor_ignore_errors", "executor_message"]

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
        """Runs the command. With "ignore errors" a failure is logged as an error, but the action counts as done."""
        try:
            return self._run(ctx)
        except Exception as exc:  # noqa: BLE001 – any failure, also Graph (fetching the .eml) or a bug
            if not _truthy(ctx.rule.params.get("executor_ignore_errors")):
                raise
            box = ctx.template_vars.get("mailbox") or ""
            log.error("[%s]   FAILED executor '%s' failed – error ignored (rule '%s', mail '%s' from %s): %s",
                      box, ctx.rule.params.get("executor"), ctx.rule.name, ctx.mail.subject, ctx.mail.sender, exc)
            return f"executor failed – error ignored: {exc}"

    def _run(self, ctx: ActionContext) -> str:
        p = ctx.rule.params
        name = str(p.get("executor") or "").strip()
        target = ctx.config.executors.get(name)
        if target is None:
            raise ActionError(f"executor '{name}' is not configured (config.yaml → executors:)")
        if not target.active:
            command = str(p.get("executor_command") or "").strip() or "inline"
            log.warning("[%s]   SKIPPED executor '%s' is inactive – command '%s' not run (rule '%s', mail '%s' from %s)",
                        ctx.template_vars.get("mailbox") or "", name, command, ctx.rule.name, ctx.mail.subject,
                        ctx.mail.sender)
            return f"executor {name} inactive – {command} not run"
        v = ctx.template_vars
        payload: dict = {
            "command": str(p.get("executor_command") or "").strip(),
            # named groups of the search regex arrive as {param:NAME} too – explicit params win
            "params": {**{NAMED_PREFIX + n: val for n, val in
                          search_named(str(p.get("search_regex") or ""),
                                       search_text(ctx.mail, str(p.get("search_regex_in") or "body"))).items()},
                       **{str(k): render(str(val), v) for k, val in (p.get("params") or {}).items()}},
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
