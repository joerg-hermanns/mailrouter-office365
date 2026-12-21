"""Web UI: login, CSRF, create/edit/delete rules, import/export, settings, logs, inbox check."""
import io
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter.config import Config  # noqa: E402
from mailrouter.rules import read_entries  # noqa: E402
from mailrouter.web import create_app  # noqa: E402


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n"
        "teams_webhooks: {Sales: 'https://example.invalid/v'}\n", encoding="utf-8")
    (tmp_path / "mailrouter.log").write_text(
        "2026-11-28 10:00:00,000 INFO    mailrouter.processor: Run finished\n"
        "2026-11-28 10:00:01,000 ERROR   mailrouter.processor: Broken\nTraceback line\n", encoding="utf-8")
    a = create_app(tmp_path / "config.yaml")
    a.config["TESTING"] = True
    return a


def csrf_of(client):
    html = client.get("/login").get_data(as_text=True)
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


@pytest.fixture
def client(app):
    c = app.test_client()
    token = csrf_of(c)
    r = c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token})
    assert r.status_code == 302
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def test_requires_login(app):
    c = app.test_client()
    assert c.get("/rules").status_code == 302
    assert c.get("/healthz").status_code == 200


def test_wrong_password_and_csrf(app):
    c = app.test_client()
    token = csrf_of(c)
    r = c.post("/login", data={"username": "admin", "password": "wrong", "_csrf": token})
    assert "Wrong username or password" in r.get_data(as_text=True)
    assert c.post("/login", data={"username": "admin", "password": "secret"}).status_code == 400  # no token


def test_create_edit_toggle_delete_rule(client, tmp_path):
    form = {"_csrf": client.csrf, "name": "Invoices", "priority": "10", "active": "on",
            "senders": "*@supplier.com\n@partner.com", "keywords": "Invoice", "search_in": "subject",
            "keyword_logic": "ANY", "inbox_tab": "other", "actions": ["teams", "send_mail"], "teams_webhook": "Sales",
            "recipients": "a@x.de, b@x.de", "subject": "New: {subject}", "target_folder": "Done",
            "mailbox": "box@x.de"}
    r = client.post("/rules/new", data=form)
    assert r.status_code == 302
    entries = read_entries(tmp_path / "rules.json")
    assert len(entries) == 1
    e = entries[0]
    assert e["senders"] == ["*@supplier.com", "@partner.com"] and e["inbox_tab"] == "other"
    assert e["send_mail_recipients"] == ["a@x.de", "b@x.de"] and e["actions"] == ["teams", "send_mail"]
    # old shared field names (before 3.20) are copied into every chosen action that uses them
    assert e["send_mail_subject"] == e["teams_subject"] == "New: {subject}" and "recipients" not in e

    page = client.get("/rules").get_data(as_text=True)
    assert "Invoices" in page and 'class="pill muted">disabled' not in page
    assert "Other only" not in page and "<th>Note</th>" in page          # 4.16: the list shows the note, not the condition
    # action filter (3.24): one chip per action in use, with its count; rows carry their actions
    chips = page.split('id="action-chips"')[1].split("</div>")[0]
    assert re.findall(r'value="(\w+)"', chips) == ["send_mail", "teams"]
    assert 'data-actions="teams send_mail"' in page and 'id="action-mode"' in page
    # 3.30: row menu, state dot, action icons, test dialog; the form shows one step at a time with action cards
    assert 'class="icon-btn small row-ico danger"' in page and 'class="menu-more row-menu"' not in page and 'class="state-dot' in page and 'class="act-ico' in page
    assert 'id="test-dialog"' in page and 'id="testform"' in page and 'id="filter-chips"' in page
    form_page = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert "data-steps" in form_page and 'data-panel-for="teams"' in form_page and 'id="action-orphans"' in form_page
    assert 'class="regex-test"' in form_page and "<summary>Try it on a sample text" not in form_page
    # 3.31: settings menu on the left, dashboard status line, row menus on the other lists
    assert 'class="side-tabs"' in client.get("/settings").get_data(as_text=True)
    dash = client.get("/").get_data(as_text=True)
    assert 'id="dash-status"' in dash and 'class="grid cards3" id="dash-week"' in dash
    assert "data-rowmenu" in client.get("/users").get_data(as_text=True)

    client.post(f"/rules/{e['id']}", data={**form, "name": "Invoices new"})
    assert read_entries(tmp_path / "rules.json")[0]["name"] == "Invoices new"
    assert list((tmp_path / "backups").glob("rules-*.json"))  # backup created

    client.post(f"/rules/{e['id']}/toggle", data={"_csrf": client.csrf})
    assert read_entries(tmp_path / "rules.json")[0]["active"] is False
    client.post(f"/rules/{e['id']}/duplicate", data={"_csrf": client.csrf})
    assert len(read_entries(tmp_path / "rules.json")) == 2
    client.post(f"/rules/{e['id']}/delete", data={"_csrf": client.csrf})
    assert [x["name"] for x in read_entries(tmp_path / "rules.json")] == ["Invoices new (copy)"]


def test_invalid_rule_is_not_saved_without_force(client, tmp_path):
    form = {"_csrf": client.csrf, "name": "Broken", "priority": "5", "active": "on", "senders": "*",
            "actions": ["send_mail"], "target_folder": "X", "mailbox": "box@x.de"}
    r = client.post("/rules/new", data=form)
    assert r.status_code == 200 and "Recipients" in r.get_data(as_text=True)
    assert not (tmp_path / "rules.json").exists()
    client.post("/rules/new", data={**form, "force": "1"})
    assert len(read_entries(tmp_path / "rules.json")) == 1


def test_rule_test_endpoint(client):
    client.post("/rules/new", data={"_csrf": client.csrf, "name": "R", "priority": "1", "active": "on",
                                     "senders": "@supplier.com", "actions": ["move"], "target_folder": "Z",
                                     "mailbox": "box@x.de"})
    r = client.post("/rules/test", data={"_csrf": client.csrf, "sender": "x@supplier.com", "subject": "Hi"}).get_json()
    assert r["first"]["name"] == "R"
    r = client.post("/rules/test", data={"_csrf": client.csrf, "sender": "x@other.com"}).get_json()
    assert r["first"] is None


