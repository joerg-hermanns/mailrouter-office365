"""Sender detection: Graph 'from' is sometimes empty or an Exchange-internal LegacyExchangeDN."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))

from mailrouter import state as st  # noqa: E402
from mailrouter.actions import get_actions  # noqa: E402
from mailrouter.rules import MailView, build_ruleset, extract_sender, new_entry, normalize_entry  # noqa: E402
from mailrouter.web import sender_label  # noqa: E402
from test_mailrouter import mail, run  # noqa: E402

X500 = "/O=EXCHANGELABS/OU=EXCHANGE ADMINISTRATIVE GROUP (FYDIBOHF23SPDLT)/CN=RECIPIENTS/CN=4711-ADELE"


def ea(address=None, name=None):
    return {"emailAddress": {k: v for k, v in (("address", address), ("name", name)) if v is not None}}


@pytest.mark.parametrize("msg,expected", [
    ({"from": ea("Max@Firma.de", "Max")}, ("max@firma.de", "Max", "from")),
    ({"from": ea("", "Max"), "sender": ea("max@firma.de", "Max")}, ("max@firma.de", "Max", "sender")),
    ({"from": ea(X500, "Adele Vance"), "sender": ea("adele@firma.de")}, ("adele@firma.de", "Adele Vance", "sender")),
    ({"from": ea(X500, "Adele Vance"), "sender": ea(X500, "Adele Vance"),
      "internetMessageHeaders": [{"name": "From", "value": "Adele Vance <adele@firma.de>"}]},
     ("adele@firma.de", "Adele Vance", "header From")),
    ({"from": ea(None, "Scanner"), "internetMessageHeaders": [{"name": "Return-Path", "value": "<bounce@scan.de>"}]},
     ("bounce@scan.de", "Scanner", "header Return-Path")),
    ({"from": ea(X500, "Backup Server")}, ("", "Backup Server", "none")),
    ({}, ("", "", "none")),
])
def test_extract_sender(msg, expected):
    assert extract_sender(msg) == expected


def test_name_pattern_matches_display_name():
    rs = build_ruleset([normalize_entry(new_entry(name="By name", senders=["name:*backup*"], actions=["move"],
                                                  target_folder="Z", mailbox="box@x.de"))], get_actions())
    m = MailView.from_graph({"id": "1", "from": ea(X500, "Nightly Backup Server")})
    assert m.sender == "" and rs.first_match(m, "box@x.de").name == "By name"


def test_processing_falls_back_to_internet_headers(tmp_path):
    m = mail(id_="x", subject="Report")
    m["from"] = ea(X500, "Adele Vance")
    m["sender"] = ea(X500, "Adele Vance")
    proc, graph, http, store = run(tmp_path, ["yes;1;Adele;adele@firma.de;;;;move;;;;;;Done;;"], [m])
    graph.get_headers = lambda mid: [{"name": "From", "value": "Adele Vance <Adele@Firma.de>"}]
    assert proc.run_once().success == 1 and graph.folder["x"] == "Done"
    rec = store.get("x")
    assert rec["sender"] == "adele@firma.de" and rec["sender_name"] == "Adele Vance"


def test_mail_without_any_address_keeps_its_name(tmp_path):
    m = mail(id_="y")
    m["from"] = ea(X500, "Backup Server")
    proc, graph, http, store = run(tmp_path, ["yes;1;R;nobody@x.de;;;;move;;;;;;Done;;"], [m])
    graph.get_headers = lambda mid: []          # Exchange-internal mail: no internet headers
    proc.run_once()
    rec = store.get("y")
    assert rec["status"] == st.NO_MATCH and rec["sender"] == "" and rec["sender_name"] == "Backup Server"
    assert sender_label(rec["sender"], rec["sender_name"]) == "Backup Server (no address)"


def test_sender_label():
    assert sender_label("a@b.de", "Anna") == "Anna <a@b.de>"
    assert sender_label("a@b.de", "a@b.de") == "a@b.de"
    assert sender_label("", "") == "(no sender)"


@pytest.mark.parametrize("msg,expected", [
    # real case: a network device sends with an empty address, its address is only in the display name
    ({"from": ea(None, "sw.core1.lan@customer-example.com")},
     ("sw.core1.lan@customer-example.com", "sw.core1.lan@customer-example.com", "display name")),
    ({"from": ea(X500, "Scanner <scan@x.de>")}, ("scan@x.de", "Scanner <scan@x.de>", "display name")),
    # a real header address still wins over the display name
    ({"from": ea("", "dev@x.de"), "internetMessageHeaders": [{"name": "From", "value": "<relay@x.de>"}]},
     ("relay@x.de", "dev@x.de", "header From")),
    ({"from": ea(None, "Backup Server")}, ("", "Backup Server", "none")),
])
def test_address_in_display_name(msg, expected):
    assert extract_sender(msg) == expected


def test_rule_matches_device_sender_by_address(tmp_path):
    m = mail(id_="sw", subject="sw-core1.lan (192.0.2.10) 2026-11-28T05:02:58+01:00")
    m["from"] = ea(None, "sw.core1.lan@customer-example.com")
    proc, graph, http, store = run(tmp_path, ["yes;1;Switches;*@customer-example.com;;;;move;;;;;;Switches;;"], [m])
    graph.get_headers = lambda mid: []          # internal relay: no internet headers
    assert proc.run_once().success == 1 and graph.folder["sw"] == "Switches"
    assert store.get("sw")["sender"] == "sw.core1.lan@customer-example.com"
