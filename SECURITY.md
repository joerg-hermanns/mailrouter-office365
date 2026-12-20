# Security

MailRouter is a private hobby project without support (see the note at the top of the [README](README.md)).
Questions about installation or usage are not answered.

## Reporting a vulnerability

Hints about **real security vulnerabilities** are very welcome – thank you in advance!

- Please report them **privately** via the repository's *Security* tab → **Report a vulnerability**, not as a public
  issue, so the problem can be fixed before it becomes known.
- Describe what is affected, how it can be exploited and – if possible – how to reproduce it.
- There is no guaranteed response time; fixes go into the latest version only.

## Hardening checklist for operators

Details are in the [README](README.md) (*Access from the network / HTTPS* and *Configuration reference*).

- Grant the app registration access only to the mailboxes MailRouter needs (Exchange "RBAC for Applications").
- Use HTTPS via a reverse proxy and publish the port only on `127.0.0.1` (`"127.0.0.1:8080:8080"`).
- Set `MAILROUTER_TRUSTED_PROXIES` to the exact address or container name of your proxy (or `none` without one).
- Use a long `MAILROUTER_WEB_PASSWORD` (or `MAILROUTER_WEB_PASSWORD_HASH`); keep `.env` out of version control.
- Restrict the UI with the access list (*App-Settings → Access*) where possible.
- Treat `data/` and backup ZIPs as confidential: they contain webhook URLs, executor secrets, the monitoring token
  and user data.
