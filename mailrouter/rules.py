"""Load, validate, store and match rules.

The canonical format is a JSON file maintained by the web UI. Excel (.xlsx) and CSV can be
imported/exported. Values written by earlier German versions (action names, column headers,
'Betreff', 'EINE', 'papierkorb', …) are still accepted and translated on load.

Two representations of a rule
-----------------------------
1. The *entry* – a plain dict, exactly what is stored in rules.json ({"version": 4, "rules": [entry, …]}), edited by
   the web form (web/…) and written by import/export. new_entry() shows every key with its default; the most
   important ones:
     id, active, priority (= rule number, counted per mailbox), name, mailbox (exactly one, lower case),
     mode ("simple" / "detailed"),
     simple mode:   senders, keywords, search_in, keyword_logic, attachment, attachment_names
     detailed mode: condition (tree of groups and sub-rules, see "detailed rules" below)
     both:          inbox_tab, newsletter_only, days / time_from / time_to,
                    search_regex (+ search_regex_id = regex from the library, search_regex_in),
     actions + their settings: "<action>_<field>" texts (ACTION_TEXT_FIELDS), teams_webhook, webhook_url,
                    executor…, messagerouter…, extra (Extra JSON), limits (rate limits per action),
     final step:    target_folder (+ mark_read, categories, flag, flag_days, importance) or delete + delete_mode,
                    error_folder.
   An entry may be invalid; normalize_entry() only brings the values into shape, entry_to_rule() validates.
2. The *Rule* – the compiled, validated form used by processor.Processor (dataclass below). Only active, valid
   entries become a Rule; build_ruleset() returns them sorted by (priority, position) together with the problems
   of the others (RuleSet.errors / entry_errors, shown in the web UI and the log).

Matching (Rule.matches, RuleSet.first_match)
--------------------------------------------
The rules are tried in order of their number; the FIRST rule that matches wins, later ones are not looked at.
A rule matches if, in this order (cheap checks first, Graph requests last):
  mailbox of the rule = mailbox of the mail -> Focused/Other tab -> weekday and time window of the received time ->
  simple: senders AND keywords AND attachments  /  detailed: the condition tree ->
  "newsletter only" (may need the internet headers: one more Graph request).
Inside a list of senders any one pattern is enough; keywords are combined with ANY (OR) or ALL (AND).
Patterns: "re:…" is a regular expression, * ? [ are wildcards, "@domain" includes subdomains, "name:…" matches the
display name. Value keywords ({name}=value) compare a value found by the search regex (see below).

Search regex
------------
An optional regular expression per rule (at most SEARCH_REGEX_MAX characters) that runs on the body, the subject or
both (search_regex_in). Its named groups (?P<name>…) become the placeholders {regex-name} in the action texts
(templating.context_for) and can be compared by value keywords. Only administrators may write regexes – that is why
'Extra JSON' cannot set them (EXTRA_IGNORED); a library regex (search_regex_id) is resolved to its current pattern
when the rules are loaded. Patterns that can stall the worker are refused on save (entry_regex_risks / regexguard).

Rate limits
-----------
"At most <max> per <minutes> minutes" per rule and action (LIMITED_ACTIONS); processor._limit_reached checks them.
"""
from __future__ import annotations

import csv
import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import numbering
from . import saferegex

log = logging.getLogger(__name__)

# ================================================ field names, labels and allowed values
# Table column header -> field of the canonical format (case-insensitive; German headers still accepted)
COLUMNS = {
    "active": "active", "aktiv": "active",
    "priority": "priority", "priorität": "priority", "prioritaet": "priority",
    "rule name": "name", "name": "name", "regelname": "name",
    "note": "note", "notes": "note", "remark": "note", "comment": "note", "bemerkung": "note", "notiz": "note",
    "senders": "senders", "sender": "senders", "absender": "senders",
    "keywords": "keywords", "stichworte": "keywords",
    "search in": "search_in", "suchen_in": "search_in",
    "keyword logic": "keyword_logic", "stichwort_logik": "keyword_logic",
    "actions": "actions", "aktionen": "actions",
    "recipients": "recipients", "empfänger": "recipients", "empfaenger": "recipients",
    "subject": "subject", "betreff": "subject",
    "message": "message", "nachricht": "message",
    "teams webhook": "teams_webhook", "teams_webhook": "teams_webhook",
    "webhook url": "webhook_url", "webhook_url": "webhook_url",
    "executor": "executor", "executor command": "executor_command", "executor_command": "executor_command",
    "executor ignore errors": "executor_ignore_errors", "executor_ignore_errors": "executor_ignore_errors",
    "messagerouter severity": "messagerouter_severity", "messagerouter_severity": "messagerouter_severity",
    "messagerouter timeout": "messagerouter_timeout", "messagerouter_timeout": "messagerouter_timeout",
    "target folder": "target_folder", "zielordner": "target_folder",
    "error folder": "error_folder", "fehlerordner": "error_folder",
    "mailbox": "mailbox", "mailboxes": "mailbox", "postfächer": "mailbox", "postfaecher": "mailbox", "postfach": "mailbox",
    "delete mode": "delete_mode", "löschmodus": "delete_mode", "loeschmodus": "delete_mode",
    "inbox tab": "inbox_tab",
    "newsletter only": "newsletter_only", "only newsletter": "newsletter_only", "nur newsletter": "newsletter_only",
    "mark read": "mark_read", "mark as read": "mark_read", "als gelesen markieren": "mark_read",
    "attachment": "attachment", "attachment names": "attachment_names", "weekdays": "days", "days": "days",
    "time from": "time_from", "time to": "time_to", "categories": "categories", "flag": "flag",
    "flag days": "flag_days", "importance": "importance",
    "extra json": "extra", "extra_json": "extra",
    "search regex": "search_regex", "search_regex": "search_regex",
    "search regex in": "search_regex_in", "search_regex_in": "search_regex_in",
    "search regex id": "search_regex_id", "search_regex_id": "search_regex_id",
    "limits": "limits", "watch": "watch",
}
# 3.20: every action has its own recipients / subject / message (before, one field was shared by all actions).
# Stored as "<action>_<field>", e.g. teams_message; the action gets them under the generic name (params_for).
ACTION_TEXT_FIELDS = {"send_mail": ("recipients", "subject", "message"), "forward": ("recipients", "message"),
                      "reply": ("message",), "teams": ("subject", "message"), "webhook": ("message",),
                      "executor": ("message",), "messagerouter": ("recipients", "subject", "message")}
SHARED_TEXT_FIELDS = ("recipients", "subject", "message")          # the former shared fields (old files, imports)
ACTION_TEXT_KEYS = [f"{a}_{f}" for a, fs in ACTION_TEXT_FIELDS.items() for f in fs]
# 4.14: the default texts of these fields live in text_defaults.py (editable under Settings → Default texts)

for _a, _fs in ACTION_TEXT_FIELDS.items():
    for _f in _fs:
        COLUMNS[f"{_a} {_f}"] = COLUMNS[f"{_a}_{_f}"] = f"{_a}_{_f}"

NOTE_MAX = 2000           # 4.16: characters of the note of a rule

# Excel export: field -> column header
HEADERS = {
    "active": "Active", "priority": "Priority", "name": "Rule name", "note": "Note", "senders": "Senders",
    "keywords": "Keywords", "search_in": "Search in", "keyword_logic": "Keyword logic",
    "inbox_tab": "Inbox tab", "actions": "Actions",
    **{f"{a}_{f}": f"{a} {f}" for a, fs in ACTION_TEXT_FIELDS.items() for f in fs},
    "teams_webhook": "Teams webhook", "webhook_url": "Webhook URL",
    "executor": "Executor", "executor_command": "Executor command",
    "executor_ignore_errors": "Executor ignore errors",
    "messagerouter_severity": "messagerouter severity", "messagerouter_timeout": "messagerouter timeout",
    "target_folder": "Target folder", "error_folder": "Error folder", "mailbox": "Mailbox",
    "delete_mode": "Delete mode", "extra": "Extra JSON", "search_regex": "Search regex",
    "search_regex_id": "Search regex id", "search_regex_in": "Search regex in", "limits": "Limits",
    "watch": "Watch",
}

# cell / form values that count as "switched on" (Excel and CSV only have text)
TRUE_VALUES = {"yes", "y", "x", "1", "true", "on", "active", "ja", "j", "wahr", "aktiv"}

# entry value of "search in" -> the MailView fields whose text the keywords are searched in
SEARCH_IN = {"subject": ("subject",), "body": ("body",), "subject+body": ("subject", "body")}
SEARCH_IN_ALIASES = {"": "subject+body", "both": "subject+body", "betreff": "subject", "text": "body",
                     "betreff+text": "subject+body", "beides": "subject+body"}
SEARCH_IN_LABELS = {"subject+body": "Subject and body", "subject": "Subject only", "body": "Body only"}
# Rate limits per rule and action: "at most <max> per <minutes> minutes". Moving / deleting and the hit counter are
# never limited – a limited action is skipped (warning in the log) and the mail goes on as if it had succeeded.
LIMITED_ACTIONS = ("send_mail", "forward", "reply", "teams", "webhook", "executor", "messagerouter")
LIMIT_MAX_MIN, LIMIT_MAX_MAX, LIMIT_MAX_DEFAULT = 1, 10000, 10
LIMIT_MINUTES_MIN, LIMIT_MINUTES_MAX, LIMIT_MINUTES_DEFAULT = 1, 10080, 60          # up to 7 days

