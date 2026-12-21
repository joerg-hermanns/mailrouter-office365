# MailRouter – developer guide

This guide is for developers who want to understand and change the code. Read the [README](../README.md) first for
what MailRouter does from a user's point of view, the full list of settings and environment variables, and the
installation. The German user guide lives in `docs/handbuch/` (source) and `docs/Benutzerhandbuch.docx` (built).

Contents: 1. Runtime overview · 2. Module map · 3. Life of a mail · 4. Reminders · 5. Data and configuration ·
6. Web UI · 7. Extending · 8. Development workflow

---

## 1. Runtime overview

In production MailRouter is one Docker container running `python -m mailrouter -c /data/config.yaml serve`
(`Dockerfile`, `docker-entrypoint.sh`). The entrypoint starts as root, copies `config.example.yaml` to
`/data/config.yaml` if there is none, `chown`s `/data` and drops to the user `mailrouter` (uid 1000) with `setpriv`.

`cmd_serve()` in `mailrouter/__main__.py` builds everything in one process:

```
                         one Python process  (python -m mailrouter serve)
 ┌──────────────────────────────────────────────────────────────────────────────────────┐
 │  waitress (8 threads)  ──►  TrustedProxyMiddleware ──► Flask app from create_app()   │
 │        ▲  HTTP :8080            (web/proxy.py)            (web/__init__.py + extras) │
 │        │                                                    │ calls worker.trigger(),│
 │        │                                                    │ run_now(), reminders … │
 │        │                                                    ▼                        │
 │  thread "mailrouter-worker"  Worker._loop()  ── every ≤5 s wakes up and checks:      │
 │        ├─ pending button actions (run / dry run / full scan / clean-up)              │
 │        ├─ folder clean-up if due              (cleanup.FolderCleaner)                │
 │        ├─ reminders every 60 s + status mail  (reminders.ReminderService)            │
 │        ├─ mail run every poll_interval_seconds (processor.Processor.run_once)        │
 │        │    (the first one only one interval after the start – 4.17)                  │
 │        │    └─ then due deduplication entries   (dedup.Deduplicator)                  │
 │        ├─ PRTG push if due                    (monitoring.Pusher)                    │
 │        └─ daily system checks ──► short-lived thread "system-checks"                 │
 │  thread "executor-watch"     Worker._exec_loop(): ping executors, Message Router     │
 │  thread "notify"             notify.Notifier: batches login / error mails            │
 └──────────────────────────────────────────────────────────────────────────────────────┘
          │ Microsoft Graph (msal, app-only)        │ SQLite + JSON files in /data
```

* `Worker` (`worker.py`) owns one `GraphClient`, one `StateStore` and one `Processor`. `Worker._lock` makes sure
  only one mail run, clean-up or reminder pass runs at a time — also when the web UI calls `run_now()` directly.
* The web UI talks to the worker only through its public methods (`trigger`, `set_paused`, `start_full_scan`,
  `inspect`, `simulate`, `requeue`, `send_status_mail`, `recheck_executors` …). If the configuration is invalid at
  start, `cmd_serve` starts the web UI without a worker (`worker=None`, `config_error` shown on the dashboard).
* Settings changed in the web UI apply without a restart: `Worker.run_now()` calls `reload_config()` before every run.
* `__main__.py` also has CLI commands for use without the web UI: `run [--once] [--dry-run]`, `check-rules`,
  `test-rule`, `status`, `recheck-unmatched` (see the module docstring).
* Logging: `setup_logging()` writes to stdout and a `RotatingFileHandler` (5 × 5 MB) through
  `logtext.PlainFormatter` (no emoji in the log file). `cmd_serve` attaches `Notifier.log_handler()` to the root
  logger: every `ERROR` record can become an error mail. Hence the convention: log *expected* failures of mail
  sending (status mail, notifications) as `WARNING`, otherwise an error mail would be sent about a failed mail.

## 2. Module map

`mailrouter/`

