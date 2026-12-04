"""Read the log file efficiently from the end and split it into entries (incl. multi-line tracebacks)."""
from __future__ import annotations

import re
from pathlib import Path

LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ (\w+)\s+([\w.]+): (.*)$")
LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def tail_lines(path: Path, max_lines: int, block: int = 65536) -> list[str]:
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
    """mailboxes: only entries tagged "[address] …" with one of these (None = everything, [] = nothing)."""
    entries: list[dict] = []
    for line in tail_lines(path, max_lines):
        m = LINE_RE.match(line)
        if m:
            entries.append({"time": m.group(1), "level": m.group(2), "logger": m.group(3), "message": m.group(4)})
        elif entries:  # continuation line (traceback)
            entries[-1]["message"] += "\n" + line
        else:
            entries.append({"time": "", "level": "INFO", "logger": "", "message": line})
    threshold = LEVELS.index(min_level) if min_level in LEVELS else 0
    needle = text.lower().strip()
    tags = None if mailboxes is None else tuple(f"[{m.lower()}]" for m in mailboxes)
    out = [e for e in entries
           if (LEVELS.index(e["level"]) if e["level"] in LEVELS else 1) >= threshold
           and (not needle or needle in e["message"].lower() or needle in e["logger"].lower())
           and (tags is None or (tags and e["message"].lower().startswith(tags)))]
    return out[-limit:][::-1]  # newest first
