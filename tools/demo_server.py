"""Demo mode: starts the web UI with simulated mailboxes (no Microsoft 365 needed).

    .venv/Scripts/python tools/demo_server.py [DATA_DIR]       # then http://localhost:8080, admin / demo

DATA_DIR defaults to /tmp/mailrouter-demo (on Windows: \\tmp\\mailrouter-demo on the current drive); the user guide
screenshots and .claude/launch.json use data/demo. Environment: PORT (default 8080), MAILROUTER_WEB_PASSWORD
(password of the built-in admin login, default "demo"). Prerequisite: the project's virtualenv with its requirements.

Writes into DATA_DIR: config.yaml (overwritten on every start – two demo mailboxes, Teams channel names),
rules.xlsx (copied from the project root once, as long as there is no rules.json yet, so the app imports it),
folder_cleanup.json (sample clean-up jobs, once) and dedup.json (sample deduplication entries, once). Everything else (rules.json, reminders, users …) is created by the
app itself as usual.

How it works: DemoGraph replaces GraphClient (every run "receives" 1–4 random sample mails, send_mail fails at
random to show error handling) and DemoSession replaces the HTTP session of the Teams / webhook actions; then the
normal command line "serve" is started. Folders listed in DATA_DIR/new_folders.txt appear as if created in Outlook.
"""
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mailrouter import graph as graph_mod  # noqa: E402
from mailrouter.graph import WELL_KNOWN, GraphError  # noqa: E402

# 4.5: the support mailbox is a German one – its well-known folders have German names ("Posteingang" …), so the
# folder pickers show the real names; paths are stored internally with the English name (see resolve_folder)
GERMAN = {"inbox": "Posteingang", "archive": "Archiv", "sentitems": "Gesendete Elemente",
          "deleteditems": "Gelöschte Elemente", "junkemail": "Junk-E-Mail", "drafts": "Entwürfe"}
ENGLISH = {"inbox": "Inbox", "archive": "Archive", "sentitems": "Sent Items", "deleteditems": "Deleted Items",
           "junkemail": "Junk Email", "drafts": "Drafts"}

# (sender address, sender name, subject, body, inbox tab) – match the example rules of rules.xlsx
SAMPLES = [
    ("invoice@supplier-example.com", "Supplier Example Ltd", "Invoice INV-2026-1187", "Please find our invoice attached.", "focused"),
    ("monitoring@your-company.com", "Monitoring", "CRITICAL: server srv-db01 down", "Ping timeout for 3 minutes.", "focused"),
    ("purchasing@customer-example.com", "Customer Example Inc", "Order 4471", "We hereby order … order number 4471", "focused"),
    ("newsletter@shop.com", "Shop", "Your weekly deals", "This week only …", "other"),
    ("max@partner.com", "Max Partner", "Meeting next week?", "Hi, does Tuesday work?", "focused"),
    ("noreply@backup-example.com", "Backup", "Status: OK – backup completed successfully", "All good.", "other"),
    ("noreply@backup-example.com", "Backup", "Status: OK – backup completed successfully", "All good.", "other"),
]


