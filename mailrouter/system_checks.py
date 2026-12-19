"""Daily system checks (3.22): when the client secret of the app registration expires, and whether a newer MailRouter
release is available on GitHub. The worker runs them once a day in their own thread; the result is kept in the state
database (meta "system_checks") and shown on the dashboard / reported to PRTG.

Stored result: {"checked": iso, "secret": {"expires", "name", "matched", "app"} or {"error"[, "forbidden"]},
"update": {"latest", "url", "name"} or {"error"}}. secret_state() / update_state() turn it into what the pages
show. A failed check never raises – it is only shown.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timezone

import requests

log = logging.getLogger(__name__)

REPO = "joerg-hermanns/mailrouter-office365"
RELEASES_URL = f"https://github.com/{REPO}/releases"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_HOURS = 24
META_KEY = "system_checks"
SECRET_WARN_MIN, SECRET_WARN_MAX, SECRET_WARN_DEFAULT = 1, 180, 30


def parse_version(v: str | None) -> tuple[int, ...]:
    """'3.21.0' / 'v3.21.0' -> (3, 21, 0); anything else -> ()."""
    m = re.match(r"^\s*v?(\d+(?:\.\d+)*)", str(v or ""))
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def check_update(http=requests, timeout: int = 5) -> dict:
    """The latest release on GitHub: {"latest": "3.21.0", "url": …} or {"error": …}. Nothing about this installation
    is sent – a plain anonymous GET of the public release list."""
    try:
        resp = http.get(LATEST_API, timeout=timeout,
                        headers={"Accept": "application/vnd.github+json", "User-Agent": "MailRouter"})
        if resp.status_code != 200:
            return {"error": f"GitHub answered HTTP {resp.status_code}"}
        data = resp.json()
        return {"latest": str(data.get("tag_name") or "").lstrip("v"), "url": data.get("html_url") or RELEASES_URL,
                "name": data.get("name") or ""}
    except Exception as exc:  # noqa: BLE001 – a failed check is only shown, never raised
        return {"error": f"GitHub not reachable: {exc}"[:300]}


def check_secret(graph, client_id: str, client_secret: str) -> dict:
    """Expiry of the client secret via Graph (GraphClient.secret_expiry) or {"error": …}; 403 = permission missing,
    then the date can be entered by hand in the monitoring settings."""
    try:
        return graph.secret_expiry(client_id, client_secret)
    except Exception as exc:  # noqa: BLE001
        status = getattr(exc, "status", None)
        if status == 403:
            return {"error": "no permission – grant the application permission Application.Read.All to read the "
                             "expiry date from Entra ID, or enter it in Settings → Monitoring", "forbidden": True}
        return {"error": str(exc)[:300]}


def run(store, graph, config, settings: dict, now: datetime | None = None, http=requests) -> dict:
    """Run the checks and store the result. settings = monitoring settings (update_check on/off)."""
    now = now or datetime.now(timezone.utc)
    result: dict = {"checked": now.isoformat(timespec="seconds")}
    if graph is not None and getattr(config, "client_id", ""):
        result["secret"] = check_secret(graph, config.client_id, config.client_secret or "")
    if settings.get("update_check", True):
        result["update"] = check_update(http)
    store.set_meta(META_KEY, json.dumps(result))
    if "error" in (result.get("update") or {}):
        log.info("Update check: %s", result["update"]["error"])
    if "error" in (result.get("secret") or {}):
        log.info("Client secret expiry not read: %s", result["secret"]["error"])
    return result


def load(store) -> dict:
    """The last stored result ({} if none or unreadable)."""
    try:
        raw = store.get_meta(META_KEY)
        return json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}


def due(store, now: datetime | None = None) -> bool:
    """True if the last check is older than CHECK_HOURS (or there was none)."""
    checked = load(store).get("checked")
    if not checked:
        return True
    try:
        age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(checked)
    except ValueError:
        return True
    return age.total_seconds() >= CHECK_HOURS * 3600


def secret_state(checks: dict, settings: dict, today: date | None = None) -> dict:
    """Expiry of the client secret: read from Entra ID if possible, else the date entered in the settings.
    level: ok / warn (within secret_warn_days) / err (expired) / unknown."""
    today = today or datetime.now().astimezone().date()
    sec = checks.get("secret") or {}
    expires, source = None, None
    if sec.get("expires"):
        try:
            expires, source = datetime.fromisoformat(sec["expires"].replace("Z", "+00:00")).astimezone().date(), "Entra ID"
        except ValueError:
            pass
    if expires is None and settings.get("secret_expires"):
        try:
            expires, source = date.fromisoformat(settings["secret_expires"]), "settings"
        except ValueError:
            pass
    warn = int(settings.get("secret_warn_days") or SECRET_WARN_DEFAULT)
    if expires is None:
        return {"expires": None, "source": None, "days_left": None, "level": "unknown", "warn_days": warn,
                "error": sec.get("error", ""), "name": ""}
    left = (expires - today).days
    return {"expires": expires, "source": source, "days_left": left, "warn_days": warn,
            "level": "err" if left < 0 else "warn" if left <= warn else "ok",
            "name": sec.get("name", "") if source == "Entra ID" else "",
            "matched": sec.get("matched", True), "error": sec.get("error", "") if source != "Entra ID" else ""}


def update_state(checks: dict, current: str, enabled: bool = True) -> dict:
    """Is the latest GitHub release newer than the running version `current`? (numeric comparison, 3.10 > 3.9)"""
    upd = checks.get("update") or {}
    latest = upd.get("latest") or ""
    newer = bool(latest) and parse_version(latest) > parse_version(current)
    return {"enabled": enabled, "current": current, "latest": latest, "newer": newer,
            "url": upd.get("url") or RELEASES_URL, "error": upd.get("error", ""), "checked": checks.get("checked")}
