"""Message Router (3.23): send pop-up messages to logged-on Windows users through a Message Router server
(https://github.com/joerg-hermanns/message-router) – the sender side of its UDP protocol, directly from MailRouter.

Protocol (see the Message Router README, "Protocol" / "Security"):
- UDP, default port 47800, every packet starts with b"MRT1", a kind and a direction byte
- HELLO (padded to 128 bytes) → HELLO_REPLY with the server's public key (SubjectPublicKeyInfo, DER)
- every party owns an ECDH P-256 key; packet key = HKDF-SHA256(ECDH(own, peer), salt = SHA-256(clientSpki ||
  serverSpki), info = b"MessageRouter packet key v1"), AES-256-GCM, the header up to the nonce is associated data
- "register" (kind "sender") goes in a SEALED_WITH_KEY packet, everything else in SEALED packets with the 16-byte key id
- JSON messages (camelCase, discriminator "t" first), each with a random id and a timestamp (ms) – replay protection

MailRouter registers once as a *sender*; an administrator approves it on the server (web admin → Approvals, or
`MessageRouterServer approve <ID>`). The private key is kept in the data folder (messagerouter_sender.key).

Security in short: the server is authenticated by pinning the SHA-256 fingerprint of its public key (set in the
settings, or remembered on first contact – remember_pin, "trust on first use"); MailRouter is authenticated by its
own key, which the administrator approves once. Packets are encrypted and authenticated with AES-GCM; answers older
than MAX_SKEW_MS or with an id already seen are dropped.

Used by: actions/messagerouter.py (send), the worker (check every CHECK_SECONDS, state kept in the meta table of the
state database under META_KEY) and the settings page (check, own_key).
"""
from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import secrets
import socket
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger(__name__)

MAGIC = b"MRT1"
HELLO, HELLO_REPLY, SEALED_WITH_KEY, SEALED, UNKNOWN_KEY = 1, 2, 3, 4, 5
TO_SERVER, TO_CLIENT = 0, 1
NONCE, TAG, KEY_ID = 12, 16, 16
HELLO_SIZE = 128
INFO = b"MessageRouter packet key v1"
DEFAULT_PORT = 47800
MAX_SKEW_MS = 600_000
MAX_TEXT, MAX_TITLE = 8000, 200
SEVERITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
KEY_FILE = "messagerouter_sender.key"
META_KEY = "messagerouter_state"
CHECK_SECONDS = 300                 # the worker checks the connection / approval this often
TIMEOUT_MAX = 7 * 86400

DEFAULTS = {"enabled": False, "server": "", "port": DEFAULT_PORT, "fingerprint": "", "name": "MailRouter",
            "from_label": "{sender_name}", "ignore_errors": False}


class MessageRouterError(Exception):
    """Any problem talking to the Message Router (network, protocol, refused by the server)."""


class NotApproved(MessageRouterError):
    """MailRouter's key is registered, but the administrator has not approved it (yet)."""


# ------------------------------------------------------------------ settings
def settings(overrides: dict) -> dict:
    """The "messagerouter" part of settings.json with defaults."""
    raw = overrides.get("messagerouter") if isinstance(overrides.get("messagerouter"), dict) else {}
    s = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    s["enabled"] = bool(s["enabled"])
    s["ignore_errors"] = bool(s["ignore_errors"])
    s["server"] = str(s["server"] or "").strip()
    try:
        s["port"] = int(s["port"])
    except (TypeError, ValueError):
        s["port"] = DEFAULT_PORT
    s["fingerprint"] = normalize_fp(s["fingerprint"])
    s["name"] = str(s["name"] or "").strip()[:200] or DEFAULTS["name"]
    s["from_label"] = str(s["from_label"] if s["from_label"] is not None else DEFAULTS["from_label"]).strip()[:100]
    return s


def normalize_fp(fp: str | None) -> str:
    """Fingerprint as upper-case hex without separators – for comparing values typed in any format."""
    return "".join(ch for ch in str(fp or "") if ch in "0123456789abcdefABCDEF").upper()


