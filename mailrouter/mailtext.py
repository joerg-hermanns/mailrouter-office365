"""Subject and text of a mail file (.eml) – as close as possible to what MailRouter gets from Graph (the text version
of the body), so a search regex can be tried on an original mail in the rule form.

Only used by the web UI (rule form: a mail file dropped onto the search regex test, see mail_file_text). Supports
.eml (MIME), Outlook .msg (OLE compound file, via olefile) and plain text. The file is only read, never stored.
The HTML-to-text conversion is an approximation of Graph's text body – line breaks may differ slightly."""
from __future__ import annotations

import html
import re
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser

_BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "pre", "hr"}
_SKIP = {"script", "style", "head", "title"}


class _Text(HTMLParser):
    """Collects the text of an HTML body: block tags -> line break, table cells -> tab, script/style/head skipped."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append("\t")

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK and tag != "br":
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(re.sub(r"[ \t\r\n]+", " ", data))


def html_to_text(content: str) -> str:
    """Rough text version of an HTML body: block elements become line breaks, tags and scripts disappear."""
    p = _Text()
    try:
        p.feed(content)
        p.close()
    except Exception:  # noqa: BLE001 – broken HTML: fall back to stripping tags
        return html.unescape(re.sub(r"<[^>]+>", " ", content))
    lines = [ln.strip(" \t") for ln in "".join(p.parts).replace("\xa0", " ").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def eml_subject_and_text(data: bytes) -> dict:
    """{"subject", "text", "source": "text/plain" | "text/html" | "none", "sender"} of a mail file. Lenient: a file
    cut off after the text part (large attachments left out by the browser) still works."""
    msg = BytesParser(policy=policy.default).parsebytes(data)
    subject = str(msg.get("subject") or "").strip()
    sender = str(msg.get("from") or "").strip()
    source, text = "none", ""
    for kind in ("plain", "html"):
        try:
            part = msg.get_body(preferencelist=(kind,))
        except Exception:  # noqa: BLE001
            part = None
        if part is None:
            continue
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001 – unknown charset, cut-off part …
            payload = part.get_payload(decode=True) or b""
            content = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if not isinstance(content, str):
            continue
        text = content if kind == "plain" else html_to_text(content)
        source = f"text/{kind}"
        break
    return {"subject": subject, "text": text.replace("\r\n", "\n").strip(), "source": source, "sender": sender}


def _msg_prop(ole, prop: str) -> str:
    """A string property of an Outlook .msg (unicode 001F, else 8-bit 001E).

    prop is the MAPI property tag in hex: 0037 subject, 0C1A sender name, 0C1F sender address, 5D01 sender SMTP
    address, 1000 plain-text body; 1013 (binary 0102) is the HTML body, read in msg_subject_and_text."""
    for suffix, enc in (("001F", "utf-16-le"), ("001E", "cp1252")):
        name = f"__substg1.0_{prop}{suffix}"
        if ole.exists(name):
            return ole.openstream(name).read().decode(enc, errors="replace").rstrip("\x00")
    return ""


def msg_subject_and_text(data: bytes) -> dict:
    """Subject and text of an Outlook .msg file (plain-text body, else the HTML body as text)."""
    import io
    import olefile
    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        subject = _msg_prop(ole, "0037")
        name, address = _msg_prop(ole, "0C1A"), _msg_prop(ole, "0C1F") or _msg_prop(ole, "5D01")
        text, source = _msg_prop(ole, "1000"), "text/plain"
        if not text.strip() and ole.exists("__substg1.0_10130102"):
            raw = ole.openstream("__substg1.0_10130102").read()
            # the HTML body is stored as bytes – charset from its <meta> tag (else UTF-8), cp1252 as last resort
            m = re.search(rb'charset=["\']?([\w-]+)', raw[:4000], re.IGNORECASE)
            try:
                content = raw.decode(m.group(1).decode() if m else "utf-8")
            except (LookupError, UnicodeDecodeError):
                content = raw.decode("cp1252", errors="replace")
            text, source = html_to_text(content), "text/html"
        if not text.strip():
            source = "none"
    sender = f"{name} <{address}>" if name and address and name != address else (address or name)
    return {"subject": subject.strip(), "text": text.replace("\r\n", "\n").strip(), "source": source,
            "sender": sender}


# content sniffing for files without .eml extension: a header line "Name: value" and well-known mail header names
_HEADER_LINE = re.compile(rb"^[A-Za-z][A-Za-z0-9-]*:[ \t]", re.MULTILINE)
_MAIL_HEADERS = (b"from:", b"subject:", b"date:", b"message-id:", b"mime-version:", b"received:", b"to:",
                 b"return-path:", b"content-type:")


def looks_like_mime(data: bytes) -> bool:
    """A mail file starts with header lines (From:, Subject:, Received: …) before the first empty line."""
    head = data[:20000].replace(b"\r\n", b"\n").split(b"\n\n", 1)[0]
    lines = [ln for ln in head.split(b"\n") if ln and not ln[:1].isspace()]
    known = sum(1 for ln in lines if ln.lower().startswith(_MAIL_HEADERS))
    return bool(lines) and known >= 2 and all(_HEADER_LINE.match(ln) for ln in lines[:3])


def mail_file_text(data: bytes, filename: str = "") -> dict:
    """Subject and text of a dropped file: Outlook .msg, a mail file (.eml) or plain text (subject empty).
    The format is taken from the content; the file name only helps."""
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":                     # OLE compound file = Outlook .msg
        return {**msg_subject_and_text(data), "format": "msg"}
    if filename.lower().endswith(".eml") or looks_like_mime(data):
        return {**eml_subject_and_text(data), "format": "eml"}
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return {"subject": "", "text": text.replace("\r\n", "\n").strip(), "source": "text/plain", "sender": "",
            "format": "text"}