SEARCH_REGEX_MAX = 4096          # characters; line breaks typed in the (multi-line) field are removed

# where the search regex looks – default "body" (as before 3.15.0); "subject+body" = subject, line break, body
SEARCH_REGEX_IN_LABELS = {"body": "Body", "subject": "Subject", "subject+body": "Subject + body"}

KEYWORD_LOGIC = {"ANY": "at least one keyword (OR)", "ALL": "all keywords (AND)"}
KEYWORD_LOGIC_ALIASES = {"EINE": "ANY", "ALLE": "ALL", "OR": "ANY", "AND": "ALL"}

INBOX_TABS = {"any": "Focused and Other", "focused": "Focused only", "other": "Other only"}
RULE_MODES = {"simple": "Simple", "detailed": "Detailed"}
INBOX_TAB_ALIASES = {"": "any", "alle": "any", "beide": "any", "relevant": "focused", "sonstige": "other"}

# attachments (simple rules and the sub-rules of detailed rules)
ATTACHMENT = {"any": "with or without attachments", "yes": "only with attachments", "no": "only without attachments"}
# time condition (whole rule): weekdays and a time window of the received time, local time
WEEKDAYS = {"mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu", "fri": "Fri", "sat": "Sat", "sun": "Sun"}
# what happens to the mail when it is moved to the target folder
IMPORTANCE = {"": "unchanged", "low": "low", "normal": "normal", "high": "high"}
FLAGS = {"": "unchanged", "flagged": "flag (no due date)", "due": "flag with due date"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DELETE_ACTION = "delete"          # a "terminal" action: done by the processor's final step instead of moving
DELETE_MODES = {"trash": "Move to Deleted Items (recoverable)",
                "permanent": "Delete permanently (not recoverable)"}
DELETE_MODE_ALIASES = {"": "trash", "papierkorb": "trash", "endgültig": "permanent", "endgueltig": "permanent"}

LEGACY_MOVE = "move"   # the former action "only move" – removed in 4.3.0, a rule without action does the same


def actions_text(actions: list[str]) -> str:
    """The actions of a rule for log lines and the CLI – "no action" for a rule that only files the mail."""
    return ", ".join(actions) or "no action"


ACTION_ALIASES = {
    "mail": "send_mail", "weiterleiten": "forward", "antworten": "reply",
    "verschieben": "move", "löschen": DELETE_ACTION, "loeschen": DELETE_ACTION,
}
# German keys in 'Extra JSON' from earlier versions
EXTRA_ALIASES = {"absender": "from", "allen_antworten": "reply_all", "link_anzeigen": "show_link",
                 "methode": "method", "header": "headers"}
# never taken from 'Extra JSON': the search regex has its own field (only administrators write regexes)
EXTRA_IGNORED = frozenset({"search_regex", "search_regex_id", "search_regex_in"})


# ================================================ helpers for entries (regex risks, Extra JSON, lists)
def entry_regex_risks(entry: dict) -> list[str]:
    """Patterns of the rule that can stall the worker (see regexguard) – refused when a rule is saved or imported.
    Rules saved before keep running; they are only checked again when they are changed.

    Collects every "re:" sender / attachment-name / keyword pattern (simple rule or all sub-rules of a detailed
    rule), the regex of value keywords ({name}=re:…) and the rule's own search regex. A regex from the library
    (search_regex_id) is skipped – the library checks its patterns itself (search_regexes). Returns one
    "'<pattern label>': <reason>" text per risky pattern."""
    from .regexguard import regex_risk
    found: list[tuple[str, str]] = []          # (label shown to the user, pattern to check)

    def collect(senders, keywords, names):
        for p in list(senders) + list(names):
            if p.lower().startswith("re:"):
                found.append((p, p[3:]))
        for k in keywords:
            v = parse_value_keyword(k)
            if v is not None:
                if v.mode == "re":
                    found.append((k, v.value))
            elif k.lower().startswith("re:"):
                found.append((k, k[3:]))

    if entry.get("mode") == "detailed":
        for n in condition_leaves(entry.get("condition")):
            collect(n.get("senders") or [], n.get("keywords") or [], n.get("attachment_names") or [])
    else:
        collect(entry.get("senders") or [], entry.get("keywords") or [], entry.get("attachment_names") or [])
    if entry.get("search_regex") and not entry.get("search_regex_id"):
        found.append(("search regex", entry["search_regex"]))
    problems = []
    for label, pattern in found:
        why = regex_risk(pattern)
        if why:
            problems.append(f"'{label}': {why}")
    return problems


def extra_dict(entry: dict | None) -> dict:
    """'Extra JSON' of an entry as a dict (German keys of earlier versions translated); invalid -> {}."""
    raw = (entry or {}).get("extra") or {}
    if not isinstance(raw, dict):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
        if not isinstance(raw, dict):
            return {}
    return {EXTRA_ALIASES.get(k, k): v for k, v in raw.items()}


def split_list(value: Any) -> list[str]:
    """A list from a JSON list or a text with ";" / line breaks between the items; empty items are dropped."""
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in re.split(r"[;\n]", str(value or "")) if p.strip()]


