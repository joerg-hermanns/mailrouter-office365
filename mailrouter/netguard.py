"""Outbound URLs and error texts.

internal_target(): a URL that points into the own network (loopback, private, link-local – e.g. the cloud metadata
address 169.254.169.254 – or other reserved addresses). Rules of non-administrators may not send webhooks there.
safe_error(): the text of a requests exception without the URL – webhook URLs carry their key in the query string,
and error texts end up in the log that every user of the mailbox can read.

internal_target() is called by the web UI when a non-administrator saves a rule (web/__init__.py); it resolves the
host name at that moment. The actions do not check again when they send, so a host name whose DNS answer changes
later is not caught – the check keeps honest mistakes and simple attempts out, it is no network firewall.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit


def _internal(ip: str) -> bool:
    """Not a public unicast address (unparsable counts as internal). An IPv6 scope ("%eth0") is ignored and an
    IPv4-mapped IPv6 address (::ffff:10.0.0.1) is judged by its IPv4 part."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return True
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return not a.is_global or a.is_multicast


def internal_target(url: str) -> str | None:
    """Why the URL may not be used by a non-administrator – None if it points to a public address only."""
    try:
        parts = urlsplit((url or "").strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return "not a valid URL"
    if parts.scheme.lower() != "https" or not host:
        return "only https:// addresses are allowed"
    try:
        infos = socket.getaddrinfo(host, port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return f"the host name {host} could not be resolved"
    # every address the name resolves to must be public – one internal A/AAAA record is enough to refuse
    bad = sorted({i[4][0] for i in infos if _internal(i[4][0])})
    if bad:
        return f"{host} points to an internal address ({', '.join(bad[:3])}) – only administrators may use it"
    return None


def safe_error(exc: BaseException) -> str:
    """'ConnectionError (host example.com)' instead of the full message with the URL and its key."""
    req = getattr(exc, "request", None)
    host = urlsplit(getattr(req, "url", "") or "").hostname if req is not None else None
    return type(exc).__name__ + (f" (host {host})" if host else "")