class DemoGraph:
    """Replaces GraphClient – creates a few new mails in every run.

    Keeps the mails of one mailbox in memory (lost on restart): msgs = {id: Graph message}, folder = {id: folder
    path}. Folder ids are simply the paths. for_mailbox() returns one instance per further mailbox. Only the methods
    the worker and the web UI call are implemented, with the same signatures as GraphClient.
    """

    def __init__(self, *a, **kw):
        self.mailbox = "inbox@your-company.com"
        self.msgs, self.folder, self.n = {}, {}, 0
        self._boxes = {}
        # two "problem" mails: Graph 'from' holds an Exchange-internal address (X500) / no address at all
        x500 = "/O=EXCHANGELABS/OU=EXCHANGE ADMINISTRATIVE GROUP (FYDIBOHF23SPDLT)/CN=RECIPIENTS/CN=7F3A-BACKUPSRV"
        mid = self._add("", "Backup Server", "Nightly job finished", "OK", "other", datetime.now(timezone.utc))
        self.msgs[mid]["from"] = {"emailAddress": {"name": "Backup Server", "address": x500}}
        self.headers = {mid: []}
        mid = self._add("", "Scanner", "Scan from MFP-2", "PDF attached", "focused", datetime.now(timezone.utc))
        self.msgs[mid]["from"] = {"emailAddress": {"name": "Scanner"}}
        self.headers[mid] = [{"name": "From", "value": "Scanner <scan@mfp-2.your-company.com>"},
                             {"name": "Return-Path", "value": "<scan@mfp-2.your-company.com>"}]
        # a few older mails (before the start date) in the Other tab – visible on the inbox check page
        for i, (addr, name, subj, body, _tab) in enumerate(SAMPLES[3:6]):
            self._add(addr, name, subj, body, "other", datetime.now(timezone.utc) - timedelta(days=10 + i))
        # 4.4: repeated status mails from the last two days – something for the deduplicator (page Deduplicate)
        if self.mailbox.startswith("inbox"):
            now = datetime.now(timezone.utc)
            for i in range(9):
                t = now - timedelta(hours=2 + i * 4, minutes=7 * i)
                self._add("alerts@nas-example.com", "NAS Monitor", f"Backup job {4711 + i} failed at {t:%H:%M}",
                          f"Job Nightly-SQL on srv-db01 failed at {t:%Y-%m-%d %H:%M:%S}. Error 0x8007000{i % 3}.\n"
                          f"Details: https://nas.example/jobs/{4711 + i}", "focused", t)
            for i in range(5):
                t = now - timedelta(hours=3 + i * 6)
                self._add("alerts@nas-example.com", "NAS Monitor", f"Disk space low on srv-file01: {91 + i} % used",
                          f"Volume D: on srv-file01 has only {9 - i} % free space ({120 - 10 * i} GB).", "focused", t)
            for srv, h in (("A", 5), ("B", 6), ("A", 9)):
                self._add("alerts@nas-example.com", "NAS Monitor", f"CRITICAL: Server {srv} down",
                          f"Ping timeout for server {srv} since 3 minutes.", "focused", now - timedelta(hours=h))
            # 4.7: repeated mails in a subfolder (option "include all subfolders") – already filed by a rule
            for i in range(4):
                t = now - timedelta(hours=1 + i * 3)
                mid = self._add("monitoring@your-company.com", "Monitoring", f"Certificate expires in {30 - i} days",
                                f"The certificate of portal.example expires on {t:%Y-%m-%d}.", "focused", t)
                self.folder[mid] = "Inbox/Done/Monitoring"

    def secret_expiry(self, client_id, client_secret):
        """Dashboard (3.22): the demo secret expires in 21 days – shows the warning banner."""
        end = (datetime.now(timezone.utc) + timedelta(days=21)).isoformat(timespec="seconds")
        return {"expires": end, "name": "MailRouter demo", "matched": True, "app": "MailRouter"}

    def _add(self, addr, name, subj, body, tab, received):
        self.n += 1
        mid = f"demo-{self.mailbox.split('@')[0]}-{self.n}"
        self.msgs[mid] = {"id": mid, "subject": subj, "from": {"emailAddress": {"address": addr, "name": name}},
                          "body": {"content": body}, "bodyPreview": body, "inferenceClassification": tab,
                          "receivedDateTime": received.strftime("%Y-%m-%dT%H:%M:%SZ"),
                          "webLink": "https://outlook.office.com/", "internetMessageId": f"<{mid}@demo>"}
        self.folder[mid] = "Inbox"
        return mid

    def for_mailbox(self, mailbox):
        if mailbox.lower() == self.mailbox.lower():
            return self
        if mailbox not in self._boxes:
            b = DemoGraph()
            b.mailbox = mailbox
            self._boxes[mailbox] = b
        return self._boxes[mailbox]

    def resolve_folder(self, path, create=False):
        first, sep, rest = path.strip().strip("/").partition("/")       # "Posteingang/X" and "Inbox/X" -> "Inbox/X"
        wk = WELL_KNOWN.get(first.lower())
        return f"{ENGLISH[wk]}{sep}{rest}" if wk else path.strip().strip("/")

    def well_known_names(self):
        return dict(GERMAN if self.mailbox.startswith("support") else ENGLISH)

    extra_folders: list = []   # unused – folders "created in Outlook" later come from $DEMO_DIR/new_folders.txt

    def list_folder_paths(self, max_depth=50):
        if self.mailbox.startswith("support"):
            paths = ["Archiv", "Posteingang", "Posteingang/Done", "Posteingang/Done/Orders", "Posteingang/No rule",
                     "Posteingang/Tickets", "Posteingang/Tickets/Closed", "Gesendete Elemente"]
        else:
            paths = ["Archive", "Inbox", "Inbox/Done", "Inbox/Done/Invoices", "Inbox/Done/Invoices/2026",
                     "Inbox/Done/Invoices/2026/Q4", "Inbox/Done/Invoices/2026/Q4/Supplier A",
                     "Inbox/Done/Monitoring", "Inbox/Duplicates", "Inbox/MailRouter-Errors"]
            extra = Path(os.environ.get("DEMO_DIR", "/tmp")) / "new_folders.txt"
            if extra.exists():
                paths += [p.strip() for p in extra.read_text().splitlines() if p.strip()]
        return sorted([p for p in paths if p.count("/") < max_depth], key=str.lower)

    def list_message_ids(self, folder_id, since):
        # every poll "receives" 1–4 new random sample mails, then lists the folder like Graph would
        for _ in range(random.randint(1, 4)):
            addr, name, subj, body, tab = random.choice(SAMPLES)
            self._add(addr, name, subj, body, tab, datetime.now(timezone.utc))
        return [{"id": i} for i, f in self.folder.items()
                if f == folder_id and (since is None or self.msgs[i]["receivedDateTime"] >= since)]

    def list_recent(self, folder_id, top=50):
        ids = [i for i, f in self.folder.items() if f == folder_id]
        return sorted((self.msgs[i] for i in ids), key=lambda m: m["receivedDateTime"], reverse=True)[:top]

    def get_message(self, mid):
        return self.msgs[mid]

    def get_headers(self, mid):
        default = [{"name": "From", "value": f"{self.msgs[mid]['from']['emailAddress'].get('name', '')} "
                                            f"<{self.msgs[mid]['from']['emailAddress'].get('address', '')}>"}]
        return getattr(self, "headers", {}).get(mid, default)

    def get_sender_details(self, mid):
        return {**self.msgs[mid], "sender": self.msgs[mid]["from"], "replyTo": [],
                "internetMessageHeaders": self.get_headers(mid)}

    def move_message(self, mid, dest):
        self.folder[mid] = dest

    def update_message(self, mid, changes):
        self.msgs[mid].update(changes)

    def list_attachment_names(self, mid):
        return ["invoice.pdf"] if self.msgs[mid].get("hasAttachments") else []

    def delete_message(self, mid):
        self.folder[mid] = "deleteditems"

    def permanent_delete_message(self, mid):
        self.folder[mid] = "purged"

    # folder clean-up (demo: every folder holds a few hundred old mails)
    def list_subfolder_ids(self, folder_id):
        paths = [self.resolve_folder(p) for p in self.list_folder_paths()]
        return [p for p in paths if p.lower().startswith(folder_id.lower() + "/")]

    def list_messages_before(self, folder_id, before_iso):
        gone = getattr(self, "_purged", set())
        rnd = random.Random(folder_id)
        for i in range(rnd.randint(0, 400)):
            mid = f"old-{folder_id}-{i}"
            if mid not in gone:
                yield {"id": mid, "receivedDateTime": before_iso}

    def delete_messages(self, ids, permanent=False):
        if not hasattr(self, "_purged"):
            self._purged = set()
        self._purged.update(ids)
        return len(ids), []

    # deduplicator (4.4)
    def list_subfolders(self, folder_id, max_depth=50):
        out = []
        for p in self.list_folder_paths():
            real = self.resolve_folder(p)
            if real.lower().startswith(folder_id.lower() + "/"):
                out.append((real, real[len(folder_id) + 1:]))
        return out

    def list_messages_since(self, folder_id, since_iso):
        ids = [i for i, f in self.folder.items() if f == folder_id and self.msgs[i]["receivedDateTime"] >= since_iso]
        return sorted((self.msgs[i] for i in ids), key=lambda m: m["receivedDateTime"], reverse=True)

    def move_messages(self, ids, dest):
        for mid in ids:
            self.folder[mid] = dest
        return len(ids), []

    def send_mail(self, *a, **kw):
        # every 4th mail fails on average – so the demo shows error folders, failed reminders and retries
        if random.random() < 0.25:
            raise GraphError("ErrorSendAsDenied: no permission (simulated)", 403)

    def forward_message(self, *a, **kw):
        pass

    def reply_message(self, *a, **kw):
        pass


