"""2.20.1: the "Open mail" link in Teams cards / {link} keeps working after MailRouter moved the mail."""
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter.graph import GraphError  # noqa: E402
from mailrouter.rules import MailView  # noqa: E402
from mailrouter.templating import mail_link  # noqa: E402
from mailrouter.web import create_app  # noqa: E402

MID = "AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A/x+y=="
ENC = "AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A%2Fx%2By%3D%3D"


def mail():
    return MailView(id=MID, sender="a@b.de", sender_name="", subject="S", body="", received="",
                    raw={"webLink": "https://outlook.office365.com/owa/?ItemID=OLD"})


def test_link_points_to_mailrouter_when_base_url_is_set(monkeypatch):
    monkeypatch.delenv("MAILROUTER_BASE_URL", raising=False)
    assert mail_link(mail(), "Box@x.de") == ("https://outlook.office.com/mail/box@x.de/deeplink/read/" + ENC +
                                             "?ItemID=" + ENC + "&exvsurl=1")      # immutable deeplink (2.20.4)
    monkeypatch.setenv("MAILROUTER_BASE_URL", "https://mr.example/")
    assert mail_link(mail(), "Box@x.de") == \
        "https://mr.example/open/box@x.de/AAkALgAAAAAAHYQDEapmEc2byACqAC-EWg0A%2Fx%2By%3D%3D"
    assert mail_link(mail(), "") == "https://outlook.office365.com/owa/?ItemID=OLD"


class Graph:
    def __init__(self, fail=None):
        self.fail, self.asked = fail, []

    def for_mailbox(self, mbx):
        self.mbx = mbx
        return self

    def get_web_link(self, mid):
        self.asked.append((self.mbx, mid))
        if self.fail:
            raise self.fail
        return "https://outlook.office365.com/owa/?ItemID=NEW&exvsurl=1&viewmodel=ReadMessageItem"

    def get_web_link_immutable(self, mid):
        if self.fail:
            raise self.fail
        return "https://outlook.office365.com/owa/?ItemID=IMMUTABLE"

    def translate_id(self, mid, target="restId"):
        if self.fail:
            raise self.fail
        return {"restId": "REST-ID", "ewsId": "EWS/ID+"}[target]


def make_app(tmp_path, monkeypatch, graph):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [box@x.de]\n", encoding="utf-8")
    from mailrouter.config import Config
    worker = SimpleNamespace(graph=graph, config=Config.load(tmp_path / "config.yaml"),
                             status=SimpleNamespace(paused=False, running=True), pusher=None)
    app = create_app(tmp_path / "config.yaml", worker=worker)
    app.config["TESTING"] = True
    return app


def login(c, path):
    r = c.get(path)
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    page = c.get(r.headers["Location"]).get_data(as_text=True)
    token = re.search(r'name="_csrf" value="([^"]+)"', page).group(1)
    action = re.search(r'<form method="post"[^>]*action="([^"]*)"', page)
    url = action.group(1).replace("&amp;", "&") if action and action.group(1) else r.headers["Location"]
    return c.post(url, data={"username": "admin", "password": "secret", "_csrf": token})


