"""4.17: regexes on mail texts with a time limit; the worker waits one interval before its first run."""
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

import pytest  # noqa: E402

from mailrouter import saferegex  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter.rules import new_entry, normalize_entry, save_entries  # noqa: E402
from test_web import app, client  # noqa: E402,F401 – fixtures of the web tests

# a search regex like the one that stalled a real installation: many .*? in a row with (?s) – fast if the mail has all
# parts, backtracking for minutes if a later part is missing
LABELS = ["Alert#", "Alert Name", "Detection Time", "Severity", "Remediation Action", "Site Name", "Group", "Host Name"]
SLOW = "(?s)" + "".join(rf"[>\n]\s*{re.escape(l)}.*?(?<=[>\n\t])[ \t]*(?P<g{i}>[^<\s]+).*?" for i, l in enumerate(LABELS))
SAFE = "(?s)" + "".join(rf"(?>[>\n]\s*{re.escape(l)}.*?(?<=[>\n\t])[ \t]*(?P<g{i}>[^<\s]+)).*?" for i, l in enumerate(LABELS))


def html(labels, pad=150):
    rows = "".join(f"<tr><td>{l}</td><td>value{i}</td></tr>" for i, l in enumerate(labels))
    return "<div>" * pad + "<table>" + rows + "</table>" + "<p>footer</p>" * pad


@pytest.fixture
def short_limit(monkeypatch):
    monkeypatch.setattr(saferegex, "TIMEOUT", 0.3)
    monkeypatch.setattr(saferegex, "PROBE_TIMEOUT", 0.3)


def test_same_results_as_re():
    assert saferegex.available()
    for pattern, text, flags in [(r"inv(oice)?\s+(?P<no>\d+)", "Your INVOICE 4711", re.IGNORECASE),
                                 (r"^b$", "a\nb\nc", re.MULTILINE), (r"a.b", "a\nb", re.DOTALL),
                                 (r"(?>a+)b", "aaab", 0), (r"x", "abc", 0)]:
        ours, theirs = saferegex.search(pattern, text, flags), re.search(pattern, text, flags)
        assert (ours and ours.group(0)) == (theirs and theirs.group(0))
    with pytest.raises(re.error):
        saferegex.search("(unclosed", "x")


def test_slow_regex_is_stopped(short_limit):
    full, missing = html(LABELS, pad=600), html(LABELS[:-1], pad=600)     # "Host Name" missing: ~4 s without limit
    assert saferegex.search(SLOW, full, re.IGNORECASE | re.MULTILINE).group("g7") == "value7"
    saferegex.reset_timeouts()
    t = time.monotonic()
    assert saferegex.search(SLOW, missing, re.IGNORECASE | re.MULTILINE) is None
    assert time.monotonic() - t < 2
    assert len(saferegex.last_timeouts()) == 1 and "stopped after 0.3 s" in saferegex.last_timeouts()[0]
    with pytest.raises(saferegex.RegexTimeout):
        saferegex.search(SLOW, missing, raise_timeout=True)
    # the same regex with atomic groups is fast in both cases and finds the same values
    assert saferegex.search(SAFE, full).groupdict() == saferegex.search(SLOW, full).groupdict()
    assert saferegex.search(SAFE, missing, raise_timeout=True) is None


def test_probe_warns_for_a_regex_that_is_only_fast_on_the_sample(short_limit):
    sample = html(LABELS, pad=2)
    warning = saferegex.slow_probe(SLOW, sample, re.IGNORECASE | re.MULTILINE)
    assert warning and "atomic group (?>…)" in warning
    assert saferegex.slow_probe(SAFE, sample, re.IGNORECASE | re.MULTILINE) is None
    assert saferegex.slow_probe(r"Ticket #(?P<t>\d+)", "Ticket #42 opened") is None


def test_processing_goes_on_and_shows_the_timeout(tmp_path, short_limit):
    """A rule whose keyword regex hangs on a mail: the mail counts as 'no match', the next rule handles it and
    Processed mails shows the stopped regex."""
    from mailrouter.processor import Processor
    from test_mailrouter import FakeGraph, FakeHttp, mail, make_config
    p = tmp_path / "rules.json"
    save_entries(p, [normalize_entry(new_entry(name="Slow", mailbox="box@x.de", priority=10, keywords=["re:" + SLOW],
                                               search_in="body", target_folder="Alerts", actions=[])),
                     normalize_entry(new_entry(name="Rest", mailbox="box@x.de", priority=20, senders=["*"],
                                               target_folder="Other", actions=[]))])
    graph = FakeGraph([mail(body=html(LABELS[:-1], pad=600), id_="m1")])
    cfg = make_config(tmp_path, p)
    store = st.StateStore(cfg.state_db)
    t = time.monotonic()
    Processor(cfg, graph, store, http=FakeHttp()).run_once()
    assert time.monotonic() - t < 10
    assert graph.folder["m1"] == "Other"
    row = store.get("m1")
    assert row["status"] == st.DONE and row["rule"] == "Rest" and "stopped after 0.3 s" in row["error"]


