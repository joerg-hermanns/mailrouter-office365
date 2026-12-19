"""Load and validate the configuration (config.yaml + environment variables + settings.json from the web UI).

Three sources, applied in this order:
  1. config.yaml – written by the administrator (mounted read-only into the container is fine). Holds the Graph
     app registration, mailboxes, folders, executors … ; see config.example.yaml.
  2. Environment variables (.env, passed in by docker-compose "env_file") – config.yaml may contain ${VAR}, which
     is replaced by the variable's value when the file is read; a missing variable is a ConfigError. This keeps
     secrets (client secret, executor secrets) out of config.yaml. Login data of the web UI (built-in admin, session
     key, SSO, base URL …) is read from the environment directly where it is needed (web package, sso.py,
     notify.py), not here.
  3. settings.json – next to config.yaml, written by the web UI (Settings page). Its top-level keys replace those of
     config.yaml; "folders", "logging" and "executors" are merged key by key. Values from settings.json are taken
     literally – ${VAR} is *not* expanded there. Other modules keep their own keys in it too (e.g. "messagerouter",
     "monitoring"), read with Config.read_overrides().

Config.load() builds a new Config object; the worker calls it again after changes in the web UI (reload_config).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import branding, numbering

_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_env(value: Any) -> Any:
    """Recursively replace ${VAR} in strings with environment variables."""
    if isinstance(value, str):
        def repl(m: re.Match) -> str:
            name = m.group(1)
            if name not in os.environ:
                raise ConfigError(f"environment variable {name} is not set")
            return os.environ[name]
        return _ENV_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


class ConfigError(Exception):
    """config.yaml / settings.json is missing, unreadable or contains an invalid value."""


@dataclass
class MailboxConfig:
    """A mailbox to process. Empty folders = global defaults from 'folders'."""
    address: str
    source: str | None = None
    error: str | None = None
    unmatched: str | None = None
    active: bool = True
    no: int = 0             # group number: mailboxes – and so their rules, reminders and clean-up – go in this order
    num_start: int = 10     # numbering of rules and clean-up folders of this mailbox: first number …
    num_step: int = 10      # … and step (new entries, "Renumber")

    def to_dict(self) -> dict:
        return {"number": self.no, "address": self.address, "source": self.source, "error": self.error,
                "unmatched": self.unmatched, "active": self.active,
                "number_start": self.num_start, "number_step": self.num_step}


@dataclass
class ExecutorTarget:
    """A MailRouter Executor instance (Windows / Linux service that runs commands), see actions/executor.py."""
    name: str
    url: str                 # https://host[:port]
    client_id: str
    secret: str
    fingerprint: str         # SHA-256 of its TLS certificate, hex without colons, lower case ("" = CA check)
    timeout: int = 120
    active: bool = True       # off: rules do not call it (only a note in the log)


EXECUTOR_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
EXECUTOR_TIMEOUT_MIN, EXECUTOR_TIMEOUT_MAX = 5, 3600


def parse_executor(name: str, e: Any) -> ExecutorTarget:
    """One entry of executors: (config.yaml or the web UI) -> ExecutorTarget; ConfigError if invalid."""
    name = str(name).strip()
    if not isinstance(e, dict):
        raise ConfigError(f"executors.{name}: must be a mapping (url, client_id, secret, fingerprint)")
    url = str(e.get("url") or "").strip().rstrip("/")
    if not url.lower().startswith("https://") or len(url) <= len("https://"):
        raise ConfigError(f"executors.{name}: url must start with https://")
    client_id = str(e.get("client_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", client_id):
        raise ConfigError(f"executors.{name}: client_id missing or invalid")
    secret = str(e.get("secret") or "")
    if len(secret) < 32:
        raise ConfigError(f"executors.{name}: secret missing or shorter than 32 characters")
    fp = normalize_fingerprint(e.get("fingerprint"))
    if fp and not re.fullmatch(r"[0-9a-f]{64}", fp):
        raise ConfigError(f"executors.{name}: fingerprint must be the SHA-256 of the certificate (64 hex digits)")
    try:
        timeout = int(e.get("timeout", 120))
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"executors.{name}: timeout must be a number of seconds") from exc
    active = e.get("active", True)
    if not isinstance(active, bool):
        active = str(active).strip().lower() not in ("0", "false", "no", "off", "nein", "")
    return ExecutorTarget(name, url, client_id, secret, fp,
                          max(EXECUTOR_TIMEOUT_MIN, min(timeout, EXECUTOR_TIMEOUT_MAX)), active)


def normalize_fingerprint(value: Any) -> str:
    """'12:73:…' / '12 73 …' / '1273…' -> '1273…' (lower case, no separators)."""
    return re.sub(r"[\s:]", "", str(value or "")).lower()


def format_fingerprint(fp: str) -> str:
    """'1273…' -> '12:73:…' (upper case, as the executor shows it)."""
    fp = normalize_fingerprint(fp).upper()
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))


def _parse_executors(raw: Any) -> dict[str, ExecutorTarget]:
    """executors:
         server1: {url: https://server1.example.com, client_id: mr-prod, secret: ${EXEC1_SECRET},
                   fingerprint: "AB:CD:…", timeout: 120}
    Entries from config.yaml and from the web UI (settings.json) are merged by name; the web UI wins.
    """
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("executors: must be a mapping name -> settings")
    return {str(name).strip(): parse_executor(name, e) for name, e in raw.items()}


def yaml_executor_names(config_path: str | Path) -> set[str]:
    """Names of the executors defined in config.yaml itself (read-only in the web UI)."""
    try:
        raw = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    ex = raw.get("executors") if isinstance(raw, dict) else None
    return {str(k).strip() for k in ex} if isinstance(ex, dict) else set()


@dataclass
class Config:
    """The effective configuration (config.yaml + .env + settings.json), see the module docstring.

    Relative paths in config.yaml (rules_file, state_db, log file) are resolved against the folder of config.yaml.
    """
    tenant_id: str
    client_id: str
    client_secret: str
    mailbox: str            # first mailbox (compatibility / display)
    rules_file: Path
    source_folder: str = "inbox"
    error_folder: str = "Inbox/MailRouter-Errors"
    unmatched_folder: str | None = None
    create_missing_folders: bool = True
    poll_interval_seconds: int = 300
    max_messages_per_run: int = 200
    process_since: str | None = None
    reprocess_inbox_on_start: bool = False   # removed in 2.6 (button instead) – only read to warn about it
    catch_up: str = "all"                    # after a downtime: all / days / none
    catch_up_days: int = 7                   # with catch_up = days: how far back
    retention_days: int = 365                # keep the processing history this long
    folder_list_depth: int = 10              # how many folder levels the web UI lists (moving works at any depth)
    state_db: Path = Path("mailrouter_state.sqlite")
    log_file: Path | None = Path("mailrouter.log")
    log_level: str = "INFO"
    send_as: str | None = None
    teams_webhooks: dict[str, str] = field(default_factory=dict)
    webhooks: dict[str, str] = field(default_factory=dict)
    executors: dict[str, ExecutorTarget] = field(default_factory=dict)
    error_notification_webhook: str | None = None
    http_timeout_seconds: int = 30
    # e-mail notifications (settings page): sender mailbox, login mails, error mails
    notify_sender: str | None = None
    login_notify_enabled: bool = False
    login_notify_to: list[str] = field(default_factory=list)
    error_notify_enabled: bool = False
    error_notify_to: list[str] = field(default_factory=list)
    # daily status mail
    status_notify_enabled: bool = False
    status_notify_to: list[str] = field(default_factory=list)
    status_notify_time: str = "07:00"
    app_name: str = branding.DEFAULT_NAME     # shown in the web UI and mails, placeholder {appinstance}

    settings_file: Path | None = None          # settings.json – modules read their own keys from it at run time
    mailboxes: list[MailboxConfig] = field(default_factory=list)

    def __post_init__(self):
        if not self.mailboxes and self.mailbox:
            self.mailboxes = [MailboxConfig(self.mailbox)]

    @property
    def active_mailboxes(self) -> list[MailboxConfig]:
        """Mailboxes that are processed (inactive ones are kept in the configuration only)."""
        return [m for m in self.mailboxes if m.active]

    def mailbox_config(self, address: str | None) -> MailboxConfig:
        """The configuration of a mailbox; an unknown address gets a default entry (global folders)."""
        for m in self.mailboxes:
            if address and m.address.lower() == address.lower():
                return m
        return MailboxConfig(address or self.mailbox)

    # folders per mailbox (mailbox value, otherwise global default)
    def source_for(self, mbx: MailboxConfig) -> str:
        return mbx.source or self.source_folder

    def error_for(self, mbx: MailboxConfig) -> str:
        return mbx.error or self.error_folder

    def unmatched_for(self, mbx: MailboxConfig) -> str | None:
        return mbx.unmatched or self.unmatched_folder

    @staticmethod
    def settings_path(config_path: str | Path) -> Path:
        """settings.json lives next to config.yaml (data folder)."""
        return Path(config_path).parent / "settings.json"

    @staticmethod
    def read_overrides(config_path: str | Path) -> dict:
        """settings.json as a dict ({} if it does not exist); ConfigError if it is not valid JSON."""
        p = Config.settings_path(config_path)
        if not p.exists():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8") or "{}")
        except ValueError as exc:
            raise ConfigError(f"{p.name} is not valid JSON: {exc}") from exc

    @staticmethod
    def write_overrides(config_path: str | Path, overrides: dict) -> None:
        """Replace settings.json atomically (temp file + os.replace) – a crash never leaves half a file. The caller
        passes the *complete* dict (read_overrides, change, write) – keys not passed are lost."""
        p = Config.settings_path(config_path)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)                         # webhook keys, executor secrets, monitoring token
        except OSError:
            pass
        os.replace(tmp, p)

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        """Read config.yaml; settings from the web UI (settings.json) override it."""
        path = Path(path)
        if not path.exists():
            raise ConfigError(f"configuration file not found: {path}")
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        raw = _expand_env(raw)                       # ${VAR} only in config.yaml, before the web UI values are merged
        overrides = cls.read_overrides(path)
        for key, value in overrides.items():
            if key in ("folders", "logging", "executors") and isinstance(value, dict) \
                    and isinstance(raw.get(key), dict):
                raw[key] = {**raw[key], **value}
            else:
                raw[key] = value
        base = path.parent

        graph = raw.get("graph", {})
        missing = [k for k in ("tenant_id", "client_id", "client_secret") if not graph.get(k)]
        if missing:
            raise ConfigError(f"graph: missing values: {', '.join(missing)}")
        mailboxes = _parse_mailboxes(raw)
        if not mailboxes:
            raise ConfigError("no mailbox configured (mailboxes: or mailbox:)")

        def rel(p: str | None) -> Path | None:
            if p is None:
                return None
            pp = Path(p)
            return pp if pp.is_absolute() else base / pp

        folders = raw.get("folders", {})
        logging_cfg = raw.get("logging", {})
        notes = raw.get("notifications") or {}
        app_name = branding.set_app_name(raw.get("app_name"))
        from . import reminders                 # no import at module level: reminders is loaded later and is not needed here
        reminders.set_wording(raw.get("reminder_wording"))
        reminders.set_default_instructions(raw.get("reminder_default_instructions"))
        branding.set_data_dir(path.parent)        # module-wide state: app name, wording and logo folder
        return cls(
            app_name=app_name,
            notify_sender=(str(notes.get("sender") or "").strip() or None),
            login_notify_enabled=bool(notes.get("login_enabled", False)),
            login_notify_to=parse_addresses(notes.get("login_to")),
            error_notify_enabled=bool(notes.get("error_enabled", False)),
            error_notify_to=parse_addresses(notes.get("error_to")),
            status_notify_enabled=bool(notes.get("status_enabled", False)),
            status_notify_to=parse_addresses(notes.get("status_to")),
            status_notify_time=_hhmm(notes.get("status_time")),
            tenant_id=graph["tenant_id"],
            client_id=graph["client_id"],
            client_secret=graph["client_secret"],
            mailbox=mailboxes[0].address,
            mailboxes=mailboxes,
            rules_file=rel(raw.get("rules_file") or "rules.json"),
            source_folder=folders.get("source", "inbox"),
            error_folder=folders.get("error", "Inbox/MailRouter-Errors"),
            unmatched_folder=folders.get("unmatched"),
            create_missing_folders=bool(folders.get("create_missing", True)),
            poll_interval_seconds=int(raw.get("poll_interval_seconds", 300)),
            max_messages_per_run=int(raw.get("max_messages_per_run", 200)),
            process_since=_iso(raw.get("process_since")),
            reprocess_inbox_on_start=bool(raw.get("reprocess_inbox_on_start", False)),
            catch_up=_catch_up(raw.get("catch_up", "all")),
            catch_up_days=_catch_up_days(raw.get("catch_up_days", 7)),
            retention_days=_retention(raw.get("retention_days", 365)),
            folder_list_depth=_folder_depth(raw.get("folder_list_depth", 10)),
            state_db=rel(raw.get("state_db", "mailrouter_state.sqlite")),
            log_file=rel(logging_cfg.get("file", "mailrouter.log")),
            log_level=str(logging_cfg.get("level", "INFO")).upper(),
            send_as=raw.get("send_as"),
            teams_webhooks=dict(raw.get("teams_webhooks") or {}),
            webhooks=dict(raw.get("webhooks") or {}),
            executors=_parse_executors(raw.get("executors")),
            error_notification_webhook=raw.get("error_notification_webhook"),
            http_timeout_seconds=int(raw.get("http_timeout_seconds", 30)),
            settings_file=cls.settings_path(path),
        )


RETENTION_MIN, RETENTION_MAX = 7, 3650


def _retention(value: Any) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"retention_days must be a number of days, not {value!r}") from exc
    if not RETENTION_MIN <= days <= RETENTION_MAX:
        raise ConfigError(f"retention_days must be between {RETENTION_MIN} and {RETENTION_MAX}")
    return days


CATCH_UP_MODES = ("all", "days", "none")
CATCH_UP_DAYS_MIN, CATCH_UP_DAYS_MAX = 1, 3650


def _catch_up(value: Any) -> str:
    """What happens with mails that came in while MailRouter was down: all / only the last catch_up_days / none."""
    mode = str(value or "all").strip().lower()
    if mode not in CATCH_UP_MODES:
        raise ConfigError(f"catch_up must be one of {', '.join(CATCH_UP_MODES)}")
    return mode


def _catch_up_days(value: Any) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"catch_up_days must be a number of days, not {value!r}") from exc
    if not CATCH_UP_DAYS_MIN <= days <= CATCH_UP_DAYS_MAX:
        raise ConfigError(f"catch_up_days must be between {CATCH_UP_DAYS_MIN} and {CATCH_UP_DAYS_MAX}")
    return days


FOLDER_DEPTH_MIN, FOLDER_DEPTH_MAX = 1, 50


def _folder_depth(value: Any) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"folder_list_depth must be a number, not {value!r}") from exc
    if not FOLDER_DEPTH_MIN <= depth <= FOLDER_DEPTH_MAX:
        raise ConfigError(f"folder_list_depth must be between {FOLDER_DEPTH_MIN} and {FOLDER_DEPTH_MAX}")
    return depth


def _iso(value: Any) -> str | None:
    """YAML turns 2026-11-01T00:00:00Z into a datetime – Graph filters need an ISO string."""
    if value in (None, ""):
        return None
    if hasattr(value, "strftime"):
        from datetime import datetime, timezone
        if isinstance(value, datetime):
            value = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
            return value.strftime("%Y-%m-%dT%H:%M:%SZ")
        return value.strftime("%Y-%m-%dT00:00:00Z")   # plain date
    return str(value)


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _hhmm(value: Any, default: str = "07:00") -> str:
    """'7:5' is invalid, '7:05' -> '07:05'; anything unreadable -> default (no error: a UI setting)."""
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)", str(value or "").strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else default


def parse_addresses(value: Any) -> list[str]:
    """'a@x.de; b@x.de' or a list -> ['a@x.de', 'b@x.de'] (duplicates removed, order kept)."""
    items = value if isinstance(value, list) else re.split(r"[,;\s]+", str(value or ""))
    out: list[str] = []
    for a in items:
        a = str(a).strip()
        if a and a.lower() not in {x.lower() for x in out}:
            out.append(a)
    return out


def _parse_mailboxes(raw: dict) -> list[MailboxConfig]:
    """'mailboxes:' (list of addresses or objects) or – as in earlier versions – a single 'mailbox:'."""
    items = raw.get("mailboxes")
    if not items and raw.get("mailbox"):
        items = [raw["mailbox"]]
    result: list[MailboxConfig] = []
    seen = set()
    for pos, item in enumerate(items or [], 1):
        if isinstance(item, str):
            item = {"address": item}
        if not isinstance(item, dict) or not str(item.get("address") or "").strip():
            raise ConfigError(f"invalid mailbox entry: {item!r}")
        addr = str(item["address"]).strip()
        if not _EMAIL.match(addr):
            raise ConfigError(f"invalid mailbox address: {addr}")
        if addr.lower() in seen:
            raise ConfigError(f"mailbox listed twice: {addr}")
        seen.add(addr.lower())
        result.append(MailboxConfig(
            address=addr,
            source=(item.get("source") or None),
            error=(item.get("error") or None),
            unmatched=(item.get("unmatched") or None),
            active=bool(item.get("active", True)),
            no=_mailbox_no(item.get("number"), pos),        # key "number" – YAML reads "no" as false
            num_start=numbering.clamp_start(item.get("number_start")),
            num_step=numbering.clamp_step(item.get("number_step")),
        ))
    # group order: by number, equal numbers keep the order of the list
    return sorted(result, key=lambda m: m.no)


def _mailbox_no(value, default: int) -> int:
    """Group number of a mailbox (1 … 9999); missing or invalid = its position in the list."""
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return default
    return n if 1 <= n <= 9999 else default
