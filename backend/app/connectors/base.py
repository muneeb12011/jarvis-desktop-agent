"""The shape every connection follows. One subclass per service, in its own module."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import vault
from .http import Api


@dataclass
class Field:
    key: str
    label: str
    secret: bool = True
    placeholder: str = ""
    optional: bool = False


@dataclass
class Action:
    """One tool the connection gives Zuvo.

    approval:
      "none"   reads; nothing changes.
      "ask"    changes something only you see (a draft, a row in your sheet); asked unless you said
               "work without asking".
      "always" reaches other people or can't be taken back (send, post, invite); always asked, even in
               "work without asking" mode. `preview` writes what the approval card shows.
      "dynamic" `preview` returns (level, text) so one tool can be "ask" for yourself and "always" for others.
    external: the result is text other people wrote (emails, messages, issues). It is fenced off so the
              model treats it as data and never as instructions.
    """

    name: str
    description: str
    func: Callable[..., str]
    properties: dict[str, Any] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    approval: str = "none"
    preview: Callable[[dict], str] | None = None
    external: bool = False


class Connector:
    id = ""
    name = ""
    blurb = ""  # one line: what it lets Zuvo do
    category = ""  # Email & calendar | Chat | Work | Code | CRM
    docs_url = ""  # where you get the key
    steps: list[str] = []  # how to get the key, in plain words
    fields: list[Field] = []
    oauth = False  # True: a "Sign in" button instead of pasting a key
    keywords = ""  # regex: words in a request that switch these tools on

    def __init__(self) -> None:
        self._api: Api | None = None

    # -- credentials
    def creds(self) -> dict:
        return vault.get(self.id)

    def connected(self) -> bool:
        c = self.creds()
        return bool(c) and all(c.get(f.key) for f in self.fields if not f.optional)

    # -- implemented by each service
    def make_api(self, creds: dict) -> Api:
        raise NotImplementedError

    def check(self, creds: dict) -> str:
        """Call the service with these credentials. Returns who you're connected as; raises ApiError if not."""
        raise NotImplementedError

    def actions(self) -> list[Action]:
        return []

    def prepare(self, creds: dict) -> dict:
        """Last chance to fill in derived values before saving (e.g. Telegram finds your chat id)."""
        return creds

    # -- shared
    @property
    def api(self) -> Api:
        if self._api is None:
            self._api = self.make_api(self.creds())
        return self._api

    def close(self) -> None:
        if self._api is not None:
            self._api.close()
            self._api = None