def test_regex_test_in_the_web_ui_warns(client, short_limit):
    r = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": SLOW, "where": "body",
                                               "text": html(LABELS, pad=2)}).get_json()
    assert r["matched"] is True and "cut off after" in r["warning"]
    r = client.post("/rules/regex-test", data={"_csrf": client.csrf, "pattern": SLOW, "where": "body",
                                               "text": html(LABELS[:-1], pad=600)}).get_json()
    assert r["error"].startswith("Too slow")


def test_worker_waits_one_interval_before_the_first_run(tmp_path, monkeypatch):
    import mailrouter.worker as worker_mod
    from test_mailrouter import FakeGraph, mail
    fake = FakeGraph([mail()])
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: fake)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: b@x.de\npoll_interval_seconds: 60\n"
        "process_since: 2026-01-01T00:00:00Z\nfolders: {source: inbox, error: Errors}\nlogging: {file: null}\n")
    save_entries(tmp_path / "rules.json", [new_entry(name="R", senders=["*"], target_folder="Target", mailbox="b@x.de")])
    w = worker_mod.Worker(tmp_path / "config.yaml")
    w.start()
    try:
        for _ in range(30):
            if w.status.next_run:
                break
            time.sleep(0.1)
        time.sleep(1)
        assert w.status.last is None and fake.folder.get("m1") != "Target"        # nothing processed yet
        from datetime import datetime, timezone
        assert (w.status.next_run - datetime.now(timezone.utc)).total_seconds() > 50
        w.trigger()                                                                  # Run now still works at once
        for _ in range(50):
            if w.status.last:
                break
            time.sleep(0.1)
        assert w.status.last and fake.folder["m1"] == "Target"
    finally:
        w.stop()


def test_processed_mail_text_shows_what_the_regex_sees(tmp_path, monkeypatch):
    """4.17.1: Processed mails → Text: the text of the mail as the rules see it and the values of the rule's search
    regex in it – also when they stay empty (here: label and value only separated by a space)."""
    import mailrouter.worker as worker_mod
    from mailrouter.web import create_app
    from test_mailrouter import FakeGraph, mail
    from test_web import csrf_of
    monkeypatch.setenv("MAILROUTER_WEB_PASSWORD", "secret")
    fake = FakeGraph([mail(body="Cynet\r\nAlert#\t978\r\nHost Name\twerk3-nb\r\n", id_="m1"),
                      mail(body="Cynet\r\nAlert# 979\r\nHost Name werk4\r\n", id_="m2")])
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: fake)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: b@x.de\n"
        "process_since: 2026-01-01T00:00:00Z\nfolders: {source: inbox, error: Errors}\nlogging: {file: null}\n")
    save_entries(tmp_path / "rules.json", [new_entry(
        name="Cynet", senders=["*"], target_folder="Alerts", mailbox="b@x.de",
        search_regex=r"(?s)[>\n]\s*Alert#(?>.*?(?<=[>\n\t])[ \t]*(?P<id>\d+))(?>.*?[>\n]\s*Host Name.*?(?<=[>\n\t])[ \t]*(?P<host>\S+))")])
    w = worker_mod.Worker(tmp_path / "config.yaml")
    w.run_now()
    c = create_app(tmp_path / "config.yaml", worker=w).test_client()
    c.post("/login", data={"username": "admin", "password": "secret", "_csrf": csrf_of(c)})
    assert 'data-mail-text="/messages/m1/text"' in c.get("/messages").get_data(as_text=True)
    r = c.get("/messages/m1/text").get_json()
    assert r["error"] is None and r["rule"] == "Cynet" and "Alert#\t978" in r["body"]
    assert r["regex"]["matched"] is True and r["regex"]["values"] == [["id", "978"], ["host", "werk3-nb"]]
    r = c.get("/messages/m2/text").get_json()
    assert r["regex"]["matched"] is False and r["regex"]["values"] == [["id", ""], ["host", ""]]
    assert c.get("/messages/unknown/text").status_code == 404
