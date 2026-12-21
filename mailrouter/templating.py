"""Replace placeholders such as {subject} or {sender} in texts from the rules.

Used by the actions (send_mail, forward, reply, teams, webhook, executor, messagerouter): the processor builds the
placeholder values of a mail once with context_for() and passes them in ActionContext.template_vars; each action
fills its texts with render(). The actual filling ({name:N}, [[…]] parts) lives in placeholder_fill.

Also here:
- the search regex helpers (search_text / search_context): named groups (?P<name>…) of the rule's search regex
  become {regex-name};
- the Outlook links ({link}, /open/… in the web UI): Graph's webLink breaks when a mail is moved, so MailRouter
  builds links from the immutable ID in one of several forms (OPEN_MODES, chosen on the link test page).
"""
from __future__ import annotations

import os
import re
from urllib.parse import quote, urlsplit, urlunsplit

from . import saferegex
from .branding import app_name
from .placeholder_fill import fill

# how /open/… forwards to Outlook on the web: "<form>" or "<form>:<id type>"
OWA_MAIL = "https://outlook.office.com/mail"
LINK_FORMS = {
    "mailbox": "Microsoft's webLink, in the mailbox of the rule",
    "plain": "Microsoft's webLink as returned (user's own mailbox)",
    "id_mailbox": "new Outlook direct link …/mail/<mailbox>/id/<ID>",
    "id_plain": "new Outlook direct link …/mail/id/<ID> (own mailbox)",
    "deeplink": "Outlook deeplink …/mail/deeplink/read/<ID>",
    "deeplink_mailbox": "Outlook deeplink …/mail/<mailbox>/deeplink/read/<ID>",
}
WEBLINK_FORMS = ("mailbox", "plain")
ID_TYPES = {"rest": ("restId", "REST ID"), "ews": ("ewsId", "EWS ID"), "immutable": (None, "immutable ID")}
OPEN_MODES = {f: label for f, label in LINK_FORMS.items() if f in WEBLINK_FORMS}
OPEN_MODES.update({f"{f}:{t}": f"{label} – {tl}" for f, label in LINK_FORMS.items() if f not in WEBLINK_FORMS
                   for t, (_, tl) in ID_TYPES.items()})
# confirmed in a real tenant (2.20.4): works for shared mailboxes and survives later moves of the mail
DEFAULT_OPEN_MODE = "deeplink_mailbox:immutable"


def build_open_link(mode: str, mailbox: str, web_link: str = "", item_id: str = "") -> str:
    """The Outlook URL for one of OPEN_MODES (web_link for the webLink forms, item_id for the others)."""
    form = mode.split(":", 1)[0]
    if form == "plain":
        return web_link
    if form == "mailbox":
        return owa_in_mailbox(web_link, mailbox)
    enc, box = quote(item_id, safe=""), quote(mailbox.lower(), safe="@")
    return {"id_mailbox": f"{OWA_MAIL}/{box}/id/{enc}",
            "id_plain": f"{OWA_MAIL}/id/{enc}",
            "deeplink": f"{OWA_MAIL}/deeplink/read/{enc}?ItemID={enc}&exvsurl=1",
            "deeplink_mailbox": f"{OWA_MAIL}/{box}/deeplink/read/{enc}?ItemID={enc}&exvsurl=1"}[form]


def resolve_open_link(graph, mode: str, mailbox: str, message_id: str, cache: dict | None = None) -> str:
    """Ask Graph for what `mode` needs (webLink or the ID in the wanted format) and build the URL.

    message_id is the immutable ID. cache: Graph answers per message, so the link test page can build every
    variant with few requests. Raises GraphError if the mail no longer exists."""
    cache = {} if cache is None else cache
    form, _, id_type = mode.partition(":")
    if form in WEBLINK_FORMS:
        if "weblink" not in cache:
            cache["weblink"] = graph.get_web_link(message_id)
        return build_open_link(mode, mailbox, web_link=cache["weblink"])
    target = ID_TYPES.get(id_type or "rest", ID_TYPES["rest"])[0]
    if target is None:
        if "exists" not in cache:              # the ID needs no lookup – only check that the mail still exists
            graph.get_web_link_immutable(message_id)
            cache["exists"] = True
        item_id = message_id
    else:
        if target not in cache:
            cache[target] = graph.translate_id(message_id, target)
        item_id = cache[target]
    return build_open_link(mode, mailbox, item_id=item_id)


