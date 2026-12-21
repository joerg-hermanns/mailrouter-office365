# MailRouter

> [!WARNING]
> **Hobby project – use at your own risk, no support.**
> MailRouter is a private hobby project. Anyone who installs, runs or forks it does so **entirely at their own risk**
> – it gets access to mailboxes and can move, forward, answer and delete mails. There is **no warranty and no
> support**: I cannot and will not answer questions, help with installations or fix problems on request.
> Test it with a mailbox you can afford to lose mails from before you let it touch anything important.
>
> **Found a real security vulnerability?** I would be very grateful for a hint – please report it privately via
> *Security → Report a vulnerability* on GitHub (see [SECURITY.md](SECURITY.md)), not as a public issue.

MailRouter reads one or more Office 365 mailboxes at regular intervals via Microsoft Graph and checks every new mail against your rules. For the matching rule it runs the actions. If all actions succeed, the mail is moved to the target folder (or deleted), otherwise to the error folder. Everything is operated through a **web UI** running in a Docker container.

**User guide (German):** [docs/Benutzerhandbuch.docx](docs/Benutzerhandbuch.docx) – for new users, with screenshots.
Source in `docs/handbuch/`, built with `tools/build_handbuch.py` (needs Microsoft Word on Windows); the screenshots
come from the demo via `tools/handbuch_screenshots.py` (Microsoft Edge).

```
new mail ──► first matching rule of its mailbox (sender + keywords, by rule number)
                ├─ no rule ──────────────► stays where it is (or "unmatched" folder)
                └─ actions (send_mail / forward / reply / teams / webhook / …)
                       ├─ all succeed ──► target folder of the rule – or delete
                       └─ one fails ────► error folder (+ optional Teams alert)
```

## Contents

