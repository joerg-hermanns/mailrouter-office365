"""Take the screenshots of the user guide (docs/handbuch/img/) from a running demo – sharp, at double pixel density.

    1. back up data/demo, start the demo:  .venv/Scripts/python tools/demo_server.py data/demo
                                           (http://localhost:8080, admin / demo – as in .claude/launch.json)
    2. .venv/Scripts/python tools/handbuch_screenshots.py [--only 05-regel-allgemein,...]
         [--url http://localhost:8080] [--user admin] [--password demo] [--data data/demo]
    3. restore data/demo (the script adds a sample customer and a recipient login)
    4. .venv/Scripts/python tools/build_handbuch.py – puts the new pictures into the Word document

Prerequisites: Windows with Microsoft Edge (EDGE paths), the demo server running with the sample data the shots
expect (rule "Supplier invoices", a reminder "mail.example.com", a template "Zertifikat erneuern"), DevTools port
PORT free. Drives Edge headless through the DevTools protocol (stdlib only, own throw-away profile). Every shot is
cut to the part of the page that matters, so the pictures stay readable in the Word document.

Writes docs/handbuch/img/<name>.jpg (overwritten), and in the demo data directory (--data) customers.json (sample
customer "ACME GmbH"); through the web UI it creates the user it@your-company.com (shot 20).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
IMG = ROOT / "docs" / "handbuch" / "img"
EDGE = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
PORT = 9333                        # Edge remote debugging port
VIEW_W, VIEW_H, DPR = 1100, 720, 2  # window in CSS px; device pixel ratio 2 -> sharp pictures in Word
MAX_H = 1000                       # CSS px – taller clips are cut


class WebSocket:
    """Just enough of RFC 6455 for the DevTools protocol (text frames, client masking, fragmented replies)."""

    def __init__(self, url: str):
        host, _, path = url.removeprefix("ws://").partition("/")
        h, _, p = host.partition(":")
        self.s = socket.create_connection((h, int(p or 80)))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.s.recv(1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError(head.decode(errors="replace"))

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("DevTools connection closed")
            buf += chunk
        return buf

    def send(self, text: str) -> None:
        data, mask = text.encode(), os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                struct.pack(">BH", 0x80 | 126, n) if n < 65536 else struct.pack(">BQ", 0x80 | 127, n))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> str:
        parts = []
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            if b1 & 0x0F in (0x9, 0xA):          # ping / pong – ignore
                continue
            parts.append(payload)
            if b1 & 0x80:
                return b"".join(parts).decode()


# ------------------------------------------------------------------ browser
class Browser:
    """Headless Edge with a temporary profile, controlled over one DevTools WebSocket (one page)."""

    def __init__(self):
        exe = next((e for e in EDGE if Path(e).is_file()), None)
        if not exe:
            sys.exit("Microsoft Edge not found")
        self.profile = tempfile.mkdtemp(prefix="mr-shots-")
        self.proc = subprocess.Popen([exe, "--headless=new", f"--remote-debugging-port={PORT}",
                                      f"--user-data-dir={self.profile}", "--no-first-run", "--disable-extensions",
                                      "--hide-scrollbars", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):                    # wait up to ~20 s until DevTools lists the first page
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list") as r:
                    pages = [t for t in json.load(r) if t["type"] == "page"]
                if pages:
                    break
            except OSError:
                pass
            time.sleep(0.2)
        else:
            sys.exit("Edge DevTools did not start")
        self.ws, self.n = WebSocket(pages[0]["webSocketDebuggerUrl"]), 0
        self.cmd("Page.enable")
        self.cmd("Emulation.setDeviceMetricsOverride", width=VIEW_W, height=VIEW_H, deviceScaleFactor=DPR, mobile=False)
        self.cmd("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])

    def cmd(self, method: str, **params):
        """Send one DevTools command and wait for its reply (events in between are skipped)."""
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def js(self, expr: str):
        """Evaluate JavaScript in the page (promises awaited) and return the value."""
        r = self.cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"JS error in {expr[:80]!r}: {r['exceptionDetails'].get('exception', {}).get('description')}")
        return r.get("result", {}).get("value")

    def settle(self, extra: float = 0.6) -> None:
        """Wait until the page has loaded and its scripts have built the UI."""
        time.sleep(0.3)
        for _ in range(100):
            if self.js("document.readyState") == "complete":
                break
            time.sleep(0.1)
        time.sleep(extra)                       # app.js builds filters, chips, steps

    def go(self, url: str) -> None:
        self.cmd("Page.navigate", url=url)
        self.settle()

    def shot(self, name: str, clip: str | None = None, pad: int = 10) -> None:
        """clip: CSS selector of the part to show (several: comma) – None = the whole window."""
        rect = self._rect(clip) if clip else None
        if rect and rect[1] + min(rect[3], MAX_H) > VIEW_H:
            # a taller window instead of capturing beyond it: sticky bars (save bar) then sit where they belong
            self.cmd("Emulation.setDeviceMetricsOverride", width=VIEW_W, height=int(rect[1] + min(rect[3], MAX_H)) + 40,
                     deviceScaleFactor=DPR, mobile=False)
            self.js("scrollTo(0, 0)")
            time.sleep(0.5)
            rect = self._rect(clip)
        if rect and rect[3] + 2 * pad > MAX_H:     # cut at the bottom: a save bar there would be cut in half
            self.js("document.querySelectorAll('.sticky-bar').forEach(e => e.style.visibility = 'hidden')")
        try:
            self._capture(name, rect, pad)
        finally:
            self.js("document.querySelectorAll('.sticky-bar').forEach(e => e.style.visibility = '')")
            self.cmd("Emulation.setDeviceMetricsOverride", width=VIEW_W, height=VIEW_H, deviceScaleFactor=DPR,
                     mobile=False)

    def _rect(self, clip: str):
        """[x, y, w, h] in page coordinates of the box around all visible elements matching the selector."""
        rect = self.js("""(() => { const els = [...document.querySelectorAll(%s)].filter(e => e.offsetParent || e.open);
              if (!els.length) return null; let x1=1e9, y1=1e9, x2=0, y2=0;
              for (const e of els) { const r = e.getBoundingClientRect(); x1=Math.min(x1,r.left); y1=Math.min(y1,r.top);
                x2=Math.max(x2,r.right); y2=Math.max(y2,r.bottom); }
              return [x1 + scrollX, y1 + scrollY, x2 - x1, y2 - y1]; })()""" % json.dumps(clip))
        if not rect:
            raise RuntimeError(f"nothing matches {clip!r} on {self.js('location.href')}")
        return rect

    def _capture(self, name: str, rect, pad: int) -> None:
        """Save the area (rect plus pad, at most MAX_H high) as docs/handbuch/img/<name>.jpg."""
        if rect:
            x, y, w, h = rect
            x, y, w, h = max(0, x - pad), max(0, y - pad), w + 2 * pad, min(h + 2 * pad, MAX_H)
        else:
            x, y, w, h = 0, 0, VIEW_W, VIEW_H
        r = self.cmd("Page.captureScreenshot", format="jpeg", quality=88,
                     clip={"x": x, "y": y, "width": w, "height": h, "scale": 1})
        (IMG / f"{name}.jpg").write_bytes(base64.b64decode(r["data"]))
        print(f"  {name}.jpg  {int(w * DPR)}×{int(h * DPR)}")

    def close(self) -> None:
        try:
            self.cmd("Browser.close")
        except Exception:
            pass
        self.proc.wait(timeout=10)
        shutil.rmtree(self.profile, ignore_errors=True)


# ------------------------------------------------------------------ helpers for the app
def login(b: Browser, base: str, user: str, password: str) -> None:
    """Log in through the login form (exits if it fails)."""
    b.go(f"{base}/login")
    b.js("""(() => { const f = document.querySelector('input[name=username]').form;
      f.username.value = %s; f.password.value = %s; f.submit(); })()""" % (json.dumps(user), json.dumps(password)))
    b.settle()
    if "/login" in b.js("location.pathname"):
        sys.exit(f"login as {user} failed")


def logout(b: Browser) -> None:
    b.js("document.querySelector('form.logout').submit()")
    b.settle()


def click(b: Browser, js_selector: str) -> None:
    b.js(f"({js_selector}).click()")
    b.settle(0.4)


def step(b: Browser, label: str) -> None:
    """Open a step of a form with steps (rules, reminders) by the label in the step list."""
    click(b, "[...document.querySelectorAll('[data-steps] nav button, nav[aria-label] button')]"
             f".find(x => x.textContent.trim().replace(/^\\d+\\s*/, '').startsWith({json.dumps(label)}))")
    b.js("scrollTo(0, 0)")


def href(b: Browser, text: str) -> str:
    """Link whose text is exactly `text` (first one)."""
    h = b.js(f"[...document.querySelectorAll('main a')].find(a => a.textContent.trim() === {json.dumps(text)})?.href")
    if not h:
        raise RuntimeError(f"no link {text!r} on {b.js('location.href')}")
    return h


def post_form(b: Browser, path: str, fields: dict) -> int:
    """POST like a form of the app (with the CSRF token of the current page)."""
    return b.js("""(async () => { const fd = new FormData();
      fd.append('_csrf', document.querySelector('[name=_csrf]').value);
      for (const [k, v] of Object.entries(%s)) fd.append(k, v);
      return (await fetch(%s, {method: 'POST', body: fd, redirect: 'manual'})).status; })()"""
                % (json.dumps(fields), json.dumps(path)))


# ------------------------------------------------------------------ the shots
def seed_watch(data: Path) -> None:
    """Backup rules with the watch (4.11) and their states – one detailed rule with a watched sub-rule per customer
    system (4.12: one in alarm, one fine, one waiting), one rule fine, one waiting – written directly into the demo
    data (a second run replaces them)."""
    import json
    from datetime import datetime, timedelta, timezone
    from mailrouter.rules import new_cond, new_entry, new_group, normalize_entry, read_entries, save_entries
    from mailrouter.state import StateStore
    entries = read_entries(data / "rules.json")
    box = entries[0]["mailbox"] if entries else "inbox@your-company.com"

    def rule(rid, name, prio, kw, **w):
        watch = {"enabled": True, "hours": 26, "repeat_hours": 12, "actions": ["send_mail", "teams"], "back": True,
                 "params": {"send_mail": {"recipients": ["it@your-company.com"], "subject": "Backup fehlt: {rule}"},
                            "teams": {"teams_webhook": "https://example.invalid/hook"}}, **w}
        return normalize_entry(new_entry(id=rid, name=name, priority=prio, mailbox=box,
                                         senders=["backup@your-company.com"], keywords=[kw], actions=["delete"],
                                         watch=watch))
    entries = [e for e in entries if not e["id"].startswith("watch")]
    customers = rule("watch1", "Backups customer systems", 1, "[Success]")
    customers.update(mode="detailed", keywords=[], senders=[], actions=[], target_folder="Archive",
                     condition=new_group("or", [
        new_cond(senders=["backup@acme.example"], keywords=["[Success]"], label="ACME – file server",
                 target_folder="Inbox/Done"),
        new_cond(senders=["veeam@muster-gmbh.example"], keywords=["[Success]"], label="Muster GmbH – Exchange"),
        new_cond(senders=["nas@beispiel-ag.example"], keywords=["[Success]"], label="Beispiel AG – NAS",
                 watch_hours=170),
        new_cond(senders=["backup@sample-kg.example", "veeam@sample-kg.example"], keywords=["[Success]"],
                 label="Sample KG – Hyper-V")]))
    customers["watch"]["params"]["send_mail"]["subject"] = "Backup fehlt: {match_label}"
    entries[:0] = [normalize_entry(customers),
                   rule("watch2", "Backup Exchange [Success]", 2, "[Success] Exchange",
                        days=["mon", "tue", "wed", "thu", "fri"], time_from="07:00", time_to="19:00"),
                   rule("watch3", "Backup NAS [Success]", 3, "[Success] NAS", repeat_hours=0)]
    save_entries(data / "rules.json", entries)
    s = StateStore(data / "mailrouter_state.sqlite")
    now = datetime.now(timezone.utc)
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    for k in list(s.meta_with_prefix("watch:watch")):
        s.delete_meta(k)
    s.set_meta("watch:watch1#acme – file server", json.dumps({"armed_at": iso(now - timedelta(days=9)),
                                           "last_seen": iso(now - timedelta(hours=31)),
                                           "alert_first": iso(now - timedelta(hours=5)),
                                           "alert_last": iso(now - timedelta(hours=5)), "alerts": 1,
                                           "alert_seen": iso(now - timedelta(hours=31))}))
    s.set_meta("watch:watch1#muster gmbh – exchange", json.dumps({"armed_at": iso(now - timedelta(days=9)),
                                                                 "last_seen": iso(now - timedelta(hours=9))}))
    s.set_meta("watch:watch2", json.dumps({"armed_at": iso(now - timedelta(days=9)),
                                           "last_seen": iso(now - timedelta(hours=7))}))


def seed_notes(data: Path) -> None:
    """4.16: notes of the demo rules – shown in the rule list (03) and the step General (05)."""
    from mailrouter.rules import read_entries, save_entries
    notes = {"Delete status mails": "Status mails of the backup software – no action needed",
             "Supplier invoices": "Invoices go to accounting – agreed with Ms Muster",
             "Outage alert to Teams": "Monitoring alerts, channel IT-Operations",
             "Confirm order + Teams": "Automatic order confirmation for the shop",
             "Applications to ticket system": "HR – applications as tickets"}
    entries = read_entries(data / "rules.json")
    for e in entries:
        if not e.get("note") and e["name"] in notes:
            e["note"] = notes[e["name"]]
    save_entries(data / "rules.json", entries)


def run(base: str, user: str, password: str, data: Path, only: set[str]) -> None:
    """Take all shots (or only those named in `only`) in the order of the user guide. The picture names are the
    file names referenced in docs/handbuch/Benutzerhandbuch.md."""
    # the customer shot (17) needs a customer with contact person – written directly into the demo data
    from mailrouter import customers as cs
    existing = next((c for c in cs.load(data / "customers.json") if c["name"] == "ACME GmbH"), None)
    cust, _ = cs.upsert(data / "customers.json", cs.normalize({    # same id again: no duplicate on a second run
        **({"id": existing["id"]} if existing else {}), "name": "ACME GmbH", "note": "Kd.-Nr. 4711", "first_name": "Erika", "last_name": "Muster",
        "position": "Leitung IT", "phone": "0202 123456", "mobile": "0170 1234567",
        "email": "erika.muster@acme.example"}))
    want = (lambda n: not only or n in only)
    seed_notes(data)
    b = Browser()
    try:
        if want("01-anmeldung"):
            b.go(f"{base}/login")
            b.shot("01-anmeldung", ".login-card", pad=40)
        login(b, base, user, password)
        if want("02-dashboard"):
            b.go(f"{base}/")
            b.shot("02-dashboard")
        b.go(f"{base}/rules")
        if want("03-regeln"):
            b.shot("03-regeln")
        if want("04-regeln-menue"):
            b.js("document.querySelector('main details.menu-more').open = true")
            b.shot("04-regeln-menue", "main .page-head, main details.menu-more[open] .menu-pop")
        if want("08-testmail"):
            b.go(f"{base}/rules")
            b.js("""(() => { document.getElementById('test-dialog').showModal(); const f = document.getElementById('testform');
              f.sender.value = 'billing@supplier-example.com'; f.subject.value = 'Invoice 4711 for December';
              f.body.value = 'Please find attached our invoice.'; f.querySelector('button.primary').click(); })()""")
            b.settle(1.0)
            b.shot("08-testmail", "#test-dialog", pad=4)
        if any(want(n) for n in ("05-regel-allgemein", "06-regel-bedingung", "07-regel-aktionen", "07b-regel-ablegen")):
            b.go(f"{base}/rules")
            b.go(href(b, "Supplier invoices"))
            for name, label in (("05-regel-allgemein", "General"), ("06-regel-bedingung", "Condition"),
                                ("07-regel-aktionen", "Actions")):
                if want(name):
                    step(b, label)
                    b.shot(name, "main", pad=-2)
            if want("07b-regel-ablegen"):
                step(b, "Actions")
                b.js("document.querySelectorAll('.sticky-bar').forEach(e => e.style.visibility = 'hidden')")
                b.shot("07b-regel-ablegen", "#folders-card", pad=12)        # the save bar would cover its end
        if want("07c-neuer-ordner"):                    # 4.5: new folder with parent – in the German demo mailbox
            b.go(f"{base}/rules")
            b.go(href(b, "Confirm order + Teams"))
            step(b, "Actions")
            b.settle(1.0)
            b.js("""(() => { const p = document.getElementById('target-wrap'); const s = p.querySelector('.fp-select');
              s.value = '__new__'; s.dispatchEvent(new Event('change'));
              const par = p.querySelector('.fp-parent'); par.value = 'Posteingang/Done'; par.dispatchEvent(new Event('change'));
              const i = p.querySelector('.fp-input'); i.value = 'Bestellungen 2027'; i.dispatchEvent(new Event('input'));
              p.scrollIntoView({block: 'center'}); })()""")
            b.js("document.querySelectorAll('.sticky-bar').forEach(e => e.style.visibility = 'hidden')")
            b.shot("07c-neuer-ordner", "#target-wrap", pad=14)
        if want("09-verarbeitete-mails"):
            b.go(f"{base}/messages")
            b.shot("09-verarbeitete-mails", "main", pad=-2)
        if want("10-inbox-check"):
            b.go(f"{base}/inbox")
            b.shot("10-inbox-check", "main", pad=-2)
        b.go(f"{base}/reminders")
        if want("11-reminder-liste"):
            b.shot("11-reminder-liste", "main", pad=-2)
        reminder = href(b, "mail.example.com")
        for name, label in (("12-reminder-faelligkeit", "Due date"), ("13-reminder-nachricht", "Message"),
                            ("14-reminder-versand", "Sending"), ("15-reminder-erledigt-info", "Done notification")):
            if want(name):
                b.go(reminder)
                step(b, label)
                b.shot(name, "main", pad=-2)
        if want("16-vorlage"):
            b.go(f"{base}/reminders/templates")
            b.go(href(b, "Zertifikat erneuern"))
            b.shot("16-vorlage", "main", pad=-2)
        if want("17-kunde"):
            b.go(f"{base}/reminders/customers/{cust['id']}")
            b.shot("17-kunde", "main", pad=-2)
        if want("18-aufraeumen"):
            b.go(f"{base}/cleanup")
            b.shot("18-aufraeumen", "main", pad=-2)
        if any(want(n) for n in ("25-deduplizieren", "26-dedup-formular", "27-dedup-vorschau")):
            b.go(f"{base}/dedup")
            if want("25-deduplizieren"):
                b.shot("25-deduplizieren", "main", pad=-2)
            edit = href(b, "Inbox")
            if want("26-dedup-formular"):
                b.go(edit)
                b.shot("26-dedup-formular", "main", pad=-2)
            if want("27-dedup-vorschau"):
                b.go(edit + "/preview?similarity=50")
                b.shot("27-dedup-vorschau", "main", pad=-2)
        if want("28-dedup-vorgaben"):
            b.go(f"{base}/settings#dedup-defaults")
            b.settle(0.5)
            b.shot("28-dedup-vorgaben", "#dedup-defaults", pad=12)
        if want("33-standardtexte"):                     # 4.14: Settings → Default texts
            b.go(f"{base}/settings#texts")
            b.settle(0.5)
            b.shot("33-standardtexte", "#text-defaults", pad=12)
        if any(want(n) for n in ("29-waechter", "30-waechter-liste", "31-waechter-dashboard", "32-waechter-teilregeln")):
            seed_watch(data)                            # 4.11: the watch – form step, rule list, dashboard tile
            if want("29-waechter"):
                b.go(f"{base}/rules/watch2")
                step(b, "Watch")
                b.shot("29-waechter", "main", pad=-2)
            if want("32-waechter-teilregeln"):            # 4.12: watch labels of the sub-rules
                b.go(f"{base}/rules/watch1")
                step(b, "Condition")
                b.js("document.querySelectorAll('.sticky-bar').forEach(e => e.style.visibility = 'hidden')")
                # 4.13: more than 3 sub-rules start collapsed – open the first one to show its fields
                b.js("document.querySelector('#cond-tree .cl-toggle').click()")
                b.shot("32-waechter-teilregeln", "#cond-detailed", pad=12)
            if want("30-waechter-liste"):
                b.go(f"{base}/rules")
                b.js("document.getElementById('rule-state').value = 'tag:watch';"
                     "document.getElementById('rule-state').dispatchEvent(new Event('change'))")
                b.settle(0.4)
                b.shot("30-waechter-liste", "main .rule-group", pad=6)
            if want("31-waechter-dashboard"):
                b.go(f"{base}/")
                b.shot("31-waechter-dashboard", "#dash-watch", pad=4)
        if want("19-einstellungen"):
            b.go(f"{base}/settings")
            b.shot("19-einstellungen", "main", pad=-2)
        if want("21-historie"):
            b.go(f"{base}/rules/history")
            b.shot("21-historie", "main", pad=-2)
        if want("22-simulation"):
            b.go(f"{base}/rules/simulate")
            b.js("(() => { const f = document.querySelector('main form'); if (f) f.requestSubmit(); })()")
            b.settle(2.0)
            b.shot("22-simulation", "main", pad=-2)
        if want("23-logs"):
            b.go(f"{base}/logs")
            b.settle(1.0)
            b.shot("23-logs", "main", pad=-2)
        if want("24-konto"):
            b.go(f"{base}/account")
            b.shot("24-konto", "main", pad=-2)
        if want("20-empfaenger"):
            # the reminder page as a reminder recipient sees it: new read-only login, random password
            recipient, pw = "it@your-company.com", secrets.token_urlsafe(12)
            b.go(f"{base}/users/new")
            post_form(b, "/users/new", {"username": recipient, "role": "readonly", "active": "on",
                                        "password": pw, "password2": pw})
            logout(b)
            login(b, base, recipient, pw)
            b.go(f"{base}/reminders")
            b.shot("20-empfaenger")
    finally:
        b.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="demo")
    ap.add_argument("--data", default=str(ROOT / "data" / "demo"), help="data directory of the demo")
    ap.add_argument("--only", default="", help="comma-separated picture names (without .jpg)")
    a = ap.parse_args()
    run(a.url.rstrip("/"), a.user, a.password, Path(a.data), {n.strip() for n in a.only.split(",") if n.strip()})


if __name__ == "__main__":
    main()
