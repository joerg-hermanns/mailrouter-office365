"""Create the template rules.xlsx (sheet 'Rules' + sheet 'Help').

    .venv/Scripts/python tools/create_rules_template.py [OUT.xlsx]        # default: rules.xlsx in the current dir

Prerequisite: openpyxl (in the project requirements). Writes only OUT.xlsx (overwritten): a header row with a hint
per column (cell comments), five example rules, drop-down lists for the fixed values and a help sheet. The file is
an import template for Rules → Import in the web UI, and tools/demo_server.py copies the project's rules.xlsx into a
new demo. It covers the classic columns only – newer rule fields (sub-rules, search regex, flags, executor …) are
edited in the web UI.
"""
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

# (column title, column width, hint shown as cell comment) – the titles are the names the importer recognizes
HEADERS = [
    ("Active", 8, "yes / no – only active rules are evaluated"),
    ("Priority", 10, "Lower number = evaluated first. The first matching rule wins."),
    ("Rule name", 24, "Free text, shown in the log, Teams messages and status"),
    ("Senders", 30, "Separate several with ;. Examples: max@company.com ; *@supplier.com ; @company.com ; re:^invoice.*@ ; * (= everyone)"),
    ("Keywords", 30, "Separate several with ;. Case-insensitive. re:Invoice\\s+\\d+ for regular expressions. Empty = any"),
    ("Search in", 14, "subject / body / subject+body"),
    ("Keyword logic", 14, "ANY = at least one keyword, ALL = all keywords must occur"),
    ("Inbox tab", 12, "any / focused / other – only relevant if Focused Inbox is enabled"),
    ("Actions", 18, "send_mail, forward, reply, teams, webhook, messagerouter, executor, delete. Several with ; – all must succeed. Empty = only file the mail"),
    ("Recipients", 28, "For send_mail / forward. Several with ;"),
    ("Subject", 30, "For send_mail (required) and teams (title). Placeholders: {subject} {sender} {sender_name} {received} {rule} {mailbox}"),
    ("Message", 40, "Text for send_mail / reply / teams / comment when forwarding. Placeholders: also {preview} {body} {link}"),
    ("Teams webhook", 22, "Name from Settings → Teams channels, or the complete Workflows URL"),
    ("Webhook URL", 22, "Name from Settings → Other webhooks, or the complete URL"),
    ("Target folder", 28, "Folder after successful actions, e.g. Inbox/Done/Invoices – created if missing. Not used with 'delete'"),
    ("Error folder", 22, "Optional – otherwise the error folder from the settings"),
    ("Mailbox", 26, "REQUIRED: the one mailbox this rule is applied to (configured under Settings → Mailboxes). "
                    "Several separated with ; are imported as one rule per mailbox. "
                    "When importing, rules without a mailbox can be assigned one."),
    ("Delete mode", 14, "Only for action 'delete': trash (Deleted Items, recoverable) or permanent"),
    ("Extra JSON", 28, 'Optional, e.g. {"cc": ["boss@company.com"], "html": true} or {"method": "PUT", "headers": {"X-Key": "abc"}}'),
]

# columns: Active, Priority, Name, Senders, Keywords, Search in, Logic, Tab, Actions, Recipients, Subject, Message,
#          Teams webhook, Webhook URL, Target folder, Error folder, Mailbox, Delete mode, Extra JSON
EXAMPLES = [
    ["yes", 5, "Delete status mails", "noreply@backup-example.com", "Status: OK; completed successfully",
     "subject", "ANY", "any", "delete", "", "", "", "", "", "", "", "", "trash", ""],
    ["yes", 10, "Supplier invoices", "*@supplier-example.com", "Invoice; Rechnung", "subject", "ANY", "any",
     "forward", "accounting@your-company.com", "", "Please check and book.", "", "",
     "Inbox/Done/Invoices", "", "", "", ""],
    ["yes", 20, "Outage alert to Teams", "monitoring@your-company.com", "outage; down; CRITICAL",
     "subject+body", "ANY", "any", "teams", "", "🚨 {subject}", "{preview}", "IT alerts", "",
     "Inbox/Done/Monitoring", "", "", "", ""],
    ["yes", 30, "Confirm order + Teams", "@customer-example.com", "order; order number",
     "subject+body", "ALL", "any", "reply; teams", "", "New order from {sender_name}",
     "Thank you for your order, we will get back to you shortly.", "Sales", "",
     "Inbox/Done/Orders", "", "", "", ""],
    ["no", 40, "Applications to ticket system", "*", "application", "subject", "ANY", "any", "webhook; send_mail",
     "hr@your-company.com", "Application received: {subject}", "From {sender_name} at {received}",
     "", "https://tickets.your-company.com/api/inbound", "Inbox/Done/Applications", "", "", "", ""],
]

