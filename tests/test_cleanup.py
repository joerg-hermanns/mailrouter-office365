"""Folder clean-up: age filter, preview, subfolders, limit, schedule, batch delete, web UI."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import cleanup as fc  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter.graph import GraphClient, GraphError  # noqa: E402

NOW = datetime.now(timezone.utc)


def ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


class CleanGraph:
    """Folders: path -> id, children, mails (id, receivedDateTime) per folder id."""

    def __init__(self):
        self.folders = {"inbox/monitoring": "F1", "archive": "F2"}
        self.children = {"F2": ["F2a"], "F2a": ["F2b"]}
        self.mails = {
            "F1": [("m1", ago(40)), ("m2", ago(31)), ("m3", ago(29)), ("m4", ago(1))],
            "F2": [("a1", ago(400))], "F2a": [("a2", ago(500)), ("a3", ago(10))], "F2b": [("a4", ago(1000))],
        }
        self.deleted: list[tuple[str, bool]] = []
        self.mailbox = None

    def for_mailbox(self, mbx):
        self.mailbox = mbx
        return self

    def resolve_folder(self, path, create=False):
        try:
            return self.folders[path.lower()]
        except KeyError:
            raise GraphError(f"folder '{path}' not found")

    def list_subfolder_ids(self, fid):
        out = []
        for c in self.children.get(fid, []):
            out += [c] + self.list_subfolder_ids(c)
        return out

    def list_messages_before(self, fid, before_iso):
        return iter([{"id": i, "receivedDateTime": t} for i, t in sorted(self.mails.get(fid, []), key=lambda x: x[1])
                     if t < before_iso])

    def delete_messages(self, ids, permanent=False):
        self.deleted += [(i, permanent) for i in ids]
        return len(ids), []


@pytest.fixture
def env(tmp_path):
    store = st.StateStore(tmp_path / "state.db")
    path = tmp_path / fc.FILE_NAME
    graph = CleanGraph()
    return graph, store, path


def entry(**kw):
    e = fc.new_entry()
    e.update({"mailbox": "box@x.de", "folder": "Inbox/Monitoring", "days": 30, "active": True}, **kw)
    return e


def test_deletes_only_older_mails(env):
    graph, store, path = env
    fc.save(path, {"run_hour": 3, "entries": [entry()]})
    run = fc.FolderCleaner(graph, store, path, ["box@x.de"]).run(trigger="manual")
    assert sorted(i for i, _ in graph.deleted) == ["m1", "m2"] and graph.mailbox == "box@x.de"
    assert run.total_deleted == 2 and not run.total_failed
    assert fc.FolderCleaner(graph, store, path, ["box@x.de"]).history()[0].total_deleted == 2


def test_preview_deletes_nothing(env):
    graph, store, path = env
    fc.save(path, {"entries": [entry(mode="permanent")]})
    run = fc.FolderCleaner(graph, store, path, ["box@x.de"]).run(dry_run=True)
    assert graph.deleted == [] and run.total_found == 2
    assert "would be deleted" in run.summary() and "2 mail(s) would be deleted" in run.results[0].summary(True)


def test_subfolders_permanent_and_inactive(env):
    graph, store, path = env
    fc.save(path, {"entries": [entry(folder="Archive", days=365, subfolders=True, mode="permanent"),
                               entry(active=False)]})
    run = fc.FolderCleaner(graph, store, path, ["box@x.de"]).run()
    assert sorted(graph.deleted) == [("a1", True), ("a2", True), ("a4", True)]
    assert len(run.results) == 1 and run.results[0].folders == 3


def test_single_entry_runs_even_if_inactive(env):
    graph, store, path = env
    e = entry(active=False)
    fc.save(path, {"entries": [e, entry(folder="Archive", days=1)]})
    fc.FolderCleaner(graph, store, path, ["box@x.de"]).run(entry_id=e["id"])
    assert sorted(i for i, _ in graph.deleted) == ["m1", "m2"]


def test_limit_per_run(env):
    graph, store, path = env
    fc.save(path, {"entries": [entry(days=1)]})
    run = fc.FolderCleaner(graph, store, path, ["box@x.de"], max_per_folder=2).run()
    assert len(graph.deleted) == 2 and run.results[0].more and "limit" in run.results[0].summary(False)


def test_errors_are_reported_per_folder(env):
    graph, store, path = env
    fc.save(path, {"entries": [entry(folder="Gone"), entry(mailbox="other@x.de", folder="Archive"), entry()]})
    run = fc.FolderCleaner(graph, store, path, ["box@x.de"]).run()
    errs = {r.folder: r.error for r in run.results}
    assert "not found" in errs["Gone"] and "not configured" in errs["Archive"] and errs["Inbox/Monitoring"] is None
    assert run.total_deleted == 2 and run.total_failed == 2


def test_schedule_once_a_day_from_run_hour(env):
    graph, store, path = env
    cleaner = fc.FolderCleaner(graph, store, path, ["box@x.de"])
    day = datetime(2026, 11, 28, 2, 59).astimezone()
    fc.save(path, {"run_hour": 3, "entries": []})
    assert not cleaner.is_due(day.replace(hour=10))                 # nothing configured
    fc.save(path, {"run_hour": 3, "entries": [entry()]})
    assert not cleaner.is_due(day.replace(hour=16))                  # first time: not right away …
    assert cleaner.next_run(day.replace(hour=16)).date() == day.date() + timedelta(days=1)
    assert not cleaner.is_due(day.replace(hour=20))
    assert cleaner.is_due(day.replace(hour=3) + timedelta(days=1))   # … but tomorrow at 03:00
    store.set_meta(fc.LAST_DAY_META, (day.date() - timedelta(days=1)).isoformat())
    assert not cleaner.is_due(day)                                   # before 03:00
    assert cleaner.next_run(day).hour == 3 and cleaner.next_run(day).date() == day.date()
    assert cleaner.is_due(day.replace(hour=3, minute=0))
    cleaner.mark_done(day.replace(hour=3))
    assert not cleaner.is_due(day.replace(hour=23))                  # done today
    assert cleaner.is_due(day.replace(hour=3) + timedelta(days=1))   # tomorrow again
    assert cleaner.is_due(day.replace(hour=15) + timedelta(days=3))  # after a downtime: catches up at once


def test_validation_and_normalize():
    e = fc.normalize_entry({"mailbox": " Box@X.de ", "folder": "/Inbox/Old/", "days": "abc", "mode": "x",
                            "subfolders": "on", "active": "0"})
    assert e["mailbox"] == "box@x.de" and e["folder"] == "Inbox/Old" and e["subfolders"] and not e["active"]
    probs = fc.validate_entry(e, ["box@x.de"])
    assert any("between" in p for p in probs) and any("mode" in p for p in probs)
    assert fc.validate_entry(entry(), ["box@x.de"]) == []


# ------------------------------------------------------------ Graph batch
class BatchGraph(GraphClient):
    def __init__(self, answers):
        self.mailbox, self.answers, self.calls = "box@x.de", answers, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("json")))
        reqs = kw["json"]["requests"]
        return {"responses": [{"id": r["id"], **self.answers(r, len(self.calls))} for r in reqs]}


def test_batch_delete_chunks_retries_and_errors(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)

    def answers(r, call):
        mid = r["url"].split("/messages/")[1].split("/")[0]
        if mid == "throttled" and call <= 2:
            return {"status": 429, "headers": {"Retry-After": "1"}}
        if mid == "gone":
            return {"status": 404}
        if mid == "locked":
            return {"status": 403, "body": {"error": {"code": "ErrorAccessDenied", "message": "no"}}}
        return {"status": 204}

    g = BatchGraph(answers)
    ids = [f"m{i}" for i in range(23)] + ["throttled", "gone", "locked"]
    deleted, errors = g.delete_messages(ids, permanent=True)
    assert deleted == 25 and len(errors) == 1 and "ErrorAccessDenied" in errors[0]
    assert all(c[1] == "/$batch" and len(c[2]["requests"]) <= 20 for c in g.calls)
    first = g.calls[0][2]["requests"][0]
    assert first["method"] == "POST" and first["url"].endswith("/permanentDelete")

    g2 = BatchGraph(lambda r, c: {"status": 204})
    assert g2.delete_messages(["a"], permanent=False) == (1, [])
    assert g2.calls[0][2]["requests"][0]["method"] == "DELETE"


# ------------------------------------------------------------------- web
@pytest.fixture
def client(tmp_path, monkeypatch):
    from mailrouter.web import create_app
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\nlogging: {file: null}\n",
        encoding="utf-8")

    class FakeWorker:
        def __init__(self):
            from mailrouter.config import Config
            from mailrouter.worker import WorkerStatus
            self.config = Config.load(tmp_path / "config.yaml")
            self.status = WorkerStatus()
            self.triggered = []

        def trigger_cleanup(self, dry_run=False, entry_id=None):
            self.triggered.append((dry_run, entry_id))

    w = FakeWorker()
    app = create_app(tmp_path / "config.yaml", worker=w)
    app.config["TESTING"] = True
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token})
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    c.worker, c.path = w, tmp_path / fc.FILE_NAME
    return c


def test_web_add_edit_run_delete(client):
    assert "No folders for this mailbox yet" in client.get("/cleanup").get_data(as_text=True)
    form = {"_csrf": client.csrf, "mailbox": "box@x.de", "folder": "Inbox/Monitoring", "days": "30",
            "mode": "trash", "subfolders": "on", "active": "on"}
    assert client.post("/cleanup/new", data=form).status_code == 302
    e = json.loads(client.path.read_text())["entries"][0]
    assert e["folder"] == "Inbox/Monitoring" and e["days"] == 30 and e["subfolders"]

    # same folder twice is refused, invalid age too
    assert client.post("/cleanup/new", data=form).status_code == 400
    bad = client.post(f"/cleanup/{e['id']}", data={**form, "days": "0"})
    assert bad.status_code == 400 and "between" in bad.get_data(as_text=True)

    page = client.get("/cleanup").get_data(as_text=True)
    assert "Inbox/Monitoring" in page and "30 days" in page and "+ subfolders" in page

    client.post("/cleanup/run", data={"_csrf": client.csrf, "dry_run": "1"})
    client.post("/cleanup/run", data={"_csrf": client.csrf})
    client.post(f"/cleanup/{e['id']}/preview", data={"_csrf": client.csrf})
    assert client.worker.triggered == [(True, None), (False, None), (True, e["id"])]

    client.post("/cleanup/schedule", data={"_csrf": client.csrf, "run_hour": "22"})
    assert json.loads(client.path.read_text())["run_hour"] == 22

    client.post(f"/cleanup/{e['id']}/toggle", data={"_csrf": client.csrf})
    assert json.loads(client.path.read_text())["entries"][0]["active"] is False
    client.post(f"/cleanup/{e['id']}/delete", data={"_csrf": client.csrf})
    assert json.loads(client.path.read_text())["entries"] == []


def test_web_grouped_by_mailbox_with_filter(client):
    fc.save(client.path, {"entries": [
        {**fc.new_entry(), "active": True, "mailbox": "box@x.de", "folder": "Inbox/Monitoring", "days": 30, "subfolders": True},
        {**fc.new_entry(), "active": True, "mailbox": "box@x.de", "folder": "Archive/Old", "days": 365, "mode": "permanent",
         "active": False},
        {**fc.new_entry(), "active": True, "mailbox": "gone@x.de", "folder": "Inbox/X", "days": 10}]})
    page = client.get("/cleanup").get_data(as_text=True)
    assert 'id="rule-filter" data-key="mailrouter.cleanup.mailboxes" data-noun="folder|folders"' in page
    assert 'id="mbx-chips"' in page and 'value="tag:permanent"' in page and "MR.ruleFilter()" in page
    assert page.count('class="card flush rule-group"') == 2                # box@x.de + the unknown mailbox
    assert "not configured – skipped" in page
    rows = re.findall(r'<tr class="rule-row.*?>', page, re.S)
    mon = next(r for r in rows if "inbox/monitoring" in r)
    old = next(r for r in rows if "archive/old" in r)
    gone = next(r for r in rows if "inbox/x" in r)
    assert 'data-tags="trash subfolders"' in mon and 'data-state="active"' in mon and "30 days" in mon
    assert 'data-tags="permanent"' in old and 'data-state="inactive"' in old and "permanently" in old
    assert 'data-error="1"' in gone                                         # mailbox not configured
    # "+ Folder for this mailbox" preselects the mailbox
    assert 'value="box@x.de" selected' in client.get("/cleanup/new?mailbox=box@x.de").get_data(as_text=True)


def test_worker_runs_cleanup_daily_and_on_demand(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    graph = CleanGraph()
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: graph)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    fc.save(fc.cleanup_path(w.config), {"run_hour": 0, "entries": [entry()]})
    w.store.set_meta(fc.LAST_DAY_META, "2026-01-01")      # an earlier run exists -> due today

    run = w.run_cleanup(dry_run=True, trigger="preview")
    assert run.total_found == 2 and graph.deleted == [] and not w.status.cleanup_busy

    w._cleanup_if_due()                                    # run_hour 0 -> due today
    assert len(graph.deleted) == 2
    graph.deleted.clear()
    w._cleanup_if_due()                                    # not twice a day
    assert graph.deleted == []
    assert [r.trigger for r in w.cleaner.history()] == ["schedule", "preview"]


# ------------------------------------------------------------------ 3.3: running number per mailbox
def test_folders_run_in_the_order_of_their_number(env):
    graph, store, path = env
    graph.folders["inbox/zzz"] = "F3"
    fc.save(path, {"entries": [entry(folder="Archive", no=20), entry(folder="Inbox/Monitoring", no=30),
                               entry(folder="Inbox/zzz", no=10)]})
    run = fc.FolderCleaner(graph, store, path, ["box@x.de"]).run(dry_run=True)
    assert [r.folder for r in run.results] == ["Inbox/zzz", "Archive", "Inbox/Monitoring"]


def test_old_cleanup_file_is_numbered_once_by_folder_name(tmp_path):
    path = tmp_path / fc.FILE_NAME
    path.write_text(json.dumps({"version": 1, "entries": [
        {"id": "b", "mailbox": "a@x.de", "folder": "Zeta", "days": 30},
        {"id": "a", "mailbox": "a@x.de", "folder": "Alpha", "days": 30},
        {"id": "c", "mailbox": "b@x.de", "folder": "Mid", "days": 30}]}), encoding="utf-8")
    assert fc.migrate_numbering(path, lambda m: (100, 5) if m == "b@x.de" else (10, 10)) == 3
    got = {e["folder"]: e["no"] for e in fc.load(path)["entries"]}
    assert got == {"Alpha": 10, "Zeta": 20, "Mid": 100}
    assert fc.migrate_numbering(path) == 0                       # only once


def test_web_number_new_folder_and_renumber(client):
    form = {"_csrf": client.csrf, "mailbox": "box@x.de", "days": "30", "mode": "trash", "active": "on"}
    page = client.get("/cleanup/new?mailbox=box@x.de").get_data(as_text=True)
    assert 'name="no" type="number" min="0" step="1" value="10"' in page
    for folder, no in (("A", ""), ("B", ""), ("C", "15")):
        assert client.post("/cleanup/new", data={**form, "folder": folder, "no": no}).status_code == 302
    nums = {e["folder"]: e["no"] for e in json.loads(client.path.read_text())["entries"]}
    assert nums == {"A": 10, "B": 20, "C": 15}                   # empty = after the last one
    html = client.get("/cleanup").get_data(as_text=True)
    assert html.index("<strong>A</strong>") < html.index("<strong>C</strong>") < html.index("<strong>B</strong>")
    assert "⇅ Renumber" in html
    r = client.post("/cleanup/renumber", data={"_csrf": client.csrf, "mailbox": "box@x.de"}, follow_redirects=True)
    assert "renumbered" in r.get_data(as_text=True)
    nums = {e["folder"]: e["no"] for e in json.loads(client.path.read_text())["entries"]}
    assert nums == {"A": 10, "C": 20, "B": 30}                   # same order, start 10, step 10


def test_new_entry_starts_inactive():
    assert fc.new_entry()["active"] is False
    assert fc.normalize_entry({"mailbox": "b@x.de", "folder": "Inbox/X", "days": 5})["active"] is True   # old entries