def owa_in_mailbox(link: str, mailbox: str) -> str:
    """'https://outlook.office365.com/owa/?ItemID=…' -> 'https://outlook.office365.com/owa/<mailbox>/?ItemID=…' –
    Outlook on the web then opens the mail in that (e.g. shared) mailbox instead of the user's own one."""
    p = urlsplit(link)
    if not mailbox or not p.path.rstrip("/").endswith("/owa"):
        return link
    return urlunsplit((p.scheme, p.netloc, f"{p.path.rstrip('/')}/{quote(mailbox.lower(), safe='@')}/",
                       p.query, p.fragment))

from .rules import MailView, Rule


def mail_link(mail: MailView, mailbox: str = "") -> str:
    """Link to the mail in Outlook that still works after MailRouter moved it.

    Graph's webLink contains the ID the mail has in its folder at the time it was read – it breaks as soon as the mail
    is moved. MailRouter uses immutable IDs, so with MAILROUTER_BASE_URL set the link points to MailRouter
    (/open/<mailbox>/<id>), which forwards to Outlook in the variant chosen in the link test. Without a base URL the
    Outlook deeplink with the immutable ID is used directly (it survives moves, too)."""
    base = (os.environ.get("MAILROUTER_BASE_URL") or "").strip().rstrip("/")
    if mailbox and mail.id:
        if base:
            return f"{base}/open/{quote(mailbox.lower(), safe='@')}/{quote(mail.id, safe='')}"
        return build_open_link(DEFAULT_OPEN_MODE, mailbox, item_id=mail.id)
    return mail.raw.get("webLink") or ""

# German placeholder names from earlier versions keep working
_ALIASES = {"betreff": "subject", "absender": "sender", "absender_name": "sender_name", "empfangen": "received",
            "vorschau": "preview", "text": "body", "regel": "rule", "postfach": "mailbox"}

PLACEHOLDERS = ["subject", "sender", "sender_name", "received", "preview", "body", "rule", "match_label", "mailbox",
                "inbox_tab", "link", "appinstance"]

# values found by the rule's "search regex" in the mail text: its named groups {regex-NAME}
# (3.27: the numbered {searchregex1} … {searchregex9} were removed)
SEARCH_FLAGS = re.IGNORECASE | re.MULTILINE


def search_text(mail, where: str = "body") -> str:
    """The text the search regex looks at: body (default), subject, or subject + line break + body."""
    if where == "subject":
        return mail.subject or ""
    if where == "subject+body":
        return f"{mail.subject or ''}\n{mail.body or ''}"
    return mail.body or ""


NAMED_PREFIX = "regex-"     # named group (?P<pid>…) -> {regex-pid}: the prefix rules out clashes with built-ins


def search_named(pattern: str, text: str) -> dict[str, str]:
    """{regex-NAME} for every named group (?P<NAME>…) of the search regex: its value in the FIRST match (empty if the
    group did not take part or nothing matched). Keys without the prefix; {} for an invalid pattern or a pattern
    without named groups. Not case-sensitive, ^ and $ match per line (SEARCH_FLAGS)."""
    try:
        rx = re.compile(pattern or "", SEARCH_FLAGS)
    except re.error:
        return {}
    if not rx.groupindex:
        return {}
    m = saferegex.search(pattern or "", text or "", SEARCH_FLAGS)     # 4.17: with a time limit
    return {n: ((m.group(n) or "").strip() if m else "") for n in sorted(rx.groupindex, key=rx.groupindex.get)}


def search_context(pattern: str, text: str) -> dict[str, str]:
    """{regex-NAME} for every named group of the pattern (empty if nothing was found)."""
    return {NAMED_PREFIX + n: v for n, v in search_named(pattern, text).items()}


def context_for(mail: MailView, rule: Rule, mailbox: str = "") -> dict[str, str]:
    """All placeholder values for the texts of a rule's actions (PLACEHOLDERS plus {regex-…} of the search regex).
    {link} may point to MailRouter's /open/… redirect (see mail_link)."""
    return {
        "mailbox": mailbox,
        "sender": mail.sender,
        "sender_name": mail.sender_name or mail.sender,
        "subject": mail.subject,
        "received": mail.received,
        "preview": mail.raw.get("bodyPreview") or mail.body[:250],
        "body": mail.body,
        "rule": rule.name,
        "match_label": ", ".join(rule.match_labels(mail)),   # 4.13: labels of the sub-rules that matched
        "inbox_tab": mail.inbox_tab,
        "link": mail_link(mail, mailbox),
        "appinstance": app_name(),
        **search_context(str(rule.params.get("search_regex") or ""),
                         search_text(mail, str(rule.params.get("search_regex_in") or "body"))),
    }


def render(template: str, ctx: dict[str, str], escape=None) -> str:
    """Replace known placeholders only – {name} or with a maximum length {name:512}; other curly braces stay
    untouched. escape: applied to every value (e.g. html.escape for HTML mails)."""
    return fill(template, ctx, aliases=_ALIASES, escape=escape)
