"""Worker: trigger a run, pause, process again from the error folder."""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

import mailrouter.worker as worker_mod  # noqa: E402
from mailrouter import state as st  # noqa: E402
from mailrouter.rules import new_entry, save_entries  # noqa: E402
from test_mailrouter import FakeGraph, mail  # noqa: E402


def test_worker_run_pause_requeue(tmp_path, monkeypatch):
    fake = FakeGraph([mail()], fail_send=True)
    monkeypatch.setattr(worker_mod, "GraphClient", lambda *a, **k: fake)
    (tmp_path / "config.yaml").write_text(
        "graph: {tenant_id: t, client_id: c, client_secret: s}\nmailbox: b@x.de\n"
        "process_since: 2026-01-01T00:00:00Z\nfolders: {source: inbox, error: Errors}\nlogging: {file: null}\n")
    save_entries(tmp_path / "rules.json", [new_entry(name="R", senders=["*"], actions=["send_mail"],
                                                     recipients=["a@x.de"], subject="S", target_folder="Target",
                                                     mailbox="b@x.de")])
    w = worker_mod.Worker(tmp_path / "config.yaml")
    w.set_paused(True)
    w.start()
    w.trigger()
    for _ in range(50):
        if w.status.last:
            break
        time.sleep(0.1)
    assert w.status.last.stats.failed == 1 and fake.folder["m1"] == "Errors"
    assert w.store.get("m1")["status"] == st.FAILED_MOVED

    # permission fixed -> process again
    fake.fail_send = False
    w.requeue("m1")
    assert fake.folder["m1"] == "inbox" and w.store.get("m1") is None
    rec = w.run_now()
    assert rec.stats.success == 1 and fake.folder["m1"] == "Target"
    assert w.store.get_meta("paused") == "1"
    w.stop()