| Module | Purpose |
|---|---|
| `__init__.py` | `__version__`, `build_date()` (env `MAILROUTER_BUILD_DATE` / file `BUILD_DATE` / newest source file), `version_line()` |
| `__main__.py` | CLI (`argparse`), logging set-up, `cmd_serve`, rule file migrations on start (`_migrate_rules`) |
| `config.py` | `Config` dataclass, `Config.load()` = `config.yaml` + `${ENV}` expansion + `settings.json` overrides; executor parsing |
| `worker.py` | `Worker`: background thread, scheduling, status for the dashboard, status mail, PRTG push |
| `processor.py` | `Processor`: one run over all active mailboxes – read, match, act, move/delete; inbox diagnostics and simulation |
| `rules.py` | Rule model (`Rule`, `RuleSet`, `MailView`), normalising/validating entries, matching, import/export, file migrations |
| `graph.py` | `GraphClient` (msal token, retries/throttling, folders, messages, send/forward/reply), loop header, `automatic_mail()` |
| `state.py` | `StateStore` (SQLite, WAL): per-message status, meta key/values, rule statistics, rate-limit log, run log |
| `templating.py` | Placeholder context for rule actions (`context_for`, `PLACEHOLDERS`), search-regex values, Outlook links |
| `placeholder_fill.py` | Low-level filling: `{name}`, `{name:512}` (max length), conditional parts `[[…]]` |
| `reminders.py` | Reminder model, schedule (`is_due`, `interval`, `next_send`), rendering, `ReminderService` |
| `reminder_templates.py` / `recipients.py` / `customers.py` | JSON lists used by reminders (templates, recipient list, customers) |
| `cleanup.py` | Folder clean-up (delete mails older than N days per folder), once a day or by button |
| `text_defaults.py` | Default texts of the actions and the watch (4.14): `BUILTIN`, settings.json key `text_defaults` (only what differs), `current(config)` with an mtime cache, `text(config, key, value)` – an empty field falls back for the keys in `FALLBACK`. The rule form fills empty fields from it (`data-default`, `defaultTexts()` in app.js) |
| `watch.py` | Watch (4.11): alert when a rule has seen no mail for N hours. Settings in the rule entry (`watch`), state per rule – or per label of the sub-rules (4.12, `targets`; the label is `{match_label}` since 4.13) – in the meta table (`watch:<id>` / `watch:<id>#<label>`: received time of the last mail, alarm). `record_hit` from the processor, `check` after each run (skips mailboxes that failed or have a backlog), alerts run the normal actions with a mail-less `ActionContext` (`watch` set). `overview` for rule list and dashboard, counted by `monitoring` (*Watch alarms*) |
| `dedup.py` | Deduplicator: groups similar mails of a folder (same sender, normalized subject/text, Jaccard on words and word pairs), keeps the newest N and moves the rest; per-entry interval, after each mail run. Web pages in `web/dedup_views.py` |
| `search_regexes.py` | Library of named search regexes (administrators) |
| `rule_history.py` | Append-only change history of rules (`rule_history.jsonl`), restore |
| `numbering.py` | Rule / clean-up numbers per mailbox (10, 20, 30 …) |
| `users.py` | `UserStore` (`users.json`): roles admin / poweruser / read-only, assigned mailboxes, password rules |
| `sso.py` | Entra ID single sign-on (OIDC code flow with PKCE via msal) |
| `access.py` | IP / network / DNS access list for the web UI (`access.txt`) |
| `notify.py` | `Notifier`: login and error mails, batched in a background thread; `log_handler()` |
| `status_report.py` | Daily status mail (collect + render) |
| `monitoring.py` | Metrics for PRTG (JSON/XML), `/api/health`, executor watch, push sensor |
| `dashboard.py` | Statistics for the dashboard (top/idle rules, heat map, reminder timeline …) |
| `system_checks.py` | Daily: client-secret expiry, newer GitHub release |
| `messagerouter.py` | Client side of the Message Router UDP protocol (Windows pop-ups) and its connection check |
| `netguard.py` | `internal_target()` (SSRF guard for webhooks), `safe_error()` (error text without URL/keys) |
| `regexguard.py` | Rejects regexes prone to catastrophic backtracking (ReDoS) |
| `saferegex.py` | Regexes on mail texts with a 2 s time limit (module `regex`); timeouts per mail; slow-pattern probe of the regex test |
| `mailtext.py` | Subject/text of an uploaded `.eml` – to try a search regex in the rule form |
| `branding.py` | App name, logo, favicon (module-level state, set by `Config.load` / `create_app`) |
| `logtext.py` | `PlainFormatter` – plain ASCII-ish log lines |