def split_keywords(value: Any) -> list[str]:
    """Like split_list, but a ";" inside double quotes does not split (3.26: {name}="Muster; Anna").
    Unbalanced quotes: split as before."""
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    text, out, cur, quoted = str(value or ""), [], [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if ch in ";\n" and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if quoted:
        return split_list(text)
    out.append("".join(cur))
    return [p.strip() for p in out if p.strip()]


# ================================================ value keywords
# 3.26: keywords that compare a value found by the rule's search regex, e.g. {username}=Hermanns
#   {name}=value     equal (not case-sensitive, spaces at both ends ignored, inner spaces count as one)
#   {name}!=value    not equal
#   {name}=*mann*    with * / ? (unquoted): wildcards
#   {name}="a; *b"   in double quotes: taken literally ("" = one quote character)
#   {name}=re:^\d+$  regular expression on the value
#   {name}=          empty (the regex found nothing)    {name}!=  found something
# name: a named group of the search regex (username or regex-username)
# A value keyword is never searched as text in the mail; a "re:" pattern of a value keyword is applied to the
# normalized (lower case, single spaces) value, not to the mail text.
SEARCHREGEX_RE = re.compile(r"\{searchregex\d+(?::\d+)?\}", re.IGNORECASE)     # removed in 3.27, only to report it
VALUE_KEYWORD = re.compile(r"^\{\s*([A-Za-z_][\w-]*)\s*\}\s*(!?=)(.*)$", re.S)


@dataclass(frozen=True)
class ValueKeyword:
    """A parsed value keyword: {name}=value or {name}!=value."""
    name: str
    negate: bool       # "!=": the keyword hits if the comparison fails
    mode: str          # exact / wild / re
    value: str


def parse_value_keyword(keyword: str) -> ValueKeyword | None:
    """The keyword as ValueKeyword – None if it is an ordinary keyword (text searched in the mail)."""
    m = VALUE_KEYWORD.match(keyword.strip())
    if not m:
        return None
    name, op, raw = m.group(1), m.group(2), m.group(3).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        mode, value = "exact", raw[1:-1].replace('""', '"')
    elif raw.lower().startswith("re:"):
        mode, value = "re", raw[3:]
    elif "*" in raw or "?" in raw:
        mode, value = "wild", raw
    else:
        mode, value = "exact", raw
    return ValueKeyword(name, op == "!=", mode, value)


def _norm_value(v: str) -> str:
    """Value for comparing: spaces at both ends removed, inner runs of white space as one space, case folded."""
    return " ".join(str(v or "").split()).casefold()


def value_keyword_hit(k: ValueKeyword, ctx: dict[str, str]) -> bool:
    """Does the value keyword hit? ctx = {regex-name: value} of the rule's search regex for this mail
    (Rule.regex_values); a name the regex did not find counts as empty. An invalid "re:" pattern counts as
    "does not match" (validation reports it on save)."""
    found = _norm_value(ctx.get(regex_key(k.name)) or "")
    if k.mode == "re":
        try:
            hit = saferegex.search(k.value, found, re.IGNORECASE) is not None
        except re.error:
            hit = False
    elif k.mode == "wild":
        hit = fnmatch.fnmatchcase(found, _norm_value(k.value))
    else:
        hit = found == _norm_value(k.value)
    return hit != k.negate


def regex_key(name: str) -> str:
    """Placeholder key of a name in a value keyword: regex-x stays, a bare group name gets the prefix."""
    n = name.lower()
    return n if n.startswith("regex-") else "regex-" + n


def value_keyword_problems(keywords: list[str], pattern: str, prefix: str = "") -> list[str]:
    """Value keywords need a search regex in the rule that defines the name (as a named group); their own "re:"
    pattern must compile. prefix: put before every problem (e.g. "sub-rule 2: ")."""
    problems = []
    for kw in keywords:
        k = parse_value_keyword(kw)
        if k is None:
            continue
        key = regex_key(k.name)
        if not pattern:
            problems.append(f"{prefix}keyword '{kw}' compares a value of the search regex – the rule has none")
            continue
        try:
            rx = re.compile(pattern)
        except re.error:
            continue                                     # reported for the search regex itself
        if key[6:] not in {g.lower() for g in rx.groupindex}:
            groups = ", ".join(rx.groupindex) or "none"
            problems.append(f"{prefix}keyword '{kw}': the search regex has no named group "
                            f"'{key[6:]}' (named groups: {groups})")
        if k.mode == "re":
            try:
                re.compile(k.value)
            except re.error as exc:
                problems.append(f"{prefix}keyword '{kw}': invalid regular expression: {exc}")
    return problems


# ===================================================================== model
@dataclass
class Rule:
    """A validated, active rule as the processor uses it (built from an entry by entry_to_rule).

    Differences to the entry: search_in is a tuple of MailView field names; condition is only set for detailed
    rules; days is empty for "every day"; delete_mode is only set if the rule deletes; limits only contains
    switched-on limits of chosen actions as (max, minutes); the action settings are split into `params` (shared:
    webhook URLs, executor, search regex, Extra JSON …) and `action_params` (each action's own texts)."""
    row: int                      # position in rules.json (from 1) or table row – tie-breaker and error messages
    name: str
    priority: int                 # the rule number: lower numbers are tried first
    senders: list[str]
    keywords: list[str]
    search_in: tuple[str, ...]
    keyword_logic: str            # "ANY" or "ALL"
    actions: list[str]
    target_folder: str
    error_folder: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    mailbox: str = ""                                    # the mailbox the rule applies to (required)
    delete_mode: str | None = None                       # set if the rule deletes the mail
    inbox_tab: str = "any"                               # any / focused / other
    newsletter_only: bool = False                        # only if the headers show a newsletter
    mark_read: bool = False                              # mark the mail as read when moving it to the target folder
    condition: dict | None = None                        # detailed rule: tree of sub-rules (else senders/keywords)
    attachment: str = "any"                              # simple rule: any / yes / no
    attachment_names: list[str] = field(default_factory=list)   # simple rule: file name patterns (imply "yes")
    days: list[str] = field(default_factory=list)        # weekdays (empty = every day) – received time, local
    time_from: str = ""                                  # HH:MM, empty = 00:00
    time_to: str = ""                                    # HH:MM, empty = 24:00; earlier than from = over midnight
    categories: list[str] = field(default_factory=list)  # Outlook categories added when moving
    flag: str = ""                                       # "" / flagged / due
    flag_days: int = 0                                   # due date = day of processing + n days
    importance: str = ""                                 # "" / low / normal / high
    limits: dict = field(default_factory=dict)           # action -> (max, minutes) – only switched-on limits
    action_params: dict = field(default_factory=dict)    # action -> its own recipients / subject / message
    watch: dict | None = None                            # 4.11: watch settings if switched on (see watch.py)

    def params_for(self, action: str) -> dict[str, Any]:
        """The parameters an action works with: the rule's, plus its own recipients / subject / message."""
        return {**self.params, **self.action_params.get(action, {})}

    @property
    def marks(self) -> bool:
        """Does the mail get changed (read, categories, flag, importance) before it is moved?"""
        return not self.deletes and bool(self.mark_read or self.categories or self.flag or self.importance)

    @property
    def deletes(self) -> bool:
        """Does the final step delete the mail (instead of moving it to the target folder)?"""
        return self.delete_mode is not None

    def applies_to(self, mailbox: str | None) -> bool:
        """mailbox=None means 'not known' (e.g. a test without mailbox) – then only sender/keywords count."""
        if mailbox is None:
            return True
        return mailbox.lower() == self.mailbox.lower()

    def matches(self, mail: "MailView", mailbox: str | None = None) -> bool:
        """Does the rule match the mail? Order: mailbox, inbox tab, time -> senders/keywords/attachments or the
        condition tree -> newsletter. Every step short-circuits, so the expensive ones (search regex, attachment
        names, headers – each may cost a Graph request) only run if everything before matched."""
        # newsletter check last: it may need the mail headers (one more Graph request per mail)
        if not (self.applies_to(mailbox) and self._tab_matches(mail)
                and time_matches(self.days, self.time_from, self.time_to, mail.received_local)):
            return False
        if self.condition is not None:                   # detailed: ((1 OR 2) AND (3 OR 4)) OR 5 …
            hit = evaluate_condition(self.condition, mail, self.regex_values)
        else:                                            # simple: senders, keywords, attachments
            hit = (self._sender_matches(mail.sender, mail.sender_name) and self._keywords_match(mail)
                   and attachments_match(self.attachment, self.attachment_names, mail))
        return hit and (not self.newsletter_only or mail.is_newsletter)

    def _tab_matches(self, mail: "MailView") -> bool:
        # a mail without Focused/Other classification (Focused Inbox switched off) matches every tab setting
        return self.inbox_tab == "any" or not mail.inbox_tab or mail.inbox_tab == self.inbox_tab

    def _sender_matches(self, sender: str, sender_name: str = "") -> bool:
        return sender_matches(self.senders, sender, sender_name)

    def _keywords_match(self, mail: "MailView") -> bool:
        return keywords_match(self.keywords, self.search_in, self.keyword_logic, mail, self.regex_values)

    def target_for(self, mail: "MailView") -> str:
        """Where the mail goes on success (4.15): the own target folder of the first matching sub-rule that has
        one, else the rule's target folder. Not used when the rule deletes the mail."""
        for leaf in condition_leaves(self.condition):
            if leaf.get("target_folder"):
                try:
                    if evaluate_condition(leaf, mail, self.regex_values):
                        return leaf["target_folder"]
                except Exception:  # noqa: BLE001 – fall back to the rule's folder
                    continue
        return self.target_folder

    def match_labels(self, mail: "MailView") -> list[str]:
        """The labels of the sub-rules that match this mail (4.13, {match_label}) – in sub-rule order, each once;
        [] for a simple rule or when no labelled sub-rule matches."""
        out: list[str] = []
        for leaf in condition_leaves(self.condition):
            name = str(leaf.get("label") or "")
            if name and name.lower() not in (x.lower() for x in out):
                try:
                    if evaluate_condition(leaf, mail, self.regex_values):
                        out.append(name)
                except Exception:  # noqa: BLE001 – a label must never break the processing
                    continue
        return out

    def regex_values(self, mail: "MailView") -> dict[str, str]:
        """The values of the rule's search regex for this mail ({regex-x}) – for value keywords."""
        pattern = str(self.params.get("search_regex") or "")
        if not pattern:
            return {}
        from .templating import search_context, search_text
        where = str(self.params.get("search_regex_in") or "body")
        # cached on the mail: several value keywords (and sub-rules) of one rule run the regex only once
        cache = mail.__dict__.setdefault("_regex_values", {})
        if (pattern, where) not in cache:
            cache[(pattern, where)] = search_context(pattern, search_text(mail, where))
        return cache[(pattern, where)]


def sender_matches(senders: list[str], sender: str, sender_name: str = "") -> bool:
    """Same patterns everywhere: simple rules and the sub-rules of detailed rules.

    One matching pattern is enough; no patterns = every sender. Patterns (not case-sensitive):
    "name:<display name>" (wildcards allowed), "re:<regex>" on the address, "*" = everyone,
    "@domain" (incl. subdomains), wildcards * ? [ on the address, otherwise the exact address."""
    if not senders:
        return True
    sender = sender.lower()
    for pattern in senders:
        p = pattern.lower()
        if p.startswith("name:"):  # match the display name, e.g. name:Backup Server or name:*Monitoring*
            needle = p[5:].strip()
            name = (sender_name or "").lower()
            if any(ch in needle for ch in "*?[") and fnmatch.fnmatchcase(name, needle):
                return True
            if needle and needle == name:
                return True
        elif p.startswith("re:"):
            if saferegex.search(pattern[3:], sender, re.IGNORECASE):
                return True
        elif p == "*":
            return True
        elif p.startswith("@"):  # domain incl. subdomains: @company.com also matches x@sales.company.com
            if sender.endswith(p) or sender.endswith("." + p[1:]):
                return True
        elif any(ch in p for ch in "*?["):
            if fnmatch.fnmatchcase(sender, p):
                return True
        elif sender == p:
            return True
    return False


def keywords_match(keywords: list[str], search_in: tuple[str, ...], logic: str, mail: "MailView",
                   regex_values=None) -> bool:
    """Keywords of a simple rule or sub-rule: logic "ALL" = every keyword must hit, otherwise at least one.

    An ordinary keyword is a case-insensitive substring (or "re:<regex>") of the fields in search_in; a value
    keyword ({name}=value) compares a value of the search regex. regex_values(mail) -> {regex-x: value}.
    No keywords = always true."""
    if not keywords:
        return True
    haystack = "\n".join(getattr(mail, f) for f in search_in).lower()

    def hit(k: str) -> bool:
        vk = parse_value_keyword(k)
        if vk is not None:
            return value_keyword_hit(vk, regex_values(mail) if regex_values else {})
        return _keyword_hit(k, haystack)
    hits = (hit(k) for k in keywords)                    # lazy: the search regex only runs if needed
    return all(hits) if logic == "ALL" else any(hits)


def _keyword_hit(keyword: str, haystack: str) -> bool:
    """Ordinary keyword: "re:<regex>" (MULTILINE: ^ and $ per line) or a plain substring; haystack is lower case."""
    if keyword.lower().startswith("re:"):
        return saferegex.search(keyword[3:], haystack, re.IGNORECASE | re.MULTILINE) is not None
    return keyword.lower() in haystack


def attachments_match(mode: str, patterns: list[str], mail: "MailView") -> bool:
    """mode any/yes/no; file name patterns (*.pdf, re:…) imply 'yes' – one attachment has to match one pattern.
    The names are only read (one Graph request) if a pattern has to be checked."""
    if mode == "no":
        return not mail.has_attachments
    if mode != "yes" and not patterns:
        return True
    if not mail.has_attachments:
        return False
    if not patterns:
        return True
    names = [n.lower() for n in mail.attachment_names]
    for p in patterns:
        if p.lower().startswith("re:"):
            if any(saferegex.search(p[3:], n, re.IGNORECASE) for n in names):
                return True
        elif any(fnmatch.fnmatchcase(n, p.lower()) for n in names):
            return True
    return False


def time_matches(days: list[str], time_from: str, time_to: str, when: datetime) -> bool:
    """Weekdays and a time window (local time); a window ending before it starts runs over midnight.

    `when` is the received time in the container's local time zone (MailView.received_local, TZ of the container).
    The window includes `from` and excludes `to`. For a window over midnight the weekday is the day of `when`,
    so "Fri 22:00–06:00" also matches Friday 03:00, not Saturday 03:00."""
    if days and list(WEEKDAYS)[when.weekday()] not in days:
        return False
    if not time_from and not time_to:
        return True
    # "HH:MM" strings compare correctly as text; "24:00" (empty "to") is later than every real time
    t = when.strftime("%H:%M")
    lo, hi = time_from or "00:00", time_to or "24:00"
    if lo <= hi:
        return lo <= t < hi
    return t >= lo or t < hi


def validate_attachments(mode: str, patterns: list[str], prefix: str = "") -> list[str]:
    """Problems of an attachment condition (unknown mode, contradiction, invalid "re:" pattern)."""
    problems = []
    if mode not in ATTACHMENT:
        problems.append(f"{prefix}attachment condition '{mode}' unknown (any / yes / no)")
    if mode == "no" and patterns:
        problems.append(f"{prefix}file name patterns and 'only without attachments' contradict each other")
    for p in patterns:
        if p.lower().startswith("re:"):
            try:
                re.compile(p[3:])
            except re.error as exc:
                problems.append(f"{prefix}invalid regular expression '{p}': {exc}")
    return problems


def describe_time(days: list[str], time_from: str, time_to: str) -> str:
    """'Mon–Fri 18:00–07:00' – empty if the rule applies at any time."""
    parts = []
    if days and len(days) < 7:
        keys = list(WEEKDAYS)
        idx = sorted(keys.index(d) for d in days if d in keys)
        if len(idx) > 2 and idx == list(range(idx[0], idx[-1] + 1)):
            parts.append(f"{WEEKDAYS[keys[idx[0]]]}–{WEEKDAYS[keys[idx[-1]]]}")
        else:
            parts.append(", ".join(WEEKDAYS[keys[i]] for i in idx))
    if time_from or time_to:
        parts.append(f"{time_from or '00:00'}–{time_to or '24:00'}")
    return " ".join(parts)


# ================================================ detailed rules: condition tree
# A detailed rule has a tree of groups ("and"/"or" = brackets) and sub-rules (senders + keywords like a simple rule):
#   {"type": "group", "op": "or", "items": [
#       {"type": "group", "op": "and", "items": [ {"type": "cond", "senders": [...], "keywords": [...], ...}, … ]},
#       {"type": "cond", …}]}
# A "cond" leaf has the same fields as a simple rule's condition (see new_cond): senders, keywords, search_in,
# keyword_logic, attachment, attachment_names. The root is always a group. The web form sends the tree as JSON text;
# normalize_condition() turns it into this shape, unreadable parts become {"type": "invalid", "error": …} nodes,
# which validate_condition() reports. Sub-rules are numbered 1, 2, … in tree order (depth first) – the numbers in
# describe_condition() and in the problem texts are the same. The mailbox, time, tab, newsletter and search regex
# settings stay on the rule and apply to the whole tree.
COND_MAX_DEPTH = 4         # groups inside groups
COND_MAX_LEAVES = 50       # 4.12: was 20 – one sub-rule per customer system with the watch
OPS = {"and": "AND", "or": "OR"}


def new_cond(**kw) -> dict:
    """A sub-rule (leaf of the condition tree) with defaults; kw overrides them."""
    # label (4.13, was watch_label in 4.12): names the sub-rule – {match_label} in the actions, and the watch looks
    # at every label on its own (watch.py); watch_hours: own hours of the watch for it (0 = the rule's)
    return {"type": "cond", "senders": [], "keywords": [], "search_in": "subject+body", "keyword_logic": "ANY",
            "attachment": "any", "attachment_names": [], "label": "", "watch_hours": 0, "target_folder": "", **kw}


def new_group(op: str = "or", items: list | None = None) -> dict:
    """A group (bracket) of the condition tree: its items are linked with `op` ("and" / "or")."""
    return {"type": "group", "op": op, "items": items or []}


def normalize_condition(raw: Any) -> dict | None:
    """From the form (JSON text), a JSON file or a dict into canonical form; None if empty/unreadable."""
    if raw in (None, "", {}):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {"type": "invalid", "error": "the condition is not valid JSON"}
    if not isinstance(raw, dict):
        return {"type": "invalid", "error": "the condition must be an object"}

    def norm(n: Any) -> dict:
        if not isinstance(n, dict):
            return {"type": "invalid", "error": "unknown element in the condition"}
        if n.get("type") == "group":
            op = str(n.get("op") or "or").strip().lower()
            # an unknown op is kept as it is so that validate_condition() can report it
            return new_group(op if op in OPS else op, [norm(i) for i in n.get("items") or []])
        if n.get("type") == "cond":
            search = str(n.get("search_in") or "").strip().lower().replace(" ", "")
            logic = str(n.get("keyword_logic") or "ANY").strip().upper()
            return new_cond(senders=split_list(n.get("senders")), keywords=split_keywords(n.get("keywords")),
                            search_in=SEARCH_IN_ALIASES.get(search, search),
                            keyword_logic=KEYWORD_LOGIC_ALIASES.get(logic, logic),
                            attachment=str(n.get("attachment") or "any").strip().lower(),
                            attachment_names=split_list(n.get("attachment_names")),
                            # 4.12 stored it as watch_label – taken over once
                            label=re.sub(r"\s+", " ", str(n.get("label") or n.get("watch_label") or "")).strip()[:100],
                            watch_hours=_int_or_raw(n.get("watch_hours"), 0),
                            # 4.15: own target folder on success (empty = the rule's)
                            target_folder=str(n.get("target_folder") or "").strip().strip("/").strip()[:255])
        return {"type": "invalid", "error": f"unknown element type {n.get('type')!r}"}
    node = norm(raw)
    return node if node["type"] != "cond" else new_group("or", [node])      # the root is always a group


def condition_leaves(node: dict | None) -> list[dict]:
    """All sub-rules ("cond" nodes) of the tree in order (depth first)."""
    if not node:
        return []
    if node.get("type") == "cond":
        return [node]
    return [leaf for i in node.get("items", []) for leaf in condition_leaves(i)]


def validate_condition(node: dict | None, search_regex: str = "") -> list[str]:
    """Problems of a (normalized) condition tree: depth, empty brackets, unknown links, and per sub-rule the same
    checks as for a simple rule. search_regex: the rule's pattern, for its value keywords."""
    if not node:
        return ["the detailed rule has no sub-rule yet"]
    problems: list[str] = []
    counter = iter(range(1, 10_000))

    def walk(n: dict, depth: int) -> None:
        if n.get("type") == "invalid":
            problems.append(n.get("error", "invalid condition"))
        elif n.get("type") == "group":
            if depth > COND_MAX_DEPTH:
                problems.append(f"brackets nested more than {COND_MAX_DEPTH} levels deep")
            if n.get("op") not in OPS:
                problems.append(f"unknown link {n.get('op')!r} (AND / OR)")
            if not n.get("items"):
                problems.append("an empty bracket – add a sub-rule or remove it")
            for i in n.get("items", []):
                walk(i, depth + 1)
        else:
            k = next(counter)
            if not n["senders"] and not n["keywords"] and n["attachment"] == "any" and not n["attachment_names"]:
                problems.append(f"sub-rule {k}: neither senders nor keywords (use sender * for 'all mails')")
            problems.extend(validate_attachments(n["attachment"], n["attachment_names"], f"sub-rule {k}: "))
            problems.extend(value_keyword_problems(n["keywords"], search_regex, f"sub-rule {k}: "))
            for pattern in n["senders"] + [x for x in n["keywords"] if parse_value_keyword(x) is None]:
                if pattern.lower().startswith("re:"):
                    try:
                        re.compile(pattern[3:])
                    except re.error as exc:
                        problems.append(f"sub-rule {k}: invalid regular expression '{pattern}': {exc}")
            if n["search_in"] not in SEARCH_IN:
                problems.append(f"sub-rule {k}: search in '{n['search_in']}' unknown")
            if n["keyword_logic"] not in KEYWORD_LOGIC:
                problems.append(f"sub-rule {k}: keyword logic '{n['keyword_logic']}' unknown")
    walk(node, 1)
    if len(condition_leaves(node)) > COND_MAX_LEAVES:
        problems.append(f"at most {COND_MAX_LEAVES} sub-rules")
    return problems


def evaluate_condition(node: dict, mail: "MailView", regex_values=None) -> bool:
    """Evaluate the (validated) tree for the mail: a group links its items with AND / OR, a sub-rule matches like a
    simple rule (senders AND keywords AND attachments)."""
    if node["type"] == "group":
        results = (evaluate_condition(i, mail, regex_values) for i in node["items"])   # short-circuit: any()/all()
        return all(results) if node["op"] == "and" else any(results)
    return (sender_matches(node["senders"], mail.sender, mail.sender_name)
            and keywords_match(node["keywords"], SEARCH_IN[node["search_in"]], node["keyword_logic"], mail,
                               regex_values)
            and attachments_match(node.get("attachment", "any"), node.get("attachment_names", []), mail))


def describe_condition(node: dict | None, numbered: bool = True) -> str:
    """'((1 OR 2) AND (3 OR 4)) OR 5' – the sub-rules numbered in order."""
    if not node:
        return ""
    counter = iter(range(1, 10_000))

    def walk(n: dict, top: bool) -> str:
        if n.get("type") != "group":
            return str(next(counter))
        parts = [walk(i, False) for i in n.get("items", [])]
        text = f" {OPS.get(n.get('op'), '?')} ".join(parts)
        return text if top or len(parts) == 1 else f"({text})"
    return walk(node, True)


# ================================================ mail headers: newsletter detection, sender
_HEADER_ORDER = ("from", "sender", "return-path")     # internet headers tried for the sender address, in this order

# Newsletter / bulk mail detection from the internet headers. A mail counts as newsletter if one of these is there.
NEWSLETTER_SIGNS = {
    "list-unsubscribe": "List-Unsubscribe (unsubscribe link – required for newsletters by Gmail/Yahoo/Microsoft)",
    "list-unsubscribe-post": "List-Unsubscribe-Post (one-click unsubscribe)",
    "list-id": "List-Id (mailing list / newsletter list)",
    "precedence": "Precedence: bulk or list",
    "x-campaign": "X-Campaign… (campaign of a mailing tool)",
    "x-mailchimp": "Mailchimp", "x-mc-user": "Mailchimp", "x-sg-eid": "SendGrid", "x-sfmc-stack": "Salesforce Marketing Cloud",
    "x-cleverreach": "CleverReach", "x-newsletter": "X-Newsletter",
}


def detect_newsletter(headers: list[dict] | None) -> list[str]:
    """Reasons why the mail looks like a newsletter (empty = not a newsletter)."""
    reasons = []
    for h in headers or []:
        name = str(h.get("name", "")).strip().lower()
        value = str(h.get("value", "")).strip().lower()
        if name == "precedence":
            if value in ("bulk", "list"):
                reasons.append(f"Precedence: {value}")
            continue
        for key, label in NEWSLETTER_SIGNS.items():
            if key != "precedence" and (name == key or (key.startswith("x-") and name.startswith(key))):
                if label not in reasons:
                    reasons.append(label)
                break
    return reasons


def _valid_smtp(address: str | None) -> bool:
    """Graph sometimes returns an Exchange-internal LegacyExchangeDN ('/O=EXCHANGELABS/...') or nothing."""
    return bool(address) and "@" in address and not address.startswith("/")


def extract_sender(msg: dict) -> tuple[str, str, str]:
    """Determine the sender of a Graph message: (address, display name, source).

    Order: Graph 'from' -> Graph 'sender' -> internet headers From / Sender / Return-Path
    (headers are only present if they were requested, see GraphClient.get_headers)
    -> an e-mail address used as display name."""
    from email.utils import getaddresses
    names = []
    for field in ("from", "sender"):
        ea = (msg.get(field) or {}).get("emailAddress") or {}
        if ea.get("name"):
            names.append(ea["name"])
        if _valid_smtp(ea.get("address")):
            return ea["address"].lower(), ea.get("name") or (names[0] if names else "") or ea["address"], field
    headers = {h.get("name", "").lower(): h.get("value", "") for h in (msg.get("internetMessageHeaders") or [])}
    for h in _HEADER_ORDER:
        if headers.get(h):
            for name, addr in getaddresses([headers[h]]):
                if _valid_smtp(addr):
                    return addr.lower(), (names[0] if names else "") or name or addr, f"header {h.title()}"
                if name:
                    names.append(name)
    # last resort: some senders (devices, relays, scripts) put their address only into the display name,
    # e.g. name "switch01@company.com" with an empty or Exchange-internal address
    for n in names:
        for _, addr in getaddresses([n]):
            if _valid_smtp(addr) and re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+", addr):
                return addr.lower(), n, "display name"
    return "", (names[0] if names else ""), "none"


@dataclass
class MailView:
    """The fields of a Graph message that matter for matching.

    Built by from_graph() from the message the processor read (immutable ID, text body); the rule test in the web UI
    and the CLI build one directly. raw is the Graph message dict; it also caches what is loaded lazily:
    "internetMessageHeaders" (headers_loader) and "_attachment_names" (attachments_loader)."""
    id: str
    sender: str
    sender_name: str
    subject: str
    body: str
    received: str
    raw: dict
    inbox_tab: str = ""   # "focused" / "other" (Focused Inbox), empty if unknown
    sender_source: str = ""   # where the sender address came from (from / sender / header … / none)
    # () -> internet headers; called at most once, only if a rule needs them (newsletter detection)
    headers_loader: Callable[[], list[dict]] | None = field(default=None, repr=False)
    newsletter_override: bool | None = None    # rule test: "this mail is a newsletter" without headers
    # () -> file names of the (non-inline) attachments; called at most once, only if a rule checks file names
    attachments_loader: Callable[[], list[str]] | None = field(default=None, repr=False)

    @property
    def has_attachments(self) -> bool:
        # Graph's hasAttachments is false for mails with only inline images; the rule test sets names directly
        return bool(self.raw.get("hasAttachments")) or bool(self.raw.get("_attachment_names"))

    @property
    def attachment_names(self) -> list[str]:
        """File names of the attachments – loaded on first use (one Graph request) and cached in raw. If loading
        fails, the empty list is cached and the error is raised (the processor then records the mail as error)."""
        if "_attachment_names" not in self.raw:
            names: list[str] = []
            if self.attachments_loader is not None and self.raw.get("hasAttachments"):
                try:
                    names = list(self.attachments_loader() or [])
                except Exception:
                    self.raw["_attachment_names"] = []
                    raise
            self.raw["_attachment_names"] = names
        return self.raw["_attachment_names"]

    @property
    def received_local(self) -> datetime:
        """Received time in the local time zone of the process (for weekday / time window); now if unknown."""
        try:
            return datetime.fromisoformat(self.received.replace("Z", "+00:00")).astimezone()
        except (ValueError, AttributeError):
            return datetime.now().astimezone()

    @property
    def headers(self) -> list[dict]:
        """Internet headers – loaded on first use (one Graph request) and cached in raw, like attachment_names."""
        if "internetMessageHeaders" not in self.raw and self.headers_loader is not None:
            try:
                self.raw["internetMessageHeaders"] = self.headers_loader() or []
            except Exception:
                self.raw["internetMessageHeaders"] = []
                raise
        return self.raw.get("internetMessageHeaders") or []

    @property
    def newsletter_reasons(self) -> list[str]:
        if self.newsletter_override is not None:
            return ["marked as newsletter in the test"] if self.newsletter_override else []
        return detect_newsletter(self.headers)

    @property
    def is_newsletter(self) -> bool:
        return bool(self.newsletter_reasons)

    @classmethod
    def from_graph(cls, msg: dict) -> "MailView":
        """MailView of a Graph message; the body is the text version (bodyPreview if there is no body)."""
        address, name, source = extract_sender(msg)
        return cls(
            id=msg["id"],
            sender=address,
            sender_name=name,
            sender_source=source,
            subject=msg.get("subject") or "",
            body=(msg.get("body") or {}).get("content") or msg.get("bodyPreview") or "",
            received=msg.get("receivedDateTime") or "",
            raw=msg,
            inbox_tab=(msg.get("inferenceClassification") or "").lower(),
        )


@dataclass
class RuleSet:
    """The valid active rules in order of evaluation, plus what was wrong with the others."""
    rules: list[Rule]                  # sorted by (priority, row)
    errors: list[str]                  # one text per skipped rule (log / web UI)
    fingerprint: str                   # hash of rules.json + regex library – the processor logs only on changes
    entry_errors: dict[str, list[str]] = field(default_factory=dict)  # rule id -> problems

    def first_match(self, mail: MailView, mailbox: str | None = None) -> Rule | None:
        """The first rule (lowest number) that matches – only this one is applied to the mail."""
        for rule in self.rules:
            if rule.matches(mail, mailbox):
                return rule
        return None


# ========================================================= canonical entries
def new_entry(**overrides: Any) -> dict:
    """A new entry with every key of the canonical format and its default (a new id); overrides replace values."""
    entry = {
        "id": uuid.uuid4().hex[:12], "active": True, "priority": 100, "name": "", "note": "",
        "senders": [], "keywords": [], "search_in": "subject+body", "keyword_logic": "ANY",
        "inbox_tab": "any", "actions": [],
        **{k: [] if k.endswith("_recipients") else "" for k in ACTION_TEXT_KEYS},
        "teams_webhook": "", "webhook_url": "", "executor": "", "executor_command": "",
        "executor_ignore_errors": False, "messagerouter_severity": "LOW", "messagerouter_timeout": 0,
        "target_folder": "", "error_folder": "", "extra": {},
        "mailbox": "", "delete_mode": "trash", "newsletter_only": False, "mark_read": False,
        "mode": "simple", "condition": None,
        "attachment": "any", "attachment_names": [], "days": [], "time_from": "", "time_to": "",
        "categories": [], "flag": "", "flag_days": 0, "importance": "", "search_regex": "", "search_regex_id": "",
        "search_regex_in": "body", "limits": {}, "watch": _new_watch(),
    }
    entry.update(overrides)
    return entry


def _new_watch() -> dict:
    from .watch import new_watch
    return new_watch()


def _list_field(value: Any) -> list[str]:
    """Like split_list, but a text may also use "," between items (addresses, actions, days, categories)."""
    return split_list(value) if isinstance(value, list) else split_list(str(value or "").replace(",", ";"))


def _copy_shared_texts(raw: dict, e: dict) -> None:
    """Before 3.20 recipients, subject and message were one field for all actions. Such an entry (old rules file,
    import) gets the value copied into the field of every chosen action that uses it – or, if no chosen action uses
    it, of every action that could, so nothing is lost. A per-action field already filled is kept."""
    for f in SHARED_TEXT_FIELDS:
        value = _list_field(raw.get(f)) if f == "recipients" else str(raw.get(f) or "").strip()
        if not value:
            continue
        users = [a for a, fs in ACTION_TEXT_FIELDS.items() if f in fs]
        for a in [a for a in users if a in e["actions"]] or users:
            if not raw.get(f"{a}_{f}"):
                e[f"{a}_{f}"] = list(value) if isinstance(value, list) else value


def normalize_entry(raw: dict) -> dict:
    """Bring an entry (from JSON, a table or the form) into canonical form.

    Translates aliases of earlier (German) versions, turns texts into lists / booleans / numbers and fills missing
    keys with defaults. It does not validate: a value that cannot be converted is kept as it is, so that
    entry_to_rule() can report it. Several mailboxes in one entry are marked with the internal key "_split" –
    expand_entries() turns them into one entry per mailbox."""
    e = new_entry()
    e["id"] = str(raw.get("id") or e["id"])
    active = raw.get("active", True)
    e["active"] = active if isinstance(active, bool) else str(active).strip().lower() in TRUE_VALUES
    nl = raw.get("newsletter_only", False)
    e["newsletter_only"] = nl if isinstance(nl, bool) else str(nl or "").strip().lower() in TRUE_VALUES
    mr = raw.get("mark_read", False)
    e["mark_read"] = mr if isinstance(mr, bool) else str(mr or "").strip().lower() in TRUE_VALUES
    mode = str(raw.get("mode") or "simple").strip().lower()
    e["mode"] = mode if mode in RULE_MODES else "simple"
    e["condition"] = normalize_condition(raw.get("condition"))           # kept in both modes (switching back)
    try:
        e["priority"] = int(float(raw.get("priority") if raw.get("priority") not in (None, "") else 100))
    except (TypeError, ValueError):
        e["priority"] = raw.get("priority")  # reported during validation
    for key in ("name", "teams_webhook", "webhook_url", "executor", "executor_command",
                "target_folder", "error_folder", "search_regex", "search_regex_id"):
        e[key] = str(raw.get(key) or "").strip()
    # 4.16: free note of the rule – shown in the rule list instead of the condition
    e["note"] = str(raw.get("note") or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:NOTE_MAX]
    # the field is multi-line only for readability: line breaks are not part of the pattern (use \n for one)
    e["search_regex"] = re.sub(r"[\r\n]+", "", e["search_regex"])
    e["messagerouter_severity"] = str(raw.get("messagerouter_severity") or "LOW").strip().upper()
    try:
        e["messagerouter_timeout"] = int(float(raw.get("messagerouter_timeout") or 0))
    except (TypeError, ValueError):
        e["messagerouter_timeout"] = raw.get("messagerouter_timeout")       # reported during validation
    ig = raw.get("executor_ignore_errors", False)
    e["executor_ignore_errors"] = ig if isinstance(ig, bool) else str(ig or "").strip().lower() in TRUE_VALUES

    search = str(raw.get("search_in") or "").strip().lower().replace(" ", "")
    e["search_in"] = SEARCH_IN_ALIASES.get(search, search)
    where = str(raw.get("search_regex_in") or "").strip().lower().replace(" ", "")
    e["search_regex_in"] = "body" if not where else SEARCH_IN_ALIASES.get(where, where)
    logic = str(raw.get("keyword_logic") or "ANY").strip().upper()
    e["keyword_logic"] = KEYWORD_LOGIC_ALIASES.get(logic, logic)
    tab = str(raw.get("inbox_tab") or "").strip().lower()
    e["inbox_tab"] = INBOX_TAB_ALIASES.get(tab, tab)
    mode = str(raw.get("delete_mode") or "").strip().lower()
    e["delete_mode"] = DELETE_MODE_ALIASES.get(mode, mode)

    e["senders"] = split_list(raw.get("senders"))
    e["keywords"] = split_keywords(raw.get("keywords"))
    e["actions"] = [a for a in (ACTION_ALIASES.get(a.lower(), a.lower()) for a in _list_field(raw.get("actions")))
                    if a != LEGACY_MOVE]                 # "move" = no action (before 4.3.0); filing is not an action
    # one mailbox per rule; older versions stored a list ("mailboxes") – extra ones are split off in expand_entries
    boxes = [m.lower() for m in _list_field(raw.get("mailbox") or raw.get("mailboxes"))]
    e["mailbox"] = boxes[0] if boxes else ""
    if len(boxes) > 1:
        e["_split"] = boxes
    for key in ACTION_TEXT_KEYS:
        e[key] = _list_field(raw.get(key)) if key.endswith("_recipients") else str(raw.get(key) or "").strip()
    _copy_shared_texts(raw, e)

    e["attachment"] = str(raw.get("attachment") or "any").strip().lower()
    e["attachment_names"] = split_list(raw.get("attachment_names"))
    days = [str(d).strip().lower()[:3] for d in _list_field(raw.get("days"))]
    e["days"] = [d for d in WEEKDAYS if d in days] + [d for d in days if d not in WEEKDAYS]
    for key in ("time_from", "time_to", "flag", "importance"):
        e[key] = str(raw.get(key) or "").strip().lower()
    e["categories"] = list(dict.fromkeys(_list_field(raw.get("categories"))))
    try:
        e["flag_days"] = int(float(raw.get("flag_days") or 0))
    except (TypeError, ValueError):
        e["flag_days"] = raw.get("flag_days")       # reported during validation

    e["limits"] = normalize_limits(raw.get("limits"))
    from .watch import normalize_watch
    e["watch"] = normalize_watch(raw.get("watch"))

    extra = raw.get("extra")
    if isinstance(extra, dict):
        e["extra"] = {EXTRA_ALIASES.get(k, k): v for k, v in extra.items()}
    elif extra in (None, ""):
        e["extra"] = {}
    else:
        e["extra"] = str(extra)  # parsed (and reported if invalid) during validation
    return e


def _int_or_raw(value: Any, default: int) -> Any:
    """int of the value, the default if empty, the value itself if it is no number (validation reports it)."""
    if value in (None, ""):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return value                                     # reported during validation


def normalize_limits(raw: Any) -> dict:
    """{action: {"enabled": bool, "max": int, "minutes": int}} – only the limitable actions. A switched-off limit
    with the default values is left out (nothing to remember). A JSON string (table import) is accepted too."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return {"_invalid": raw}                     # reported during validation
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for action in LIMITED_ACTIONS:
        v = raw.get(action)
        if not isinstance(v, dict):
            continue
        on = v.get("enabled", False)
        lim = {"enabled": on if isinstance(on, bool) else str(on).strip().lower() in TRUE_VALUES,
               "max": _int_or_raw(v.get("max"), LIMIT_MAX_DEFAULT),
               "minutes": _int_or_raw(v.get("minutes"), LIMIT_MINUTES_DEFAULT)}
        if lim["enabled"] or (lim["max"], lim["minutes"]) != (LIMIT_MAX_DEFAULT, LIMIT_MINUTES_DEFAULT):
            out[action] = lim
    return out


def limit_problems(limits: dict) -> list[str]:
    """Problems of normalized limits; only switched-on limits are checked."""
    if "_invalid" in limits:
        return [f"limits: invalid JSON '{limits['_invalid']}'"]
    problems = []
    for action, lim in limits.items():
        if not lim["enabled"]:
            continue
        if not isinstance(lim["max"], int) or not LIMIT_MAX_MIN <= lim["max"] <= LIMIT_MAX_MAX:
            problems.append(f"limit for {action}: maximum must be {LIMIT_MAX_MIN}–{LIMIT_MAX_MAX}")
        if not isinstance(lim["minutes"], int) or not LIMIT_MINUTES_MIN <= lim["minutes"] <= LIMIT_MINUTES_MAX:
            problems.append(f"limit for {action}: minutes must be {LIMIT_MINUTES_MIN}–{LIMIT_MINUTES_MAX}")
    return problems


def entry_to_rule(e: dict, index: int, known_actions: dict[str, Any],
                  known_mailboxes: list[str] | None = None,
                  regexes: dict[str, dict] | None = None) -> tuple[Rule | None, list[str]]:
    """Validate a normalized entry and compile it: (Rule, []) if it is valid, otherwise (None, problems).

    index: position / row (Rule.row). known_actions: name -> action object (actions.get_actions()); an action's
    optional validate(params) adds its own problems (e.g. missing recipients, webhook URL). known_mailboxes: the
    configured mailboxes (None = not checked). regexes: the search regex library by id (search_regexes.index)."""
    problems: list[str] = []
    # 3.27: the numbered placeholders {searchregex1} … were removed – a rule still using one is reported instead of
    # sending the placeholder as text
    old = sorted({m.group(0) for m in SEARCHREGEX_RE.finditer(json.dumps(e, ensure_ascii=False, default=str))})
    if old:
        problems.append(f"{', '.join(old)} no longer exists – use a named group of the search regex instead: "
                        f"(?P<name>…) gives {{regex-name}}")
    if e.get("search_regex_id"):                 # 3.25: regex from the library – its current pattern applies
        lib = (regexes or {}).get(e["search_regex_id"])
        if lib is None:
            problems.append("the search regex from the library does not exist any more – choose another one")
        else:
            e = {**e, "search_regex": lib["pattern"]}
    if not e["mailbox"]:
        problems.append("no mailbox selected")
    elif known_mailboxes is not None and e["mailbox"].lower() not in {m.lower() for m in known_mailboxes}:
        problems.append(f"mailbox {e['mailbox']} is not configured")
    if not isinstance(e["priority"], int):
        problems.append(f"priority '{e['priority']}' is not a number")
    detailed = e.get("mode") == "detailed"
    if detailed:
        problems += validate_condition(e.get("condition"), e.get("search_regex") or "")
    else:
        if not e["senders"] and not e["keywords"] and e["attachment"] == "any" and not e["attachment_names"]:
            problems.append("neither senders nor keywords given (use sender * for 'all mails')")
        problems += validate_attachments(e["attachment"], e["attachment_names"])
        problems += value_keyword_problems(e["keywords"], e.get("search_regex") or "")
        for pattern in e["senders"] + [x for x in e["keywords"] if parse_value_keyword(x) is None]:
            if pattern.lower().startswith("re:"):
                try:
                    re.compile(pattern[3:])
                except re.error as exc:
                    problems.append(f"invalid regular expression '{pattern}': {exc}")
        if e["search_in"] not in SEARCH_IN:
            problems.append(f"search in '{e['search_in']}' unknown (subject / body / subject+body)")
        if e["keyword_logic"] not in KEYWORD_LOGIC:
            problems.append(f"keyword logic '{e['keyword_logic']}' unknown (ANY / ALL)")
    if e["inbox_tab"] not in INBOX_TABS:
        problems.append(f"inbox tab '{e['inbox_tab']}' unknown (any / focused / other)")
    unknown = [d for d in e["days"] if d not in WEEKDAYS]
    if unknown:
        problems.append(f"unknown weekday(s) {', '.join(unknown)} (mon … sun)")
    for key, label in (("time_from", "time from"), ("time_to", "time to")):
        if e[key] and not _HHMM.match(e[key]):
            problems.append(f"{label} '{e[key]}' is not a time (HH:MM)")
    if e["time_from"] and e["time_from"] == e["time_to"]:
        problems.append("the time window is empty (from = to)")
    if e["importance"] not in IMPORTANCE:
        problems.append(f"importance '{e['importance']}' unknown (low / normal / high)")
    if e["flag"] not in FLAGS:
        problems.append(f"flag '{e['flag']}' unknown (flagged / due)")
    if not isinstance(e["flag_days"], int) or not 0 <= e["flag_days"] <= 365:
        problems.append(f"flag due in '{e['flag_days']}' days – must be 0 … 365")
    if any(len(c) > 255 or "," in c for c in e["categories"]):
        problems.append("a category name is too long or contains a comma")
    for a in e["actions"]:                               # no action at all is fine: the mail is only filed
        if a not in known_actions and a != LEGACY_MOVE:
            problems.append(f"unknown action '{a}' (known: {', '.join(sorted(known_actions))})")
    deletes = DELETE_ACTION in e["actions"]
    if deletes:
        if e["delete_mode"] not in DELETE_MODES:
            problems.append(f"delete mode '{e['delete_mode']}' unknown (trash / permanent)")
    elif not e["target_folder"]:
        problems.append("target folder missing")

    if len(e.get("search_regex") or "") > SEARCH_REGEX_MAX:
        problems.append(f"search regex too long ({len(e['search_regex'])} characters, at most {SEARCH_REGEX_MAX})")
    elif e.get("search_regex"):
        try:
            re.compile(e["search_regex"])
        except re.error as exc:
            problems.append(f"invalid search regex '{e['search_regex']}': {exc}")
    problems.extend(limit_problems(e.get("limits") or {}))
    from .watch import watch_problems
    watch = e.get("watch") or {}
    problems.extend(watch_problems(watch, known_actions, e.get("condition") if detailed else None))
    if e.get("search_regex_in", "body") not in SEARCH_REGEX_IN_LABELS:
        problems.append(f"search regex in '{e['search_regex_in']}' unknown (body / subject / subject+body)")
    if any(e.get(f) for f in SHARED_TEXT_FIELDS):             # an entry in the format before 3.20
        e = dict(e)
        _copy_shared_texts(e, e)
    # shared parameters of all actions; Extra JSON may add more (from, reply_all, method, headers …) but never the
    # search regex (EXTRA_IGNORED – only administrators may set it)
    params: dict[str, Any] = {k: e.get(k, "") for k in ("teams_webhook",
                                                        "webhook_url", "executor", "executor_command",
                                                        "executor_ignore_errors",
                                                        "messagerouter_severity", "messagerouter_timeout",
                                                        "search_regex", "search_regex_in")}
    if isinstance(e["extra"], dict):
        params.update({k: v for k, v in extra_dict(e).items() if k not in EXTRA_IGNORED})
    else:
        try:
            extra = json.loads(e["extra"])
            if not isinstance(extra, dict):
                raise ValueError("must be a JSON object")
            params.update({k: v for k, v in extra_dict(e).items() if k not in EXTRA_IGNORED})
        except ValueError as exc:
            problems.append(f"extra JSON invalid: {exc}")

    # each chosen action's own texts under the generic names (recipients / subject / message) – see Rule.params_for
    action_params = {a: {f: e.get(f"{a}_{f}", [] if f == "recipients" else "") for f in fs}
                     for a, fs in ACTION_TEXT_FIELDS.items() if a in e["actions"]}
    for a in e["actions"]:
        validator = getattr(known_actions.get(a), "validate", None)
        if validator:
            problems.extend(f"{a}: {p}" for p in validator({**params, **action_params.get(a, {})}))

    if problems:
        return None, problems
    return Rule(row=index, name=e["name"] or f"Rule {index}", priority=e["priority"], senders=e["senders"],
                keywords=e["keywords"], search_in=SEARCH_IN.get(e["search_in"], SEARCH_IN["subject+body"]),
                keyword_logic=e["keyword_logic"], condition=e["condition"] if detailed else None,
                actions=[a for a in e["actions"] if a != LEGACY_MOVE], target_folder=e["target_folder"], error_folder=e["error_folder"] or None,
                params=params, action_params=action_params, id=e["id"], mailbox=e["mailbox"],
                delete_mode=e["delete_mode"] if deletes else None, inbox_tab=e["inbox_tab"],
                newsletter_only=bool(e.get("newsletter_only")),
                mark_read=bool(e.get("mark_read")) and not deletes,
                attachment=e["attachment"] if not detailed else "any",
                attachment_names=e["attachment_names"] if not detailed else [],
                days=e["days"] if len(e["days"]) < 7 else [], time_from=e["time_from"], time_to=e["time_to"],
                categories=e["categories"], flag=e["flag"], flag_days=e["flag_days"],
                importance=e["importance"],
                limits={a: (lim["max"], lim["minutes"]) for a, lim in (e.get("limits") or {}).items()
                        if lim["enabled"] and a in e["actions"]},
                watch=watch if watch.get("enabled") else None), []


def build_ruleset(entries: list[dict], known_actions: dict[str, Any], fingerprint: str = "",
                  label: str = "row", offset: int = 2, known_mailboxes: list[str] | None = None,
                  regexes: dict[str, dict] | None = None) -> RuleSet:
    """Compile the active entries into a RuleSet sorted by (number, position). Invalid entries are skipped and
    reported; inactive ones are ignored silently. label/offset only shape the error texts ("position 3", "row 4")."""
    rules, errors, entry_errors = [], [], {}
    for i, e in enumerate(entries):
        idx = i + offset
        if not e["active"]:
            continue
        rule, problems = entry_to_rule(e, idx, known_actions, known_mailboxes, regexes)
        if problems:
            entry_errors[e["id"]] = problems
            errors.append(f"Rule '{e['name'] or idx}' ({label} {idx}): " + "; ".join(problems))
        else:
            rules.append(rule)
    rules.sort(key=lambda r: (r.priority, r.row))
    return RuleSet(rules=rules, errors=errors, fingerprint=fingerprint, entry_errors=entry_errors)


# ============================================================== reading files
def _read_table_rows(path: Path) -> list[dict[str, str]]:
    """Rows of an Excel sheet ("Rules", "Regeln" or the first one) or a CSV file as {column header: text}."""
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        sheet = next((n for n in ("Rules", "Regeln") if n in wb.sheetnames), None)
        ws = wb[sheet] if sheet else wb.worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if not rows:
            return []
        header = [str(h or "").strip() for h in rows[0]]
        return [{header[i]: ("" if v is None else str(v)).strip()
                 for i, v in enumerate(r) if i < len(header) and header[i]} for r in rows[1:]]
    if suffix == ".csv":
        text = path.read_text(encoding="utf-8-sig")
        # only the delimiter is taken from the header line – quoting is standard CSV ("" inside quotes = "), which
        # the sniffer cannot tell from a header without quotes (JSON columns like Extra JSON / Limits need it)
        delimiter = csv.Sniffer().sniff(text.splitlines()[0], delimiters=";,\t").delimiter
        return [{(k or "").strip(): (v or "").strip() for k, v in row.items()}
                for row in csv.DictReader(text.splitlines(), delimiter=delimiter)]
    raise ValueError(f"Unsupported format: {path.suffix} (allowed: .json, .xlsx, .csv)")


def read_table_entries(path: Path) -> list[dict]:
    """Excel/CSV -> canonical entries (empty rows are skipped)."""
    entries = []
    def column(header: str) -> str | None:
        h = header.strip().lower()
        return COLUMNS.get(h) or COLUMNS.get(h.replace("_", " "))

    for row in _read_table_rows(path):
        data = {column(k): v for k, v in row.items() if column(k)}
        if not any(data.values()):
            continue
        data.setdefault("active", "no")                 # a table without an "Active" column imports nothing active
        entries.append(normalize_entry(data))
    return expand_entries(entries)                      # several mailboxes in one row: one rule each


def read_entries(path: Path) -> list[dict]:
    """Normalized entries of a rules file: rules.json ({"version", "rules"} or an old bare list) or a table."""
    if path.suffix.lower() == ".json":
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8") or "[]")
        items = data.get("rules", []) if isinstance(data, dict) else data
        return expand_entries([normalize_entry(r) for r in items])
    return read_table_entries(path)


def load_rules(path: Path, known_actions: dict[str, Any], known_mailboxes: list[str] | None = None) -> RuleSet:
    """Load rules. Invalid rules are skipped and reported in `errors`.

    Called by the processor at the start of every run (so changes in the web UI apply without a restart) and by
    the CLI; the web UI uses build_ruleset() directly. The search regex library (search_regexes.json next to
    rules.json) is read too, because library regexes are resolved here."""
    from . import search_regexes as sr
    lib = sr.library_path(path)
    raw = (path.read_bytes() if path.exists() else b"") + (lib.read_bytes() if lib.exists() else b"")
    fingerprint = hashlib.sha256(raw).hexdigest()[:16]      # a changed library regex counts as changed rules
    is_json = path.suffix.lower() == ".json"
    return build_ruleset(read_entries(path), known_actions, fingerprint,
                         label="position" if is_json else "row", offset=1 if is_json else 2,
                         known_mailboxes=known_mailboxes, regexes=sr.index(sr.load(lib)))


# =========================================================== saving / export
def save_entries(path: Path, entries: list[dict], keep_backups: int = 20) -> None:
    """Save atomically; the previous version is kept under backups/ (the newest keep_backups copies).

    Written to a temporary file in the same folder and renamed with os.replace, so the worker never reads a half
    written file. Entries with several mailboxes are split first; the file gets the current RULES_VERSION."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and keep_backups:
        from datetime import datetime
        bdir = path.parent / "backups"
        bdir.mkdir(exist_ok=True)
        shutil.copy2(path, bdir / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}.json")
        old = sorted(bdir.glob(f"{path.stem}-*.json"))
        for f in old[:-keep_backups]:
            f.unlink(missing_ok=True)
    entries = expand_entries([dict(e) for e in entries])   # never store several mailboxes in one rule
    payload = json.dumps({"version": RULES_VERSION, "rules": entries}, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".rules-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(payload)
    os.replace(tmp, path)


# ================================================ numbering and one-time migrations of rules.json
# Format version of rules.json: < 2: German format of early versions; 2: English format; 3 (3.2): rule numbers count per
# mailbox; 4 (3.20): texts per action. The migrate_* functions run once at start (__main__._migrate_rules).
RULES_VERSION = 4


def next_number(entries: list[dict], mailbox: str, start: int = numbering.DEFAULT_START,
                step: int = numbering.DEFAULT_STEP) -> int:
    """Number for a new rule in this mailbox (start number of the mailbox, or its highest number + step)."""
    return numbering.next_number(entries, mailbox, "priority", start, step)


def renumber_per_mailbox(entries: list[dict], mailboxes: list[str] | None = None,
                         start_step: numbering.StartStep = numbering.defaults) -> list[dict]:
    """Number the rules of every mailbox (or only of `mailboxes`) start, start + step, … – in the order they are
    evaluated now (number, position), so the order does not change."""
    numbering.renumber(entries, "priority", start_step, mailboxes)
    return entries


def migrate_numbering(path: Path) -> int:
    """3.2: rule numbers count per mailbox. Once (rules.json < version 3): the rules of every mailbox are numbered
    10, 20, 30 … in their current order, which does not change. Returns the number of renumbered rules."""
    if path.suffix.lower() != ".json" or not path.exists():
        return 0
    data = json.loads(path.read_text(encoding="utf-8") or "[]")
    if isinstance(data, dict) and data.get("version", 1) >= 3:
        return 0
    before = read_entries(path)
    after = renumber_per_mailbox(json.loads(json.dumps(before)))
    save_entries(path, after)
    changed = sum(1 for a, b in zip(before, after) if a.get("priority") != b.get("priority"))
    if changed:
        try:
            from . import rule_history as rh
            rh.record_diff(rh.history_path(path), before, after, "system", source="upgrade 3.2",
                           note="numbered per mailbox")
        except Exception:            # the history must never block the upgrade
            pass
    return changed


def migrate_action_texts(path: Path) -> int:
    """3.20: recipients, subject and message per action. Once (rules.json < version 4): the former shared values are
    copied into the fields of the actions (see _copy_shared_texts) and the file is written in the new format.
    Returns the number of rules that had such values."""
    if path.suffix.lower() != ".json" or not path.exists():
        return 0
    data = json.loads(path.read_text(encoding="utf-8") or "[]")
    if isinstance(data, dict) and data.get("version", 1) >= 4:
        return 0
    raw = data.get("rules", []) if isinstance(data, dict) else data
    before = [dict(r) for r in raw if isinstance(r, dict)]
    after = read_entries(path)
    save_entries(path, after)
    changed = sum(1 for r in before if any(r.get(f) for f in SHARED_TEXT_FIELDS))
    if changed:
        try:
            from . import rule_history as rh
            rh.record_diff(rh.history_path(path), before, after, "system", source="upgrade 3.20",
                           note="recipients / subject / message now per action (copied)")
        except Exception:            # the history must never block the upgrade
            pass
    return changed


def migrate_file(path: Path) -> bool:
    """Rewrite a rules.json from an earlier (German) version in the current English format."""
    if path.suffix.lower() != ".json" or not path.exists():
        return False
    data = json.loads(path.read_text(encoding="utf-8") or "[]")
    if isinstance(data, dict) and data.get("version", 1) >= 2:
        return False
    save_entries(path, renumber_per_mailbox(read_entries(path)))      # written as the current version
    return True


def split_by_mailbox(entry: dict, mailboxes: list[str]) -> list[dict]:
    """One copy of the rule per mailbox (names get the mailbox appended so they stay distinguishable)."""
    if len(mailboxes) == 1:
        return [{**entry, "mailbox": mailboxes[0].lower()}]
    copies = []
    for i, m in enumerate(mailboxes):
        copies.append({**entry, "id": entry["id"] if i == 0 else f"{entry['id']}-{i + 1}", "mailbox": m.lower(),
                       "name": f"{entry['name']} ({m.lower()})" if entry["name"] else m.lower()})
    return copies


def expand_entries(entries: list[dict]) -> list[dict]:
    """Split entries that still name several mailboxes (versions < 2.3) into one rule per mailbox."""
    out = []
    for e in entries:
        boxes = e.pop("_split", None)
        out.extend(split_by_mailbox(e, boxes) if boxes else [e])
    return out


def migrate_mailboxes(path: Path, addresses: list[str]) -> list[str]:
    """Since 2.3 every rule has exactly one mailbox. Rules from earlier versions are rewritten once:
    several mailboxes -> one rule per mailbox; no mailbox (meant 'all', < 2.1) -> one rule per configured mailbox.
    Returns a description per changed rule."""
    if path.suffix.lower() != ".json" or not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8") or "[]")
    items = data.get("rules", []) if isinstance(data, dict) else data
    # "no mailbox = all mailboxes" only for files from before 3.2 – a current rule without a mailbox stays
    # without one (and is skipped), so nobody can spread a rule into foreign mailboxes by leaving it empty
    old_file = not isinstance(data, dict) or int(data.get("version") or 0) < 3
    notes: list[str] = []
    entries: list[dict] = []
    for raw in items:
        e = normalize_entry(raw)
        boxes = e.pop("_split", None) or ([e["mailbox"]] if e["mailbox"] else [])
        if not boxes and addresses and old_file:
            boxes = [a.lower() for a in addresses]
            notes.append(f"'{e['name']}' had no mailbox -> {', '.join(boxes)}")
        elif len(boxes) > 1:
            notes.append(f"'{e['name']}' had {len(boxes)} mailboxes -> split into {len(boxes)} rules")
        entries.extend(split_by_mailbox(e, boxes) if boxes else [e])
    legacy = any("mailboxes" in raw for raw in items if isinstance(raw, dict))
    if notes or legacy:
        save_entries(path, entries)
    return notes