def test_open_route_forwards_to_the_current_outlook_link(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_BASE_URL", "http://localhost")
    g = Graph()
    c = make_app(tmp_path, monkeypatch, g).test_client()
    link = mail_link(mail(), "box@x.de")
    path = link[len("http://localhost"):]
    r = login(c, path)                                       # not logged in -> login -> back to the link
    assert r.status_code == 302
    back = r.headers["Location"]
    assert back.endswith(f"/open/box@x.de/{MID}")              # the decoded path still leads to the mail
    deeplink = f"https://outlook.office.com/mail/box@x.de/deeplink/read/{ENC}?ItemID={ENC}&exvsurl=1"
    r = c.get(back)
    assert r.status_code == 302 and r.headers["Location"] == deeplink        # default: immutable deeplink in the mailbox
    with c.session_transaction() as s:
        csrf = s["csrf"]
    c.post("/settings/open-link", data={"_csrf": csrf, "mode": "mailbox", "back": "/rules"})
    in_mailbox = "https://outlook.office365.com/owa/box@x.de/?ItemID=NEW&exvsurl=1&viewmodel=ReadMessageItem"
    r = c.get(path)
    assert r.status_code == 302 and r.headers["Location"] == in_mailbox
    assert g.asked[-1] == ("box@x.de", MID)                  # the immutable ID, decoded correctly
    assert c.get("/open/other@x.de/abc").status_code == 404  # unknown mailbox
    # link test page (administrators) and switching the variant
    page = c.get(path + "?test=1").get_data(as_text=True)
    assert "in the mailbox" in page and "ItemID=IMMUTABLE" in page and "in use" in page
    c.post("/settings/open-link", data={"_csrf": csrf, "mode": "plain", "back": "/rules"})
    assert c.get(path).headers["Location"] == "https://outlook.office365.com/owa/?ItemID=NEW&exvsurl=1&viewmodel=ReadMessageItem"
    # 2.20.3: direct links of the new Outlook on the web
    assert "/mail/box@x.de/id/EWS%2FID%2B" in page and "/mail/deeplink/read/REST-ID" in page
    assert "MAILROUTER_BASE_URL is not set" not in page
    c.post("/settings/open-link", data={"_csrf": csrf, "mode": "id_mailbox:ews", "back": "/rules"})
    assert c.get(path).headers["Location"] == "https://outlook.office.com/mail/box@x.de/id/EWS%2FID%2B"
    c.post("/settings/open-link", data={"_csrf": csrf, "mode": "id_plain:immutable", "back": "/rules"})
    assert c.get(path).headers["Location"] == "https://outlook.office.com/mail/id/" + MID.replace("/", "%2F") \
        .replace("+", "%2B").replace("=", "%3D")
    assert c.post("/settings/open-link", data={"_csrf": csrf, "mode": "bogus"}).status_code == 400


def test_link_test_warns_without_base_url(tmp_path, monkeypatch):
    monkeypatch.delenv("MAILROUTER_BASE_URL", raising=False)
    c = make_app(tmp_path, monkeypatch, Graph()).test_client()
    login(c, "/open/box@x.de/abc?test=1")
    assert "MAILROUTER_BASE_URL is not set" in c.get("/open/box@x.de/abc?test=1").get_data(as_text=True)


def test_owa_in_mailbox():
    from mailrouter.templating import owa_in_mailbox
    assert owa_in_mailbox("https://outlook.office365.com/owa/?ItemID=A%2BB&exvsurl=1", "Info@X.de") == \
        "https://outlook.office365.com/owa/info@x.de/?ItemID=A%2BB&exvsurl=1"
    assert owa_in_mailbox("https://outlook.office.com/mail/deeplink?x", "a@b.de") == \
        "https://outlook.office.com/mail/deeplink?x"                           # unknown form: unchanged


class FakeGraphClient:
    """GraphClient.get_web_link with a scripted request()."""
    def __init__(self, accepts_immutable):
        from mailrouter.graph import GraphClient
        self.client = GraphClient.__new__(GraphClient)
        self.client.mailbox = "box@x.de"
        self.calls = []

        def request(method, url, json=None, params=None, extra_headers=None, max_retries=5):
            self.calls.append((method, url, (extra_headers or {}).get("Prefer", "")))
            if method == "POST":
                return {"value": [{"sourceId": json["inputIds"][0], "targetId": "REST-ID"}]}
            if url.endswith("/IMM") and not accepts_immutable:
                raise GraphError("not found", 404)
            return {"webLink": f"https://outlook.office365.com/owa/?ItemID={url.rsplit('/', 1)[1]}"}
        self.client.request = request


def test_web_link_is_fetched_without_immutable_ids():
    f = FakeGraphClient(accepts_immutable=True)
    assert f.client.get_web_link("IMM").endswith("ItemID=IMM")
    assert f.calls == [("GET", "/users/box@x.de/messages/IMM", 'outlook.body-content-type="text"')]   # no IdType
    f = FakeGraphClient(accepts_immutable=False)                 # Graph wants the regular ID: translate it first
    assert f.client.get_web_link("IMM").endswith("ItemID=REST-ID")
    assert [c[0] for c in f.calls] == ["GET", "POST", "GET"] and "translateExchangeIds" in f.calls[1][1]


def test_open_route_errors(tmp_path, monkeypatch):
    c = make_app(tmp_path, monkeypatch, Graph(fail=GraphError("gone", 404))).test_client()
    login(c, "/open/box@x.de/abc")
    r = c.get("/open/box@x.de/abc")
    assert r.status_code == 404 and "deleted permanently" in r.get_data(as_text=True)