def group_fp(fp: str) -> str:
    """Fingerprint for display: blocks of 4 hex digits ("AB12 CD34 …"), as the Message Router shows it."""
    fp = normalize_fp(fp)
    return " ".join(fp[i:i + 4] for i in range(0, len(fp), 4))


def server_address(s: dict) -> tuple[str, int]:
    """'host', 'host:port', '[v6]:port' or 'v6' + the port setting."""
    server, port = s["server"], s["port"]
    if server.startswith("["):
        host, _, rest = server[1:].partition("]")
        return host, int(rest[1:]) if rest.startswith(":") and rest[1:].isdigit() else port
    if server.count(":") == 1:
        host, p = server.split(":")
        return host, int(p) if p.isdigit() else port
    return server, port


# ------------------------------------------------------------------ keys
@dataclass
class SenderKey:
    """MailRouter's own ECDH P-256 key pair; `spki` is the public key (DER) the server identifies us by."""
    private: ec.EllipticCurvePrivateKey
    spki: bytes

    @property
    def key_id(self) -> bytes:
        return hashlib.sha256(self.spki).digest()[:KEY_ID]

    @property
    def short_id(self) -> str:
        """The ID the server lists for approval (first 8 bytes of the key id, hex)."""
        return self.key_id[:8].hex().upper()

    @property
    def fingerprint(self) -> str:
        return group_fp(hashlib.sha256(self.spki).hexdigest())

    @classmethod
    def create(cls) -> "SenderKey":
        k = ec.generate_private_key(ec.SECP256R1())
        return cls(k, _spki(k.public_key()))

    @classmethod
    def load_or_create(cls, path: Path) -> "SenderKey":
        """Load the key file, or create it (PEM, mode 600, written atomically via a .tmp file).
        A new key means a new sender – the administrator has to approve it again."""
        if path.exists():
            k = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(k, ec.EllipticCurvePrivateKey) or k.curve.name != "secp256r1":
                raise MessageRouterError(f"{path.name}: not a P-256 key")
            return cls(k, _spki(k.public_key()))
        key = cls.create()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(key.private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        log.info("Message Router: sender key created (ID %s)", key.short_id)
        return key


def _spki(pub) -> bytes:
    return pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def derive_key(own: ec.EllipticCurvePrivateKey, peer_spki: bytes, client_spki: bytes, server_spki: bytes) -> bytes:
    """The 32-byte AES key for all packets of this link: HKDF over the ECDH secret, salted with both public keys."""
    peer = serialization.load_der_public_key(peer_spki)
    if not isinstance(peer, ec.EllipticCurvePublicKey) or peer.curve.name != "secp256r1":
        raise MessageRouterError("the server key is not a P-256 key")
    secret = own.exchange(ec.ECDH(), peer)
    salt = hashlib.sha256(client_spki + server_spki).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=INFO).derive(secret)


# ------------------------------------------------------------------ packets
def hello_packet() -> bytes:
    # padded to HELLO_SIZE as the protocol requires – a tiny request must not get a bigger answer (UDP amplification)
    return MAGIC + bytes([HELLO, TO_SERVER]) + bytes(HELLO_SIZE - 6)


def seal(key_id: bytes, key: bytes, plaintext: bytes) -> bytes:
    """SEALED packet: header (magic, kind, direction, key id, nonce) + AES-GCM(ciphertext + tag); header = AAD."""
    header = MAGIC + bytes([SEALED, TO_SERVER]) + key_id + secrets.token_bytes(NONCE)
    return header + AESGCM(key).encrypt(header[-NONCE:], plaintext, header)


def seal_with_key(spki: bytes, key: bytes, plaintext: bytes) -> bytes:
    """SEALED_WITH_KEY packet: like seal(), but carries the full public key – for "register", when the server
    does not know our key id yet."""
    header = MAGIC + bytes([SEALED_WITH_KEY, TO_SERVER]) + len(spki).to_bytes(2, "big") + spki + secrets.token_bytes(NONCE)
    return header + AESGCM(key).encrypt(header[-NONCE:], plaintext, header)


