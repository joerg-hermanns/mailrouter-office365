"""3.31.3: log lines without emoji / typographic symbols."""
import logging

from mailrouter.logtext import PlainFormatter, plain


def test_plain_replaces_symbols_and_keeps_letters():
    assert plain("[box]   🗑 moved – “Rechnung” → Inbox … ✓ ⚠️ Größe 📎 é end") == \
        '[box]   moved - "Rechnung" -> Inbox ... OK WARNING Größe é end'
    assert plain("plain ascii stays") == "plain ascii stays"
    assert plain("3× · •") == "3x - *"


def test_formatter_writes_plain_lines():
    rec = logging.LogRecord("mailrouter", logging.INFO, __file__, 1, "[%s]   moved to '%s'", ("box", "Inbox/✅ Done"), None)
    assert PlainFormatter("%(message)s").format(rec) == "[box]   moved to 'Inbox/OK Done'"
