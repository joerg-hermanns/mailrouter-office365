"""Fill placeholders such as {subject} – optionally with a maximum length: {body:512}.

Used for the texts of rules (templating.render) and of reminders (subjects, templates, instructions).
{name:N} inserts at most N characters of the value; a longer value is cut and ends with "…" (counted in N).
Unknown placeholders – with or without a length – stay as they are.

Conditional parts: [[Telefon: {customer_phone}]] shows its content only if every placeholder in it has a value
(not empty); otherwise the whole part disappears – on a line of its own together with that line. Parts can be nested;
a part without placeholders of its own is shown if at least one of the parts inside it is shown.
[[…]] without a placeholder in it stays exactly as it is (e.g. a JSON array in a webhook text).

How the [[…]] parts are resolved (resolve_blocks): the innermost part is handled first and replaced by a marker
from the Unicode private use area (_SHOWN / _DROPPED / _KEEP_*), so the next outer part can see whether something
inside it was shown; at the end all markers are removed. The parts are resolved before the placeholders are filled,
so a value containing "[[" or "]]" can never create or close a part.
"""
from __future__ import annotations

import re
from typing import Callable, Mapping

PATTERN = re.compile(r"\{(\w+(?:-\w+)*)(?::(\d{1,6}))?\}")     # names may contain "-" ({regex-pid})
ELLIPSIS = "…"
_DANGLING_HTML = re.compile(r"&[#\w]*$|<[^>]*$")      # a cut-off entity (&am…) or tag (<im…) at the end
BLOCK = re.compile(r"\[\[((?:(?!\[\[|\]\]).)*)\]\]", re.S)   # innermost [[…]]
_KEEP_OPEN, _KEEP_CLOSE = "\ue000", "\ue001"         # stand-ins for [[ ]] of parts that stay literally
_SHOWN, _DROPPED = "\ue002", "\ue003"                # marks where an inner part was shown / left out


def _blank(s: str) -> bool:
    """Only white space (and markers of inner parts) – used to tell whether a part stands on a line of its own."""
    return not s.replace(_SHOWN, "").replace(_DROPPED, "").strip()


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


def _drop(text: str, start: int, end: int) -> str:
    """text without [start, end) – and without the whole line if the part stood on a line of its own."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    rest = text[end:] if line_end < 0 else text[end:line_end]
    if not (_blank(text[line_start:start]) and _blank(rest)):
        return text[:start] + _DROPPED + text[end:]
    if line_end >= 0:
        return text[:line_start] + _DROPPED + text[line_end + 1:]
    return text[:max(0, line_start - 1)] + _DROPPED      # last line: drop the line break before it


def resolve_blocks(template: str, has_value: Callable[[str], bool]) -> str:
    """[[…]] parts: kept without the brackets if every placeholder in them has a value, otherwise removed.
    has_value(name) says whether a placeholder (with its raw name, aliases not yet resolved) is filled."""
    text = template or ""
    if "[[" not in text:
        return text
    while (m := BLOCK.search(text)) is not None:
        inner = m.group(1)
        names = [p.group(1) for p in PATTERN.finditer(inner)]
        if not names and _SHOWN not in inner and _DROPPED not in inner:     # no placeholder at all: literal text
            text = text[:m.start()] + _KEEP_OPEN + inner + _KEEP_CLOSE + text[m.end():]
        elif all(has_value(n) for n in names) and (names or _SHOWN in inner):
            text = text[:m.start()] + _SHOWN + inner + text[m.end():]
        else:
            text = _drop(text, m.start(), m.end())
    for mark, plain in ((_KEEP_OPEN, "[["), (_KEEP_CLOSE, "]]"), (_SHOWN, ""), (_DROPPED, "")):
        text = text.replace(mark, plain)
    return text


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

    def has_value(name: str) -> bool:
        key = (aliases or {}).get(name, name)
        if html_values is not None and key in html_values:
            return bool(str(html_values[key]).strip())
        return bool(str(values.get(key, "")).strip())
    return PATTERN.sub(repl, resolve_blocks(template or "", has_value))
