"""Conditional parts [[…]]: shown only if every placeholder in them has a value (3.34) – rules and reminders."""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailrouter import customers as cs  # noqa: E402
from mailrouter import reminders as rm  # noqa: E402
from mailrouter.placeholder_fill import fill  # noqa: E402
from mailrouter.templating import render  # noqa: E402

V = {"name": "ACME", "phone": "0202 123", "mobile": "", "blank": "   "}


def test_part_shown_only_with_a_value():
    assert fill("Telefon - [[{phone}]]", V) == "Telefon - 0202 123"
    assert fill("[[Telefon - {phone}]]", V) == "Telefon - 0202 123"
    assert fill("[[Handy - {mobile}]]", V) == ""
    assert fill("A [[Handy - {mobile}]]B", V) == "A B"
    assert fill("[[{blank}]]x", V) == "x"                                    # only spaces = no value
    assert fill("[[{unknown}]]x", V) == "x"                                  # unknown placeholder = no value


def test_every_placeholder_in_a_part_needs_a_value():
    assert fill("[[{phone} / {mobile}]]", V) == ""
    assert fill("[[{name}: {phone:4}]]", V) == "ACME: 020…"                  # maximum length still works


def test_part_on_its_own_line_takes_the_line_along():
    text = "Kontakt\n[[Telefon: {phone}]]\n[[Handy: {mobile}]]\nEnde"
    assert fill(text, V) == "Kontakt\nTelefon: 0202 123\nEnde"
    assert fill("Kontakt\r\n  [[Handy: {mobile}]]  \r\nEnde", V) == "Kontakt\r\nEnde"
    assert fill("Kontakt\n[[Handy: {mobile}]]", V) == "Kontakt"              # last line: no dangling line break
    assert fill("[[Handy: {mobile}]]\nEnde", V) == "Ende"


def test_nested_and_multiline_parts():
    assert fill("[[Kunde {name}[[, Handy {mobile}]][[, Tel. {phone}]]]]", V) == "Kunde ACME, Tel. 0202 123"
    assert fill("[[außen [[{mobile}]]]]", V) == ""                           # no own placeholder, nothing inside shown
    assert fill("[[Kontakt:[[ Tel. {phone}]][[ Handy {mobile}]]]]", V) == "Kontakt: Tel. 0202 123"
    assert fill("x\n[[Kontakt:\n[[Handy {mobile}]]\n]]\ny", V) == "x\ny"     # whole block on its own lines
    assert fill("[[Zeile 1 {phone}\nZeile 2]]", V) == "Zeile 1 0202 123\nZeile 2"


def test_brackets_without_placeholder_stay():
    assert fill('{"rows": [["a", "b"]], "s": "{name}"}', V) == '{"rows": [["a", "b"]], "s": "ACME"}'
    assert fill("[[]] [[ nur Text ]]", V) == "[[]] [[ nur Text ]]"
    assert fill("[nur eckig {mobile}]", V) == "[nur eckig ]"


def test_html_values_and_escaping():
    assert fill("[[Link: {link}]]", {}, html_values={"link": "<a>x</a>"}) == "Link: <a>x</a>"
    assert fill("[[Logo {applogo}]]", {}, html_values={"applogo": ""}) == ""
    assert fill("[[<{name}>]]", {"name": "A&B"}, escape=lambda s: s.replace("&", "&amp;")) == "<A&amp;B>"


def test_rules_texts_with_parts_and_aliases():
    ctx = {"subject": "Hallo", "regex-order": "", "sender": "a@b.de"}
    assert render("{subject}[[ – Auftrag {regex-order}]]", ctx) == "Hallo"
    assert render("{subject}[[ – von {sender}]]", ctx) == "Hallo – von a@b.de"


def test_reminder_text_and_html_with_customer_contact(tmp_path):
    cs.upsert(tmp_path / cs.FILE_NAME, cs.normalize({"name": "ACME", "last_name": "Muster", "phone": "0202 123"}))
    e = rm.normalize_entry({"mailbox": "a@x.de", "name": "Wartung", "customer": "ACME", "target": "2030-01-01"})
    e.update(subject="[[{customer}: ]]{name}", format="text",
             body="Ansprechpartner: {customer_lastname}\n[[Telefon: {customer_phone}]]\n[[Handy: {customer_mobile}]]\nGruß")
    e = rm.with_customer(e, tmp_path / rm.FILE_NAME)
    today = date(2029, 12, 1)
    assert rm.render_body(e, today) == "Ansprechpartner: Muster\nTelefon: 0202 123\nGruß\n"
    html = rm.render_html({**e, "format": "markdown"}, today)
    assert "Telefon: 0202 123" in html and "Handy" not in html and "[[" not in html
    assert rm.subject({**e, "subject": "[[{customer}: ]]{name}"}, today).startswith("ACME: Wartung")
    free = {**e, "customer": ""}
    assert rm.subject({**free, "subject": "[[{customer}: ]]{name}"}, today).startswith("Wartung")
