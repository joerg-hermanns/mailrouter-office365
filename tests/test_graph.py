"""GraphClient against a simulated Graph API (no network)."""
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mailrouter import graph as g  # noqa: E402


class Resp:
    def __init__(self, status, data=None, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}
        self.content = b"x" if data is not None else b""
        self.text = str(data)

    def json(self):
        return self._data


class Session:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)


def client(responses):
    with mock.patch.object(g.msal, "ConfidentialClientApplication"):
        c = g.GraphClient("t", "c", "s", "box@x.de", session=Session(responses))
    c._token = lambda: "TOKEN"
    return c


def test_resolve_nested_folder_creates_missing():
    c = client([
        Resp(200, {"id": "INBOX"}),                 # well-known inbox
        Resp(200, {"value": [{"id": "ERL"}]}),     # 'Done' exists
        Resp(200, {"value": []}),                  # 'Invoices' is missing
        Resp(201, {"id": "RECH"}),                 # -> anlegen
    ])
    assert c.resolve_folder("Inbox/Done/Invoices", create=True) == "RECH"
    method, url, kw = c.session.calls[-1]
    assert method == "POST" and url.endswith("/mailFolders/ERL/childFolders")
    assert kw["json"] == {"displayName": "Invoices"}
    # zweiter Aufruf kommt aus dem Cache
    assert c.resolve_folder("inbox/done/invoices") == "RECH"
    assert len(c.session.calls) == 4


def test_retry_on_429(monkeypatch):
    monkeypatch.setattr(g.time, "sleep", lambda s: None)
    c = client([Resp(429, {}, {"Retry-After": "1"}), Resp(202, None)])
    c.move_message("ID", "DEST")
    assert len(c.session.calls) == 2
    assert 'ImmutableId' in c.session.calls[0][2]["headers"]["Prefer"]


def test_error_raises():
    c = client([Resp(403, {"error": {"code": "ErrorAccessDenied", "message": "nope"}})])
    try:
        c.send_mail(["a@b.de"], "x", "y")
    except g.GraphError as exc:
        assert exc.status == 403 and "ErrorAccessDenied" in str(exc)
    else:
        raise AssertionError("no exception raised")


def test_paging():
    c = client([
        Resp(200, {"value": [{"id": "1"}], "@odata.nextLink": "https://graph.microsoft.com/v1.0/next"}),
        Resp(200, {"value": [{"id": "2"}]}),
    ])
    assert [m["id"] for m in c.list_message_ids("F", "2026-01-01T00:00:00Z")] == ["1", "2"]
    assert c.session.calls[0][2]["params"]["$filter"] == "receivedDateTime ge 2026-01-01T00:00:00Z"


def _tree_client(levels):
    """Folder chain Inbox/L2/L3/... with `levels` levels; one Graph response per level."""
    responses = []
    for i in range(levels):
        name = "Inbox" if i == 0 else f"L{i + 1}"
        responses.append(Resp(200, {"value": [{"id": f"F{i}", "displayName": name,
                                               "childFolderCount": 1 if i < levels - 1 else 0}]}))
    return client(responses)


def test_folder_list_has_no_fixed_depth_limit():
    c = _tree_client(6)
    paths = c.list_folder_paths()
    assert paths[-1] == "Inbox/L2/L3/L4/L5/L6" and len(paths) == 6        # deeper than the old limit of 3
    assert c._folder_cache["inbox/l2/l3/l4/l5/l6"] == "F5"                # IDs cached for moving
    c.clear_folder_cache()
    assert c._folder_cache == {}


def test_folder_list_depth_is_configurable():
    c = _tree_client(6)
    assert c.list_folder_paths(max_depth=2) == ["Inbox", "Inbox/L2"]


# ------------------------------------------------------------------ loop protection: X-MailRouter header
def test_sent_mails_carry_loop_header(monkeypatch):
    monkeypatch.setattr(g.GraphClient, "_loop_header_refused", False)
    html_body = {"contentType": "html", "content": "<html><body><p>original</p></body></html>"}
    c = client([Resp(202, None),
                Resp(201, {"id": "D1", "body": html_body}), Resp(200, {}), Resp(202, None),   # create → PATCH → send
                Resp(201, {"id": "D2"}), Resp(200, {"body": {"contentType": "text", "content": "orig"}}),
                Resp(200, {}), Resp(202, None)])                   # createReplyAll → GET body → PATCH → send
    c.send_mail(["a@b.de"], "S", "B")
    c.forward_message("M1", ["c@d.de"], "Event <Access>\nline 2")
    c.reply_message("M1", "thanks\nbye", reply_all=True)
    calls = c.session.calls
    send = calls[0][2]["json"]
    assert send["message"]["internetMessageHeaders"][0]["name"] == "X-MailRouter"
    assert send["message"]["internetMessageHeaders"][0]["value"].startswith("send; MailRouter ")
    assert calls[1][1].endswith("/messages/M1/createForward")
    fwd = calls[1][2]["json"]
    assert "comment" not in fwd and fwd["toRecipients"] == [{"emailAddress": {"address": "c@d.de"}}]
    assert fwd["message"]["internetMessageHeaders"][0]["value"].startswith("forward; ")
    assert calls[2][0] == "PATCH" and calls[2][1].endswith("/messages/D1")
    assert calls[2][2]["json"]["body"] == {
        "contentType": "HTML",
        "content": "<html><body><div>Event &lt;Access&gt;<br>\r\nline 2</div>\r\n<br>\r\n<p>original</p></body></html>"}
    assert calls[3][0] == "POST" and calls[3][1].endswith("/messages/D1/send")
    assert calls[4][1].endswith("/messages/M1/createReplyAll") and "comment" not in calls[4][2]["json"]
    assert calls[4][2]["json"]["message"]["internetMessageHeaders"][0]["value"].startswith("replyAll; ")
    assert calls[5][0] == "GET" and calls[5][1].endswith("/messages/D2")      # body not in the create answer
    assert calls[6][2]["json"]["body"] == {"contentType": "Text", "content": "thanks\r\nbye\r\n\r\norig"}
    assert calls[7][1].endswith("/messages/D2/send")


