"""Command line.

The Docker image runs `serve` (web UI + background worker, see worker.Worker). The other commands are for running
without the web UI and for diagnostics; they read the same config.yaml (-c / --config) and state database.

  python -m mailrouter run                 # continuous operation, checks every poll_interval_seconds
  python -m mailrouter run --once          # a single run (for cron / task scheduler)
  python -m mailrouter run --once --dry-run  # only show what would happen
  python -m mailrouter check-rules         # validate the rules without mailbox access
  python -m mailrouter test-rule --from a@b.de --subject "Rechnung 42" [--body "..."]
  python -m mailrouter status              # recently processed mails
  python -m mailrouter recheck-unmatched   # check unmatched mails again in the next run
  python -m mailrouter serve               # web UI + background processing (Docker)
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from logging.handlers import RotatingFileHandler

from .actions import get_actions
from .config import Config, ConfigError
from .logtext import PlainFormatter
from .rules import MailView, actions_text, load_rules

log = logging.getLogger("mailrouter")


def setup_logging(cfg: Config | None, level: str = "INFO") -> None:
    """Log to stdout and (if configured) a rotating log file – 5 files of 5 MB; the web UI reads that file."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if cfg and cfg.log_file:
        handlers.append(RotatingFileHandler(cfg.log_file, maxBytes=5_000_000, backupCount=5, encoding="utf-8"))
    fmt = PlainFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")   # no emoji / typographic symbols in the log
    for h in handlers:
        h.setFormatter(fmt)
    logging.basicConfig(level=getattr(logging, (cfg.log_level if cfg else level), logging.INFO), handlers=handlers, force=True)
    logging.getLogger("msal").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("waitress").setLevel(logging.WARNING)


def cmd_check_rules(cfg: Config) -> int:
    """Print the valid rules in order of evaluation and the invalid ones; exit code 1 if any rule is invalid."""
    rs = load_rules(cfg.rules_file, get_actions(), known_mailboxes=[m.address for m in cfg.mailboxes])
    print(f"{len(rs.rules)} valid active rules (in order of evaluation):")
    for r in rs.rules:
        print(f"  [{r.priority:>4}] {r.name}: senders={r.senders or '-'} keywords={r.keywords or '-'} "
              f"({r.keyword_logic}, in {'+'.join(r.search_in)}) -> {actions_text(r.actions)} -> "
              f"{('DELETE (' + r.delete_mode + ')') if r.deletes else r.target_folder}"
              + f"  [mailbox: {r.mailbox}]")
    if rs.errors:
        print(f"\n{len(rs.errors)} invalid rules (ignored):")
        for e in rs.errors:
            print(f"  ✗ {e}")
        return 1
    return 0


def cmd_test_rule(cfg: Config, sender: str, subject: str, body: str) -> int:
    """Which rule would match a made-up mail? No mailbox is given, so the rules of every mailbox are tried
    (mailbox=None); time window, tab and attachments see an empty test mail. Exit code 0 = a rule matches."""
    rs = load_rules(cfg.rules_file, get_actions())
    mail = MailView(id="test", sender=sender.lower(), sender_name="", subject=subject, body=body,
                    received="", raw={})
    rule = rs.first_match(mail)
    if rule:
        print(f"Match: rule '{rule.name}' (row {rule.row}) -> {actions_text(rule.actions)} -> "
              f"{('DELETE (' + rule.delete_mode + ')') if rule.deletes else rule.target_for(mail)}")
        return 0
    print("No rule matches.")
    return 1


def cmd_run(cfg: Config, once: bool, dry_run: bool) -> int:
    """Process the mailboxes without the web UI: once (exit code 2 if a mail failed) or in a loop every
    poll_interval_seconds until SIGINT/SIGTERM. Reminders, clean-up and monitoring only run in `serve`."""
    from .graph import GraphClient
    from .processor import Processor
    from .state import StateStore

    if not dry_run:
        _migrate_rules(cfg)
    graph = GraphClient(cfg.tenant_id, cfg.client_id, cfg.client_secret, cfg.mailbox, cfg.http_timeout_seconds)
    proc = Processor(cfg, graph, StateStore(cfg.state_db), dry_run=dry_run)
    if not once and not dry_run:
        proc.apply_restart_policy()

    if once:
        stats = proc.run_once()
        for d in stats.details:
            print(d)
        return 0 if stats.failed == 0 else 2

    stop = {"flag": False}

    def _stop(*_):
        log.info("Stopping after the current run …")
        stop["flag"] = True
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    from . import version_line
    log.info("%s – started for %s, interval %ss", version_line(), cfg.mailbox, cfg.poll_interval_seconds)
    while not stop["flag"]:
        try:
            proc.run_once()
        except Exception as exc:  # network down, token expired … -> next run
            log.exception("Run failed: %s", exc)
        for _ in range(cfg.poll_interval_seconds):
            if stop["flag"]:
                break
            time.sleep(1)
    return 0