def parse(data: bytes) -> tuple[int, bytes] | None:
    """(kind, rest) of a packet to the client, None for anything else."""
    if len(data) < 6 or data[:4] != MAGIC or data[5] != TO_CLIENT:
        return None
    return data[4], data


def open_sealed(data: bytes, key_id: bytes, key: bytes) -> dict | None:
    """Decrypt a SEALED answer for our key id; None if it is not for us, was modified or is not JSON."""
    header_len = 6 + KEY_ID + NONCE
    if len(data) < header_len + TAG or data[6:6 + KEY_ID] != key_id:
        return None
    header = data[:header_len]
    try:
        plain = AESGCM(key).decrypt(header[-NONCE:], data[header_len:], header)
        return json.loads(plain.decode("utf-8"))
    except Exception:  # noqa: BLE001 – wrong key / modified packet / no JSON: not from our server
        return None


def message(t: str, **fields) -> dict:
    """A protocol message: the discriminator "t" must come first, then id and timestamp."""
    return {"t": t, "id": secrets.token_hex(12), "ts": int(time.time() * 1000), **fields}


# ------------------------------------------------------------------ link
class Link:
    """One conversation with the server: HELLO, key check, encrypted requests with retries."""

    def __init__(self, key: SenderKey, host: str, port: int, fingerprint: str = "", timeout: float = 6.0):
        self.key, self.host, self.port, self.pin, self.timeout = key, host, port, normalize_fp(fingerprint), timeout
        self.sock: socket.socket | None = None
        self.server: tuple | None = None
        self.server_spki = b""
        self.packet_key = b""
        self._seen: set[str] = set()

    @property
    def server_fingerprint(self) -> str:
        return group_fp(hashlib.sha256(self.server_spki).hexdigest()) if self.server_spki else ""

    def __enter__(self) -> "Link":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None

    def connect(self) -> None:
        """Send HELLO (to every resolved address, IPv4 preferred, with growing waits), take the server key from the
        first HELLO_REPLY, check it against the pinned fingerprint and derive the packet key."""
        try:
            infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_DGRAM)
        except socket.gaierror as exc:
            raise MessageRouterError(f"server name '{self.host}' cannot be resolved: {exc}") from exc
        addrs = list(dict.fromkeys(i[4][:2] for i in infos))
        v4 = [a for a in addrs if ":" not in a[0]]
        targets = v4 or addrs
        family = socket.AF_INET if v4 else socket.AF_INET6
        self.sock = socket.socket(family, socket.SOCK_DGRAM)
        hello = hello_packet()
        deadline = time.monotonic() + self.timeout
        for attempt in range(4):
            for a in targets:
                try:
                    self.sock.sendto(hello, a)
                except OSError as exc:
                    log.debug("Message Router: HELLO to %s failed: %s", a, exc)
            wait_until = min(deadline, time.monotonic() + 0.7 * (attempt + 1))
            reply = self._receive(wait_until, lambda kind, data, frm: kind == HELLO_REPLY and 30 <= len(data) <= 518)
            if reply:
                data, frm = reply
                self.server_spki, self.server = data[6:], frm
                break
        else:
            raise MessageRouterError(f"server {self.host}:{self.port} is not responding (UDP)")
        fp = normalize_fp(self.server_fingerprint)
        if self.pin and self.pin != fp:
            raise MessageRouterError(f"the server key has changed – expected {group_fp(self.pin)}, received "
                                     f"{self.server_fingerprint}. If the server was set up anew, clear the "
                                     f"fingerprint in the settings.")
        self.packet_key = derive_key(self.key.private, self.server_spki, self.key.spki, self.server_spki)

    def _receive(self, until: float, accept):
        """Wait until `until` (monotonic) for a packet to the client that `accept(kind, data, from)` likes;
        (data, from) or None on timeout. Other packets are ignored."""
        while True:
            left = until - time.monotonic()
            if left <= 0:
                return None
            self.sock.settimeout(left)
            try:
                data, frm = self.sock.recvfrom(65536)
            except socket.timeout:
                return None
            except OSError as exc:      # e.g. ICMP port unreachable on Windows
                log.debug("Message Router: receive: %s", exc)
                time.sleep(0.05)
                continue
            p = parse(data)
            if p and accept(p[0], data, frm):
                return data, frm

    def request(self, msg: dict, include_key: bool = False, attempts: int = 4) -> dict:
        """Send a request and wait for the answer (Re = request id). The same packet is repeated – the server answers
        a repeated packet from its cache, nothing is done twice. Raises NotRegistered on UNKNOWN_KEY."""
        body = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        packet = seal_with_key(self.key.spki, self.packet_key, body) if include_key \
            else seal(self.key.key_id, self.packet_key, body)
        timeout = 0.8
        for _ in range(attempts):
            self.sock.sendto(packet, self.server)
            until = time.monotonic() + timeout
            while True:
                got = self._receive(until, lambda kind, data, frm: kind in (SEALED, UNKNOWN_KEY))
                if not got:
                    break
                data, _ = got
                if data[4] == UNKNOWN_KEY:
                    if data[6:6 + KEY_ID] == self.key.key_id:
                        raise NotRegistered()
                    continue
                answer = open_sealed(data, self.key.key_id, self.packet_key)
                if not answer or answer.get("re") != msg["id"]:
                    continue
                if abs(int(time.time() * 1000) - int(answer.get("ts") or 0)) > MAX_SKEW_MS:
                    raise MessageRouterError("the clocks of MailRouter and the server differ by more than 10 minutes")
                if answer.get("id") in self._seen:
                    continue
                self._seen.add(answer.get("id"))
                return answer
            timeout = min(timeout * 2, 5.0)
        raise MessageRouterError("no answer from the server")

    def register(self, name: str) -> dict:
        """Register as a sender (idempotent – also used to ask for the approval status). Returns the "status"
        answer: status = pending / approved / rejected."""
        try:
            machine = socket.gethostname()          # getfqdn() may wait seconds for reverse DNS
        except OSError:
            machine = "mailrouter"
        try:
            user = getpass.getuser()
        except Exception:  # noqa: BLE001
            user = "mailrouter"
        ans = self.request(message("register", kind="sender", identity=name, machine=machine[:200],
                                   osUser=f"MailRouter\\{user}"[:200], instanceId=secrets.token_hex(12), port=0,
                                   addresses=[], version="1.0"), include_key=True)
        if ans.get("t") == "ack" and not ans.get("ok", True):
            raise MessageRouterError(f"registration refused: {ans.get('error')}")
        if ans.get("t") != "status":
            raise MessageRouterError(f"unexpected answer '{ans.get('t')}' to the registration")
        return ans


