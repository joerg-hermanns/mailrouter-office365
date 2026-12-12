"""Action registry.

To add an action:
  1. write a class with `name`, `label`, `fields`, optional `validate(params) -> list[str]` and `run(ctx)`
  2. decorate it with @register and import its module at the bottom of this file
  3. it then shows up automatically in the rule form
`run` must raise an exception on failure – the mail then goes to the error folder.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..config import Config
    from ..graph import GraphClient
    from ..rules import MailView, Rule


class ActionError(Exception):
    """An action failed."""


@dataclass
class ActionContext:
    mail: "MailView"
    rule: "Rule"
    graph: "GraphClient"       # client for the mailbox the mail came from
    config: "Config"
    template_vars: dict[str, str]
    http: Any                  # requests.Session


REGISTRY: dict[str, Any] = {}


def register(cls: type) -> type:
    REGISTRY[cls.name] = cls()
    return cls


def get_actions() -> dict[str, Any]:
    return REGISTRY


# import modules so the actions register themselves
from . import executor, mail, messagerouter, teams, webhook  # noqa: E402,F401
