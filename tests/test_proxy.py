"""Client IP behind a reverse proxy: X-Forwarded-For only from trusted proxies."""
import logging
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter.web import create_app  # noqa: E402
from mailrouter.web.proxy import TrustedProxyMiddleware  # noqa: E402


def seen(mw, remote, **headers):
    """Run one request through the middleware and return the environ the app gets."""
    out = {}

    def app(environ, start_response):
        out.update(environ)
        return []
    mw.app = app
    mw.fixed.app = app
    env = {"REMOTE_ADDR": remote, "wsgi.url_scheme": "http", "HTTP_HOST": "c:8080", "SERVER_NAME": "c",
           "SERVER_PORT": "8080", **{f"HTTP_{k.upper()}": v for k, v in headers.items()}}
    mw(env, lambda *a: None)
    return out


def test_default_trusts_docker_gateway_and_loopback():
    mw = TrustedProxyMiddleware(None, trusted=None)                     # default from env / built-in
    env = seen(mw, "172.18.0.1", x_forwarded_for="203.0.113.7", x_forwarded_proto="https",
               x_forwarded_host="mr.example")
    assert env["REMOTE_ADDR"] == "203.0.113.7"
    assert env["wsgi.url_scheme"] == "https" and env["HTTP_HOST"] == "mr.example"
    assert seen(mw, "127.0.0.1", x_forwarded_for="198.51.100.2")["REMOTE_ADDR"] == "198.51.100.2"


def test_untrusted_peer_cannot_fake_its_address():
    mw = TrustedProxyMiddleware(None, trusted="172.16.0.0/12")
    env = seen(mw, "192.168.1.50", x_forwarded_for="1.2.3.4", x_real_ip="1.2.3.4")
    assert env["REMOTE_ADDR"] == "192.168.1.50"
    assert "HTTP_X_FORWARDED_FOR" not in env and "HTTP_X_REAL_IP" not in env


def test_rightmost_entry_is_used_and_hops():
    # the client sent a fake X-Forwarded-For; the proxy appended the real address
    mw = TrustedProxyMiddleware(None, trusted="10.0.0.5")
    assert seen(mw, "10.0.0.5", x_forwarded_for="6.6.6.6, 203.0.113.9")["REMOTE_ADDR"] == "203.0.113.9"
    two = TrustedProxyMiddleware(None, trusted="10.0.0.5", hops=2)        # e.g. CDN + local proxy
    assert seen(two, "10.0.0.5", x_forwarded_for="6.6.6.6, 203.0.113.9, 10.1.1.1")["REMOTE_ADDR"] == "203.0.113.9"


def test_x_real_ip_star_and_none():
    assert seen(TrustedProxyMiddleware(None, trusted="*"), "8.8.8.8",
                x_real_ip="203.0.113.10")["REMOTE_ADDR"] == "203.0.113.10"
    assert seen(TrustedProxyMiddleware(None, trusted="none"), "127.0.0.1",
                x_forwarded_for="203.0.113.10")["REMOTE_ADDR"] == "127.0.0.1"
    # dual-stack socket: the peer shows up as an IPv4-mapped IPv6 address; invalid entries are skipped
    assert seen(TrustedProxyMiddleware(None, trusted="172.16.0.0/12, bogus"), "::ffff:172.17.0.1",
                x_forwarded_for="203.0.113.11")["REMOTE_ADDR"] == "203.0.113.11"


def test_log_names_the_proxy_once(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="mailrouter.web.proxy")
    monkeypatch.delenv("MAILROUTER_TRUSTED_PROXIES", raising=False)
    mw = TrustedProxyMiddleware(None)                                    # not set: default + recommendation
    for _ in range(3):
        seen(mw, "172.20.0.5", x_forwarded_for="6.6.6.6, 203.0.113.9")
    text = caplog.text
    assert text.count("Requests arrive via the proxy 172.20.0.5 (client address from its X-Forwarded-For "
                      "header: 203.0.113.9)") == 1
    assert text.count("recommended entry in .env: MAILROUTER_TRUSTED_PROXIES=172.20.0.5") == 1
    seen(mw, "172.20.0.5")                                               # without the header: nothing new
    assert caplog.text.count("Requests arrive via the proxy") == 1

    caplog.clear()
    mw = TrustedProxyMiddleware(None, trusted="10.0.0.5")                # set explicitly: no recommendation
    seen(mw, "10.0.0.5", x_real_ip="198.51.100.4")
    seen(mw, "192.168.1.9", x_forwarded_for="1.2.3.4")                  # untrusted sender of the header
    seen(mw, "192.168.1.9", x_forwarded_for="1.2.3.4")
    seen(mw, "192.168.1.10")                                             # no header: no warning
    text = caplog.text
    assert "via the proxy 10.0.0.5 (client address from its X-Forwarded-For header: 198.51.100.4)" in text
    assert "recommended entry" not in text
    assert text.count("Proxy header (X-Forwarded-For) from 192.168.1.9 ignored") == 1
    assert "MAILROUTER_TRUSTED_PROXIES=192.168.1.9" in text and "192.168.1.10" not in text


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.delenv("MAILROUTER_TRUSTED_PROXIES", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: a@x.de\n",
                                          encoding="utf-8")
    return create_app(tmp_path / "config.yaml")


def test_login_log_shows_client_ip_from_proxy(app, caplog):
    c = app.test_client()
    proxy = {"REMOTE_ADDR": "172.18.0.1"}
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login", environ_base=proxy).get_data(as_text=True)).group(1)
    with caplog.at_level(logging.INFO):
        c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token}, environ_base=proxy,
               headers={"X-Forwarded-For": "203.0.113.50"})
    assert "Web UI login: admin (203.0.113.50)" in caplog.text


def test_lockout_is_per_real_client_and_not_bypassable(app):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    direct = {"REMOTE_ADDR": "192.168.1.50"}                 # not a trusted proxy
    for i in range(10):
        c.post("/login", data={"username": "admin", "password": "x", "_csrf": token}, environ_base=direct,
               headers={"X-Forwarded-For": f"10.9.9.{i}"})     # faked addresses are ignored
    r = c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token}, environ_base=direct)
    assert r.status_code == 429