class DemoSession:
    """Replaces requests.Session of the Teams / webhook actions: no network, every 5th call fails on average."""

    def post(self, *a, **kw):
        return type("R", (), {"status_code": 202 if random.random() > 0.2 else 500, "text": "simulated"})()

    request = post


def main():
    """Write the demo configuration and sample data, patch the Graph client / HTTP session, start "serve"."""
    data = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/mailrouter-demo")
    data.mkdir(parents=True, exist_ok=True)
    os.environ["DEMO_DIR"] = str(data)
    (data / "config.yaml").write_text(
        "graph: {tenant_id: demo-tenant, client_id: demo-client, client_secret: demo}\n"
        "mailboxes: [inbox@your-company.com, {address: support@your-company.com, unmatched: Inbox/No rule}]\n"
        "rules_file: rules.json\npoll_interval_seconds: 60\n"
        "folders: {source: Inbox, error: Inbox/MailRouter-Errors}\n"
        "teams_webhooks: {IT alerts: 'https://example.invalid/it', Sales: 'https://example.invalid/sales'}\n",
        encoding="utf-8")
    xlsx = Path(__file__).resolve().parents[1] / "rules.xlsx"
    if xlsx.exists() and not (data / "rules.json").exists():
        (data / "rules.xlsx").write_bytes(xlsx.read_bytes())
    if not (data / "folder_cleanup.json").exists():
        from mailrouter import cleanup as fc
        fc.save(data / "folder_cleanup.json", {"run_hour": 3, "entries": [
            {**fc.new_entry(), "active": True, "mailbox": "inbox@your-company.com", "folder": "Inbox/Done/Monitoring", "days": 30},
            {**fc.new_entry(), "active": True, "mailbox": "inbox@your-company.com", "folder": "Inbox/Done/Invoices", "days": 3650,
             "subfolders": True, "mode": "permanent"},
            {**fc.new_entry(), "active": True, "mailbox": "support@your-company.com", "folder": "Inbox/Tickets/Closed", "days": 180,
             "active": False}]})
    if not (data / "dedup.json").exists():
        from mailrouter import dedup as dd
        dd.save(data / "dedup.json", {"entries": [
            {**dd.new_entry(), "no": 10, "mailbox": "inbox@your-company.com", "folder": "Inbox", "keep": 1},
            {**dd.new_entry(), "no": 10, "mailbox": "support@your-company.com", "folder": "Inbox/Tickets",
             "target": "Inbox/Tickets/Duplicates", "similarity": 95, "keep": 2, "days": 3, "interval": 60,
             "active": False}]})
    os.environ.setdefault("MAILROUTER_WEB_PASSWORD", "demo")
    # patch every place that already imported the real classes by name
    graph_mod.GraphClient = DemoGraph
    import mailrouter.worker as worker_mod
    worker_mod.GraphClient = DemoGraph
    import mailrouter.processor as proc_mod
    proc_mod.requests.Session = DemoSession
    from mailrouter.__main__ import main as cli
    sys.exit(cli(["-c", str(data / "config.yaml"), "serve", "--port", os.environ.get("PORT", "8080")]))


if __name__ == "__main__":
    main()
