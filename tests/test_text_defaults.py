"""4.14: default texts of the actions and the watch – Settings → Default texts, filled into the rule form."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import state as st  # noqa: E402
from mailrouter import text_defaults as td  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import new_entry, normalize_entry, save_entries  # noqa: E402
from test_mailrouter import FakeGraph, FakeHttp, mail, make_config  # noqa: E402
from test_web import app, client  # noqa: E402,F401 – fixtures


def test_normalize_and_changed():
    t = td.normalize({"teams_subject": "  Hi {subject}\r\n", "unknown": "x", "forward_message": 3})
    assert t["teams_subject"] == "Hi {subject}" and t["forward_message"] == "" and "unknown" not in t
    assert td.changed(t) == {"teams_subject": "Hi {subject}"}
    assert td.changed(td.BUILTIN) == {}
    assert td.normalize({"teams_message": ""})["teams_message"] == ""          # empty is a valid default


def test_runtime_uses_the_settings(tmp_path):
    rules = tmp_path / "rules.json"
    save_entries(rules, [normalize_entry(new_entry(name="T", senders=["*"], mailbox="box@x.de", target_folder="Done",
                                                   actions=["teams", "forward"], teams_webhook="IT",
                                                   forward_recipients=["a@x.de"]))])
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({td.SETTINGS_KEY: {"teams_subject": "Mail from {sender}",
                                                      "forward_message": "never used at run time"}}), encoding="utf-8")
    cfg = make_config(tmp_path, rules, settings_file=settings)
    graph, http = FakeGraph([mail(sender="a@b.de", subject="Hello")]), FakeHttp()
    Processor(cfg, graph, st.StateStore(cfg.state_db), http=http).run_once()
    assert "Mail from a@b.de" in json.dumps(http.calls[0][1])                 # empty teams title -> settings
    assert graph.forwarded[0][2] == ""                                       # optional text stays empty


def test_settings_page_and_rule_form(client, tmp_path):
    page = client.get("/settings").get_data(as_text=True)
    assert 'id="text-defaults"' in page and "built-in texts" in page and 'name="watch_alert_subject"' in page
    form = {"_csrf": client.csrf, "action": "save", **td.BUILTIN, "teams_subject": "Neue Mail: {subject}"}
    client.post("/settings/text-defaults", data=form)
    stored = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))[td.SETTINGS_KEY]
    assert stored == {"teams_subject": "Neue Mail: {subject}"}                # only what differs
    page = client.get("/rules/new").get_data(as_text=True)
    assert 'data-default="Neue Mail: {subject}" data-owner="action:teams"' in page
    assert 'data-owner="watch:teams"' in page and 'data-owner="back"' in page
    assert "changed" in client.get("/settings").get_data(as_text=True)
    client.post("/settings/text-defaults", data={"_csrf": client.csrf, "action": "reset"})
    assert td.SETTINGS_KEY not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