def test_json_export_and_import_roundtrip(client, tmp_path):
    # an Excel file from an older version can still be imported once ...
    xlsx = (ROOT / "rules.xlsx").read_bytes()
    r = client.post("/rules/import", data={"_csrf": client.csrf, "mode": "replace",
                                           "file": (io.BytesIO(xlsx), "rules.xlsx")},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    entries = read_entries(tmp_path / "rules.json")
    assert len(entries) == 5 and sum(e["active"] for e in entries) == 4
    assert client.get("/rules/export.xlsx").status_code == 404          # ... but export is JSON only
    out = client.get("/rules/export.json")
    assert out.status_code == 200 and out.mimetype == "application/json"
    assert "attachment" in out.headers["Content-Disposition"] and ".json" in out.headers["Content-Disposition"]
    data = json.loads(out.data)
    assert data["version"] == 2 and len(data["rules"]) == 5
    # re-import the JSON export: same rules again
    r = client.post("/rules/import", data={"_csrf": client.csrf, "mode": "replace",
                                           "file": (io.BytesIO(out.data), "export.json")},
                    content_type="multipart/form-data")
    assert r.status_code == 302
    again = read_entries(tmp_path / "rules.json")
    assert [e["name"] for e in again] == [e["name"] for e in entries]
    bad = client.post("/rules/import", data={"_csrf": client.csrf, "mode": "append",
                                             "file": (io.BytesIO(b"{not json"), "x.json")},
                      content_type="multipart/form-data", follow_redirects=True)
    assert "could not be read" in bad.get_data(as_text=True)
    assert len(read_entries(tmp_path / "rules.json")) == 5
    wrong = client.post("/rules/import", data={"_csrf": client.csrf, "mode": "append",
                                               "file": (io.BytesIO(b"x"), "rules.txt")},
                        content_type="multipart/form-data", follow_redirects=True)
    assert "JSON file exported from MailRouter" in wrong.get_data(as_text=True)


def test_rules_grouped_by_mailbox_with_filter_and_export_per_mailbox(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailboxes: [a@x.de, b@x.de, c@x.de]\n", encoding="utf-8")
    from mailrouter.rules import new_entry, save_entries
    save_entries(tmp_path / "rules.json", [
        {**new_entry(), "name": "Invoices A", "mailbox": "a@x.de", "actions": ["move"], "target_folder": "Z",
         "senders": ["*@supplier.com"], "priority": 1},
        {**new_entry(), "name": "Tickets B", "mailbox": "b@x.de", "actions": ["move"], "target_folder": "Z",
         "priority": 2},
        {**new_entry(), "name": "Old box rule", "mailbox": "gone@x.de", "actions": ["move"], "target_folder": "Z",
         "priority": 3}])
    c = create_app(tmp_path / "config.yaml").test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    html = c.get("/rules").get_data(as_text=True)
    # one section per mailbox, in the configured order, also for c@x.de without rules; the orphan last
    order = [html.index(f'class="card flush rule-group" data-mailbox="{m}"')
             for m in ("a@x.de", "b@x.de", "c@x.de", "gone@x.de")]
    assert order == sorted(order)
    assert "No rules for this mailbox yet" in html and "not configured – rules are skipped" in html
    assert html.split('id="mbx-chips"')[1].split('</div>')[0].count('type="checkbox" value=') == 4 and 'id="rule-search"' in html
    assert 'data-search="invoices a *@supplier.com move z' in html
    assert re.search(r'href="/rules/new\?mailbox=b(@|%40)x\.de"', html)
    # "+ Rule for this mailbox" preselects it
    form = c.get("/rules/new?mailbox=b@x.de").get_data(as_text=True)
    assert '<option value="b@x.de" selected>' in form
    # export only selected mailboxes
    data = json.loads(c.get("/rules/export.json?mailbox=a@x.de").data)
    assert [e["name"] for e in data["rules"]] == ["Invoices A"]
    assert len(json.loads(c.get("/rules/export.json").data)["rules"]) == 3


def test_settings_are_saved_as_overrides(client, tmp_path):
    r = client.post("/settings", data={
        "_csrf": client.csrf, "source": "Inbox", "error": "Errors", "unmatched": "",
        "poll_interval_seconds": "120", "max_messages_per_run": "50", "log_level": "DEBUG",
        "teams_name": ["IT", ""], "teams_url": ["https://example.invalid/it", ""], "create_missing": "on",
        "mbx_address": ["box@x.de", "support@x.de", ""], "mbx_source": ["", "Inbox/Support", ""],
        "mbx_error": ["", "", ""], "mbx_unmatched": ["", "", ""], "mbx_active": ["0"],
        "catch_up": "days", "catch_up_days": "14"})
    assert r.status_code == 302
    cfg = Config.load(tmp_path / "config.yaml")
    assert cfg.poll_interval_seconds == 120 and cfg.error_folder == "Errors"
    assert cfg.catch_up == "days" and cfg.catch_up_days == 14
    assert cfg.teams_webhooks == {"IT": "https://example.invalid/it"}  # replaced, not merged
    assert [(m.address, m.active) for m in cfg.mailboxes] == [("box@x.de", True), ("support@x.de", False)]
    assert cfg.source_for(cfg.mailboxes[1]) == "Inbox/Support"
    dup = client.post("/settings", data={"_csrf": client.csrf, "source": "P", "error": "F",
                                         "poll_interval_seconds": "60", "max_messages_per_run": "10",
                                         "mbx_address": ["a@x.de", "A@x.de"], "mbx_source": ["", ""],
                                         "mbx_error": ["", ""], "mbx_unmatched": ["", ""]}, follow_redirects=True)
    assert "listed twice" in dup.get_data(as_text=True)
    bad = client.post("/settings", data={"_csrf": client.csrf, "source": "", "error": "x",
                                         "poll_interval_seconds": "5", "max_messages_per_run": "1"},
                      follow_redirects=True)
    assert "at least 30" in bad.get_data(as_text=True)


def test_logs_api(client):
    r = client.get("/api/logs?level=ERROR").get_json()
    assert len(r["entries"]) == 1
    assert r["entries"][0]["message"] == "Broken\nTraceback line"
    assert len(client.get("/api/logs?level=INFO").get_json()["entries"]) == 2


def test_pages_render(client):
    for url in ("/", "/rules", "/rules/new", "/messages", "/inbox", "/logs", "/settings"):
        assert client.get(url).status_code == 200, url


def test_delete_rule_via_form(client, tmp_path):
    r = client.post("/rules/new", data={"_csrf": client.csrf, "name": "Status gone", "priority": "1", "active": "on",
                                         "senders": "noreply@monitor.com", "keywords": "Status: OK",
                                         "actions": ["delete"], "delete_mode": "permanent",
                                         "mailbox": "box@x.de", "target_folder": ""})
    assert r.status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["actions"] == ["delete"] and e["delete_mode"] == "permanent" and e["mailbox"] == "box@x.de"
    page = client.get("/rules").get_data(as_text=True)
    assert "delete permanently" in page
    t = client.post("/rules/test", data={"_csrf": client.csrf, "sender": "noreply@monitor.com",
                                         "subject": "Status: OK", "mailbox": "other@x.de"}).get_json()
    assert t["first"] is None   # the rule only applies to box@x.de


def test_inbox_check_page(tmp_path, monkeypatch):
    """The inbox check lists Focused and Other mails with their state."""
    import mailrouter.worker as worker_mod
    from test_mailrouter import FakeGraph, mail
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    focused, other = mail(id_="f1", tab="focused", subject="Hello"), mail(id_="o1", tab="other", subject="Newsletter")
    other["receivedDateTime"] = "2020-01-01T00:00:00Z"
    fake = FakeGraph([focused, other])
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: fake)
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n"
                                          "process_since: 2026-01-01T00:00:00Z\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    a = create_app(tmp_path / "config.yaml", worker=w)
    c = a.test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    html = c.get("/inbox").get_data(as_text=True)
    assert "Newsletter" in html and "Hello" in html
    assert "Other" in html and "Focused" in html
    assert "Ignored – received before start date" in html and "Not processed yet" in html
    assert 'id="inbox-table" data-rowmenu' in html and 'data-table-search="#inbox-table"' in html


# ------------------------------------------------- mailbox is required per rule (v2.1)
def test_rule_without_mailbox_is_rejected(client, tmp_path):
    form = {"_csrf": client.csrf, "name": "R", "priority": "1", "active": "on", "senders": "*",
            "actions": ["move"], "target_folder": "Z"}
    r = client.post("/rules/new", data=form)
    assert r.status_code == 200 and "no mailbox selected" in r.get_data(as_text=True)
    assert not (tmp_path / "rules.json").exists()
    assert client.post("/rules/new", data={**form, "mailbox": "box@x.de"}).status_code == 302


def test_single_mailbox_is_preselected_for_new_rules(client):
    html = client.get("/rules/new").get_data(as_text=True)
    assert '<option value="box@x.de" selected>' in html


def test_import_assigns_mailbox_to_rules_without_one(client, tmp_path):
    csv = ("Active;Priority;Rule name;Senders;Actions;Target folder\n"
           "yes;1;Imported;*;move;Z\n").encode()
    client.post("/rules/import", data={"_csrf": client.csrf, "mode": "replace", "assign_mailbox": "box@x.de",
                                       "file": (io.BytesIO(csv), "r.csv")}, content_type="multipart/form-data")
    assert read_entries(tmp_path / "rules.json")[0]["mailbox"] == "box@x.de"
    client.post("/rules/import", data={"_csrf": client.csrf, "mode": "replace", "assign_mailbox": "",
                                       "file": (io.BytesIO(csv), "r.csv")}, content_type="multipart/form-data")
    assert read_entries(tmp_path / "rules.json")[0]["mailbox"] == ""
    assert "no mailbox selected" in client.get("/rules").get_data(as_text=True)


def test_removing_a_mailbox_warns_about_orphaned_rules(client, tmp_path):
    client.post("/rules/new", data={"_csrf": client.csrf, "name": "Box rule", "priority": "1", "active": "on",
                                     "senders": "*", "actions": ["move"], "target_folder": "Z",
                                     "mailbox": "box@x.de"})
    r = client.post("/settings", data={"_csrf": client.csrf, "source": "Inbox", "error": "Errors",
                                       "poll_interval_seconds": "300", "max_messages_per_run": "200",
                                       "mbx_address": ["new@x.de"], "mbx_source": [""], "mbx_error": [""],
                                       "mbx_unmatched": [""], "mbx_active": ["0"]}, follow_redirects=True)
    assert "no longer configured" in r.get_data(as_text=True) and "Box rule" in r.get_data(as_text=True)


# ------------------------------------------------------------------ retention (v2.2)
def test_retention_setting_and_cleanup_button(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    from mailrouter import state as st
    from test_mailrouter import FakeGraph
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: FakeGraph([]))
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n"
                                          "logging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    w.store.set("old", st.DONE, mailbox="box@x.de")
    w.store.conn.execute("UPDATE messages SET updated_at = '2025-01-01T00:00:00+00:00'")
    w.store.conn.commit()
    a = create_app(tmp_path / "config.yaml", worker=w)
    c = a.test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        token = s["csrf"]
    html = c.get("/settings").get_data(as_text=True)
    assert 'name="retention_days"' in html and 'value="365"' in html and "Database size" in html

    form = {"_csrf": token, "source": "Inbox", "error": "Errors", "poll_interval_seconds": "300",
            "max_messages_per_run": "200", "mbx_address": ["box@x.de"], "mbx_source": [""], "mbx_error": [""],
            "mbx_unmatched": [""], "mbx_active": ["0"]}
    bad = c.post("/settings", data={**form, "retention_days": "2"}, follow_redirects=True).get_data(as_text=True)
    assert "7–3650 days" in bad
    r = c.post("/settings", data={**form, "retention_days": "90"}, follow_redirects=True).get_data(as_text=True)
    assert "shortened to 90 days – 1 older entries removed" in r
    assert Config.load(tmp_path / "config.yaml").retention_days == 90
    assert w.store.get("old") is None
    r = c.post("/settings/cleanup", data={"_csrf": token}, follow_redirects=True).get_data(as_text=True)
    assert "History cleaned up: 0 entries" in r


# ---------------------------------------------- one mailbox per rule + its folders (v2.3)
def test_folder_list_is_per_mailbox(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")

    class Box:
        def __init__(self, folders):
            self.folders = folders

        def list_folder_paths(self, max_depth=50):
            self.depth = max_depth
            return list(self.folders)

    class Graph:
        boxes = {"a@x.de": Box(["Inbox", "Inbox/Invoices"]), "b@x.de": Box(["Inbox", "Inbox/Support/Done"])}

        def for_mailbox(self, m):
            return self.boxes[m.lower()]

    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: Graph())
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailboxes: [a@x.de, b@x.de]\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    a = create_app(tmp_path / "config.yaml", worker=w)
    c = a.test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    assert c.get("/api/folders?mailbox=a@x.de").get_json()["folders"] == ["Inbox", "Inbox/Invoices"]
    assert c.get("/api/folders?mailbox=B@x.de").get_json()["folders"] == ["Inbox", "Inbox/Support/Done"]
    assert c.get("/api/folders?mailbox=evil@x.de").status_code == 404

    html = c.get("/rules/new").get_data(as_text=True)
    assert 'name="mailbox" id="mailbox-select" required' in html
    assert '<option value="">– choose a mailbox –</option>' in html          # two mailboxes -> no preselection
    assert html.count('class="folder-picker"') == 2 and 'name="mailboxes"' not in html


def test_reload_folders_and_depth_setting(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")

    class Box:
        def __init__(self):
            self.folders, self.calls, self.cleared, self.depth = ["Inbox"], 0, 0, None

        def list_folder_paths(self, max_depth=50):
            self.calls += 1
            self.depth = max_depth
            return list(self.folders)

        def clear_folder_cache(self):
            self.cleared += 1

    box = Box()

    class Graph:
        def for_mailbox(self, m):
            return box

    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: Graph())
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailbox: a@x.de\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    a = create_app(tmp_path / "config.yaml", worker=w)
    c = a.test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        token = s["csrf"]

    assert c.get("/api/folders?mailbox=a@x.de").get_json()["folders"] == ["Inbox"]
    assert box.depth == 10                                      # default depth
    box.folders.append("Inbox/New folder in Outlook")
    assert c.get("/api/folders?mailbox=a@x.de").get_json()["folders"] == ["Inbox"]          # cached
    r = c.get("/api/folders?mailbox=a@x.de&refresh=1").get_json()                           # ↻ in the rule form
    assert r["folders"] == ["Inbox", "Inbox/New folder in Outlook"] and box.cleared >= 1

    box.folders.append("Inbox/Another one")
    html = c.post("/folders/refresh", data={"_csrf": token}, follow_redirects=True).get_data(as_text=True)
    assert "a@x.de: 3 folders read." in html                    # button on the rules page / dashboard
    assert "↻ Reload folders" in c.get("/").get_data(as_text=True)

    form = {"_csrf": token, "source": "Inbox", "error": "Errors", "poll_interval_seconds": "300",
            "max_messages_per_run": "200", "mbx_address": ["a@x.de"], "mbx_source": [""], "mbx_error": [""],
            "mbx_unmatched": [""], "mbx_active": ["0"]}
    bad = c.post("/settings", data={**form, "folder_list_depth": "0"}, follow_redirects=True).get_data(as_text=True)
    assert "Folder list depth: 1–50" in bad
    c.post("/settings", data={**form, "folder_list_depth": "25"})
    assert Config.load(tmp_path / "config.yaml").folder_list_depth == 25
    c.get("/api/folders?mailbox=a@x.de")                         # cache was dropped -> read with new depth
    assert box.depth == 25


def test_sender_details_endpoint(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    x500 = "/O=EXCHANGELABS/OU=EXCHANGE ADMINISTRATIVE GROUP/CN=RECIPIENTS/CN=ADELE"

    class Box:
        def get_sender_details(self, mid):
            return {"id": mid, "subject": "Hi", "from": {"emailAddress": {"name": "Adele", "address": x500}},
                    "sender": {"emailAddress": {"name": "Adele", "address": x500}}, "replyTo": [],
                    "internetMessageHeaders": [{"name": "From", "value": "Adele <adele@x.de>"},
                                               {"name": "Subject", "value": "Hi"}]}

    class Graph:
        def for_mailbox(self, m):
            return Box()

    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: Graph())
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailbox: a@x.de\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    c = create_app(tmp_path / "config.yaml", worker=w).test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    r = c.get("/api/message-sender?mailbox=a@x.de&id=m1").get_json()
    assert r["graph_from"]["address"] == x500
    assert r["result"] == {"address": "adele@x.de", "name": "Adele", "source": "header From"}
    assert [h["name"] for h in r["headers"]] == ["From"]          # only sender-related headers
    assert c.get("/api/message-sender?mailbox=evil@x.de&id=m1").status_code == 404


def test_reprocess_inbox_button(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    from test_mailrouter import FakeGraph
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: FakeGraph([]))
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailboxes: [a@x.de, b@x.de]\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    triggered = []
    w.trigger = lambda dry_run=False, full_scan=None: triggered.append((dry_run, full_scan))
    c = create_app(tmp_path / "config.yaml", worker=w).test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        token = s["csrf"]
    html = c.get("/").get_data(as_text=True)
    assert "Reprocess inbox" in html and 'name="reprocess_inbox_on_start"' not in c.get("/settings").get_data(as_text=True)

    r = c.post("/full-scan/start", data={"_csrf": token, "mailbox": "b@x.de", "dry_run": "1"},
               follow_redirects=True).get_data(as_text=True)
    assert "Dry run of a full scan started for b@x.de" in r and triggered[-1] == (True, ["b@x.de"])
    assert not w.processor.full_scan_pending("b@x.de")

    r = c.post("/full-scan/start", data={"_csrf": token, "mailbox": "", "dry_run": "0"},
               follow_redirects=True).get_data(as_text=True)
    assert "Full scan started for a@x.de, b@x.de" in r
    assert w.processor.full_scan_pending("a@x.de") and w.processor.full_scan_pending("b@x.de")
    assert "Stop full scan" in r
    c.post("/full-scan/cancel", data={"_csrf": token})
    assert not w.processor.full_scan_pending("a@x.de")


def test_reprocess_inbox_from_rules_page(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    from test_mailrouter import FakeGraph
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: FakeGraph([]))
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailboxes: [a@x.de, b@x.de]\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    app = create_app(tmp_path / "config.yaml", worker=w)
    c = app.test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        token = s["csrf"]
    html = c.get("/rules").get_data(as_text=True)
    assert "⟳ Reprocess inbox …" in html and 'id="reprocess-dialog"' in html
    assert '<option value="b@x.de">b@x.de</option>' in html and 'name="next" value="/rules"' in html
    r = c.post("/full-scan/start", data={"_csrf": token, "mailbox": "a@x.de", "dry_run": "0", "next": "/rules"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/rules")       # back to the rules page
    html = c.get("/rules").get_data(as_text=True)
    assert "Full scan in progress" in html and "a@x.de" in html and "Stop full scan" in html
    r = c.post("/full-scan/cancel", data={"_csrf": token, "next": "/rules"})
    assert r.headers["Location"].endswith("/rules") and not w.processor.full_scan_pending("a@x.de")
    r = c.post("/full-scan/cancel", data={"_csrf": token, "next": "//evil.example"})
    assert r.headers["Location"].endswith("/")                                      # no open redirect
    # power users do not get the button (it runs for whole mailboxes and is admin-only)
    from mailrouter.users import UserStore
    UserStore(tmp_path / "users.json").upsert("pu", "poweruser", ["a@x.de"], True, password="password1")
    p = app.test_client()
    p.post("/login", data={"username": "pu", "password": "password1", "_csrf": csrf_of(p)})
    assert "Reprocess inbox" not in p.get("/rules").get_data(as_text=True)


def test_catch_up_setting_in_ui(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    from test_mailrouter import FakeGraph
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: FakeGraph([]))
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          "mailbox: a@x.de\ncatch_up: none\nlogging: {file: null}\n")
    w = worker_mod.Worker(tmp_path / "config.yaml")
    w.processor.apply_restart_policy()
    assert w.store.get_meta("restart_floor")
    c = create_app(tmp_path / "config.yaml", worker=w).test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        token = s["csrf"]
    html = c.get("/settings").get_data(as_text=True)
    assert 'name="catch_up" value="none" checked' in html
    form = {"_csrf": token, "source": "Inbox", "error": "Errors", "poll_interval_seconds": "300",
            "max_messages_per_run": "200", "mbx_address": ["a@x.de"], "mbx_source": [""], "mbx_error": [""],
            "mbx_unmatched": [""], "mbx_active": ["0"]}
    assert "Catch-up days" in c.post("/settings", data={**form, "catch_up": "days", "catch_up_days": "0"},
                                     follow_redirects=True).get_data(as_text=True)
    c.post("/settings", data={**form, "catch_up": "all", "catch_up_days": "7"})
    assert Config.load(tmp_path / "config.yaml").catch_up == "all"
    assert not w.store.get_meta("restart_floor")                 # 'catch up everything' applies right away


# ------------------------------------------------------------------ 3.2: groups = mailboxes with a number
def _two_box_app(tmp_path, monkeypatch, mailboxes_yaml):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                                          + mailboxes_yaml, encoding="utf-8")
    c = create_app(tmp_path / "config.yaml").test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    with c.session_transaction() as s:
        c.csrf = s["csrf"]
    return c


def test_mailbox_number_orders_the_groups(tmp_path, monkeypatch):
    c = _two_box_app(tmp_path, monkeypatch, "mailboxes:\n  - {address: a@x.de, number: 2}\n  - {address: b@x.de, number: 1}\n")
    cfg = Config.load(tmp_path / "config.yaml")
    assert [(m.address, m.no) for m in cfg.mailboxes] == [("b@x.de", 1), ("a@x.de", 2)]
    html = c.get("/rules").get_data(as_text=True)
    assert html.index('data-mailbox="b@x.de"') < html.index('data-mailbox="a@x.de"')
    assert 'class="group-no"' in html
    # settings: the rows are saved in the order of their number; an empty number goes last
    r = c.post("/settings", data={"_csrf": c.csrf, "source": "Inbox", "error": "Errors",
                                  "poll_interval_seconds": "60", "max_messages_per_run": "50",
                                  "mbx_no": ["5", "3", ""], "mbx_address": ["a@x.de", "b@x.de", "c@x.de"],
                                  "mbx_source": ["", "", ""], "mbx_error": ["", "", ""],
                                  "mbx_unmatched": ["", "", ""], "mbx_active": ["0", "1", "2"]})
    assert r.status_code == 302
    cfg = Config.load(tmp_path / "config.yaml")
    assert [(m.address, m.no) for m in cfg.mailboxes] == [("b@x.de", 3), ("a@x.de", 5), ("c@x.de", 6)]


def test_mailboxes_without_number_keep_their_order(tmp_path, monkeypatch):
    _two_box_app(tmp_path, monkeypatch, "mailboxes: [z@x.de, a@x.de]\n")
    cfg = Config.load(tmp_path / "config.yaml")
    assert [(m.address, m.no) for m in cfg.mailboxes] == [("z@x.de", 1), ("a@x.de", 2)]


def test_rule_numbers_count_per_mailbox(tmp_path, monkeypatch):
    from mailrouter.rules import new_entry
    # a rules file of 3.1 (version 2): numbers across all mailboxes
    rules = [{**new_entry(), "name": n, "mailbox": m, "priority": p, "actions": ["move"], "target_folder": "Z"}
             for n, m, p in (("A2", "a@x.de", 50), ("B1", "b@x.de", 10), ("A1", "a@x.de", 20),
                             ("B2", "b@x.de", 60), ("A3", "a@x.de", 50))]
    (tmp_path / "rules.json").write_text(json.dumps({"version": 2, "rules": rules}), encoding="utf-8")
    c = _two_box_app(tmp_path, monkeypatch, "mailboxes: [a@x.de, b@x.de]\n")
    got = {e["name"]: e["priority"] for e in read_entries(tmp_path / "rules.json")}
    # order inside each mailbox unchanged (equal numbers: position), numbered 10, 20, 30 per mailbox
    assert got == {"A1": 10, "A2": 20, "A3": 30, "B1": 10, "B2": 20}
    assert '"version": 4' in (tmp_path / "rules.json").read_text(encoding="utf-8")
    from mailrouter import rule_history as rh
    hist = rh.load(rh.history_path(tmp_path / "rules.json"), None, limit=50)
    assert any("numbered per mailbox" in json.dumps(h) for h in hist)
    # a new rule gets the next number of its mailbox; the form knows the numbers of all mailboxes
    form = c.get("/rules/new?mailbox=b@x.de").get_data(as_text=True)
    assert 'name="priority" type="number" value="30"' in form
    assert "data-next=" in form and "&#34;a@x.de&#34;: 40" in form


# ------------------------------------------------------------------ 3.3: start + step per mailbox, renumber
def test_start_and_step_per_mailbox_and_renumber_rules(tmp_path, monkeypatch):
    from mailrouter.rules import new_entry, save_entries
    save_entries(tmp_path / "rules.json", [
        {**new_entry(), "name": n, "mailbox": m, "priority": p, "actions": ["move"], "target_folder": "Z"}
        for n, m, p in (("A1", "a@x.de", 7), ("A2", "a@x.de", 8), ("B1", "b@x.de", 3))])
    c = _two_box_app(tmp_path, monkeypatch,
                     "mailboxes:\n  - {address: a@x.de, number_start: 100, number_step: 5}\n  - b@x.de\n")
    cfg = Config.load(tmp_path / "config.yaml")
    assert [(m.num_start, m.num_step) for m in cfg.mailboxes] == [(100, 5), (10, 10)]
    # a new rule: highest number + step of its mailbox
    form = c.get("/rules/new?mailbox=a@x.de").get_data(as_text=True)
    assert 'name="priority" type="number" value="13"' in form
    html = c.get("/rules").get_data(as_text=True)
    assert html.count("⇅ Renumber") == 2 and "as 100, 105, 110 …" in html
    r = c.post("/rules/renumber", data={"_csrf": c.csrf, "mailbox": "a@x.de"}, follow_redirects=True)
    assert "renumbered: 100, 105, 110" in r.get_data(as_text=True)
    got = {e["name"]: e["priority"] for e in read_entries(tmp_path / "rules.json")}
    assert got == {"A1": 100, "A2": 105, "B1": 3}               # only this mailbox
    assert c.post("/rules/renumber", data={"_csrf": c.csrf, "mailbox": "gone@x.de"}).status_code == 404
    # settings: start + step are saved per mailbox, invalid values are refused
    data = {"_csrf": c.csrf, "source": "Inbox", "error": "Errors", "poll_interval_seconds": "60",
            "max_messages_per_run": "50", "mbx_no": ["1", "2"], "mbx_address": ["a@x.de", "b@x.de"],
            "mbx_source": ["", ""], "mbx_error": ["", ""], "mbx_unmatched": ["", ""], "mbx_active": ["0", "1"],
            "mbx_start": ["1", ""], "mbx_step": ["1", "100"]}
    assert c.post("/settings", data=data).status_code == 302
    cfg = Config.load(tmp_path / "config.yaml")
    assert [(m.num_start, m.num_step) for m in cfg.mailboxes] == [(1, 1), (10, 100)]
    bad = c.post("/settings", data={**data, "mbx_step": ["0", "10"]}, follow_redirects=True)
    assert "the step must be between 1 and 1000" in bad.get_data(as_text=True)


def test_rule_form_limits(client, tmp_path):
    form = {"_csrf": client.csrf, "name": "Lim", "priority": "10", "active": "on", "senders": "*",
            "actions": ["forward"], "recipients": "a@b.de", "target_folder": "Done", "mailbox": "box@x.de",
            "limit_forward_on": "on", "limit_forward_max": "4", "limit_forward_minutes": "30",
            "limit_teams_max": "10", "limit_teams_minutes": "60"}
    assert client.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["limits"] == {"forward": {"enabled": True, "max": 4, "minutes": 30}}
    page = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'name="limit_forward_on" checked' in page and 'name="limit_forward_max"' in page and 'value="4"' in page
    r = client.post("/rules/new", data={**form, "limit_forward_max": "0"})
    assert r.status_code == 200 and "maximum must be" in r.get_data(as_text=True)


def test_texts_per_action(client, tmp_path):
    form = {"_csrf": client.csrf, "name": "Per action", "priority": "10", "active": "on", "senders": "*",
            "actions": ["forward", "teams"], "teams_webhook": "Sales", "forward_recipients": "a@x.de",
            "forward_message": "Hello\\nsee below", "teams_subject": "Alert {regex-pid}",
            "teams_message": "**{subject}**", "target_folder": "Done", "mailbox": "box@x.de"}
    assert client.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["forward_message"] == "Hello\\nsee below" and e["teams_message"] == "**{subject}**"
    assert e["teams_subject"] == "Alert {regex-pid}" and e["send_mail_message"] == ""
    page = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'name="forward_message"' in page and 'name="teams_message"' in page and 'name="message"' not in page


def test_long_multiline_search_regex(client, tmp_path):
    long = "(?P<a>x)" + "(?:y|z)?" * 400                       # > 1000 characters
    assert 1000 < len(long) < 4096
    form = {"_csrf": client.csrf, "name": "Long", "priority": "10", "active": "on", "senders": "*",
            "actions": ["teams"], "teams_webhook": "Sales", "message": "{regex-a}", "target_folder": "Done",
            "mailbox": "box@x.de", "search_regex": long[:500] + "\r\n" + long[500:]}
    assert client.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["search_regex"] == long                          # line break removed, nothing cut
    page = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert '<textarea name="search_regex"' in page and 'maxlength="4096"' in page
    r = client.post("/rules/new", data={**form, "search_regex": "x" * 4097})
    assert r.status_code == 200 and "search regex too long (4097 characters" in r.get_data(as_text=True)
    t = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": long[:900] + "\n" + long[900:],
                                               "text": "x"}).get_json()
    assert t["error"] is None and t["named"] == [["a", "x"]]


