"""Post a message to a Teams channel via a Workflows webhook (Power Automate).

Note: the old Office 365 connector webhooks were switched off in May 2026.
In the Teams channel: ••• > Workflows > "Post to a channel when a webhook request is received",
then store the generated URL under Settings → Teams channels (or paste it into the rule).
"""
from __future__ import annotations

import requests

from ..netguard import safe_error
from .. import text_defaults as td
from ..templating import render
from . import ActionContext, ActionError, register


def resolve_url(value: str, named: dict[str, str]) -> str | None:
    """A rule may hold an https:// URL directly or the name of a URL stored in the settings (Teams channels /
    webhooks). Returns the URL, or None if the name is unknown. Plain http:// is never accepted."""
    value = (value or "").strip()
    if value.lower().startswith("https://"):
        return value
    return named.get(value)


def adaptive_card(title: str, text: str, facts: list[tuple[str, str]], link: str | None) -> dict:
    """The webhook payload: a "message" with one Adaptive Card (title, text, a fact table, optional "Open mail"
    button) – the format the Teams Workflows trigger expects. Also used for error notifications (processor.py) and the
    channel test in the settings."""
    body = [
        {"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
        {"type": "TextBlock", "text": text, "wrap": True},
    ]
    if facts:
        body.append({"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in facts]})
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }
    if link:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open mail", "url": link}]
    return {
        "type": "message",
        "attachments": [{
            "contentType": "application/vnd.microsoft.card.adaptive",
            "contentUrl": None,
            "content": card,
        }],
    }


def post_card(http: requests.Session, url: str, payload: dict, timeout: int) -> None:
    """POST the card; ActionError on network errors or any non-2xx answer. Redirects are not followed – a redirect
    could point into the internal network (SSRF); safe_error keeps the URL with its secret token out of the log."""
    try:
        resp = http.post(url, json=payload, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        raise ActionError(f"Teams webhook not reachable: {safe_error(exc)}") from exc
    if resp.status_code >= 300:
        raise ActionError(f"Teams webhook returned {resp.status_code}: {resp.text[:300]}")


@register
class TeamsMessage:
    """Post a card with title, text and the mail's key data (mailbox, sender, subject, received, rule)."""
    name = "teams"
    label = "Post to a Teams channel"
    fields = ["teams_webhook", "teams_subject", "teams_message"]

    def validate(self, params: dict) -> list[str]:
        return [] if params.get("teams_webhook") else ["'Teams channel' is empty"]

    def run(self, ctx: ActionContext) -> str:
        p = ctx.rule.params
        url = resolve_url(p["teams_webhook"], ctx.config.teams_webhooks)
        if not url:
            raise ActionError(f"Teams channel '{p['teams_webhook']}' is neither a URL nor configured in settings")
        title = render(td.text(ctx.config, "teams_subject", p.get("subject")), ctx.template_vars)
        text = render(td.text(ctx.config, "teams_message", p.get("message")), ctx.template_vars)
        if ctx.watch:                                    # watch alert: there is no mail
            lbl = ctx.watch.get("match_label", "")
            facts = [("Rule", ctx.rule.name), *([("Label", lbl)] if lbl else []),
                     ("Last mail", ctx.watch.get("last_seen", "")),
                     ("Hours without mail", ctx.watch.get("silent_hours", ""))]
        else:
            facts = [("From", ctx.template_vars["sender_name"] + f" <{ctx.mail.sender}>"),
                     ("Subject", ctx.mail.subject), ("Received", ctx.mail.received), ("Rule", ctx.rule.name)]
            if ctx.template_vars.get("match_label"):     # 4.13: which labelled sub-rule matched
                facts.append(("Label", ctx.template_vars["match_label"]))
        if ctx.template_vars.get("mailbox"):
            facts.insert(0, ("Mailbox", ctx.template_vars["mailbox"]))
        link = (ctx.template_vars.get("link") or None) if p.get("show_link", True) else None
        post_card(ctx.http, url, adaptive_card(title, text, facts, link), ctx.config.http_timeout_seconds)
        return "Teams message sent"
