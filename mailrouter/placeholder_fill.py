"""Fill placeholders such as {subject} – optionally with a maximum length: {body:512}.

Used for the texts of rules (templating.render) and of reminders (subjects, templates, instructions).
{name:N} inserts at most N characters of the value; a longer value is cut and ends with "…" (counted in N).
Unknown placeholders – with or without a length – stay as they are.
"""
from __future__ import annotations

import re
from typing import Callable, Mapping

PATTERN = re.compile(r"\{(\w+(?:-\w+)*)(?::(\d{1,6}))?\}")     # names may contain "-" ({regex-pid})
ELLIPSIS = "…"
_DANGLING_HTML = re.compile(r"&[#\w]*$|<[^>]*$")      # a cut-off entity (&am…) or tag (<im…) at the end


def shorten(value: str, limit: int | None, html: bool = False) -> str:
    """`value` cut to at most `limit` characters (incl. the "…"). html: the value is HTML – a cut-off entity or tag
    at the end is removed."""
    value = str(value)
    if limit is None or len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit] if not html else ""
    cut = value[:limit - 1]
    if html:
        cut = _DANGLING_HTML.sub("", cut)
    return cut.rstrip() + ELLIPSIS


def fill(template: str, values: Mapping[str, str], *, aliases: Mapping[str, str] | None = None,
         escape: Callable[[str], str] | None = None, html_values: Mapping[str, str] | None = None) -> str:
    """Replace {name} and {name:N}.

    aliases: other names for a placeholder (e.g. German ones from earlier versions).
    escape: applied to a value after it has been shortened (HTML mails – the length counts the text, not the
    escaped HTML).
    html_values: values that already are HTML (a link, an image …) – inserted as they are, shortened without
    breaking an entity or tag."""
    def repl(m: re.Match) -> str:
        key = (aliases or {}).get(m.group(1), m.group(1))
        limit = int(m.group(2)) if m.group(2) is not None else None
        if html_values is not None and key in html_values:
            return shorten(html_values[key], limit, html=True)
        if key not in values:
            return m.group(0)
        value = shorten(values[key], limit)
        return escape(value) if escape else value
    return PATTERN.sub(repl, template or "")