# rows of the sheet 'Help': (column A, column B) – None in B = one-column text row
HELP = [
    ("How the table works", None),
    ("1. Each row in the sheet 'Rules' is one rule. Only rows with Active = yes are used.", None),
    ("2. Rules are evaluated by priority (ascending); the FIRST matching rule is executed.", None),
    ("3. Every rule belongs to exactly one mailbox (column 'Mailbox') and is only applied to mails in that mailbox.", None),
    ("4. A rule matches if mailbox AND sender AND keywords (AND inbox tab, if set) match. Empty column = no condition.", None),
    ("5. All actions of the rule run one after the other. All succeed: mail -> target folder (or deleted). Otherwise: error folder.", None),
    ("6. Mails no rule matches stay where they are (or go to the 'unmatched' folder from the settings).", None),
    ("7. Import this file in the web UI under Rules → Import. Columns with German names from earlier versions are accepted too.", None),
    ("", None),
    ("Editable columns: all in the sheet 'Rules' (yellow header). Hover over a header for hints.", None),
    ("", None),
    ("Actions", "Required columns"),
    ("send_mail – send a new mail", "Recipients, Subject, (Message)"),
    ("forward – forward the original incl. attachments", "Recipients, (Message as comment)"),
    ("reply – reply to the sender", "Message"),
    ("teams – post a card to a Teams channel", "Teams webhook, (Subject as title, Message)"),
    ("webhook – send the mail data as JSON to a URL", "Webhook URL, (Extra JSON: method, headers)"),
    ("messagerouter – Windows pop-up via the Message Router", "Recipients (UPN or @group), (Subject, Message); best set up in the web UI"),
    ("executor – run a program on a Windows or Linux server", "set it up in the web UI (rule form → Actions)"),
    ("(empty) – no action, just file the mail", "Target folder"),
    ("delete – delete the mail instead of moving it", "Delete mode (trash / permanent); no target folder"),
    ("", None),
    ("Placeholder", "Meaning"),
    ("{sender}", "sender e-mail address"),
    ("{sender_name}", "sender display name"),
    ("{subject}", "subject of the mail"),
    ("{received}", "time received (UTC)"),
    ("{preview}", "first ~250 characters of the body"),
    ("{body}", "complete body (plain text)"),
    ("{rule}", "name of the rule"),
    ("{mailbox}", "mailbox the mail arrived in"),
    ("{inbox_tab}", "focused / other"),
    ("{link}", "link to open the mail in Outlook on the web"),
]


MAILBOX_COL = [h[0] for h in HEADERS].index("Mailbox")
for _row in EXAMPLES:   # example mailboxes (adjust to your own)
    _row[MAILBOX_COL] = "support@your-company.com" if "order" in _row[2] else "inbox@your-company.com"


def build(path: Path) -> None:
    """Write the workbook to path (overwrites an existing file)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Rules"
    font = Font(name="Arial", size=10)
    head_font = Font(name="Arial", size=10, bold=True)
    head_fill = PatternFill("solid", start_color="FFF2CC")
    thin = Side(style="thin", color="BFBFBF")

    for col, (name, width, hint) in enumerate(HEADERS, start=1):
        c = ws.cell(row=1, column=col, value=name)
        c.font, c.fill = head_font, head_fill
        c.border = Border(bottom=Side(style="medium", color="7F7F7F"))
        c.alignment = Alignment(vertical="center")
        c.comment = Comment(hint, "MailRouter", width=320, height=110)
        ws.column_dimensions[c.column_letter].width = width

    for r, row in enumerate(EXAMPLES, start=2):
        assert len(row) == len(HEADERS), row
        for col, v in enumerate(row, start=1):
            c = ws.cell(row=r, column=col, value=v if v != "" else None)
            c.font = font
            c.alignment = Alignment(vertical="top", wrap_text=True)
            c.border = Border(bottom=thin)

    ws.freeze_panes = "D2"
    last_col = ws.cell(row=1, column=len(HEADERS)).column_letter
    ws.auto_filter.ref = f"A1:{last_col}200"

    # drop-down lists for the first 199 rule rows (column letters follow the order of HEADERS)
    for formula, col in (('"yes,no"', "A"), ('"subject,body,subject+body"', "F"), ('"ANY,ALL"', "G"),
                         ('"any,focused,other"', "H"), ('"trash,permanent"', "R")):
        dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        dv.add(f"{col}2:{col}200")
        ws.add_data_validation(dv)
    dv_prio = DataValidation(type="whole", operator="between", formula1="0", formula2="100000", allow_blank=True)
    dv_prio.add("B2:B200")
    ws.add_data_validation(dv_prio)

    help_ws = wb.create_sheet("Help")
    help_ws.column_dimensions["A"].width = 60
    help_ws.column_dimensions["B"].width = 45
    for r, (a, b) in enumerate(HELP, start=1):
        bold = r == 1 or a in ("Actions", "Placeholder")
        help_ws.cell(row=r, column=1, value=a or None).font = Font(name="Arial", size=12 if r == 1 else 10, bold=bold)
        if b:
            help_ws.cell(row=r, column=2, value=b).font = Font(name="Arial", size=10, bold=bold)
    wb.save(path)


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "rules.xlsx")
    build(out)
    print(f"Template written: {out}")
