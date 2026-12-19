"""Running numbers per mailbox (rules, clean-up folders): the order in which they are evaluated / run.

Each mailbox has a start number and a step (Settings → General → Mailboxes); a new entry gets the next number after
the highest one of its mailbox, "Renumber" numbers all entries of a mailbox start, start + step, … in their current
order.

Works on plain entry dicts with a "mailbox" key; `key` names the number field ("priority" for rules – see
rules.next_number / renumber_per_mailbox – and "no" for the clean-up folders in cleanup.py).
"""
from __future__ import annotations

from typing import Callable

DEFAULT_START = 10
DEFAULT_STEP = 10
START_MIN, START_MAX = 0, 99999
STEP_MIN, STEP_MAX = 1, 1000

StartStep = Callable[[str], tuple[int, int]]        # mailbox address (lower case) -> (start, step)


def defaults(_mailbox: str = "") -> tuple[int, int]:
    """StartStep used when the settings give none: 10, 20, 30 … for every mailbox."""
    return DEFAULT_START, DEFAULT_STEP


def clamp_start(value, default: int = DEFAULT_START) -> int:
    """Start number from the settings; invalid or out of range -> default."""
    return _int(value, default, START_MIN, START_MAX)


def clamp_step(value, default: int = DEFAULT_STEP) -> int:
    """Step from the settings; invalid or out of range -> default."""
    return _int(value, default, STEP_MIN, STEP_MAX)


def _int(value, default: int, lo: int, hi: int) -> int:
    """int(value) if it is a number within lo … hi, otherwise default (not clamped to the limit)."""
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return default
    return n if lo <= n <= hi else default


def _mbx(e: dict) -> str:
    return (e.get("mailbox") or "").lower()


def next_number(entries: list[dict], mailbox: str, key: str, start: int = DEFAULT_START,
                step: int = DEFAULT_STEP) -> int:
    """Number for a new entry in this mailbox: the start number, or the highest number + step."""
    # bool is a subclass of int – a stray True/False must not count as number 1/0
    nums = [e[key] for e in entries if isinstance(e.get(key), int) and not isinstance(e.get(key), bool)
            and _mbx(e) == (mailbox or "").lower()]
    return max(nums) + step if nums else start


def renumber(entries: list[dict], key: str, start_step: StartStep = defaults,
             mailboxes: list[str] | None = None, tiebreak: Callable[[dict], object] | None = None) -> int:
    """Number the entries of every mailbox (or only of `mailboxes`) start, start + step, … in their current order:
    by number, then `tiebreak` (default: position in the list); entries without a number go last.
    Changes the entries in place, returns how many got another number."""
    wanted = {m.lower() for m in mailboxes} if mailboxes is not None else None
    groups: dict[str, list[tuple[int, dict]]] = {}
    for pos, e in enumerate(entries):
        if wanted is None or _mbx(e) in wanted:
            groups.setdefault(_mbx(e), []).append((pos, e))
    changed = 0
    for mbx, items in groups.items():
        # sort is stable; 10**12 puts entries without a valid number after all numbered ones
        items.sort(key=lambda t: (t[1][key] if isinstance(t[1].get(key), int) else 10**12,
                                  tiebreak(t[1]) if tiebreak else t[0]))
        start, step = start_step(mbx)
        for i, (_, e) in enumerate(items):
            n = start + i * step
            if e.get(key) != n:
                e[key] = n
                changed += 1
    return changed
