"""Access list: IPs, networks and DNS names (dynamic addresses), file edited while stopped, lock-out guard."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import access as acc  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


class FakeDNS:
    def __init__(self, table):
        self.table, self.calls = dict(table), []

    def __call__(self, name):
        self.calls.append(name)
        if name not in self.table:
            raise OSError("Name or service not known")
        return set(self.table[name])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(tmp_path, text, dns=None, clock=None):
    (tmp_path / "access.txt").write_text(text, encoding="utf-8")
    return acc.AccessList(tmp_path / "access.txt", resolve=dns or FakeDNS({}), background=False,
                          clock=clock or Clock())


def test_parse_file_with_comments_and_errors():
    enabled, entries, problems = acc.parse_text(
        "# header\nenabled: yes\n192.168.10.0/24   # office\n203.0.113.7\nHome.DynDNS.org.  # admin\n"
        "not a host!\n999.1.1.1\n203.0.113.7\n")
    assert enabled and [e.value for e in entries] == ["192.168.10.0/24", "203.0.113.7", "home.dyndns.org"]
    assert entries[0].note == "office" and entries[2].is_dns and len(problems) == 2
    again = acc.parse_text(acc.render_text(True, entries))
    assert [e.value for e in again[1]] == [e.value for e in entries] and again[1][0].note == "office"


def test_no_file_or_switched_off_means_no_restriction(tmp_path):
    a = acc.AccessList(tmp_path / "access.txt", background=False)
    assert a.check("8.8.8.8") == (True, None) and not a.active
    a = make(tmp_path, "enabled: no\n10.0.0.1\n")
    assert a.check("8.8.8.8")[0]
    a = make(tmp_path, "enabled: yes\n# nothing listed\n")
    assert a.check("8.8.8.8")[0]


def test_ips_and_networks(tmp_path):
    a = make(tmp_path, "192.168.10.0/24\n203.0.113.7\n2001:db8::/32\n")
    assert a.check("192.168.10.44")[0] and a.check("203.0.113.7")[0] and a.check("2001:db8::5")[0]
    assert a.check("::ffff:192.168.10.9")[0]                       # IPv4-mapped peer
    assert not a.check("192.168.11.1")[0] and not a.check("garbage")[0]


def test_dynamic_dns_address_change_is_picked_up_immediately(tmp_path):
    dns, clock = FakeDNS({"home.dyndns.org": {"198.51.100.1"}}), Clock()
    a = make(tmp_path, "home.dyndns.org\n", dns, clock)
    assert a.check("198.51.100.1")[0]
    dns.table["home.dyndns.org"] = {"198.51.100.99"}                # provider assigns a new address
    ok, hit = a.check("198.51.100.99")                              # unknown address -> fresh lookup
    assert ok and hit.value == "home.dyndns.org"
    assert not a.check("198.51.100.1")[0]                          # the old address is no longer valid
    # an attacker hammering with unknown addresses does not cause a lookup per request
    n = len(dns.calls)
    for i in range(20):
        a.check(f"203.0.113.{i}")
    assert len(dns.calls) <= n + 1


def test_dns_failure_keeps_last_addresses_for_a_while(tmp_path):
    dns, clock = FakeDNS({"home.dyndns.org": {"198.51.100.1"}}), Clock()
    a = make(tmp_path, "home.dyndns.org\n", dns, clock)
    del dns.table["home.dyndns.org"]                                # DNS outage
    clock.t += 100
    a.refresh_dns()
    assert a.check("198.51.100.1")[0] and a.status()[0]["error"]
    clock.t += acc.STALE_MAX
    a.refresh_dns()
    assert not a.check("198.51.100.1")[0]


def test_file_changes_are_picked_up_while_running(tmp_path):
    clock = Clock()
    a = make(tmp_path, "10.0.0.1\n", clock=clock)
    assert not a.check("10.0.0.2")[0]
    p = tmp_path / "access.txt"
    p.write_text("10.0.0.0/24\n", encoding="utf-8")
    import os
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 5))
    clock.t += acc.FILE_CHECK
    assert a.check("10.0.0.2")[0]


# ------------------------------------------------------------------ web
@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.delenv("MAILROUTER_TRUSTED_PROXIES", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: a@x.de\n",
                                          encoding="utf-8")
    dns = FakeDNS({"admin.dyndns.org": {"203.0.113.5"}})
    a = acc.AccessList(tmp_path / "access.txt", resolve=dns, background=False)
    app = create_app(tmp_path / "config.yaml", access=a)
    return app, a, dns


def client_from(app, ip):
    c = app.test_client()
    c.environ_base["REMOTE_ADDR"] = ip
    return c


def admin_from(app, ip):
    c = client_from(app, ip)
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token}).status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def test_web_blocks_before_login_and_keeps_healthz(setup):
    app, a, _ = setup
    a.save(True, [acc.parse_entry("admin.dyndns.org")[0]])
    stranger = client_from(app, "198.51.100.7")
    r = stranger.get("/login")
    assert r.status_code == 403 and "198.51.100.7" in r.get_data(as_text=True) and "password" not in r.get_data(as_text=True)
    assert stranger.post("/login", data={"username": "admin", "password": "secret"}).status_code == 403
    assert stranger.get("/healthz").status_code in (200, 503)
    assert client_from(app, "203.0.113.5").get("/login").status_code == 200
    # behind the proxy the X-Forwarded-For address counts
    via_proxy = client_from(app, "172.18.0.1")
    assert via_proxy.get("/login", headers={"X-Forwarded-For": "203.0.113.5"}).status_code == 200
    assert via_proxy.get("/login", headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 403


def test_dialog_saves_file_and_prevents_lock_out(setup, tmp_path):
    app, a, _ = setup
    c = admin_from(app, "203.0.113.5")
    html = c.get("/access").get_data(as_text=True)
    assert "+ My address (203.0.113.5)" in html and "off – no restriction" in html
    # a list without my address is refused
    r = c.post("/access", data={"_csrf": c.csrf, "enabled": "on", "acc_value": ["10.0.0.0/8"], "acc_note": ["lan"]})
    assert r.status_code == 400 and "lock yourself out" in r.get_data(as_text=True)
    assert not (tmp_path / "access.txt").exists()
    # invalid entry
    r = c.post("/access", data={"_csrf": c.csrf, "enabled": "on", "acc_value": ["bad name!"], "acc_note": [""]})
    assert r.status_code == 400 and "neither an IP" in r.get_data(as_text=True)
    # my DNS name covers me -> saved as readable text file
    r = c.post("/access", data={"_csrf": c.csrf, "enabled": "on", "acc_value": ["10.0.0.0/8", "admin.dyndns.org"],
                                "acc_note": ["lan", "admin # home"]})
    assert r.status_code == 302
    text = (tmp_path / "access.txt").read_text(encoding="utf-8")
    assert "enabled: yes" in text and "admin.dyndns.org" in text and "# admin  home" in text
    html = c.get("/access").get_data(as_text=True)
    assert "203.0.113.5" in html and "via admin.dyndns.org" in html and ">active<" in html
    assert client_from(app, "8.8.8.8").get("/login").status_code == 403
    # only administrators see the dialog
    assert "Access" in c.get("/rules").get_data(as_text=True)
