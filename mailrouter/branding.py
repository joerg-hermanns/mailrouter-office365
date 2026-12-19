"""Name, logo and favicon of the application as users see them (web UI, mails, placeholders).

- Name: Settings → General → Name, logo & favicon (settings.json key "app_name"); empty = "MailRouter".
  Placeholder {appinstance} in reminder texts/subjects and rule actions.
- Logo and favicon: uploaded there, stored in data/branding/ (logo.<ext>, favicon.<ext>). The logo replaces the ✉ in
  the web UI and is the placeholder {applogo} in Markdown reminders (sent as inline image).

Kept in one place so modules without a config object (notifications, status mail, reminders …) use the same values.
Module-wide state: Config.load() sets the name and the data folder on every (re)load; the web package may set them
earlier, so the login page shows them even with an invalid config.yaml.

Uploads are checked by size, extension and magic bytes (_looks_valid). An SVG may contain scripts – the web route
that serves the files therefore sends a sandboxing Content-Security-Policy.
"""
from __future__ import annotations

import base64
from pathlib import Path

DEFAULT_NAME = "MailRouter"
NAME_MAX = 60
PLACEHOLDER = "appinstance"           # {appinstance}
LOGO_PLACEHOLDER = "applogo"          # {applogo}
LOGO_CID = "applogo"                  # Content-ID of the inline logo in reminder mails
DIR_NAME = "branding"

# kind -> (allowed extensions -> MIME type, max. bytes)
IMAGES = {
    "logo": ({"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
              "webp": "image/webp", "svg": "image/svg+xml"}, 512 * 1024),
    "favicon": ({"ico": "image/x-icon", "png": "image/png", "svg": "image/svg+xml", "gif": "image/gif"},
                256 * 1024),
}

_name = DEFAULT_NAME
_dir: Path | None = None


def clean(value) -> str:
    """Whitespace collapsed, at most NAME_MAX characters; empty -> ""."""
    return " ".join(str(value or "").split())[:NAME_MAX]


def set_app_name(value) -> str:
    """Set the name for the whole process (empty -> DEFAULT_NAME); returns the name in use."""
    global _name
    _name = clean(value) or DEFAULT_NAME
    return _name


def app_name() -> str:
    """The configured application name ({appinstance})."""
    return _name


# ------------------------------------------------------------------ logo / favicon
def set_data_dir(path: str | Path | None) -> None:
    """Folder that holds settings.json – the images live in its subfolder 'branding'."""
    global _dir
    _dir = Path(path) / DIR_NAME if path else None


def image_path(kind: str) -> Path | None:
    """The uploaded file for 'logo' / 'favicon', or None."""
    if _dir is None or kind not in IMAGES or not _dir.is_dir():
        return None
    for ext in IMAGES[kind][0]:
        p = _dir / f"{kind}.{ext}"
        if p.is_file():
            return p
    return None


def mime_type(path: Path) -> str:
    """MIME type by file extension (only the allowed image types)."""
    for types, _max in IMAGES.values():
        if path.suffix.lower().lstrip(".") in types:
            return types[path.suffix.lower().lstrip(".")]
    return "application/octet-stream"


def _looks_valid(ext: str, data: bytes) -> bool:
    """Does the content match the extension (file signature)? Stops e.g. an HTML file renamed to .png."""
    head = data[:512].lstrip()
    if ext == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in ("jpg", "jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if ext == "gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if ext == "webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == "ico":
        return data[:4] == b"\x00\x00\x01\x00"
    if ext == "svg":
        return b"<svg" in data[:4096].lower() and (head.startswith(b"<") or head.startswith(b"\xef\xbb\xbf<"))
    return False


def save_image(kind: str, filename: str, data: bytes) -> Path:
    """Check and store an uploaded logo / favicon (replaces the previous one). Raises ValueError with a readable
    reason."""
    if _dir is None:
        raise ValueError("no data folder")
    types, max_bytes = IMAGES[kind]
    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext not in types:
        raise ValueError(f"allowed file types: {', '.join(sorted(set(types)))}")
    if not data:
        raise ValueError("the file is empty")
    if len(data) > max_bytes:
        raise ValueError(f"the file is larger than {max_bytes // 1024} KB")
    if not _looks_valid(ext, data):
        raise ValueError(f"the file is not a valid {ext.upper()} image")
    _dir.mkdir(parents=True, exist_ok=True)
    remove_image(kind)                                  # an old logo.png must not win over a new logo.svg
    target = _dir / f"{kind}.{'jpg' if ext == 'jpeg' else ext}"
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


def remove_image(kind: str) -> bool:
    """Delete the uploaded file(s) of this kind; True if something was removed."""
    removed = False
    while (p := image_path(kind)) is not None:
        p.unlink()
        removed = True
    return removed


def version_tag(kind: str) -> str:
    """Changes with every upload – appended to the image URL so browsers load the new file."""
    p = image_path(kind)
    return str(int(p.stat().st_mtime)) if p else ""


def logo_attachment() -> dict | None:
    """The logo as inline attachment for Microsoft Graph (referenced as cid:applogo), or None."""
    p = image_path("logo")
    if p is None:
        return None
    return {"@odata.type": "#microsoft.graph.fileAttachment", "name": p.name, "contentType": mime_type(p),
            "contentBytes": base64.b64encode(p.read_bytes()).decode("ascii"), "contentId": LOGO_CID,
            "isInline": True}


def logo_data_uri() -> str:
    """The logo as data: URI (for previews in the browser) – "" without logo."""
    p = image_path("logo")
    if p is None:
        return ""
    return f"data:{mime_type(p)};base64,{base64.b64encode(p.read_bytes()).decode('ascii')}"
