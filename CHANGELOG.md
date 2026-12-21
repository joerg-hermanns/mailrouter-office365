# Changelog

Version scheme: small change → last digit, medium change → middle digit, big change → first digit.

## 4.17.1 – 2026-12-21
- **Processed mails → Text:** shows the text of a mail exactly as the rules see it (the text version Outlook gives
  MailRouter, read live; tabs and carriage returns marked, with a Copy button) and – if the rule that handled it has
  a search regex – the values the regex finds in it, “no match” or the timeout. Helps when the regex test finds the
  values but `{regex-…}` stay empty in the actions: the sample in the test is often HTML or a copied mail, not the
  real text. Administrators and power users with edit rights on the mailbox.
- User guide (troubleshooting: regex test works, values empty), README and tests updated.

## 4.17.0 – 2026-12-21
- **Time limit for regexes:** every regex that runs on a mail – search regex (also from the regex library), `re:`
  senders, keywords and attachment names, value keywords – is stopped after 2 s. It then counts as "no match" (its
  `{regex-…}` values stay empty), the mail is processed further (e.g. by the next rule) and *Processed mails* shows
  “regular expression stopped after 2 s …” at the mail; the log has it as an error. Before, a regex with
  catastrophic backtracking (e.g. many `.*?` in a row with `(?s)`, on a mail where a later part is missing) kept the
  worker at 100 % CPU and stopped the processing of all mailboxes. New dependency: `regex` (rebuild the image).
- **Regex test warns about slow patterns:** *Test* shows **slow** if a pattern is fast on the sample but takes over
  1 s when the sample is cut off (75 / 50 / 25 %, as if a later part were missing) – with the hint to use atomic
  groups `(?>…)`. A pattern that already takes over 2 s on the sample is reported as “Too slow”.
- **First run only after one interval:** after a start the worker waits `poll_interval_seconds` before it reads the
  mailboxes – time to switch off a rule that causes trouble. *Run now* still runs at once.
- User guide, README, ARCHITECTURE and tests updated (new `tests/test_saferegex.py`).

## 4.16.1 – 2026-12-21
- *Processed mails*: the column *Rule → folder* gets more room (30 % of the table, at least 200 px; was squeezed to
  140–220 px while *Mail* took the rest) and a long folder only wraps where it does not fit. User guide picture 09.

## 4.16.0 – 2026-12-21
- **Note per rule:** new optional field *Note* in the step *General* (up to 2000 characters, line breaks kept), e.g.
  what the rule is for or who asked for it. Part of the JSON export; an Excel/CSV import reads the column *Note*
  (also *Bemerkung*, *Remark*, *Comment*); in the rule history and found by the search of the rule list.
- **Rule list without the condition:** the column *Condition* is replaced by *Note* – the list stays readable even
  with many sub-rules. Senders, keywords and labels are still found by the search; the condition is shown in the rule.
- User guide, README and tests updated (pictures 03, 05 and 30).

## 4.15.1 – 2026-12-21
- The own target folder of a sub-rule is chosen with the **same folder picker** as *Then: file the mail*: the
  folders of the mailbox in a list, *+ New folder …* with the folder it goes under, “– the folder of the rule –”
  for none (was a text field with suggestions). Switching the mailbox resets it like the target folder of the rule.
- User guide picture 32 updated.

## 4.15.0 – 2026-12-21
- **Own target folder per sub-rule:** in a detailed rule every sub-rule has the optional field *Target folder on
  success* (with the folders of the mailbox as suggestions; a new folder is created on first use). If the sub-rule
  matches, the mail goes there instead of the target folder of the rule; empty = the rule's folder as before. With
  several matching sub-rules the first one with a folder counts. Hidden and not used while the rule deletes.
- Inbox check, *Test a sample mail*, the simulation (dry run) and `test-rule` show that folder; the rule list shows
  it at the sub-rule (“→ folder”) and “+ own folders of sub-rules” in the target column; the folded sub-rule shows
  it in its summary.
- User guide, README and tests updated (pictures 30 and 32).

## 4.14.0 – 2026-12-21
- **Default texts as real text:** switching an action on in a rule fills its empty *Subject* / *Message* fields
  with the default text – to be changed instead of typed anew (before, it was only a grey suggestion). The same for
  the alert texts of the watch and the “back again” texts.
- New **Settings → Default texts** (administrators): subject and message of send_mail, forward, reply, teams,
  webhook, executor and messagerouter and the watch texts, all placeholders allowed; a changed text shows the
  built-in one below it, *Reset to built-in texts* restores them. Stored in `settings.json` (`text_defaults`, only
  what differs). Existing rules keep their texts.
- An empty field at run time uses the current default (Teams title and text, send_mail message, Message Router
  title, watch texts); the optional texts stay empty as before. *send_mail* now has the built-in subject
  “New mail: {subject}” as its default.
- User guide (*Standardtexte der Aktionen*, new picture 33), README and tests updated.

## 4.13.0 – 2026-12-21
- **Label per sub-rule** for all actions: the field *Watch label* of 4.12 is now **Label** and always available. New
  placeholder **`{match_label}`** in every action (send mail, forward, reply, Teams, webhook, executor,
  MessageRouter): the labels of the sub-rules that matched the mail, comma-separated; empty for a simple rule – so
  `OK[[: {match_label}]]` leaves the part out. Teams shows it as *Label*, webhook and executor send `match_label`.
- `{watch_label}` was removed – use `{match_label}`. Stored labels of 4.12 are taken over automatically; the default
  watch texts now read “No mail for 31 h: Backups – ACME file server”.
- Watch: sub-rules with the same label count together (one customer, several sender addresses) – they only need the
  same own hours.
- Condition editor: the label is the **heading** of the sub-rule; a click on it folds the sub-rule to one line (label
  and a short summary), *Collapse all* / *Expand all*; with more than 3 sub-rules they start folded. (Up to 50
  sub-rules since 4.12.0.)
- **Processed mails** shows the label next to the rule and finds it in the search; log and run details name it.
- User guide, README and tests updated (picture 32 new).

## 4.12.2 – 2026-12-21
- Docker image now based on **Python 3.14** (`python:3.14-slim`, was 3.12): longer support (security fixes until
  2030) and a slightly faster runtime. No change to data or configuration; the start line of the log shows the new
  Python version. The test suite already ran on Python 3.14.

## 4.12.1 – 2026-12-21
- Fix: `/api/prtg`, `/api/health` and the PRTG push failed with HTTP 500 (*'str' object has no attribute 'error'*)
  while the background service was running and mails had been processed – the new channel *Time since last mail*
  (4.11.0) overwrote the last run that the health check reads afterwards. Test added.

