"""Option: reprocess the whole source folder on start."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

import mailrouter.worker as worker_mod  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter.config import Config  # noqa: E402
from mailrouter.processor import Processor  # noqa: E402
from mailrouter.rules import new_entry, normalize_entry, save_entries  # noqa: E402
from test_mailrouter import FakeGraph, FakeHttp, mail  # noqa: E402


class DatedGraph(FakeGraph):
    """Like FakeGraph (which also honours the date filter); kept for readability."""
    def list_message_ids(self, folder_id, since):
        return [{"id": i} for i, m in self.messages.items()
                if self.folder[i] == "inbox" and (since is None or m["receivedDateTime"] >= since)]


def make(tmp_path, graph, entries, limit=200, reprocess=True):
    save_entries(tmp_path / "rules.json", [normalize_entry({**e, "mailboxes": e.get("mailboxes") or ["box@x.de"]})
                                           for e in entries])
    cfg = Config(tenant_id="t", client_id="c", client_secret="s", mailbox="box@x.de",
                 rules_file=tmp_path / "rules.json", state_db=tmp_path / "s.sqlite", log_file=None,
                 max_messages_per_run=limit, reprocess_inbox_on_start=reprocess)
    store = st.StateStore(cfg.state_db)
    store.set_meta("first_run:box@x.de", "2026-11-01T00:00:00Z")   # the app has been running for a while
    return Processor(cfg, graph, store, http=FakeHttp()), store


def old_mail(i, subject="Old"):
    m = mail(id_=f"m{i}", subject=subject, body="")
    m["receivedDateTime"] = "2026-10-01T08:00:00Z"   # before the app's first start
    return m


def test_full_scan_includes_old_and_previously_unmatched(tmp_path):
    g = DatedGraph([old_mail(1, "Invoice"), old_mail(2, "Misc"), mail(id_="new", subject="Invoice")])
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], keywords=["Invoice"], search_in="subject",
                                               actions=["move"], target_folder="Done")])
    store.set("m1", st.NO_MATCH)                      # earlier without a match (the rule did not exist yet)
    s = proc.run_once()                               # normal run: old mails are not touched
    assert g.folder["m1"] == "inbox" and g.folder["new"] == "Done" and s.checked == 1

    proc.request_full_scan()
    s = proc.run_once()
    assert g.folder["m1"] == "Done"                   # old + earlier 'no rule' -> now processed
    assert g.folder["m2"] == "inbox" and store.get("m2")["status"] == st.NO_MATCH
    assert not proc.full_scan_pending("box@x.de")     # scan finished
    assert any("completed" in d for d in s.details)
    s = proc.run_once()                               # back to normal afterwards: nothing twice
    assert s.checked == 0


def test_full_scan_continues_over_several_runs(tmp_path):
    g = DatedGraph([old_mail(i) for i in range(5)])
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")],
                       limit=2)
    proc.request_full_scan()
    proc.run_once()
    assert sum(f == "Z" for f in g.folder.values()) == 2 and proc.full_scan_pending("box@x.de")
    proc.run_once(); proc.run_once()
    assert all(f == "Z" for f in g.folder.values()) and not proc.full_scan_pending("box@x.de")


def test_full_scan_does_not_repeat_unfinished_action(tmp_path):
    g = DatedGraph([old_mail(1)])
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], actions=["send_mail"], recipients=["a@x.de"],
                                               subject="S", target_folder="Z")])
    store.set("m1", st.ACTION_OK, mailbox="box@x.de", target="Z")   # mail already sent, move pending
    proc.request_full_scan()
    proc.run_once()
    assert g.sent == [] and g.folder["m1"] == "Z"


# ------------------------------------------------------------------ regressions (v2.0.1)
def test_unreadable_mails_do_not_block_a_scan_forever(tmp_path):
    g = DatedGraph([old_mail(i) for i in range(10)])
    orig = g.get_message
    g.get_message = lambda mid: (_ for _ in ()).throw(RuntimeError("unreadable")) if int(mid[1:]) < 6 else orig(mid)
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")], limit=4)
    proc.config.reprocess_inbox_on_start = True
    proc.request_full_scan()
    for _ in range(5):
        proc.run_once()
    assert not proc.full_scan_pending("box@x.de")
    assert all(g.folder[f"m{i}"] == "Z" for i in range(6, 10))       # readable mails were not starved
    assert store.get("m0")["status"] == st.ERROR


def test_unreadable_mail_is_retried_three_times_then_skipped(tmp_path):
    g = DatedGraph([mail(id_="bad")])
    g.get_message = lambda mid: (_ for _ in ()).throw(RuntimeError("unreadable"))
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")])
    checked = [proc.run_once().checked for _ in range(5)]
    assert checked == [1, 1, 1, 0, 0]
    assert store.get("bad")["attempts"] == 3




# ------------------------------------------------ v2.6: button instead of checkbox
def test_preview_full_scan_changes_nothing(tmp_path):
    g = DatedGraph([old_mail(1, "Invoice")])
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")])
    proc.dry_run, proc.preview_full_scan = True, {"box@x.de"}
    s = proc.run_once()
    assert s.success == 1 and "[DRY RUN]" in s.details[0]
    assert g.folder["m1"] == "inbox" and store.get("m1") is None and not proc.full_scan_pending("box@x.de")


def test_full_scan_for_one_mailbox_only(tmp_path):
    from mailrouter.config import MailboxConfig
    proc, store = make(tmp_path, DatedGraph([]), [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")])
    proc.config.mailboxes = [MailboxConfig("box@x.de"), MailboxConfig("other@x.de")]
    assert proc.request_full_scan(["OTHER@x.de"]) == ["other@x.de"]
    assert proc.full_scan_pending("other@x.de") and not proc.full_scan_pending("box@x.de")


def test_start_never_reprocesses_automatically_but_resumes_a_started_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: FakeGraph([]))
    cfg = tmp_path / "config.yaml"
    cfg.write_text("graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: b@x.de\nlogging: {file: null}\n"
                   "reprocess_inbox_on_start: true\n")        # old option from 1.2–2.5 is ignored now
    w = worker_mod.Worker(cfg)
    w.set_paused(True)
    w.start()
    assert not w.processor.full_scan_pending("b@x.de")
    w.stop()
    w.store.set_meta("full_scan:b@x.de", st._now())               # scan started via the button, then a restart
    w2 = worker_mod.Worker(cfg)
    w2.set_paused(True)
    w2.start()
    assert w2.processor.full_scan_pending("b@x.de")             # … continues
    w2.stop()


# ------------------------------------------------ v2.6: behaviour after a downtime
def downtime_setup(tmp_path, mode, days=7):
    """Last processing 10 days ago; mails arrived 9 days and 2 days ago while the service was down."""
    from datetime import datetime, timedelta, timezone

    def ago(d):
        return (datetime.now(timezone.utc) - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
    m9, m2 = mail(id_="d9", subject="Invoice"), mail(id_="d2", subject="Invoice")
    m9["receivedDateTime"], m2["receivedDateTime"] = ago(9), ago(2)
    g = DatedGraph([m9, m2])
    proc, store = make(tmp_path, g, [new_entry(name="R", senders=["*"], actions=["move"], target_folder="Z")])
    store.set_meta("first_run:box@x.de", ago(30))
    proc.config.catch_up, proc.config.catch_up_days = mode, days
    proc.apply_restart_policy()                                  # = service start
    return proc, g


def test_after_downtime_catch_up_everything(tmp_path):
    proc, g = downtime_setup(tmp_path, "all")
    assert proc.run_once().success == 2 and g.folder == {"d9": "Z", "d2": "Z"}


def test_after_downtime_catch_up_at_most_n_days(tmp_path):
    proc, g = downtime_setup(tmp_path, "days", days=5)
    assert proc.run_once().success == 1 and g.folder == {"d9": "inbox", "d2": "Z"}


def test_after_downtime_only_new_mails(tmp_path):
    proc, g = downtime_setup(tmp_path, "none")
    assert proc.run_once().checked == 0 and g.folder == {"d9": "inbox", "d2": "inbox"}


def test_switching_back_to_catch_up_all_clears_the_restart_limit(tmp_path):
    proc, g = downtime_setup(tmp_path, "none")
    proc.config.catch_up = "all"
    proc.apply_restart_policy()
    assert proc.run_once().success == 2
