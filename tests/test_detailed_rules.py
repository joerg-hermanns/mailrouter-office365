"""Detailed rules: sub-rules linked with AND / OR, brackets nested – e.g. ((1 OR 2) AND (3 OR 4)) OR 5."""
import itertools
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.rules import (MailView, build_ruleset, describe_condition, evaluate_condition, new_cond,  # noqa: E402
                              new_entry, new_group, normalize_condition, normalize_entry, read_entries,
                              validate_condition)


def view(sender="x@other.com", subject="", body=""):
    return MailView(id="m", sender=sender, sender_name="", subject=subject, body=body, received="", raw={})


# sub-rule k matches if the subject contains "k<k>"
def kw(k):
    return new_cond(senders=["*"], keywords=[f"k{k}"], search_in="subject")


EXAMPLE = new_group("or", [
    new_group("and", [new_group("or", [kw(1), kw(2)]), new_group("or", [kw(3), kw(4)])]),
    new_group("or", [kw(5)]),
])


def test_example_formula_and_full_truth_table():
    assert describe_condition(EXAMPLE) == "((1 OR 2) AND (3 OR 4)) OR 5"
    for bits in itertools.product([False, True], repeat=5):
        subject = " ".join(f"k{i + 1}" for i, b in enumerate(bits) if b)
        r1, r2, r3, r4, r5 = bits
        expected = ((r1 or r2) and (r3 or r4)) or r5
        assert evaluate_condition(EXAMPLE, view(subject=subject)) == expected, bits


def test_sub_rule_has_senders_and_keywords_like_a_simple_rule():
    leaf = new_cond(senders=["@supplier.com", "name:*Billing*"], keywords=["invoice", "re:INV-\\d+"],
                    keyword_logic="ALL", search_in="subject+body")
    tree = new_group("or", [leaf])
    assert evaluate_condition(tree, view("a@eu.supplier.com", "Invoice", "INV-42"))
    assert not evaluate_condition(tree, view("a@eu.supplier.com", "Invoice", "no number"))   # ALL keywords
    assert not evaluate_condition(tree, view("a@other.com", "Invoice", "INV-42"))             # sender


def test_validation():
    assert validate_condition(EXAMPLE) == []
    assert validate_condition(None) == ["the detailed rule has no sub-rule yet"]
    bad = new_group("and", [new_cond(), new_group("or", []), new_cond(keywords=["re:("])])
    problems = validate_condition(bad)
    assert any("sub-rule 1: neither senders nor keywords" in p for p in problems)
    assert any("empty bracket" in p for p in problems)
    assert any("sub-rule 2: invalid regular expression" in p for p in problems)
    deep = new_group("or", [new_group("or", [new_group("or", [new_group("or", [new_group("or", [kw(1)])])])])])
    assert any("nested more than 4" in p for p in validate_condition(deep))
    assert any("at most 50" in p for p in validate_condition(new_group("or", [kw(i) for i in range(51)])))
    assert normalize_condition("{broken")["type"] == "invalid"
    assert normalize_condition(kw(1))["type"] == "group"                      # a single sub-rule gets a root


def rules(*entries):
    return build_ruleset([normalize_entry(e) for e in entries], get_actions(), known_mailboxes=["box@x.de"])


def test_rule_modes():
    base = dict(mailbox="box@x.de", actions=["move"], target_folder="Done")
    detailed = new_entry(name="D", mode="detailed", condition=json.dumps(EXAMPLE), priority=1, **base)
    rs = rules(detailed, new_entry(name="S", senders=["*"], priority=2, **base))
    assert rs.errors == []
    assert rs.first_match(view(subject="k1 k3"), "box@x.de").name == "D"
    assert rs.first_match(view(subject="k1"), "box@x.de").name == "S"          # (1 or 2) but not (3 or 4)
    # the simple fields are ignored in detailed mode – and the condition in simple mode
    e = normalize_entry(new_entry(name="X", mode="detailed", senders=["nobody@x.de"],
                                  condition=json.dumps(new_group("or", [kw(9)])), **base))
    assert rules(e).first_match(view(subject="k9"), "box@x.de")
    simple = normalize_entry({**e, "mode": "simple"})
    assert not rules(simple).first_match(view(subject="k9"), "box@x.de")
    assert normalize_entry({**e, "mode": "simple"})["condition"] == e["condition"]   # kept for switching back
    # a broken detailed rule is reported and skipped
    broken = rules(new_entry(name="B", mode="detailed", condition="", **base))
    assert broken.rules == [] and "no sub-rule" in broken.errors[0]


