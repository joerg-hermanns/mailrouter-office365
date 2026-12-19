"""Mail actions: send a new mail, forward / reply to the original, move only, delete.

All mails go out through the GraphClient of the mailbox the mail came from (ctx.graph); graph.py adds the
X-MailRouter loop header so MailRouter never processes its own notifications again. Recipients, subject and
message may contain placeholders ({subject}, {sender_name} …) that are filled with templating.render().
"""
from __future__ import annotations

import html as _html

from ..graph import GraphError, automatic_mail
from ..templating import render
from . import ActionContext, ActionError, register


def _importance(ctx: ActionContext) -> dict:
    """The rule's importance (low / normal / high) for the mail MailRouter sends – only passed on if set."""
    imp = getattr(ctx.rule, "importance", "") or ""
    return {"importance": imp} if imp else {}


@register
class SendMail:
    """New mail to 'Recipients' with 'Subject' and 'Message' (placeholders allowed)."""
    name = "send_mail"
    label = "Send a new mail"
    fields = ["send_mail_recipients", "send_mail_subject", "send_mail_message"]

    def validate(self, params: dict) -> list[str]:
        problems = []
        if not params.get("recipients"):
            problems.append("'Recipients' is empty")
        if not params.get("subject"):
            problems.append("'Subject' is empty")
        return problems

    def run(self, ctx: ActionContext) -> str:
        p = ctx.rule.params
        to = [render(r, ctx.template_vars) for r in p["recipients"]]
        subject = render(p["subject"], ctx.template_vars)
        # an HTML mail: the values from the received mail (subject, text, sender …) as text, never as HTML –
        # otherwise every sender could put links or buttons into the notification
        body = render(p.get("message") or "Automatic notification for: {subject}", ctx.template_vars,
                      escape=_html.escape if p.get("html") else None)
        try:
            ctx.graph.send_mail(to, subject, body, cc=p.get("cc"), html=bool(p.get("html")),
                                sender=p.get("from") or ctx.config.send_as, **_importance(ctx))
        except GraphError as exc:
            raise ActionError(f"sending mail failed: {exc}") from exc
        return f"mail sent to {', '.join(to)}"


@register
class Forward:
    """Forward the original mail (with attachments); 'Message' is added as a comment."""
    name = "forward"
    label = "Forward the original (with attachments)"
    fields = ["forward_recipients", "forward_message"]

    def validate(self, params: dict) -> list[str]:
        return [] if params.get("recipients") else ["'Recipients' is empty"]

    def run(self, ctx: ActionContext) -> str:
        p = ctx.rule.params
        to = [render(r, ctx.template_vars) for r in p["recipients"]]
        try:
            ctx.graph.forward_message(ctx.mail.id, to, render(p.get("message", ""), ctx.template_vars),
                                      **_importance(ctx))
        except GraphError as exc:
            raise ActionError(f"forwarding failed: {exc}") from exc
        return f"forwarded to {', '.join(to)}"


@register
class Reply:
    """Reply to the sender (or all, Extra JSON "reply_all"); 'Message' is the reply text.

    Automatic mails (out-of-office, bounces, list mails – see graph.automatic_mail) get no reply, so two
    auto-responders cannot answer each other forever; this counts as success.
    """
    name = "reply"
    label = "Reply to the sender"
    fields = ["reply_message"]

    def validate(self, params: dict) -> list[str]:
        return [] if params.get("message") else ["'Message' is empty"]

    def run(self, ctx: ActionContext) -> str:
        why = automatic_mail(ctx.mail.raw or {})
        if why:                                  # no answer to out-of-office notes, bounces, newsletters …
            return f"no reply – automatic mail ({why})"
        try:
            ctx.graph.reply_message(ctx.mail.id, render(ctx.rule.params["message"], ctx.template_vars),
                                    reply_all=bool(ctx.rule.params.get("reply_all")), **_importance(ctx))
        except GraphError as exc:
            raise ActionError(f"reply failed: {exc}") from exc
        return f"reply sent to {ctx.mail.sender}"


@register
class MoveOnly:
    """No action – the mail is only moved to the target folder."""
    name = "move"
    label = "Move only (no other action)"
    fields = []

    def run(self, ctx: ActionContext) -> str:
        return "move only"


@register
class Delete:
    """Delete the mail. Always runs as the last step and replaces moving to the target folder.

    The deletion itself is done by the processor (like moving), so it can be retried safely
    after an error without repeating other actions.
    """
    name = "delete"
    label = "Delete the mail (instead of moving it)"
    fields = ["delete_mode"]
    terminal = True                 # skipped by the processor's action loop – see Processor._finish

    def run(self, ctx: ActionContext) -> str:
        return "will be deleted"
