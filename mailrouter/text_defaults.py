"""Default texts of the rule actions and of the watch alerts (4.14) – editable under Settings → Default texts.

The rule form fills an empty subject / message field with its default as soon as its action is switched on, so the
text can be changed instead of typed anew. At run time an empty field of an action that always needs a text
(FALLBACK – Teams title and text, the text of a new mail, the Message Router title, the watch texts) falls back to
the current default; the optional texts (forward, reply, webhook, executor, Message Router text) stay empty.

settings.json key "text_defaults" holds only the texts that differ from the built-in ones (BUILTIN); an empty value
there is a valid default ("no text"). current(config) reads them with a small cache (the file's modification time).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

SETTINGS_KEY = "text_defaults"
TEXT_MAX = 5000

# the built-in texts – the same ones MailRouter used before they became editable
BUILTIN: dict[str, str] = {
    "send_mail_subject": "New mail: {subject}",
    "send_mail_message": "Automatic notification for: {subject}",
    "forward_message": "",
    "reply_message": "",
    "teams_subject": "New mail: {subject}",
    "teams_message": "{preview}",
    "webhook_message": "",
    "executor_message": "",
    "messagerouter_subject": "{subject}",
    "messagerouter_message": "",
    "watch_alert_subject": "No mail for {silent_hours} h: {rule}[[ – {match_label}]]",
    "watch_alert_message": ("Rule \"{rule}\"[[ – {match_label}]] ({mailbox}) has not received a mail since "
                            "{last_seen} – {silent_hours} hours (alert after {threshold} hours)."),
    "watch_back_subject": "Mail arrived again: {rule}[[ – {match_label}]]",
    "watch_back_message": ("Rule \"{rule}\"[[ – {match_label}]] ({mailbox}) received a mail again ({last_seen}) "
                           "after {silent_hours} hours without mail."),
}
# empty field -> the default at run time (these actions cannot do without a text)
FALLBACK = {"send_mail_message", "teams_subject", "teams_message", "messagerouter_subject",
            "watch_alert_subject", "watch_alert_message", "watch_back_subject", "watch_back_message"}

# the settings page: groups of fields (title, [(key, label, multi-line)])
GROUPS: list[tuple[str, list[tuple[str, str, bool]]]] = [
    ("send_mail – send a new mail", [("send_mail_subject", "Subject", False), ("send_mail_message", "Message", True)]),
    ("forward", [("forward_message", "Message above the forwarded mail", True)]),
    ("reply", [("reply_message", "Reply text", True)]),
    ("teams", [("teams_subject", "Title", False), ("teams_message", "Message", True)]),
    ("webhook", [("webhook_message", "Message", True)]),
    ("executor", [("executor_message", "Message", True)]),
    ("messagerouter", [("messagerouter_subject", "Title", False),
                       ("messagerouter_message", "Message (empty = the text of the mail)", True)]),
    ("Watch – alert", [("watch_alert_subject", "Subject / title", False), ("watch_alert_message", "Message", True)]),
    ("Watch – back again", [("watch_back_subject", "Subject / title", False), ("watch_back_message", "Message", True)]),
]
WATCH_KEYS = {"watch_alert_subject", "watch_alert_message", "watch_back_subject", "watch_back_message"}


def normalize(raw: Any) -> dict[str, str]:
    """All defaults: BUILTIN with the values of `raw` (settings.json or the form) – unknown keys are ignored,
    line endings unified, long texts cut."""
    out = dict(BUILTIN)
    if isinstance(raw, dict):
        for k in BUILTIN:
            v = raw.get(k)
            if isinstance(v, str):
                out[k] = v.replace("\r\n", "\n").replace("\r", "\n").strip()[:TEXT_MAX]
    return out


def changed(texts: dict[str, str]) -> dict[str, str]:
    """Only the texts that differ from the built-in ones – what settings.json stores."""
    return {k: v for k, v in normalize(texts).items() if v != BUILTIN[k]}


_cache: dict[str, tuple[float, dict[str, str]]] = {}


def from_file(path: Path | str | None) -> dict[str, str]:
    """The defaults stored in settings.json (cached until the file changes); BUILTIN if there are none."""
    if not path:
        return dict(BUILTIN)
    p = Path(path)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return dict(BUILTIN)
    hit = _cache.get(str(p))
    if hit and hit[0] == mtime:
        return dict(hit[1])
    import json
    try:
        raw = json.loads(p.read_text(encoding="utf-8") or "{}").get(SETTINGS_KEY)
    except (OSError, ValueError, AttributeError):
        raw = None
    texts = normalize(raw)
    _cache[str(p)] = (mtime, texts)
    return dict(texts)


def current(config) -> dict[str, str]:
    """The defaults for a Config (its settings.json)."""
    return from_file(getattr(config, "settings_file", None))


def text(config, key: str, value: str | None) -> str:
    """The text of a field at run time: its own value, else – for FALLBACK fields – the current default."""
    if value:
        return value
    return current(config)[key] if key in FALLBACK else (value or "")
