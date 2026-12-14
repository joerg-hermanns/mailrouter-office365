"""Keywords that compare a value of the search regex (3.26): {username}=Hermanns."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import search_regexes as srx  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.rules import (MailView, build_ruleset, load_rules, new_entry, normalize_entry,  # noqa: E402
                              parse_value_keyword, save_entries, split_keywords)
from test_reminders import app, login, make_user  # noqa: E402,F401

REGEX = r"Benutzer:\s*(?P<username>[^\n]+)"


def mail(body, subject="Info"):
    return MailView(id="1", sender="it@x.de", sender_name="IT", subject=subject, body=body, received="", raw={})


def rule(keywords, logic="ANY", pattern=REGEX, **kw):
    rs = build_ruleset([new_entry(name="R", senders=["*"], keywords=keywords, keyword_logic=logic, actions=["move"],
                                  target_folder="Z", mailbox="a@x.de", search_regex=pattern, **kw)], get_actions())
    assert not rs.errors, rs.errors
    return rs.rules[0]


def test_parse_and_split():
    k = parse_value_keyword('{ username } = "Muster; ""A"" *"')
    assert (k.name, k.negate, k.mode, k.value) == ("username", False, "exact", 'Muster; "A" *')
    assert parse_value_keyword("{x}!=Herm*").mode == "wild" and parse_value_keyword("{x}!=").negate
    assert parse_value_keyword("{x}=re:^a").mode == "re" and parse_value_keyword("Hermanns") is None
    assert split_keywords('{n}="a; b"\nfoo;bar') == ['{n}="a; b"', "foo", "bar"]
    assert split_keywords('say "hi;there') == ['say "hi', "there"]          # unbalanced quote: as before
    assert normalize_entry({"keywords": '{n}="x; y"'})["keywords"] == ['{n}="x; y"']


def test_matching_with_spaces_and_special_characters():
    m = mail("Hallo\nBenutzer:   Jörg   Hermanns (IT/Köln) \nGruß")
    assert rule(["{username}=jörg hermanns (it/köln)"]).matches(m)
    assert rule(["{regex-username}=Jörg Hermanns (IT/Köln)"]).matches(m)
    assert rule(["{username}=*Hermanns*"]).matches(m)
    assert not rule(['{username}="*Hermanns*"']).matches(m)                # quoted: literal
    assert rule(["{username}!=Muster"]).matches(m) and not rule(["{username}!=jörg hermanns (it/köln)"]).matches(m)
    assert rule(["{username}=re:hermanns \\(it"]).matches(m)
    assert rule(["{username}!="]).matches(m) and not rule(["{username}="]).matches(m)
    assert rule(["{username}="]).matches(mail("nothing here"))
    assert rule(["{searchregex1}=Jörg Hermanns (IT/Köln)"]).matches(m)
    # mixed with text keywords, AND / OR
    assert rule(["{username}=Muster", "gruß"]).matches(m)
    assert not rule(["{username}=Muster", "gruß"], logic="ALL").matches(m)
    assert rule(["{username}=*hermanns*", "gruß"], logic="ALL").matches(m)
    # search regex in subject
    assert rule(["{username}=Anna"], search_regex_in="subject").matches(mail("x", subject="Benutzer: Anna"))


def test_validation():
    def problems(keywords, pattern=REGEX):
        rs = build_ruleset([new_entry(name="R", senders=["*"], keywords=keywords, actions=["move"], target_folder="Z",
                                      mailbox="a@x.de", search_regex=pattern)], get_actions())
        return " ".join(rs.errors)
    assert "the rule has none" in problems(["{username}=x"], pattern="")
    assert "no named group 'user'" in problems(["{user}=x"]) and "username" in problems(["{user}=x"])
    assert "searchregex1 … searchregex9" in problems(["{searchregex12}=x"])
    assert "invalid regular expression" in problems(["{username}=re:("])
    assert problems(["{username}=x", "{searchregex2}=y"]) == ""


def test_detailed_rule_and_library_regex(tmp_path):
    lib = srx.upsert(srx.library_path(tmp_path / "rules.json"), {"name": "User", "pattern": REGEX})
    cond = {"type": "group", "op": "or", "items": [
        {"type": "cond", "senders": ["*"], "keywords": ["{username}=Anna Muster"]},
        {"type": "cond", "senders": ["boss@x.de"], "keywords": []}]}
    save_entries(tmp_path / "rules.json", [
        new_entry(name="D", mode="detailed", condition=cond, actions=["move"], target_folder="Z", mailbox="a@x.de",
                  search_regex_id=lib["id"])], keep_backups=0)
    rs = load_rules(tmp_path / "rules.json", get_actions())
    assert not rs.errors, rs.errors
    assert rs.rules[0].matches(mail("Benutzer: anna  MUSTER"))
    assert not rs.rules[0].matches(mail("Benutzer: Ben"))
    bad = {**cond, "items": [{**cond["items"][0], "keywords": ["{nope}=x"]}]}
    save_entries(tmp_path / "rules.json", [
        new_entry(name="D", mode="detailed", condition=bad, actions=["move"], target_folder="Z", mailbox="a@x.de",
                  search_regex_id=lib["id"])], keep_backups=0)
    assert "sub-rule 1: keyword '{nope}=x'" in load_rules(tmp_path / "rules.json", get_actions()).errors[0]


def test_rule_test_on_the_rules_page(app, tmp_path):
    admin = login(app, "admin", "secret")
    r = admin.post("/rules/new", data={"_csrf": admin.csrf, "name": "User rule", "priority": "10", "active": "on",
                                        "senders": "*", "keywords": "{username}=Jörg Hermanns",
                                        "search_in": "subject+body", "keyword_logic": "ANY", "actions": ["move"],
                                        "target_folder": "Done", "mailbox": "a@x.de", "search_regex_id": "_own",
                                        "search_regex": REGEX})
    assert r.status_code == 302
    page = admin.get("/rules/new").get_data(as_text=True)
    assert "Keywords with values of the search regex" in page
