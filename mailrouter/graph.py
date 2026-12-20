"""Lean Microsoft Graph client for Office 365 mailboxes (app-only / client credentials).

One GraphClient talks to one mailbox (/users/<mailbox>/…). The worker creates one client for the main mailbox and
derives a client per watched mailbox with for_mailbox() – they share the MSAL token cache and the HTTP session.
Used by the processor (reading, moving, deleting mails), the actions (sending, forwarding, replying), the clean-up,
the reminders and the web UI (folder lists, diagnostics).

Conventions:
  - Every request asks for immutable IDs (Prefer: IdType="ImmutableId"): a mail keeps its ID when it is moved,
    so the IDs stored in the state database stay valid. Exception: webLinks (see get_web_link).
  - Bodies are read as plain text (outlook.body-content-type="text") – rules match on text, not HTML.
  - 429 / 5xx answers are retried with Retry-After or exponential back-off; other errors raise GraphError
    with the HTTP status in `.status`.
  - Folder paths ("Inbox/Invoices/2026") are resolved to IDs once and cached per client.
"""
from __future__ import annotations

import copy
import html
import logging
import re
import threading
import time
from typing import Any, Iterator

import msal
import requests

log = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"

# Folders Graph knows by well-known names (independent of the mailbox language; German names accepted too)
WELL_KNOWN = {
    "inbox": "inbox", "posteingang": "inbox",
    "archive": "archive", "archiv": "archive",
    "deleteditems": "deleteditems", "deleted items": "deleteditems", "gelöschte elemente": "deleteditems",
    "sentitems": "sentitems", "sent items": "sentitems", "gesendete elemente": "sentitems",
    "junkemail": "junkemail", "junk email": "junkemail", "junk e-mail": "junkemail", "junk-e-mail": "junkemail",
    "drafts": "drafts", "entwürfe": "drafts",
}


def folder_aliases(names: dict[str, str]) -> dict[str, str]:
    """Alias (lower case) -> the real display name of a well-known folder in one mailbox.

    names: well-known id -> display name, from GraphClient.well_known_names() – e.g. {"inbox": "Posteingang"} in a
    German or {"inbox": "Bandeja de entrada"} in a Spanish mailbox. Every English / German alias of WELL_KNOWN and the
    real name itself point to the real name, so a saved path "Inbox/Invoices" is shown as "Posteingang/Invoices" in
    the folder pickers of that mailbox (both resolve to the same folder)."""
    out = {alias: names[wk] for alias, wk in WELL_KNOWN.items() if names.get(wk)}
    out.update({display.lower(): display for display in names.values() if display})
    return out


def localize_path(path: str, aliases: dict[str, str]) -> str:
    """'Inbox/Invoices' -> 'Posteingang/Invoices' with the aliases of folder_aliases(); other paths unchanged."""
    first, sep, rest = (path or "").strip().strip("/").partition("/")
    real = aliases.get(first.strip().lower())
    return f"{real}{sep}{rest}" if real else (path or "").strip().strip("/")


def same_folder(a: str, b: str) -> bool:
    """Do two folder paths mean the same folder? Case-insensitive; 'Inbox/X' and 'Posteingang/X' are the same."""
    def canon(p: str) -> str:
        first, sep, rest = (p or "").strip().strip("/").lower().partition("/")
        return f"::{WELL_KNOWN.get(first.strip(), first.strip())}{sep}{rest}"
    return canon(a) == canon(b)

MESSAGE_FIELDS = (
    "id,internetMessageId,subject,from,sender,toRecipients,ccRecipients,"
    "receivedDateTime,bodyPreview,body,hasAttachments,webLink,parentFolderId,inferenceClassification,categories,"
    "internetMessageHeaders"
)

# Every mail MailRouter sends, forwards or replies with carries this header – a mail with it in a watched mailbox is
# ignored (no rules), so MailRouter can never answer or forward its own mails in a loop.
LOOP_HEADER = "X-MailRouter"


