"""Rule option "Only process if newsletter detected": detection from the mail headers, loaded only when needed."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import state as st  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import (MailView, build_ruleset, detect_newsletter, new_entry, normalize_entry,  # noqa: E402
                              save_entries)
from test_mailrouter import FakeGraph, FakeHttp, mail, make_config  # noqa: E402

NEWSLETTER = [{"name": "List-Unsubscribe", "value": "<https://x.example/u?id=1>"}, {"name": "From", "value": "a@b.de"}]
PERSONAL = [{"name": "From", "value": "anna@b.de"}, {"name": "Received", "value": "from mx"}]


def test_detection_from_headers():
    assert detect_newsletter(NEWSLETTER) == [
        "List-Unsubscribe (unsubscribe link – required for newsletters by Gmail/Yahoo/Microsoft)"]
    assert detect_newsletter([{"name": "Precedence", "value": "Bulk"}]) == ["Precedence: bulk"]
    assert detect_newsletter([{"name": "Precedence", "value": "junk"}]) == []
    assert detect_newsletter([{"name": "List-Id", "value": "<news.example.com>"}]) == ["List-Id (mailing list / newsletter list)"]
    assert detect_newsletter([{"name": "X-Mailchimp-Campaign", "value": "1"}]) == ["Mailchimp"]
    assert detect_newsletter([{"name": "X-CampaignID", "value": "77"}]) == ["X-Campaign… (campaign of a mailing tool)"]
    assert detect_newsletter(PERSONAL) == [] and detect_newsletter(None) == []


def rules(*entries):
    return build_ruleset([normalize_entry(e) for e in entries], get_actions(), known_mailboxes=["box@x.de"])


def entry(**kw):
    return new_entry(**{"name": "R", "mailbox": "box@x.de", "senders": ["*"], "actions": ["move"],
                        "target_folder": "Done", **kw})


def test_headers_are_only_loaded_when_a_newsletter_rule_gets_that_far():
    calls = []

    def view(headers, sender="news@shop.com"):
        m = MailView.from_graph(mail(sender=sender))
        m.headers_loader = lambda: calls.append(1) or headers
        return m
    rs = rules(entry(name="News", newsletter_only=True, senders=["*@shop.com"], priority=1),
               entry(name="Rest", priority=2))
    assert rs.first_match(view(NEWSLETTER), "box@x.de").name == "News"
    assert rs.first_match(view(PERSONAL), "box@x.de").name == "Rest"       # other rules still apply
    assert len(calls) == 2
    calls.clear()
    assert rs.first_match(view(NEWSLETTER, sender="x@other.com"), "box@x.de").name == "Rest"
    assert calls == []                                                     # sender didn't match -> no request
    m = view(NEWSLETTER)
    m.is_newsletter, m.is_newsletter
    assert len(calls) == 1                                                 # at most once per mail
    assert not rules(entry(name="Plain")).rules[0].newsletter_only


def test_processing_with_a_newsletter_rule(tmp_path):
    class G(FakeGraph):
        header_calls = 0

        def get_headers(self, mid):
            G.header_calls += 1
            return NEWSLETTER if mid == "nl" else PERSONAL
    save_entries(tmp_path / "rules.json", [
        normalize_entry(entry(name="Newsletters", newsletter_only=True, target_folder="Newsletter", priority=1))])
    cfg = make_config(tmp_path, tmp_path / "rules.json")
    graph = G([mail(id_="nl"), mail(id_="personal")])
    proc = Processor(cfg, graph, st.StateStore(cfg.state_db), http=FakeHttp())
    stats = proc.run_once()
    assert graph.folder == {"nl": "Newsletter", "personal": "inbox"} and stats.success == 1
    assert G.header_calls == 2


def test_rule_form_list_and_test(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    monkeypatch.setattr("time.sleep", lambda s: None)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: box@x.de\n", encoding="utf-8")
    from mailrouter.rules import read_entries
    from mailrouter.web import create_app
    app = create_app(tmp_path / "config.yaml")
    app.config["TESTING"] = True
    c = app.test_client()
    token = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": token})
    with c.session_transaction() as s:
        csrf = s["csrf"]
    assert "Only process if newsletter detected" in c.get("/rules/new").get_data(as_text=True)
    form = {"_csrf": csrf, "name": "News", "priority": "1", "active": "on", "senders": "*", "search_in": "subject+body",
            "keyword_logic": "ANY", "inbox_tab": "any", "actions": ["move"], "target_folder": "Newsletter",
            "mailbox": "box@x.de", "newsletter_only": "on"}
    assert c.post("/rules/new", data=form).status_code == 302
    assert read_entries(tmp_path / "rules.json")[0]["newsletter_only"] is True
    assert "newsletter" in c.get("/rules").get_data(as_text=True)          # 4.16: in the search text of the row
    t = {"_csrf": csrf, "sender": "x@shop.com", "subject": "Deals", "mailbox": "box@x.de", "inbox_tab": "other"}
    assert c.post("/rules/test", data=t).get_json()["first"] is None
    assert c.post("/rules/test", data={**t, "newsletter": "on"}).get_json()["first"]["name"] == "News"
    # JSON export/import keeps the option
    exported = c.get("/rules/export.json").get_json()
    assert exported["rules"][0]["newsletter_only"] is True