class NotRegistered(MessageRouterError):
    """The server answered UNKNOWN_KEY – it does not know our key (new key, or the server was reset)."""

    def __init__(self):
        super().__init__("the server does not know MailRouter's key yet")


# ------------------------------------------------------------------ high level
def key_path(data_dir: Path) -> Path:
    """Where the sender key is kept (data folder, next to settings.json; part of the backup)."""
    return Path(data_dir) / KEY_FILE


def check(s: dict, data_dir: Path, timeout: float = 6.0) -> dict:
    """Connect, register (idempotent) and report: {"ok", "reachable", "status", "text", "server_fingerprint",
    "short_id", "own_fingerprint", "error", "checked"}. ok = reachable and approved."""
    out = {"checked": time.time(), "ok": False, "reachable": False, "status": "", "text": "", "error": "",
           "server_fingerprint": "", "short_id": "", "own_fingerprint": ""}
    if not s["server"]:
        out["error"] = "no server configured"
        return out
    try:
        key = SenderKey.load_or_create(key_path(data_dir))
        out["short_id"], out["own_fingerprint"] = key.short_id, key.fingerprint
        host, port = server_address(s)
        with Link(key, host, port, s["fingerprint"], timeout) as link:
            out["reachable"], out["server_fingerprint"] = True, link.server_fingerprint
            st = link.register(s["name"])
        out["status"], out["text"] = st.get("status", ""), st.get("text") or ""
        out["ok"] = out["status"] == "approved"
        if out["status"] == "pending":
            out["error"] = (f"waiting for approval – on the server: web admin → Approvals, or "
                            f"MessageRouterServer approve {key.short_id}")
        elif out["status"] == "rejected":
            out["error"] = "rejected by the administrator of the Message Router"
    except MessageRouterError as exc:
        out["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def send(s: dict, data_dir: Path, to: list[str], title: str, text: str, severity: str = "LOW", timeout: int = 0,
         from_label: str = "", fmt: str = "markup") -> dict:
    """Send one message; returns the server's sendResult. Raises MessageRouterError (also when not approved)."""
    if not s["server"]:
        raise MessageRouterError("no Message Router server configured (Settings → Message Router)")
    key = SenderKey.load_or_create(key_path(data_dir))
    host, port = server_address(s)
    msg = message("send", to=to, title=title[:MAX_TITLE] or None, text=text[:MAX_TEXT], format=fmt,
                  severity=severity.capitalize(), timeoutSeconds=int(timeout), fromLabel=from_label[:100] or None)
    msg = {k: v for k, v in msg.items() if v is not None}
    with Link(key, host, port, s["fingerprint"]) as link:
        try:
            ans = link.request(msg)
        except NotRegistered:
            st = link.register(s["name"])
            if st.get("status") != "approved":
                raise NotApproved(f"MailRouter is not approved on the Message Router yet ({st.get('status')}) – "
                                  f"approve ID {key.short_id} on the server") from None
            msg = {**msg, "id": secrets.token_hex(12), "ts": int(time.time() * 1000)}    # a new request
            ans = link.request(msg)
    if ans.get("t") == "ack" and not ans.get("ok", True):
        raise MessageRouterError(ans.get("error") or "refused by the server")
    if ans.get("t") != "sendResult":
        raise MessageRouterError(f"unexpected answer '{ans.get('t')}'")
    if not ans.get("ok"):
        err = ans.get("error") or "refused"
        if "approve" in err or "not yet approved" in err:
            raise NotApproved(err)
        raise MessageRouterError(err)
    return ans