`mailrouter/actions/` – what a rule can *do* (see the docstring of `actions/__init__.py`)

| Module | Actions (`name`) |
|---|---|
| `__init__.py` | `REGISTRY`, `@register`, `ActionContext`, `ActionError`, `get_actions()` |
| `mail.py` | `send_mail`, `forward`, `reply`, `delete` (terminal – done by the processor). A rule may have no action at all: then the mail is only filed (the former action `move` is dropped when a rule is read) |
| `teams.py` | `teams` (Workflows webhook, adaptive card); `resolve_url()`, `post_card()` also used for error notifications |
| `webhook.py` | `webhook` (JSON POST/PUT/PATCH, no redirects) |
| `executor.py` | `executor` – command on a Windows or Linux machine via MailRouter Executor (pinned TLS + HMAC-signed requests) |
| `messagerouter.py` | `messagerouter` – pop-up message via Message Router |

`mailrouter/web/`

| Module | Purpose |
|---|---|
| `__init__.py` | `create_app()` – the Flask app factory; nearly all routes are closures inside it |
| `extras.py` | `register(app, h)` – more routes: open-mail redirect, rule history/simulation, reminder ICS/import, backup/restore, monitoring/PRTG, Message Router settings |
| `logs.py` | Reads the log file from the end, splits entries (tracebacks) |
| `proxy.py` | `TrustedProxyMiddleware` – honours `X-Forwarded-*` only from trusted proxies |
| `templates/` | Jinja2 templates; `base.html` is the layout, `_*.html` are partials |
| `static/app.js`, `static/style.css` | All client-side code and styles (no external libraries, no build step) |

`tools/`

| Script | Purpose |
|---|---|
| `demo_server.py` | Web UI + worker with a simulated `DemoGraph` (no Microsoft 365 needed), login `admin` / `demo` |
| `handbuch_screenshots.py` | Takes the user-guide screenshots from a running demo (headless Edge via DevTools) |
| `build_handbuch.py` | Builds `docs/Benutzerhandbuch.docx` from `docs/handbuch/Benutzerhandbuch.md` (needs Windows + Word) |
| `create_rules_template.py` | Generates the Excel template `rules.xlsx` (sheet "Rules" + "Help") |

## 3. Life of a mail

Entry point: `Worker._loop()` → `Worker.run_now()` → `Processor.run_once()`.

1. **House-keeping.** `Processor.cleanup()` (at most once a day) purges history older than `retention_days`,
   old rule statistics, rate-limit and run-log rows, and raises the meta value `retention_floor`.
2. **Rules.** `reload_rules()` calls `rules.load_rules()` on every run. A fingerprint (hash of `rules.json` +
   `search_regexes.json`) decides whether "rules loaded" is logged. Invalid rules are skipped and logged;
   if the whole file is unreadable, the last good `RuleSet` is kept. Rules are sorted by `(priority, row)`.
3. **Per mailbox** (`_run_mailbox`, one `Box` per active mailbox with a mailbox-bound `GraphClient.for_mailbox()`;
   an exception only fails that mailbox):
   * `since()` = the latest of `first_run:<mailbox>` (or `process_since`), `retention_floor` and `restart_floor`
     (set by `apply_restart_policy()` from the "after a downtime" setting). A pending full scan
     (meta `full_scan:<mailbox>`) ignores the date limit.
   * `GraphClient.list_message_ids()` lists *all* IDs first (moving while paging would shift the pages), skips
     mails whose state is settled (`is_settled()`), and takes at most `max_messages_per_run`.
   * Graph requests use **immutable IDs** (`Prefer: IdType="ImmutableId"`), so a mail keeps its ID after moving;
     HTTP 429/5xx are retried with `Retry-After`, 429s are counted for the dashboard (`throttle_count()`).
