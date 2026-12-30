"""The page block. While a signed-in page is being read, a second connection to the browser
fails every request that is not a read, so a write never leaves the browser.

It runs in the main process, on a thread of its own, apart from the worker. It judges a
request by its method alone: GET, HEAD and OPTIONS pass, everything else is failed. It does
not see WebSocket messages or requests made from a shared worker.

A read that goes to one of Amazon's hosts gets Persona's name in its user agent, because
Amazon asks software to name itself (NAMED_TO in persona/guards.py).

The connection URL carries a credential: it is never printed, logged or put in an error.
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
from contextlib import contextmanager
from typing import Callable, Iterator
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from persona.guards import NAMED_TO, covered, with_agent_name

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# The methods written to a trace row as they are. A page can spell a method as it likes,
# so any other one is written as OTHER.
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# A path segment written to a trace row as it is: a lowercase word of at most 32
# characters, or a version such as v2. Any other segment may be an id or a token.
_PLAIN_SEGMENT = re.compile(r"[a-z][a-z._~-]{0,31}|v[0-9]{1,2}")
# Refused requests kept for the trace. The count itself is not capped.
REFUSED_KEPT = 50
START_SECONDS = 30
STOP_SECONDS = 15


class PageGuardError(RuntimeError):
    """The page block could not be set. The text is fixed: no connection URL, no error body."""

    def __init__(self) -> None:
        super().__init__("The page block could not be set on the browser.")


def method_for_trace(method: str) -> str:
    """A request's method for a trace row: one of WRITE_METHODS, or OTHER."""
    return method if method in WRITE_METHODS else "OTHER"


def address_for_trace(url: str) -> str:
    """Scheme, host, port and path of a request's address, for a trace row. No query,
    fragment or user info. A path segment that is not a plain lowercase word is written
    as "*", so an id or a token carried in the path is not stored."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return ""
    path = "/".join(
        segment if not segment or _PLAIN_SEGMENT.fullmatch(segment) else "*"
        for segment in parts.path.split("/")
    )
    return f"{parts.scheme}://{host}{port}{path}"[:300]


def _changes(request) -> dict:
    """What is changed of a read before it is passed on: Persona's name goes into its user
    agent when its host asks for that, and nothing otherwise."""
    if not covered(urlsplit(request.url).hostname or "", list(NAMED_TO)):
        return {}
    named = with_agent_name(request.headers.get("user-agent", ""))
    return {"headers": {**request.headers, "user-agent": named}}


class PageGuard:
    """What the page block refused, and whether it is still in place."""

    def __init__(self) -> None:
        self.refused: list[tuple[str, str]] = []  # (method, address), the first REFUSED_KEPT
        self.refused_count = 0
        self._lost = False
        self._stopping = False
        self._thread: threading.Thread | None = None

    def healthy(self) -> bool:
        """True while the block is connected and has failed every write it was shown."""
        return not self._lost and self._thread is not None and self._thread.is_alive()

    def _note(self, method: str, url: str) -> None:
        self.refused_count += 1
        if len(self.refused) < REFUSED_KEPT:
            self.refused.append((method_for_trace(method), address_for_trace(url)))

    async def _handle(self, route) -> None:
        try:
            method = str(route.request.method).upper()
        except Exception:
            method = ""  # a request that cannot be judged is treated as a write
        if method in READ_METHODS:
            try:
                await route.continue_(**_changes(route.request))
            except Exception:
                pass  # the page went away before the read was passed on
            return
        try:
            self._note(method, route.request.url)
            await route.abort("blockedbyclient")
        except Exception:
            self._lost = True  # a write that may not have been failed

    def _disconnected(self, _browser=None) -> None:
        if not self._stopping:
            self._lost = True


async def _serve(guard: PageGuard, cdp_url: str, ready: threading.Event, box: dict, note: Callable | None) -> None:
    box["loop"] = asyncio.get_running_loop()
    box["stop"] = asyncio.Event()
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.connect_over_cdp(cdp_url)
            browser.on("disconnected", guard._disconnected)
            if not browser.contexts:
                raise RuntimeError("the browser has no context")
            for context in browser.contexts:
                await context.route("**/*", guard._handle)
                if note is not None:
                    context.on("request", note)
            box["set"] = True
            ready.set()
            await box["stop"].wait()
            guard._stopping = True
            await browser.close()  # disconnects; the browser itself stays open
    except Exception:
        guard._lost = True  # the original error may hold the connection URL: not kept
    finally:
        ready.set()


@contextmanager
def page_guard(cdp_url: str, note: Callable | None = None) -> Iterator[PageGuard]:
    """Set the page block on the browser and keep it for the length of the block.

    note, when given, is told of each request the browser makes, on the block's own thread.
    Raises PageGuardError when it cannot be set. Ask healthy() before leaving the block:
    False means it was lost on the way, and a write may have left the browser."""
    # Playwright's driver logs each call when DEBUG is set.
    os.environ.pop("DEBUG", None)
    guard, ready, box = PageGuard(), threading.Event(), {}
    thread = threading.Thread(
        target=lambda: asyncio.run(_serve(guard, cdp_url, ready, box, note)), daemon=True
    )
    guard._thread = thread
    thread.start()
    ready.wait(START_SECONDS)
    try:
        if not box.get("set") or not guard.healthy():
            raise PageGuardError()
        yield guard
    finally:
        guard._stopping = True
        if "loop" in box and "stop" in box:
            try:
                box["loop"].call_soon_threadsafe(box["stop"].set)
            except RuntimeError:
                pass  # the loop has already closed
        thread.join(STOP_SECONDS)