def test_importance_on_sent_forwarded_and_replied_mails(monkeypatch):
    monkeypatch.setattr(g.GraphClient, "_loop_header_refused", False)
    c = client([Resp(202, None), Resp(201, {"id": "D1"}), Resp(202, None), Resp(201, {"id": "D2"}), Resp(202, None),
                Resp(202, None)])
    c.send_mail(["a@b.de"], "S", "B", importance="high")
    c.forward_message("M1", ["c@d.de"], importance="high")
    c.reply_message("M1", "", importance="low")
    calls = c.session.calls
    assert calls[0][2]["json"]["message"]["importance"] == "high"
    assert calls[1][2]["json"]["message"]["importance"] == "high"
    assert calls[3][2]["json"]["message"]["importance"] == "low"
    c.send_mail(["a@b.de"], "S", "B")
    assert "importance" not in calls[5][2]["json"]["message"]
    monkeypatch.setattr(g.GraphClient, "_loop_header_refused", True)        # fallback: direct forward
    c2 = client([Resp(202, None), Resp(202, None)])
    c2.forward_message("M1", ["c@d.de"], importance="high")
    c2.forward_message("M1", ["c@d.de"])
    assert c2.session.calls[0][2]["json"]["message"] == {"importance": "high"}
    assert "message" not in c2.session.calls[1][2]["json"]


def test_with_comment():
    assert g.with_comment({"contentType": "html", "content": "<p>x</p>"}, "a & b") == \
        {"contentType": "HTML", "content": "<div>a &amp; b</div>\r\n<br>\r\n<p>x</p>"}      # no <body> tag
    assert g.with_comment({}, "hi")["content"] == "hi\r\n\r\n"


def test_forward_without_header_if_graph_refuses_it(monkeypatch):
    monkeypatch.setattr(g.GraphClient, "_loop_header_refused", False)
    c = client([Resp(400, {"error": {"code": "ErrorInvalidProperty", "message": "internetMessageHeaders"}}),
                Resp(202, None), Resp(202, None)])
    c.forward_message("M1", ["c@d.de"])                     # refused → direct forward without the header
    assert c.session.calls[0][1].endswith("/createForward")
    assert c.session.calls[1][1].endswith("/messages/M1/forward") and "message" not in c.session.calls[1][2]["json"]
    c.reply_message("M1", "x")                               # remembered: no second attempt with the header
    assert len(c.session.calls) == 3 and c.session.calls[2][1].endswith("/messages/M1/reply")
    monkeypatch.setattr(g.GraphClient, "_loop_header_refused", False)
    c2 = client([Resp(403, {"error": {"code": "ErrorAccessDenied", "message": "no"}})])
    try:
        c2.forward_message("M1", ["c@d.de"])
        raise AssertionError("403 must be raised")
    except g.GraphError as exc:
        assert exc.status == 403 and len(c2.session.calls) == 1


def test_failed_send_removes_the_draft(monkeypatch):
    monkeypatch.setattr(g.GraphClient, "_loop_header_refused", False)
    c = client([Resp(201, {"id": "D1", "body": {"contentType": "text", "content": ""}}), Resp(200, {}),
                Resp(403, {"error": {"code": "ErrorSendAsDenied", "message": "no"}}), Resp(204, None)])
    try:
        c.reply_message("M1", "x")
        raise AssertionError("must raise")
    except g.GraphError:
        pass
    assert c.session.calls[3][0] == "DELETE" and c.session.calls[3][1].endswith("/messages/D1")


def test_has_loop_header():
    assert g.has_loop_header({"internetMessageHeaders": [{"name": "Received", "value": "x"},
                                                         {"name": "x-mailrouter", "value": "forward; MailRouter 3.12.0"}]}) \
        == "forward; MailRouter 3.12.0"
    assert g.has_loop_header({"internetMessageHeaders": [{"name": "X-Mailer", "value": "Outlook"}]}) is None
    assert g.has_loop_header({}) is None
    assert "internetMessageHeaders" in g.MESSAGE_FIELDS
