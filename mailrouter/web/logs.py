"""Read the log file efficiently from the end and split it into entries (incl. multi-line tracebacks).

Used by the log viewer (/api/logs, polled by MR.logViewer in static/app.js) and by the filtered log download for
non-administrators, both in web/__init__.py. The file is the one the logging setup in __main__.py writes, one line
per record: "2026-01-31 08:00:00,123 INFO    mailrouter.worker: text".
An entry is a dict {"time", "level", "logger", "message"}; lines that do not start with a time stamp (tracebacks)
are appended to the message of the entry before them. Mailbox-specific messages start with "[address] " – that
tag is what restricts users to the log entries of their own mailboxes.
"""
from __future__ import annotations

import re
from pathlib import Path

# time stamp (milliseconds dropped), level, logger name, message
LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ (\w+)\s+([\w.]+): (.*)$")
LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def tail_lines(path: Path, max_lines: int, block: int = 65536) -> list[str]:
    """The last ``max_lines`` lines of the file, read backwards in blocks – a large log is never read completely.
    Bytes that are no valid UTF-8 (e.g. a character cut at a block border) become U+FFFD."""
    if not path or not path.exists():
        return []
    with path.open("rb") as f:
        f.seek(0, 2)
        end = f.tell()
        data = b""
        while end > 0 and data.count(b"\n") <= max_lines:
            start = max(0, end - block)
            f.seek(start)
            data = f.read(end - start) + data
            end = start
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def read_entries(path: Path, max_lines: int = 2000, min_level: str = "DEBUG",
                 text: str = "", limit: int = 500, mailboxes: list[str] | None = None) -> list[dict]:
    """Newest-first log entries, filtered.

    max_lines: how many lines to read from the end of the file (a traceback counts line by line).
    min_level: lowest level shown; unknown levels (e.g. from continuation-only text) count as INFO.
    text: case-insensitive search in the message and the logger name.
    limit: at most this many entries are returned (the newest ones).
    mailboxes: only entries tagged "[address] …" with one of these (None = everything, [] = nothing) – used for
    non-administrators, who must not see the entries of other mailboxes or untagged general entries."""
    entries: list[dict] = []
    for line in tail_lines(path, max_lines):
        m = LINE_RE.match(line)
        if m:
            entries.append({"time": m.group(1), "level": m.group(2), "logger": m.group(3), "message": m.group(4)})
        elif entries:  # continuation line (traceback)
            entries[-1]["message"] += "\n" + line
        else:          # the first line read is the rest of an entry that started before max_lines
            entries.append({"time": "", "level": "INFO", "logger": "", "message": line})
    threshold = LEVELS.index(min_level) if min_level in LEVELS else 0
    needle = text.lower().strip()
    tags = None if mailboxes is None else tuple(f"[{m.lower()}]" for m in mailboxes)
    # tags == () (no mailbox) must hide everything – "tags and …" keeps an empty tuple from matching
    out = [e for e in entries
           if (LEVELS.index(e["level"]) if e["level"] in LEVELS else 1) >= threshold
           and (not needle or needle in e["message"].lower() or needle in e["logger"].lower())
           and (tags is None or (tags and e["message"].lower().startswith(tags)))]
    return out[-limit:][::-1]  # newest first
