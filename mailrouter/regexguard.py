"""Regular expressions that can stall the worker (catastrophic backtracking, "ReDoS").

Python's re has no time limit, and rule patterns run against mail texts that outsiders write. A repetition whose
body is itself an unbounded repetition plus nothing that must match – (a+)+, (\\w+\\s?)*, (.*)* – needs exponential
time on a text that almost matches. Such patterns are refused when a rule, a library regex or a regex test is saved
or run from the web UI. (\\w+\\.)+ stays allowed: the dot must match between two repetitions.

Callers: rules.entry_regex_risks (rule save / import), search_regexes (library), the regex test in the web UI
(check). The check works on the parse tree of Python's own regex parser (re._parser, an internal module), so it sees
the pattern exactly as re does. It is a heuristic: it catches the common nested-repetition shapes, not every slow
pattern (e.g. overlapping alternatives like (a|a)* are not detected).
"""
from __future__ import annotations

import re

try:                                                    # Python 3.11+
    from re import _constants as _c, _parser as _p
except ImportError:                                     # pragma: no cover
    import sre_constants as _c                          # type: ignore
    import sre_parse as _p                              # type: ignore

_REPEATS = {_c.MAX_REPEAT, _c.MIN_REPEAT}
_UNBOUNDED = 50                                         # {0,50} and more counts as unbounded


def _unbounded(av) -> bool:
    """av = (min, max, body) of a repeat node: is the maximum unlimited (or large)?"""
    return av[1] is _c.MAXREPEAT or av[1] >= _UNBOUNDED


def _min_width(state, items) -> int:
    """The minimum number of characters the items must match (0 = they can match the empty string)."""
    if not items:
        return 0
    return _p.SubPattern(state, list(items)).getwidth()[0]


def _has_unbounded_repeat(items) -> bool:
    """An unbounded repetition directly in the items (also inside groups and alternatives)."""
    for op, av in items:
        if op in _REPEATS and _unbounded(av):
            return True
        if op is _c.SUBPATTERN and _has_unbounded_repeat(av[-1]):
            return True
        if op is _c.BRANCH and any(_has_unbounded_repeat(b) for b in av[1]):
            return True
    return False


def _flat(items) -> list:
    """The items with groups dissolved: (\\w+\\.) -> \\w+ and \\. ."""
    out = []
    for op, av in items:
        if op is _c.SUBPATTERN:
            out.extend(_flat(av[-1]))
        else:
            out.append((op, av))
    return out


def _check(state, items) -> bool:
    """True if the items contain a risky nested repetition: an unbounded repetition whose body (groups dissolved)
    holds another unbounded repetition while the rest of the body can be empty – then the regex engine can split
    the text between inner and outer repetition in exponentially many ways. Searches groups, alternatives,
    lookarounds and repetition bodies recursively."""
    for op, av in items:
        if op in _REPEATS:
            body = list(av[2])
            flat = _flat(body)
            if _unbounded(av):
                inner = [it for it in flat if _has_unbounded_repeat([it])]
                rest = [it for it in flat if not _has_unbounded_repeat([it])]
                if inner and _min_width(state, rest) == 0:
                    return True
            if _check(state, body):
                return True
        elif op is _c.SUBPATTERN:
            if _check(state, av[-1]):
                return True
        elif op is _c.BRANCH:
            if any(_check(state, b) for b in av[1]):
                return True
        elif op in (_c.ASSERT, _c.ASSERT_NOT):
            if _check(state, av[1]):
                return True
    return False


def regex_risk(pattern: str) -> str | None:
    """Why the pattern is refused – None if it is fine (invalid patterns are left to re.compile)."""
    try:
        tree = _p.parse(pattern)
    except (re.error, RecursionError, OverflowError):
        return None
    try:
        risky = _check(tree.state, list(tree))
    except (RecursionError, OverflowError):
        risky = True                                    # too deeply nested to check: refuse to be safe
    if risky:
        return ("nested repetition like (a+)+ or (\\w+\\s?)* – it can take minutes on a long mail and stop the "
                "processing; write it without the outer repetition or put something fixed between the parts")
    return None


def check(pattern: str) -> re.Pattern:
    """re.compile – plus re.error for a pattern that can stall the worker."""
    rx = re.compile(pattern)
    why = regex_risk(pattern)
    if why:
        raise re.error(why)
    return rx
