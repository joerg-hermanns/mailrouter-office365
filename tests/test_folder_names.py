"""4.5: real names of the well-known folders (Inbox / Posteingang / Bandeja de entrada …) per mailbox."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import dedup as dd  # noqa: E402
from mailrouter.graph import (GraphClient, GraphError, folder_aliases, localize_path,  # noqa: E402
                              same_folder)

GERMAN = {"inbox": "Posteingang", "sentitems": "Gesendete Elemente", "deleteditems": "Gelöschte Elemente"}


def test_aliases_and_localized_paths():
    a = folder_aliases(GERMAN)
    assert a["inbox"] == a["posteingang"] == "Posteingang" and a["sent items"] == "Gesendete Elemente"
    assert "archive" not in a                                          # this mailbox has no archive
    assert localize_path("Inbox/Invoices/2026", a) == "Posteingang/Invoices/2026"
    assert localize_path("/inbox/", a) == "Posteingang"
    assert localize_path("Projects/Inbox", a) == "Projects/Inbox"     # only the first part
    es = folder_aliases({"inbox": "Bandeja de entrada"})
    assert localize_path("Posteingang/X", es) == "Bandeja de entrada/X"
    assert localize_path("Bandeja de entrada/X", es) == "Bandeja de entrada/X"


def test_same_folder():
    assert same_folder("Inbox/Done", "Posteingang/done")
    assert same_folder("/Sent Items", "sentitems")
    assert not same_folder("Inbox", "Inbox/Done")
    e = dd.normalize_entry({**dd.new_entry(), "mailbox": "b@x.de", "folder": "Posteingang", "target": "Inbox"})
    assert any("another folder" in p for p in dd.validate_entry(e, ["b@x.de"]))


class FakeGraph(GraphClient):
    def __init__(self):
        self.mailbox, self.calls, self._folder_cache, self._wk_names = "b@x.de", [], {}, None

    def request(self, method, url, **kw):
        self.calls.append(url)
        wk = url.rsplit("/", 1)[1]
        if wk not in ("inbox", "sentitems"):
            raise GraphError("not found", 404)
        return {"id": f"ID-{wk}", "displayName": {"inbox": "Posteingang", "sentitems": "Gesendete Elemente"}[wk]}


def test_well_known_names_are_read_once_and_cached():
    g = FakeGraph()
    assert g.well_known_names() == {"inbox": "Posteingang", "sentitems": "Gesendete Elemente"}
    n = len(g.calls)
    assert n == 6                                                      # one request per well-known folder
    g.well_known_names()
    assert len(g.calls) == n                                           # cached
    assert g.resolve_folder("Posteingang") == "ID-inbox"               # id cached under the real name too
    g.clear_folder_cache()
    g.well_known_names()
    assert len(g.calls) == 2 * n
    clone = g.for_mailbox("c@x.de")
    assert clone._wk_names is None


def test_api_folders_sends_aliases_and_inbox(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    from mailrouter.web import create_app
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")

    class Box:
        def __init__(self, folders, names):
            self.folders, self.names = folders, names

        def list_folder_paths(self, max_depth=50):
            return list(self.folders)

        def well_known_names(self):
            return dict(self.names)

    class Graph:
        boxes = {"a@x.de": Box(["Inbox"], {"inbox": "Inbox"}),
                 "b@x.de": Box(["Posteingang", "Posteingang/Tickets"], GERMAN)}

        def for_mailbox(self, m):
            return self.boxes[m.lower()]

    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: Graph())
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailboxes: [a@x.de, b@x.de]\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    c = create_app(tmp_path / "config.yaml", worker=w).test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token})
    b = c.get("/api/folders?mailbox=b@x.de").get_json()
    assert b["inbox"] == "Posteingang" and b["aliases"]["inbox"] == "Posteingang"
    assert b["folders"] == ["Posteingang", "Posteingang/Tickets"]
    assert c.get("/api/folders?mailbox=b@x.de").get_json()["aliases"]["posteingang"] == "Posteingang"   # cached
    assert c.get("/api/folders?mailbox=a@x.de").get_json()["inbox"] == "Inbox"