def test_regex_sample_from_mail_file(client):
    import io
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "a@b.de", "c@d.de", "Ticket #77"
    m.set_content("see Ticket #12")
    m.add_attachment(b"\0" * (6 * 1024 * 1024), maintype="application", subtype="octet-stream", filename="big.bin")
    data = m.as_bytes()                                       # larger than the general 5 MB limit
    r = client.post("/rules/regex-file", data={"file": (io.BytesIO(data), "mail.eml")},
                    headers={"X-CSRF-Token": client.csrf}, content_type="multipart/form-data").get_json()
    assert r["error"] is None and r["subject"] == "Ticket #77" and r["text"] == "see Ticket #12"
    assert r["format"] == "eml" and r["name"] == "mail.eml"
    r = client.post("/rules/regex-file", data={"file": (io.BytesIO(b""), "x.eml")},
                    headers={"X-CSRF-Token": client.csrf}, content_type="multipart/form-data").get_json()
    assert r["error"] == "The file is empty."
    r = client.post("/rules/regex-file", data={"file": (io.BytesIO(b"x"), "x.txt")},
                    content_type="multipart/form-data")
    assert r.status_code == 400                               # no CSRF token
    page = client.get("/rules/new").get_data(as_text=True)
    assert 'id="regex-drop"' in page and "Drag a mail file here" in page


