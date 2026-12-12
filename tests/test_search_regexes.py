"""Search regex library (3.25): kept by administrators, usable per regex by all or chosen users."""
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import search_regexes as srx  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.rules import load_rules, new_entry, read_entries, save_entries  # noqa: E402
from test_reminders import app, login, make_user  # noqa: E402,F401


def test_module_validate_and_usable(tmp_path):
    p = tmp_path / srx.FILE_NAME
    a = srx.upsert(p, {"name": "Ticket", "pattern": "Ticket[ #]+(?P<ticket>\\d+)\n", "visibility": "all"})
    assert a["pattern"] == "Ticket[ #]+(?P<ticket>\\d+)" and a["created"] and a["updated"]
    b = srx.normalize({"name": "ticket", "pattern": "(", "visibility": "users", "users": "ben; anna"})
    probs = srx.validate(b, srx.load(p))
    assert any("already a regex" in x for x in probs) and any("invalid regex" in x for x in probs)
    assert b["users"] == ["anna", "ben"]
    assert srx.usable_by(a, "x") and not srx.usable_by(b, "x") and srx.usable_by(b, "Ben") and srx.usable_by(b, "x", True)
    assert srx.delete(p, a["id"])["name"] == "Ticket" and srx.load(p) == []


def test_rules_take_the_current_library_pattern(tmp_path):
    lib = srx.upsert(srx.library_path(tmp_path / "rules.json"), {"name": "Order", "pattern": "Order (\\d+)"})
    save_entries(tmp_path / "rules.json", [
        new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z", mailbox="a@x.de",
                  search_regex_id=lib["id"]),
        new_entry(name="Gone", senders=["*"], actions=["move"], target_folder="Z", mailbox="a@x.de",
                  search_regex_id="nope")], keep_backups=0)
    rs = load_rules(tmp_path / "rules.json", get_actions())
    assert rs.rules[0].params["search_regex"] == "Order (\\d+)"
    assert "does not exist any more" in rs.errors[0]
    fp = rs.fingerprint
    srx.upsert(srx.library_path(tmp_path / "rules.json"), {**lib, "pattern": "Bestellung (\\d+)"})
    rs = load_rules(tmp_path / "rules.json", get_actions())
    assert rs.rules[0].params["search_regex"] == "Bestellung (\\d+)" and rs.fingerprint != fp   # reloaded


def rule_form(c, **kw):
    return {"_csrf": c.csrf, "name": "R1", "priority": "10", "active": "on", "senders": "*", "keywords": "",
            "search_in": "subject", "keyword_logic": "ANY", "actions": ["move"], "target_folder": "Done",
            "mailbox": "a@x.de", "force": "1", **kw}


def rules(tmp_path):
    return {e["name"]: e for e in read_entries(tmp_path / "rules.json")}