## 4.12.0 – 2026-12-21
- **Watch per sub-rule:** many customer systems in one rule. In a *detailed* rule every sub-rule gets the fields
  **Watch label** (e.g. “ACME – file server”) and **Own hours** (empty = the rule's *Alert after*), shown while the
  watch is on. Every sub-rule with a label is watched on its own: own alarm, repeat and “back again”. Without labels
  the rule is watched as a whole, as before; labels must be unique per rule.
- New placeholder `{watch_label}` – the label of the sub-rule, else the rule name; the default texts use it. Teams
  shows it as *Watched*, the webhook sends it as `label`.
- Rule list: names the systems without mail (“no mail: ACME – file server (31 h)”), shows the labels at the
  sub-rules and finds them in the search; dashboard: one row per system in alarm; PRTG *Watch alarms* counts systems.
- A detailed rule may now have up to **50** sub-rules (was 20).
- User guide (*Viele Systeme in einer Regel*, new picture 32), README and tests updated.

## 4.11.0 – 2026-12-21
- **Watch** – a rule can now also report that its mails **stop coming** (e.g. the nightly “[Success]” mail of the
  backup). New step *Watch* in the rule form, off by default: *Alert after* N hours without a matching mail, *Repeat
  every* M hours (0 = once), optional weekdays and time window for the alerts (a due alert waits for the window), the
  alert actions send mail, Teams, webhook, executor and Message Router with their own fields and texts, and an
  optional *“back again”* message over the same channels when the next mail arrives. Placeholders `{rule}`,
  `{mailbox}`, `{last_seen}`, `{silent_hours}`, `{threshold}`.
- The watch starts with the first mail after switching it on and counts from the **received time** of the newest
  mail, so mails processed late cause no false alarm. MailRouter's own problems win: no check for a mailbox that could
  not be read or still has unprocessed mails, none while paused, and the time before a restart floor counts as seen.
  Failed alert channels are retried after 15 minutes; every alert is logged as a warning.
- Rule list: *last mail 3 h ago*, *waiting for the first mail* or, in red, *no mail for 31 h* under the rule name, and
  the filters *with watch* / *watch: no mail for too long*. Dashboard: tile *Watch* with the rules in alarm.
- PRTG: new channels **Time since last mail** (seconds since MailRouter last finished a mail, any mailbox) and
  **Watch alarms** – without limits, they never change *Health*.
- User guide (new step *Watch* with the backup example and the note that only the first matching rule counts, new
  pictures 29–31), README and tests updated.

## 4.10.0 – 2026-12-20
- `MAILROUTER_TRUSTED_PROXIES` also takes **host names**, e.g. the container name of the reverse proxy
  (`MAILROUTER_TRUSTED_PROXIES=caddy`). Names are resolved through Docker's internal DNS, again every 60 s and right
  away when an unknown address sends a request (at most every 10 s) – a proxy with a new IP after a restart keeps
  working. On a DNS error the last addresses stay valid; the log shows what a name resolves to and when it changes.
- The proxy line in the log shows the container name, and the recommended entry for `.env` is the container name
  when Docker's DNS knows it (checked by resolving it back), otherwise the IP.
- README, SECURITY, `.env.example` and tests updated.

## 4.9.0 – 2026-12-20
- Log: names the reverse proxy the requests come through – once per proxy address, with its first request:
  *Requests arrive via the proxy 172.20.0.5 (client address from its X-Forwarded-For header: 203.0.113.9).*
  While `MAILROUTER_TRUSTED_PROXIES` is not set, a warning gives the entry to copy into `.env`. A proxy header from
  an untrusted address is reported as well (*Proxy header … ignored*), with the entry that would trust it. At most
  1,000 addresses are remembered, so faked headers cannot flood the log.
- README and `.env.example` updated.

## 4.8.1 – 2026-12-20
- Fix: lists (e.g. Deduplicate) showed a horizontal scrollbar under every mailbox, because the row icons were allowed
  to wrap and their column then got only its minimum width. The icons now stay in one row; only in narrow windows
  (up to 1280 px) they wrap to two rows.

## 4.8.0 – 2026-12-20
- All lists: the actions of a row are small **icon buttons** at the end of the row instead of a **⋯** menu (edit,
  enable/disable, run now, preview, duplicate, send now, process again, test, delete); the tooltip says what each one
  does, delete still asks first. The main button of a row (*Preview*, *Done*, *Open*) stays a text button.
- **Clean-up:** new folder entries start **inactive**, like new deduplicate entries – check them with *Preview*,
  then switch them on. Existing entries keep their state.
- User guide: icon table, the inactive start is highlighted for Clean-up and Deduplicate; README updated.

## 4.7.1 – 2026-12-20
- Deduplicate: new entries start **inactive** (checkbox *active* not ticked) – for safety: check the preview first,
  then switch the entry on. Existing entries keep their state.

## 4.7.0 – 2026-12-20
- Deduplicate: new checkbox **include all subfolders** – every folder below the folder to check is deduplicated as
  well, each folder on its own. The duplicates of all of them go to the one target folder; that folder (and anything
  below it) is never checked itself, also when it lies inside the folder to check. The list shows *+ subfolders*,
  the preview names the folder of every group, the result says in how many folders it looked.
- Graph: `list_subfolders()` – all folders below a folder with their relative paths.
- User guide, README and tests updated.

## 4.6.0 – 2026-12-20
- Deduplicate form: choosing another **folder to check** sets **move duplicates to** to `<folder>/Duplicates`
  (can still be changed afterwards).
- New in *Settings → Processing*: **Deduplicate – defaults for new entries** – name of the duplicates subfolder,
  similarity, time window in days and mails to keep (stored in `settings.json` as `dedup_defaults`, with *Reset to
  built-in values*). Existing entries keep their values.
- User guide: defaults described, new picture; README updated.

## 4.5.0 – 2026-12-20
- Folder pickers (rule form, clean-up, deduplicate) show the **real names** of Inbox, Archive, Sent Items … in the
  language of each mailbox, read from Graph – *Posteingang* in a German mailbox. Saved paths like `Inbox/Invoices` are
  shown as `Posteingang/Invoices` (same folder) instead of "does not exist yet – will be created"; defaults such as
  *Inbox* / *Inbox/Duplicates* follow the mailbox too. Folder lists per mailbox in the settings already did.
- **+ New folder …** now asks *under which folder* the new one goes (default: the inbox) and only for its name.
- Same-folder checks (clean-up, deduplicate) treat *Inbox* and *Posteingang* as the same folder.
- Settings: note that the English names work in every mailbox language. Demo: the support mailbox is German.
- User guide: new picture *Neuer Ordner*, README updated.

## 4.4.0 – 2026-12-20
- New: **Mail-Rules → Deduplicate** – keeps only the newest mails of similar mails in a folder and moves the others
  to a target folder (e.g. *Inbox/Duplicates*, created if missing); nothing is deleted, the read state is not touched.
  Entries per mailbox and folder, grouped and numbered like the clean-up: similarity in % (only mails of the same
  sender; dates, times, numbers, ids and links do not count; subject 40 %, text 60 %), how many of the newest mails
  of a group stay, time window in days and an own interval in minutes. Runs right after a mailbox run; mails the
  rules have not finished are left alone. **Preview** shows the groups and can try another similarity without saving
  it (*Use … % for this entry* takes it over), **▶ Run now** runs one entry at once, *Recent runs* shows the last
  results. Administrators everything, power users for their mailboxes, read-only users see entries and preview.
- Graph: moving many mails uses JSON batching (20 per request, retries on throttling) like deleting.
- Stored in `data/dedup.json`, part of the backup. Demo: sample entries and repeated status mails.
- User guide: new chapter *Doppelte Mails wegräumen* with three screenshots; README and ARCHITECTURE updated.

## 4.3.1 – 2026-12-20
- Rule form: the explanation of the placeholders (`{regex-…}`, `{body:512}`, `[[ … ]]`) is no longer a paragraph at
  the end of the step but folds out with the **i** at the end of every *Insert* bar.

## 4.3.0 – 2026-12-20
- Rules: the action **move** is gone – a rule may now have **no action**, then the mail is only filed (target folder,
  *Mark as read* …), exactly what *move* did. Existing rules, Excel/CSV and JSON imports with `move` keep working:
  `move` is simply dropped when a rule is read, no migration needed. The rule list shows such rules as
  *Only file (no action)* (also in the Actions filter).
- Rule form: the clickable placeholders (`{subject}`, `{regex-…}`, `[[ … ]]` …) are now a bar **Insert** right under
  the fields of every switched-on action – no more scrolling to the end of the step. A click inserts into the field of
  that action used last (otherwise at the end of its text).
- User guide, README, rules template updated.

## 4.2.0 – 2026-12-20
- Rule form: the step **Folders** is gone – its settings (target folder, *Mark as read*, categories, flag, importance,
  error folder) are now the block **Then: file the mail** at the end of the step **Actions**, because they belong to
  every action, not only to *move*. The form has one step less; the step summary of *Actions* shows the actions and
  the target folder. The note under *move* links to the block.
- User guide: section *Then: file the mail* with a new screenshot, steps renumbered.

## 4.1.1 – 2026-12-20
- Rule form: the action **move** now shows where its settings are – target folder, *Mark as read*, categories, flag
  and importance are in the step **Folders**; the link jumps there.

## 3.35.4 – 2026-12-20
The MailRouter Executor also runs on Linux (since executor 1.6.0) – texts updated, no change in behaviour.
- Action label *Run a command on a MailRouter Executor (Windows / Linux)*; the Executors page, the executor form,
  README (section *Run commands on Windows or Linux*, the old link still works), user guide, `config.example.yaml`
  and the rules template no longer say "Windows" only.

## 3.35.3 – 2026-12-20
Fixes for what turned up while commenting the code.
- **Process again** goes back only to a page of MailRouter (the Referer of another site is ignored); an unknown mail
  gives 404 instead of being "requeued" without a mailbox check.
- `/api/folders` and `/api/message-sender` check the mailbox permission first – users no longer learn which
  mailboxes are configured.
- PRTG: a failed push no longer writes the sensor token to the log or the settings page.
- Message Router pop-ups with an own text: values from the mail (subject, sender …) can no longer add formatting
  (`**bold**`, `[red]`, headings) – they are shown as plain text.
- No more server errors or start failures for `?page=abc`, a non-numeric `MAILROUTER_PROXY_HOPS`, an invalid log
  level in the settings form or a `Retry-After` date from Microsoft Graph (the wait is also capped at 2 minutes).
- A mail without a matching rule whose move to the "unmatched" folder failed is now retried in the next run.
- Deleting a mail recipient also removes it as escalation and done-notification recipient of all reminders.
- Reminder preview uses the same visibility as the reminder list (recipients included); the log line when saving
  a reminder lists the real recipients.
- Placeholder buttons outside a button bar no longer cause a script error.
- `tools/create_rules_template.py` lists the Message Router and executor actions; `tools/handbuch_screenshots.py`
  no longer adds a second demo customer on every run.

## 3.35.2 – 2026-12-20
Documentation and code comments – no change in behaviour.
- Source code: every module explains its role, data and callers; docstrings for classes, functions and routes
  (with who may call each route); section headers in long files; outdated comments corrected.
- New developer guide `docs/ARCHITECTURE.md`: runtime, module map, life of a mail, reminders, data files, web UI and
  security, how to extend (actions, placeholders, settings, rule fields), development workflow.
- README checked against the code: corrected port/LAN exposure, Docker network `backend`, login lock-out, `/healthz`,
  roles and menus; new quick start, configuration reference (all environment variables, `config.yaml`, data files,
  HTTP endpoints), Extra JSON keys per action and all command-line commands. `.env.example` and
  `config.example.yaml` list every supported setting; SECURITY.md has a hardening checklist.
- User guide checked against the UI and extended: search and filters, history/restore, export/import, simulation,
  logs, reminder import, Done and history; chapter "Für Administratoren"; more FAQ and glossary entries; four new
  screenshots, all others retaken.

## 3.35.1 – 2026-12-19
- PRTG: the sensor message is only the state `0` / `1` / `2` instead of a long text; what is wrong is still listed
  by `/api/health`, the dashboard and the log.

## 3.35.0 – 2026-12-17
Security fixes from a review of the whole project.
- **Rules in foreign mailboxes:** a power user could put several mailboxes into the mailbox field of a request (or
  an import file) and so create a rule in a mailbox not assigned to them; a rule saved without a mailbox was spread
  into all mailboxes at the next start. Now one mailbox per rule, checked for every one; non-administrators must
  choose a mailbox; only rule files from before 3.2 still get "no mailbox = all mailboxes".
- **Extra JSON:** the search regex can no longer be set there (only administrators write regexes). Non-administrators
  may not set an own executor command line (`inline`) or a sender (`from`) outside their own mailboxes.
- **Stalling patterns (ReDoS):** patterns with nested repetitions like `(a+)+` are refused when a rule, a library
  regex or a regex test is saved or run – for everybody. Rules saved before keep running. The regex test is only
  available to administrators and power users.
- **Webhooks / Teams:** non-administrators can no longer use addresses in the own network (private, loopback,
  link-local such as 169.254.169.254); redirects are not followed; error texts no longer contain the URL (webhook
  keys could end up in the log).
- **XSS:** rule and user names are no longer put into inline JavaScript (delete confirmation) – a name with `'`
  could run script in an administrator's browser.
- **Login:** no redirect to other sites after the login (`?next=/\evil.com`); a user name is locked after 30 failed
  logins in 10 minutes, whatever the IP; unknown user names take as long as known ones; sessions of the built-in
  administrator end when its password changes.
- **Cookies and headers:** the session cookie gets the Secure flag automatically when the page is opened via HTTPS
  (`MAILROUTER_COOKIE_SECURE` empty = automatic, 1 = always, 0 = never); every page sends `X-Frame-Options`,
  `X-Content-Type-Options`, `Referrer-Policy` and a CSP against framing.
- **Proxy:** a warning at start when `MAILROUTER_TRUSTED_PROXIES` is not set (with the default, clients that reach
  the published port directly could fake their IP and get past the access list); README and `.env.example`
  explain how to set the proxy address.
- **Mails:** *send_mail* with `"html": true` inserts values from the received mail as text, not as HTML; *reply*
  does not answer automatic mails (out-of-office notes, bounces, newsletters, mailing lists, noreply senders).
- **Reminders:** the preview, saving and the import no longer give access to customers (and their contact person)
  that are not available to the user.
- **Limits:** backup restore refuses archives over 200 MB unpacked; the Excel import stops reading after the row
  limit; `/api/logs?lines=` is limited; settings.json is only readable by the owner.
- Minimum versions of requests, Flask, waitress and cryptography raised past known vulnerabilities.

## 3.34.0 – 2026-12-16
- New: text only with a value – `[[Phone: {customer_phone}]]` shows the part only if every placeholder in it has a
  value; otherwise it is left out completely (a part on a line of its own with the line, so no empty lines remain).
  Everywhere placeholders work: reminder templates, instructions, subjects, done notification and the texts of the
  rule actions. Parts can be nested; `[[…]]` without a placeholder stays unchanged (e.g. JSON in a webhook text).
- The new button **[[ … ]]** next to the placeholders wraps the selected text (rule form, reminder form, templates).
- Template preview: example values for the contact person of the customer as well.
- User guide: section *Text nur bei vorhandenem Wert*, screenshots of the placeholder buttons updated.

## 3.33.5 – 2026-12-16
- Fix: the mail preview (reminders, templates) showed two close buttons (✕), slightly apart. Every dialog gets its
  ✕ from the page script; a test now makes sure no dialog template brings its own.

## 3.33.4 – 2026-12-15
- User guide: sharp screenshots (double pixel density, cut to the part of the page that matters) shown in the full
  text width and no longer distorted; every chapter and every section starts on a new page (40 pages).
- New: `tools/handbuch_screenshots.py` takes all screenshots of the guide from the running demo (Microsoft Edge
  headless) – rerun it after UI changes, then `tools/build_handbuch.py`.

## 3.33.3 – 2026-12-15
- Fix: the dialog *Test a sample mail* on the rules page showed two close buttons (✕).
- Reminders: the list says *Interval* instead of *Time span*, and the help of `{span}` / `{target}` speaks of the
  normal interval (as the form since 3.32.0).
- New: user guide in German for new users – `docs/Benutzerhandbuch.docx` (Word, 28 pages, table of contents,
  20 screenshots). Source: `docs/handbuch/Benutzerhandbuch.md` and `docs/handbuch/img/`; build it with
  `.venv/Scripts/python tools/build_handbuch.py` (Windows with Microsoft Word).

## 3.33.2 – 2026-12-15
- Reminders: the calendar export (.ics) contains exactly the reminders shown – search, state, customer and mailbox
  filters apply (before: all reminders of the selected mailboxes). Without a filter it still exports all; disabled
  reminders stay out as before.

## 3.33.1 – 2026-12-15
- Fix: the number of reminders in the customer list opened the reminders page without filter. It now shows the
  reminders of that customer (customer filter set, in all mailboxes, other filters cleared).

## 3.33.0 – 2026-12-15
- Reminders: **✉ Send now** – also in the reminder form (save bar), not only in the list; in the list it is a visible
  button again instead of hiding in the **⋯** menu. Sends the reminder mail to its recipients right away, without
  waiting for the schedule; from the form it returns to the form.
- Reminders: **recipients see their reminders.** A user whose user name is an e-mail address (Microsoft accounts: the
  UPN) sees all reminders where this address is a recipient (reminder or escalation recipient), even without access
  to the mailbox – read-only, marked *read-only* / *you are a recipient*. They can mark the task as **Done**; changing,
  sending, disabling and deleting stay with the editors. The calendar file (.ics) includes these reminders too.

## 3.32.0 – 2026-12-15
- Reminders: **due date and interval are independent.** The field *Time span* is now *Normal interval* (days) – how
  often the task is normally due. Moving the due date no longer overwrites it with the days left; *Done* sets the next
  due date to the day of *Done* + interval. Check the interval of existing reminders once: where the due date was
  changed in the form, it may still hold the days left from back then.
- Reminders: new section **Done notification** – recipients from the recipient list, an editable subject and text with
  placeholders (`{done_by}`, `{done_at}`, `{old_target}`, `{old_status}`, `{target}`, `{name}`, `{customer}`, `{link}` …).
  When somebody presses *Done*, they get a mail from the reminder's mailbox; the result is shown and kept in the
  history.
- Customers: contact person with last name, first name, position in the company, phone, mobile and e-mail address
  (shown in the list, searchable). New placeholders for reminder texts, templates and instructions:
  `{customer_lastname}`, `{customer_firstname}`, `{customer_position}`, `{customer_phone}`, `{customer_mobile}`,
  `{customer_email}`. After adding a customer the edit page opens to enter the contact person.

## 3.31.4 – 2026-12-15
- Fix: the drop-downs of the filter line (e.g. *Actions ▾* on the rules page) opened to the right and were cut off at
  the edge of the window. Drop-downs and menus now open to the left when there is no room on the right.
- Rules page: *⟳ Reprocess inbox …* is a button of its own again, next to *Simulate* (administrators), instead of
  being in the **⋯** menu.

## 3.31.3 – 2026-12-14
- Log file and console output without emoji or typographic symbols: the processing lines say *OK*, *FAILED*, *LIMIT*,
  *deleted: moved to 'Deleted Items'*, *deleted permanently* and *moved to '…'* instead of ✓ ✗ ⏸ 🗑 →. Symbols inside
  subjects, names or folders are written as plain text too (– → … “” become - -> ... ", emoji are left out); letters
  such as ä ö ü é stay. Older lines in the log file are not changed.

## 3.31.2 – 2026-12-14
- Fix: in *Inbox check* a click on the **i** of a row (sender details) did nothing when it hit the icon itself.
  Icons inside buttons no longer catch the click anywhere in the app.

## 3.31.1 – 2026-12-14
- *Processed mails* in the new look: search, state and mailbox in one filter line (state and mailbox apply at once),
  the active filters as removable chips, rows with the sender's initial, date and time on two lines, rule and target
  folder in one column. *Open ↗* stays in the row, *Link test* and *Process again* are in its **⋯** menu.
- *Inbox check* in the new look: mailbox, number of mails and *Refresh* in the filter line, plus a quick search over the
  listed mails; the counts per tab and state are chips that show only those mails when clicked (click again for all).
  Mailbox, source folder and start date in one line; *Sender details* is the **i** button of each row.

## 3.31.0 – 2026-12-14
**New look, step 3: settings, dashboard and all other pages**
- Settings: the sections (*General*, *Processing*, *Notifications*, *Reminder defaults*, *Monitoring*, *Message Router*,
  *Backup*) are a menu with icons on the left instead of tabs above (on small screens they stay a row above).
- Dashboard: one status line (service, next run, interval, mailboxes) and three tiles – *Processed*, *Errors*,
  *No matching rule* – each with the last 7 days compared with the 7 days before inside the tile; the separate
  *This week* row is gone (*Actions run* is in the first tile).
- Reminders: the form shows one step at a time like the rule form (*Reminder*, *Due date*, *Message*, *Sending*,
  *Escalation*, *Done*, *History*; *Show all sections* shows the long form). The list has the filter line with
  *Mailboxes ▾* and removable filter chips, a state dot per row and a **⋯** menu (*Send now*, *Disable*, *Delete*);
  *✓ Done* stays visible.
- Clean-up, customers, mail recipients, templates, regex library, executors and users: same filter line and **⋯** menu
  per row (*Preview*, *Run now*, *Disable*, *Remove* …). *Off* / *On* buttons are now called *Disable* / *Enable*.
- All forms: long help texts behind a small **i**; the save bar stays at the bottom and shows *Unsaved changes*.
- All dialogs (import, test a sample mail, reprocess, preview …): rounded with shadow, a ✕ in the corner, a click beside
  the dialog closes it, buttons in a footer.
- Confirmations (“… saved.”, “… disabled.”) appear for a few seconds at the bottom right instead of above the page;
  warnings and errors stay on the page.
- Rule form and regex library: *Try it on a sample text* is always shown (no longer folded).

## 3.30.0 – 2026-12-14
**New look, step 2: rule form in steps, tidier rule list**
- Rule form: one step at a time – *General*, *Condition*, *Search regex*, *Actions*, *Folders*, *Advanced*, *History* on
  the left, each with a short note of what it holds (mailbox, number of senders / keywords, chosen actions, target
  folder …); *‹ Back* / *Next step ›* in the save bar. *Show all sections* (remembered in the browser) shows the long form
  again. Saving always saves all steps; an empty required field opens its step.
- *What this rule does* stays beside the form on wide screens (above it on smaller ones) and updates while typing.
- Long help texts below the fields are folded behind a small **i** next to the field name.
- Actions as cards with icon, readable name and switch; the settings of a switched-on action (recipients, subject,
  message, limit) open right below it instead of in tabs.
- Rule list: search, state, **Mailboxes ▾** and **Actions ▾** in one line; active filters as chips that can be removed
  one by one (*Clear all*). Each rule has a state dot (active / disabled / problems), its actions as icons (name on
  hover) and a **⋯** menu (*Edit*, *Enable / Disable*, *Duplicate*, *Delete*). *Test a sample mail* moved into the **⋯**
  menu of the page and opens as a dialog.

## 3.29.0 – 2026-12-14
**New look, step 1: side menu and slim top bar**
- The menu is now a side menu on the left, grouped (Mail-Rules, Mail-Reminders, App-Settings) and with an icon per
  page; the current page is highlighted. On small screens it is hidden and opens with ☰ (closes with a click beside
  it or Escape).
- Slim top bar: page title, state of the background service for administrators (*Active · next run …*, *Paused*,
  *Service stopped* – a click opens the dashboard), appearance button and a user menu (*Change password*, *Log out*).
- Fewer buttons in the page heads: on the rules page *Simulate* and *+ New rule* stay, *History*, *Export*, *Import*,
  *Reload folders* and *Reprocess inbox* moved into a **⋯** menu; on the dashboard *Pause* and *Run now* stay, *Dry run*,
  *Reload folders* and *Reprocess inbox* moved into **⋯**.
- Small polish: rounder cards, larger page headings, more space around the content. The version is shown below the
  name in the side menu (the footer is only on the login page now).

## 3.28.1 – 2026-12-14
- Rules and reminders list: the filter (search text, state / tag, customer, actions and any / all) stays when a rule is
  opened and you come back – kept for the browser tab, like the mailbox selection already was.

## 3.28.0 – 2026-12-14
- Rule form: the variables listed in the hints are clickable – a click inserts `{name}=` (keyword lists, on its own
  line in the last used keywords field, or the visible one) or `{regex-name}` (placeholder line of the actions) at the
  cursor of the last used text field. The built-in placeholders of that line (`{subject}`, `{sender}` …) are
  clickable the same way. Without a text field to insert into, the button briefly flags it.

## 3.27.1 – 2026-12-14
- Rule form: the keyword hint below the keywords field now lists all variables of the search regex (not only in the
  collapsed help), and its examples take the variables in turn (1st example the 1st variable, 2nd the 2nd …) instead
  of always the first one.

## 3.27.0 – 2026-12-14
- Rule form: the "variables" of the chosen search regex – its named groups `(?P<name>…)` – are shown as clickable chips below the keywords (also in every sub-rule of a detailed rule); a click
  inserts `{name}=` on its own line at the cursor. The examples in the keyword hints use the first variable, the help
  and the placeholder line of the actions list all of them. Everything follows at once when the pattern is changed or
  another regex (library / own / none) is chosen.
- **Removed: the numbered placeholders `{searchregex1}` … `{searchregex9}`.** Only named groups `(?P<name>…)` of the
  search regex give values (`{regex-name}`, keywords `{name}=…`). A rule that still uses a numbered placeholder (in a
  text, recipient, extra JSON or keyword) shows an error and is skipped until it is changed to a named group – so the
  placeholder is never sent as text. *Try it on a sample text* shows the named groups only.

## 3.26.1 – 2026-12-14
- Rule form: the search regex has its own section between *Condition* and *Actions* and is always visible – before it
  was a tab of the action settings and only shown for actions with a text (e.g. not with *delete* alone).

## 3.26.0 – 2026-12-14
**Keywords with values of the search regex**
- A keyword `{name}=value` compares a value found by the rule's search regex (own or from the library) – a named
  group (`{username}` or `{regex-username}`) or `{searchregex1}` … `{searchregex9}`. Variants: `!=` not equal,
  `*` / `?` wildcards, `re:` regular expression, `"…"` literal (no wildcards, `;` allowed), `{name}=` nothing found,
  `{name}!=` something found.
- Not case-sensitive; spaces at both ends are ignored and several spaces count as one – spaces and special characters
  are part of the value. Works with OR / AND and in the sub-rules of detailed rules; the search regex runs only when
  such a keyword is checked (once per mail).
- Saving checks that the name exists in the search regex (and that a search regex is set). Help with examples in the
  rule form below the keywords.

## 3.25.0 – 2026-12-13
**Regex library**
- New page *Mail-Rules → Regex library* (administrators): search regexes with name, description and who may use them
  (all users or chosen users), with the sample test of the rule form, *Duplicate* and the list of rules using a regex.
- Rule form: *Search regex* is now a choice – none, a library regex (pattern shown read-only, description below) or,
  for administrators, an own regex for this rule (*save in the library …* opens a new library entry with it).
- Only administrators write search regexes: other users choose from the library regexes available to them; an own
  regex set by an administrator stays unchanged when they save the rule; imports by them drop own regexes and library
  regexes not available to them (with a notice).
- A library regex applies with its current pattern to all its rules from the next run; a regex still in use cannot
  be deleted. Stored in `search_regexes.json` (part of the backup); rules keep the reference in `search_regex_id`.
- Fix: the display time of the Message Router action (default 0) no longer shows up under *not used* in every rule.

## 3.24.0 – 2026-12-12
- Rules list: new filter row **Actions** – one checkbox per action used in the rules (with the number of rules).
  Ticked actions show only the rules that have *any* of them, or – switchable – *all* of them; *clear* removes the
  filter. Works together with the mailbox selection, the search and the state filter.

## 3.23.1 – 2026-12-12
- *Settings → Message Router*: new option **Ignore send errors** – a pop-up that cannot be sent (server not
  reachable, not approved, unknown recipient, switched off) is only logged as an error; the mail is processed further
  instead of going to the error folder.

## 3.23.0 – 2026-12-12
**New action: pop-up via Message Router**
- Rules can show a pop-up window to logged-on Windows users through a
  [Message Router](https://github.com/joerg-hermanns/message-router) server: recipients (UPNs / `@groups`), title,
  text (empty = the text of the mail unchanged, own text with formatting), severity and display time. Rate limits work
  like for the other actions.
- MailRouter speaks the Message Router protocol itself (UDP, ECDH P-256, AES-256-GCM) – no executor needed. It
  registers as a sender; the Message Router administrator approves it once.
- *Settings → Message Router*: server, port, sender name, name shown in the pop-up, server fingerprint (remembered at
  the first connection), *Save and check now*, *New key*. The state (reachable, waiting for approval, approved, error)
  is shown there and on the dashboard, checked every 5 minutes and reported to PRTG as a warning if not ok.
- The sender key (`messagerouter_sender.key`) is part of the backup. New dependency `cryptography` (already installed
  with msal) – rebuild the image.

## 3.22.0 – 2026-12-12
**Dashboard: runs, system state, client secret expiry, update notice**
- *Runs & Microsoft Graph*: runs of the last 24 hours with average and longest duration, Graph throttling (HTTP 429,
  counted per run) and failed runs; bar per hour (orange = throttled, red = failed). Stored per run in the state
  database (table `run_log`, 30 days).
- *System*: version and update state, expiry of the client secret, size and age of the processing history, last
  history clean-up, automatic copies of the rules file, last backup downloaded (with download link).
- **Client secret expiry:** read once a day from Entra ID (optional permission `Application.Read.All`; the secret in use
  is found by its first characters) or entered under *Settings → Monitoring → 4 · Client secret & updates*. Banner on
  the dashboard and PRTG warning within the warning time (default 30 days), error after the date.
- **Update notice:** once a day the latest release is read from the public GitHub release list (anonymous; can be
  switched off in the same place).
- Both checks run in their own thread, the first time one minute after the start, then every 24 hours; saving the
  settings runs them again right away.

## 3.21.0 – 2026-12-12
**Dashboard: statistics widgets**
- *This week*: rule hits, errors, mails without a rule and actions run in the last 7 days, compared with the 7 days
  before (arrow and percentage).
- *Results*: stacked bar of moved / deleted / no rule / loop ignored / failed for 24 hours and 7 days.
- *Top rules*: the 10 rules with the most hits in 30 days, with 7-day count, failures and a 14-day trend.
- *Problem rules*: rules with failed runs in 30 days, highest error rate first.
- *Mails without a rule*: the most frequent senders of the last 7 days per mailbox with the latest subject;
  **+ Rule** opens a new rule for that mailbox with the sender filled in (`/rules/new?sender=…&name=…`).
- *Rules without hits*: active rules without a hit for 30 / 60 / 90 days (switchable) or never.
- *Mailboxes*: done / no rule / failed in 7 days and the last processed mail; marked *quiet* after 48 hours without
  any mail.
- *Actions*: mails sent, forwards, replies, Teams posts, webhooks and executor calls in 24 hours / 7 days, the rules
  held back by their rate limit right now, and the state of every executor.
- *When the mails come in*: heat map of the processed mails per weekday and hour (last 28 days).
- *Reminders*: a timeline of the next 30 days below the list (overdue in red, escalated in orange).

## 3.20.1 – 2026-12-12
- Rule, reminder, template, cleanup and settings forms use the full width of the browser window instead of at most
  940 px; the section navigation on the left stays.

## 3.20.0 – 2026-12-11
**Recipients, subject and message per action**
- Every action has its own fields instead of one shared value: `send_mail` (recipients, subject, message), `forward`
  (recipients, message), `reply`, `teams` (title, message), `webhook`, `executor` (message) – e.g. Markdown for Teams
  and a different text for the forwarded mail.
- Migration on the first start (rules file version 4): the former shared values are copied into the fields of every
  chosen action that used them; if no chosen action used a value, into all actions that could. Recorded in the rule
  history as *upgrade 3.20*; a backup of the old file is in `backups/`.
- JSON/table import with the old fields `recipients` / `subject` / `message` is converted the same way.

## 3.19.0 – 2026-12-11
**Rule form: action settings as tabs**
- The settings of the chosen actions are shown as tabs – one per action, plus *search regex*. Choosing an action opens
  its tab.
- Shared fields (message, subject, recipients) exist once and show in every tab that uses them, with a note which
  other actions use the same value.
- The limit of an action is now at the bottom of its tab (instead of a separate *Limits* box); ⏸ on the tab = limit on.
- Filled fields no chosen action uses are collected in the tab *not used* (they are saved as before).

## 3.18.1 – 2026-12-11
**Search regex: up to 4,096 characters, multi-line field**
- The search regex was cut at 1,000 characters (form field and *Try it on a sample text*). Now up to 4,096; a longer
  one is refused when saving with a clear message instead of being cut.
- The field is multi-line and grows with the pattern (character count below it). Line breaks typed there only help
  reading and are removed when saving – use `\n` to match a line break in the mail.

## 3.18.0 – 2026-12-11
**Search regex test with an original mail file**
- *Try it on a sample text* in the rule form has a drop zone: drag a mail file onto it or click to choose one –
  `.eml`, Outlook `.msg` or plain text, up to 30 MB. Subject and text are filled in and the test runs right away.
- The text is taken like MailRouter sees it: the plain-text part, otherwise the HTML part converted to text.
  The file is only read, not stored.
- New dependency `olefile` (reads Outlook `.msg`); Flask 3.1 or later (per-request upload limit).

## 3.17.1 – 2026-12-10
**Executor check: warning right away, short timeout**
- PRTG / `/api/health` now report a **warning** as soon as an executor misses a check (“executor 'X' did not answer
  N check(s) in a row: …”); the error follows as before when the threshold is reached (default 3 checks).
- The check (and *Test*) waits at most 10 s for the connection and 20 s for the answer – before, it waited for the
  command timeout of the executor + 15 s (default 135 s), so a host that accepts the connection but never answers
  delayed the error by several minutes.

## 3.17.0 – 2026-12-10
**Limits per rule: at most N mails / forwards / Teams messages / executor calls per X minutes**
- New section *Limits* in the rule form (below the actions): for *send_mail*, *forward*, *reply*, *teams*, *webhook*
  and *executor* each a switch and “at most N per X minutes” (1–10,000 per 1–10,080 minutes, default 10 per 60).
  Only the actions chosen in the rule are shown; the summary at the top shows active limits.
- Counted per rule and action over the last X minutes (sliding window in the state database – survives restarts;
  entries older than 7 days are removed with the daily clean-up).
- Limit reached: only that action is skipped, with a warning in the log; the other actions run, the mail is moved or
  deleted as usual and the rule hit is counted. The run details say “limit reached, skipped: …”.
- JSON export / import and table import: field / column `limits` (JSON).
- Fix: the CSV import did not unescape doubled quotes (`""`) inside quoted fields – JSON columns such as *Extra JSON*
  were read wrongly.

## 3.16.1 – 2026-12-10
**README: table of contents and new order**
- Table of contents at the top with links to every section.
- New order: installation and Microsoft 365 setup first, then web UI, rules, executor, reminders, clean-up,
  notifications, monitoring, backup, details.
- *Rules* split into sections (mailbox and numbering, conditions, folders and marking, placeholders and search regex,
  actions, hits and history); *Focused Inbox* and *How the sender is determined* moved there.
- *App-Settings → Executors* added to the page overview; cross references are links now.

## 3.16.0 – 2026-12-10
**Importance also on sent, forwarded and replied mails**
- The rule's *Importance* (low / normal / high) was only set on the original mail before it was moved. It is now
  also set on the mails the rule sends: *send_mail*, *forward* and *reply* (Graph `importance` on the new message).
- No importance chosen: the new mails keep Outlook's default as before.

## 3.15.1 – 2026-12-10
**Fix: forward / reply text in HTML mails**
- The *Message* of *forward* and *reply* lost its line breaks in HTML mails, and text in angle brackets (e.g. a
  placeholder value `<Unauthorized Access>`) disappeared – Graph inserts its `comment` as HTML.
- MailRouter now puts the text into the draft itself: in HTML mails escaped with line breaks right at the top, in
  plain-text mails as text followed by an empty line. The draft is created without `comment` and updated before it is
  sent (one more Graph call per forward/reply).
- Only if Graph refuses the loop-protection header (fallback without draft) is the old `comment` still used.

## 3.15.0 – 2026-12-10
**Search regex: also in the subject**
- New setting *Search regex in* next to the search regex: *Body* (default, as before), *Subject* or
  *Subject + body*. With *Subject + body* the regex sees the subject, a line break and then the body – `\A` or
  `(?m)^` mark the start of the subject line.
- Applies to `{searchregex1}` … `{searchregex9}`, `{regex-name}` and the parameters sent to an executor.
- *Try it on a sample text* has a field for a sample subject and uses the chosen setting.
- Table import/export: column *Search regex in* (`body`, `subject`, `subject+body`; empty = body).

## 3.14.0 – 2026-12-10
**Search regex: named groups become their own placeholders**
- A named group `(?P<name>…)` in the search regex fills the placeholder `{regex-name}` – e.g. `(?P<pid>\d+)` →
  `{regex-pid}`. The prefix rules out clashes with built-in placeholders. The value comes from the first match; a
  group that did not take part (or no match) gives an empty value. Maximum length works too: `{regex-file:80}`.
- For the *executor* action every named group is also sent as parameter, so `{param:regex-name}` (and
  `MRX_PARAM_REGEX_NAME`) work on the executor without an *Extra JSON* entry; explicit `params` win.
- `{searchregex1}` … `{searchregex9}` keep working unchanged (named groups count there as normal groups).
- *Try it on a sample text* shows the named placeholders first.

## 3.13.0 – 2026-12-10
**Monitoring: executors are checked regularly**
- Every active executor is pinged regularly (same check as *Test*), in its own thread of the background service.
  Settings under *Settings → Monitoring → 3 · Executors*: interval 30–3600 s (default 60) and error after 1–20
  failed checks in a row (default 3).
- First failed check: warning in the log. Threshold reached: logged once as error, PRTG / `/api/health` report an
  error with the executor's name, since when and the reason; logged “reachable again” when it answers.
- New PRTG channels *Executors active* and *Executors not reachable* (error limit 0).
- The executor list shows the state of each active executor; changes to executors are checked right away.

## 3.12.0 – 2026-12-10
**Loop protection: mails sent by MailRouter are ignored**
- Every mail MailRouter sends carries the header `X-MailRouter: <kind>; MailRouter <version>` (kind: send, forward,
  reply, replyAll) – rule actions, reminders, notifications and test mails.
- Forwards and replies are now created as a draft with the header (`createForward` / `createReply` /
  `createReplyAll`) and then sent – Graph only accepts custom headers when a message is created. A failed send
  removes the draft again. If Graph refuses the header (400), forwards/replies are sent the old way without it and a
  warning is logged once.
- A mail with this header in a watched mailbox is not processed at all: no rule, no action, it stays where it is and
  is not checked again. Log: “Ignored … – sent by MailRouter (X-MailRouter: …), no rules applied to avoid a loop”;
  *Processed mails* shows the new status *Ignored – sent by MailRouter*.
- MailRouter now reads `internetMessageHeaders` with every mail it processes.

## 3.11.0 – 2026-12-09
**Version and build date at start**
- Every start logs version, build date and Python version, e.g.
  `MailRouter 3.11.0 (build 2026-12-09 21:10 UTC, Python 3.12.7) – starting` (web service and `run`).
- The Docker build writes the build date (UTC) into the image; without Docker it shows `dev, files from …` (time of
  the newest source file). `MAILROUTER_BUILD_DATE` overrides it.
- The web UI footer shows the build date on mouse-over of the version.

## 3.10.1 – 2026-12-09
**Executor test command: link and message**
- Two new optional fields in *Test command*: **Link** (for `{link}`, in a rule the Outlook link to the mail – empty:
  a dummy link `https://example.invalid/mailrouter-test/…`) and **Message** (for `{message}`, in a rule its field
  *Message*; placeholders like `{subject}` are filled with the dummy mail).
- Both go to the executor as `mail.link` / `mail.message` (so `{link}`, `{message}`, `MRX_LINK`, `MRX_MESSAGE` and
  `mail.json`) and can be used as placeholders in the test parameters; the result shows them.

## 3.10.0 – 2026-12-09
**Executor: test command with a dummy mail**
- New section **Test command** in the executor form: runs a command on the executor right away with a dummy mail,
  without waiting for a real mail. Subject, sender and mail text can be entered (empty: test values), parameters
  as `NAME=value` per line (placeholders like `{subject}` use the dummy mail). The mail goes along as `.eml` with a
  small text attachment (can be switched off), the payload is marked `"test": true`.
- The result shows status (OK / failed / timeout / started), exit code, duration, job id and the end of stdout and
  stderr; refusals of the executor (unknown command, client may not run it, inline not allowed) are shown as such.
- Uses the values of the form (also unsaved, empty secret = saved one) and also works for inactive executors.
  Asks before running; every test run is logged with executor, command and user.
- *Test connection* fills the command field's suggestions with the commands this MailRouter may run.

## 3.9.0 – 2026-12-09
**Executor active / inactive**
- New checkbox **Executor active** in the executor form, plus *Deactivate* / *Activate* in the list (and
  `active: false` for executors in `config.yaml`); inactive executors are marked in the list.
- An inactive executor is not called, even if a rule uses it: no command, nothing sent (no `.eml` fetched), the
  action counts as done and the mail goes on as usual. The log notes it as WARNING with mailbox, executor, command,
  rule, subject and sender: “executor '…' is inactive – command '…' not run”.
- The connection test still works for inactive executors. Executors saved before stay active.

## 3.8.0 – 2026-12-09
**Executor: ignore errors**
- New checkbox **Ignore executor errors** in rules with the action *executor*: if the command fails (exit code ≠ 0,
  timeout, executor not reachable or not configured, the mail cannot be fetched), the action still counts as
  successful – the other actions run and the mail goes to the target folder as usual.
- The error is always logged as ERROR with mailbox, rule, subject and sender (so it also appears under *Recent
  errors* and in the error notification, if switched on).
- The rule summary shows “(errors ignored)”; rule history and import know the field `executor_ignore_errors`.

## 3.7.0 – 2026-12-09
**Executors in the web UI: create, change, delete, test**
- New page **App-Settings → Executors** (administrators): list of all executors with URL, client id, fingerprint,
  timeout and the number of rules using them; **+ New executor**, *Edit*, *Delete*.
- **Fill in from add-client:** paste the block `python -m executor add-client` prints on the Windows machine – name,
  URL, client id, secret and fingerprint are filled in.
- **Test connection** (in the list and in the form, also with unsaved values): checks TLS and the pinned fingerprint,
  the executor's access list, client id / secret and the clocks (signed `/v1/ping`) and shows the executor version and
  the commands this MailRouter may run.
- **Read from server** fetches the fingerprint of the certificate the executor presents (to compare with
  `python -m executor fingerprint`); a different fingerprint than the one entered is pointed out.
- Stored in `settings.json` and applied at once (no restart). The secret is never sent back to the browser – an empty
  field when editing keeps it. Executors from `config.yaml` are shown read-only; a web entry with the same name
  replaces one from `config.yaml`, deleting it brings the `config.yaml` one back.
- Renaming an executor updates the rules that use it (rule history: “executor renamed”); an executor still used by
  rules cannot be deleted. Rules naming an executor that does not exist are pointed out on the page.

## 3.6.0 – 2026-12-09
**New action “executor”: run commands on Windows machines (MailRouter Executor)**
- New companion project **MailRouter Executor**: a Windows service (Windows Server, Windows 10/11) that runs
  commands configured on that machine when MailRouter calls it over HTTPS (port 443 by default).
- **Several executors** can be configured in `config.yaml` under `executors:` (url, client_id, secret,
  fingerprint, timeout); each rule chooses one in the new fields *Executor* and *Executor command*.
- The complete mail is sent along as `.eml` (MIME with attachments, fetched via Graph) plus its data as JSON;
  Extra JSON `params` fill `{param:NAME}` on the executor, `send_eml: false` sends the data only.
- Exit code ≠ 0, timeout or an unreachable executor make the action fail (mail → error folder).
- Security: the executor's TLS certificate is pinned by its SHA-256 fingerprint (checked before anything is sent),
  requests are signed with HMAC-SHA256 per MailRouter instance with timestamp and one-time nonce, answers are
  signed too. The executor additionally has its own `access.txt` (same module as MailRouter's access list).

## 3.5.0 – 2026-12-09
**Placeholders with a maximum length: {body:512}**
- Every placeholder can be given a maximum length after a colon: `{body:512}` inserts at most 512 characters of the
  mail text. A longer value is cut and ends with “…” (counted in the length, no blank before it).
- Works everywhere placeholders are filled in: rules (recipients, subject/title and message of *send_mail*,
  *forward*, *reply*, *teams*, *webhook* – including `{searchregex1}` … and the German names from v1) and reminders
  (template subject and text, instructions, default instructions; the live subject preview in the reminder form
  follows). In Markdown reminders the text is cut first and escaped afterwards, so no `&amp;` is torn apart.
- Unknown placeholders stay as they are, with or without a length.

## 3.4.1 – 2026-12-08
**Hobby project note**
- README: clear note at the top – a hobby project, use at your own risk, no support; security vulnerabilities please
  report privately. New `SECURITY.md` with how to report them.

## 3.4.0 – 2026-12-08
**Search regex: values from the mail text as placeholders {searchregex1} … {searchregex9}**
- Rules have an optional **Search regex** (shown with the message field of *send_mail*, *forward*, *reply*, *teams*
  and *webhook*). It is searched in the mail text (not case-sensitive); what it finds fills the placeholders
  `{searchregex1}` … `{searchregex9}`, usable in recipients, subject/title and message of these actions.
  Without groups every match is one value; with groups `( … )` the groups are the values – those of the first match,
  then those of the next one … (at most 9). Placeholders without a value are left empty.
- *Try it on a sample text* below the field shows what each placeholder would contain.
- An invalid search regex is reported when the rule is saved (like an invalid keyword regex). In the JSON export
  and the rule history the field is `search_regex`.

## 3.3.0 – 2026-12-08
**Clean-up folders with a running number; renumber per mailbox; start and step per mailbox**
- **Clean-up folders have a running number** (*No.*, in the list and the form): the folders of a mailbox are cleaned
  up in this order. A new folder gets the highest number of its mailbox + step (the form follows a change of the
  mailbox); left empty, it goes after the last one. On the first start the existing folders are numbered once in
  their previous order (by folder name); `folder_cleanup.json` is written as version 2.
- **⇅ Renumber** in every mailbox group of the rules and the clean-up page: numbers the entries of that mailbox
  start, start + step, … in their current order (with a confirmation; the order does not change). Rules: entry in the
  rule history (“renumbered”).
- *Settings → General → Mailboxes*: new columns **Start** and **Step** per mailbox (default 10 / 10; in `config.yaml`
  `number_start` / `number_step`) – used for new rules and clean-up folders and for *Renumber*.
- New rules: the next number is now the highest one of the mailbox + step (before: rounded up to the next ten).
- The address column of the mailbox list is wider.

## 3.2.0 – 2026-12-08
**Groups = mailboxes with a number; rule numbers count per mailbox**
- Every mailbox has a **number** – the group number (*Settings → General → Mailboxes*, new column *No.*; in
  `config.yaml` the key `number`, without it the order of the list). The mailboxes are processed in the order of their
  number, and rules, reminders and clean-up folders are listed **and run** mailbox by mailbox in this order (also the
  mailbox filters). The number is shown in front of each group.
- **Rule numbers count per mailbox** (“Priority” is now called **No.**): a new rule gets the next number of its
  mailbox in steps of 10; the form follows when another mailbox is chosen. So every user sees a complete numbering
  for the mailboxes they may see.
- **Upgrade (automatic, once):** the rules of every mailbox are numbered 10, 20, 30 … in their previous order – the
  order of evaluation does not change. The rule history records it (“numbered per mailbox”); `rules.json` is written
  as version 3.
- Inside a mailbox, reminders are still sorted by due date and clean-up folders by name.

## 3.1.1 – 2026-12-06
- Settings → *Reminder defaults*: *Default template* and *Default instructions* are aligned in the same columns, the
  label of the instructions sits at the top of its field, and there is space between the two.

## 3.1.0 – 2026-12-06
**Default instructions; new order of the reminder form**
- Settings → *Reminder defaults*: the card is now **Defaults for new reminders: template and instructions** and has a
  new field **Default instructions** (e.g. “Keine”). They are a fallback used for `{instructions}` in the mail of every
  reminder whose own instructions are empty – also existing reminders, right away. Reminders with own instructions
  keep them; nothing is copied into the reminders. The reminder form and the template's reminder list show when the
  default is used.
- Reminder form in a new order: *Reminder*, *Due date*, *Message* (template and instructions first, then the
  recipients), *When mails are sent*, *Escalation*.

## 3.0.0 – 2026-12-06
**Every reminder mail is based on a template; reminder-specific text goes into the instructions**
- A reminder no longer has its own subject, text and format. It **must** be based on a template (*Message →
  Template*), and subject, text and format are taken from the template **when the mail is sent** – a changed template
  changes the next mail of all its reminders. Updating reminders from a template (*⟳ Update reminders*, *Save and
  update*) is gone, it is no longer needed.
- New field **Instructions** in the reminder: a text for this reminder only, placeholder **`{instructions}`** in the
  template (may contain the other placeholders; Markdown in Markdown templates). The form warns when the chosen
  template has no `{instructions}`; so does the preview.
- Settings → *Reminder defaults*: the default subject and text are replaced by a **default template** for new
  reminders and the import.
- A template that is still used by a reminder – or is the default template – **cannot be deleted**. The template page
  lists its reminders with their instructions.
- Import: new columns `template`/`Vorlage` (by name, otherwise the default template) and `instructions`/`Anweisungen`;
  a former `text` column becomes the instructions, `subject`/`format` columns are ignored (with a note).
- Reminder list: the template of each reminder is shown; new filter **needs a template**.
- The built-in text (and so the template “Standard” on new installations) contains `{instructions}`.
- **Upgrade from 2.x (manual assignment):** reminders whose text was identical to their linked template keep it; all
  others have no template and **send nothing until one is chosen** (shown as “no template chosen”, filter *needs a
  template*; their former subject and text stay visible in the form, with *Copy into the instructions*). The former
  default text of the settings – or the built-in one if there were no templates – becomes the template **Standard**
  (all users) and the default template. `reminders.json` is written as version 3.

## 2.24.0 – 2026-12-06
**Wording of the days left and date format configurable (reminders in other languages)**
- Settings → *Reminder defaults* → new card **Wording of the days left**: the texts for several days left, one day
  left, due today, overdue by one day and overdue by several days – separately for the placeholder `{status}` and for
  the built-in subject `<name> [ … ]`; `{n}` = number of days. **Fill in English** fills in an English wording, empty
  fields keep the built-in (German) text, *Reset to built-in texts* restores it. Stored in `settings.json`
  (`reminder_wording`), applies to all reminders right away – mails, preview, history, lists and the live subject
  preview in the reminder form.
- Hints “empty = {name} [Noch N Tage]” in the subject fields follow the wording.
- Same card: **date format** of the placeholder `{target}` in reminder subjects and texts – DD.MM.YYYY (default),
  DD/MM/YYYY, DD-MM-YYYY, MM/DD/YYYY, YYYY-MM-DD or YYYY/MM/DD; the live subject preview uses it too.

## 2.23.2 – 2026-12-06
- Settings: the first tab *Connection & mailboxes* is now called **General** – it also holds name, logo and favicon.
  Links with `/settings#connection` still open it.

## 2.23.1 – 2026-12-06
- `requirements.txt`: new dependency **`tzdata`**. Without it Python finds no time zones on systems without their own
  time zone database (e.g. Windows), and reminders, status mail, clean-up and many pages failed with
  “No time zone found with key Europe/Berlin”. The Docker image is unaffected, but now carries the same data.

## 2.23.0 – 2026-12-06
**Own name, logo and favicon; reminder defaults**
- Settings → *Connection & mailboxes* → **Name, logo & favicon**: the name replaces “MailRouter” in the title bar,
  the login page, the footer and in notification, status and Teams mails. New placeholder **`{appinstance}`** in
  reminder subjects and texts and in rule actions (mail, Teams, webhook); the built-in reminder text uses it.
- **Logo** (PNG, JPG, GIF, WebP, SVG ≤ 512 KB) replaces the ✉; placeholder **`{applogo}`** puts it into Markdown
  reminders as embedded image (inline attachment, shown without loading external images; in the preview too).
  **Favicon** (ICO, PNG, SVG, GIF ≤ 256 KB). Both in `data/branding/`, served without login (login page), SVG with
  a restrictive Content-Security-Policy; part of backup and restore.
- Settings tab *Reminder text* is now **Reminder defaults** with the new card **When mails are sent**: default
  “start sending” and intervals for new reminders and the import.
- Reminder form: **✓ Done** also in the save bar at the bottom, always reachable.
- Buttons with a confirmation (*Reset …*, *Save and update …*, monitoring *Switch off* / *New token*) now all ask
  first – the two monitoring buttons did not before.

## 2.22.1 – 2026-12-06
- Settings → *Reminder text*: the default for new reminders now also has a **subject** (with clickable placeholders;
  empty = `{name} [Noch N Tage]`). It is pre-filled in new reminders, used by the Excel import for rows without own
  subject and text, and restored together with the text by *restore the default subject and text* in the reminder form.

## 2.22.0 – 2026-12-06
**Templates: subject, link to the reminders, update all reminders at once**
- Templates have an optional **subject** (with clickable placeholders). *Use template* in the reminder form now
  copies subject, text and text format.
- Every reminder **remembers the template** it was filled from (“Based on the template …” in the *Message* section,
  with *remove link*). Changing the link is recorded in the reminder's history.
- Template page: new section **Reminders based on this template** with state *up to date* / *differs* per reminder
  and the button **⟳ Update N reminders from the template** – takes subject, text and format into all of them (after a
  confirmation, entry “changed … from template” in each reminder's history). When saving a changed template that is
  in use, **Save and update N reminders** does both in one step. Reminders of mailboxes the user may not change are
  skipped and reported.
- Template list: column *Reminders* with the number of reminders using each template; the subject is searchable.

## 2.21.1 – 2026-12-05
- `docker-compose.yml`: `pull_policy: build` – `docker compose up` always builds the image locally and no longer
  tries to pull `mailrouter:latest` from Docker Hub (“pull access denied … may require 'docker login'” on the first
  start without `--build`). Broken character in a comment fixed.

## 2.21.0 – 2026-12-04
**Clearer forms for rules, reminders and settings**
- Rule and reminder forms: **one column** in reading order instead of cards side by side in two columns, at most
  940 px wide. On wide screens a **section navigation** on the left stays visible and marks the current section.
- Rule form: **summary at the top** that updates while typing – *If* (condition) · *Then* (actions) · *Finally*
  (target folder, read state, categories …) · *On error*. General and mailbox are now one section.
- Rarely used options are **collapsed** and open by themselves when something is set: weekdays / time / inbox tab /
  newsletter filter, categories / flag / importance, escalation, template picker, advanced JSON.
- **Save bar** at the bottom of the window that stays visible, with “Unsaved changes”, and a warning before leaving
  the page with unsaved changes.
- Settings: **tabs** – Connection & mailboxes, Processing, Notifications, Reminder text, Monitoring, Backup. Fields with
  the label on the left. Links such as `/settings#monitoring` open the right tab; after saving the same tab is shown
  again. A required field in a hidden tab or a closed section opens it.
- Reminder form: *Done* is its own section above the history.

## 2.20.5 – 2026-12-04
- Project is now a Git repository: `.gitignore` keeps runtime data (`data/`), `.env` and real configuration out;
  `.gitattributes` forces LF line endings (a CRLF `docker-entrypoint.sh` would break the container start).
- Test data anonymized (a real device sender address replaced by a placeholder).

## 2.20.4 – 2026-12-03
- *Open mail* now uses by default the variant confirmed in a real tenant: the Outlook deeplink in the mailbox of
  the rule with the immutable ID (`outlook.office.com/mail/<mailbox>/deeplink/read/<ID>`). Works for shared mailboxes
  and keeps working when the mail is moved again later. A variant chosen in the link test still takes precedence.
- Without `MAILROUTER_BASE_URL` Teams cards and `{link}` now contain this deeplink directly instead of Microsoft's
  original webLink, so they no longer break after the move.
- `/open/…` still checks that the mail exists and shows “Mail not found” for permanently deleted mails.

## 2.20.3 – 2026-12-03
- *Open mail* still failed in some tenants. The **link test** now also offers the direct links of the new Outlook on
  the web (`outlook.office.com/mail/<mailbox>/id/<ID>`, `/mail/id/<ID>`, `/mail/deeplink/read/<ID>`, each with the
  REST, EWS or immutable ID). Every variant can be chosen with *Use this variant*.
- The link test warns when `MAILROUTER_BASE_URL` is not set – without it Teams cards and `{link}` contain Microsoft's
  original link, which breaks once the mail is moved.

## 2.20.2 – 2026-12-03
- Fix: *Open mail* still led to “the message might have been moved or deleted”. Cause: MailRouter asks Graph for
  immutable IDs, and Outlook on the web cannot open a webLink that contains one (known problem, especially with
  shared mailboxes). The link is now looked up with the regular ID (translated via `translateExchangeIds` if needed)
  and opened **in the mailbox of the rule** (`/owa/<mailbox>/?ItemID=…`), so shared mailboxes work too.
- *Processed mails*: **Open ↗** per mail; for administrators a **link test** with all link variants side by side and
  a button to choose the one MailRouter should use (stored in `settings.json`, `open_mail_link`).

## 2.20.1 – 2026-12-02
- Fix: the *Open mail* link in Teams cards (and `{link}` in mails, the error card) pointed to the mail where it was
  when it was read – after the rule moved it, the link was dead. With `MAILROUTER_BASE_URL` set the link now goes to
  MailRouter (`/open/<mailbox>/<id>`, login required), which looks up the mail's current location via its immutable ID
  and forwards to Outlook. A permanently deleted mail shows a clear message.

## 2.20.0 – 2026-11-30
**Rules**
- **Hit statistics** per rule: hits in the last 30 days, failed ones, last hit (column *Hits*); filters *no hit in
  30 days*, *never hit*, *actions failed*. Kept 400 days independent of the processing history. Dashboard: rule hits
  per day (14 days).
- When moving: besides *mark as read* now also **Outlook categories** (added, existing ones stay), **flag** (with or
  without due date today + N days) and **importance**.
- New conditions: **attachments** (with / without, file name patterns like `*.pdf` or `re:…`; per sub-rule in detailed
  rules) and **time** (weekdays and a time window of the received time, also over midnight).
- **History** of all rule changes (who, when, which fields – old → new) with **restore** of earlier versions and of
  deleted rules: *Rules → History* and at the bottom of the rule form (`data/rule_history.jsonl`).
- **Simulate** on the newest real mails of the source folder (full text, headers, attachments): which rule would match
  and what it would do – changes nothing.
- Fix: the log line “Sender of … not in Graph 'from'” was written for every mail.

**Reminders**
- **Escalation**: N days after the due date the reminder mails also go to chosen recipients (e.g. team lead), with
  “⚠ Eskalation:” in front of the subject.
- **History** per reminder: created, changed (fields), sent, failed, escalated, done (old → new due date),
  enabled/disabled, imported.
- **Calendar export (.ics)** of the due dates of the selected mailboxes.
- **Import** from CSV / Excel (English or German column names, sample file), rows with errors are listed.
- Dashboard: reminders overdue / due within 7 days, grouped by customer.

**Operation**
- **Monitoring with PRTG** (Settings): endpoint `/api/prtg?token=…` for the sensor *HTTP Data Advanced* (JSON or
  XML) and pushing to a *HTTP Push Data Advanced* sensor at a set interval – channel *Health* (0/1/2 with limits) plus
  about 20 figures (service, last run age, mails 24 h, errors, rules, reminders, database size). Plain JSON
  `/api/health?token=…` (HTTP 503 on error) for other monitoring tools.
- **Backup & restore** (Settings): one ZIP with all settings and lists; restoring keeps the previous files under
  `data/backups/`.

## 2.19.0 – 2026-11-30
- Rules: new checkbox **Mark as read when moving** (under the target folder). The mail is marked as read right
  before it is moved to the target folder – not when it goes to the error folder or is deleted. If marking fails,
  only a warning is logged and the mail is still moved. Shown as “✓ mark as read” in the rule list; JSON
  export/import keeps it. Existing rules are unchanged (off).

## 2.18.1 – 2026-11-30
- Reminders page: within each mailbox the reminders are **grouped by customer** (alphabetically, a heading per
  customer with the number of reminders; reminders without customer last). New **customer filter** next to the state
  filter (each customer with its count, plus “without customer”); it works together with mailbox selection, search
  and state filter. Customer names differing only in upper/lower case form one group, shown in the spelling of the
  customer list.

## 2.18.0 – 2026-11-30
- Rules: choice **Simple** / **Detailed** per rule. *Simple* works exactly as before. *Detailed* consists of several
  **sub-rules** (each with senders, keywords, “search in” and keyword logic like a simple rule), linked with
  **AND / OR** and grouped in **brackets** that can be nested (up to 4 levels, at most 20 sub-rules), e.g.
  `((1 OR 2) AND (3 OR 4)) OR 5`. Editor with *+ Sub-rule*, *+ Bracket*, *Remove bracket*, *Unwrap*; the formula is
  shown live. Switching to Detailed takes over the simple condition as sub-rule 1; the other mode's data is kept.
- Mailbox, inbox tab and “Only process if newsletter detected” apply to the whole rule in both modes.
- Rule list shows the formula and the sub-rules; search covers them; rule test, JSON export/import support it.

## 2.17.0 – 2026-11-30
- Rules: new checkbox **Only process if newsletter detected** – the rule then only applies if the mail headers show a
  newsletter / bulk mail (`List-Unsubscribe`, `List-Unsubscribe-Post`, `List-Id`, `Precedence: bulk/list`, headers of
  mailing tools such as Mailchimp, SendGrid, Salesforce Marketing Cloud, CleverReach, `X-Campaign…`). Sender and
  keywords must still match; other rules are not affected. The headers are only read (one Graph request) when such a
  rule gets that far for a mail. The log line names the header found.
- Rule list shows “📰 newsletters only”; the rule test has a checkbox “The sample mail is a newsletter”; *Sender
  details* on the Inbox check page shows whether a mail counts as newsletter and why. JSON export/import keeps it.

## 2.16.0 – 2026-11-30
- **Daily status mail** (Settings → Notifications by e-mail): once a day at a chosen time to a chosen administrator
  (Microsoft accounts offered in a list, any address possible). A few lines on the period since the last status mail:
  ✅ all normal or ⚠ what needs attention; mails processed / without rule / failed, reminder mails and overdue
  reminders, clean-up, logins, errors and warnings with the three most frequent errors, state of the service. If
  MailRouter was off at the set time, the mail follows later that day. *Send status mail now* for a test.
- Notification mails name the instance readably – the host of `MAILROUTER_BASE_URL` (e.g. mailrouter.company.com) or
  `MAILROUTER_INSTANCE_NAME` – instead of the container ID, and link to MailRouter.

## 2.15.0 – 2026-11-29
- Reminders: own **subject** per reminder with the placeholders `{name}`, `{customer}`, `{days}`, `{target}` and
  `{status}`; empty = as before “<name> [Noch N Tage]”. The form shows live what the subject will be.
- **Clickable placeholders** below the subject and the text in the reminder form, in the template form and for the
  default text under Settings: a click inserts the placeholder at the cursor position; pointing at it shows what it
  stands for.

## 2.14.0 – 2026-11-29
- Reminders: **when mails are sent is now set per reminder** – “start sending N days before the due date” plus up
  to five rows “from X days before the due date: every Y days”. Each row must have fewer days than the row above and
  the first row may not be earlier than “start sending”; checked live in the form (wrong fields are marked and block
  saving) and again on the server. Between “start sending” and the first row the first row's interval applies, after
  the due date the last row's.
- New reminders start with: start 60 days before; from 60: every 14 days, from 30: every 7, from 14: every 3,
  from 7: every 2, from 3: daily.
- Existing reminders keep exactly their former behaviour (start = their time span, the former fixed intervals) and
  show these values in the form.
- The time span is now only used by *Done* (next due date = today + time span).

## 2.13.1 – 2026-11-29
- Customers: administrators choose per customer who may pick it – all users or only chosen users (none ticked =
  administrators only). The reminder form only suggests the customers available to the user. New column *Available
  for* and filter on the Customers page. Existing customers stay available to all users.

## 2.13.0 – 2026-11-29
- **Mail recipients** (new page under *Mail-Reminders*, administrators only): the addresses reminders are sent to,
  each with e-mail address, display name, *active* and who may use it (all users or chosen users). With search and
  filter. Inactive recipients are not offered and get no mails; deleting removes them from the reminders.
- Reminder form: recipients are picked from that list (only active entries the user may use) instead of typed in.
  Recipients already set that the editing user may not pick stay in the reminder.
- **Every recipient now gets an own mail**, and `{username}` is the **recipient's display name** (changed from the
  creator's name in 2.12.2). If sending fails for some recipients, the others still get it and the error names the
  failed addresses.
- Addresses typed into reminders before keep working (without a display name); *Take them over into the list* on the
  Mail recipients page moves them into the list (usable by the users who created those reminders).
- Stored in `data/reminder_recipients.json`.

## 2.12.2 – 2026-11-29
- Reminders and templates: new placeholder `{username}` – the display name of the user who created the reminder.
  For Microsoft accounts it is the name from Microsoft 365 / Entra ID (updated at every sign-in, looked up when the
  mail is sent); for local users and the built-in administrator the user name. The reminder form shows it under
  *Created by* (not editable). Reminders from before this version get the creator set when they are saved next time.

## 2.12.1 – 2026-11-29
- Settings: new section **Default text for new reminders** (administrators) – text and format (plain text or
  Markdown) with Markdown help and preview; saved separately from the other settings, *Reset to built-in text* goes
  back to the original. New reminders start with this text, and “restore the default text” in the reminder form uses
  it (including the format). Existing reminders are not changed. Stored in `settings.json` (`reminder_default`).

## 2.12.0 – 2026-11-29
- Reminders: new field **Customer** – type a name or pick one from the customer list (combined input and drop-down).
  Placeholder `{customer}` in reminder texts and templates; shown in the reminder list and included in the search.
- New page *Mail-Reminders → Customers* (administrators only) to keep the customer list (name + optional note), with
  search and a filter (used / not used), usage count per customer. Renaming can also update the reminders that use the
  old name; removing a customer from the list keeps the name in reminders. Stored in `data/customers.json`.

## 2.11.0 – 2026-11-29
- **Reminder templates**: new page *Mail-Reminders → Templates* to create and edit text templates (name, text,
  plain text or Markdown, preview with example values), with search and filter (mine, shared with me, visibility,
  format). The owner chooses who may use a template: only them, chosen users or all users. Only the owner and
  administrators can change or delete it; everybody it is shared with can use and duplicate it.
- Reminder form: template search and list below the text; **Use template** copies the template's text and format into
  the reminder (asks before replacing a different text).
- Menu: *Reminders* and *Templates* are now under **Mail-Reminders** (Templates for administrators and power users).
- Stored in `data/reminder_templates.json`.

## 2.10.1 – 2026-11-29
- Clean-up page: grouped by mailbox with the same mailbox selection, search and filter as Rules and Reminders
  (active / disabled / with errors / to Deleted Items / permanently / with subfolders / deleted mails in the last run).
  "+ Folder for this mailbox" per group; "+ Add folder" preselects the mailbox if exactly one is selected.

## 2.10.0 – 2026-11-28
- New menu structure: Dashboard · **Mail-Rules** (Rules, Processed mails, Inbox check) · Clean-up · Reminders ·
  **App-Settings** (Settings, Logs, Users, Access). The groups open on hover, click/tap or keyboard; the group of the
  current page is highlighted. Non-admins see only what they may use (e.g. App-Settings → Logs).

## 2.9.2 – 2026-11-28
- Reminders page: search and filter like on the Rules page – mailbox selection (remembered in the browser), search
  over name, recipients, text, due date, state, and a filter for overdue / due within 7 days / reminders running /
  not yet started / active / disabled / with errors. "+ New reminder" preselects the mailbox if exactly one is selected.

## 2.9.1 – 2026-11-28
- Fix: the reminder preview stayed blank from the second time on (after editing the text without saving). The
  preview frame is now created fresh each time, after the dialog is open.
- Script and stylesheet URLs carry the version (`?v=…`), so browsers load the new files right after an update.

## 2.9.0 – 2026-11-28
- Reminders: the text can be written in **Markdown** (choice per reminder: plain text / Markdown). Markdown is
  converted to an HTML mail when sending; placeholder values are escaped, `{link}` becomes a clickable link.
- **Preview** button in the reminder form: shows sender, recipients, subject and the mail as it would be sent today
  (unsaved changes included; HTML in a sandboxed frame).
- New dependency: `Markdown` (requirements.txt) – rebuild the container.

## 2.8.2 – 2026-11-28
- Reminders: `{link}` now points directly to the reminder (`/reminders/<id>`, with the *Done* button) instead of the
  reminders list. Not logged in → after the login you land on that reminder.

## 2.8.1 – 2026-11-28
- Reminders: the send time is now set **per reminder** (HH:MM) instead of one global hour. The worker checks every
  minute. Existing reminders take over the previous global hour. A failed mail is retried the next day.

## 2.8.0 – 2026-11-28
- New module **Reminders**: reminder mails per mailbox before a due date, more often the closer it gets; subject
  `<name> [Noch N Tage]`; free recipients and text with placeholders; *Done* sets the next due date (today + time span);
  due date and time span recalculate each other in the form; send hour configurable; visible per assigned mailbox,
  editable by administrators and power users.
- **Light / dark mode** per user (Auto / Light / Dark), switchable in the top bar, on *My account* and by
  administrators in the user form.
- Version number is now raised with every change (this file).

## 2.7.0
- Rules: JSON export/import instead of Excel, rules grouped by mailbox, mailbox selection, search and state filter.
- Reprocess button on the Rules page, e-mail notifications for logins and errors, access list, client IP from
  `X-Forwarded-For`, single sign-on with Entra ID, users and roles.
