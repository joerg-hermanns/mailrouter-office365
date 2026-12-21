"""Regular expressions on mail texts with a time limit (4.17).

Python's re has no time limit and cannot be interrupted: a pattern with catastrophic backtracking – e.g. many
chained .*? with (?s), when the mail lacks one of the parts – keeps the worker thread at 100 % CPU for hours, and no
other mail is processed. regexguard refuses the common nested shapes on save, but not every slow pattern.

So every pattern that runs on mail content goes through search() here: it uses the third-party module "regex"
(compatible with re's syntax in its default VERSION0 mode, incl. atomic groups and possessive quantifiers), which
stops a search after `timeout` seconds. A timeout counts as "no match"; it is logged as an error and kept in
last_timeouts() so the caller can report it (Processed mails, regex test).

If "regex" is missing (never in the Docker image), or a pattern compiles only with re, re is used without a limit –
the behaviour of the versions before 4.17.

Callers: rules (re: senders, keywords, attachment names, value keywords), templating.search_named (search regex),
the regex test of the web UI.
"""
from __future__ import annotations

import logging
import re
import threading
from functools import lru_cache

try:
    import regex as _regex
except ImportError:                                     # pragma: no cover – the Docker image always has it
    _regex = None

log = logging.getLogger(__name__)

TIMEOUT = 2.0               # seconds per search on one mail text
_FLAGS = (("IGNORECASE", re.IGNORECASE), ("MULTILINE", re.MULTILINE), ("DOTALL", re.DOTALL),
          ("VERBOSE", re.VERBOSE), ("ASCII", re.ASCII))
_local = threading.local()


class RegexTimeout(Exception):
    """A search took longer than the limit (only raised by search(..., raise_timeout=True))."""


def available() -> bool:
    """True if searches have a time limit (module "regex" installed)."""
    return _regex is not None


@lru_cache(maxsize=512)
def _compile(pattern: str, flags: int):
    """The compiled pattern: regex (with time limit) if possible, else re. Raises re.error for an invalid pattern."""
    if _regex is not None:
        rflags = _regex.VERSION0
        for name, bit in _FLAGS:
            if flags & bit:
                rflags |= getattr(_regex, name)
        try:
            return _regex.compile(pattern, rflags), True
        except Exception:  # noqa: BLE001 – a pattern only re understands: run it with re (no limit)
            pass
    return re.compile(pattern, flags), False


def search(pattern: str, text: str, flags: int = 0, timeout: float | None = None, raise_timeout: bool = False):
    """Like re.search(pattern, text, flags) – but stops after `timeout` seconds (default TIMEOUT). On a timeout:
    None (logged, kept for last_timeouts) or RegexTimeout with raise_timeout. re.error for an invalid pattern."""
    rx, limited = _compile(pattern, flags)
    if not limited:
        return rx.search(text)
    try:
        return rx.search(text, timeout=TIMEOUT if timeout is None else timeout)
    except TimeoutError:
        short = pattern if len(pattern) <= 80 else pattern[:77] + "…"
        msg = (f"regular expression stopped after {TIMEOUT if timeout is None else timeout:g} s (text of "
               f"{len(text)} characters) – it is too slow for this mail and counts as 'no match': {short}")
        if raise_timeout:
            raise RegexTimeout(msg) from None
        log.error(msg)
        _seen().append(msg)
        return None


PROBE_SIZE = 30_000         # characters of a probe text (a typical HTML mail)
PROBE_TIMEOUT = 1.0         # seconds a probe may take


def slow_probe(pattern: str, text: str, flags: int = 0) -> str | None:
    """Regex test (web UI): does the pattern stay fast when the sample mail is incomplete? Many patterns are fast on
    the sample they were written for but backtrack for minutes when a later part is missing. The sample is cut off at
    75 / 50 / 25 % and filled up to PROBE_SIZE characters with table rows (text in cells, like the rest of a real
    mail); a probe over PROBE_TIMEOUT seconds -> a warning text, else None. Without the module "regex" nothing is
    probed (no time limit)."""
    if _regex is None or not text:
        return None
    row = "<tr><td>Info</td><td>some value</td></tr>\n"
    for pct in (75, 50, 25):
        cut = text[:len(text) * pct // 100]
        filler = row * max(0, (PROBE_SIZE - len(cut)) // len(row))
        try:
            search(pattern, cut + filler, flags, timeout=PROBE_TIMEOUT, raise_timeout=True)
        except RegexTimeout:
            return (f"Fast on this sample, but more than {PROBE_TIMEOUT:g} s when the mail is cut off after {pct} % "
                    f"(as if a later part were missing). On such a mail MailRouter stops the regex after "
                    f"{TIMEOUT:g} s and its values stay empty. Usually the cause is many .*? in a row: put each "
                    f"part in an atomic group (?>…) so the regex does not search the whole mail again for it.")
        except re.error:
            return None
    return None


def _seen() -> list[str]:
    if not hasattr(_local, "timeouts"):
        _local.timeouts = []
    return _local.timeouts


def reset_timeouts() -> None:
    """Forget the timeouts of this thread – called before a mail is processed."""
    _local.timeouts = []


def last_timeouts() -> list[str]:
    """The timeouts of this thread since the last reset_timeouts() (one text each, no duplicates)."""
    return list(dict.fromkeys(_seen()))
