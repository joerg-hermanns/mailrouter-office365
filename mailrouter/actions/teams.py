"""Post a message to a Teams channel via a Workflows webhook (Power Automate).

Note: the old Office 365 connector webhooks were switched off in May 2026.
In the Teams channel: ••• > Workflows > "Post to a channel when a webhook request is received",
then store the generated URL under Settings → Teams channels (or paste it into the rule).
"""
from __future__ import annotations

import requests

from ..netguard import safe_error
from ..templating import render
from . import ActionContext, ActionError, register


def resolve_url(value: str, named: dict[str, str]) -> str | None:
    value = (value or "").strip()
    if value.lower().startswith("https://"):
        return value
    return named.get(value)


def adaptive_card(title: str, text: str, facts: list[tuple[str, str]], link: str | None) -> dict:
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
    try:
        resp = http.post(url, json=payload, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        raise ActionError(f"Teams webhook not reachable: {safe_error(exc)}") from exc
    if resp.status_code >= 300:
        raise ActionError(f"Teams webhook returned {resp.status_code}: {resp.text[:300]}")


@register
class TeamsMessage:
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
        title = render(p.get("subject") or "New mail: {subject}", ctx.template_vars)
        text = render(p.get("message") or "{preview}", ctx.template_vars)
        facts = [("From", ctx.template_vars["sender_name"] + f" <{ctx.mail.sender}>"),
                 ("Subject", ctx.mail.subject), ("Received", ctx.mail.received), ("Rule", ctx.rule.name)]
        if ctx.template_vars.get("mailbox"):
            facts.insert(0, ("Mailbox", ctx.template_vars["mailbox"]))
        link = ctx.template_vars.get("link") if p.get("show_link", True) else None
        post_card(ctx.http, url, adaptive_card(title, text, facts, link), ctx.config.http_timeout_seconds)
        return "Teams message sent"
