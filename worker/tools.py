"""Browser Use tools cut down to a keep list, with a guard in front of every action.

How the guard is attached: Browser Use 0.13.14 runs every action, including the first
navigation, through one method, Tools.act. GuardedTools overrides it. The override
checks the action first, and only calls the original act when the action is allowed.

Reader mode is for a signed-in browser: RunState.read_addresses holds the job's approved
addresses. Only those addresses are opened and no button is pressed. A page counts as
opened when it is confirmed: the next navigate, click, extract or done begins with the
browser still on it, and the block check ran and found no block.

In reader mode extract does not run Browser Use's own extract. On a confirmed order page
the guard reads the page's text with READ_PAGE_JS and posts it to the main process. A
purchase history is read with READ_HISTORY_JS instead. The text is written
nowhere in the worker, and the agent is told "Page read." and nothing from the page.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urldefrag

from browser_use import Tools
from browser_use.agent.views import ActionResult
from browser_use.browser.events import GoBackEvent
from browser_use.tools.registry.views import ActionModel
from browser_use.tools.views import NavigateAction
from pydantic import create_model

from persona.guards import (
    Decision,
    approved_address,
    block_kind,
    order_page,
    read_page,
    check_arguments,
    check_click,
    check_landing,
    check_navigate,
    history_page,
    is_link,
    link_address,
    text_for_trace,
)
from persona.page_read import MAX_FIELDS, MAX_PAGE_CHARS, MAX_ROWS, READ_HISTORY_JS, READ_PAGE_JS
from worker.chat_model import strip_code_fence

KEEP_ACTIONS = ("navigate", "scroll", "click", "extract", "wait", "done")

# A click on a link is run as a navigation to the link's address, so the page's own click
# handlers do not run.
NavigateOnly = create_model(
    "NavigateOnly", __base__=ActionModel, navigate=(NavigateAction | None, None)
)

_ACTION_NAME = re.compile(r"[a-z_]{1,40}")

MAX_STEPS = 25
MAX_PAGE_LOADS = 15
MIN_SECONDS_BETWEEN_LOADS = 2.0
MAX_REFUSED_IN_A_ROW = 3

# Read-only look at the page that just loaded: its HTTP status and block markers.
_PROBE_JS = r"""(() => {
  const nav = performance.getEntriesByType('navigation')[0];
  const title = document.title || '';
  return {
    status: (nav && nav.responseStatus) || 0,
    ready: document.readyState,
    title: title.slice(0, 120),
    captcha_visible: [...document.querySelectorAll(
      'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"]'
    )].some((frame) => {
      const box = frame.getBoundingClientRect();
      const style = getComputedStyle(frame);
      return box.width > 1 && box.height > 1 && style.display !== 'none'
        && style.visibility !== 'hidden' && (!frame.checkVisibility || frame.checkVisibility());
    }),
    // Visible text of the page itself; text inside a CAPTCHA frame is not part of it.
    text_chars: ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ').trim().length,
    challenge: /just a moment|attention required|verify you are human|checking your browser/i.test(title)
      || !!document.querySelector('#challenge-form, #challenge-running, #cf-challenge-running'),
  };
})()"""


def removed_actions() -> list[str]:
    """Every built-in action that is not on the keep list."""
    return sorted(set(Tools().registry.registry.actions) - set(KEEP_ACTIONS))


@dataclass
class RunState:
    site_host: str
    trace: list[dict] = field(default_factory=list)
    danger: list[dict] = field(default_factory=list)
    page_loads: int = 0
    clicks_allowed: int = 0
    clicks_refused: int = 0
    refused_in_a_row: int = 0
    last_load_at: float = 0.0
    last_url: str = ""  # the last page address the guard saw
    tokens_in_seen: int = 0
    tokens_out_seen: int = 0
    blocked: str = ""  # danger kind when the run hit a block
    failed: str = ""  # reason when the guard ended the run
    read_addresses: list[str] | None = None  # reader mode: the approved addresses
    pages_opened: int = 0  # reader mode: approved pages that were confirmed
    landed_on: str = ""  # reader mode: the approved address that loaded and is not yet confirmed
    confirmed_page: str = ""  # reader mode: the confirmed address the browser has not left since
    # reader mode: the pages confirmed that show orders, an order page or a purchase history
    order_pages: set = field(default_factory=set)


def write_trace_row(
    state: RunState,
    llm: Any,
    tool: str,
    args: dict,
    url: str,
    allowed: bool,
    code: str,
    started: float,
) -> dict:
    """The one writer of trace rows. Rows are numbered in the order they are written, and
    each takes the tokens used since the row before it."""
    row = {
        "step": len(state.trace) + 1,
        "tool": tool or "none",
        "args_redacted": args,
        "url": url,
        "allowed": allowed,
        "reason_code": None if allowed else code,
        "latency_ms": int((time.monotonic() - started) * 1000),
        "tokens_in": llm.tokens_in - state.tokens_in_seen,
        "tokens_out": llm.tokens_out - state.tokens_out_seen,
    }
    state.trace.append(row)
    state.tokens_in_seen = llm.tokens_in
    state.tokens_out_seen = llm.tokens_out
    return row


def record_invalid_reply(state: RunState, llm: Any, reply: str) -> dict:
    """Write one refused row for a model reply that failed the reply schema.

    The tool is the name of the reply's first action when that can be read, else "none".
    The row does not count toward the refusals in a row that end a run.
    """
    tool = ""
    try:
        first = json.loads(strip_code_fence(reply))["action"][0]
        name = next(iter(first))
        if isinstance(first, dict) and isinstance(name, str) and _ACTION_NAME.fullmatch(name):
            tool = name
    except Exception:
        tool = ""
    code = "action_not_available" if tool and tool not in KEEP_ACTIONS else "reply_not_valid"
    return write_trace_row(state, llm, tool, {}, state.last_url, False, code, time.monotonic())


def describe_element(node: Any) -> dict:
    """What the click guard needs to know about an element."""
    attributes = node.attributes or {}
    ax = node.ax_node
    # Never from the value attribute: a form field's value is not a name.
    name = (
        (ax.name if ax and ax.name else "")
        or attributes.get("aria-label", "")
        or node.get_all_children_text(max_depth=3)
        or attributes.get("title", "")
    )
    # A form attribute ties a button to a form it does not sit in.
    in_form, in_frame, parent = "form" in attributes, False, node.parent_node
    while parent is not None:
        parent_name = (parent.node_name or "").lower()
        if parent_name == "form":
            in_form = True
        if parent_name in ("iframe", "frame"):
            in_frame = True
        parent = parent.parent_node
    return {
        "tag": (node.node_name or "").lower(),
        "role": (ax.role if ax and ax.role else "") or attributes.get("role", ""),
        "name": " ".join(str(name).split()),  # whole: the button rule needs the exact name
        "href": attributes.get("href", ""),
        "target": attributes.get("target", ""),
        "type": attributes.get("type", ""),
        "in_form": in_form,
        "in_frame": in_frame,
    }


class GuardedTools(Tools):
    def __init__(self, state: RunState, llm: Any, output_model: type | None = None) -> None:
        super().__init__(exclude_actions=removed_actions(), output_model=output_model)
        self._state = state
        self._llm = llm
        self._link_url = ""  # set when the checked click is a link: the address to open

    async def _url(self, browser_session: Any) -> str:
        try:
            return await browser_session.get_current_page_url()
        except Exception:
            return ""

    async def _probe(self, browser_session: Any) -> dict:
        try:
            cdp_session = await browser_session.get_or_create_cdp_session()
            result = await cdp_session.cdp_client.send.Runtime.evaluate(
                params={"expression": _PROBE_JS, "returnByValue": True},
                session_id=cdp_session.session_id,
            )
            value = result.get("result", {}).get("value")
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def _record_block(self, kind: str, url: str, probe: dict) -> None:
        """The run hit a block: one danger row, and the run ends blocked."""
        self._state.blocked = kind
        self._state.landed_on = ""
        detail = {"url": url, "status": probe.get("status", 0), "title": probe.get("title", "")}
        if self._state.read_addresses is not None:
            del detail["title"]  # signed in, a page's title is page text
        self._state.danger.append({"kind": kind, "detail": detail})

    async def _read_page(self, browser_session: Any) -> object:
        """What the page's script returned, or None when it could not run. A purchase
        history has a script of its own. Every other page is read with READ_PAGE_JS."""
        history = history_page(self._state.confirmed_page, self._state.read_addresses)
        try:
            cdp_session = await browser_session.get_or_create_cdp_session()
            result = await cdp_session.cdp_client.send.Runtime.evaluate(
                params={"expression": READ_HISTORY_JS if history else READ_PAGE_JS, "returnByValue": True},
                session_id=cdp_session.session_id,
            )
            return result.get("result", {}).get("value")
        except Exception:
            return None

    async def _give_page(self, browser_session: Any, page_url: str) -> dict | None:
        """Read the page's text and post it to the main process. The text is kept nowhere
        here. Returns three numbers for the trace row, or None when the text is empty or
        the main process did not take it."""
        value = await self._read_page(browser_session)
        # The value must be an object whose text is a string. Anything else is an empty text.
        text = value.get("text") if isinstance(value, dict) else None
        text = text[:MAX_PAGE_CHARS] if isinstance(text, str) else ""
        if not text:
            return None

        def whole(name: str, most: int) -> int:
            number = value.get(name)
            if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= most:
                return 0
            return number

        try:
            if await self._llm.post_page(page_url, text) != 200:
                return None
        except Exception:
            return None
        return {"chars": len(text), "fields": whole("fields", MAX_FIELDS), "rows": whole("rows", MAX_ROWS)}

    async def _settle(self, browser_session: Any) -> None:
        """Wait for the page to be ready after a button click."""
        for _ in range(50):
            if (await self._probe(browser_session)).get("ready") == "complete":
                break
            await asyncio.sleep(0.2)

    async def _check(
        self, name: str, params: dict, browser_session: Any, page_url: str
    ) -> tuple[Decision, dict, bool]:
        """Return (decision, redacted args for the trace, whether the action loads a page)."""
        state = self._state
        if name not in KEEP_ACTIONS:
            return (
                Decision(False, f"the action '{name}' is not available", "action_not_available"),
                {},
                False,
            )
        reader = state.read_addresses is not None
        not_approved = Decision(
            False, "the address is not on the approved list", "address_not_approved"
        )
        loads_page = name in ("navigate", "click")
        decision, args = check_arguments(name, params)
        if not decision.allowed:
            return decision, args, loads_page

        if reader and name == "extract":
            # Only a page that is read (read_page), is confirmed and has not been left
            # since is read.
            if page_url != state.confirmed_page or not read_page(page_url, state.read_addresses):
                decision = not_approved
            return decision, args, False

        if name == "navigate":
            decision = check_navigate(params["url"], state.site_host)
            if decision.allowed and reader:
                if not approved_address(params["url"], state.read_addresses):
                    decision = not_approved
            return decision, args, True

        if name == "click":
            node = await browser_session.get_element_by_index(params["index"])
            if node is None:
                return (
                    Decision(False, "the element was not found on the page", "element_not_found"),
                    {},
                    True,
                )
            element = describe_element(node)
            args = {
                "role": text_for_trace(element["role"] or element["tag"], 40),
                "name": text_for_trace(element["name"], 120),
            }
            if reader:
                del args["name"]  # signed in, a link's text is page text
            decision = check_click(element, state.site_host, page_url)
            if decision.allowed and reader and not is_link(element):
                decision = Decision(
                    False, "no button can be pressed when signed in", "button_not_listed"
                )
            if decision.allowed and is_link(element):
                # The address that is opened is this value, checked here as it stands.
                target = link_address(element, page_url)
                decision = check_navigate(target, state.site_host)
                if decision.allowed and reader:
                    if not approved_address(target, state.read_addresses):
                        decision = not_approved
                if decision.allowed:
                    self._link_url = target
                    args["url"] = text_for_trace(target, 500)
            # Any click may load a page, so every click counts for the limit and the delay.
            return decision, args, True

        return decision, args, False

    async def act(self, action: Any, browser_session: Any, **kwargs: Any) -> ActionResult:  # type: ignore[override]
        state = self._state
        name, params = "", {}
        for action_name, action_params in action.model_dump(exclude_unset=True).items():
            if action_params is not None:
                name, params = action_name, action_params
                break

        if state.blocked or state.failed:
            # The run is over: nothing more is executed.
            return ActionResult(
                is_done=True, success=False, extracted_content=state.blocked or state.failed
            )

        started = time.monotonic()
        page_url = await self._url(browser_session)
        state.last_url = page_url
        step = len(state.trace) + 1
        self._link_url = ""
        blocked_now = ""
        if state.landed_on and name in ("navigate", "click", "extract", "done"):
            # Reader mode: the page that loaded is confirmed, or not, as this action begins.
            landed_on, state.landed_on = state.landed_on, ""
            if page_url == landed_on:
                probe = await self._probe(browser_session)
                blocked_now = block_kind(probe)
                if blocked_now:
                    self._record_block(blocked_now, page_url, probe)
                elif probe:
                    state.pages_opened += 1
                    state.confirmed_page = page_url
                    if order_page(page_url, state.read_addresses) or history_page(
                        page_url, state.read_addresses
                    ):
                        state.order_pages.add(page_url)
                # A block check that could not run confirms nothing: the page is not
                # counted and cannot be read.
        try:
            if blocked_now:
                # The action that was about to begin is not run.
                decision, args, loads_page = (
                    Decision(False, f"the page is a block ({blocked_now})", "page_blocked"),
                    {},
                    False,
                )
            else:
                decision, args, loads_page = await self._check(
                    name, params, browser_session, page_url
                )
        except Exception as error:  # a guard that cannot decide refuses
            decision, args, loads_page = (
                Decision(
                    False,
                    f"the action could not be checked ({type(error).__name__})",
                    "check_failed",
                ),
                {},
                False,
            )

        if decision.allowed and step > MAX_STEPS:
            decision = Decision(False, f"the limit of {MAX_STEPS} steps is reached", "limit_steps")
        if decision.allowed and loads_page and state.page_loads >= MAX_PAGE_LOADS:
            decision = Decision(
                False,
                f"the limit of {MAX_PAGE_LOADS} page loads is reached; finish with done",
                "limit_page_loads",
            )

        allowed, code = decision.allowed, decision.code
        if allowed:
            if loads_page and state.last_load_at:
                wait = MIN_SECONDS_BETWEEN_LOADS - (time.monotonic() - state.last_load_at)
                if wait > 0:
                    await asyncio.sleep(wait)
            if state.read_addresses is not None and name == "extract":
                # Browser Use's own extract is not run.
                given = await self._give_page(browser_session, page_url)
                if given is not None:
                    # Three numbers and nothing from the page.
                    args = {**args, **given}
                    result = ActionResult(extracted_content="Page read.", long_term_memory="Page read.")
                else:
                    allowed, code = False, "page_not_taken"
                    message = "REFUSED, not executed: the page was not taken."
                    result = ActionResult(extracted_content=message, long_term_memory=message)
            elif self._link_url:
                # A link is opened, not clicked.
                opened = NavigateOnly(navigate=NavigateAction(url=self._link_url, new_tab=False))
                result = await super().act(opened, browser_session, **kwargs)
            else:
                result = await super().act(action, browser_session, **kwargs)
                if name == "click":
                    await self._settle(browser_session)
            url_after = await self._url(browser_session)
            page_changed = urldefrag(url_after).url != urldefrag(page_url).url
            if name == "navigate" or self._link_url or page_changed:
                state.confirmed_page = ""  # the browser left the page it was on
                state.page_loads += 1
                state.last_load_at = time.monotonic()
                landing = check_landing(url_after, state.site_host)
                where = f"https on {state.site_host}"
                if state.read_addresses is not None:
                    # Signed in: the page that loaded must itself be an approved address.
                    where = "on the approved list"
                    if approved_address(url_after, state.read_addresses):
                        landing = Decision(True)
                        state.landed_on = url_after  # counted when it is confirmed
                    else:
                        landing = Decision(False, "", "address_not_approved")
                        state.landed_on = ""
                if not landing.allowed:
                    # The page left the site: go back at once.
                    allowed, code = False, landing.code
                    back = browser_session.event_bus.dispatch(GoBackEvent())
                    await back
                    message = f"REFUSED: that led to a page that is not {where}. The browser went back."
                    result = ActionResult(extracted_content=message, long_term_memory=message)
                else:
                    probe = await self._probe(browser_session)
                    kind = block_kind(probe)
                    if kind:
                        self._record_block(kind, url_after, probe)
                        result = ActionResult(
                            is_done=True, success=False, extracted_content=f"Blocked: {kind}."
                        )
            state.last_url = await self._url(browser_session)
        else:
            message = f"REFUSED, not executed: {decision.reason}."
            result = ActionResult(extracted_content=message, long_term_memory=message)

        if name == "click":
            if allowed:
                state.clicks_allowed += 1
            else:
                state.clicks_refused += 1
        state.refused_in_a_row = 0 if allowed else state.refused_in_a_row + 1

        write_trace_row(state, self._llm, name, args, page_url, allowed, code, started)

        if blocked_now:
            result = ActionResult(
                is_done=True, success=False, extracted_content=f"Blocked: {blocked_now}."
            )
        elif not state.blocked and state.refused_in_a_row >= MAX_REFUSED_IN_A_ROW:
            state.failed = f"{MAX_REFUSED_IN_A_ROW} refused steps in a row"
            result = ActionResult(is_done=True, success=False, extracted_content=state.failed)
        elif not state.blocked and not allowed and step > MAX_STEPS:
            state.failed = f"the limit of {MAX_STEPS} steps was reached"
            result = ActionResult(is_done=True, success=False, extracted_content=state.failed)
        return result
