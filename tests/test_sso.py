"""Single sign-on with Entra ID: login group, admin group, first login, pre-created users, emergency admin."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter.sso import SsoClient, SsoSettings  # noqa: E402
from mailrouter.users import UserStore  # noqa: E402
from mailrouter.web import create_app  # noqa: E402

TENANT, LOGIN_GROUP, ADMIN_GROUP = "tenant-1", "grp-login", "grp-admin"


class FakeEntra(SsoClient):
    """No network: the 'code' in the callback selects prepared ID token claims."""

    def __init__(self):
        super().__init__(SsoSettings(tenant_id=TENANT, client_id="cid", client_secret="sec",
                                     login_group=LOGIN_GROUP, admin_group=ADMIN_GROUP))
        self.tokens, self.redirects = {}, []

    def start(self, redirect_uri):
        self.redirects.append(redirect_uri)
        return {"auth_uri": "https://login.microsoftonline.com/fake/authorize", "state": "st"}

    def finish(self, flow, args):
        assert flow["state"] == args.get("state")
        return self.check_claims(self.tokens[args["code"]])


def claims(oid, upn, groups=(LOGIN_GROUP,), tid=TENANT, name="Max Muster", **extra):
    return {"oid": oid, "preferred_username": upn, "name": name, "tid": tid, "groups": list(groups), **extra}


@pytest.fixture
def entra():
    return FakeEntra()


@pytest.fixture
def app(tmp_path, monkeypatch, entra):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, b@x.de]\n", encoding="utf-8")
    a = create_app(tmp_path / "config.yaml", sso=entra)
    a.config["TESTING"] = True
    return a


def sso_login(app, entra, token, code="c1"):
    c = app.test_client()
    entra.tokens[code] = token
    r = c.get("/auth/login?next=/messages")
    assert r.status_code == 302 and r.headers["Location"].startswith("https://login.microsoftonline.com/")
    r = c.get(f"/auth/callback?code={code}&state=st")
    c.result = r
    if r.status_code == 302 and "/login" not in r.headers["Location"]:
        with c.session_transaction() as s:
            c.csrf = s["csrf"]
    return c


def local_login(app, user, pw):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    r = c.post("/login", data={"username": user, "password": pw, "_csrf": token})
    with c.session_transaction() as s:
        c.csrf = s.get("csrf")
    c.ok = r.status_code == 302
    return c


def test_login_page_and_emergency_admin(app, tmp_path):
    html = app.test_client().get("/login").get_data(as_text=True)
    assert "Sign in with Microsoft" in html and "Emergency login" in html
    UserStore(tmp_path / "users.json").upsert("local", "admin", [], True, password="password1")
    assert not local_login(app, "local", "password1").ok       # local users are off with SSO
    assert local_login(app, "admin", "secret").ok               # the .env admin still works


def test_first_login_creates_readonly_user_without_mailboxes(app, entra, tmp_path):
    c = sso_login(app, entra, claims("OID-1", "max@x.de"))
    assert c.result.headers["Location"].endswith("/messages")      # back to where the user wanted to go
    u = UserStore(tmp_path / "users.json").get("max@x.de")
    assert u["sso"] and u["oid"] == "oid-1" and u["role"] == "readonly" and u["mailboxes"] == []
    assert u["password_hash"] == "" and u["last_login"]
    assert c.get("/rules").status_code == 200 and c.get("/settings").status_code == 403
    assert "Rule" not in c.get("/api/logs").get_data(as_text=True)
    # admin assigns power user + mailbox -> applies to the open session right away
    admin = local_login(app, "admin", "secret")
    r = admin.post("/users/max@x.de", data={"_csrf": admin.csrf, "username": "ignored", "role": "poweruser",
                                            "mailboxes": ["a@x.de"], "active": "on"})
    assert r.status_code == 302
    assert UserStore(tmp_path / "users.json").get("max@x.de")["username"] == "max@x.de"   # name stays from Entra
    assert c.get("/rules/new").status_code == 200
    # disabled in MailRouter -> session ends, new login refused
    admin.post("/users/max@x.de", data={"_csrf": admin.csrf, "role": "poweruser", "mailboxes": ["a@x.de"]})
    assert c.get("/rules").status_code == 302
    c2 = sso_login(app, entra, claims("OID-1", "max@x.de"), code="c2")
    assert "/login" in c2.result.headers["Location"]


def test_refused_logins(app, entra, tmp_path):
    for token in (claims("o2", "eve@x.de", groups=["other"]),                 # not in the group
                  claims("o3", "ext@y.de", tid="other-tenant"),                 # other tenant
                  claims("o4", "big@x.de", groups=[], _claim_names={"groups": "src1"})):   # group overage
        c = sso_login(app, entra, token)
        assert "/login" in c.result.headers["Location"]
        assert c.get("/rules").status_code == 302
    assert not (tmp_path / "users.json").exists()
    r = app.test_client().get("/auth/callback?code=x&state=st", follow_redirects=True)   # no flow in session
    assert "try again" in r.get_data(as_text=True)


def test_admin_group_makes_administrator(app, entra, tmp_path):
    c = sso_login(app, entra, claims("o5", "boss@x.de", groups=[ADMIN_GROUP]))
    assert c.get("/settings").status_code == 200 and c.get("/users").status_code == 200
    assert "via Entra group" in c.get("/users").get_data(as_text=True)
    # cannot demote itself in MailRouter while being in the admin group, and stays admin anyway
    r = c.post("/users/boss@x.de", data={"_csrf": c.csrf, "role": "readonly", "active": "on"})
    assert r.status_code == 302 and c.get("/settings").status_code == 200
    # removed from the admin group in Entra -> at the next login the role from MailRouter applies
    c = sso_login(app, entra, claims("o5", "boss@x.de"), code="c2")
    assert c.get("/settings").status_code == 403


def test_user_added_in_advance_is_bound_on_first_login(app, entra, tmp_path):
    admin = local_login(app, "admin", "secret")
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": "Anna@x.de", "role": "poweruser",
                                       "mailboxes": ["b@x.de"], "active": "on"})
    assert r.status_code == 302
    assert "waiting for first login" in admin.get("/users").get_data(as_text=True)
    c = sso_login(app, entra, claims("o6", "anna@x.de", name="Anna"))
    u = UserStore(tmp_path / "users.json").get("anna@x.de")
    assert u["oid"] == "o6" and u["role"] == "poweruser" and u["mailboxes"] == ["b@x.de"]
    assert c.get("/rules/new").status_code == 200
    # UPN renamed in Entra -> same user (found by object ID)
    sso_login(app, entra, claims("o6", "anna.neu@x.de", name="Anna"), code="c2")
    store = UserStore(tmp_path / "users.json")
    assert store.get("anna@x.de") is None and store.get("anna.neu@x.de")["mailboxes"] == ["b@x.de"]
    assert len(store.load()) == 1


def test_sso_settings_from_env():
    assert SsoSettings.from_env({}) is None
    s = SsoSettings.from_env({"MAILROUTER_SSO_CLIENT_ID": "c", "MAILROUTER_TENANT_ID": "t"})
    assert s.tenant_id == "t" and len(s.problems()) == 2                       # secret + group missing
    s = SsoSettings.from_env({"MAILROUTER_SSO_CLIENT_ID": "c", "MAILROUTER_SSO_TENANT_ID": "t2",
                              "MAILROUTER_SSO_CLIENT_SECRET": "x", "MAILROUTER_SSO_GROUP": "ABC",
                              "MAILROUTER_BASE_URL": "https://mr.example/"})
    assert not s.problems() and s.login_group == "abc" and s.base_url == "https://mr.example"
