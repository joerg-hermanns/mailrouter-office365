"""Generic HTTP webhook: sends the mail data as JSON to any system
(ticketing, Power Automate, n8n, your own backend …).

The URL is either given in the rule (https:// only) or a name from Settings → Webhooks. Extra JSON can set
"method" (POST / PUT / PATCH) and "headers" (an object; the values may contain placeholders).
"""
from __future__ import annotations

import requests

from ..netguard import safe_error
from ..templating import render
from . import ActionContext, ActionError, register
from .teams import resolve_url


@register
class Webhook:
    """Send the mail's data (sender, subject, body, link …) plus the rule's rendered 'Message' as one JSON object;
    any answer other than 2xx makes the action fail."""
    name = "webhook"
    label = "HTTP webhook (JSON)"
    fields = ["webhook_url", "webhook_message"]

    def validate(self, params: dict) -> list[str]:
        problems = [] if params.get("webhook_url") else ["'Webhook' is empty"]
        method = str(params.get("method", "POST")).upper()
        if method not in ("POST", "PUT", "PATCH"):
            problems.append(f"method '{method}' not allowed (POST/PUT/PATCH)")
        return problems

    def run(self, ctx: ActionContext) -> str:
        p = ctx.rule.params
        url = resolve_url(p["webhook_url"], ctx.config.webhooks)
        if not url:
            raise ActionError(f"webhook '{p['webhook_url']}' is neither a URL nor configured in settings")
        payload = {
            "rule": ctx.rule.name,
            "match_label": ctx.template_vars.get("match_label", ""),
            "mailbox": ctx.template_vars.get("mailbox"),
            "sender": ctx.mail.sender,
            "sender_name": ctx.mail.sender_name,
            "subject": ctx.mail.subject,
            "received": ctx.mail.received,
            "inbox_tab": ctx.mail.inbox_tab,
            "body": ctx.mail.body,
            "link": ctx.template_vars.get("link"),
            "internet_message_id": ctx.mail.raw.get("internetMessageId"),
            "message": render(p.get("message", ""), ctx.template_vars),
        }
        if ctx.watch:                                    # watch alert: no mail – what the watch knows instead
            payload = {"event": ctx.watch.get("event"), "rule": ctx.rule.name, "match_label": ctx.watch.get("match_label", ""),
                       "mailbox": ctx.watch.get("mailbox"),
                       "last_seen": ctx.watch.get("last_seen"), "silent_hours": ctx.watch.get("silent_hours"),
                       "threshold_hours": ctx.watch.get("threshold"), "subject": ctx.mail.subject,
                       "message": payload["message"]}
        headers = {k: render(str(v), ctx.template_vars) for k, v in (p.get("headers") or {}).items()}
        try:
            resp = ctx.http.request(str(p.get("method", "POST")).upper(), url, json=payload,
                                    headers=headers, timeout=ctx.config.http_timeout_seconds,
                                    allow_redirects=False)       # a redirect could lead into the own network
        except requests.RequestException as exc:
            raise ActionError(f"webhook not reachable: {safe_error(exc)}") from exc
        if resp.status_code >= 300:
            raise ActionError(f"webhook returned {resp.status_code}: {resp.text[:300]}")
        return f"webhook {resp.status_code}"