def load_state(store) -> dict:
    """The last check() result kept in the state database (meta table) – shown on the dashboard / settings page."""
    try:
        raw = store.get_meta(META_KEY)
        return json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}


def save_state(store, state: dict) -> None:
    """Keep a check() result in the state database (meta table)."""
    store.set_meta(META_KEY, json.dumps(state))


def remember_pin(config_path, s: dict, state: dict) -> bool:
    """Trust on first use: no fingerprint configured and the server answered → remember its key in the settings."""
    if s.get("fingerprint") or not state.get("reachable") or not state.get("server_fingerprint"):
        return False
    from .config import Config
    ov = Config.read_overrides(config_path)
    cur = ov.get("messagerouter") if isinstance(ov.get("messagerouter"), dict) else {}
    if normalize_fp(cur.get("fingerprint")):
        return False
    ov["messagerouter"] = {**settings(ov), "fingerprint": normalize_fp(state["server_fingerprint"])}
    Config.write_overrides(config_path, ov)
    log.info("Message Router: server key remembered: %s", state["server_fingerprint"])
    return True


def own_key(data_dir: Path) -> SenderKey | None:
    """MailRouter's sender key if it exists (for the settings page) – never creates one."""
    p = key_path(data_dir)
    try:
        return SenderKey.load_or_create(p) if p.exists() else None
    except Exception:  # noqa: BLE001
        return None
