"""Action registry – what a rule can *do* with a matching mail (send a mail, forward, post to Teams, call a webhook,
run a command on an executor, show a pop-up …).

Every action is one class, instantiated once at import time and kept in REGISTRY under its `name`. The rest of the
program only talks to the registry:
  - rules.py (build_ruleset) calls `validate()` of every action ticked in a rule when the rule is saved or loaded,
  - processor.py (_run_actions) builds one ActionContext per mail and calls `run()` of each action in rule order,
  - the web UI lists `label` in the rule form and shows the form fields named in `fields`.

Writing a new action:
  1. Create a module in this package with a class decorated with @register:

         @register
         class MyAction:
             name = "my_action"          # stable key – stored in rules.json, never rename it
             label = "Do something"      # shown next to the checkbox in the rule form
             fields = ["my_action_url"]  # data-field names in rule_form.html shown while the action is ticked
             terminal = False            # optional: True = not run by the processor loop (see Delete in mail.py)

             def validate(self, params: dict) -> list[str]:     # optional
                 return [] if params.get("url") else ["'URL' is empty"]

             def run(self, ctx: ActionContext) -> str:
                 ...                                             # do the work
                 return "done"                                   # one line for the log

  2. Import the module in the import line at the bottom of this file, so it registers itself.
  3. Add the form fields to web/templates/rule_form.html (and, for per-action recipients / subject / message, to
     ACTION_TEXT_FIELDS in rules.py).

`params` (in validate) and `ctx.rule.params` (in run) are the rule's parameters merged with the action's own text
fields (recipients / subject / message) and the rule's Extra JSON – see Rule.params_for().

`run` must raise an exception on failure (preferably ActionError with a readable text): the processor then stops
the remaining actions of the rule and moves the mail to the error folder. The returned string is logged on success.
The outcome is stored in the state database before the mail is moved, so a failed move does not repeat the actions;
only after an unexpected error (status "error") is the mail evaluated – and its actions run – again.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..config import Config
    from ..graph import GraphClient
    from ..rules import MailView, Rule


class ActionError(Exception):
    """An action failed – the message is shown in the log, the mail history and the error notification."""


@dataclass
class ActionContext:
    """Everything an action needs for one mail – built by the processor, one per mail and rule.

    `rule.params` is already the merged parameter dict of *this* action (processor replaces the rule per action).
    `template_vars` are the placeholder values ({subject}, {sender_name}, {link}, {mailbox} …) for
    templating.render().
    """
    mail: "MailView"
    rule: "Rule"
    graph: "GraphClient"       # client for the mailbox the mail came from
    config: "Config"
    template_vars: dict[str, str]
    http: Any                  # requests.Session
    watch: dict | None = None  # 4.11: set for an alert of the watch (no real mail): event, rule, mailbox, last_seen …


REGISTRY: dict[str, Any] = {}        # action name -> the single instance of its class


def register(cls: type) -> type:
    """Class decorator: create one instance of the action and register it under `cls.name`."""
    REGISTRY[cls.name] = cls()
    return cls


def get_actions() -> dict[str, Any]:
    """All registered actions (name -> instance) – the same dict object every time."""
    return REGISTRY


# import the action modules so their @register decorators run (at the end: they import ActionContext etc. from here)
from . import executor, mail, messagerouter, teams, webhook  # noqa: E402,F401
