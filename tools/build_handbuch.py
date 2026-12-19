"""Build the German user guide docs/Benutzerhandbuch.docx from docs/handbuch/Benutzerhandbuch.md.

Markdown -> HTML (python-markdown) -> Microsoft Word (COM via PowerShell): embeds the pictures, inserts the table
of contents and page numbers, saves as .docx. Needs Windows with Microsoft Word installed (Word.Application COM
object, started invisibly) and Windows PowerShell; the pictures come from docs/handbuch/img/ (taken with
tools/handbuch_screenshots.py).

    .venv/Scripts/python tools/build_handbuch.py [--pdf out.pdf] [--out other.docx]

Writes docs/Benutzerhandbuch.docx (or --out; an existing file is replaced). --pdf additionally exports a PDF (to
check the layout). Temporary HTML and PowerShell files live in a temp directory that is removed afterwards.

Markdown conventions of the source: the first line is the title; a paragraph "[[TOC]]" becomes the table of contents;
a picture alone in a paragraph becomes a numbered figure with its alt text as caption, ![alt](img/x.jpg "width=300")
limits its width to 300 pt. Every chapter (#) and section (##) starts on a new page. The version on the title page
is read from mailrouter/__init__.py.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import struct

import markdown

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "handbuch" / "Benutzerhandbuch.md"
IMG = ROOT / "docs" / "handbuch" / "img"
OUT = ROOT / "docs" / "Benutzerhandbuch.docx"
TEXT_W, MAX_PIC_H = 471, 520      # pt: text width of the page (A4, margins 62 pt), highest picture

# Word imports these styles with the HTML (it understands only simple CSS, so sizes are in pt)
CSS = """
body { font-family: Calibri, sans-serif; font-size: 11pt; color: #1d2733; line-height: 1.25; }
p { margin: 3pt 0 6pt 0; }
h1 { font-family: Calibri, sans-serif; font-size: 20pt; color: #1f4e79; margin: 0 0 10pt 0;
     page-break-before: always; border-bottom: 1.5pt solid #1f4e79; padding-bottom: 3pt; }
h2 { font-family: Calibri, sans-serif; font-size: 15pt; color: #1f4e79; margin: 16pt 0 6pt 0; }
h3 { font-family: Calibri, sans-serif; font-size: 12.5pt; color: #2e75b6; margin: 12pt 0 4pt 0; }
ul, ol { margin-top: 0; margin-bottom: 6pt; }
li { margin-bottom: 3pt; }
code { font-family: Consolas, monospace; font-size: 9.5pt; color: #1f4e79; }
table { border-collapse: collapse; width: 100%; margin: 4pt 0 10pt 0; }
th { background: #dde8f3; color: #1d2733; font-weight: bold; text-align: left; border: 0.75pt solid #9fb3c8;
     padding: 3pt 5pt; font-size: 10pt; }
td { border: 0.75pt solid #9fb3c8; padding: 3pt 5pt; vertical-align: top; font-size: 10pt; }
blockquote { margin: 6pt 0 10pt 0; padding: 5pt 8pt; background: #eef4fb; border-left: 3pt solid #2e75b6; }
blockquote p { margin: 0; }
p.figure { text-align: center; margin: 8pt 0 2pt 0; }
p.caption { text-align: center; font-size: 9pt; color: #5a6b7d; font-style: italic; margin: 0 0 12pt 0; }
p.title { font-size: 30pt; color: #1f4e79; font-weight: bold; margin: 160pt 0 6pt 0; }
p.subtitle { font-size: 14pt; color: #5a6b7d; margin: 0 0 4pt 0; }
p.tochead { font-size: 20pt; color: #1f4e79; page-break-before: always; margin: 0 0 10pt 0; }
"""

# PowerShell script that drives Word: open the HTML, A4 page, embed the linked pictures (BreakLink – otherwise the
# .docx only points to the temp files), frame the pictures, keep headings/pictures with what follows, repeat table
# headers, replace [[TOC]] with a real table of contents, page numbers in the footer, save as .docx (16) / PDF (17).
# The numbers are Word constants (View.Type 3 = print layout, Information(12) = inside a table, style ids -1/-20/-21).
PS = r"""
param([string]$html, [string]$docx, [string]$pdf)
$ErrorActionPreference = 'Stop'
$w = New-Object -ComObject Word.Application
$w.Visible = $false
$w.DisplayAlerts = 0
try {
  $d = $w.Documents.Open($html, $false, $false, $false)
  $d.ActiveWindow.View.Type = 3
  $ps = $d.PageSetup
  $ps.PageWidth = 595.3; $ps.PageHeight = 841.9
  $ps.TopMargin = 62; $ps.BottomMargin = 62; $ps.LeftMargin = 62; $ps.RightMargin = 62
  # Normal, TOC 1, TOC 2 (built-in style ids): Calibri instead of Times New Roman
  foreach ($id in -1, -20, -21) { $st = $d.Styles.Item($id); $st.Font.Name = 'Calibri'; $st.Font.Size = 11 }
  $d.Styles.Item(-20).Font.Bold = -1
  $d.Styles.Item(-20).ParagraphFormat.SpaceBefore = 6
  for ($i = $d.InlineShapes.Count; $i -ge 1; $i--) {
    $s = $d.InlineShapes.Item($i)
    if ($s.LinkFormat -ne $null) { $s.LinkFormat.SavePictureWithDocument = $true; $s.LinkFormat.BreakLink() }
  }
  for ($i = 1; $i -le $d.InlineShapes.Count; $i++) {
    $s = $d.InlineShapes.Item($i)
    if ([Math]::Abs($s.ScaleWidth - $s.ScaleHeight) -gt 0.5) { $s.ScaleHeight = $s.ScaleWidth }   # keep the aspect
    $s.LockAspectRatio = -1
    $s.Line.Visible = -1; $s.Line.ForeColor.RGB = 0xC8BFB7; $s.Line.Weight = 0.75
  }
  foreach ($p in $d.Paragraphs) {
    $pf = $p.Format
    if ($p.OutlineLevel -le 3) { $pf.KeepWithNext = -1 }                 # headings stay with what follows
    elseif ($p.Range.InlineShapes.Count -gt 0) { $pf.KeepWithNext = -1 }  # a picture stays with its caption
    elseif ($p.Range.Information(12)) { $pf.SpaceBefore = 0; $pf.SpaceAfter = 0 }  # inside a table
  }
  foreach ($t in $d.Tables) {
    $t.Rows.AllowBreakAcrossPages = 0
    $t.Rows.Item(1).HeadingFormat = -1
    $n = $t.Range; $n.Collapse(0)
    $n.Paragraphs.Item(1).SpaceBefore = 9
  }
  $r = $d.Content
  if ($r.Find.Execute('[[TOC]]')) {
    $r.Text = ''
    $toc = $d.TablesOfContents.Add($r, $true, 1, 2)
  }
  $f = $d.Sections.Item(1).Footers.Item(1)
  $f.PageNumbers.Add(2, $false) | Out-Null
  $d.Fields.Update() | Out-Null
  if ($d.TablesOfContents.Count -ge 1) { $d.TablesOfContents.Item(1).Update() }
  $d.SaveAs2($docx, 16)
  if ($pdf) { $d.ExportAsFixedFormat($pdf, 17) }
  $d.Close($false)
} finally {
  $w.Quit()
  [System.Runtime.InteropServices.Marshal]::ReleaseComObject($w) | Out-Null
}
"""


def version() -> str:
    """__version__ of mailrouter/__init__.py (read as text – the package is not imported)."""
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "mailrouter" / "__init__.py").read_text(encoding="utf-8"))
    return m.group(1) if m else "?"


def picture_size(path: Path) -> tuple[int, int]:
    """Width and height in pixels of a JPEG or PNG."""
    data = path.read_bytes()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    i = 2                               # JPEG: walk the segments up to the start-of-frame (SOF0/1/2) with the size
    while i < len(data):
        marker, size = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + size
    sys.exit(f"cannot read the size of {path}")


def symbol(m: re.Match) -> str:
    """Symbols of the UI in a font that has them (Calibri lacks ⋯, ⇅, emoji …); tags stay untouched."""
    if m.group(1):
        return m.group(1)
    font = "Segoe UI Emoji" if m.group(2) else "Segoe UI Symbol"
    return f'<span style="font-family:\'{font}\'">{m.group(2) or m.group(3)}</span>'


def to_html(md_text: str) -> str:
    """The complete HTML page Word opens: title page, figures with captions, page breaks, UI symbols in a font
    that has them."""
    lines = md_text.splitlines()
    title = lines[0].lstrip("# ").strip()          # first line: the title of the document
    body = markdown.markdown("\n".join(lines[1:]), extensions=["tables", "sane_lists"])

    n = 0

    def figure(m: re.Match) -> str:
        nonlocal n
        n += 1
        src, alt = m.group("src"), html.unescape(m.group("alt"))
        path = (IMG / Path(src).name).resolve()
        if not path.is_file():
            sys.exit(f"picture not found: {path}")
        pw, ph = picture_size(path)
        w = min(TEXT_W, float(m.group("w") or TEXT_W))   # ![alt](img/x.jpg "width=300") – at most 300 pt wide
        h = w * ph / pw
        if h > MAX_PIC_H:
            w, h = w * MAX_PIC_H / h, MAX_PIC_H
        # width/height in CSS px (1 pt = 1/0.75 px) and both set, so Word does not distort the picture
        return (f'<p class="figure"><img src="{path.as_uri()}" width="{round(w / .75)}" height="{round(h / .75)}" '
                f'alt="{html.escape(alt)}"></p>'
                f'<p class="caption">Abbildung {n}: {html.escape(alt)}</p>')

    body = re.sub(r'<p><img alt="(?P<alt>[^"]*)" src="(?P<src>[^"]+)"(?: title="width=(?P<w>\d+)")?\s*/?></p>', figure, body)
    body = re.sub(r"(<[^>]+>)|([\U0001F300-\U0001FAFF])|([⋯✓✉⇅↻↺⚠▶⧉✕▾→])", symbol, body)
    body = body.replace("<p>[[TOC]]</p>", '<p class="tochead">Inhalt</p><p>[[TOC]]</p>')
    # every chapter (h1) and section (h2) starts on a new page – a section right below its chapter heading stays there
    body = body.replace("<h2>", '<h2 style="page-break-before:always">')
    body = re.sub(r'(</h1>\s*)<h2 style="page-break-before:always">', r"\1<h2>", body)
    head = (f'<p class="title">{html.escape(title)}</p>'
            f'<p class="subtitle">Version {version()} · Stand {dt.date.today():%d.%m.%Y}</p>')
    return ('<!DOCTYPE html><html lang="de"><head>'
            '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">'
            f'<title>{html.escape(title)}</title><style>{CSS}</style></head>'
            f'<body>{head}{body}</body></html>')


def main() -> None:
    """Command line: build the HTML, run the PowerShell/Word script on it, report the written file."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pdf", help="also export a PDF to this path")
    ap.add_argument("--out", default=str(OUT), help="target .docx (default: %(default)s)")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "handbuch.html"
        page.write_text(to_html(SRC.read_text(encoding="utf-8")), encoding="utf-8")
        script = Path(tmp) / "build.ps1"
        script.write_text(PS, encoding="utf-8-sig")     # with BOM – Windows PowerShell 5.1 reads it as UTF-8 then
        out.unlink(missing_ok=True)
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
               "-html", str(page), "-docx", str(out), "-pdf", str(Path(a.pdf).resolve()) if a.pdf else ""]
        subprocess.run(cmd, check=True)
    print(f"written {out}")


if __name__ == "__main__":
    main()
