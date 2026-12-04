"""Retention: the processing history is only kept for a configurable number of days."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import state as st  # noqa: E402
from mailrouter.config import Config, ConfigError  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import new_entry, normalize_entry, save_entries  # noqa: E402
from test_mailrouter import FakeGraph, FakeHttp, mail  # noqa: E402


def iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="microseconds")


def make(tmp_path, graph, retention=365):
    save_entries(tmp_path / "rules.json", [normalize_entry(new_entry(
        name="Invoices", senders=["*"], keywords=["Invoice"], search_in="subject", actions=["move"],
        target_folder="Done", mailbox="box@x.de"))])
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de",
                 rules_file=tmp_path / "rules.json", state_db=tmp_path / "s.sqlite", log_file=None,
                 retention_days=retention)
    store = st.StateStore(cfg.state_db)
    return Processor(cfg, graph, store, http=FakeHttp()), store


def age_entry(store, message_id, days):
    store.conn.execute("UPDATE messages SET updated_at = ? WHERE message_id = ?", (iso(days), message_id))
    store.conn.commit()


def test_old_finished_entries_are_removed_pending_ones_kept(tmp_path):
    proc, store = make(tmp_path, FakeGraph([]), retention=30)
    for mid, status in (("done", st.DONE), ("nomatch", st.NO_MATCH), ("deleted", st.DELETED),
                        ("failed", st.FAILED_MOVED), ("pending", st.ACTION_OK), ("recent", st.DONE)):
        store.set(mid, status, mailbox="box@x.de", target="Done")
        age_entry(store, mid, 1 if mid == "recent" else 40)
    assert proc.cleanup() == 4
    left = {r["message_id"] for r in store.search(limit=100)[0]}
    assert left == {"pending", "recent"}


def test_cleanup_runs_at_most_once_a_day(tmp_path):
    proc, store = make(tmp_path, FakeGraph([]), retention=30)
    assert proc.cleanup() == 0
    store.set("x", st.DONE, mailbox="box@x.de"); age_entry(store, "x", 40)
    assert proc.cleanup() is None            # not due yet
    assert proc.cleanup(force=True) == 1     # button 'Clean up history now'


def test_purged_unmatched_mail_is_not_processed_again(tmp_path):
    """The trap: a mail without a matching rule stays in the inbox. Once its history entry is removed,
    it must not be treated as a new mail (that would run actions on a mail from a year ago)."""
    old = mail(id_="old", subject="Invoice 2025")      # would match the rule today
    old["receivedDateTime"] = iso(400)[:19] + "Z"
    g = FakeGraph([old])
    proc, store = make(tmp_path, g, retention=365)
    store.set_meta("first_run:box@x.de", iso(500)[:19] + "Z")   # app has been running for a long time
    store.set("old", st.NO_MATCH, mailbox="box@x.de")              # back then no rule matched
    age_entry(store, "old", 400)

    stats = proc.run_once()                  # clean-up runs first, removes the entry …
    assert store.get("old") is None
    assert stats.checked == 0 and g.folder["old"] == "inbox"     # … but the mail is NOT processed again
    assert proc.since("box@x.de") > old["receivedDateTime"]


def test_retention_floor_also_beats_process_since(tmp_path):
    proc, store = make(tmp_path, FakeGraph([]), retention=30)
    proc.config.process_since = "2020-01-01T00:00:00Z"
    proc.cleanup()
    assert proc.since("box@x.de") > "2020-01-01T00:00:00Z"


def test_new_mails_are_still_processed(tmp_path):
    g = FakeGraph([mail(id_="new", subject="Invoice 1")])
    g.messages["new"]["receivedDateTime"] = iso(0)[:19] + "Z"
    proc, store = make(tmp_path, g, retention=7)
    store.set_meta("first_run:box@x.de", iso(1)[:19] + "Z")
    assert proc.run_once().success == 1 and g.folder["new"] == "Done"


def test_retention_config_validation(tmp_path):
    p = tmp_path / "config.yaml"
    base = "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: b@x.de\n"
    p.write_text(base)
    assert Config.load(p).retention_days == 365
    p.write_text(base + "retention_days: 90\n")
    assert Config.load(p).retention_days == 90
    for bad in ("3", "99999", "abc"):
        p.write_text(base + f"retention_days: {bad}\n")
        with pytest.raises(ConfigError):
            Config.load(p)


def test_compact_shrinks_file(tmp_path):
    store = st.StateStore(tmp_path / "s.sqlite")
    for i in range(3000):
        store.conn.execute("INSERT INTO messages (message_id, status, subject, updated_at) VALUES (?, 'done', ?, ?)",
                           (f"m{i}", "x" * 500, iso(400)))
    store.conn.commit()
    store.compact()
    before = store.info()["size_bytes"]
    assert store.purge(iso(365)) == 3000
    store.compact()
    after = store.info()
    assert after["count"] == 0 and after["size_bytes"] < before / 4