def loop_header(kind: str) -> list[dict]:
    """The internetMessageHeaders entry for a mail MailRouter sends ("send" / "forward" / "reply" …)."""
    from . import __version__
    return [{"name": LOOP_HEADER, "value": f"{kind}; MailRouter {__version__}"}]


def with_comment(body: dict, comment: str) -> dict:
    """The body of a forward / reply draft with MailRouter's text on top.

    Graph's own "comment" is put into HTML mails as HTML: line breaks disappear and text in <…> is swallowed. So the
    text is inserted here – escaped, with <br> for line breaks – right after <body>; plain-text drafts get it as
    text followed by an empty line."""
    content = body.get("content") or ""
    text = comment.replace("\r\n", "\n").replace("\r", "\n")
    if (body.get("contentType") or "").lower() == "html":
        block = "<div>" + html.escape(text).replace("\n", "<br>\r\n") + "</div>\r\n<br>\r\n"
        m = re.search(r"<body[^>]*>", content, re.IGNORECASE)
        return {"contentType": "HTML", "content": content[:m.end()] + block + content[m.end():] if m
                else block + content}
    return {"contentType": "Text", "content": text.replace("\n", "\r\n") + "\r\n\r\n" + content}


def has_loop_header(msg: dict) -> str | None:
    """The value of the X-MailRouter header if the mail was sent by a MailRouter, otherwise None."""
    for h in msg.get("internetMessageHeaders") or []:
        if str(h.get("name") or "").strip().lower() == LOOP_HEADER.lower():
            return str(h.get("value") or "").strip() or "yes"
    return None


def automatic_mail(msg: dict) -> str | None:
    """Why the mail must not get an automatic reply – an out-of-office note, a bounce, a newsletter or a sender that
    asks for none (RFC 3834) – None for an ordinary mail. Answering those would create mail loops or backscatter."""
    for h in msg.get("internetMessageHeaders") or []:
        name = str(h.get("name") or "").strip().lower()
        value = str(h.get("value") or "").strip().lower()
        if name == "auto-submitted" and value and value != "no":
            return f"Auto-Submitted: {value}"
        if name == "precedence" and value in ("bulk", "junk", "list", "auto_reply"):
            return f"Precedence: {value}"
        if name == "x-auto-response-suppress" and any(v in value for v in ("all", "autoreply", "oof")):
            return f"X-Auto-Response-Suppress: {value}"
        if name in ("list-id", "list-unsubscribe"):
            return "mailing list"
    sender = str(((msg.get("from") or {}).get("emailAddress") or {}).get("address") or "").lower()
    if sender.split("@")[0] in ("mailer-daemon", "postmaster", "noreply", "no-reply", "donotreply", "do-not-reply"):
        return f"sender {sender}"
    return None


# HTTP 429 answers of Graph (throttling) since the start – the worker stores the increase per run (dashboard 3.22).
# Module-wide (all clients, all threads), hence the lock.
_throttle_lock = threading.Lock()
_throttled = 0


def _note_throttle() -> None:
    global _throttled
    with _throttle_lock:
        _throttled += 1


def throttle_count() -> int:
    with _throttle_lock:
        return _throttled



MAX_RETRY_WAIT = 120   # seconds – never sleep longer on one Retry-After