def test_admin_pages_and_permissions(app, tmp_path):
    admin = login(app, "admin", "secret")
    make_user(admin, "pu", "poweruser", ["a@x.de"])
    make_user(admin, "pu2", "poweruser", ["a@x.de"])
    assert "Regex library" in admin.get("/rules").get_data(as_text=True)

    r = admin.post("/rules/regexes/new", data={"_csrf": admin.csrf, "name": "Ticket", "pattern": "(",
                                                "visibility": "all"})
    assert r.status_code == 400 and "invalid regex" in r.get_data(as_text=True)
    admin.post("/rules/regexes/new", data={"_csrf": admin.csrf, "name": "Ticket", "pattern": "T(?P<t>\\d+)",
                                            "visibility": "all"})
    admin.post("/rules/regexes/new", data={"_csrf": admin.csrf, "name": "Secret", "pattern": "S(\\d+)",
                                            "visibility": "users", "users": ["pu2"], "description": "only pu2"})
    lib = {r["name"]: r for r in srx.load(tmp_path / srx.FILE_NAME)}
    assert lib["Secret"]["users"] == ["pu2"]
    page = admin.get("/rules/regexes").get_data(as_text=True)
    assert "Ticket" in page and "1 user" in page
    assert "X(\\d)" in admin.get("/rules/regexes/new?pattern=X%28%5Cd%29").get_data(as_text=True)

    # admin: own regex and library regex
    admin.post("/rules/new", data=rule_form(admin, name="Own", search_regex_id="_own", search_regex="O(\\d+)"))
    admin.post("/rules/new", data=rule_form(admin, name="Lib", search_regex_id=lib["Ticket"]["id"],
                                            search_regex="ignored"))
    rs = rules(tmp_path)
    assert rs["Own"]["search_regex"] == "O(\\d+)" and not rs["Own"]["search_regex_id"]
    assert rs["Lib"]["search_regex_id"] == lib["Ticket"]["id"] and rs["Lib"]["search_regex"] == ""

    # power users: only regexes available to them, no own regex
    pu = login(app, "pu", "password1")
    assert pu.get("/rules/regexes").status_code == 403
    form = pu.get("/rules/new").get_data(as_text=True)
    assert "Ticket" in form and "Secret" not in form and 'value="_own"' not in form
    pu.post("/rules/new", data=rule_form(pu, name="PU own", search_regex_id="_own", search_regex="X(\\d+)"))
    pu.post("/rules/new", data=rule_form(pu, name="PU secret", search_regex_id=lib["Secret"]["id"]))
    pu.post("/rules/new", data=rule_form(pu, name="PU ticket", search_regex_id=lib["Ticket"]["id"]))
    rs = rules(tmp_path)
    assert rs["PU own"]["search_regex"] == "" and rs["PU secret"]["search_regex_id"] == ""
    assert rs["PU ticket"]["search_regex_id"] == lib["Ticket"]["id"]
    # an own regex set by an administrator stays when a power user saves the rule (and is shown read-only)
    own_id = rs["Own"]["id"]
    page = pu.get(f"/rules/{own_id}").get_data(as_text=True)
    assert "set by an administrator" in page and "readonly" in page
    pu.post(f"/rules/{own_id}", data=rule_form(pu, name="Own", search_regex_id="_own", search_regex="changed"))
    assert rules(tmp_path)["Own"]["search_regex"] == "O(\\d+)"
    # a regex not available to the user stays in a rule an administrator set it in
    admin.post(f"/rules/{rs['PU ticket']['id']}", data=rule_form(admin, name="PU ticket",
                                                                  search_regex_id=lib["Secret"]["id"]))
    pu.post(f"/rules/{rs['PU ticket']['id']}", data=rule_form(pu, name="PU ticket",
                                                               search_regex_id=lib["Secret"]["id"]))
    assert rules(tmp_path)["PU ticket"]["search_regex_id"] == lib["Secret"]["id"]
    pu2 = login(app, "pu2", "password1")
    assert "Secret" in pu2.get("/rules/new").get_data(as_text=True)

    # deleting: blocked while used
    r = admin.post(f"/rules/regexes/{lib['Ticket']['id']}/delete", data={"_csrf": admin.csrf}, follow_redirects=True)
    assert "cannot be deleted" in r.get_data(as_text=True) and len(srx.load(tmp_path / srx.FILE_NAME)) == 2
    assert "Used by 1 rule" in admin.get(f"/rules/regexes/{lib['Ticket']['id']}").get_data(as_text=True)
    admin.post("/rules/regexes/new", data={"_csrf": admin.csrf, "name": "Spare", "pattern": "x", "visibility": "all"})
    spare = next(r for r in srx.load(tmp_path / srx.FILE_NAME) if r["name"] == "Spare")
    admin.post(f"/rules/regexes/{spare['id']}/delete", data={"_csrf": admin.csrf})
    assert "Spare" not in {r["name"] for r in srx.load(tmp_path / srx.FILE_NAME)}

    # import by a power user: own regexes and unavailable library regexes are removed
    data = json.dumps({"rules": [
        {**new_entry(name="Imp own", senders=["*"], actions=["move"], target_folder="Z", mailbox="a@x.de"),
         "search_regex": "I(\\d)"},
        {**new_entry(name="Imp secret", senders=["*"], actions=["move"], target_folder="Z", mailbox="a@x.de"),
         "search_regex_id": lib["Secret"]["id"]},
        {**new_entry(name="Imp ticket", senders=["*"], actions=["move"], target_folder="Z", mailbox="a@x.de"),
         "search_regex_id": lib["Ticket"]["id"]}]})
    r = pu.post("/rules/import", data={"_csrf": pu.csrf, "mode": "append",
                                       "file": (io.BytesIO(data.encode()), "r.json")},
                content_type="multipart/form-data", follow_redirects=True)
    assert "Search regex removed from 2 rule(s)" in r.get_data(as_text=True)
    rs = rules(tmp_path)
    assert rs["Imp own"]["search_regex"] == "" and rs["Imp secret"]["search_regex_id"] == ""
    assert rs["Imp ticket"]["search_regex_id"] == lib["Ticket"]["id"]

    # backup contains the library
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(admin.get("/settings/backup.zip").data))
    assert srx.FILE_NAME in z.namelist()