def test_search_regex_in_rule_form_and_test(client, tmp_path):
    form = {"_csrf": client.csrf, "name": "Tickets", "priority": "10", "active": "on", "senders": "*",
            "actions": ["teams"], "teams_webhook": "Sales", "message": "Ticket {regex-t}",
            "search_regex": r"Ticket #(?P<t>\d+)", "target_folder": "Done", "mailbox": "box@x.de"}
    assert client.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["search_regex"] == r"Ticket #(?P<t>\d+)"
    page = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'name="search_regex"' in page and "searchregex" not in page
    r = client.post("/rules/new", data={**form, "search_regex": "(broken"})
    assert r.status_code == 200 and "invalid search regex" in r.get_data(as_text=True)
    t = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": r"#(\d+)",
                                               "text": "Ticket #12 and #34"}).get_json()
    assert t == {"error": None, "matched": True, "named": [], "warning": None}
    t = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": r"#(?P<ticket>\d+)( (?P<x>z))?",
                                               "text": "Ticket #12 and #34"}).get_json()
    assert t["named"] == [["ticket", "12"], ["x", ""]] and t["matched"]
    for where, value in (("subject", "1"), ("subject+body", "1"), ("body", "12")):
        t = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": r"#(?P<n>\d+)", "where": where,
                                                   "subject": "Re: #1", "text": "Ticket #12 and #34"}).get_json()
        assert t["named"] == [["n", value]], where
    t = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": "nothing", "text": "x"}).get_json()
    assert t["matched"] is False
    form2 = {**form, "search_regex_in": "subject+body"}
    assert client.post(f"/rules/{e['id']}", data=form2).status_code == 302
    assert read_entries(tmp_path / "rules.json")[0]["search_regex_in"] == "subject+body"
    assert 'value="subject+body" selected' in client.get(f"/rules/{e['id']}").get_data(as_text=True)
    t = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": "(", "text": "x"}).get_json()
    assert t["error"].startswith("Invalid regular expression")


def test_dashboard_statistics(client, app, tmp_path, caplog):
    """3.21: top / problem / idle rules, mails without a rule (+ Rule), mailboxes, actions, week, heat map."""
    import time as _time
    from datetime import datetime, timedelta, timezone
    from mailrouter import state as st
    r = client.post("/rules/new", data={"_csrf": client.csrf, "name": "Invoices", "mailbox": "box@x.de",
                                        "senders": "billing@x.de", "actions": ["send_mail"],
                                        "send_mail_recipients": "a@x.de", "target_folder": "Inbox/Done",
                                        "active": "on", "priority": "10", "force": "1"})
    assert r.status_code == 302
    client.post("/rules/new", data={"_csrf": client.csrf, "name": "Old stuff", "mailbox": "box@x.de",
                                    "senders": "old@x.de", "actions": ["move"], "target_folder": "Inbox/Old",
                                    "active": "on", "priority": "20", "force": "1"})
    rid = {e["name"]: e["id"] for e in read_entries(tmp_path / "rules.json")}
    s = st.StateStore(tmp_path / "mailrouter_state.sqlite")
    for i in range(5):
        s.record_hit(rid["Invoices"], failed=(i == 0))
    s.record_hit(rid["Old stuff"], when=datetime.now(timezone.utc) - timedelta(days=45))
    s.record_action(rid["Invoices"], "send_mail")
    s.set("m1", st.NO_MATCH, mailbox="box@x.de", sender="Spam@Example.com", sender_name="Spammer", subject="Buy now")
    s.set("m2", st.NO_MATCH, mailbox="box@x.de", sender="spam@example.com", subject="Buy again")
    s.set("m3", st.DONE, mailbox="box@x.de", sender="billing@x.de", rule="Invoices")
    s.set("m4", st.FAILED_MOVED, mailbox="box@x.de", sender="billing@x.de", rule="Invoices", error="boom")
    assert s.action_counts(_time.time() - 60) == {"send_mail": 1}
    assert s.no_match_senders("2000-01-01")[0] | {"last": None} == {
        "sender": "spam@example.com", "mailbox": "box@x.de", "count": 2, "last": None, "sender_name": "Spammer",
        "subject": "Buy again"}

    html = client.get("/").get_data(as_text=True)
    assert "statistics could not be read" not in caplog.text
    for widget in ("dash-week", "dash-results", "dash-top", "dash-problems", "dash-nomatch", "dash-idle",
                   "dash-mailboxes", "dash-actions", "dash-heat"):
        assert f'id="{widget}"' in html, widget
    top = html.split('id="dash-top"')[1].split("</section>")[0]
    assert "Invoices" in top and "(1 ✗)" in top
    assert "20 %" in html.split('id="dash-problems"')[1].split("</section>")[0]
    idle = html.split('id="dash-idle"')[1].split("</section>")[0]
    assert "Old stuff" in idle and "last hit 45 days ago" in idle and "Invoices" not in idle
    nomatch = html.split('id="dash-nomatch"')[1].split("</section>")[0]
    assert "2×" in nomatch, nomatch
    assert "sender=spam@example.com" in nomatch
    form = client.get("/rules/new?mailbox=box@x.de&sender=spam@example.com&name=Spammer").get_data(as_text=True)
    assert "spam@example.com" in form and 'value="Spammer"' in form


def test_dashboard_runs_and_system(client, app, tmp_path):
    """3.22: runs / Graph throttling, system state, client secret warning, settings for secret + update check."""
    import time as _time
    from datetime import date, timedelta
    from mailrouter import state as st
    s = st.StateStore(tmp_path / "mailrouter_state.sqlite")
    s.record_run(_time.time() - 30, 3.25, checked=4, throttled=2)
    html = client.get("/").get_data(as_text=True)
    runs = html.split('id="dash-runs"')[1].split("</section>")[0]
    assert "3.2 s" in runs and "spark-bar throttled" in runs
    system = html.split('id="dash-system"')[1].split("</section>")[0]
    assert "not checked yet" in system, system[:900]
    assert "enter the date" in system and "never" in system
    assert 'id="dash-secret-warning"' not in html

    soon = (date.today() + timedelta(days=5)).isoformat()
    r = client.post("/settings/monitoring", data={"_csrf": client.csrf, "op": "system", "secret_expires": soon,
                                                   "secret_warn_days": "14"}, follow_redirects=True)
    assert "Client secret and update check saved" in r.get_data(as_text=True)
    ov = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["monitoring"]
    assert ov["secret_expires"] == soon and ov["secret_warn_days"] == 14 and ov["update_check"] is False
    html = client.get("/").get_data(as_text=True)
    assert 'id="dash-secret-warning"' in html and "expires in" in html and "update check off" in html
    assert "days left" in client.get("/settings").get_data(as_text=True)
    r = client.post("/settings/monitoring", data={"_csrf": client.csrf, "op": "system", "secret_expires": "soon",
                                                   "secret_warn_days": "14"}, follow_redirects=True)
    assert "enter the expiry date as a date" in r.get_data(as_text=True)
    client.get("/settings/backup.zip")
    assert s.get_meta("last_backup_download")


def test_rule_form_watch(client, tmp_path):
    """4.11: the step "Watch" of the rule form is saved, checked and shown in the rule list."""
    form = {"_csrf": client.csrf, "name": "Backup OK", "priority": "10", "active": "on", "keywords": "[Success]",
            "actions": ["delete"], "delete_mode": "trash", "mailbox": "box@x.de",
            "watch_enabled": "on", "watch_hours": "26", "watch_repeat_hours": "12", "watch_days": ["mon", "fri"],
            "watch_time_from": "07:00", "watch_time_to": "18:00", "watch_actions": ["teams"]}
    page = client.post("/rules/new", data=form).get_data(as_text=True)
    assert "watch teams: &#39;Teams channel&#39; is empty" in page            # checked like a normal action
    client.post("/rules/new", data={**form, "watch_teams_teams_webhook": "Sales", "watch_back": "on",
                                    "watch_back_subject": "Back: {rule}"})
    e = read_entries(tmp_path / "rules.json")[0]
    w = e["watch"]
    assert w["enabled"] and w["hours"] == 26 and w["repeat_hours"] == 12 and w["days"] == ["mon", "fri"]
    assert w["actions"] == ["teams"] and w["params"]["teams"]["teams_webhook"] == "Sales"
    assert w["back"] and w["back_subject"] == "Back: {rule}" and "send_mail" not in w["params"]
    page = client.get("/rules").get_data(as_text=True)
    assert "waiting for the first mail" in page and 'data-tags="nohits never watch"' in page
    edit = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'id="watch-card"' in edit and 'name="watch_enabled" id="watch-enabled" checked' in edit


def test_rule_note(client, tmp_path):
    """4.16: every rule has a note – saved, shown in the rule list instead of the condition, found by the search."""
    form = {"_csrf": client.csrf, "name": "Backups", "priority": "10", "active": "on", "senders": "*@acme.example",
            "keywords": "[Success]", "actions": ["delete"], "delete_mode": "trash", "mailbox": "box@x.de",
            "note": "  All customer backups\r\nticket 4711  "}
    assert client.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["note"] == "All customer backups\nticket 4711"
    page = client.get("/rules").get_data(as_text=True)
    assert '<div class="rule-note">All customer backups\nticket 4711</div>' in page
    assert "*@acme.example" not in page.split('data-search="')[0]             # the senders are not shown
    assert 'ticket 4711' in page.split('data-search="')[1].split('"')[0]       # but the note is searchable
    edit = client.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'name="note"' in edit and "ticket 4711</textarea>" in edit