- [Quick start](#quick-start)
- [Installation on Ubuntu with Docker](#installation-on-ubuntu-with-docker)
  - [1. Install Docker (if not yet installed)](#1-install-docker-if-not-yet-installed)
  - [2. Unpack and configure](#2-unpack-and-configure)
  - [3. Start](#3-start)
  - [Access from the network / HTTPS](#access-from-the-network--https)
- [Setup in Microsoft 365](#setup-in-microsoft-365)
  - [App registration (Entra ID)](#app-registration-entra-id)
  - [Single sign-on with Entra ID](#single-sign-on-with-entra-id)
  - [Connect a Teams channel](#connect-a-teams-channel)
- [Web UI](#web-ui)
  - [Users and roles](#users-and-roles)
  - [Access list (allowed addresses)](#access-list-allowed-addresses)
  - [Name, logo, appearance and version](#name-logo-appearance-and-version)
- [Rules](#rules)
  - [Mailbox, order and numbering](#mailbox-order-and-numbering)
  - [Conditions](#conditions)
  - [Target folder, error folder and marking](#target-folder-error-folder-and-marking)
  - [Placeholders, search regex and link](#placeholders-search-regex-and-link)
  - [Actions](#actions)
  - [Watch: alert when expected mails do not arrive](#watch-alert-when-expected-mails-do-not-arrive)
  - [Hits, history and simulation](#hits-history-and-simulation)
  - [Focused Inbox ("Focused" / "Other")](#focused-inbox-focused--other)
  - [How the sender is determined](#how-the-sender-is-determined)
- [Run commands on Windows or Linux (MailRouter Executor)](#run-commands-on-windows-or-linux-mailrouter-executor)
- [Pop-ups via Message Router](#pop-ups-via-message-router)
- [Reminders](#reminders)
- [Folder clean-up](#folder-clean-up)
- [Deduplicate](#deduplicate)
- [E-mail notifications (logins, errors, daily status)](#e-mail-notifications-logins-errors-daily-status)
- [Monitoring with PRTG](#monitoring-with-prtg)
- [Backup and restore](#backup-and-restore)
- [Configuration reference](#configuration-reference)
  - [Environment variables (`.env`)](#environment-variables-env)
  - [config.yaml](#configyaml)
  - [Data files (`data/`)](#data-files-data)
  - [HTTP endpoints](#http-endpoints)
- [Behaviour in detail](#behaviour-in-detail)
- [Without Docker / command line](#without-docker--command-line)

## Quick start

1. Register an app in Entra ID with `Mail.ReadWrite` and `Mail.Send` for your mailboxes – see
   [App registration](#app-registration-entra-id).
2. `cp .env.example .env` and fill in tenant ID, client ID, client secret and a web password.
3. `mkdir -p data && cp config.example.yaml data/config.yaml` and enter your mailbox(es) under `mailboxes:`.
4. `docker network create backend` (once – see the note below), then `docker compose up -d --build`.
5. Open **http://localhost:8080**, log in with `MAILROUTER_WEB_USER` / `MAILROUTER_WEB_PASSWORD`, check
   *Settings → Test connection* and create your first rule under *Mail-Rules → Rules*.

Details follow below; every setting is listed in the [Configuration reference](#configuration-reference).

## Installation on Ubuntu with Docker

### 1. Install Docker (if not yet installed)

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2
sudo usermod -aG docker $USER   # then log out and in again
```

### 2. Unpack and configure

```bash
unzip mailrouter.zip && cd mailrouter
cp .env.example .env && nano .env            # tenant ID, client ID, secret, web password
mkdir -p data && cp config.example.yaml data/config.yaml
nano data/config.yaml                         # at least adjust "mailboxes:"
cp rules.xlsx data/                           # optional: use the example rules
```

### 3. Start

```bash
docker network create backend                 # once – the compose file uses this existing network
docker compose up -d --build
docker compose logs -f                        # watch the start
```

`docker-compose.yml` attaches the container to an **external Docker network `backend`** (handy to share it with a
reverse proxy container). It must exist before the start – create it once as above, or remove the `networks:` lines
from `docker-compose.yml` if you don't need it.

The UI then runs at **http://localhost:8080** (user and password from `.env`; if no password is set, a temporary
one is written to the log at every start). If `data/config.yaml` is missing, the container creates it from
`config.example.yaml` at the first start. The container runs as the unprivileged user `mailrouter` (UID 1000) and
has a Docker health check on `/healthz`. All data lives in `./data` – see [Data files](#data-files-data). Backing up
this folder (plus `.env`) is enough.

At every start the log shows the version and when the image was built, e.g.
`MailRouter 3.11.0 (build 2026-12-09 21:10 UTC, Python 3.14.2) – starting` – handy to check that an update is
really running (`docker compose logs | grep build`). The web UI footer shows it on mouse-over of the version. The
build date is written by `docker compose up -d --build`; started from a source checkout it shows `dev, files from …`
(override with the environment variable `MAILROUTER_BUILD_DATE`).

**Updating:** unpack the new version (keep `data/` and `.env`), then run `docker compose up -d --build`. Existing data is taken over automatically:
- An old `mailbox:` in `config.yaml` keeps working.
- The state database is migrated on start.
- A `rules.json` from an earlier (German) version is converted to the English format once; a backup is kept in `data/backups/`.
- Since 2.3 every rule has exactly one mailbox. On start, rules from earlier versions are rewritten once so that nothing changes: a rule with several mailboxes – or none, which meant "all" before 2.1 – becomes one rule per mailbox, named "Rule name (mailbox)". The log lists them; delete the copies you don't need. Since 3.35 "no mailbox = all mailboxes" only applies to rule files from before 3.2; a current rule without a mailbox stays without one and is skipped.

### Access from the network / HTTPS

The supplied `docker-compose.yml` publishes the port on all interfaces (`"8080:8080"`), i.e. the UI is reachable from the whole LAN via **plain HTTP**. Decide which way you want it:

- **With HTTPS (recommended):** put a reverse proxy in front and change the port line in `docker-compose.yml` to `"127.0.0.1:8080:8080"`, so the port is only reachable on the server itself. The session cookie gets the Secure flag automatically whenever the page is opened via HTTPS (`MAILROUTER_COOKIE_SECURE=1` forces it, `0` switches it off). Example with Caddy, which obtains the certificate automatically:
  ```
  mailrouter.your-company.com {
      reverse_proxy 127.0.0.1:8080
  }
  ```
- **Internal LAN only, without HTTPS:** keep `"8080:8080"`.

**Client IP behind the proxy:** the log (logins, failed logins) and the login lock-out use the client address from the proxy's `X-Forwarded-For` header (or `X-Real-IP`). This header is only accepted from trusted proxies – by default loopback and the Docker networks (`172.16.0.0/12`), i.e. a proxy on the Docker host or in another container. From anyone else it is ignored, so clients cannot fake their address. **Set the exact address or container name of your proxy** (`MAILROUTER_TRUSTED_PROXIES=172.20.0.5` or `MAILROUTER_TRUSTED_PROXIES=caddy`, or `none` without a proxy): with the default, a client that reaches the published port directly also comes from a Docker address (172.x.0.1) and could claim any IP – the access list would then not protect anything. Failed logins are limited to 10 per client address and 30 per user name (regardless of the IP) within 10 minutes; after that the login is refused for 10 minutes. **Which proxy?** The log names every proxy once, with the first request that comes through it: *Requests arrive via the proxy 172.20.0.5 (client address from its X-Forwarded-For header: 203.0.113.9).* While `MAILROUTER_TRUSTED_PROXIES` is not set, a warning right after it gives the entry to copy into `.env` – the container name of the proxy if Docker's DNS knows it, otherwise its IP. **Container names** are resolved through Docker's internal DNS (the proxy must share a Docker network with MailRouter) and again every minute, and right away when an unknown address sends a request – so a proxy that got a new IP after a restart keeps working. The log shows what a name resolves to (*MAILROUTER_TRUSTED_PROXIES: caddy resolves to 172.20.0.5*). If a proxy is not trusted, the log says so too (*Proxy header (X-Forwarded-For) from … ignored*) with the entry that would trust it. If the log still shows the proxy's address, set its IP or network in `.env`, e.g. `MAILROUTER_TRUSTED_PROXIES=192.168.10.5` (several separated by commas; `none` switches it off). With two proxies in a row (e.g. CDN + local proxy) also set `MAILROUTER_PROXY_HOPS=2`. nginx needs `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` – Caddy and Traefik send the header by default.

## Setup in Microsoft 365

### App registration (Entra ID)

1. Go to **App registrations → New registration**, e.g. named "MailRouter".
2. Under **Certificates & secrets** create a new client secret.
3. Put tenant ID, client ID and secret into `.env`.
4. Grant access to the mailboxes:

**Recommended: only these mailboxes** (Exchange "RBAC for Applications"). Do **not** grant any Mail API permissions in Entra for this. Then in Exchange Online PowerShell:

```powershell
Connect-ExchangeOnline
New-ServicePrincipal -AppId <CLIENT-ID> -ObjectId <OBJECT-ID of the enterprise application> -DisplayName "MailRouter"
New-ManagementScope -Name "MailRouter-Mailboxes" -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'inbox@your-company.com' -or PrimarySmtpAddress -eq 'support@your-company.com'"
New-ManagementRoleAssignment -App <CLIENT-ID> -Role "Application Mail.ReadWrite" -CustomResourceScope "MailRouter-Mailboxes"
New-ManagementRoleAssignment -App <CLIENT-ID> -Role "Application Mail.Send"      -CustomResourceScope "MailRouter-Mailboxes"
```

When you add a mailbox later, extend the scope (`Set-ManagementScope "MailRouter-Mailboxes" -RecipientRestrictionFilter "…"`). If a mailbox lacks permission, MailRouter keeps processing the others and reports the error on the dashboard and in the log.

**Simpler, but broad:** Microsoft Graph → *Application permissions* `Mail.ReadWrite` and `Mail.Send` with admin consent. The app can then read **all** mailboxes.

**Optional – expiry of the client secret:** with the additional application permission `Application.Read.All` (admin
consent) MailRouter reads once a day when its client secret expires and warns in time (dashboard, PRTG). Without it,
enter the date under *Settings → Monitoring → 4 · Client secret & updates*.

Then check under **Settings → Test connection**.

### Single sign-on with Entra ID

Users can sign in with their Microsoft account instead of a MailRouter password. Who may sign in is decided by a group in Entra ID; role and mailboxes are then assigned in MailRouter under **Users**.

Use a **second app registration** only for the sign-in – the MailRouter app above has application permissions on mailboxes and should stay separate.

1. **Group:** create a security group, e.g. "MailRouter users", and add the people who may log in. Optionally a second group, e.g. "MailRouter admins", whose members are always administrators. Note the **object IDs** of the groups.
2. **App registration** → *New registration*, e.g. "MailRouter Login":
   - *Supported account types:* only this organisation's directory (single tenant).
   - *Redirect URI:* platform **Web**, `https://mailrouter.your-company.com/auth/callback` (your public address + `/auth/callback`; for a test on the server itself `http://localhost:8080/auth/callback`).
   - No API permissions are needed besides the default `User.Read`.
3. **Certificates & secrets** → new client secret.
4. **Token configuration** → *Add groups claim* → tick **Groups assigned to the application**, for the ID token "Group ID". (This keeps the token small even for users in many groups.)
5. **Enterprise applications** → "MailRouter Login" → *Properties*: **Assignment required = Yes**; *Users and groups*: assign the group(s) from step 1. Only assigned people can then sign in at all – Microsoft already refuses everyone else.
6. Put the values into `.env` and restart (`docker compose up -d`):
   ```
   MAILROUTER_SSO_CLIENT_ID=<client ID of "MailRouter Login">
   MAILROUTER_SSO_CLIENT_SECRET=<secret>
   MAILROUTER_SSO_GROUP=<object ID of "MailRouter users">
   MAILROUTER_SSO_ADMIN_GROUP=<object ID of "MailRouter admins">
   MAILROUTER_BASE_URL=https://mailrouter.your-company.com
   MAILROUTER_COOKIE_SECURE=1
   ```
   `MAILROUTER_SSO_ADMIN_GROUP` is optional. The tenant is taken from `MAILROUTER_TENANT_ID` (or `MAILROUTER_SSO_TENANT_ID`). Don't put comments at the end of a line in `.env` – Docker would treat them as part of the value.

How it behaves:
- The login page shows **Sign in with Microsoft**. The admin from `.env` stays available under *Emergency login* – e.g. when Entra is not reachable. Other local logins with a password are switched off.
- On the **first sign-in** a user is added as *read-only without mailboxes* and sees nothing until an administrator assigns a role and mailboxes under **Users**. You can also add a user **in advance** with their Microsoft user name (UPN) – the role and mailboxes then apply from the first sign-in.
- Users are recognised by their Entra object ID, so a renamed UPN keeps role and mailboxes.
- Group memberships are checked at each sign-in; a session lasts at most 12 hours. Disabling or changing a user in MailRouter applies immediately.
- Logging out ends the MailRouter session only, not the Microsoft session.

### Connect a Teams channel

The old "Incoming Webhook" connectors (Office 365 connectors) were switched off in May 2026, so a Workflows webhook is used instead:

1. In the Teams channel open **••• → Workflows** and choose **"Post to a channel when a webhook request is received"**.
2. Enter the generated URL with a name in the UI under **Settings → Teams channels**.
3. Check it with **Test**. In rules you then just pick the name.

## Web UI

Side menu on the left (on a phone it opens with ☰): **Dashboard** · **Mail-Rules** (Rules, Processed mails, Inbox check, Regex library, Clean-up, Deduplicate) · **Mail-Reminders** (Reminders, Templates, Customers, Mail recipients) · **App-Settings** (Settings, Logs, Users, Access, Executors). Power users see Mail-Rules (without Regex library and Clean-up), Mail-Reminders (without Customers and Mail recipients) and App-Settings → Logs; read-only users the same without Templates.

Row actions in all lists are small icon buttons at the end of the row (tooltip = what they do, delete asks first);
the main one (*Preview*, *Done*, *Open*) stays a text button.

| Page | What you do there |
|---|---|
| **Dashboard** | A status line (service state, next run, mailboxes), three tiles with the numbers of the last 24 h and the last 7 days compared with the 7 days before, reminders overdue / due within 7 days (grouped by customer) plus a 30-day timeline, rule hits per day (14 days), results as a stacked bar (24 h / 7 days), top rules (30 days, with trend), problem rules (error rate), mails without a rule by sender with **+ Rule** (new rule with that sender), active rules without hits for 30 / 60 / 90 days, activity per mailbox (*quiet* after 48 h without mail), actions per type, rules at their rate limit, executor state, a heat map of the mails per weekday and hour (28 days), runs of the last 24 h (duration, Graph throttling HTTP 429, failed runs), system state (version and update, client secret expiry, size of the processing history, last clean-up, copies of the rules file, last backup downloaded), last run with details, recent errors. Buttons *Run now* and *Pause*; *Dry run* (changes nothing), *Reload folders* and *Reprocess inbox …* are in the **⋯** menu. |
| **Mail-Rules → Rules** | Rules grouped by mailbox, with a mailbox selection (remembered in the browser), search and a filter for active / disabled / faulty rules and rules without hits. Per rule the hits of the last 30 days, failed ones and the last hit. Create, edit, duplicate, enable/disable and delete rules – each for exactly one mailbox, with the target folders of that mailbox to choose from. Export/import as JSON (the export contains the selected mailboxes). Test a sample mail against the rules of a mailbox (⋯ menu); **▶ Simulate** on the newest real mails; **History** of all changes with restore. |
| **Mail-Rules → Processed mails** | All processed mails with state, rule, folder and error text, with filters and search. **Process again** (icon at the end of the row) moves a mail from the error folder back to the inbox. |
| **Mail-Rules → Inbox check** | The newest mails currently in the source folder – Focused *and* Other – and how MailRouter sees each of them (processed, not yet processed, ignored because received before the start date, …). |
| **Mail-Rules → Clean-up** | Per mailbox (administrators only): folders whose mails are deleted after a chosen age (e.g. *Inbox/Monitoring* after 30 days). Runs daily at a chosen hour; *Preview* only counts, *Run clean-up now* deletes right away – for all folders or one. Grouped by mailbox with mailbox selection, search and a filter (disabled, with errors, permanently, with subfolders, …). |
| **Mail-Rules → Deduplicate** | Per mailbox and folder: similar mails (same sender, similar subject and text – e.g. repeated status mails) are grouped; the newest *N* of each group stay, the others are moved to a target folder. Own interval per entry, *Preview* with a trial similarity, *Run now*, recent runs. See [Deduplicate](#deduplicate). |
| **Mail-Reminders → Templates** | The templates every reminder mail is based on (name, subject, text, plain text or Markdown) – a changed template changes the next mail of all its reminders; each template lists the reminders using it. Each owner decides who may use a template – only them, chosen users or all users. See [Reminders](#reminders). |
| **Mail-Reminders → Mail recipients** | The addresses reminders can be sent to – address, display name (for `{username}`), active, and who may use it (administrators only). See [Reminders](#reminders). |
| **Mail-Reminders → Customers** | The customer list offered in the reminder form (administrators only; per customer they decide who may pick it – all users or chosen users). See [Reminders](#reminders). |
| **Mail-Reminders → Reminders** | Reminder mails before a due date (e.g. certificate renewals), per mailbox – the closer the date, the more often. *Done* sets the next due date. Grouped by mailbox and within it by customer, with mailbox selection, search, a filter (overdue, due within 7 days, running, disabled, with errors, …) and a customer filter. See [Reminders](#reminders). |
| **App-Settings → Settings** | Name, logo and favicon of the application, mailboxes (each with its own folders), default folders, interval, log level, how long the processing history is kept, Teams channels and webhooks by name, default texts of the actions. Buttons to test the connection to all mailboxes and to send a Teams test message. E-mail notifications, monitoring with PRTG and backup / restore, see [Notifications](#e-mail-notifications-logins-errors-daily-status), [Monitoring](#monitoring-with-prtg) and [Backup](#backup-and-restore). |
| **App-Settings → Executors** | Windows / Linux machines that rules can run commands on (administrators only): add, test, activate / deactivate, run a test command. See [Run commands on Windows or Linux](#run-commands-on-windows-or-linux-mailrouter-executor). |
| **App-Settings → Logs** | Live view of the log file with level filter, search and download. |
| **App-Settings → Users** | Further logins with a role and assigned mailboxes (administrators only), see [Users and roles](#users-and-roles). |
| **App-Settings → Access** | IP addresses, networks and DNS names from which the UI may be used at all (administrators only), see [Access list](#access-list-allowed-addresses). |

### Users and roles

The login from `.env` (`MAILROUTER_WEB_USER` / `MAILROUTER_WEB_PASSWORD`) is the **built-in administrator** – it always works and cannot be disabled or deleted in the UI (like every login it is only refused for 10 minutes after too many failed attempts). Under **Users** administrators create further logins (stored with hashed passwords in `data/users.json`):

| Role | May do |
|---|---|
| **Administrator** | everything: all mailboxes, dashboard, settings (incl. adding mailboxes), users, access list, executors, regex library, customers, mail recipients, clean-up, runs, full scans |
| **Power user** | create, change, duplicate, delete, import and export rules for the **assigned** mailboxes; *Process again* for their mails; reload folders; test search regexes; reminders and templates of their mailboxes |
| **Read-only** | only view rules, processed mails, inbox check, reminders and logs of the **assigned** mailboxes; mark reminders as *Done* |

With [single sign-on](#single-sign-on-with-entra-id) the users come from Entra ID instead of being created with a password here. Each user can be assigned any number of mailboxes – or none (then they see nothing). Power users and read-only users only see the processed mails and the log entries (lines tagged `[mailbox]`) of their mailboxes; the dashboard, clean-up, settings and user management are hidden for them. Changes to a user (role, mailboxes, disabled, new password) apply to an open session immediately. Every user can change their own password by clicking their name in the top bar.

What only administrators may put into a rule (since 3.35): an own search regex (also not via Extra JSON), an own executor command line (`inline`), a sender (`from`) outside their own mailboxes and webhook / Teams addresses that point into the own network (private, loopback or link-local addresses). Patterns with nested repetitions like `(a+)+` or `(\w+\s?)*` are refused for everybody when a rule or a library regex is saved – they can take minutes on a long mail and stop the processing of all mailboxes. Rules saved before keep running. *Try it on a sample text* (regex test) is available to administrators and power users only.

**Time limit for regexes (4.17):** every regex that runs on a mail (search regex, `re:` senders, keywords and attachment names, value keywords) is stopped after **2 s** (module `regex`, see `mailrouter/saferegex.py`). A stopped regex counts as "no match" (its `{regex-…}` values stay empty), the mail is processed further (e.g. by the next rule), and *Processed mails* shows "regular expression stopped after 2 s …" at the mail. Before, a regex with catastrophic backtracking – typically many `.*?` in a row with `(?s)`, on a mail where a later part is missing – kept the worker at 100 % CPU and no mail was processed. The regex test warns with **slow** if a pattern is fast on the sample but takes over 1 s when the sample is cut off at 75 / 50 / 25 % and filled up to 30 000 characters; the fix is usually an atomic group `(?>…)` per part. In addition the worker now waits **one interval** (`poll_interval_seconds`) after a start before its first scheduled run – time to switch off a rule that causes trouble; *Run now* still runs at once.

**Processed mails → Text (4.17.1):** shows the text of a mail exactly as the rules see it (Graph's text version of the body, read live wherever the mail is now; tabs and carriage returns marked) and – if the rule that handled it has a search regex – the values the regex finds in it, "no match" or the timeout. For the case "the regex test finds the values, but `{regex-…}` stay empty in the actions": the sample in the test is often the HTML source or a copied mail, not the text Outlook gives MailRouter. Writers with edit rights on the mailbox only.

### Access list (allowed addresses)

Under **Access** administrators can restrict from where MailRouter may be used at all. Everybody else gets "Access denied" – before the login page. Entries can be:

- an IP address (`203.0.113.7`) or a network (`192.168.10.0/24`, IPv6 too),
- a **DNS name** (`home.dyndns.org`) – for dynamic addresses. Names are looked up every 60 seconds and additionally right away when an unknown address connects (at most every 15 seconds), so a new dynamic address works within seconds. If a lookup fails, the last addresses of the name stay valid for up to one hour.

The list is stored as a plain text file **`data/access.txt`**, so it can be edited with any editor – also while MailRouter is stopped. Changes to the file apply within a few seconds, without a restart:

```
enabled: yes
192.168.10.0/24          # office
admin-home.dyndns.org    # admin at home
```

`enabled: no` or an empty list means no restriction. When saving in the UI, MailRouter refuses a list that would lock out your own current address ("+ My address" adds it). **Locked out anyway?** Edit `data/access.txt` on the server (add your address or set `enabled: no`). Behind a reverse proxy the client address from `X-Forwarded-For` is checked – see *Client IP behind the proxy* under [Access from the network / HTTPS](#access-from-the-network--https). The Docker health check `/healthz` is always reachable.

### Name, logo, appearance and version

**Name, logo & favicon:** *Settings → General* – the name replaces “MailRouter” in the title bar, on the login page and in notification and status mails, and is the placeholder `{appinstance}` in reminders and rule actions. An uploaded logo (PNG, JPG, GIF, WebP or SVG, ≤ 512 KB) replaces the ✉ and is the placeholder `{applogo}` in Markdown reminders (sent as embedded image – use PNG/JPG, Outlook does not show SVG); the favicon (ICO, PNG, SVG or GIF, ≤ 256 KB) replaces the built-in one. Stored in `data/branding/`, part of the backup.

**Top bar:** the title of the page, the state of the background service (administrators: *Active · next run 18:56*, *Paused* or *Service stopped* – a click opens the dashboard), the appearance button and the user menu (*Change password*, *Log out*).

**Lists and forms:** every list has its filters in one line (search, state, *Mailboxes ▾*) with the active filters as removable chips, a state dot per row and the row's buttons in a **⋯** menu (the main one, e.g. *✓ Done* of a reminder, stays visible). Longer forms (rules, reminders) show one step at a time; the settings have their sections in a menu on the left. Long help texts are folded behind a small **i** next to the field name. Confirmations such as “Rule saved.” appear briefly at the bottom right; warnings stay on the page.

**Light / dark mode:** the button in the top bar switches between *Auto* (follows the system), *Light* and *Dark*. The choice is stored with the user (`data/users.json`, for the built-in administrator there too) and applies on every device. Users change it themselves (button or *My account*); administrators can also set it in the user form.

The version number is shown at the bottom of every page; the changes per version are listed in `CHANGELOG.md`.

## Rules

The rule form only shows the fields the selected actions need, and folder names are suggested from the mailbox. Before every change MailRouter keeps a backup of the rules (`data/backups/`, last 20 versions).

### Mailbox, order and numbering

- **Mailbox (required):** every rule belongs to exactly one configured mailbox and is only applied to mails in that mailbox. If only one mailbox is configured, it is preselected for new rules. Need the same rule for another mailbox? Duplicate it (⧉) and pick the other mailbox. A rule whose mailbox is removed from the settings is skipped (shown as an error) until you assign another one.
- **The first matching rule wins**, evaluated by rule number (lower number first).
- **Groups = mailboxes, numbered:** every mailbox has a **number** (*Settings → General → Mailboxes*, column *No.*; in `config.yaml` the key `number`). The mailboxes are processed in this order, and rules, reminders and clean-up folders are listed and run mailbox by mailbox in this order – the number is shown in front of each group. **Rule numbers count per mailbox**: a new rule gets the highest number of its mailbox + step (the form follows a change of the mailbox), so every user sees a complete numbering for the mailboxes they may see. **Start and step** are set per mailbox (*Settings → General → Mailboxes*, columns *Start* and *Step*, default 10 / 10; in `config.yaml` `number_start` / `number_step`) and apply to rules and clean-up folders. **⇅ Renumber** in each mailbox group (rules and clean-up) numbers its entries start, start + step, … in their current order – the order does not change; for rules the history records it. On the first start of 3.2 the rules of every mailbox are numbered 10, 20, 30 … in their previous order (entry in the rule history; the order does not change). Inside a mailbox, reminders stay sorted by due date and clean-up folders by name.

### Conditions

- **Senders:** exact address, `*@company.com`, `@company.com` (incl. subdomains), `re:<regex>`, `name:<display name>` (wildcards allowed, e.g. `name:*Backup*`) or `*` for everyone.
- **Keywords:** searched in subject, body or both; *any* (OR) or *all* (AND); regex with `re:`.
- **Keywords with values of the search regex:** `{name}=value` compares a value the rule's search regex (own or from
  the library) found instead of searching the text – `name` is a named group `(?P<name>…)` (also written
  `{regex-name}`). Example: search regex `Benutzer:\s*(?P<username>[^\n]+)` and keyword
  `{username}=Hermanns`.
  - `{name}=value` equal – not case-sensitive, spaces at both ends ignored, several spaces count as one; spaces and
    special characters are simply part of the value (`{username}=Jörg Hermanns (IT/Köln)`)
  - `{name}!=value` not equal · `{name}=Herm*` wildcards `*` / `?` · `{name}=re:^4\d{3}$` regular expression
  - `{name}="Muster; Anna*"` – in double quotes taken literally (no wildcards, `;` allowed, `""` = one quote)
  - `{name}=` nothing found · `{name}!=` something found
  - They count like other keywords (OR / AND) and work in the sub-rules of detailed rules too. Only the first match
    counts for a named group. Saving checks that the name exists in the rule's search regex.
- **Inbox tab:** *Focused and Other* (default), *Focused only* or *Other only* – see [Focused Inbox](#focused-inbox-focused--other) below.
- **Attachments:** *with or without* (default), *only with attachments*, *only without attachments*, optionally **file name patterns** like `*.pdf; Rechnung*.xlsx; re:^INV-\d+` – at least one attachment has to match one pattern. Inline images do not count. The names are only read (one Graph request) when a rule with patterns gets that far. In detailed rules per sub-rule.
- **Time:** only for mails received on chosen **weekdays** and/or within a **time window** (local time, `TZ`); a window ending before it starts runs over midnight, e.g. Mon–Fri 18:00–07:00 for out-of-hours mails. Applies to the whole rule in both modes.
- **Only process if newsletter detected:** the rule then only applies to newsletters and bulk mails, recognised by the mail headers: `List-Unsubscribe` / `List-Unsubscribe-Post` (unsubscribe link – mandatory for bulk senders at Gmail, Yahoo and Microsoft), `List-Id`, `Precedence: bulk` or `list`, and the headers of mailing tools (Mailchimp, SendGrid, Salesforce Marketing Cloud, CleverReach, `X-Campaign…`). Sender and keywords still have to match (sender `*` = every newsletter); all other rules work as before. The headers are read only when such a rule gets that far for a mail (one extra Graph request). The log names the header that was found; *Sender details* on the Inbox check page shows for any mail whether it counts as newsletter. Note: discussion mailing lists also carry `List-Id` and therefore count as newsletters too.
- **Simple or Detailed:** each rule is *Simple* (one set of senders and keywords, as described above) or *Detailed*. A detailed rule consists of several **sub-rules** – each with its own senders, keywords, "search in" and keyword logic – linked with **AND** / **OR**. **Brackets** group sub-rules and can contain further brackets (up to 4 levels, at most 50 sub-rules), so conditions like `((1 OR 2) AND (3 OR 4)) OR 5` are possible. In the form: *+ Sub-rule* and *+ Bracket* add elements, each bracket has its own AND/OR choice, *Remove bracket* deletes it with its content, *Unwrap* keeps the content; the formula is shown live in the form. Every sub-rule can have a **label** (4.13, e.g. the customer system): it is the heading of the sub-rule, `{match_label}` in the actions (the labels of all matching sub-rules, comma-separated; empty for a simple rule), shown and searchable in *Processed mails*, and the watch watches every label on its own. A sub-rule can also have its own **target folder on success** (4.15; chosen with the same folder picker as the target folder of the rule, incl. *+ New folder …*): if it matches, the mail goes there instead of the target folder of the rule (empty = the rule's folder; with several matching sub-rules the first one with a folder counts; not used when the rule deletes the mail). Inbox check, *Test a sample mail*, the simulation and `test-rule` show that folder. A click on the heading folds a sub-rule (*Collapse all* / *Expand all*; with more than 3 sub-rules they start folded). Switching a rule to *Detailed* takes over its simple condition as sub-rule 1; switching back keeps the detailed condition for later. Inbox tab and the newsletter check apply to the whole rule in both modes.

### Target folder, error folder and marking

- **Target / error folder:** chosen from a list of the folders that exist in the rule's mailbox; switching the mailbox reloads the list. *New folder …* asks for the folder it goes under (default: the inbox) and its name; it is created on first use. If the folder list cannot be loaded (e.g. missing permission), a text field for the whole path appears instead.
- **Mailbox language:** the lists show the real folder names of each mailbox (*Posteingang*, *Bandeja de entrada* …, read from Graph). *Inbox*, *Archive*, *Sent Items*, *Deleted Items*, *Junk Email* and *Drafts* – and the German names – always mean these folders, whatever the language of the mailbox; a saved `Inbox/Invoices` is shown as `Posteingang/Invoices` in a German mailbox (same folder). Use the English names for defaults in the settings that apply to several mailboxes.
- **When moving: mark as read, categories, flag, importance:** under the target folder. Right before the mail is moved to the target folder MailRouter can mark it as read, add **Outlook categories** (existing ones stay; a category not yet defined in Outlook appears without colour), set a **flag** (without or with a due date *today + N days*) and the **importance** (low / normal / high). The importance is also set on the mails the rule sends – *send_mail*, *forward* and *reply* (also when the mail itself goes to the error folder). Not for mails that go to the error folder or are deleted. If this fails (it needs the same `Mail.ReadWrite` permission as moving), only a warning is logged and the mail is still moved.
- **New folders in Outlook:** click **↻ Reload folders** – in the rule form (for that mailbox), on the Rules page or on the dashboard (all mailboxes). No restart needed. Otherwise the lists refresh by themselves after 5 minutes.
- **Folder list depth:** *Settings → Processing* sets how many folder levels the lists show (default 10, 1–50). It only affects the lists – moving into deeper folders always works. If a folder was renamed or recreated in Outlook, MailRouter looks it up again automatically when moving fails.

### Placeholders, search regex and link

- **Placeholders** in subject and message: `{subject} {sender} {sender_name} {received} {preview} {body} {rule} {match_label} {mailbox} {inbox_tab} {link} {appinstance}` (`{appinstance}` = name of the application, see Settings).
- **Default texts** (4.14, administrators: *Settings → Default texts*): subject and message of every action (send_mail, forward, reply, teams, webhook, executor, messagerouter) and of the watch alerts (*alert*, *back again*). Switching an action on in a rule fills its empty fields with them as real text, to be changed there. Existing rules keep their texts. An empty field at run time uses the current default for the Teams title and text, the *send_mail* message, the Message Router title and the watch texts; the optional texts stay empty. Stored in `settings.json` (`text_defaults`, only the texts that differ from the built-in ones); *Reset to built-in texts* removes them.
- **Maximum length:** every placeholder – in rules and reminders – takes an optional maximum length after a colon: `{body:512}` inserts at most 512 characters; a longer value is cut and ends with “…”.
- **Only with a value:** `[[Phone: {customer_phone}]]` – in rules and reminders – shows the part only if every placeholder in it has a value (not empty); otherwise it is left out completely, and a part on a line of its own takes the line along. Parts can be nested (a part without own placeholders is shown if a part inside it is shown); `[[…]]` without a placeholder stays as it is. The **[[ … ]]** button next to the placeholders wraps the selected text.
- **Search regex** (optional, per rule, up to 4,096 characters in a multi-line field – line breaks typed there only help reading and are removed when saving; use `\n` to match a line break): a regular expression searched in the mail text (not case-sensitive) – *Search regex in* chooses **Body** (default), **Subject** or **Subject + body** (subject, a line break, then the body; `\A` or `(?m)^` mark the start of the subject line); its **named groups** `(?P<name> … )` fill the placeholders `{regex-name}` (value of the first match) for Teams, mail, forward, reply, webhook, executor and Message Router – e.g. `Order (?P<order>\d+) from (?P<customer>\S+)` on “Order 4711 from ACME” → `{regex-order}` = 4711, `{regex-customer}` = ACME; for the executor they are also sent as `{param:regex-name}`. Groups without a name give no placeholder (the numbered `{searchregex1}` … `{searchregex9}` were removed in 3.27 – a rule still using them shows an error). In the rule form the named groups of the chosen regex appear as chips below the keywords (a click inserts `{name}=`) and in the hints. Placeholders without a value stay empty; `.` does not cross line breaks (use `[\s\S]` for that). *Try it on a sample text* in the rule form shows the result.
- **Regex library** (*Mail-Rules → Regex library*, administrators only): search regexes with a name, a description and
  who may use them – *all users* or *only chosen users* (administrators always). In the rule form, *Search regex*
  offers *none*, the library regexes available to the user and – for administrators – an *own regex* typed into the
  rule (*save in the library …* turns it into a library entry). **Only administrators write search regexes:** other
  users choose from the library; an own regex an administrator put into a rule stays unchanged when they save it, and
  rules they import lose own regexes and library regexes not available to them. A rule refers to a library regex by
  its id, so a changed regex applies to all its rules from the next run; a regex that is still used cannot be deleted
  (its page lists the rules). *Search regex in* stays a setting of the rule. The library is stored in
  `search_regexes.json` next to the rules file and is part of the backup.

  **Named groups** make longer patterns readable: every `(?P<name> … )` becomes the placeholder `{regex-name}` – the
  prefix `regex-` means a group name can never clash with a built-in placeholder such as `{subject}` or `{link}`.
  Group names consist of letters, digits and `_` (Python rules). The value comes from the **first** match of the
  pattern; a group that did not take part in it (optional part missing) or no match at all gives an empty value.
  Maximum length works as usual (`{regex-file:80}`). Example:

  ```
  (?ms)^(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2}) Event <(?P<event>[^>]+)>(?:.*?^PID:\s*(?P<pid>\d+))?
  ```

  on a mail with “2026-12-10 08:15:00 Event &lt;Backup&gt; …” and a line “PID: 4711” gives `{regex-date}` = 2026-12-10,
  `{regex-time}` = 08:15:00, `{regex-event}` = Backup, `{regex-pid}` = 4711. Inline flags such as `(?ms)` at the
  start are allowed (`s`: `.` also crosses line breaks).

  **Test with an original mail:** in *Try it on a sample text* drag a mail file onto the field (or click it to choose
  one) – **.eml** (e.g. saved from Outlook on the web or Thunderbird), **Outlook .msg** or **plain text**, up to
  30 MB. Subject and text are filled in and the test runs right away. Like MailRouter (which gets the text version of
  the body from Graph) the plain-text part is used, otherwise the HTML part converted to text – line breaks of an
  HTML-only mail can differ slightly from what Graph returns. The file is only read, not stored.
- **Link to the mail** (`{link}` and the *Open mail* button of Teams cards): with `MAILROUTER_BASE_URL` set it points to MailRouter (`/open/<mailbox>/<id>`), which looks up where the mail is *at the moment of the click* and forwards to Outlook on the web – so it still works after the rule moved the mail to its target folder (or to the error folder or Deleted Items). By default the Outlook deeplink **in the mailbox of the rule with the immutable ID** is used (`outlook.office.com/mail/<mailbox>/deeplink/read/<ID>`), which works for shared mailboxes and survives later moves; the user needs full access to that mailbox. Opening needs a MailRouter login that may see the mailbox. *Processed mails* has an **Open ↗** button per mail and, for administrators, a **link test** showing all link variants side by side – choose the one that works in your tenant there. Without `MAILROUTER_BASE_URL` that deeplink is put into the card directly (no MailRouter login needed, but the variant chosen in the link test does not apply).

### Actions

Every action is a card with an icon, its name and a switch; switched on, its settings open right below it (with its
limit); the *search regex* has its own step before the actions. **Every action has its own recipients, subject and
message** – e.g. a short Markdown text for *teams* and a longer one for *forward*. Filled fields that no chosen action
uses any more are collected under *Not used*.

In the JSON export the fields are named after the action: `send_mail_recipients`, `send_mail_subject`,
`send_mail_message`, `forward_recipients`, `forward_message`, `reply_message`, `teams_subject`, `teams_message`,
`webhook_message`, `executor_message`. Up to 3.19 these were the three shared fields `recipients`, `subject` and
`message`: on the first start of 3.20 their values are **copied** into the fields of every chosen action that used them
(if no chosen action used a value, into all actions that could, so nothing is lost – entry *upgrade 3.20* in the rule
history). An import with the old field names is converted the same way.

| Action | What happens | Needs |
|---|---|---|
| `send_mail` | send a new mail | Recipients, Subject |
| `forward` | forward the original incl. attachments; *Message* is put on top (line breaks kept, also in HTML mails) | Recipients |
| `reply` | reply to the sender; *Message* is put on top of the quoted mail (line breaks kept) | Message |
| `teams` | post a card to a Teams channel | Teams channel |
| `webhook` | send the mail data as JSON to a URL (ticket system, n8n, …) | Webhook |
| `executor` | run a command on a Windows or Linux machine via MailRouter Executor, the mail is sent along as `.eml` – see [Run commands on Windows or Linux](#run-commands-on-windows-or-linux-mailrouter-executor) | Executor, Executor command |
| `messagerouter` | show a pop-up to logged-on Windows users – see [Pop-ups via Message Router](#pop-ups-via-message-router) | Recipients, Message Router set up in the settings |
| *(none)* | no action – the mail is only filed (before 4.3.0 the action `move`; old rules and files with `move` still work) | Target folder |
| `delete` | delete the mail instead of moving it | Delete mode |

**Delete** is always the last step and replaces the target folder. It can be combined with other actions (e.g. `teams` + `delete`). The mail is only deleted if all other actions succeeded; otherwise it goes to the error folder as usual. Delete modes:
- **trash** (default): moved to "Deleted Items", recoverable in Outlook or via *Process again*.
- **permanent**: no longer visible in Outlook, cannot be processed again.

### Watch: alert when expected mails do not arrive

A rule can also notice that its mails **stop coming** – e.g. the nightly “[Success]” mail of the backup. Step
**Watch** of the rule form (off by default): *Alert after* N hours without a mail matching this rule, *Repeat every* M
hours (0 = once), optionally *Only alert on* weekdays and a time window (outside it the alert waits for the window
start; the hours count all the time), the **alert actions** `send_mail`, `teams`, `webhook`, `executor`,
`messagerouter` (each with its own fields; everything that needs a mail is not available) and *Send “back again”*
(own subject and text, sent over the same channels when the next mail arrives after an alert). Placeholders:
`{rule}`, `{match_label}`, `{mailbox}`, `{last_seen}`, `{silent_hours}`, `{threshold}`, `{appinstance}`. A webhook gets
`{"event": "watch_alert" | "watch_back", "rule", "match_label", "mailbox", "last_seen", "silent_hours", "threshold_hours", "subject",
"message"}`, an executor the key `watch` (the mail fields carry the alert texts, no `.eml`).

- The hours count from the **received time** of the newest mail the rule matched – mails processed late (backlog
  after a downtime) do not cause a false alarm. Only the **first matching rule** counts, so the watched rule must not
  be preceded by a rule that takes the same mails.
- **Many systems in one rule** (4.12): in a *detailed* rule every **label** of the sub-rules (e.g. the customer
  system) is watched on its own – own alarm, repeat and “back again”, optionally its own hours (*Watch: own hours*,
  empty = the rule's); sub-rules with the same label count together. `{match_label}` is that label (empty for a rule
  watched as a whole). Without labels the rule is watched as a whole. A detailed rule has up to 50 sub-rules.
- The watch starts with the first mail after it was switched on (rule list: *waiting for the first mail*); switching
  the watch or the rule off forgets it.
- MailRouter's own problems win: no check for a mailbox that could not be read or still has unprocessed mails, none
  while processing is paused, and the time before a restart floor (*after a downtime: only new mails / N days*)
  counts as seen. Every alert is logged as a warning; failed channels are retried after 15 minutes.
- The rule list shows *last mail 3 h ago* or, in red, *no mail for 30 h* (filter *watch: no mail for too long*); the
  dashboard lists the rules in alarm; PRTG has the channel *Watch alarms* (no effect on *Health*).

*Advanced* (**Extra JSON**) takes additional parameters as JSON, e.g. `{"cc": ["boss@company.com"], "html": true}`, `{"reply_all": true}`, `{"from": "noreply@company.com"}` or `{"method": "PUT", "headers": {"X-Api-Key": "…"}}`. The keys per action:

| Action | Extra JSON keys |
|---|---|
| `send_mail` | `cc` (list of addresses), `html` (`true` = message is HTML), `from` (sender mailbox; default: *Settings → Processing → Sender for action “send_mail”*, otherwise the mailbox the mail arrived in) |
| `reply` | `reply_all` (`true` = reply to all) |
| `teams` | `show_link` (`false` = no *Open mail* button on the card) |
| `webhook` | `method` (default `POST`), `headers` (object; placeholders allowed) |
| `executor` | `params` (object, sent as `{param:NAME}`), `send_eml` (`false` = no `.eml`), `inline` (own command line – administrators only) |

The search regex cannot be set via Extra JSON. With `"html": true` the values from the received mail ({subject}, {body}, …) are inserted as text, never as HTML. *reply* does not answer automatic mails (out-of-office notes, bounces, newsletters: `Auto-Submitted`, `Precedence: bulk`, mailing lists, `noreply@…`) – that would create mail loops. Webhooks and Teams posts do not follow redirects.

**Limits** (optional, per rule – at the bottom of each action's settings): for *send_mail*, *forward*, *reply*, *teams*, *webhook*
and *executor* each a switch and **at most N per X minutes** (1–10,000 per 1–10,080 minutes, i.e. up to 7 days;
default 10 per 60). It counts how often this rule ran that action in the last X minutes (sliding window, stored in
the state database, so it survives restarts). When the limit is reached only that action is skipped – logged as a
warning `⏸ forward skipped – limit of rule '…' reached (10 of max. 10 in 60 min)`; the other actions run, the mail is
still **moved or deleted** as usual and the **rule hit is counted**. Skipped actions are not made up later. Only
successful runs count; the actions are counted even while a limit is switched off, so a newly switched-on limit
applies right away. In the JSON export and the table import the field is `limits`, e.g.
`{"forward": {"enabled": true, "max": 10, "minutes": 60}}`.

**Adding your own action:** create a file in `mailrouter/actions/` with a class that has `name`, `label`, `fields`, `validate()` and `run(ctx)`, decorate it with `@register`, import it in `actions/__init__.py` and add its form fields to `web/templates/rule_form.html` – the docstring of `mailrouter/actions/__init__.py` and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) describe the details.

### Hits, history and simulation

- **Note (4.16):** every rule has an optional free **note** (step *General*, up to 2000 characters, line breaks kept). The rule list shows it in the column *Note* instead of the condition, which made the list hard to read; the search still finds senders, keywords and labels of the condition and also the note. Part of the JSON export; an Excel/CSV import reads the column *Note* (also *Bemerkung*); changes are in the rule history.
- **Hits:** the rule list shows per rule how many mails it handled in the last 30 days, how many of them failed and when it last matched; filters *no hit in 30 days*, *never hit* and *actions failed*. Kept for 400 days independent of the processing history. The dashboard shows the hits per day.
- **History:** every change to a rule (form, On/Off, duplicate, delete, import) is recorded with the user and the complete rule – *Rules → History* or at the bottom of the rule form. Pointing at a changed field shows old → new; **↺ Restore** brings back an earlier version or a deleted rule (the current version stays in the history). The last 5,000 changes are kept in `data/rule_history.jsonl`.
- **Simulate:** *Rules → ▶ Simulate* reads the newest mails (up to 50) of the source folder completely – text, headers, attachment names – and shows which rule would match, what it would do and which other rules match too. Nothing is changed.

### Focused Inbox ("Focused" / "Other")

"Focused" and "Other" are **not separate folders** – they are two views of the same Inbox folder, distinguished by a property on each message. MailRouter reads the whole Inbox and therefore always processes both tabs.

If mails in "Other" seem to be ignored, open **Inbox check**. The most common reasons are shown there per mail:
- **Ignored – received before start date:** MailRouter only processes mails that arrived after its first start (or after `process_since`). Older mails can be processed with **⟳ Reprocess inbox** on the dashboard.
- **No rule:** the mail was checked, but no rule matched (newsletters, for example, often come from senders no rule covers). It stays in the Inbox.
- **Not processed yet:** it will be picked up in the next run.

With the rule condition **Inbox tab** you can also treat the two tabs differently, e.g. delete status mails only in "Other".

### How the sender is determined

Graph does not always deliver a usable sender address in its `from` field – for some (mostly Exchange-internal) mails it contains an internal Exchange address (`/O=EXCHANGELABS/…`, "LegacyExchangeDN") or no address at all, although Outlook shows a sender. MailRouter therefore checks, in this order:

1. Graph `from`
2. Graph `sender`
3. the internet headers `From`, `Sender`, `Return-Path` (read only when 1 and 2 give no address)
4. an e-mail address used as display name – devices such as switches or scanners often send with an empty address but put their address into the name (e.g. `sw01@company.com`); then normal patterns like `*@company.com` match

The display name is always kept and shown as "Name <address>" (or "Name (no address)"). On **Inbox check**, **Sender details** shows per mail what Graph returns (`from`, `sender`, `replyTo`, sender-related headers) and which address MailRouter uses. If no address can be found (Exchange-internal mails have no internet headers), match such senders by display name with `name:…`.

<a id="run-commands-on-windows-mailrouter-executor"></a>

## Run commands on Windows or Linux (MailRouter Executor)

**MailRouter Executor** is a separate small service (project
[`mailrouter-executor`](https://github.com/joerg-hermanns/mailrouter-executor), for Windows Server, Windows 10/11 and
Linux with systemd) that runs commands configured *on that machine* when a rule calls it – e.g. import the mail into a
ticket system, save attachments to a share, start a script. The complete mail (`.eml` with attachments, fetched via
Graph) and its data are sent along. Several executors can be configured, each rule chooses one.

**Set up in the web UI:** *App-Settings → Executors* (administrators) – **+ New executor**, paste the block that
`python -m executor add-client mailrouter-prod` prints on the executor machine into *Fill in from add-client* (fills
in name, URL, client id, secret and fingerprint), **Test connection**, **Save**. Changes apply at once, no restart.
- *Read from server* fetches the fingerprint of the certificate the executor presents – compare it with
  `python -m executor fingerprint` on that machine before you save it.
- **Test** (in the list and in the form, also before saving) checks port/firewall, the executor's `access.txt`, the
  certificate fingerprint, client id and secret and the clocks of both machines, and lists the commands this
  MailRouter may run there.
- Renaming an executor updates the rules that use it; an executor that rules still use cannot be deleted.
- **Executor active** (checkbox in the form, *Deactivate* / *Activate* in the list; `active: false` in `config.yaml`):
  switched off, rules that use the executor do not call it – the command is not run, nothing is sent, the action
  counts as done and the log notes (WARNING) that it was skipped because the executor is inactive. Handy for
  maintenance of the executor machine. The connection test still works.
- **Test command** (in the executor form): runs a command on the executor right now with a dummy mail – subject,
  sender and text can be entered (e.g. an order number your command looks for), plus optional parameters
  `NAME=value` (placeholders like `{subject}` use the dummy mail). *Link* and *Message* set what a command gets as
  `{link}` and `{message}` (empty link: a dummy one; placeholders in the message are filled like in a rule).
  The mail is sent as `.eml` with a small text
  attachment, like a rule does. The result shows status, exit code, duration and the end of stdout/stderr. It
  uses the values of the form (also unsaved) and works for inactive executors too. The command really runs.
- The secret is stored in `settings.json` in the data folder and never shown again in the browser (empty field when
  editing = keep it).

Alternatively in `config.yaml` (shown read-only in the web UI; an entry with the same name in the web UI replaces it):

```yaml
# config.yaml
executors:
  fileserver:
    url: https://fileserver.example.com          # HTTPS, port 443 (other port: https://host:8443)
    client_id: mailrouter-prod
    secret: ${EXECUTOR_FILESERVER_SECRET}        # value in .env
    fingerprint: "12:73:78:54:…:0E:78"           # SHA-256 of the executor's TLS certificate
    timeout: 120                                 # seconds to wait for the command (default 120)
  workstation-7:
    url: https://ws7.example.com
    client_id: mailrouter-prod
    secret: ${EXECUTOR_WS7_SECRET}
    fingerprint: "…"
```

`python -m executor add-client mailrouter-prod` on the executor prints exactly this block (and the address of the
MailRouter server must be in the executor's `access.txt`). Changes to `config.yaml` apply at the next run (no restart); a new value in `.env` (the secret) needs `docker compose up -d`. Step-by-step guide and troubleshooting: README of [mailrouter-executor](https://github.com/joerg-hermanns/mailrouter-executor#adding-an-executor-to-mailrouter--step-by-step).

In the rule choose the action **executor**, the *Executor* (name from `executors:`) and the *Executor command* (a
command name defined in the executor's `config.yaml` – MailRouter cannot send arbitrary command lines). Extra JSON:
`{"params": {"queue": "{regex-queue}"}}` passes values to `{param:queue}` on the executor (MailRouter placeholders
are filled in). Named groups of the rule's search regex are sent automatically: `(?P<pid>…)` arrives as
`{param:regex-pid}` (environment variable `MRX_PARAM_REGEX_PID`, and in `mail.json` under `params`) without an
Extra JSON entry – an explicit entry with the same name wins; `{"send_eml": false}` sends only the mail data without the `.eml`.
If the command ends with an exit code other than 0, times out or the executor is not reachable, the action fails
and the mail goes to the error folder. Commands configured with `wait: false` count as successful once started.
With **Ignore executor errors** (checkbox in the rule) a failing command does not stop the rule: the action counts as
successful, the other actions run and the mail is moved as usual – the error is always written to the log (level
ERROR, so it also shows under *Recent errors* and in the error notification, if switched on).

Security: HTTPS with the executor's certificate pinned by its fingerprint (checked in the TLS handshake, before
anything is sent), every request signed with HMAC-SHA256 per MailRouter instance (timestamp + one-time nonce
against replays, keep the clocks in sync), the answer signed too; on the executor additionally its own
`access.txt` (same format as here), a command allow list per client and no shell for the commands.
Details: README of `mailrouter-executor`.

## Pop-ups via Message Router

The action **Pop-up via Message Router** shows a pop-up window to logged-on Windows users through a
[Message Router](https://github.com/joerg-hermanns/message-router) server – e.g. "server down" as a CRITICAL pop-up
with alarm sound for `@it`. MailRouter talks to the server directly (UDP, ECDH P-256 + AES-256-GCM, the same protocol as
`mrsend`); no executor and no Windows machine are needed on the MailRouter side.

**Setup** under *Settings → Message Router*:

1. Tick *Use a Message Router*, enter the server (DNS name or IP, optionally `name:port`; default port 47800) and
   *Save and check now*. The Docker host must reach the server on **UDP 47800** (answers come back on the same flow).
2. MailRouter registers as a **sender** and shows its ID: approve it once on the Message Router – web admin →
   *Approvals*, or `MessageRouterServer approve <ID>`. The next check (every 5 minutes, or *Save and check now*)
   shows *connected · approved*.
3. The server key is remembered at the first connection (trust on first use) – or enter the fingerprint from
   `MessageRouterServer fingerprint` beforehand. A different key is refused afterwards; clear the field after the
   server was set up anew.

| Setting | Meaning |
|---|---|
| Sender name | how MailRouter appears in the approvals / history of the Message Router (changing it needs a new approval) |
| Shown as sender | name in the pop-up, placeholders allowed – default `{sender_name}` (the sender of the mail) |
| Server fingerprint | SHA-256 of the server key; empty = remembered at the first connection |
| Ignore send errors | a failed pop-up is only logged as an error – the mail is processed further instead of going to the error folder |

MailRouter's key is kept in `messagerouter_sender.key` in the data folder (part of the backup, so a restored
installation needs no new approval). *New key* creates another one – it has to be approved again.

**In the rule** (settings of the action): *Recipients* – UPNs and/or `@groups` separated by `;` (placeholders allowed),
*Title* (default `{subject}`), *Message* – empty: the text of the mail, shown unchanged; own text: placeholders and the
Message Router formatting (`**bold**`, `# heading`, `- list`, `[red]…[/red]`), up to 8000 characters; formatting inside placeholder values from the mail is shown as plain text –, *Severity*
(LOW / MEDIUM / HIGH / CRITICAL) and *Display time* (0 = until the user confirms). The action fails – the mail goes to
the error folder – if the server is not reachable, MailRouter is not approved or the server refuses the message
(e.g. unknown group) – unless *Ignore send errors* is ticked in the settings; users who are offline get the message when they log on (server setting `offlineQueueHours`).
It can be rate-limited like the other actions.

**State:** the settings page, the dashboard (*Actions* → Message Router) and PRTG (warning) show whether the server is
reachable and MailRouter is approved.

## Reminders

Under **Reminders** you set up reminder mails for things with a due date – certificates, licences, contracts, maintenance. Each reminder belongs to one mailbox:

- **Sender** is the mailbox of the reminder (the app registration needs *Mail.Send* for it).
- **Recipients** are picked from the recipient list under *Mail-Reminders → Mail recipients*, which only administrators keep: e-mail address, display name, *active* checkbox, and who may use the entry (all users or only chosen users; administrators always). The reminder form only offers the **active** recipients available to the current user; a recipient already set in a reminder stays there even if the user who edits it may not pick it. **Every recipient gets an own mail** and `{username}` becomes their display name. A changed address or name applies to all reminders; an inactive recipient gets no mails (the reminder list says so); deleting a recipient removes it from the reminders. Addresses typed directly into reminders before 2.13 keep working (without a display name) and can be moved into the list with *Take them over into the list* on that page. Stored in `data/reminder_recipients.json`.
- **Template and instructions:** every reminder mail is based on a **template** (*Message → Template*, required). Subject, text and text format come from the template at the moment the mail is sent – change the template and the next mail of all its reminders changes too. What is specific to one reminder (where to renew it, whom to contact …) goes into its **instructions**; the template shows them where it contains `{instructions}`. Instructions may contain the other placeholders and are Markdown in a Markdown template. If the chosen template has no `{instructions}`, the form says so.
- **Subject:** comes from the template; a template without subject means `<name> [Noch N Tage]` – on the due date `[Heute fällig]`, afterwards `[Überfällig seit N Tagen]` (wording changeable, see below). Template subjects may use `{name}`, `{customer}`, `{days}`, `{target}`, `{status}` and `{appinstance}` (e.g. `{customer}: {name} – {status}`); the reminder form shows live what it will be.
- **Placeholders are clickable** below the instructions and in the template form: a click inserts the placeholder at the cursor position, pointing at it shows what it stands for.
- **Text (in the template):** with placeholders `{name}`, `{customer}`, `{username}` (display name of the mail recipient from the recipient list – every recipient gets an own mail), `{target}`, `{days}`, `{status}`, `{span}`, `{mailbox}`, `{instructions}` (the instructions of the reminder), `{appinstance}` (name of the application), `{applogo}` (the uploaded logo – Markdown only) and `{link}` (direct link to this reminder with its *Done* button, needs `MAILROUTER_BASE_URL`; not logged in → after the login you land on the reminder).
- **Text format:** *Plain text* (sent as it is) or *Markdown* – then the mail is sent as HTML: `**bold**`, `*italic*`, `# heading`, lists, `[text](url)`, tables, quotes; a single line break stays a line break, HTML tags work too. Placeholder values are inserted escaped, `{link}` becomes a clickable link. The form has a short Markdown help.
- **Default template and default instructions:** under *App-Settings → Settings → Reminder defaults* (card *Defaults for new reminders: template and instructions*) administrators choose the template that new reminders and the import start with (or none – then it has to be chosen every time). It cannot be deleted while it is the default. The **default instructions** (e.g. “Keine”) are a fallback: every reminder whose own instructions are empty uses them for `{instructions}` when the mail is sent – existing reminders too, right away; they are not copied into the reminders.
- **Form order:** *Reminder* → *Due date* → *Message* (template and instructions first, then the recipients) → *When mails are sent* → *Escalation* → *Done notification*.
- **Default send schedule:** under *Settings → Reminder defaults → When mails are sent* administrators set “start sending” and the intervals new reminders (and the import) start with; *Reset to built-in schedule* restores the original. Existing reminders keep theirs.
- **Wording of the days left (other languages):** under *Settings → Reminder defaults → Wording of the days left* administrators set how reminders state the days left – separately for `{status}` (“noch 5 Tage” / “heute fällig” / “seit 2 Tagen überfällig”) and for the built-in subject (“Noch 5 Tage” / “Heute fällig” / “Überfällig seit 2 Tagen”), each for several days, one day, today, overdue by one day and overdue by several days; `{n}` is the number of days. *Fill in English* fills in an English wording, empty fields use the built-in (German) text. In the same card the **date format** of `{target}` is chosen (DD.MM.YYYY, DD/MM/YYYY, DD-MM-YYYY, MM/DD/YYYY, YYYY-MM-DD or YYYY/MM/DD). Applies to all reminders right away, also in the history and lists.
- **Done** is also in the save bar at the bottom of the reminder form, so it is always one click away.
- **Customer:** optional field per reminder – type any name or pick one from the customer list (the field suggests the list entries while typing / on click). Use it in the text with `{customer}`. The list is kept under *Mail-Reminders → Customers* by administrators (name, optional note and the contact person – last name, first name, position in the company, phone, mobile, e-mail address –, with search and filter). The contact fields are placeholders in reminder texts, templates and instructions: `{customer_lastname}`, `{customer_firstname}`, `{customer_position}`, `{customer_phone}`, `{customer_mobile}`, `{customer_email}` – filled in when the reminder's customer is in the list (empty for a freely typed name). Per customer they decide who may pick it: all users or only chosen users (none ticked = administrators only); the reminder form only suggests the customers available to the user. A reminder stores the name itself: removing a customer from the list keeps it in the reminders; when renaming, MailRouter can change the reminders that use the old name too. Stored in `data/customers.json`.
- **Templates:** under *Mail-Reminders → Templates* administrators and power users keep the templates (name, optional subject, text, plain text or Markdown, with preview). The owner chooses who may use a template: *only me*, *me and chosen users* or *all users*; administrators see all templates. Only the owner and administrators change or delete a template, everybody else it is shared with can use it and *Duplicate* it into an own copy. Each template lists the reminders based on it (with their instructions); a template that is still used by a reminder cannot be deleted. Stored in `data/reminder_templates.json`.
- **Switch to templates (3.0):** before 3.0 every reminder had its own subject and text. On the first start of 3.0 a reminder whose text was identical to its linked template keeps that template; all others have **no template** and send nothing until one is chosen – the reminder list marks them (*needs a template* filter, “no template chosen”), and the form shows the former subject and text with *Copy into the instructions*. The former default text from the settings (or, if there were no templates yet, the built-in text) becomes the template **Standard** (available to all users) and the default template.
- **Preview:** the 👁 *Preview* button shows sender, recipients, subject and the mail as it would be sent today – including unsaved changes.
- **Due date and normal interval** are independent: the due date is the next date the task is due, the *normal interval* (days) is how often it is normally due (e.g. 365 = once a year). Moving the due date does not change the interval. *Done* sets the next due date to the day of *Done* + interval.
- **When mails are sent** is set per reminder: *start sending N days before the due date*, plus up to five rows *from X days before the due date: every Y days*. Each row needs fewer days than the row above, and the first row may not be earlier than *start sending* – the form checks this while typing and the server again when saving. Between *start sending* and the first row the first row's interval applies; after the due date the last row's. At most one mail per reminder and day. New reminders start with: from 60 days before; from 60: every 14 days, from 30: every 7, from 14: every 3, from 7: every 2, from 3: daily. Reminders created before 2.14 keep their former behaviour (start = time span; more than 60 days – every 14, more than 30 – every 7, more than 14 – every 3, more than 7 – every 2, then daily).
- **Done** (every user who sees the reminder, read-only too): the new due date is today + the normal interval; the next mail follows the schedule from there.
- **Send now:** *✉ Send now* in the reminder list and in the reminder form sends the reminder mail to its recipients right away, without waiting for the schedule (users who may change the reminder; the saved state is sent).
- **Recipients see their reminders:** a user whose user name is an e-mail address (Microsoft accounts: the UPN) sees every reminder where this address is a recipient – reminder or escalation recipient from the recipient list – even without access to the reminder's mailbox. Read-only: they can open it and mark it as *Done* (and get it in the calendar file), but not change, send, disable or delete it.
- **When:** every reminder has its own **send time** (HH:MM, container time, default 08:00). MailRouter checks every minute; on a day a mail is due it goes out from that time on – after a downtime later the same day. A failed mail is retried the next day (or with *✉ Send now*). *Pause* on the dashboard also holds back reminders. ✉ in a row sends the reminder right away.
- **Escalation:** per reminder *escalate N days after the due date* (0 = off) plus recipients from the recipient list. If the reminder is still not done N days after the due date, every further reminder mail also goes to them (e.g. the team lead), with `⚠ Eskalation:` in front of the subject. Logged as a warning; the dashboard and PRTG show escalated reminders.
- **Done notification:** per reminder recipients from the recipient list plus an editable subject and text (plain text). When somebody presses *Done*, each of them gets a mail from the reminder's mailbox. Placeholders: `{name}`, `{customer}`, the customer's contact fields, `{username}` (recipient), `{done_by}`, `{done_at}`, `{old_target}`, `{old_status}`, `{target}` (new due date), `{span}`, `{mailbox}`, `{link}`, `{appinstance}`, `{instructions}`. Text left empty = built-in German text. No recipients = no notification. Sent right when *Done* is pressed (needs the background service); the result is shown and noted in the history.
- **History:** at the bottom of the reminder form – created, changed (which fields), sent (to whom), failed, escalated, done (old → new due date), enabled / disabled, imported; with user and time. The last 100 events per reminder.
- **Calendar:** *📅 Calendar (.ics)* on the reminders page downloads the due dates of the reminders shown – with the filters set (search, state, customer, mailboxes) – as all-day appointments (with customer and a link to the reminder) – open the file in Outlook or import it into any calendar.
- **Import:** *Import …* reads a CSV (`;` or `,`) or Excel file, one reminder per row. Columns (English or German): `mailbox`/`Postfach`, `name`, `customer`/`Kunde`, `due`/`Zieldatum` (DD.MM.YYYY or YYYY-MM-DD), `span`/`Zeitraum`, `send time`/`Uhrzeit`, `recipients`/`Empfänger` (addresses from the recipient list), optional `start`, `template`/`Vorlage` (name of a template available to the user – without it the default template) and `instructions`/`Anweisungen` (a former `text` column is taken as the instructions; `subject` and `format` columns are ignored and reported). Without a mailbox the user's only mailbox is used. Rows with errors are skipped and listed, the others imported. A sample file can be downloaded in the dialog.
- **Permissions:** everybody sees only the reminders of their mailboxes. Administrators and power users create, change, disable and delete them (power users for their mailboxes).
- Stored in `data/reminders.json` (with the send state). Sent mails, *Done* and changes are logged with `[mailbox]`; failed mails are logged as errors (→ error notification mail) and shown in the row.

## Folder clean-up

Under **Clean-up** you pick, per mailbox, folders and an age: every mail received more than *N* days ago is deleted from that folder (optionally from all its subfolders too). The folders themselves are never deleted.

- **How:** *Deleted Items* (default) – recoverable in Outlook; mails that already are in Deleted Items go to "Recover deleted items". *Permanently* – not restorable by the user.
- **When:** once a day at the chosen hour (container time, `TZ` in `docker-compose.yml`). If the container was off at that time, the run is made up right after the start. A newly set up clean-up does **not** start right away – the first automatic run is at the next chosen hour, so you can check with *Preview* first.
- **New entries are inactive:** the *active* checkbox of a new clean-up folder (and of a new deduplicate entry) is
  **not** ticked, for safety – check it with *Preview* first, then switch it on. Existing entries keep their state.
- **On demand:** *Run clean-up now* (all active folders) or ▷ in a row (only that folder, also if it is disabled). *Preview* counts what would be deleted and changes nothing.
- **Limit:** at most 5,000 mails per folder and run; a larger backlog is worked off over the following runs (or press the button again). Deleting uses Graph batching (20 mails per request).
- **Order:** mailbox by mailbox (mailbox number), inside a mailbox by the running number **No.** of the folders – start and step per mailbox under *Settings → General → Mailboxes*, **⇅ Renumber** in the mailbox group numbers them anew in their current order.
- *Pause* on the dashboard also holds back the daily clean-up; the buttons still work.
- Results are shown per folder and in "Recent clean-up runs", and logged. Permissions: `Mail.ReadWrite` (already needed).

## Deduplicate

Status and error mails often arrive many times in a short time ("Backup job 4711 failed at 03:12", "… 4712 failed at
03:41"). Under **Mail-Rules → Deduplicate** you pick, per mailbox, a folder; MailRouter then keeps only the newest
mails of each group of similar mails there and **moves** the others to a target folder (e.g. *Inbox/Duplicates*,
created if missing). Nothing is deleted and the read state is not touched – read and unread mails are treated alike.

- **Similar:** only mails of the **same sender** are compared. Subject and text are normalized first: dates, times,
  numbers, counters, ids, GUIDs, links and mail addresses do not count, quoted replies are cut off. Then the words and
  word pairs are compared (shared / all); the subject counts 40 %, the text 60 %. A mail joins the group of the most
  similar newer mail if it reaches the **similarity** set for the entry (50–100 %, default 90 %).
- **Per entry:** folder, target folder, similarity, how many of the newest mails of a group stay (*Keep the newest*,
  default 1), time window (only mails received in the last *N* days, default 7) and an **interval** in minutes
  (default 15). At most 2,000 mails (the newest) are compared per entry and run.
- **Include all subfolders** (checkbox): every folder below the folder to check is deduplicated as well, each on
  its own (mails of different folders are never grouped). The duplicates of all of them go to the one target folder,
  which itself (and anything below it) is never checked, also when it lies inside the folder to check.
- **Target follows the folder:** choosing another *folder to check* in the form sets the target to
  `<folder>/Duplicates`; it can still be changed.
- **Defaults** for new entries (administrators, *Settings → Processing → Deduplicate – defaults for new entries*): name
  of the duplicates subfolder (default *Duplicates*), similarity, time window and mails to keep. Stored in
  `settings.json` (`dedup_defaults`); existing entries keep their values.
- **When:** every entry on its own interval, always right after a mailbox run, so the rules see new mails first.
  Mails whose rule actions are still pending (*actions done / failed, not moved yet*, *error*) are left alone. A new
  entry starts inactive (switch it on after a look at the preview) and then first waits one interval. *Pause* also holds the deduplication back; *Run now* still works.
- **Preview:** shows the groups (which mail stays, which would be moved, with its similarity) and changes nothing.
  *Try similarity* shows the effect of another value without saving it; *Use … % for this entry* takes it over.
- **Limits:** messages that differ only in a word ("Server **A** down" / "Server **B** down") score around 50–60 % –
  with a low threshold they are grouped. Start at 90 % and check with the preview.
- **Rights:** administrators everything; power users create, change and run entries of their mailboxes; read-only
  users see the entries of their mailboxes and may open the preview.
- Stored in `data/dedup.json` (part of the backup); the last 20 runs are shown under "Recent runs" and logged.
  Moving uses Graph batching (20 mails per request). Permissions: `Mail.ReadWrite` (already needed).

## E-mail notifications (logins, errors, daily status)

Under **Settings → Notifications by e-mail** three notifications can be switched on, each with its own recipients (several separated by commas):

- **Mail on every login** – successful and failed logins with user name, client address, method (password, Microsoft, emergency login) and reason. Passwords are never included.
- **Mail on errors** – everything MailRouter logs as an error: failed actions, mailboxes that cannot be processed, failed clean-ups, invalid settings, …
- **Daily status mail** – once a day at a chosen time to a chosen administrator (Microsoft accounts of administrators are offered in a list; any address can be typed). A short overview of the time since the last status mail: *✅ everything normal* or *⚠ needs attention* with the reason, then one line each for mails (processed / deleted / without rule / failed), reminders (sent / failed / overdue now), clean-up, logins, log (errors / warnings), the service state, and the three most frequent errors. If MailRouter was not running at the set time, the mail is sent when it runs again that day. *Send status mail now* sends it right away without changing the period of the next one.

Mails name this MailRouter instance by the host of `MAILROUTER_BASE_URL` (e.g. *mailrouter.your-company.com*) and link to it; set `MAILROUTER_INSTANCE_NAME` in `.env` for another name. Without either, the container's host name is used (in Docker a cryptic ID).

The mails are sent via Microsoft Graph from the chosen **sender mailbox** (one of the configured mailboxes; the app registration needs *Mail.Send* for it, as for rules). *Send test mail* checks it right away – with the saved settings. To avoid floods, events are collected and sent as one mail: logins at most every 30 seconds, errors at most every 2 minutes, and the same error at most once per hour (repeats are counted in the next mail). If sending fails, it is logged as a warning (not as an error, to avoid a loop).

## Monitoring with PRTG

Under *Settings → Monitoring (PRTG)*. MailRouter delivers its state in the PRTG JSON format, two ways:

1. **PRTG fetches** – sensor **HTTP Data Advanced**: *Create token*, then use the URL shown, `https://<mailrouter>/api/prtg?token=…` (`&format=xml` for XML; the token can also be sent as header `X-MailRouter-Token`). If the access list is on, add the address of the PRTG probe under *Access*.
2. **MailRouter sends** – sensor **HTTP Push Data Advanced**: create the sensor in PRTG (port 5050, HTTPS 5051), copy its identification token and enter `http://<probe>:5050/<token>` as push URL, choose the interval (30–3600 s, default 60) and tick *Send to PRTG regularly*. *Send now (test)* checks it right away; the settings page shows the last result. A failing push is logged once (until it works again), the sensor token is not written to the log. Set the sensor's "no incoming data" timeout to a few intervals.

Channels: **Health** (0 = OK, 1 = warning, 2 = error – with limits, so the sensor turns yellow / red by itself), service running, paused, last run age, mails processed / deleted / without rule / failed in 24 h, mails waiting to be moved, rule hits today, errors and warnings logged in 24 h, active mailboxes, mailbox errors, active rules, rules with errors, reminders active / overdue / due in 7 days / escalated / failed, clean-up problems, executors active / not reachable, database size, **time since last mail** (seconds since MailRouter
last finished a mail in any mailbox, with or without a rule – shows when no mail comes in at all) and **watch alarms**
(rules whose [watch](#watch-alert-when-expected-mails-do-not-arrive) has seen no mail for too long). The last two
have no limits and never change *Health* – set your own limits in PRTG if you want an alarm. The sensor message is only the state (`0`, `1` or `2`); what is wrong is listed by `/api/health` (same token, `problems` / `warnings`), the dashboard and the log.

- **Error:** configuration invalid, background service not running, last run failed, no run for more than 3 × the interval (at least interval + 10 minutes), an executor not reachable, client secret expired.
- **Warning:** paused, a mailbox could not be read, failed mails or logged errors in the last 24 h, failed reminder mails, rules with errors, rules or reminders file unreadable, clean-up problems, an executor missed a check, client secret expires soon, Message Router not reachable / not approved.

**Executors:** every *active* executor is checked regularly with the same check as *Test* (connection, certificate,
client id / secret, clock) – in its own thread, so a slow executor never holds up mail processing. Settings under
*Monitoring → 3 · Executors*: check every 30–3600 s (default 60) and *error after* 1–20 failed checks in a row
(default 3). The first failed check is logged as a warning and PRTG shows a **warning** right away (“executor 'X' did
not answer 1 check(s) in a row”); when the threshold is reached it is logged **once as
error** (so also the error notification, if on) and PRTG reports an error – channel *Executors not reachable*; `/api/health` names it, e.g.
`executor 'fileserver' not reachable (3× in a row since 14:05): … timed out` – until it answers again
(“reachable again” in the log). The executor list shows the state of each one (*reachable* / *no answer 1/3* /
*not reachable since …*). Inactive executors are not checked; changes to executors are checked right away. A check waits at most 10 s for the
connection and 20 s for the answer (independent of the command timeout), so with the defaults the error shows
after about 3 minutes.

**Client secret & updates** (*Monitoring → 4*): once a day MailRouter asks Entra ID when the client secret of its app
registration expires (needs `Application.Read.All`; Graph only shows the first three characters of a secret, by which
the one in use is found). Without that permission enter the expiry date. Within the warning time (default 30 days,
1–180) the dashboard shows a banner and PRTG a **warning** (“client secret expires in N day(s)”), after the date an
**error**. The same daily check reads the latest release from the public GitHub release list (an anonymous request,
nothing about the installation is sent; can be switched off) – the dashboard then shows *X available*.

PRTG takes the channel limits over when it creates a channel; change them in PRTG afterwards if needed. For other tools there is `/api/health?token=…` – plain JSON with `status` ok / warning / error and all figures, HTTP 503 on error (e.g. Uptime Kuma). Without a token (never created, or *Switch off*) both endpoints are switched off (HTTP 403). `/healthz` (no token, not subject to the access list) answers `{"ok": true}`, or HTTP 503 when the configuration is invalid or the background service is not running – it is meant for the Docker health check.

## Backup and restore

*Settings → Backup & restore*: **⬇ Download backup** creates one ZIP file with `settings.json`, the rules and their history, the regex library, reminders, templates, customers, mail recipients, clean-up folders, deduplication entries, users, the access list, the Message Router sender key and the uploaded logo / favicon. Not included: `config.yaml` / environment variables (Graph secret), the session key and the processing history database. **Restore** checks the file first (nothing is changed if it is not a valid MailRouter backup), keeps the current files under `data/backups/before-restore-<time>/` and then replaces exactly the files contained in the backup; settings apply right away. Archives larger than 200 MB unpacked are refused.

## Configuration reference

MailRouter is configured in three places: **environment variables** (`.env` – secrets and things needed before the
start), **`data/config.yaml`** (base configuration) and the **web UI** (stored in `data/settings.json`, which takes
precedence over `config.yaml`). Templates: [`.env.example`](.env.example) and
[`config.example.yaml`](config.example.yaml).

### Environment variables (`.env`)

Don't put comments at the end of a line in `.env` – Docker treats them as part of the value. After a change run
`docker compose up -d`.

| Variable | Default | Meaning |
|---|---|---|
| `MAILROUTER_TENANT_ID` | – | Entra tenant ID (used in `config.yaml` as `${MAILROUTER_TENANT_ID}`, and for SSO) |
| `MAILROUTER_CLIENT_ID` | – | client ID of the MailRouter app registration (via `config.yaml`) |
| `MAILROUTER_CLIENT_SECRET` | – | client secret of that app registration (via `config.yaml`) |
| `MAILROUTER_WEB_USER` | `admin` | user name of the built-in administrator |
| `MAILROUTER_WEB_PASSWORD` | – | its password in plain text; if neither this nor the hash is set, a temporary password is written to the log at every start |
| `MAILROUTER_WEB_PASSWORD_HASH` | – | instead of the plain password: a Werkzeug hash (see `.env.example`); wins over `MAILROUTER_WEB_PASSWORD` |
| `MAILROUTER_COOKIE_SECURE` | empty | Secure flag of the session cookie: empty = whenever the page is opened via HTTPS, `1` = always, `0` = never |
| `MAILROUTER_TRUSTED_PROXIES` | `127.0.0.1/8, ::1, 172.16.0.0/12` | proxies whose `X-Forwarded-For` / `X-Real-IP` / `X-Forwarded-Proto` / `X-Forwarded-Host` are trusted: IPs, networks or host names (e.g. the proxy's container name) separated by commas, `none` = no proxy, `*` = every peer (not recommended). A warning is logged at the start while it is not set; the log names each proxy with its first request. See [Access from the network](#access-from-the-network--https) |
| `MAILROUTER_PROXY_HOPS` | `1` | number of proxies in a row that append to `X-Forwarded-For` |
| `MAILROUTER_BASE_URL` | – | public address of the UI, e.g. `https://mailrouter.your-company.com` – needed for SSO (redirect URI), `{link}` via MailRouter, reminder links and links in notification mails |
| `MAILROUTER_INSTANCE_NAME` | host of `MAILROUTER_BASE_URL` | name of this installation in notification and status mails |
| `MAILROUTER_SSO_CLIENT_ID` | – | client ID of the sign-in app registration; set = [single sign-on](#single-sign-on-with-entra-id) on |
| `MAILROUTER_SSO_CLIENT_SECRET` | – | its client secret |
| `MAILROUTER_SSO_TENANT_ID` | `MAILROUTER_TENANT_ID` | tenant of the sign-in app |
| `MAILROUTER_SSO_GROUP` | – | object ID of the Entra group whose members may sign in (required for SSO) |
| `MAILROUTER_SSO_ADMIN_GROUP` | – | optional: object ID of the group whose members are always administrators |
| `MAILROUTER_SECRET_KEY` | `data/.secret_key` | key that signs the session cookie; without it a random key is created once in `data/.secret_key`. Changing it logs everybody out |
| `MAILROUTER_WEB_HOST` | `0.0.0.0` | address the web server listens on (inside the container) |
| `MAILROUTER_WEB_PORT` | `8080` | port the web server listens on (inside the container; also used by the health check) |
| `MAILROUTER_BUILD_DATE` | build time of the image | overrides the build date shown at the start and in the footer |
| `TZ` | `Europe/Berlin` | time zone (set in `docker-compose.yml`): clean-up hour, reminder send times, time windows of rules, dates in mails |

Further variables can be used inside `config.yaml` as `${NAME}`, e.g. executor secrets (`${EXECUTOR_FILESERVER_SECRET}`).

### config.yaml

The base configuration; [`config.example.yaml`](config.example.yaml) lists every key with a comment. Most keys
(mailboxes, folders, interval, history, log level, Teams channels, webhooks, notifications …) can also be changed in
the web UI under *Settings*; those values are stored in `settings.json` and override `config.yaml`. Name and logo,
reminder defaults, monitoring, Message Router and executors created in the UI only live in `settings.json`.
Changes to `config.yaml` are picked up at the next run, without a restart.

### Data files (`data/`)

| File | Content |
|---|---|
| `config.yaml` | base configuration (created from `config.example.yaml` at the first start if missing) |
| `settings.json` | everything changed under *Settings* (incl. webhook URLs, executor secrets, monitoring token) – readable by the owner only |
| `rules.json` | the rules (a `rules.xlsx` / `rules.csv` next to it is imported at the very first start) |
| `rule_history.jsonl` | history of rule changes (last 5,000) |
| `search_regexes.json` | regex library |
| `reminders.json` | reminders with their send state and history |
| `reminder_templates.json` | reminder templates |
| `reminder_recipients.json` | mail recipients for reminders |
| `customers.json` | customer list |
| `folder_cleanup.json` | clean-up folders |
| `dedup.json` | deduplication entries |
| `users.json` | further users (hashed passwords), theme of every user |
| `access.txt` | access list (plain text, editable while MailRouter is stopped) |
| `messagerouter_sender.key` | MailRouter's key as Message Router sender |
| `branding/` | uploaded logo and favicon |
| `mailrouter_state.sqlite` | processing history, hit counters, limits, run log (`state_db`) |
| `mailrouter.log` | log file, rotates at 5 MB (5 old files kept) |
| `.secret_key` | session key (unless `MAILROUTER_SECRET_KEY` is set) |
| `backups/` | copies of `rules.json` before every change (last 20) and the files replaced by a restore (`before-restore-<time>/`) |

The JSON files of rules, rule history, regex library, reminders, templates, recipients, customers and clean-up live
next to the rules file (`rules_file`), i.e. also in `data/` by default.

### HTTP endpoints

| Path | Access | Purpose |
|---|---|---|
| `/healthz` | anybody, also outside the access list | Docker health check: `{"ok": true}` or HTTP 503 |
| `/api/prtg?token=…` | monitoring token (`?token=` or header `X-MailRouter-Token`) | PRTG *HTTP Data Advanced* (JSON, `&format=xml` for XML) |
| `/api/health?token=…` | monitoring token | plain JSON state, HTTP 503 on error |
| `/auth/callback` | – | redirect URI of the SSO app registration |
| `/open/<mailbox>/<id>` | login | `{link}` of rule actions: opens the mail in Outlook on the web wherever it is now |
| `/reminders/<id>` | login | `{link}` of reminder mails |

All paths except `/healthz` are only reachable from addresses on the access list (if it is on).

## Behaviour in detail

- **No double execution:** if an action succeeded but moving failed, the next run only moves the mail – it does not send again.
- **Multiple mailboxes** are checked one after the other in every run; each mail is only checked against the rules for its mailbox. Mails, replies and forwards are sent from the mailbox the mail arrived in.
- **On first start** – and for every newly added mailbox – only mails from that point on are processed.
- **Reprocess the whole inbox:** the button **⟳ Reprocess inbox …** (rules page next to *Simulate*, or the dashboard’s ⋯ menu) checks *all* mails currently in the source folder against the rules again – for all active mailboxes or one – including older ones and those without a match earlier; the actions of matching rules are executed.
  - *Preview (dry run)* in the same dialog shows under “Last run” what would happen, without changing anything.
  - Large folders are processed in portions of "max. mails per run" over several runs; the dashboard shows "Full scan in progress" with a *Stop full scan* button. A running scan continues after a restart.
  - Actions that already succeeded and are only waiting to be moved are not repeated.
  - (The checkbox "Reprocess the whole source folder on start" from 1.2–2.5 is gone; an old setting is ignored.)
- **Where processing resumes:** MailRouter does not keep a single "last position" – it remembers every processed mail. Each run looks at all mails in the source folder received since the first start and skips the known ones. *Settings → After a downtime* decides what happens with mails that arrived while the service was not running:
  - **Catch up everything** since the last processing (default, recommended),
  - **Catch up at most N days**, or
  - **Only new mails** that arrive after the restart.
  Skipped mails stay where they are and can still be processed with *Reprocess inbox*. The setting takes effect at the next start of the service ("catch up everything" applies immediately).
- **Mails without a match** stay where they are and are not checked again; *Process again* (Processed mails) does that per mail.
- **Loop protection:** every mail MailRouter sends – rule actions *send_mail*, *forward*, *reply*, reminders,
  notifications, test mails – carries the header `X-MailRouter: <kind>; MailRouter <version>`. A mail with this header
  in a watched mailbox is **never processed**: no rule, no action, it stays where it is; the log says
  “sent by MailRouter … no rules applied to avoid a loop” and *Processed mails* shows *Ignored – sent by MailRouter*.
  This also applies to a forward from one watched mailbox to another (and to mails of other MailRouter
  installations). Forwards and replies are created as a draft with the header and then sent (Graph only accepts
  custom headers when a message is created); should Graph ever refuse that, they are sent without the header and a
  warning is logged once.
- **Teams Workflows** answer with "202 Accepted". If the flow itself fails afterwards, MailRouter does not see it – only the run history in Power Automate does.
- **Pause** survives restarts.
- **Processing history** (the state database behind *Processed mails*) is kept for **365 days** by default – adjustable under *Settings → Processing history* (7–3650 days). Once a day older finished entries are removed and the file is compacted; the settings page shows the number of entries and the database size, and *Clean up history now* does it immediately. Entries whose move/delete is still pending are always kept. Mails received before the retention period are not checked against the rules any more (their history is gone), unless a full scan runs. The log file rotates by itself (5 × 5 MB).

## Without Docker / command line

```bash
pip install -r requirements.txt
python -m mailrouter -c data/config.yaml serve                 # web UI + service
python -m mailrouter -c data/config.yaml run --once --dry-run  # single dry run
python -m mailrouter -c data/config.yaml check-rules           # validate the rules without mailbox access
python -m mailrouter -c data/config.yaml test-rule --from a@b.com --subject "Invoice 42"   # which rule matches
python -m mailrouter -c data/config.yaml status                # recently processed mails
python -m mailrouter -c data/config.yaml recheck-unmatched     # check mails without a rule again in the next run
python tools/demo_server.py /tmp/demo                          # demo with two simulated mailboxes (admin/demo)
python tools/create_rules_template.py                          # create the example rules.xlsx
python -m pytest tests                                         # test suite
```

`serve` listens on `MAILROUTER_WEB_HOST` / `MAILROUTER_WEB_PORT` (default `0.0.0.0:8080`; also `--host` / `--port`).
`run` (without `--once`) processes mails continuously without the web UI. The environment variables from the
[Configuration reference](#environment-variables-env) have to be set in the shell.

**For developers:** structure of the code, data flow and how to extend MailRouter – see
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