def test_form_saves_detailed_rule_and_list_shows_it(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n", encoding="utf-8")
    from mailrouter.web import create_app
    app = create_app(tmp_path / "config.yaml")
    app.config["TESTING"] = True
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token})
    with c.session_transaction() as s:
        csrf = s["csrf"]
    page = c.get("/rules/new").get_data(as_text=True)
    assert 'name="mode" value="simple" checked' in page and 'id="cond-tree"' in page and "MR.conditionEditor()" in page
    form = {"_csrf": csrf, "name": "Combined", "priority": "1", "active": "on", "mode": "detailed",
            "condition": json.dumps(EXAMPLE), "inbox_tab": "any", "actions": ["move"], "target_folder": "Done",
            "mailbox": "box@x.de", "search_in": "subject+body", "keyword_logic": "ANY", "mark_read": "on"}
    assert c.post("/rules/new", data=form).status_code == 302
    e = read_entries(tmp_path / "rules.json")[0]
    assert e["mode"] == "detailed" and describe_condition(e["condition"]) == "((1 OR 2) AND (3 OR 4)) OR 5"
    edit = c.get(f"/rules/{e['id']}").get_data(as_text=True)
    assert 'name="mode" value="detailed" checked' in edit and '"op": "and"' in edit.replace("\\u0022", '"')
    lst = c.get("/rules").get_data(as_text=True)
    assert "((1 OR 2) AND (3 OR 4)) OR 5" not in lst and "detailed" in lst          # 4.16: only in the search
    assert e["mark_read"] is True and "✓ mark as read" in lst                      # mark as read when moving
    assert 'name="mark_read" checked' in edit
    # rule test
    t = {"_csrf": csrf, "sender": "a@b.de", "subject": "k2 k4", "mailbox": "box@x.de", "inbox_tab": "other"}
    assert c.post("/rules/test", data=t).get_json()["first"]["name"] == "Combined"
    assert c.post("/rules/test", data={**t, "subject": "k2"}).get_json()["first"] is None
    # an invalid tree is refused with a clear message
    bad = c.post("/rules/new", data={**form, "name": "Bad", "condition": json.dumps(new_group("and", []))})
    assert "empty bracket" in bad.get_data(as_text=True)
    assert [x["name"] for x in read_entries(tmp_path / "rules.json")] == ["Combined"]      # not saved
    # JSON export / import keeps it
    exported = c.get("/rules/export.json").get_json()["rules"][0]
    assert exported["mark_read"] is True
    assert exported["mode"] == "detailed" and exported["condition"]["items"][0]["op"] == "and"


def test_sub_rule_target_folder(tmp_path):
    """4.15: a sub-rule may have its own target folder – the first matching one with a folder wins, else the rule's."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from mailrouter import state as st
    from mailrouter.processor import Processor
    from mailrouter.rules import new_entry, normalize_entry, save_entries
    from test_mailrouter import FakeGraph, FakeHttp, mail, make_config
    tree = new_group("or", [new_cond(senders=["*@acme.example"], target_folder="/Inbox/Backups/ACME/"),
                            new_cond(senders=["*@muster.example"]),
                            new_cond(keywords=["Backup"], target_folder="Inbox/Backups/Other")])
    p = tmp_path / "rules.json"
    save_entries(p, [normalize_entry(new_entry(name="B", mailbox="box@x.de", mode="detailed", condition=tree,
                                               target_folder="Done", actions=[]))])
    graph = FakeGraph([mail(sender="a@acme.example", subject="Backup", id_="a"),
                       mail(sender="m@muster.example", subject="Hi", id_="m"),
                       mail(sender="x@other.example", subject="Backup ok", id_="o")])
    cfg = make_config(tmp_path, p)
    Processor(cfg, graph, st.StateStore(cfg.state_db), http=FakeHttp()).run_once()
    assert graph.folder == {"a": "Inbox/Backups/ACME", "m": "Done", "o": "Inbox/Backups/Other"}
    # a deleting rule: the processor deletes (target_for is only asked when the rule moves)
    rule = build_ruleset([normalize_entry(new_entry(name="D", mailbox="box@x.de", mode="detailed", condition=tree,
                                                    actions=["delete"]))], get_actions()).rules[0]
    assert rule.deletes and rule.target_for(MailView(id="1", sender="a@acme.example", sender_name="", subject="",
                                                     body="", received="", raw={})) == "Inbox/Backups/ACME"
