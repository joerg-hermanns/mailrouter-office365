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
