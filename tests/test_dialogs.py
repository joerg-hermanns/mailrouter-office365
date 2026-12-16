"""Every <dialog> gets its close button (✕, class dlg-x) from app.js – templates must not bring their own."""
import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "mailrouter" / "web" / "templates"


def test_no_dialog_template_has_its_own_close_x():
    bad = []
    for f in TEMPLATES.glob("*.html"):
        for m in re.finditer(r"<dialog\b.*?</dialog>", f.read_text(encoding="utf-8"), re.S):
            if re.search(r"<button[^>]*>\s*(✕|×)\s*</button>|data-close", m.group(0)):
                bad.append(f.name)
    assert not bad, f"dialogs with an own close ✕ (app.js adds one): {bad}"