4. **Per mail** (`_process`):
   * `MailView.from_graph()` builds the view; if Graph has no usable SMTP sender, internet headers are fetched.
     Headers and attachment names are loaded lazily (`_attach_loaders`) only if a rule needs them.
   * **Known mail:** if the state is `action_ok` / `action_failed`, only the pending move/delete is finished
     (actions are never repeated). Anything else is skipped.
   * **Loop protection:** every mail MailRouter sends, forwards or replies with carries the header
     `X-MailRouter` (`graph.LOOP_HEADER`, `loop_header()`). `has_loop_header()` → state `loop_ignored`, no rules.
     Additionally the `reply` action does not answer automatic mails (`graph.automatic_mail()`: Auto-Submitted,
     Precedence bulk/list, mailing lists, `noreply@` …), and per-rule **rate limits** (`Rule.limits`,
     `_limit_reached()`, table `action_log`) cap actions in a sliding window.
   * **Match:** `RuleSet.first_match(mail, mailbox)` – first matching rule wins. `Rule.matches()` checks mailbox,
     inbox tab, weekday/time window, then either the *simple* criteria (senders, keywords, attachments) or the
     *detailed* condition tree (`evaluate_condition`), and finally `newsletter_only` (may need headers).
   * **No match:** state `no_match`; moved to the unmatched folder if one is configured.
   * **Dry run:** only logs/collects what would happen.
   * **Actions:** `_run_actions()` builds one `ActionContext` (placeholder values from `templating.context_for`) and
     runs the rule's actions in order with `rule.params_for(action)`. Terminal actions (`delete`) are skipped
     here. The first exception stops the rest and becomes the error text. `record_hit()` updates statistics.
   * **Success:** `mark_changes()` (read, categories, flag, importance) via `update_message` – failure is only a
     warning; state `action_ok` is written **before** `_finish()` moves the mail to the target folder or deletes
     it (`DELETE_SOFT` / `DELETE_HARD` pseudo-targets). After the move the state becomes `done` / `deleted`.
   * **Failure:** state `action_failed`, moved to the rule's error folder (or the mailbox default), optional
     Teams error card (`_notify_error`, `error_notification_webhook`).
   * If the move itself fails (`GraphError`), the state stays `action_ok`/`action_failed` and the next run only
     retries the move. A stale folder-ID cache is cleared once on 400/404.
   * An unexpected exception records state `error` with an attempt counter; after `state.MAX_ATTEMPTS` (3) the
     mail is left alone.
5. **After the run:** `Worker.run_now()` stores a `RunRecord` (dashboard, last 20 in memory) and a `run_log` row
   (duration, mails, 429s). A finished full scan clears `full_scan:<mailbox>` and moves `first_run` forward.

States (`state.py`): `no_match`, `loop_ignored`, `done`, `deleted`, `failed_moved` are final (`SETTLED`);
`action_ok`, `action_failed` mean "move/delete still pending"; `error` is retried.

## 4. Reminders

`reminders.py` (long module docstring explains the model). Each reminder in `reminders.json` has a mailbox (the
sender), a due date `target`, a `span` (new due date after "Done"), a send time, `start` + up to 5 `steps`
("from N days before: every M days"), a template, recipients from the recipient list, optional escalation and
done-notification recipients.

* **When:** `Worker._reminders_if_due()` runs every `CHECK_EVERY` (60 s, not while paused) under `Worker._lock` and
  calls `ReminderService.run(now)`. `is_due()` is true if the reminder is active, inside its window
  (`days_left <= start`), the send time is reached, no failed attempt happened today, and at least `interval()`
  days passed since `last_sent`. So at most one mail per day; a downtime simply sends later that day.
* **How:** `send_one()` → `send()` validates, resolves the template (`resolve`) and customer (`with_customer`), and
  sends **one mail per recipient** (so `{username}` is personal) from the reminder's mailbox. Overdue by
  `escalate_after` days → escalation recipients are added with the prefix `⚠ Eskalation: `. Partial failures raise
  `PartialSend` (counts as sent). `_record()` reloads the file under `reminders.LOCK` and writes `last_sent`,
  `last_error`, `sent_count` and a history entry.
