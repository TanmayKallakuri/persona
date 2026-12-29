"""Rules that can fill a role in place of a model.

A rule takes the chat messages a model would be sent and returns the reply text. A role
names one in models.toml as rule:<name>.

RULES holds the rules that are plain functions. JOB_RULES holds the rules that keep state
for one job: a new object is made for each job and called once per turn.
"""

from __future__ import annotations

import json
import re
from typing import Callable
from urllib.parse import urljoin

from persona.guards import approved_address, check_navigate, host_of, read_page


def first_job(messages: list) -> str:
    """The main slot's first rule: pick the first candidate, or stop when there is none."""
    content = next(m["content"] for m in reversed(messages) if m.get("role") == "user")
    candidates = json.loads(content)["candidates"]
    return json.dumps({"choice": candidates[0]["id"] if candidates else "stop"})


WAIT_SECONDS = 3  # Browser Use sleeps one second less than asked, so a wait of 1 does nothing
MAX_PATTERN_PAGES = 6
EXTRACT_QUERY = "read"
_AFTER_OPEN, _AFTER_WAIT, _AFTER_EXTRACT = "after_open", "after_wait", "after_extract"

_STATE_OPEN, _STATE_CLOSE = "<browser_state>", "</browser_state>"
_CURRENT_TAB = re.compile(r"^Current tab: (\S+)$", re.MULTILINE)
_HREF = re.compile(r"href=(\S+)")


def _first_user_text(messages: list) -> str:
    """The text of the first user message: Browser Use's state message. Its own notes
    follow as further user messages, and are never read."""
    for message in messages:
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "\n".join(
                    part["text"]
                    for part in content
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                )
            return ""
    return ""


def _browser_state(text: str) -> str:
    """The <browser_state> block. The first opening tag is the real one: nothing from the
    page comes before it."""
    start = text.find(_STATE_OPEN)
    if start < 0:
        return ""
    end = text.rfind(_STATE_CLOSE)
    return text[start + len(_STATE_OPEN) : end if end > start else len(text)]


def _current_address(state: str) -> str:
    """The address on the Tab line of the current tab, or "" when it cannot be read."""
    current = _CURRENT_TAB.search(state)
    if current is None:
        return ""
    tab = re.search(rf"^Tab {re.escape(current.group(1))}: (\S+)", state, re.MULTILINE)
    return tab.group(1) if tab else ""


class ReaderPages:
    """Job-local approved addresses and the worker's single-action reply format."""

    def __init__(self, read_addresses: list[str]) -> None:
        self._addresses = read_addresses  # as given: a list with kinds keeps them
        self._patterns = [address for address in self._addresses if address.endswith("/*")]
        exact = [address for address in self._addresses if not address.endswith("/*")]
        # The worker's first action opens the first address.
        self._queue = [address for address in dict.fromkeys(exact[1:]) if address != exact[0]]
        self._seen = set(exact)
        self._pattern_pages = 0
        self._opened: set[str] = set()

    @staticmethod
    def _state(messages: list) -> tuple[str, str]:
        state = _browser_state(_first_user_text(messages))
        return state, _current_address(state)

    def _reply(self, action: dict) -> str:
        return json.dumps(
            {
                "evaluation_previous_goal": "ok",
                "memory": "walking",
                "next_goal": "next",
                "action": [action],
            }
        )

    def _queue_links(self, state: str, current: str) -> None:
        for value in _HREF.findall(state):
            if self._pattern_pages >= MAX_PATTERN_PAGES:
                return
            if value.endswith("..."):  # Browser Use cut a long value: it is not the address
                continue
            try:
                address = urljoin(current, value)
            except ValueError:
                continue
            if address in self._seen or not approved_address(address, self._patterns):
                continue
            if not check_navigate(address, host_of(current)).allowed:
                continue
            self._seen.add(address)
            self._queue.append(address)
            self._pattern_pages += 1


class ReaderWalk(ReaderPages):
    """The reader slot's first rule: open each approved page once, wait on it, read it
    when it is an order page, and finish.

    It reads the current address and the href values from <browser_state>, and nothing
    else. It never reads the task or the history, and it keeps no page text.
    """

    def __init__(self, read_addresses: list[str]) -> None:
        super().__init__(read_addresses)
        self._turn = _AFTER_OPEN

    def __call__(self, messages: list) -> str:
        if self._turn == _AFTER_OPEN:
            # The turn after a page was opened: let the page load its data.
            self._turn = _AFTER_WAIT
            return self._reply({"wait": {"seconds": WAIT_SECONDS}})
        state, current = self._state(messages)
        if self._turn == _AFTER_WAIT and read_page(current, self._addresses):
            # An order page, a saved-items page or a recently viewed page is read before
            # the next page is opened.
            self._turn = _AFTER_EXTRACT
            return self._reply({"extract": {"query": EXTRACT_QUERY}})
        self._turn = _AFTER_OPEN
        if approved_address(current, self._addresses):
            self._opened.add(current)
            self._queue_links(state, current)
        if self._queue:
            return self._reply({"navigate": {"url": self._queue.pop(0)}})
        return self._reply({"done": {"data": {"pages_opened": len(self._opened)}, "success": True}})


RULES: dict[str, Callable[[list], str]] = {"first_job": first_job}
JOB_RULES: dict[str, Callable[..., Callable[[list], str]]] = {"reader_walk": ReaderWalk}
