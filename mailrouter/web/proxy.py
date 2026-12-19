"""Client address behind a reverse proxy.

Only requests that come *from* a trusted proxy may set the client address via X-Forwarded-For (or X-Real-IP)
and the scheme/host via X-Forwarded-Proto / X-Forwarded-Host. From everyone else these headers are removed –
otherwise any client could fake its IP in the log and get around the login lock-out.

MAILROUTER_TRUSTED_PROXIES: comma-separated IPs or networks, "*" = every peer, "none" = no proxy.
Default: loopback + the Docker networks (172.16.0.0/12), i.e. a proxy on the Docker host or in another container.
MAILROUTER_PROXY_HOPS: number of proxies in a row that append to X-Forwarded-For (default 1).

How it fits in: create_app wraps the Flask WSGI app in TrustedProxyMiddleware. Everything that reads
request.remote_addr afterwards – the access list (IP ranges), the login lock-out, the log lines – sees the real
client address only if the request came through a trusted proxy, and the peer address otherwise.
"""
from __future__ import annotations

import ipaddress
import logging
import os

from werkzeug.middleware.proxy_fix import ProxyFix

log = logging.getLogger(__name__)

DEFAULT_TRUSTED = "127.0.0.1/8, ::1, 172.16.0.0/12"
# WSGI environ keys of every header that could set the client address, scheme, host or path prefix –
# all of them are dropped for requests from untrusted peers (also "Forwarded", which ProxyFix ignores anyway)
_PROXY_HEADERS = ("HTTP_X_FORWARDED_FOR", "HTTP_X_FORWARDED_PROTO", "HTTP_X_FORWARDED_HOST",
                  "HTTP_X_FORWARDED_PORT", "HTTP_X_FORWARDED_PREFIX", "HTTP_X_REAL_IP", "HTTP_FORWARDED")


def parse_networks(value: str) -> list | None:
    """Parse MAILROUTER_TRUSTED_PROXIES. None = trust every peer; [] = trust none.

    Commas or semicolons separate the entries; a single IP becomes a /32 (/128) network, host bits in a network
    are ignored (strict=False). Invalid entries are logged and skipped, so a typo trusts less, never more."""
    value = (value or "").strip()
    if value == "*":
        return None
    if value.lower() in ("", "none", "off"):
        return []
    nets = []
    for part in value.replace(";", ",").split(","):
        part = part.strip()
        if part:
            try:
                nets.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                log.error("MAILROUTER_TRUSTED_PROXIES: '%s' is not an IP address or network – ignored", part)
    return nets


class TrustedProxyMiddleware:
    """WSGI middleware: werkzeug's ProxyFix, but only for requests whose direct peer is a trusted proxy.

    trusted / hops: for tests; None = read MAILROUTER_TRUSTED_PROXIES / MAILROUTER_PROXY_HOPS from the environment.
    """

    def __init__(self, app, trusted: str | None = None, hops: int | None = None):
        self.app = app
        if trusted is None and not os.environ.get("MAILROUTER_TRUSTED_PROXIES", "").strip():
            log.warning("MAILROUTER_TRUSTED_PROXIES is not set – X-Forwarded-For is trusted from %s. Clients that "
                        "reach the published port directly come from such an address too and could fake their IP "
                        "(access list). Set the exact address of your reverse proxy, or 'none' without one.",
                        DEFAULT_TRUSTED)
        trusted = os.environ.get("MAILROUTER_TRUSTED_PROXIES", DEFAULT_TRUSTED) if trusted is None else trusted
        self.networks = parse_networks(trusted)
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
        """True if the direct peer (REMOTE_ADDR) is in one of the trusted networks."""
        if self.networks is None:
            return True
        try:
            ip = ipaddress.ip_address((peer or "").split("%")[0])      # drop an IPv6 zone id ("fe80::1%eth0")
        except ValueError:
            return False
        # a dual-stack socket reports IPv4 peers as ::ffff:a.b.c.d – compare them with the IPv4 networks
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in n for n in self.networks)

    def __call__(self, environ, start_response):
        """WSGI entry: strip the proxy headers of untrusted peers, apply ProxyFix for trusted ones."""
        if not self.trusted(environ.get("REMOTE_ADDR")):
            for h in _PROXY_HEADERS:
                environ.pop(h, None)
            return self.app(environ, start_response)
        # nginx setups often only send X-Real-IP
        if "HTTP_X_FORWARDED_FOR" not in environ and environ.get("HTTP_X_REAL_IP"):
            environ["HTTP_X_FORWARDED_FOR"] = environ["HTTP_X_REAL_IP"].strip()
        return self.fixed(environ, start_response)
