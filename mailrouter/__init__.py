"""MailRouter – rule-based processing of Office 365 mailboxes via Microsoft Graph."""
__version__ = "3.21.0"

BUILD_FILE = "BUILD_DATE"        # written by the Dockerfile at build time (UTC, ISO 8601)


def build_date() -> str:
    """When this image was built: "2026-12-09 22:10 UTC". Order: environment MAILROUTER_BUILD_DATE, the file
    BUILD_DATE next to this module (Docker build), otherwise – a source checkout – "dev" with the time of the newest
    source file."""
    import os
    from datetime import datetime, timezone
    from pathlib import Path

    def fmt(value: str) -> str:
        try:
            d = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return value.strip()[:40]
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    env = os.environ.get("MAILROUTER_BUILD_DATE", "").strip()
    if env:
        return fmt(env)
    here = Path(__file__).resolve().parent
    try:
        value = (here / BUILD_FILE).read_text(encoding="utf-8").strip()
        if value:
            return fmt(value)
    except OSError:
        pass
    try:
        newest = max(p.stat().st_mtime for p in here.rglob("*") if p.suffix in (".py", ".html", ".js", ".css"))
        return "dev, files from " + datetime.fromtimestamp(newest, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return "unknown"


def version_line() -> str:
    """"MailRouter 3.11.0 (build 2026-12-09 22:10 UTC, Python 3.12.7)" – logged at every start."""
    import platform
    return f"MailRouter {__version__} (build {build_date()}, Python {platform.python_version()})"
