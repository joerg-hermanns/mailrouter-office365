"""Pop-up message to logged-on Windows users through a Message Router server (3.23).

The server is set up under Settings → Message Router (MailRouter registers there as a sender and has to be approved
once by the Message Router administrator). Per rule: recipients (UPNs and/or @groups), title, text, severity and
display time.

The protocol itself (UDP, ECDH key exchange, AES-GCM, key pinning) lives in mailrouter/messagerouter.py; this module
only maps a rule to one mr.send() call. The settings are read fresh from settings.json on every run, so changes in
the web UI apply without a restart.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from .. import messagerouter as mr
from ..config import Config
from .. import text_defaults as td
from ..templating import render
from . import ActionContext, ActionError, register

log = logging.getLogger(__name__)
TARGET = re.compile(r"^(@[\w.\-]+|[^@\s]+@[^@\s]+|\{[\w:\-]+\})$")      # UPN, @group or a placeholder


def router_settings(config) -> tuple[dict, Path]:
    """(Message Router settings with defaults, data folder holding the sender key) – both next to settings.json."""
    sfile = getattr(config, "settings_file", None)
    overrides = Config.read_overrides(sfile) if sfile else {}
    return mr.settings(overrides), Path(sfile).parent if sfile else Path(".")


_ZWSP = "\u200b"
_MARKUP_CHARS = re.compile(r"([*_`\[\]~|])")
_LINE_START = re.compile(r"(?m)^(\s*)([#>\-+]|\d+\.)")


def defuse_markup(value: str) -> str:
    """A placeholder value for a text with Message Router markup: the text of a mail (subject, sender …) must not
    be able to add formatting such as **bold**, [red]…[/red] or a heading. A zero-width space after every markup
    character and before a line-leading #, >, -, + or "1." keeps the text readable but breaks the markup."""
    value = _MARKUP_CHARS.sub(lambda m: m.group(1) + _ZWSP, str(value))
    return _LINE_START.sub(lambda m: m.group(1) + _ZWSP + m.group(2), value)


@register
class MessageRouterPopup:
    """Show a pop-up to Windows users. Without an own 'Message' the mail's plain text is shown (format "plain"),
    with one the rendered text may use the Message Router's markup."""
    name = "messagerouter"
    label = "Pop-up via Message Router"
    fields = ["messagerouter_recipients", "messagerouter_subject", "messagerouter_message",
              "messagerouter_severity", "messagerouter_timeout"]

    def validate(self, params: dict) -> list[str]:
        problems = []
        to = params.get("recipients") or []
        if not to:
            problems.append("'Recipients' is empty (UPNs and/or @groups)")
        bad = [t for t in to if not TARGET.match(t.strip())]
        if bad:
            problems.append(f"recipients must be UPNs (user@domain) or @groups: {', '.join(bad)}")
        if str(params.get("messagerouter_severity") or "LOW").upper() not in mr.SEVERITIES:
            problems.append(f"severity '{params.get('messagerouter_severity')}' unknown ({' / '.join(mr.SEVERITIES)})")
        t = params.get("messagerouter_timeout", 0)
        try:
            t = int(float(t if t not in (None, "") else 0))
        except (TypeError, ValueError):
            pass
        if not isinstance(t, int) or not 0 <= t <= mr.TIMEOUT_MAX:
            problems.append(f"display time '{t}' – seconds between 0 (until confirmed) and {mr.TIMEOUT_MAX}")
        return problems

    def run(self, ctx: ActionContext) -> str:
        """Sends the pop-up. With "ignore send errors" (settings) a failure is logged, the action counts as done."""
        s, data_dir = router_settings(ctx.config)
        try:
            return self._run(ctx, s, data_dir)
        except ActionError as exc:
            if not s["ignore_errors"]:
                raise
            box = ctx.template_vars.get("mailbox") or ""
            log.error("[%s]   FAILED %s - error ignored (rule '%s', mail '%s' from %s)",
                      box, exc, ctx.rule.name, ctx.mail.subject, ctx.mail.sender)
            return f"pop-up failed – error ignored: {exc}"

    def _run(self, ctx: ActionContext, s: dict, data_dir: Path) -> str:
        p = ctx.rule.params
        if not s["enabled"]:
            raise ActionError("Message Router is switched off (Settings → Message Router)")
        to = [render(t, ctx.template_vars).strip() for t in p.get("recipients") or []]
        to = [t for t in to if t]
        title = render(td.text(ctx.config, "messagerouter_subject", p.get("subject")), ctx.template_vars)
        if (p.get("message") or "").strip():                 # own text: formatting (markup) allowed
            text, fmt = render(p["message"], ctx.template_vars, escape=defuse_markup), "markup"
        else:                                                # the mail's text, shown unchanged
            text, fmt = ctx.mail.body or ctx.mail.subject or "(no text)", "plain"
        if len(text) > mr.MAX_TEXT:
            text = text[:mr.MAX_TEXT - 1] + "…"
        from_label = render(s["from_label"], ctx.template_vars) if s["from_label"] else ""
        try:
            res = mr.send(s, data_dir, to, title, text, str(p.get("messagerouter_severity") or "LOW").upper(),
                          int(p.get("messagerouter_timeout") or 0), from_label, fmt)
        except Exception as exc:  # noqa: BLE001 – protocol, network or key file
            raise ActionError(f"Message Router: {exc}") from exc
        users = res.get("recipients") or []
        extra = f", not yet signed in: {', '.join(res['unknownUsers'])}" if res.get("unknownUsers") else ""
        return (f"pop-up {res.get('msgId')} sent to {len(users)} user(s), {res.get('onlineClients', 0)} client(s) "
                f"online{extra}")
