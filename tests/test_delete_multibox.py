"""Action 'delete' and multiple mailboxes."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import state as st  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.config import Config, ConfigError, MailboxConfig  # noqa: E402
from mailrouter.graph import GraphError  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import build_ruleset, new_entry, normalize_entry, save_entries  # noqa: E402
from test_mailrouter import FakeGraph, FakeHttp, mail  # noqa: E402


def setup(tmp_path, entries, graphs, mailboxes=None, http_status=202):
    rules = tmp_path / "rules.json"
    for e in entries:                       # rules need a mailbox – default: all test mailboxes
        if not e.get("mailboxes"):
            e["mailboxes"] = list(graphs)
    save_entries(rules, [normalize_entry(e) for e in entries])
    mbx = mailboxes or [MailboxConfig(a) for a in graphs]
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox=mbx[0].address, mailboxes=mbx,
                 rules_file=rules, state_db=tmp_path / "s.sqlite", log_file=None,
                 process_since="2026-01-01T00:00:00Z", error_folder="Errors",
                 teams_webhooks={"IT": "https://example.invalid/h"})

    class Multi:
        def for_mailbox(self, addr):
            return graphs[addr]
    store = st.StateStore(cfg.state_db)
    return Processor(cfg, Multi(), store, http=FakeHttp(http_status)), store


# -------------------------------------------------------------------- delete
def test_delete_soft_and_hard(tmp_path):
    g = FakeGraph([mail(id_="m1", subject="Status: OK"), mail(id_="m2", subject="Status: WARN")])
    proc, store = setup(tmp_path, [
        new_entry(name="Soft", priority=1, senders=["*"], keywords=["OK"], search_in="subject",
                  actions=["delete"], delete_mode="trash"),
        new_entry(name="Hard", priority=2, senders=["*"], keywords=["WARN"], search_in="subject",
                  actions=["delete"], delete_mode="permanent"),
    ], {"box@x.de": g})
    stats = proc.run_once()
    assert stats.success == 2
    assert g.folder == {"m1": "deleteditems", "m2": "PURGED"}
    assert store.get("m1")["status"] == st.DELETED and store.get("m1")["target"] == st.DELETE_SOFT
    assert store.get("m2")["target"] == st.DELETE_HARD


def test_delete_after_teams_and_failure_goes_to_error_folder(tmp_path):
    g = FakeGraph([mail()])
    proc, store = setup(tmp_path, [new_entry(name="R", senders=["*"], actions=["teams", "delete"],
                                             teams_webhook="IT")], {"box@x.de": g}, http_status=500)
    stats = proc.run_once()
    assert stats.failed == 1 and g.folder["m1"] == "Errors"   # not deleted!
    assert store.get("m1")["status"] == st.FAILED_MOVED


def test_delete_retried_without_repeating_actions(tmp_path):
    g = FakeGraph([mail()])
    calls = {"n": 0}
    orig = g.delete_message

    def flaky(mid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise GraphError("briefly unavailable", 503)
        orig(mid)
    g.delete_message = flaky
    proc, store = setup(tmp_path, [new_entry(name="R", senders=["*"], actions=["send_mail", "delete"],
                                             recipients=["a@x.de"], subject="S")], {"box@x.de": g})
    proc.run_once()
    assert store.get("m1")["status"] == st.ACTION_OK and len(g.sent) == 1
    proc.run_once()
    assert store.get("m1")["status"] == st.DELETED and len(g.sent) == 1   # mail not sent twice


def test_delete_validation():
    acts = get_actions()
    ok = build_ruleset([normalize_entry(new_entry(name="a", senders=["*"], actions=["loeschen"], mailboxes=["b@x.de"]))],
                       acts)
    assert not ok.errors and ok.rules[0].deletes and ok.rules[0].actions == ["delete"]  # alias, no target folder needed
    bad = build_ruleset([normalize_entry(new_entry(name="b", senders=["*"], actions=["delete", "move"],
                                                   target_folder="X", mailboxes=["b@x.de"])),
                         normalize_entry(new_entry(name="c", senders=["*"], actions=["delete"],
                                                   delete_mode="gone", mailboxes=["b@x.de"]))], acts)
    assert len(bad.errors) == 1                     # "move" is no action any more (4.3.0) – only "gone" is wrong
    assert bad.rules[0].actions == ["delete"]


def test_requeue_soft_deleted_but_not_hard(tmp_path):
    g = FakeGraph([mail(id_="m1"), mail(id_="m2")])
    proc, store = setup(tmp_path, [
        new_entry(name="S", priority=1, senders=["*"], keywords=["one"], actions=["delete"]),
        new_entry(name="H", priority=2, senders=["*"], actions=["delete"], delete_mode="permanent"),
    ], {"box@x.de": g})
    g.messages["m1"]["subject"] = "one"
    proc.run_once()
    proc.requeue("m1")
    assert g.folder["m1"] == "inbox" and store.get("m1") is None
    try:
        proc.requeue("m2")
        raise AssertionError("should not be possible")
    except ValueError:
        pass


# --------------------------------------------------------- multiple mailboxes
def test_rules_per_mailbox_and_own_folders(tmp_path):
    ga = FakeGraph([mail(id_="a1", subject="Invoice")])
    gb = FakeGraph([mail(id_="b1", subject="Invoice"), mail(id_="b2", subject="Misc", body="Hello")])
    mbx = [MailboxConfig("a@x.de"), MailboxConfig("b@x.de", error="Inbox/B-Errors", unmatched="Rest")]
    proc, store = setup(tmp_path, [
        new_entry(name="Only A", priority=1, senders=["*"], keywords=["Invoice"], actions=["move"],
                  target_folder="A-Invoices", mailboxes=["A@x.de"]),
        new_entry(name="All", priority=2, senders=["*"], keywords=["Invoice"], actions=["move"],
                  target_folder="Invoices"),
    ], {"a@x.de": ga, "b@x.de": gb}, mailboxes=mbx)
    stats = proc.run_once()
    assert ga.folder["a1"] == "A-Invoices"     # rule only for mailbox A
    assert gb.folder["b1"] == "Invoices"       # in B the general rule applies
    assert gb.folder["b2"] == "Rest"           # 'unmatched' folder of mailbox B
    assert store.get("b1")["mailbox"] == "b@x.de"
    assert stats.success == 2 and stats.no_match == 1
    rows, total = store.search(mailbox="A@X.DE")
    assert total == 1 and rows[0]["message_id"] == "a1"


def test_broken_mailbox_does_not_block_others(tmp_path):
    ga = FakeGraph([mail(id_="a1")])
    gb = FakeGraph([mail(id_="b1")])

    def boom(*a, **k):
        raise GraphError("ErrorAccessDenied", 403)
    ga.list_message_ids = boom
    proc, _ = setup(tmp_path, [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")],
                    {"a@x.de": ga, "b@x.de": gb})
    stats = proc.run_once()
    assert stats.mailbox_errors == 1 and gb.folder["b1"] == "Z"
    assert any("a@x.de" in d for d in stats.details)


def test_config_mailboxes(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\n"
                 "mailboxes:\n  - inbox@x.de\n  - {address: support@x.de, source: Inbox/Support, active: false}\n")
    c = Config.load(p)
    assert [m.address for m in c.mailboxes] == ["inbox@x.de", "support@x.de"]
    assert [m.address for m in c.active_mailboxes] == ["inbox@x.de"]
    assert c.source_for(c.mailboxes[1]) == "Inbox/Support" and c.mailbox == "inbox@x.de"
    p.write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailboxes: [a@x.de, A@x.de]\n")
    try:
        Config.load(p)
        raise AssertionError
    except ConfigError as exc:
        assert "twice" in str(exc)
    p.write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: old@x.de\n")
    assert Config.load(p).mailboxes[0].address == "old@x.de"   # old format still works


# ------------------------------------------------- mailbox is required per rule (v2.1)
def test_rule_without_or_with_unknown_mailbox_is_invalid():
    acts = get_actions()
    rs = build_ruleset([normalize_entry(new_entry(name="none", senders=["*"], actions=["move"], target_folder="Z")),
                        normalize_entry(new_entry(name="gone", senders=["*"], actions=["move"], target_folder="Z",
                                                  mailboxes=["old@x.de"])),
                        normalize_entry(new_entry(name="ok", senders=["*"], actions=["move"], target_folder="Z",
                                                  mailboxes=["A@x.de", "old@x.de"]))],
                       acts, known_mailboxes=["a@x.de", "b@x.de"])
    assert [r.name for r in rs.rules] == ["ok"]
    assert "no mailbox selected" in rs.errors[0] and "not configured" in rs.errors[1]


def test_rule_is_never_applied_to_other_mailboxes(tmp_path):
    ga, gb = FakeGraph([mail(id_="a1")]), FakeGraph([mail(id_="b1")])
    proc, store = setup(tmp_path, [new_entry(name="Only A", senders=["*"], actions=["delete"], mailboxes=["a@x.de"])],
                        {"a@x.de": ga, "b@x.de": gb})
    stats = proc.run_once()
    assert ga.folder["a1"] == "deleteditems"
    assert gb.folder["b1"] == "inbox" and store.get("b1")["status"] == st.NO_MATCH
    assert stats.success == 1 and stats.no_match == 1


def test_old_rules_are_migrated_to_one_mailbox_each(tmp_path):
    """v2.3: exactly one mailbox per rule. Older rules with several mailboxes are split, rules without one
    (meant 'all mailboxes' before 2.1) get one copy per configured mailbox – behaviour stays the same."""
    import json
    from mailrouter.rules import migrate_mailboxes, read_entries
    p = tmp_path / "rules.json"
    p.write_text(json.dumps({"version": 2, "rules": [
        {"id": "r1", "name": "Both", "senders": ["*"], "actions": ["move"], "target_folder": "Z",
         "mailboxes": ["a@x.de", "b@x.de"]},
        {"id": "r2", "name": "None", "senders": ["*"], "actions": ["move"], "target_folder": "Z", "mailboxes": []},
        {"id": "r3", "name": "One", "senders": ["*"], "actions": ["move"], "target_folder": "Z",
         "mailboxes": ["b@x.de"]}]}), encoding="utf-8")
    notes = migrate_mailboxes(p, ["a@x.de", "b@x.de"])
    assert len(notes) == 2
    got = [(e["id"], e["name"], e["mailbox"]) for e in read_entries(p)]
    assert got == [("r1", "Both (a@x.de)", "a@x.de"), ("r1-2", "Both (b@x.de)", "b@x.de"),
                   ("r2", "None (a@x.de)", "a@x.de"), ("r2-2", "None (b@x.de)", "b@x.de"),
                   ("r3", "One", "b@x.de")]
    assert '"mailboxes"' not in p.read_text()                 # old key gone
    assert migrate_mailboxes(p, ["a@x.de", "b@x.de"]) == []   # idempotent


def test_rule_has_exactly_one_mailbox(tmp_path):
    from mailrouter.rules import read_entries
    csv = tmp_path / "r.csv"
    csv.write_text("Active;Rule name;Senders;Actions;Target folder;Mailbox\n"
                   "yes;Two;*;move;Z;a@x.de; b@x.de\n".replace("a@x.de; b@x.de", '"a@x.de; b@x.de"'), encoding="utf-8")
    entries = read_entries(csv)                               # an import with two mailboxes becomes two rules
    assert [(e["name"], e["mailbox"]) for e in entries] == [("Two (a@x.de)", "a@x.de"), ("Two (b@x.de)", "b@x.de")]