* **Done:** the web UI (`reminder_op`, op `done`) calls `mark_done()` (new target = today + span) and
  `send_done_notice()`.
* The daily **status mail** is checked from the same place (`_status_mail_if_due`), so it is also not sent while
  processing is paused.

## 5. Data and configuration

All runtime data lives in the directory of `config.yaml` (`/data` in Docker; `data/` is git-ignored):

| File | Written by | Notes |
|---|---|---|
| `config.yaml` | admin (by hand) | Graph credentials (`${ENV}` placeholders allowed), mailboxes, defaults |
| `settings.json` | web UI (`Config.write_overrides`) | Overrides `config.yaml` key by key (`folders`, `logging`, `executors` are merged); mode 600 |
| `.env` / environment | Docker | `MAILROUTER_*` variables – full list in the README and `.env.example` |
| `rules.json` + `backups/` | `rules.save_entries` | `{"version": 4, "rules": [...]}`; last 20 versions kept in `backups/` |
| `rule_history.jsonl` | `rule_history.record_diff` | every create/change/delete with the full rule |
| `search_regexes.json` | `search_regexes.save` | library regexes, part of the rules fingerprint |
| `reminders.json`, `reminder_templates.json`, `reminder_recipients.json`, `customers.json` | reminders UI / worker | all guarded by `reminders.LOCK` |
| `folder_cleanup.json` | clean-up UI / worker | |
| `dedup.json` | Deduplicate UI / worker | last runs per entry and history in the `meta` table |
| `users.json` | `users.UserStore` | password hashes, roles, mailboxes, theme |
| `access.txt` | access page or by hand | re-read within seconds, editable while stopped (lock-out recovery) |
| `.secret_key` | `create_app` | session signing key unless `MAILROUTER_SECRET_KEY` is set |
| `mailrouter_state.sqlite` (+ `-wal`, `-shm`) | `StateStore` | tables `messages`, `meta`, `rule_stats`, `action_log`, `run_log` |
| `mailrouter.log` | logging | rotated, read by the Logs page |
| `branding/` | settings page | logo / favicon |

Conventions:

* **Atomic writes:** every JSON file is written to a temp file in the same directory (`tempfile.mkstemp`) and
  swapped in with `os.replace`. Do the same for new files.
* **Locks:** `rules_lock` in `create_app` (rules), `reminders.LOCK` (all reminder files, also used by
  `customers.py`), `search_regexes.LOCK`, `rule_history.LOCK`, `UserStore._lock`, `Worker._lock` (runs).
  The worker and the web server are threads of one process, so in-process locks are enough. For
  read-modify-write always *reload inside the lock* (see `ReminderService._record`).
* **SQLite:** WAL mode; every thread uses its own `StateStore` (the web UI opens one per request in `store()` and
  closes it in `teardown_appcontext`; system checks and the Message Router check open their own).
  Schema changes are additive (`ALTER TABLE … ADD COLUMN` in `StateStore.__init__`). Small flags and timestamps go
  into the `meta` table (`get_meta` / `set_meta`).
* **Migrations** run on load (old German values in `rules.normalize_entry`, `ACTION_ALIASES`, `COLUMNS`; reminder
  format in `reminders.load`) and once at start (`__main__._migrate_rules`). Never break reading old files.
* `Config.load()` has side effects on module state: `branding.set_app_name`, `reminders.set_wording`,
  `reminders.set_default_instructions`, `branding.set_data_dir`.

## 6. Web UI

**App factory.** `create_app(config_path, worker=None, config_error=None, sso=None, access=None, notifier=None)`
creates the Flask app. Tests pass fakes for `sso`, `access`, `notifier` and the worker. Everything that needs
shared state (config, store, permission helpers, locks) is a closure inside `create_app`; `extras.register(app, h)`
receives the helpers it needs as a `SimpleNamespace` `h`. New routes that need these helpers can go into
`extras.py` (pass any missing helper through `h`).

**Request pipeline** (order matters):

