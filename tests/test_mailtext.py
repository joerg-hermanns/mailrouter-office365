import sys
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import mailtext  # noqa: E402
from mailrouter.mailtext import html_to_text, mail_file_text  # noqa: E402


def _eml(text=None, html=None, attachment: bytes | None = None, subject="Blocky notification") -> bytes:
    m = EmailMessage()
    m["From"] = "Blocky <blocky@example.com>"
    m["To"] = "a@example.com"
    m["Subject"] = subject
    if text is not None:
        m.set_content(text)
        if html is not None:
            m.add_alternative(html, subtype="html")
    else:
        m.set_content(html, subtype="html")
    if attachment is not None:
        m.add_attachment(attachment, maintype="application", subtype="octet-stream", filename="big.bin")
    return m.as_bytes()


def test_eml_plain_text_part():
    r = mail_file_text(_eml(text="2026-12-10 Event <Unauthorized Access>\nPID: 4711\n", html="<p>ignored</p>"),
                       "x.eml")
    assert r["format"] == "eml" and r["source"] == "text/plain" and r["subject"] == "Blocky notification"
    assert r["text"] == "2026-12-10 Event <Unauthorized Access>\nPID: 4711" and "blocky@example.com" in r["sender"]


def test_eml_html_only_becomes_text():
    html = ("<html><head><style>p{color:red}</style><script>x=1</script></head><body>"
            "<p>Event &lt;Backup&gt; occurred</p><div>PID: 4711,<br>User: CORP\\svc</div>"
            "<table><tr><td>a</td><td>b</td></tr></table></body></html>")
    r = mail_file_text(_eml(html=html), "")
    assert r["source"] == "text/html"
    assert r["text"] == "Event <Backup> occurred\n\nPID: 4711,\nUser: CORP\\svc\n\na\tb"
    assert html_to_text("a&nbsp;b <b>c</b>") == "a b c"


def test_eml_detected_without_extension_and_cut_off_attachment():
    data = _eml(text="Ticket #12", attachment=b"\0" * 200_000)
    r = mail_file_text(data[:len(data) // 2], "upload.bin")            # cut in the middle of the attachment
    assert r["format"] == "eml" and r["text"] == "Ticket #12"


def test_plain_text_file():
    r = mail_file_text("Zeile 1\r\nÜmlaut\r\n".encode("utf-8"), "sample.txt")
    assert r == {"subject": "", "text": "Zeile 1\nÜmlaut", "source": "text/plain", "sender": "", "format": "text"}
    assert mail_file_text("Grüße".encode("cp1252"))["text"] == "Grüße"
    assert mail_file_text(b"Subject: only one header line\n\nbody")["format"] == "text"   # not enough headers


class FakeOle:
    """Stands in for olefile.OleFileIO: the streams of an Outlook .msg."""
    streams: dict = {}

    def __init__(self, fp):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def exists(self, name):
        return name in self.streams

    def openstream(self, name):
        import io
        return io.BytesIO(self.streams[name])


def test_msg_file(monkeypatch):
    import olefile
    monkeypatch.setattr(olefile, "OleFileIO", FakeOle)
    u = lambda s: s.encode("utf-16-le") + b"\0\0"                    # noqa: E731 – unicode MSG property
    FakeOle.streams = {"__substg1.0_0037001F": u("Blocky notification"), "__substg1.0_0C1A001F": u("Blocky"),
                       "__substg1.0_0C1F001F": u("blocky@example.com"),
                       "__substg1.0_1000001F": u("Event <X>\r\nPID: 1")}
    msg = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100
    r = mail_file_text(msg, "mail.msg")
    assert r == {"subject": "Blocky notification", "text": "Event <X>\nPID: 1", "source": "text/plain",
                 "sender": "Blocky <blocky@example.com>", "format": "msg"}
    FakeOle.streams = {"__substg1.0_0037001E": "Grüße".encode("cp1252"),
                       "__substg1.0_10130102": b'<meta charset="utf-8"><p>Hall\xc3\xb6</p><p>Welt</p>'}
    r = mailtext.mail_file_text(msg)
    assert r["subject"] == "Grüße" and r["source"] == "text/html" and r["text"] == "Hallö\n\nWelt"
