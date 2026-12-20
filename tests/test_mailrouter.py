"""Tests without a real mailbox: Graph and HTTP are replaced by fakes."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from mailrouter import state as st  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.config import Config  # noqa: E402
from mailrouter.graph import GraphError  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import MailView, build_ruleset, load_rules, migrate_file, new_entry, read_entries  # noqa: E402
from mailrouter.templating import render  # noqa: E402

CSV_HEADER = ("Active;Priority;Rule name;Senders;Keywords;Search in;Keyword logic;Actions;"
              "Recipients;Subject;Message;Teams webhook;Webhook URL;Target folder;Error folder;Extra JSON")


def write_csv(tmp_path, *rows, header=CSV_HEADER, mailbox="box@x.de"):
    """Write a rules CSV; every rule gets the test mailbox unless the header already has a mailbox column."""
    import csv as _csv
    import io as _io
    if mailbox and "mailbox" not in header.lower() and "postf" not in header.lower():
        width = header.count(";") + 1
        padded = []
        for row in rows:
            fields = next(_csv.reader([row], delimiter=";"))
            fields += [""] * (width - len(fields))
            buf = _io.StringIO()
            _csv.writer(buf, delimiter=";", lineterminator="").writerow(fields + [mailbox])
            padded.append(buf.getvalue())
        rows, header = padded, header + ";Mailboxes"
    p = tmp_path / "rules.csv"
    p.write_text("\n".join([header, *rows]), encoding="utf-8")
    return p


def mail(sender="a@supplier.com", subject="Invoice 4711", body="Please find the invoice attached", id_="m1",
         tab=None):
    m = {"id": id_, "subject": subject, "from": {"emailAddress": {"address": sender, "name": "Supplier Ltd"}},
         "body": {"content": body}, "bodyPreview": body[:50], "receivedDateTime": "2026-11-28T10:00:00Z",
         "webLink": "https://outlook.office.com/x", "internetMessageId": f"<{id_}@x>"}
    if tab:
        m["inferenceClassification"] = tab
    return m


# --------------------------------------------------------------------- fakes
class FakeGraph:
    def __init__(self, messages, fail_move_to=None, fail_send=False):
        self.messages = {m["id"]: m for m in messages}
        self.folder = {m["id"]: "inbox" for m in messages}
        self.sent, self.forwarded, self.replied = [], [], []
        self.importance = []
        self.fail_move_to = fail_move_to
        self.fail_send = fail_send
        self.read, self.fail_mark_read = [], False

    def update_message(self, mid, changes):
        if self.fail_mark_read:
            raise GraphError("ErrorAccessDenied", 403)
        self.changes = getattr(self, "changes", []) + [(mid, changes)]
        if changes.get("isRead"):
            self.read.append((mid, self.folder[mid]))       # where the mail was when it got marked

    def resolve_folder(self, path, create=False):
        return path

    def for_mailbox(self, mailbox):
        return self

    def delete_message(self, mid):
        self.folder[mid] = "deleteditems"

    def permanent_delete_message(self, mid):
        self.folder[mid] = "PURGED"

    def list_message_ids(self, folder_id, since):
        return [{"id": i, "receivedDateTime": m["receivedDateTime"]}
                for i, m in self.messages.items()
                if self.folder[i] == "inbox" and (since is None or m["receivedDateTime"] >= since)]

    def list_recent(self, folder_id, top=50):
        return [m for i, m in self.messages.items() if self.folder[i] == "inbox"][:top]

    def get_message(self, mid):
        return self.messages[mid]

    def move_message(self, mid, dest):
        if self.fail_move_to and dest == self.fail_move_to:
            raise GraphError("move broken", 500)
        self.folder[mid] = dest

    def send_mail(self, to, subject, body, **kw):
        if self.fail_send:
            raise GraphError("ErrorSendAsDenied", 403)
        self.sent.append((to, subject, body))
        self.importance.append(("send", kw.get("importance", "")))

    def forward_message(self, mid, to, comment="", importance=""):
        self.forwarded.append((mid, to, comment))
        self.importance.append(("forward", importance))

    def reply_message(self, mid, comment, reply_all=False, importance=""):
        self.replied.append((mid, comment))
        self.importance.append(("reply", importance))


class FakeResp:
    def __init__(self, status):
        self.status_code, self.text = status, ""


class FakeHttp:
    def __init__(self, status=202):
        self.status, self.calls = status, []

    def post(self, url, json=None, timeout=None, allow_redirects=True):
        self.calls.append((url, json))
        return FakeResp(self.status)

    def request(self, method, url, json=None, headers=None, timeout=None, allow_redirects=True):
        self.calls.append((url, json))
        return FakeResp(self.status)


def make_config(tmp_path, rules_file, **kw):
    return Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de",
                  rules_file=rules_file, state_db=tmp_path / "state.sqlite", log_file=None,
                  process_since="2026-01-01T00:00:00Z", error_folder="Errors",
                  teams_webhooks={"IT": "https://example.invalid/hook"}, **kw)


# ------------------------------------------------------------------ matching
@pytest.mark.parametrize("pattern,sender,expected", [
    ("a@supplier.com", "A@Supplier.com", True),
    ("*@supplier.com", "x@supplier.com", True),
    ("*@supplier.com", "x@sub.supplier.com", False),
    ("@supplier.com", "x@sub.supplier.com", True),
    ("re:^inv.*@", "invoice@foo.com", True),
    ("*", "any@one.com", True),
    ("b@supplier.com", "a@supplier.com", False),
])
def test_sender_patterns(tmp_path, pattern, sender, expected):
    rs = load_rules(write_csv(tmp_path, f"yes;1;R;{pattern};;;;move;;;;;;Target;;"), get_actions())
    assert not rs.errors
    assert (rs.first_match(MailView.from_graph(mail(sender=sender))) is not None) is expected


def test_keyword_all_vs_any(tmp_path):
    rules = write_csv(
        tmp_path,
        'yes;1;All;*;"Invoice; Order";subject+body;ALL;move;;;;;;A;;',
        "yes;2;SubjectOnly;*;secret;subject;ANY;move;;;;;;B;;",
    )
    rs = load_rules(rules, get_actions())
    assert not rs.errors, rs.errors
    assert rs.first_match(MailView.from_graph(mail(subject="Invoice", body="for order 1"))).name == "All"
    assert rs.first_match(MailView.from_graph(mail(subject="Invoice", body="nothing"))) is None
    assert rs.first_match(MailView.from_graph(mail(subject="Hello", body="secret"))) is None  # subject only
    assert rs.first_match(MailView.from_graph(mail(subject="Top SECRET", body=""))).name == "SubjectOnly"


def test_inbox_tab_condition(tmp_path):
    header = CSV_HEADER + ";Inbox tab"
    rs = load_rules(write_csv(tmp_path, "yes;1;OtherOnly;*;;;;move;;;;;;O;;;other",
                              "yes;2;Rest;*;;;;move;;;;;;R;;;any", header=header), get_actions())
    assert not rs.errors, rs.errors
    assert rs.first_match(MailView.from_graph(mail(tab="other"))).name == "OtherOnly"
    assert rs.first_match(MailView.from_graph(mail(tab="focused"))).name == "Rest"
    assert rs.first_match(MailView.from_graph(mail())).name == "OtherOnly"  # unknown tab (no Focused Inbox) -> no filter


def test_priority_order(tmp_path):
    rs = load_rules(write_csv(
        tmp_path,
        "yes;50;Late;*;Invoice;;;move;;;;;;A;;",
        "yes;5;Early;*@supplier.com;;;;move;;;;;;B;;",
        "no;1;Disabled;*;;;;move;;;;;;C;;",
    ), get_actions())
    assert [r.name for r in rs.rules] == ["Early", "Late"]


def test_validation_errors(tmp_path):
    rs = load_rules(write_csv(
        tmp_path,
        "yes;1;NoCondition;;;;;move;;;;;;A;;",
        "yes;2;UnknownAction;*;;;;fax;;;;;;A;;",
        "yes;3;MailWithoutRecipients;*;;;;send_mail;;Subject;;;;A;;",
        "yes;4;NoTarget;*;;;;move;;;;;;;;",
        "yes;5;BrokenRegex;re:([;;;;move;;;;;;A;;",
    ), get_actions())
    assert not rs.rules
    assert len(rs.errors) == 5


def test_excel_template_is_valid():
    rs = load_rules(ROOT / "rules.xlsx", get_actions())
    assert not rs.errors, rs.errors
    assert len(rs.rules) == 4  # the 'applications' row is disabled


def test_render_placeholders():
    ctx = {"subject": "Hello", "sender": "a@b.com"}
    assert render("Re: {subject} from {sender} {unknown} {", ctx) == "Re: Hello from a@b.com {unknown} {"
    assert render("{betreff} / {absender}", ctx) == "Hello / a@b.com"   # German names from v1 still work


# ------------------------------------------------- compatibility with v1 (German)
GERMAN_HEADER = ("Aktiv;Priorität;Regelname;Absender;Stichworte;Suchen_in;Stichwort_Logik;Aktionen;"
                 "Empfänger;Betreff;Nachricht;Teams_Webhook;Webhook_URL;Zielordner;Fehlerordner;Extra_JSON;Löschmodus;Postfächer")


def test_german_table_still_imports(tmp_path):
    rs = load_rules(write_csv(tmp_path,
                              'ja;1;Alt;*;Rechnung;Betreff;ALLE;"mail; teams";a@x.de;{betreff};;IT;;Ziel;;'
                              '{"absender": "noreply@x.de"};;box@x.de',
                              "ja;2;Weg;*;Status;Betreff+Text;EINE;löschen;;;;;;;;;endgültig;box@x.de",
                              header=GERMAN_HEADER), get_actions())
    assert not rs.errors, rs.errors
    a, b = rs.rules
    assert a.actions == ["send_mail", "teams"] and a.search_in == ("subject",) and a.keyword_logic == "ALL"
    assert a.params["from"] == "noreply@x.de"
    assert b.actions == ["delete"] and b.delete_mode == "permanent"


def test_old_rules_json_is_migrated(tmp_path):
    p = tmp_path / "rules.json"
    p.write_text('{"version": 1, "rules": [{"id": "a1", "active": true, "name": "Alt", "senders": ["*"], '
                 '"actions": ["weiterleiten", "löschen"], "recipients": ["x@y.de"], "search_in": "Betreff+Text", '
                 '"keyword_logic": "EINE", "delete_mode": "papierkorb", "extra": {"allen_antworten": true}}]}',
                 encoding="utf-8")
    assert migrate_file(p) is True
    e = read_entries(p)[0]
    assert e["actions"] == ["forward", "delete"] and e["search_in"] == "subject+body"
    assert e["keyword_logic"] == "ANY" and e["delete_mode"] == "trash" and e["extra"] == {"reply_all": True}
    assert e["priority"] == 10                                     # numbered per mailbox
    assert '"version": 4' in p.read_text() and list((tmp_path / "backups").glob("*.json"))
    assert migrate_file(p) is False  # already migrated


def test_legacy_delete_target_is_recognized(tmp_path):
    store = st.StateStore(tmp_path / "s.sqlite")
    store.set("m1", st.DELETED, target="::endgültig gelöscht")
    assert store.get("m1")["target"] == st.DELETE_HARD


# ----------------------------------------------------------------- processing
def run(tmp_path, rules_rows, messages, http_status=202, header=None, **graph_kw):
    rules = write_csv(tmp_path, *rules_rows, **({"header": header} if header else {}))
    cfg = make_config(tmp_path, rules)
    graph = FakeGraph(messages, **graph_kw)
    http = FakeHttp(http_status)
    store = st.StateStore(cfg.state_db)
    proc = Processor(cfg, graph, store, http=http)
    return proc, graph, http, store


def test_success_moves_to_target(tmp_path):
    proc, graph, http, store = run(tmp_path, [
        "yes;1;Invoice;*@supplier.com;Invoice;;;forward;ap@x.de;;Please book;;;Done/Invoices;;",
    ], [mail()])
    stats = proc.run_once()
    assert stats.success == 1
    assert graph.forwarded == [("m1", ["ap@x.de"], "Please book")]
    assert graph.folder["m1"] == "Done/Invoices"
    assert store.get("m1")["status"] == st.DONE


def test_mark_as_read_when_moving(tmp_path):
    header = CSV_HEADER + ";Inbox tab;Mark as read"
    rows = ["yes;1;Read;*;Invoice;;;move;;;;;;Done;;;any;yes",
            "yes;2;Unread;*;;;;move;;;;;;Other;;;any;no",
            "yes;3;Fails;*;;;;send_mail;x@x.de;S;;;;T;;;any;yes"]
    proc, graph, *_ = run(tmp_path, rows[:2], [mail(id_="a"), mail(id_="b", subject="Hello", body="")], header=header)
    proc.run_once()
    assert graph.read == [("a", "inbox")] and graph.folder == {"a": "Done", "b": "Other"}
    # a failing action: the mail goes to the error folder unread
    proc, graph, *_ = run(tmp_path, rows[2:], [mail(id_="c")], header=header, fail_send=True)
    proc.run_once()
    assert graph.read == [] and graph.folder["c"] == "Errors"
    # marking fails: only a warning, the mail is still moved
    proc, graph, *_ = run(tmp_path, rows[:1], [mail(id_="d")], header=header)
    graph.fail_mark_read = True
    assert proc.run_once().success == 1 and graph.folder["d"] == "Done"


def test_other_tab_mails_are_processed(tmp_path):
    proc, graph, *_ = run(tmp_path, ["yes;1;R;*;;;;move;;;;;;Done;;"],
                          [mail(id_="f", tab="focused"), mail(id_="o", tab="other")])
    assert proc.run_once().success == 2
    assert graph.folder == {"f": "Done", "o": "Done"}


def test_multiple_actions(tmp_path):
    proc, graph, http, store = run(tmp_path, [
        'yes;1;Combo;*;Invoice;;;"send_mail; teams";boss@x.de;New: {subject};From {sender_name};IT;;Target;;',
    ], [mail()])
    stats = proc.run_once()
    assert stats.success == 1
    assert graph.sent == [(["boss@x.de"], "New: Invoice 4711", "From Supplier Ltd")]
    url, payload = http.calls[0]
    assert url == "https://example.invalid/hook"
    card = payload["attachments"][0]["content"]
    assert card["type"] == "AdaptiveCard" and card["body"][0]["text"] == "New: Invoice 4711"
    assert graph.folder["m1"] == "Target"


def test_failed_action_goes_to_error_folder(tmp_path):
    proc, graph, http, store = run(tmp_path, [
        'yes;1;Combo;*;Invoice;;;"send_mail; teams";boss@x.de;New;;IT;;Target;;',
    ], [mail()], http_status=500)
    stats = proc.run_once()
    assert stats.failed == 1
    assert graph.folder["m1"] == "Errors"
    rec = store.get("m1")
    assert rec["status"] == st.FAILED_MOVED
    assert "teams" in rec["error"] and "already done: send_mail" in rec["error"]


def test_rule_specific_error_folder(tmp_path):
    proc, graph, *_ = run(tmp_path, ["yes;1;R;*;;;;send_mail;x@x.de;S;;;;Target;Errors/Special;"],
                          [mail()], fail_send=True)
    proc.run_once()
    assert graph.folder["m1"] == "Errors/Special"


def test_no_match_stays_and_is_not_rechecked(tmp_path):
    proc, graph, http, store = run(tmp_path, ["yes;1;R;only@this.com;;;;move;;;;;;Target;;"], [mail()])
    s1 = proc.run_once()
    assert s1.no_match == 1 and graph.folder["m1"] == "inbox"
    s2 = proc.run_once()
    assert s2.checked == 0 and s2.skipped == 1


def test_move_failure_retried_without_repeating_action(tmp_path):
    proc, graph, http, store = run(tmp_path, ["yes;1;R;*;;;;send_mail;x@x.de;S;;;;Target;;"],
                                   [mail()], fail_move_to="Target")
    s1 = proc.run_once()
    assert s1.move_errors == 1 and len(graph.sent) == 1
    assert store.get("m1")["status"] == st.ACTION_OK
    graph.fail_move_to = None
    proc.run_once()
    assert len(graph.sent) == 1          # the mail was NOT sent again
    assert graph.folder["m1"] == "Target"
    assert store.get("m1")["status"] == st.DONE


def test_dry_run_changes_nothing(tmp_path):
    rules = write_csv(tmp_path, "yes;1;R;*;;;;send_mail;x@x.de;S;;;;Target;;")
    cfg = make_config(tmp_path, rules)
    graph = FakeGraph([mail()])
    store = st.StateStore(cfg.state_db)
    stats = Processor(cfg, graph, store, http=FakeHttp(), dry_run=True).run_once()
    assert stats.success == 1 and "rule 'R'" in stats.details[0]
    assert graph.sent == [] and graph.folder["m1"] == "inbox" and store.get("m1") is None


def test_broken_rules_file_keeps_last_good(tmp_path):
    proc, graph, http, store = run(tmp_path, ["yes;1;R;*;;;;move;;;;;;Target;;"], [])
    proc.reload_rules()
    (tmp_path / "rules.csv").write_bytes(b"\xff\xfe broken")
    assert len(proc.reload_rules().rules) == 1


def test_inspect_explains_each_mail(tmp_path):
    old = mail(id_="old", tab="other")
    old["receivedDateTime"] = "2025-12-01T00:00:00Z"   # before process_since
    proc, graph, http, store = run(tmp_path, ["yes;1;Invoices;*;Invoice;subject;;move;;;;;;Done;;"],
                                   [old, mail(id_="new", tab="other", subject="Hello", body="")])
    proc.run_once()
    graph.folder["new"] = "inbox"
    data = proc.inspect("box@x.de")
    states = {r["id"]: (r["state"], r["tab"], r["would_match"]) for r in data["rows"]}
    assert states["old"] == ("before_start", "other", "Invoices")
    assert states["new"] == (st.NO_MATCH, "other", None)


def test_stale_folder_id_is_looked_up_again(tmp_path):
    """A folder renamed/recreated in Outlook: the cached ID is gone -> clear the cache and retry once."""
    proc, graph, http, store = run(tmp_path, ["yes;1;R;*;;;;move;;;;;;Target;;"], [mail()])
    calls = {"move": 0, "cleared": 0}
    orig = graph.move_message

    def move(mid, dest):
        calls["move"] += 1
        if calls["move"] == 1:
            raise GraphError("ErrorItemNotFound", 404)
        orig(mid, dest)
    graph.move_message = move
    graph.clear_folder_cache = lambda: calls.__setitem__("cleared", calls["cleared"] + 1)
    assert proc.run_once().success == 1
    assert calls == {"move": 2, "cleared": 1} and graph.folder["m1"] == "Target"


# ------------------------------------------------------------ search regex placeholders
def test_numbered_search_placeholders_are_gone(tmp_path):
    from mailrouter.templating import search_context
    text = "Ticket #4711 opened\nticket #4712 closed"
    assert search_context(r"#(\d+)", text) == {}                                          # 3.27: only named groups
    assert search_context(r"#(?P<t>\d+)", text) == {"regex-t": "4711"}
    rs = build_ruleset([new_entry(name="Old", senders=["*"], actions=["send_mail"], target_folder="Z",
                                  mailbox="a@x.de", send_mail_recipients=["a@x.de"],
                                  send_mail_subject="Ticket {searchregex1} {searchregex2:5}", search_regex=r"#(\d+)")],
                       get_actions())
    assert "{searchregex1}, {searchregex2:5} no longer exists" in rs.errors[0] and "(?P<name>…)" in rs.errors[0]


def test_search_regex_named_groups():
    from mailrouter.templating import search_context, search_named
    pattern = (r"(?ms)^(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2}) Event <(?P<event>[^>]+)> event occurred"
               r"\s+(?:(?P<count>\d+) times)?(?:.*?^PID:\s*(?P<pid>\d+),\s*App:\s*(?P<app>.+?),\s*File:\s*(?P<file>.+?),"
               r"\s*User:\s*(?P<user>[^\r\n]+?)\s*$)?(?:.*?^Program (?P<program>.+?) has been changed \((?P<reason>[^)]+)\))?")
    text = ("2026-12-10 08:15:00 Event <Backup> event occurred\r\n3 times\r\n"
            "PID: 4711, App: robocopy.exe, File: D:\\data\\a.txt, User: CORP\\svc\r\n"
            "Program robocopy.exe has been changed (update)\r\n"
            "2026-12-10 09:00:00 Event <Other> event occurred\r\n")
    named = search_named(pattern, text)
    assert named == {"date": "2026-12-10", "time": "08:15:00", "event": "Backup", "count": "3", "pid": "4711",
                     "app": "robocopy.exe", "file": "D:\\data\\a.txt", "user": "CORP\\svc",
                     "program": "robocopy.exe", "reason": "update"}            # first match only
    ctx = search_context(pattern, text)
    assert ctx["regex-pid"] == "4711" and "searchregex1" not in ctx
    assert render("{regex-event} ({regex-user}) {regex-file:6} {regex-nope} {subject}", ctx) == \
        "Backup (CORP\\svc) D:\\da… {regex-nope} {subject}"                  # unknown names stay untouched
    assert search_named(pattern, "nothing")["pid"] == "" and search_named(r"(\d+)", "1") == {}
    assert search_named("(?P<a>", "x") == {}
    ctx = search_context(r"(?P<subject>\w+)", "hi")                                  # no clash with {subject}
    assert ctx["regex-subject"] == "hi" and "subject" not in ctx


def test_search_regex_fills_teams_mail_and_reply(tmp_path):
    header = CSV_HEADER + ";Search regex"
    body = "Order 4711 from ACME\nDelivery: 2026-12-24"
    proc, graph, http, _ = run(tmp_path, [
        'yes;1;Orders;*;;;;"send_mail; teams; reply";boss@x.de;Order {regex-order};'
        'Customer {regex-customer}, delivery {regex-date};IT;;Done;;;'
        r'(?s)Order (?P<order>\d+) from (?P<customer>\S+)(?:.*?Delivery: (?P<date>\S+))?',
    ], [mail(body=body)], header=header)
    assert proc.run_once().success == 1
    to, subject, text = graph.sent[0]
    assert subject == "Order 4711" and text == "Customer ACME, delivery 2026-12-24"
    assert graph.replied == [("m1", text)]
    card = str(http.calls[0][1])
    assert "Order 4711" in card and "Customer ACME" in card


def test_search_regex_in_subject(tmp_path):
    header = CSV_HEADER + ";Search regex;Search regex in"
    rows = ['yes;1;Orders;*;;;;send_mail;boss@x.de;Order {regex-n} {regex-c};x;IT;;Done;;;'
            r'(?s)Order (?P<n>\d+)(?:.*?Customer (?P<c>\w+))?;' + where for where in ("subject", "subject+body", "", "body")]
    for i, (row, expected) in enumerate(zip(rows, ["Order 1 ", "Order 1 ACME", "Order 2 ACME", "Order 2 ACME"])):
        (tmp_path / str(i)).mkdir()
        proc, graph, _, _ = run(tmp_path / str(i), [row], [mail(subject="Order 1", body="Order 2, Customer ACME")],
                                header=header)
        assert proc.run_once().success == 1
        assert graph.sent[0][1] == expected, (row, graph.sent[0][1])
    rs = load_rules(write_csv(tmp_path, "yes;1;R;*;;;;move;;;;;;Done;;;x;nowhere", header=header), get_actions())
    assert rs.errors and "search regex in 'nowhere' unknown" in str(rs.errors)


def test_importance_on_sent_forwarded_and_replied_mails(tmp_path):
    header = CSV_HEADER + ";Importance"
    proc, graph, _, _ = run(tmp_path, ['yes;1;R;*;;;;"send_mail; forward; reply";boss@x.de;S;Hi;;;Done;;;high'],
                            [mail()], header=header)
    assert proc.run_once().success == 1
    assert graph.importance == [("send", "high"), ("forward", "high"), ("reply", "high")]
    (tmp_path / "b").mkdir()
    proc, graph, _, _ = run(tmp_path / "b", ['yes;1;R;*;;;;forward;boss@x.de;;;;;Done;;;'], [mail()], header=header)
    assert proc.run_once().success == 1 and graph.importance == [("forward", "")]


def test_rate_limit_skips_action_but_moves_and_counts(tmp_path, monkeypatch):
    import time as _time
    header = CSV_HEADER + ";Limits"
    limits = '"{""forward"": {""enabled"": true, ""max"": 2, ""minutes"": 60}}"'
    proc, graph, _, store = run(tmp_path, ['yes;1;R;*;;;;"forward; send_mail";boss@x.de;S;;;;Done;;;' + limits],
                                [mail(id_=f"m{i}") for i in range(1, 4)], header=header)
    stats = proc.run_once()
    assert stats.success == 3 and stats.failed == 0
    assert len(graph.forwarded) == 2 and len(graph.sent) == 3              # only forward is limited
    assert all(graph.folder[f"m{i}"] == "Done" for i in range(1, 4))       # moved anyway
    assert next(iter(store.rule_stats().values()))["hits"] == 3            # hit counter always counts
    assert any("limit reached, skipped: forward" in d for d in stats.details)
    later = _time.time() + 61 * 60                                         # an hour later the window is free again
    monkeypatch.setattr("mailrouter.processor.time.time", lambda: later)
    graph.messages["m4"], graph.folder["m4"] = mail(id_="m4"), "inbox"
    proc.run_once()
    assert len(graph.forwarded) == 3


def test_limits_normalize_and_validate():
    from mailrouter.rules import entry_to_rule, new_entry, normalize_entry, normalize_limits
    assert normalize_limits({"forward": {"enabled": "yes", "max": "5", "minutes": "30"}, "move": {"enabled": True},
                             "teams": {"enabled": False, "max": 10, "minutes": 60}}) == \
        {"forward": {"enabled": True, "max": 5, "minutes": 30}}            # unknown action and defaults left out
    assert normalize_limits('{"reply": {"enabled": true}}') == {"reply": {"enabled": True, "max": 10, "minutes": 60}}
    e = new_entry(name="R", senders=["*"], mailbox="box@x.de", target_folder="Done", actions=["forward"],
                  recipients=["a@b.de"], limits={"forward": {"enabled": True, "max": 0, "minutes": 99999}})
    e = normalize_entry(e)
    rule, problems = entry_to_rule(e, 1, get_actions())
    assert rule is None and any("maximum" in p for p in problems) and any("minutes" in p for p in problems)
    e["limits"] = normalize_limits({"forward": {"enabled": True, "max": 3, "minutes": 15},
                                    "teams": {"enabled": True, "max": 1, "minutes": 5}})
    rule, problems = entry_to_rule(e, 1, get_actions())
    assert not problems and rule.limits == {"forward": (3, 15)}             # teams is not an action of the rule
    assert normalize_limits("{broken")["_invalid"]


def test_invalid_search_regex_is_reported(tmp_path):
    rs = load_rules(write_csv(tmp_path, "yes;1;R;*;;;;move;;;;;;Done;;;(unclosed",
                              header=CSV_HEADER + ";Search regex"), get_actions())
    assert rs.errors and "invalid search regex" in str(rs.errors)


# ------------------------------------------------------------ maximum length {name:N}
def test_placeholder_max_length():
    from mailrouter.placeholder_fill import shorten
    ctx = {"subject": "Hello", "body": "abcdefghij", "regex-n": "4711"}
    assert render("{body:5}|{body:10}|{body:99}|{body}", ctx) == "abcd…|abcdefghij|abcdefghij|abcdefghij"
    assert render("{subject:1}{body:0}", ctx) == "H"
    assert render("{text:3} {betreff:2}", ctx) == "ab… H…"                 # German aliases too
    assert render("{regex-n:2} {unknown:5} {body:x}", ctx) == "4… {unknown:5} {body:x}"
    assert shorten("ab   cdef", 4) == "ab…"                                   # no blank before the …
    assert shorten("a &amp; b", 4, html=True) == "a…" and shorten('x<img src="y">', 5, html=True) == "x…"


def test_max_length_in_actions(tmp_path):
    proc, graph, *_ = run(tmp_path, ["yes;1;Short;*;;;;send_mail;boss@x.de;{subject:7};{body:12};;;Done;;"],
                          [mail(subject="Invoice 4711", body="Please find the invoice attached")])
    assert proc.run_once().success == 1
    assert graph.sent == [(["boss@x.de"], "Invoic…", "Please find…")]


def test_mails_sent_by_mailrouter_are_ignored(tmp_path):
    looped = mail(id_="m2", subject="FW: Invoice 4711")
    looped["internetMessageHeaders"] = [{"name": "X-MailRouter", "value": "forward; MailRouter 3.12.0"}]
    proc, graph, http, store = run(tmp_path, ["yes;1;R;*;;;;forward;ap@x.de;;;;;Done;;"], [mail(), looped])
    s1 = proc.run_once()
    assert graph.folder["m1"] == "Done" and graph.folder["m2"] == "inbox"      # m2: no rule, not moved
    assert len(graph.forwarded) == 1                                            # only the real mail
    assert store.get("m2")["status"] == st.LOOP and s1.skipped == 1
    assert any("sent by MailRouter" in d for d in s1.details)
    s2 = proc.run_once()                                                        # settled: not checked again
    assert s2.checked == 0 and len(graph.forwarded) == 1


def test_texts_per_action_migration_and_runtime(tmp_path):
    """3.20: the former shared recipients / subject / message are copied into the chosen actions once; each action
    then runs with its own text."""
    import json as _json
    from mailrouter.rules import migrate_action_texts, ACTION_TEXT_KEYS, build_ruleset
    from mailrouter.actions import get_actions
    from mailrouter import rule_history as rh
    p = tmp_path / "rules.json"
    old = {"version": 3, "rules": [
        {"id": "r1", "name": "Both", "priority": 10, "mailbox": "box@x.de", "senders": ["*"], "target_folder": "Done",
         "actions": ["forward", "teams"], "recipients": ["a@x.de"], "subject": "S", "message": "M",
         "teams_webhook": "https://example.invalid/hook"},
        {"id": "r2", "name": "None chosen", "priority": 20, "mailbox": "box@x.de", "senders": ["*"],
         "target_folder": "Done", "actions": ["move"], "message": "kept"}]}
    p.write_text(_json.dumps(old), encoding="utf-8")
    assert migrate_action_texts(p) == 2
    data = _json.loads(p.read_text(encoding="utf-8"))
    assert data["version"] == 4
    a, b = data["rules"]
    assert a["forward_recipients"] == ["a@x.de"] and a["forward_message"] == a["teams_message"] == "M"
    assert a["teams_subject"] == "S" and a["send_mail_message"] == "" and a["send_mail_recipients"] == []
    assert not {"recipients", "subject", "message"} & set(a)
    # no chosen action uses the text: copied into every action that could, so nothing is lost
    assert all(b[k] == "kept" for k in ACTION_TEXT_KEYS if k.endswith("_message"))
    assert rh.load(rh.history_path(p))[-1]["source"] == "upgrade 3.20"
    assert migrate_action_texts(p) == 0                                     # only once

    a["teams_message"] = "Teams: {subject}"
    rs = build_ruleset([a], get_actions())
    rule = rs.rules[0]
    assert rule.params_for("teams")["message"] == "Teams: {subject}" and rule.params_for("forward")["message"] == "M"
    assert rule.params_for("teams")["teams_webhook"] == "https://example.invalid/hook"


def test_failed_move_to_unmatched_folder_is_retried(tmp_path):
    rules = write_csv(tmp_path, "yes;1;R;only@this.com;;;;move;;;;;;Target;;")
    cfg = make_config(tmp_path, rules, unmatched_folder="NoRule")
    graph = FakeGraph([mail()], fail_move_to="NoRule")
    store = st.StateStore(cfg.state_db)
    proc = Processor(cfg, graph, store, http=FakeHttp())
    s1 = proc.run_once()
    assert s1.move_errors == 1 and graph.folder["m1"] == "inbox" and store.get("m1") is None
    graph.fail_move_to = None
    proc.run_once()                                   # looked at again, the move works now
    assert graph.folder["m1"] == "NoRule"
    rec = store.get("m1")
    assert rec["status"] == st.NO_MATCH and rec["target"] == "NoRule" and rec["subject"] == "Invoice 4711"


def test_rule_without_action_only_files_the_mail(tmp_path):
    # "move" (before 4.3.0) and an empty action list mean the same: the mail is only filed
    for actions in ("move", ""):
        sub = tmp_path / (actions or "none")
        sub.mkdir()
        proc, graph, http, store = run(sub, [f"yes;1;R;*;;;;{actions};;;;;;Target;;"], [mail()])
        stats = proc.run_once()
        assert stats.success == 1 and graph.folder["m1"] == "Target" and not graph.sent
        assert read_entries(sub / "rules.csv")[0]["actions"] == []