1. `TrustedProxyMiddleware` – client IP / scheme from `X-Forwarded-*` only for `MAILROUTER_TRUSTED_PROXIES` (IPs, networks or host names; names resolved via DNS, refreshed after 60 s or when an unknown peer arrives).
2. `_access_list` (`before_request`, registered first) – `access.txt`; `/healthz` is exempt.
3. `_csrf` – every POST needs the session token in the `X-CSRF-Token` header (fetch) or form field `_csrf`.
   Templates use `{{ csrf }}`; `base.html` puts it in `<meta name="csrf-token">` for `app.js`.
4. The view decorator: `login_required`, `writer_required` (admin + power user) or `admin_required`
   (all built on `_guard`; `/api/…` gets JSON 401/403 instead of a redirect).
5. `_security_headers` (`after_request`) – `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, CSP
   `frame-ancestors 'none'; object-src 'none'; base-uri 'self'`.

**Users and permissions.** Three login paths: the built-in emergency admin (`MAILROUTER_WEB_USER` /
`MAILROUTER_WEB_PASSWORD[_HASH]`; a random password is logged if neither is set), local users in `users.json`
(only without SSO), and SSO users (`sso.py`, Entra groups map to roles). `current_user()` is re-read on every
request, so role and mailbox changes apply immediately; the session stores a password-version (`pwv`) so a password
change ends old sessions. Use the helpers, never check roles by hand:
`is_admin()`, `can_write()`, `can_see(mailbox)`, `can_edit(mailbox)`, `visible_mailboxes()`, `editable_mailboxes()`.

**Guards from 3.35** (keep them when touching these areas):

* `guard_rule()` – non-admins must choose a mailbox they may edit; Extra JSON may not add `inline` (executor command
  line) or a `from` outside their mailboxes; webhook/Teams URLs may not point into the internal network
  (`netguard.internal_target`). For everybody: `entry_regex_risks()` / `regexguard` refuse ReDoS-prone patterns.
* `guard_regex()` – only admins write own search regexes; others pick from the library.
* Login: lock-out per IP (10 / 10 min) and per user name (30 / 10 min), same timing for unknown names,
  `_next_url()` / `local_path()` allow only local redirects.
* Outbound HTTP: `allow_redirects=False`, error texts through `netguard.safe_error()` (no keys in the log).
* Cookies: HttpOnly, SameSite=Lax, Secure automatic on HTTPS (`_SessionInterface`, `MAILROUTER_COOKIE_SECURE`).
* Never put user-controlled text into inline JavaScript. Pass it via `data-` attributes (escaped by Jinja).

**Templates and `app.js`.** Server-rendered Jinja templates; `app.js` adds behaviour by delegated event listeners on
`data-` attributes, so templates contain no inline handlers. Examples: `data-confirm="…"` on a form /
`data-confirm-click="…"` on a button (confirmation dialog), `data-tabs` / `data-tab` / `data-panel-for` (tabs),
`data-field` (rule-form fields shown per ticked action), `data-table-search` / `data-table-filter` (list filters),
`data-rowmenu` (row buttons → small icon buttons, `ROW_ICONS` in app.js), `data-ph` / `data-ins` (placeholder chips). AJAX calls use `fetch` with
`X-CSRF-Token`. Short success messages are flashed with category `ok` and shown as fading notes. Static files are
cache-busted with `?v={{ version }}` – one more reason to bump the version.

## 7. Extending

**A new action**

1. New module in `mailrouter/actions/` with a `@register` class (`name`, `label`, `fields`, optional `validate`,
   `run(ctx)` that raises `ActionError` on failure and returns a log line). Template in the docstring of
   `actions/__init__.py`.
2. Import the module at the bottom of `actions/__init__.py`.
3. Rule fields: add them to `rules.new_entry`, `normalize_entry`, `COLUMNS` / `HEADERS` (Excel/CSV), the form in
   `web/templates/rule_form.html` (with `data-field`), and `_form_to_entry` in `web/__init__.py`. Per-action
   recipients/subject/message go into `rules.ACTION_TEXT_FIELDS` (+ `TEXT_DEFAULTS`).
4. If it sends something outwards, consider `LIMITED_ACTIONS` (rate limits), the loop header (`graph.loop_header`)
   for mails, and the SSRF guard in `guard_rule` for URLs.
5. Tests (see `tests/test_executor_action.py`, `tests/test_mailrouter.py`), README "Rules" section, user guide.

**A new placeholder** for rule actions: add the value in `templating.context_for()` and the name to
`templating.PLACEHOLDERS` (the form shows chips from that list; `app.js` previews use the same names). Reminder
placeholders are separate: `reminders.PLACEHOLDERS` / `SUBJECT_PLACEHOLDERS` / `DONE_PLACEHOLDERS` and
`reminders._values()`. All filling goes through `placeholder_fill.fill()` (`{name:max}` and `[[…]]` for free).

**A new setting**

1. A field in `Config` + parsing in `Config.load()` (with a validating helper like `_retention`), default in
   `config.example.yaml`.
2. The settings page: `web/templates/settings.html` and the POST branch of `settings()` in `web/__init__.py`, which
   validates and writes the key into `settings.json` via `Config.write_overrides()`. Settings that are read
   straight from the overrides (monitoring, Message Router) use their own `settings(overrides)` helper.
3. The worker picks it up at the next run (`reload_config`); things the worker caches (e.g. intervals) may need a
   `recheck_*()` call from the route.
4. Include it in backup/restore if it is a new *file* (`extras.backup_files`).

**A new rule field** (condition or option) touches: `Rule` dataclass, `new_entry`, `normalize_entry`,
`entry_to_rule` (validation → `problems`), `Rule.matches` (or `processor.mark_changes` for mail changes),
`COLUMNS`/`HEADERS` + `tools/create_rules_template.py`, `rule_form.html` + `_form_to_entry`, the list/summary in
`rules.html`, `rule_history.LABELS` (field names in the history), and `RULES_VERSION` + a `migrate_*` function if
existing files need converting. Detailed-mode conditions live in `normalize_condition` / `validate_condition` /
`evaluate_condition` / `describe_condition`.

## 8. Development workflow

* **Set-up (Windows):** `python -m venv .venv`, `.venv/Scripts/python -m pip install -r requirements.txt pytest`
  (pytest is not in `requirements.txt`). Always run Python as `.venv/Scripts/python` from the project root.
  Files are UTF-8 (German umlauts in the guide and some strings) – don't rewrite them with PowerShell
  `Get-Content`/`Set-Content`.
* **Tests:** `.venv/Scripts/python -m pytest -q`. Tests build configs in `tmp_path`, replace Graph with small fake
  classes, and use `create_app(...).test_client()` (see the `app` / `client` fixtures in `tests/test_web.py`);
  there is no `conftest.py`. Security regressions belong in `tests/test_security.py`.
* **Demo server:** `.venv/Scripts/python tools/demo_server.py data/demo` (or the `demo` entry in
  `.claude/launch.json`), then http://localhost:8080, `admin` / `demo`. `DemoGraph` replaces `GraphClient` and
  creates a few sample mails per run. Without an argument the data directory defaults to `/tmp/mailrouter-demo`.
* **User guide:** edit `docs/handbuch/Benutzerhandbuch.md`. For new screenshots back up `data/demo`, start the
  demo, run `.venv/Scripts/python tools/handbuch_screenshots.py [--only name,...]`, restore `data/demo`. Then
  `.venv/Scripts/python tools/build_handbuch.py [--pdf out.pdf]` (needs Microsoft Word) to rebuild
  `docs/Benutzerhandbuch.docx`. Update the guide with every user-visible change.
* **Versioning:** with *every* change bump `__version__` in `mailrouter/__init__.py` and add a section to
  `CHANGELOG.md` (newest on top, `## X.Y.Z – YYYY-MM-DD`): small change → patch, medium → minor, big → major.
  Commit messages start with the version (`3.35.1: …`).
* **Releases:** tag `vX.Y.Z` and create a GitHub release with the CHANGELOG section as notes
  (`gh release create vX.Y.Z --notes …`). `system_checks.py` reads the latest GitHub release to show the
  "update available" hint, so a release is what users see. The Docker image writes `BUILD_DATE` at build time.
