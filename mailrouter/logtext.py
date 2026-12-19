"""Plain log lines: no emoji or typographic symbols in the log file (3.31.3).

Log messages – and the subjects, names and folders they contain – may hold characters such as 🗑, ✓, ⚠, “ ”, – or →.
PlainFormatter writes them as plain text: known symbols become ASCII (– -> -, → -> ->, … -> ..., “” -> ", ✓ -> OK),
any other symbol or emoji is left out. Letters of all languages (ä, ö, ü, é …) stay as they are.

Installed for every log handler (stdout and the log file) by __main__.setup_logging. Only the log output is
changed – the messages shown in the web UI (e.g. RunStats.details) keep their symbols.
"""
from __future__ import annotations

import logging
import unicodedata

_MAP = str.maketrans({
    "–": "-", "—": "-", "‑": "-", "−": "-",
    "→": "->", "←": "<-", "↑": "up", "↓": "down", "⇒": "=>",
    "…": "...", "·": "-", "•": "*", "×": "x",
    "“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "‘": "'", "’": "'", "‚": "'",
    "✓": "OK", "✔": "OK", "✅": "OK", "✗": "FAILED", "✘": "FAILED", "❌": "FAILED",
    "⚠": "WARNING", "⏸": "PAUSED",
    "\u00a0": " ", "\u202f": " ",
})


def plain(text: str) -> str:
    """`text` without emoji / symbols (see the module doc)."""
    if text.isascii():
        return text
    text = text.translate(_MAP)
    out: list[str] = []
    dropped = False
    for ch in text:
        if ch == " " and dropped and (not out or out[-1] == " "):
            continue                                     # "x 🗑 y" -> "x y", not "x  y"
        dropped = False
        if ord(ch) >= 128 and (unicodedata.category(ch) in ("So", "Sk", "Cs", "Co") or ch in "\ufe0f\ufe0e\u200d"):
            dropped = True                               # emoji, pictographs, variation selectors -> left out
            continue
        out.append(ch)
    return "".join(out)


class PlainFormatter(logging.Formatter):
    """logging.Formatter whose lines contain no emoji / typographic symbols."""

    def format(self, record: logging.LogRecord) -> str:
        return plain(super().format(record))
