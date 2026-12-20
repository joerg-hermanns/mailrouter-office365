"""Deduplicator (4.4): normalizing, similarity, grouping, runs, schedule, batch move, worker, web UI and rights."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import dedup as dd  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter.graph import GraphClient, GraphError  # noqa: E402

NOW = datetime.now(timezone.utc)


def ago(hours):
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def gmail(mid, subject, body, hours, sender="alerts@nas.de"):
    return {"id": mid, "from": {"emailAddress": {"address": sender}}, "subject": subject,
            "body": {"content": body}, "receivedDateTime": ago(hours)}


def mail(mid, subject, body, hours, sender="alerts@nas.de"):
    return dd.Mail.from_graph(gmail(mid, subject, body, hours, sender))


# ------------------------------------------------------------ similarity
def test_normalize_replaces_numbers_links_ids_and_cuts_quotes():
    n = dd.normalize("Job 4711 failed at 03:12 on 19.12.2026 – see https://x.de/a?id=7 or ops@x.de, "
                     "id 3f2504e0-4f89-11d3-9a0c-0305e82c3301, hash deadbeef42\n"
                     "> quoted line\n-----Original Message-----\nFrom: someone\nSent: today\nold text")
    assert n == "job # failed at # on # see url or email id # hash #"


def test_similarity_ignores_counters_but_not_words():
    a = mail("a", "Backup job 4711 failed at 03:12", "Job SQL on srv-db01 failed at 2026-12-19 03:12:44.", 1)
    b = mail("b", "Backup job 4712 failed at 03:41", "Job SQL on srv-db01 failed at 2026-12-19 03:41:02.", 2)
    c = mail("c", "Backup completed", "All jobs finished.", 3)
    other = mail("d", a.subject, "Job SQL on srv-db01 failed at 2026-12-19 03:12:44.", 1, sender="x@y.de")
    assert dd.similarity(a, b) == 100.0
    assert dd.similarity(a, c) < 20
    assert dd.similarity(a, other) == 0.0                       # another sender is never a duplicate
    s1, s2 = mail("s1", "CRITICAL: Server A down", "Ping timeout for A.", 1), \
        mail("s2", "CRITICAL: Server B down", "Ping timeout for B.", 2)
    assert 40 < dd.similarity(s1, s2) < 90                      # a real difference stays below a high threshold
    empty1, empty2 = mail("e1", "Ping 1", "", 1), mail("e2", "Ping 2", "", 2)
    assert dd.similarity(empty1, empty2) == 100.0               # without text only the subject counts


def test_grouping_keeps_the_newest():
    mails = [mail(f"m{i}", f"Job {i} failed", f"Job {i} failed at {i}:00", hours=i) for i in range(1, 6)]
    mails.append(mail("x", "Something else entirely", "Different text here", 0.5))
    groups = dd.group_mails(mails, 90, keep=2)
    assert len(groups) == 1
    g = groups[0]
    assert [m["id"] for m in g.kept] == ["m1", "m2"]            # newest two stay
    assert [m["id"] for m in g.moved] == ["m3", "m4", "m5"]
    assert dd.group_mails(mails, 90, keep=5) == []              # nothing to move


def test_validation_and_normalize():
    e = dd.normalize_entry({"mailbox": " Box@X.de ", "folder": "/Inbox/", "target": "Inbox", "similarity": "abc",
                            "keep": "0", "days": "200", "interval": "1"})
    assert e["mailbox"] == "box@x.de" and e["folder"] == "Inbox" and e["similarity"] == 0
    probs = " | ".join(dd.validate_entry(e, ["other@x.de"]))
    for text in ("not configured", "another folder", "similarity", "keep", "time window", "interval"):
        assert text in probs
    ok = dd.normalize_entry({**dd.new_entry(), "mailbox": "box@x.de"})
    assert dd.validate_entry(ok, ["box@x.de"]) == []


def test_load_save_roundtrip(tmp_path):
    p = tmp_path / dd.FILE_NAME
    assert dd.load(p)["entries"] == []
    dd.save(p, {"entries": [{**dd.new_entry(), "mailbox": "box@x.de", "keep": 3}]})
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["version"] == dd.VERSION and data["entries"][0]["keep"] == 3
    assert dd.load(p)["entries"][0]["target"] == dd.DEFAULT_TARGET


# ------------------------------------------------------------------ runs
class DedupGraph:
    def __init__(self, mails):
        self.mails = mails
        self.moved: list[tuple[str, str]] = []
        self.created: list[str] = []

    def for_mailbox(self, mbx):
        return self

    def resolve_folder(self, path, create=False):
        if path == "Inbox":
            return "F-INBOX"
        if path == "Missing":
            raise GraphError("folder 'Missing' not found")
        if create:
            self.created.append(path)
        return "F-" + path

    def list_messages_since(self, folder_id, since):
        return iter(sorted((m for m in self.mails if m["receivedDateTime"] >= since),
                           key=lambda m: m["receivedDateTime"], reverse=True))

    def move_messages(self, ids, dest):
        self.moved += [(i, dest) for i in ids]
        return len(ids), []


@pytest.fixture
def env(tmp_path):
    mails = [gmail(f"j{i}", f"Backup job {4710 + i} failed", f"Job failed at 0{i}:00, code {i}", i) for i in range(1, 6)]
    mails += [gmail("old", "Backup job 1 failed", "Job failed at 01:00, code 1", 24 * 10),   # outside the window
              gmail("other", "Backup job 4711 failed", "Job failed at 01:00, code 1", 2, sender="x@y.de")]
    return DedupGraph(mails), st.StateStore(tmp_path / "state.db"), tmp_path / dd.FILE_NAME


def entry(**kw):
    return {**dd.new_entry(), "mailbox": "box@x.de", "folder": "Inbox", "target": "Inbox/Duplicates", "active": True, **kw}


def test_run_moves_all_but_the_newest(env):
    graph, store, path = env
    e = entry(keep=2)
    run = dd.Deduplicator(graph, store, path, ["box@x.de"]).run([e], trigger="manual")
    r = run.results[0]
    assert sorted(i for i, _ in graph.moved) == ["j3", "j4", "j5"] and graph.created == ["Inbox/Duplicates"]
    assert {d for _, d in graph.moved} == {"F-Inbox/Duplicates"}
    assert (r.read, r.groups, r.found, r.moved) == (6, 1, 3, 3) and "3 of 6 mail(s) moved" in r.summary(False)
    assert [h.trigger for h in dd.Deduplicator(None, store, path, []).history()] == ["manual"]


def test_preview_moves_nothing_and_tries_another_similarity(env):
    graph, store, path = env
    d = dd.Deduplicator(graph, store, path, ["box@x.de"])
    run = d.run([entry()], dry_run=True, trigger="preview")
    assert graph.moved == [] and run.results[0].found == 4 and run.results[0].details[0]["size"] == 5
    d.run([entry()], dry_run=True, trigger="preview", similarity_override=100)
    assert [h.trigger for h in d.history()] == ["preview"]       # a tried value is not kept in the history
    assert d.history()[0].results[0].details == []               # group details are not stored
    assert d.last_run(entry()["id"]) is None                     # a preview does not count as a run


def test_pending_mails_are_left_alone_and_errors_reported(env):
    graph, store, path = env
    d = dd.Deduplicator(graph, store, path, ["box@x.de"], pending=lambda mid: mid == "j5")
    r = d.run([entry()]).results[0]
    assert r.skipped == 1 and sorted(i for i, _ in graph.moved) == ["j2", "j3", "j4"]
    bad = d.run([entry(folder="Missing"), entry(mailbox="gone@x.de")])
    assert "not found" in bad.results[0].error and "not configured" in bad.results[1].error


def test_limit_per_run(env):
    graph, store, path = env
    r = dd.Deduplicator(graph, store, path, ["box@x.de"], max_mails=3).run([entry()], dry_run=True).results[0]
    assert r.read == 3 and r.more and "only the newest" in r.summary(True)


def test_schedule_per_entry_interval(env):
    graph, store, path = env
    e1, e2 = entry(interval=15), entry(interval=60, folder="Inbox/X")
    off = entry(active=False, folder="Inbox/Y")
    dd.save(path, {"entries": [e1, e2, off]})
    d = dd.Deduplicator(graph, store, path, ["box@x.de"])
    assert d.due_entries(NOW) == []                              # new entries wait one interval first
    assert d.next_run(off) is None
    assert [e["id"] for e in d.due_entries(NOW + timedelta(minutes=16))] == [e1["id"]]
    d.mark_run(e1["id"], NOW + timedelta(minutes=16))
    assert d.due_entries(NOW + timedelta(minutes=30)) == []     # e1 again at +31, e2 at +60
    assert [e["id"] for e in d.due_entries(NOW + timedelta(minutes=61))] == [e1["id"], e2["id"]]


# ------------------------------------------------------------ Graph batch
class BatchGraph(GraphClient):
    def __init__(self, answers):
        self.mailbox, self.answers, self.calls = "box@x.de", answers, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw.get("json")))
        return {"responses": [{"id": r["id"], **self.answers(r)} for r in kw["json"]["requests"]]}


def test_batch_move(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)

    def answers(r):
        mid = r["url"].split("/messages/")[1].split("/")[0]
        return {"status": 404} if mid == "gone" else {"status": 201}

    g = BatchGraph(answers)
    moved, errors = g.move_messages([f"m{i}" for i in range(21)] + ["gone"], "DEST")
    assert moved == 21 and len(errors) == 1                     # a vanished mail was not moved
    req = g.calls[0][2]["requests"][0]
    assert req["method"] == "POST" and req["url"].endswith("/move") and req["body"] == {"destinationId": "DEST"}
    assert req["headers"]["Content-Type"] == "application/json" and "ImmutableId" in req["headers"]["Prefer"]
    assert len(g.calls) == 2


def test_backup_contains_dedup_file(tmp_path):
    from mailrouter.web.extras import backup_files
    assert dd.FILE_NAME in backup_files(tmp_path / "config.yaml", tmp_path / "rules.json")


# ------------------------------------------------------------------ worker
def test_worker_runs_due_entries_after_a_run_and_on_demand(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    graph = DedupGraph([gmail(f"j{i}", f"Job {i} failed", f"at {i}:00", i) for i in range(1, 4)])
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: graph)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    e = entry()
    dd.save(dd.dedup_path(w.config), {"entries": [e]})
    w.store.set("j3", st.ACTION_OK, mailbox="box@x.de")         # rules not finished -> left alone

    prev = w.dedup_preview(e, similarity=95)
    assert prev.results[0].found == 1 and graph.moved == []
    assert w.run_dedup(trigger="schedule") is None               # new entry: not due yet
    w.deduper.mark_run(e["id"], NOW - timedelta(hours=1))
    w._dedup_if_due()
    assert graph.moved == [("j2", "F-Inbox/Duplicates")] and not w.status.dedup_busy
    w.trigger_dedup(e["id"])
    w.trigger_dedup(e["id"])
    assert w._pending_dedup == [e["id"]]


# ------------------------------------------------------------------- web
@pytest.fixture
def app(tmp_path, monkeypatch):
    from mailrouter.web import create_app
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, b@x.de]\nlogging: {file: null}\n",
        encoding="utf-8")

    class FakeWorker:
        def __init__(self):
            from mailrouter.config import Config
            from mailrouter.worker import WorkerStatus
            self.config = Config.load(tmp_path / "config.yaml")
            self.status = WorkerStatus()
            self.triggered, self.previews = [], []
            self.pusher = None

        def trigger_dedup(self, entry_id):
            self.triggered.append(entry_id)

        def dedup_preview(self, e, similarity=None):
            self.previews.append((e["id"], similarity))
            r = dd.EntryResult(entry_id=e["id"], mailbox=e["mailbox"], folder=e["folder"], target=e["target"],
                               similarity=similarity or e["similarity"], keep=e["keep"], read=5, groups=1, found=2)
            r.details = [{"sender": "alerts@nas.de", "subject": "Job 1 failed", "size": 3,
                          "kept": [{"id": "1", "subject": "Job 1 failed", "received": ago(1), "similarity": 100}],
                          "moved": [{"id": "2", "subject": "Job 2 failed", "received": ago(2), "similarity": 97.5},
                                    {"id": "3", "subject": "Job 3 failed", "received": ago(3), "similarity": 96}]}]
            return dd.DedupRun(started="x", trigger="preview", dry_run=True, results=[r])

    a = create_app(tmp_path / "config.yaml", worker=FakeWorker())
    a.config["TESTING"] = True
    a.config["PATH"] = tmp_path / dd.FILE_NAME
    return a


def login(app, user, pw):
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"username": user, "password": pw, "_csrf": token}).status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def make_user(admin, name, role, mailboxes):
    r = admin.post("/users/new", data={"_csrf": admin.csrf, "username": name, "role": role, "active": "on",
                                       "mailboxes": mailboxes, "password": "password1", "password2": "password1"})
    assert r.status_code == 302


def form(c, **kw):
    return {"_csrf": c.csrf, "mailbox": "a@x.de", "folder": "Inbox", "target": "Inbox/Duplicates",
            "similarity": "90", "keep": "1", "days": "7", "interval": "15", "active": "on", **kw}


def test_web_add_preview_run_toggle_delete(app):
    c = login(app, "admin", "secret")
    path = app.config["PATH"]
    assert "Deduplicate" in c.get("/").get_data(as_text=True)
    assert c.post("/dedup/new", data=form(c)).status_code == 302
    e = dd.load(path)["entries"][0]
    assert (e["mailbox"], e["similarity"], e["no"]) == ("a@x.de", 90, 10)
    assert c.post("/dedup/new", data=form(c)).status_code == 400            # same folder twice
    bad = c.post(f"/dedup/{e['id']}", data=form(c, target="Inbox"))
    assert bad.status_code == 400 and "another folder" in bad.get_data(as_text=True)

    page = c.get("/dedup").get_data(as_text=True)
    assert "→ Inbox/Duplicates" in page and "<strong>90 %</strong>" in page and "next:" in page

    prev = c.get(f"/dedup/{e['id']}/preview?similarity=80").get_data(as_text=True)
    assert "Job 2 failed" in prev and "→ Inbox/Duplicates" in prev and "Use 80 % for this entry" in prev
    c.post(f"/dedup/{e['id']}/similarity", data={"_csrf": c.csrf, "similarity": "80"})
    assert dd.load(path)["entries"][0]["similarity"] == 80

    c.post(f"/dedup/{e['id']}/run", data={"_csrf": c.csrf})
    c.post(f"/dedup/{e['id']}/toggle", data={"_csrf": c.csrf})
    assert dd.load(path)["entries"][0]["active"] is False
    c.post(f"/dedup/{e['id']}/delete", data={"_csrf": c.csrf})
    assert dd.load(path)["entries"] == []


def test_web_rights_poweruser_and_readonly(app):
    admin = login(app, "admin", "secret")
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    make_user(admin, "ro", "readonly", ["a@x.de"])
    admin.post("/dedup/new", data=form(admin, mailbox="b@x.de"))
    b_id = dd.load(app.config["PATH"])["entries"][0]["id"]

    pu = login(app, "pu", "password1")
    assert pu.post("/dedup/new", data=form(pu)).status_code == 302           # own mailbox
    a_id = next(e["id"] for e in dd.load(app.config["PATH"])["entries"] if e["mailbox"] == "a@x.de")
    assert pu.post("/dedup/new", data=form(pu, mailbox="b@x.de", folder="X")).status_code == 400
    page = pu.get("/dedup").get_data(as_text=True)
    assert "a@x.de" in page and "b@x.de" not in page                         # only its mailboxes
    assert pu.get(f"/dedup/{b_id}/preview").status_code == 404
    assert pu.post(f"/dedup/{b_id}/delete", data={"_csrf": pu.csrf}).status_code == 404
    assert pu.post(f"/dedup/{a_id}/run", data={"_csrf": pu.csrf}).status_code == 302

    ro = login(app, "ro", "password1")
    page = ro.get("/dedup").get_data(as_text=True)
    assert "Inbox/Duplicates" in page and "Run now" not in page and "+ Add folder" not in page
    assert ro.get(f"/dedup/{a_id}/preview").status_code == 200
    assert ro.get(f"/dedup/{a_id}").status_code == 403
    assert ro.post(f"/dedup/{a_id}/toggle", data={"_csrf": ro.csrf}).status_code == 403
    assert ro.post("/dedup/new", data=form(ro)).status_code == 403


# ------------------------------------------------------------ 4.6: defaults in the settings
def test_defaults_normalize_and_validate():
    assert dd.normalize_defaults(None) == dd.builtin_defaults()
    d = dd.normalize_defaults({"subfolder": "/Doppelte/", "similarity": "85", "days": "500", "keep": "2"})
    assert d == {"subfolder": "Doppelte", "similarity": 85, "days": dd.DAYS_DEFAULT, "keep": 2}
    e = dd.new_entry(d)
    assert e["target"] == "Inbox/Doppelte" and e["similarity"] == 85 and e["keep"] == 2
    probs = " | ".join(dd.validate_defaults({"subfolder": " ", "similarity": "10", "days": "0", "keep": "x"}))
    for text in ("must not be empty", "similarity", "time window", "keep"):
        assert text in probs


def test_web_defaults_in_settings_and_form(app):
    c = login(app, "admin", "secret")
    page = c.get("/settings").get_data(as_text=True)
    assert 'id="dedup-defaults"' in page and "built-in values" in page
    bad = c.post("/settings/dedup-defaults", data={"_csrf": c.csrf, "subfolder": "", "similarity": "90",
                                                   "days": "7", "keep": "1", "action": "save"}, follow_redirects=True)
    assert "must not be empty" in bad.get_data(as_text=True)
    c.post("/settings/dedup-defaults", data={"_csrf": c.csrf, "subfolder": "Doppelte", "similarity": "80",
                                             "days": "3", "keep": "2", "action": "save"})
    form = c.get("/dedup/new?mailbox=a@x.de").get_data(as_text=True)
    assert 'data-subfolder="Doppelte"' in form and 'value="Inbox/Doppelte"' in form and "MR.dedupForm()" in form
    assert re.search(r'name="similarity"[^>]*value="80"', form) and re.search(r'name="keep"[^>]*value="2"', form)
    assert re.search(r'name="days"[^>]*value="3"', form)
    assert "changed" in c.get("/settings").get_data(as_text=True)
    c.post("/settings/dedup-defaults", data={"_csrf": c.csrf, "action": "reset"})
    assert 'data-subfolder="Duplicates"' in c.get("/dedup/new?mailbox=a@x.de").get_data(as_text=True)


# ------------------------------------------------------------ 4.7: subfolders
class TreeGraph:
    """Inbox with subfolders A, A/B and the target Dup (inside Inbox) with Dup/Old; mails per folder id."""

    def __init__(self):
        self.ids = {"inbox": "I", "inbox/dup": "D", "elsewhere": "E"}
        self.subs = [("A", "A"), ("AB", "A/B"), ("D", "Dup"), ("DO", "Dup/Old")]
        mk = lambda p, n: [gmail(f"{p}{i}", f"Job {i} failed", f"at {i}:00", i) for i in range(1, n + 1)]
        self.mails = {"I": mk("i", 2), "A": mk("a", 3), "AB": mk("b", 1), "D": mk("d", 4), "DO": mk("o", 4),
                      "E": []}
        self.moved, self.created = [], []

    def for_mailbox(self, m):
        return self

    def resolve_folder(self, path, create=False):
        key = path.lower()
        if key not in self.ids:
            if not create:
                raise GraphError(f"folder '{path}' not found")
            self.created.append(path)
            self.ids[key] = "NEW"
        return self.ids[key]

    def list_subfolders(self, fid, max_depth=50):
        return list(self.subs) if fid == "I" else []

    def list_messages_since(self, fid, since):
        return iter(sorted(self.mails[fid], key=lambda m: m["receivedDateTime"], reverse=True))

    def move_messages(self, ids, dest):
        self.moved += [(i, dest) for i in ids]
        return len(ids), []


def test_subfolders_each_on_its_own_and_target_left_out(tmp_path):
    g, store = TreeGraph(), st.StateStore(tmp_path / "s.db")
    d = dd.Deduplicator(g, store, tmp_path / dd.FILE_NAME, ["box@x.de"])
    e = entry(folder="Inbox", target="Inbox/Dup", subfolders=True)
    r = d.run([e]).results[0]
    # Inbox keeps i1, A keeps a1, A/B has one mail only; Dup and Dup/Old (the target) are not checked
    assert sorted(i for i, _ in g.moved) == ["a2", "a3", "i2"] and {t for _, t in g.moved} == {"D"}
    assert r.folders == 3 and r.read == 6 and r.groups == 2 and "in 3 folders" in r.summary(False)
    prev = d.run([e], dry_run=True).results[0]
    assert {grp["folder"] for grp in prev.details} == {"Inbox", "Inbox/A"}

    # without the option only the folder itself
    g2 = TreeGraph()
    r2 = dd.Deduplicator(g2, store, tmp_path / dd.FILE_NAME, ["box@x.de"]).run([entry(target="Inbox/Dup")]).results[0]
    assert r2.folders == 1 and [i for i, _ in g2.moved] == ["i2"]

    # target outside the checked folder / not created yet: all subfolders are checked, the target is created
    g3 = TreeGraph()
    r3 = dd.Deduplicator(g3, store, tmp_path / dd.FILE_NAME, ["box@x.de"]).run(
        [entry(target="Archive/Dups", subfolders=True)]).results[0]
    assert r3.folders == 5 and g3.created == ["Archive/Dups"]


def test_web_subfolders_checkbox(app):
    c = login(app, "admin", "secret")
    c.post("/dedup/new", data=form(c, subfolders="on"))
    e = dd.load(app.config["PATH"])["entries"][0]
    assert e["subfolders"] is True
    assert "+ subfolders" in c.get("/dedup").get_data(as_text=True)
    assert 'name="subfolders" checked' in c.get(f"/dedup/{e['id']}").get_data(as_text=True)
    c.post(f"/dedup/{e['id']}", data=form(c))
    assert dd.load(app.config["PATH"])["entries"][0]["subfolders"] is False


def test_list_subfolders_paths():
    class G(GraphClient):
        def __init__(self):
            self.mailbox = "b@x.de"

        def _paged(self, url, params=None):
            tree = {"R": [{"id": "A", "displayName": "A", "childFolderCount": 1},
                          {"id": "C", "displayName": "C", "childFolderCount": 0}],
                    "A": [{"id": "B", "displayName": "B", "childFolderCount": 0}]}
            return iter(tree[url.split("/mailFolders/")[1].split("/")[0]])

    assert G().list_subfolders("R") == [("A", "A"), ("B", "A/B"), ("C", "C")]


def test_new_entry_starts_inactive(app):
    assert dd.new_entry()["active"] is False and dd.new_entry(dd.builtin_defaults())["active"] is False
    assert dd.normalize_entry({"mailbox": "b@x.de", "folder": "Inbox"})["active"] is True   # old entries stay on
    c = login(app, "admin", "secret")
    page = c.get("/dedup/new?mailbox=a@x.de").get_data(as_text=True)
    assert re.search(r'<input type="checkbox" name="active"\s*>', page)
