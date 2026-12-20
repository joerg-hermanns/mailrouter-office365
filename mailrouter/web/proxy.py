"""Client address behind a reverse proxy.

Only requests that come *from* a trusted proxy may set the client address via X-Forwarded-For (or X-Real-IP)
and the scheme/host via X-Forwarded-Proto / X-Forwarded-Host. From everyone else these headers are removed –
otherwise any client could fake its IP in the log and get around the login lock-out.

MAILROUTER_TRUSTED_PROXIES: comma-separated IPs, networks or host names – e.g. the container name of the proxy,
resolved through Docker's internal DNS and refreshed regularly, so a new container IP after a restart keeps
working –, "*" = every peer, "none" = no proxy.
Default: loopback + the Docker networks (172.16.0.0/12), i.e. a proxy on the Docker host or in another container.
MAILROUTER_PROXY_HOPS: number of proxies in a row that append to X-Forwarded-For (default 1).

How it fits in: create_app wraps the Flask WSGI app in TrustedProxyMiddleware. Everything that reads
request.remote_addr afterwards – the access list (IP ranges), the login lock-out, the log lines – sees the real
client address only if the request came through a trusted proxy, and the peer address otherwise.

The log names every proxy once (4.9): "Requests arrive via the proxy …" for a trusted one – with the recommended
MAILROUTER_TRUSTED_PROXIES entry while the variable is not set – and a warning when an untrusted address sends
X-Forwarded-For, so the variable is easy to fill in. The recommendation is the container name when Docker's DNS
knows one (4.10), otherwise the IP.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import threading
import time

from werkzeug.middleware.proxy_fix import ProxyFix

log = logging.getLogger(__name__)

DEFAULT_TRUSTED = "127.0.0.1/8, ::1, 172.16.0.0/12"
# WSGI environ keys of every header that could set the client address, scheme, host or path prefix –
# all of them are dropped for requests from untrusted peers (also "Forwarded", which ProxyFix ignores anyway)
_PROXY_HEADERS = ("HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_PROTO", "HTTP_X_FORWARDED_HOST",
                  "HTTP_X_FORWARDED_PORT", "HTTP_X_FORWARDED_PREFIX", "HTTP_X_REAL_IP", "HTTP_FORWARDED")

DNS_TTL = 60          # resolve host names again after this many seconds at the latest
DNS_MISS_RETRY = 10   # an unknown peer resolves them again, but not more often than this (proxy restarted, new IP)
# host / container name; "_" is allowed because Docker Compose container names may contain it
_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,251}[A-Za-z0-9])?$")


def _ip(value: str | None):
    """Normalized address (zone id dropped, IPv4-mapped IPv6 -> IPv4); None = not a valid address."""
    try:
        ip = ipaddress.ip_address((value or "").split("%")[0])        # drop an IPv6 zone id ("fe80::1%eth0")
    except ValueError:
        return None
    # a dual-stack socket reports IPv4 peers as ::ffff:a.b.c.d – compare them with the IPv4 networks
    return ip.ipv4_mapped if ip.version == 6 and ip.ipv4_mapped else ip


def _resolve(name: str) -> set:
    """All addresses of a name as ipaddress objects (blocking)."""
    infos = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
    return {ip for ip in (_ip(i[4][0]) for i in infos) if ip}


def _reverse(ip: str) -> str | None:
    """Container name of an IP (Docker's DNS answers "name.network") – only if it resolves back to that IP.

    Only used for the recommendation in the log ("MAILROUTER_TRUSTED_PROXIES=<name>"). The check name -> IP makes
    sure the name really resolves inside this container; the short name without the network suffix is preferred."""
    try:
        name = socket.gethostbyaddr(ip)[0].rstrip(".")
    except (OSError, UnicodeError):
        return None
    target = _ip(ip)
    for candidate in dict.fromkeys((name.split(".")[0], name)):
        if _NAME_RE.match(candidate) and not _ip(candidate):
            try:
                if target in _resolve(candidate):
                    return candidate
            except (OSError, UnicodeError):
                pass
    return None


def parse_entries(value: str) -> tuple[list | None, list[str]]:
    """Parse MAILROUTER_TRUSTED_PROXIES into (networks, host names). Networks None = trust every peer; [] = none.

    Commas or semicolons separate the entries; a single IP becomes a /32 (/128) network, host bits in a network
    are ignored (strict=False). Digits and dots only are not a host name (that is a broken IP). Invalid entries are
    logged and skipped, so a typo trusts less, never more."""
    value = (value or "").strip()
    if value == "*":
        return None, []
    if value.lower() in ("", "none", "off"):
        return [], []
    nets, names = [], []
    for part in value.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            if _NAME_RE.match(part) and not part.replace(".", "").isdigit():
                names.append(part.lower())
            else:
                log.error("MAILROUTER_TRUSTED_PROXIES: '%s' is neither an IP address, a network nor a host name "
                          "– ignored", part)
    return nets, names


def parse_networks(value: str) -> list | None:
    """Only the networks (without host names). None = trust every peer; [] = trust none."""
    return parse_entries(value)[0]


class TrustedProxyMiddleware:
    """WSGI middleware: werkzeug's ProxyFix, but only for requests whose direct peer is a trusted proxy.

    trusted / hops: for tests; None = read MAILROUTER_TRUSTED_PROXIES / MAILROUTER_PROXY_HOPS from the environment.
    resolve / reverse / clock: replaceable for tests.
    """

    def __init__(self, app, trusted: str | None = None, hops: int | None = None, resolve=None, reverse=None,
                 clock=time.monotonic):
        self.app = app
        self.resolve_fn, self.reverse_fn, self.clock = resolve or _resolve, reverse or _reverse, clock
        if trusted is None and not os.environ.get("MAILROUTER_TRUSTED_PROXIES", "").strip():
            log.warning("MAILROUTER_TRUSTED_PROXIES is not set – X-Forwarded-For is trusted from %s. Clients that "
                        "reach the published port directly come from such an address too and could fake their IP "
                        "(access list). Set the address or container name of your reverse proxy, or 'none' without "
                        "one.", DEFAULT_TRUSTED)
            log.warning("The address of the proxy is logged with the first request that comes through it.")
        # explicit = set by the operator; otherwise the default applies and the log recommends an entry
        self.explicit = trusted is not None or bool(os.environ.get("MAILROUTER_TRUSTED_PROXIES", "").strip())
        self._seen: set[tuple[str, bool]] = set()      # proxies already logged (address, trusted) – once each
        self._seen_lock = threading.Lock()
        trusted = os.environ.get("MAILROUTER_TRUSTED_PROXIES", DEFAULT_TRUSTED) if trusted is None else trusted
        self.networks, self.names = parse_entries(trusted)
        self.resolved: dict[str, set] = {}             # host name -> addresses it resolved to last
        self._dns_errors: set[str] = set()             # host names whose failure was logged already
        self._resolved_at = -1e9
        self._dns_lock = threading.Lock()
        if hops is None:
            try:
                hops = int(os.environ.get("MAILROUTER_PROXY_HOPS", "1") or 1)
            except ValueError:
                log.warning("MAILROUTER_PROXY_HOPS is not a number – using 1")
                hops = 1
        self.hops = max(1, hops)
        # x_for=hops: use the hops-th address from the right of X-Forwarded-For (the one our own proxies appended),
        # never the left part, which the client can write itself
        self.fixed = ProxyFix(app, x_for=self.hops, x_proto=1, x_host=1)

    def trusted(self, peer: str | None) -> bool:
        """True if the direct peer (REMOTE_ADDR) is in a trusted network or is a trusted host name's address."""
        if self.networks is None:
            return True
        ip = _ip(peer)
        if ip is None:
            return False
        return any(ip in n for n in self.networks) or any(ip in ips for ips in self.resolved.values())

    def _refresh_names(self) -> None:
        """Resolve the host names. On an error the last addresses stay valid."""
        for name in self.names:
            try:
                ips = self.resolve_fn(name)
                if not ips:
                    raise OSError("no addresses")
            except (OSError, UnicodeError) as exc:
                if name not in self._dns_errors:
                    self._dns_errors.add(name)
                    log.warning("MAILROUTER_TRUSTED_PROXIES: %s cannot be resolved (%s)", name, exc)
                continue
            self._dns_errors.discard(name)
            old = self.resolved.get(name)
            if old != ips:
                shown = ", ".join(sorted(map(str, ips)))
                if old:
                    log.info("MAILROUTER_TRUSTED_PROXIES: %s now resolves to %s (previously %s)", name, shown,
                             ", ".join(sorted(map(str, old))))
                else:
                    log.info("MAILROUTER_TRUSTED_PROXIES: %s resolves to %s", name, shown)
            self.resolved[name] = ips

    def _ensure_resolved(self, peer: str | None) -> None:
        """Resolve the host names again after DNS_TTL – and earlier when an unknown peer arrives (the proxy
        container may have a new IP after a restart). Only one thread resolves at a time; the others go on with the
        addresses known so far."""
        if not self.names:
            return
        age = self.clock() - self._resolved_at
        if age < DNS_TTL and (age < DNS_MISS_RETRY or self.trusted(peer)):
            return
        if not self._dns_lock.acquire(blocking=False):
            return
        try:
            self._resolved_at = self.clock()
            self._refresh_names()
        finally:
            self._dns_lock.release()

    def client_of(self, xff: str) -> str:
        """Client address ProxyFix takes from X-Forwarded-For: the hops-th entry from the right."""
        parts = [p.strip() for p in (xff or "").split(",") if p.strip()]
        if not parts:
            return ""
        return parts[-self.hops] if len(parts) >= self.hops else parts[0]

    def report(self, peer: str, trusted: bool, client: str = "") -> None:
        """Write once per proxy address to the log which proxy the requests come through – so that
        MAILROUTER_TRUSTED_PROXIES is easy to fill in. Capped: changing foreign senders with a faked header must
        neither fill the memory nor flood the log."""
        with self._seen_lock:
            if (peer, trusted) in self._seen or len(self._seen) > 1000:
                return
            self._seen.add((peer, trusted))
        name = None
        ip = _ip(peer)
        if (not trusted or not self.explicit) and ip is not None and ip.is_private and not ip.is_loopback:
            # the container name of the proxy stays valid when its IP changes (only for private addresses:
            # container names exist only there, and foreign reverse lookups are not worth the time)
            name = self.reverse_fn(peer)
        entry = name or peer
        if trusted:
            log.info("Requests arrive via the proxy %s (client address from its X-Forwarded-For header: %s).",
                     peer if not name else f"{peer} ({name})", client or "–")
            if not self.explicit:
                log.warning("MAILROUTER_TRUSTED_PROXIES is not set – recommended entry in .env: "
                            "MAILROUTER_TRUSTED_PROXIES=%s", entry)
        else:
            log.warning("Proxy header (X-Forwarded-For) from %s ignored – this address is not in "
                        "MAILROUTER_TRUSTED_PROXIES, so the log, the login lock-out and the access list see %s "
                        "instead of the real client. If this is your reverse proxy, enter it in .env: "
                        "MAILROUTER_TRUSTED_PROXIES=%s", peer if not name else f"{peer} ({name})", peer, entry)

    def __call__(self, environ, start_response):
        """WSGI entry: strip the proxy headers of untrusted peers, apply ProxyFix for trusted ones."""
        peer = environ.get("REMOTE_ADDR")
        self._ensure_resolved(peer)
        if not self.trusted(peer):
            if peer and (environ.get("HTTP_X_FORWARDED_FOR") or environ.get("HTTP_X_REAL_IP")):
                self.report(peer, False)
            for h in _PROXY_HEADERS:
                environ.pop(h, None)
            return self.app(environ, start_response)
        # nginx setups often only send X-Real-IP
        if "HTTP_X_FORWARDED_FOR" not in environ and environ.get("HTTP_X_REAL_IP"):
            environ["HTTP_X_FORWARDED_FOR"] = environ["HTTP_X_REAL_IP"].strip()
        if peer and environ.get("HTTP_X_FORWARDED_FOR"):
            self.report(peer, True, self.client_of(environ["HTTP_X_FORWARDED_FOR"]))
        return self.fixed(environ, start_response)