def retry_after(resp, attempt: int) -> int:
    """Seconds to wait before retrying a throttled / failed Graph request: the Retry-After header (seconds or an
    HTTP date), else exponential back-off; always 1..MAX_RETRY_WAIT."""
    default = min(2 ** attempt, 30)
    value = (resp.headers.get("Retry-After") or "").strip()
    if not value:
        return default
    try:
        wait = int(float(value))
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            from datetime import datetime, timezone
            wait = int((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            return default
    return min(max(wait, 1), MAX_RETRY_WAIT)

class GraphError(Exception):
    """A Graph request failed; `status` is the HTTP status (None for network errors / no answer)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class GraphClient:
    """Graph client for one mailbox. Thread use: the token cache and session are shared between clones."""

    def __init__(self, tenant_id: str, client_id: str, client_secret: str,
                 mailbox: str, timeout: int = 30, session: requests.Session | None = None):
        self.mailbox = mailbox
        self.timeout = timeout
        self.session = session or requests.Session()
        self._app = msal.ConfidentialClientApplication(
            client_id,
            authority=f"https://login.microsoftonline.com/{tenant_id}",
            client_credential=client_secret,
        )
        self._folder_cache: dict[str, str] = {}
        self._wk_names: dict[str, str] | None = None

    def secret_expiry(self, client_id: str, client_secret: str) -> dict:
        """When the client secret of this app registration expires: {"expires": iso, "name": description,
        "matched": bool}. Needs the application permission Application.Read.All (raises GraphError 403 otherwise).
        Graph only shows the first characters of a secret ("hint") – the one in use is found by them; without a match
        the secret expiring first is reported."""
        data = self.request("GET", "/applications", params={"$filter": f"appId eq '{client_id}'",
                                                            "$select": "displayName,passwordCredentials"}) or {}
        apps = data.get("value") or []
        creds = [c for a in apps for c in (a.get("passwordCredentials") or []) if c.get("endDateTime")]
        if not creds:
            return {"expires": None, "name": "", "matched": False, "app": apps[0].get("displayName", "") if apps else ""}
        mine = [c for c in creds if c.get("hint") and client_secret.startswith(c["hint"])]
        c = min(mine or creds, key=lambda c: c["endDateTime"])
        return {"expires": c["endDateTime"], "name": c.get("displayName") or "", "matched": bool(mine),
                "app": apps[0].get("displayName", "")}

    def for_mailbox(self, mailbox: str) -> "GraphClient":
        """Client for another mailbox – shares token cache and HTTP session, has its own folder cache."""
        if mailbox.lower() == self.mailbox.lower():
            return self
        clone = copy.copy(self)
        clone.mailbox = mailbox
        clone._folder_cache = {}
        clone._wk_names = None
        return clone

    # ------------------------------------------------------------------ HTTP
    def _token(self) -> str:
        """App-only access token; MSAL caches it and only asks Entra ID again shortly before it expires."""
        result = self._app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
        if "access_token" not in result:
            raise GraphError(f"token request failed: {result.get('error_description') or result}")
        return result["access_token"]

    def request(self, method: str, url: str, *, json: Any = None, params: dict | None = None,
                extra_headers: dict | None = None, max_retries: int = 5) -> dict | None:
        """One Graph call with retries; returns the JSON answer, or None for 204 / an empty answer.
        `url` is a path below /v1.0 or a full URL (e.g. an @odata.nextLink). Raises GraphError."""
        if not url.startswith("http"):
            url = f"{GRAPH}{url}"
        headers = {
            "Authorization": f"Bearer {self._token()}",
            # Immutable IDs: a message keeps its ID even after it has been moved
            "Prefer": 'IdType="ImmutableId", outlook.body-content-type="text"',
        }
        if extra_headers:
            headers.update(extra_headers)
        for attempt in range(max_retries + 1):
            try:
                resp = self.session.request(method, url, json=json, params=params,
                                            headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt == max_retries:
                    raise GraphError(f"{method} {url}: {exc}") from exc
                time.sleep(min(2 ** attempt, 30))
                continue
            if resp.status_code == 429:
                _note_throttle()
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                wait = retry_after(resp, attempt)
                log.warning("Graph %s (%s), retrying in %ss", resp.status_code, url, wait)
                time.sleep(wait)
                continue
            if resp.status_code >= 400:
                try:
                    err = resp.json().get("error", {})
                    msg = f"{err.get('code')}: {err.get('message')}"
                except ValueError:
                    msg = resp.text[:500]
                raise GraphError(f"{method} {url} -> {resp.status_code} {msg}", resp.status_code)
            if resp.status_code == 204 or not resp.content:
                return None
            return resp.json()
        raise GraphError(f"{method} {url}: too many attempts")

    def _paged(self, url: str, params: dict | None = None) -> Iterator[dict]:
        """All items of a list request, following @odata.nextLink page by page (lazily)."""
        data = self.request("GET", url, params=params)
        while data:
            yield from data.get("value", [])
            next_link = data.get("@odata.nextLink")
            data = self.request("GET", next_link) if next_link else None

    @property
    def _user(self) -> str:
        return f"/users/{self.mailbox}"

    # -------------------------------------------------------------- folders
    def resolve_folder(self, path: str, create: bool = False) -> str:
        """Return the folder ID for a path such as 'Inbox/Invoices/2026' (case-insensitive, cached).

        The first part may be a well-known name (English or German, see WELL_KNOWN), otherwise it is a top-level
        folder. create=True creates missing folders on the way; otherwise GraphError "folder … not found"."""
        key = path.strip().strip("/").lower()
        if key in self._folder_cache:
            return self._folder_cache[key]
        parts = [p.strip() for p in path.strip().strip("/").split("/") if p.strip()]
        if not parts:
            raise GraphError("empty folder path")

        first = parts[0]
        well_known = WELL_KNOWN.get(first.lower())
        if well_known:
            folder = self.request("GET", f"{self._user}/mailFolders/{well_known}", params={"$select": "id"})
            parent_id = folder["id"]
        else:
            parent_id = self._find_child(None, first, create)

        for name in parts[1:]:
            parent_id = self._find_child(parent_id, name, create)

        self._folder_cache[key] = parent_id
        return parent_id

    def _find_child(self, parent_id: str | None, name: str, create: bool) -> str:
        """ID of the folder `name` below parent_id (None = top level); created if missing and create=True."""
        base = f"{self._user}/mailFolders" if parent_id is None else f"{self._user}/mailFolders/{parent_id}/childFolders"
        safe = name.replace("'", "''")                      # OData string literal: ' is escaped as ''
        for f in self._paged(base, params={"$filter": f"displayName eq '{safe}'", "$select": "id,displayName"}):
            return f["id"]
        if not create:
            raise GraphError(f"folder '{name}' not found")
        log.info("Creating folder '%s'", name)
        created = self.request("POST", base, json={"displayName": name})
        return created["id"]

    def list_folder_paths(self, max_depth: int = 50) -> list[str]:
        """All folder paths of the mailbox, at any nesting depth (for the folder lists in the web UI).

        max_depth is only a safety net against pathological trees – Outlook itself allows far less nesting.
        As a side effect the folder IDs are cached, so moving into these folders needs no extra lookups."""
        paths: list[str] = []

        def walk(url: str, prefix: str, depth: int) -> None:
            for f in self._paged(url, params={"$select": "id,displayName,childFolderCount", "$top": "100"}):
                path = f"{prefix}/{f['displayName']}" if prefix else f["displayName"]
                paths.append(path)
                self._folder_cache[path.lower()] = f["id"]
                if f.get("childFolderCount") and depth < max_depth:
                    walk(f"{self._user}/mailFolders/{f['id']}/childFolders", path, depth + 1)

        walk(f"{self._user}/mailFolders", "", 1)
        return sorted(paths, key=str.lower)

    def clear_folder_cache(self) -> None:
        """Forget cached folder IDs (after folders were created, renamed or deleted in Outlook)."""
        self._folder_cache.clear()
        self._wk_names = None

    def well_known_names(self) -> dict[str, str]:
        """Real display names of the well-known folders of this mailbox, in its language:
        {"inbox": "Posteingang", "sentitems": "Gesendete Elemente", …}. A folder the mailbox does not have (e.g. no
        archive) is left out. Cached until clear_folder_cache()."""
        if self._wk_names is None:
            names = {}
            for wk in dict.fromkeys(WELL_KNOWN.values()):
                try:
                    f = self.request("GET", f"{self._user}/mailFolders/{wk}", params={"$select": "id,displayName"})
                except GraphError as exc:
                    log.debug("Well-known folder %s not available in %s: %s", wk, self.mailbox, exc)
                    continue
                if f and f.get("displayName"):
                    names[wk] = f["displayName"]
                    self._folder_cache[f["displayName"].lower()] = f["id"]
            self._wk_names = names
        return dict(self._wk_names)

    # ------------------------------------------------------------- messages
    def list_message_ids(self, folder_id: str, since_iso: str | None) -> Iterator[dict]:
        """IDs and received time only (cheap), oldest first."""
        params = {"$select": "id,receivedDateTime", "$orderby": "receivedDateTime asc", "$top": "500"}
        if since_iso:
            params["$filter"] = f"receivedDateTime ge {since_iso}"
        yield from self._paged(f"{self._user}/mailFolders/{folder_id}/messages", params=params)

    def list_recent(self, folder_id: str, top: int = 50) -> list[dict]:
        """Newest messages of a folder with a few fields (diagnostics page)."""
        data = self.request("GET", f"{self._user}/mailFolders/{folder_id}/messages", params={
            "$select": "id,subject,from,sender,receivedDateTime,inferenceClassification,isRead",
            "$orderby": "receivedDateTime desc", "$top": str(min(top, 200))})
        return (data or {}).get("value", [])

    def get_headers(self, message_id: str) -> list[dict]:
        """Internet message headers (From, Sender, Return-Path …). Only present for mails that came in via SMTP."""
        data = self.request("GET", f"{self._user}/messages/{message_id}",
                            params={"$select": "internetMessageHeaders"})
        return (data or {}).get("internetMessageHeaders") or []

    def get_sender_details(self, message_id: str) -> dict:
        """Everything Graph knows about the sender of one mail (for the details view in the web UI)."""
        return self.request("GET", f"{self._user}/messages/{message_id}", params={
            "$select": "id,subject,receivedDateTime,from,sender,replyTo,internetMessageHeaders"}) or {}

    # without IdType="ImmutableId": a webLink that contains an immutable ID cannot be opened by Outlook on the web
    _PLAIN_IDS = {"Prefer": 'outlook.body-content-type="text"'}

    def translate_id(self, immutable_id: str, target: str = "restId") -> str:
        """Immutable ID -> the ID the mail has in its current folder."""
        res = self.request("POST", f"{self._user}/translateExchangeIds", extra_headers=self._PLAIN_IDS,
                           json={"inputIds": [immutable_id], "sourceIdType": "restImmutableEntryId",
                                 "targetIdType": target}) or {}
        items = res.get("value") or []
        if not items or not items[0].get("targetId"):
            raise GraphError("the mail ID could not be translated", 404)
        return items[0]["targetId"]

    def get_web_link(self, message_id: str) -> str:
        """The current Outlook link of a mail, looked up by its immutable ID (also after it was moved).

        Asked for *without* the immutable-ID preference: Outlook on the web cannot open a webLink with an immutable
        ID ("the message might have been moved or deleted"). If Graph does not accept the immutable ID in that
        request, it is translated to the current regular ID first."""
        params = {"$select": "webLink"}
        try:
            data = self.request("GET", f"{self._user}/messages/{message_id}", params=params,
                                extra_headers=self._PLAIN_IDS) or {}
        except GraphError as exc:
            if exc.status not in (400, 404):
                raise
            rest_id = self.translate_id(message_id)
            data = self.request("GET", f"{self._user}/messages/{rest_id}", params=params,
                                extra_headers=self._PLAIN_IDS) or {}
        return data.get("webLink") or ""

    def get_web_link_immutable(self, message_id: str) -> str:
        """The webLink as Graph returns it with immutable IDs (only for the link test page)."""
        data = self.request("GET", f"{self._user}/messages/{message_id}", params={"$select": "webLink"}) or {}
        return data.get("webLink") or ""

    def get_message(self, message_id: str) -> dict:
        """One mail with all fields the rules need (MESSAGE_FIELDS), body as plain text."""
        return self.request("GET", f"{self._user}/messages/{message_id}", params={"$select": MESSAGE_FIELDS})

    def get_mime(self, message_id: str, max_retries: int = 3) -> bytes:
        """The complete mail as MIME (.eml, with attachments).

        Not via request(): the answer is raw bytes, not JSON. Same retry rules as request()."""
        url = f"{GRAPH}{self._user}/messages/{message_id}/$value"
        for attempt in range(max_retries + 1):
            try:
                resp = self.session.get(url, headers={"Authorization": f"Bearer {self._token()}"},
                                        timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt == max_retries:
                    raise GraphError(f"GET {url}: {exc}") from exc
                time.sleep(min(2 ** attempt, 30))
                continue
            if resp.status_code == 429:
                _note_throttle()
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                time.sleep(retry_after(resp, attempt))
                continue
            if resp.status_code >= 400:
                raise GraphError(f"GET {url} -> {resp.status_code} {resp.text[:300]}", resp.status_code)
            return resp.content
        raise GraphError(f"GET {url}: too many attempts")

    def move_message(self, message_id: str, destination_folder_id: str) -> dict:
        """Move a mail; destination is a folder ID or a well-known name. Returns the moved message (same
        immutable ID)."""
        return self.request("POST", f"{self._user}/messages/{message_id}/move",
                            json={"destinationId": destination_folder_id})

    def mark_read(self, message_id: str, read: bool = True) -> None:
        """Set the read flag of a mail."""
        self.update_message(message_id, {"isRead": read})

    def update_message(self, message_id: str, changes: dict) -> None:
        """PATCH a message: isRead, categories, flag, importance …"""
        self.request("PATCH", f"{self._user}/messages/{message_id}", json=changes)

    def list_attachment_names(self, message_id: str) -> list[str]:
        """File names of the real (non-inline) attachments – e.g. for rules with *.pdf."""
        return [a.get("name") or "" for a in self._paged(f"{self._user}/messages/{message_id}/attachments",
                                                          params={"$select": "name,isInline"})
                if not a.get("isInline")]

    def send_mail(self, to: list[str], subject: str, body: str, *, cc: list[str] | None = None,
                  html: bool = False, sender: str | None = None, attachments: list[dict] | None = None,
                  importance: str = "") -> None:
        """Send a new mail with the X-MailRouter loop header, saved to "Sent Items".

        `sender` sends from another mailbox (the app needs Mail.Send for it); default: this client's mailbox.
        `attachments` are Graph fileAttachment dicts (e.g. an inline logo referenced by cid:)."""
        message = {
            "subject": subject,
            "body": {"contentType": "HTML" if html else "Text", "content": body},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
        }
        if attachments:                                   # e.g. the inline logo (fileAttachment, isInline)
            message["attachments"] = attachments
        if cc:
            message["ccRecipients"] = [{"emailAddress": {"address": a}} for a in cc]
        message["internetMessageHeaders"] = loop_header("send")
        if importance:
            message["importance"] = importance
        user = f"/users/{sender}" if sender else self._user
        self.request("POST", f"{user}/sendMail", json={"message": message, "saveToSentItems": True})

    def forward_message(self, message_id: str, to: list[str], comment: str = "", importance: str = "") -> None:
        """Forward the mail (attachments included) with `comment` on top – see _send_with_loop_header."""
        self._send_with_loop_header(message_id, "forward", {
            "comment": comment,
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
        }, importance)

    def reply_message(self, message_id: str, comment: str, reply_all: bool = False, importance: str = "") -> None:
        """Reply (or reply all) with `comment` as the text – see _send_with_loop_header."""
        self._send_with_loop_header(message_id, "replyAll" if reply_all else "reply", {"comment": comment},
                                    importance)

    # set on the class (not the instance) once Graph refused the header: applies to all clients until a restart
    _loop_header_refused = False
    # Prefer header for drafts: the real body format (HTML or text), not the text version MailRouter reads mails in
    _NATIVE_BODY = {"Prefer": 'IdType="ImmutableId"'}

    def _send_with_loop_header(self, message_id: str, action: str, body: dict, importance: str = "") -> None:
        """forward / reply / replyAll with the X-MailRouter header. Graph only takes custom headers when a message
        is created, so a draft is created with the header (createForward / createReply / createReplyAll) and then
        sent. Should Graph refuse that (400), the direct action without the header is used from then on – sending
        must not fail because of the loop protection. `importance` (low / normal / high) is set on the new mail."""
        base = f"{self._user}/messages/{message_id}"
        extra = {"importance": importance} if importance else {}
        if not GraphClient._loop_header_refused:
            create = "create" + action[0].upper() + action[1:]
            comment = body.get("comment") or ""
            create_body = {k: v for k, v in body.items() if k != "comment"}
            try:
                draft = self.request("POST", f"{base}/{create}", extra_headers=self._NATIVE_BODY,
                                     json={**create_body,
                                           "message": {"internetMessageHeaders": loop_header(action),
                                                       **extra}}) or {}
            except GraphError as exc:
                if exc.status != 400:
                    raise
                GraphClient._loop_header_refused = True
                log.warning("Graph refused the %s header for %s (%s) – forwards/replies are sent without it from "
                            "now on, the loop protection does not cover them", LOOP_HEADER, action, exc)
            else:
                draft_id = draft.get("id")
                if not draft_id:
                    raise GraphError(f"{create}: Graph returned no draft id")
                try:
                    if comment:                  # our own text on top, in the format of the draft (see with_comment)
                        current = draft.get("body") or (self.request(
                            "GET", f"{self._user}/messages/{draft_id}", params={"$select": "body"},
                            extra_headers=self._NATIVE_BODY) or {}).get("body") or {}
                        self.request("PATCH", f"{self._user}/messages/{draft_id}",
                                     json={"body": with_comment(current, comment)})
                    self.request("POST", f"{self._user}/messages/{draft_id}/send")
                except GraphError:
                    try:                                     # do not leave a half-done draft behind
                        self.request("DELETE", f"{self._user}/messages/{draft_id}")
                    except GraphError:
                        pass
                    raise
                return
        self.request("POST", f"{base}/{action}", json={**body, **({"message": extra} if extra else {})})

    def delete_message(self, message_id: str) -> None:
        """Move to 'Deleted Items' – recoverable in Outlook."""
        self.move_message(message_id, "deleteditems")

    def permanent_delete_message(self, message_id: str) -> None:
        """Delete permanently (goes to the Purges folder, no longer visible in Outlook)."""
        self.request("POST", f"{self._user}/messages/{message_id}/permanentDelete")

    # ------------------------------------------------------------ clean-up
    def list_subfolder_ids(self, folder_id: str, max_depth: int = 50) -> list[str]:
        """IDs of all folders below folder_id (any depth)."""
        ids: list[str] = []

        def walk(fid: str, depth: int) -> None:
            for f in self._paged(f"{self._user}/mailFolders/{fid}/childFolders",
                                 params={"$select": "id,childFolderCount", "$top": "100"}):
                ids.append(f["id"])
                if f.get("childFolderCount") and depth < max_depth:
                    walk(f["id"], depth + 1)

        walk(folder_id, 1)
        return ids

    def list_subfolders(self, folder_id: str, max_depth: int = 50) -> list[tuple[str, str]]:
        """All folders below folder_id (any depth) as (id, path relative to folder_id), parents before children –
        e.g. [("…", "Tickets"), ("…", "Tickets/Closed")]. Used by the deduplicator (option subfolders)."""
        out: list[tuple[str, str]] = []

        def walk(fid: str, prefix: str, depth: int) -> None:
            for f in self._paged(f"{self._user}/mailFolders/{fid}/childFolders",
                                 params={"$select": "id,displayName,childFolderCount", "$top": "100"}):
                path = f"{prefix}/{f['displayName']}" if prefix else f["displayName"]
                out.append((f["id"], path))
                if f.get("childFolderCount") and depth < max_depth:
                    walk(f["id"], path, depth + 1)

        walk(folder_id, "", 1)
        return out

    def list_messages_before(self, folder_id: str, before_iso: str) -> Iterator[dict]:
        """Mails of one folder received before the given time, oldest first."""
        params = {"$select": "id,receivedDateTime", "$filter": f"receivedDateTime lt {before_iso}",
                  "$orderby": "receivedDateTime asc", "$top": "500"}
        yield from self._paged(f"{self._user}/mailFolders/{folder_id}/messages", params=params)

    def list_messages_since(self, folder_id: str, since_iso: str) -> Iterator[dict]:
        """Mails of one folder received since the given time, newest first, with sender, subject and the text as
        plain text (for the deduplicator, dedup.py; request() always asks for text bodies and immutable ids)."""
        params = {"$select": "id,from,subject,body,receivedDateTime", "$filter": f"receivedDateTime ge {since_iso}",
                  "$orderby": "receivedDateTime desc", "$top": "100"}
        yield from self._paged(f"{self._user}/mailFolders/{folder_id}/messages", params=params)

    def move_messages(self, ids: list[str], destination_folder_id: str) -> tuple[int, list[str]]:
        """Move many mails with JSON batching (20 per request). Returns (moved, error messages); a mail that is
        already gone (404) counts as failed – it was not moved."""
        return self._batch(ids, lambda mid: {"method": "POST", "url": f"{self._user}/messages/{mid}/move",
                                             "body": {"destinationId": destination_folder_id},
                                             "headers": {"Content-Type": "application/json"}},
                           gone_ok=False)

    def delete_messages(self, ids: list[str], permanent: bool = False) -> tuple[int, list[str]]:
        """Delete many mails with JSON batching (20 per request). Returns (deleted, error messages).

        trash: DELETE -> Deleted Items (from Deleted Items itself: Recoverable Items, restorable in Outlook)
        permanent: permanentDelete -> Purges, not restorable by the user. A mail that is already gone counts as deleted."""
        return self._batch(ids, lambda mid: {"method": "POST" if permanent else "DELETE",
                                             "url": f"{self._user}/messages/{mid}" + ("/permanentDelete" if permanent else "")},
                           gone_ok=True)

    def _batch(self, ids: list[str], make, gone_ok: bool) -> tuple[int, list[str]]:
        """Send one request per mail id via JSON batching, 20 per batch, retrying throttled / failed ones (up to 5
        times, Retry-After honoured). make(id) -> {"method", "url", optional "body" / "headers"}.
        Returns (succeeded, error messages); gone_ok: a 404 (mail already gone) counts as success."""
        deleted, errors = 0, []
        for start in range(0, len(ids), 20):
            chunk = ids[start:start + 20]
            todo = {str(i): mid for i, mid in enumerate(chunk)}
            for attempt in range(5):
                reqs = []
                for k, mid in todo.items():
                    r = make(mid)
                    reqs.append({"id": k, **r, "headers": {"Prefer": 'IdType="ImmutableId"', **r.get("headers", {})}})
                data = self.request("POST", "/$batch", json={"requests": reqs}) or {}
                retry, wait = {}, 0
                for r in data.get("responses", []):
                    status, rid = int(r.get("status", 0)), str(r.get("id"))
                    if rid not in todo:
                        continue
                    if status < 300 or (gone_ok and status == 404):
                        deleted += 1
                    elif status in (429, 500, 502, 503, 504) and attempt < 4:
                        if status == 429:
                            _note_throttle()
                        retry[rid] = todo[rid]
                        hdr = {k.lower(): v for k, v in (r.get("headers") or {}).items()}
                        try:
                            wait = max(wait, int(hdr.get("retry-after", 2 ** attempt)))
                        except ValueError:
                            wait = max(wait, 2 ** attempt)
                    else:
                        err = ((r.get("body") or {}).get("error") or {})
                        errors.append(f"{status} {err.get('code', '')}: {err.get('message', '')}".strip())
                answered = {str(r.get("id")) for r in data.get("responses", [])}
                for rid in set(todo) - answered:          # should not happen – count as failed, not retried
                    errors.append("no answer from Graph for one mail")
                if not retry:
                    break
                todo = retry
                time.sleep(min(wait, 60))
        return deleted, errors

    def set_categories(self, message_id: str, categories: list[str]) -> None:
        """Replace the Outlook categories of a mail."""
        self.request("PATCH", f"{self._user}/messages/{message_id}", json={"categories": categories})