def _migrate_rules(cfg: Config) -> None:
    """On first start with rules.json, import an existing rules.xlsx/.csv; migrate old German rule files.

    Runs the one-time migrations of rules.json in order (each does nothing if the file is already new enough):
    German format -> English, one mailbox per rule, numbers per mailbox, texts per action. Without any rules file an
    empty rules.json is created."""
    from .rules import migrate_action_texts, migrate_file, migrate_mailboxes, migrate_numbering, read_table_entries, save_entries
    if cfg.rules_file.suffix.lower() != ".json":
        return
    if cfg.rules_file.exists():
        if migrate_file(cfg.rules_file):
            log.info("Rules file %s migrated to the English format (backup in backups/)", cfg.rules_file.name)
        notes = migrate_mailboxes(cfg.rules_file, [m.address for m in cfg.mailboxes])
        for note in notes:
            log.warning("Rules now have exactly one mailbox: %s – please check these rules", note)
        n = migrate_numbering(cfg.rules_file)
        if n:
            log.info("Rule numbers now count per mailbox: %d rule(s) renumbered 10, 20, 30 … (order unchanged)", n)
        t = migrate_action_texts(cfg.rules_file)
        if t:
            log.info("Recipients / subject / message are now set per action: copied for %d rule(s)", t)
        return
    for candidate in (cfg.rules_file.with_suffix(".xlsx"), cfg.rules_file.with_suffix(".csv")):
        if candidate.exists():
            entries = read_table_entries(candidate)
            save_entries(cfg.rules_file, entries)
            log.info("%d rules imported from %s into %s", len(entries), candidate.name, cfg.rules_file.name)
            return
    save_entries(cfg.rules_file, [])


def cmd_serve(config_path: str, host: str, port: int) -> int:
    """Web UI (waitress) plus the background worker. If the configuration is broken, the web UI still starts and
    shows the error, so it can be fixed in the browser. SIGTERM (docker stop) stops the worker and sends waiting
    error mails before exiting."""
    from waitress import serve
    from .web import create_app
    from .worker import Worker

    worker, error = None, None
    try:
        cfg = Config.load(config_path)
        setup_logging(cfg)
        _migrate_rules(cfg)
        worker = Worker(config_path)
        worker.start()
    except Exception as exc:  # start the web UI anyway and show the error there
        setup_logging(None)
        error = str(exc)
        log.error("Background service not started: %s", exc)
    from . import version_line
    log.info("%s – starting", version_line())

    app = create_app(config_path, worker=worker, config_error=error)
    notifier = app.extensions["mailrouter_notifier"]
    logging.getLogger().addHandler(notifier.log_handler())      # every ERROR in the log -> error mail (if on)

    def _stop(*_):
        if worker:
            worker.stop()
        notifier.stop()                                           # send what is still waiting
        sys.exit(0)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("Web UI on http://%s:%d", host, port)
    # waitress would drop X-Forwarded-* before the app sees them; the app's TrustedProxyMiddleware decides instead
    # (only trusted proxies may set the client address – see MAILROUTER_TRUSTED_PROXIES)
    serve(app, host=host, port=port, threads=8, ident="MailRouter", clear_untrusted_proxy_headers=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the arguments and run the command; returns the exit code."""
    ap = argparse.ArgumentParser(prog="mailrouter", description="Rule-based processing of Office 365 mailboxes")
    ap.add_argument("-c", "--config", default="config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--once", action="store_true")
    p_run.add_argument("--dry-run", action="store_true")
    sub.add_parser("check-rules")
    p_test = sub.add_parser("test-rule")
    p_test.add_argument("--from", dest="sender", required=True)
    p_test.add_argument("--subject", default="")
    p_test.add_argument("--body", default="")
    sub.add_parser("status")
    sub.add_parser("recheck-unmatched")
    p_serve = sub.add_parser("serve")
    p_serve.add_argument("--host", default=os.environ.get("MAILROUTER_WEB_HOST", "0.0.0.0"))
    p_serve.add_argument("--port", type=int, default=int(os.environ.get("MAILROUTER_WEB_PORT", "8080")))
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        return cmd_serve(args.config, args.host, args.port)

    try:
        cfg = Config.load(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1
    setup_logging(cfg if args.cmd == "run" else None)

    if args.cmd == "check-rules":
        return cmd_check_rules(cfg)
    if args.cmd == "test-rule":
        return cmd_test_rule(cfg, args.sender, args.subject, args.body)
    if args.cmd in ("status", "recheck-unmatched"):
        from .state import StateStore
        store = StateStore(cfg.state_db)
        if args.cmd == "status":
            for r in store.recent():
                print(f"{r['updated_at']}  {r['status']:<13} {r['rule'] or '-':<25} {r['sender'] or '':<30} "
                      f"{(r['subject'] or '')[:50]}" + (f"\n    error: {r['error']}" if r["error"] else ""))
        else:
            print(f"{store.clear_no_match()} mails will be checked again in the next run.")
        return 0
    return cmd_run(cfg, args.once, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
