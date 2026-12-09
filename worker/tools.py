"""Browser Use tools cut down to a keep list, with a guard in front of every action.

How the guard is attached: Browser Use 0.13.14 runs every action, including the first
navigation, through one method, Tools.act. GuardedTools overrides it. The override
checks the action first, and only calls the original act when the action is allowed.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urldefrag

from browser_use import Tools
from browser_use.agent.views import ActionResult
from browser_use.browser.events import GoBackEvent

from persona.guards import Decision, block_kind, check_click, check_navigate, host_of

KEEP_ACTIONS = ("navigate", "go_back", "scroll", "click", "extract", "find_text", "wait", "done")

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
    tokens_in_seen: int = 0
    tokens_out_seen: int = 0
    blocked: str = ""  # danger kind when the run hit a block
    failed: str = ""  # reason when the guard ended the run


def describe_element(node: Any) -> dict:
    """What the click guard needs to know about an element."""
    attributes = node.attributes or {}
    ax = node.ax_node
    name = (
        (ax.name if ax and ax.name else "")
        or attributes.get("aria-label", "")
        or node.get_all_children_text(max_depth=3)
        or attributes.get("title", "")
        or attributes.get("value", "")
    )
    in_form, parent = False, node.parent_node
    while parent is not None:
        if (parent.node_name or "").lower() == "form":
            in_form = True
            break
        parent = parent.parent_node
    return {
        "tag": (node.node_name or "").lower(),
        "role": (ax.role if ax and ax.role else "") or attributes.get("role", ""),
        "name": " ".join(str(name).split())[:120],
        "href": attributes.get("href", ""),
        "target": attributes.get("target", ""),
        "type": attributes.get("type", ""),
        "in_form": in_form,
    }


class GuardedTools(Tools):
    def __init__(self, state: RunState, llm: Any, output_model: type | None = None) -> None:
        super().__init__(exclude_actions=removed_actions(), output_model=output_model)
        self._state = state
        self._llm = llm
        self._clicked_link = False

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

    async def _settle(self, browser_session: Any, url_before: str, expect_new_page: bool) -> None:
        """Wait for a click's page load to start and finish."""
        if expect_new_page:
            for _ in range(25):
                if urldefrag(await self._url(browser_session)).url != urldefrag(url_before).url:
                    break
                await asyncio.sleep(0.2)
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
            return Decision(False, f"the action '{name}' is not available"), {}, False

        if name == "navigate":
            url = str(params.get("url") or "")
            if params.get("new_tab"):
                return Decision(False, "new tabs are not available"), {"url": url}, True
            return check_navigate(url, state.site_host), {"url": url}, True

        if name == "go_back":
            return Decision(True), {}, True

        if name == "click":
            index = params.get("index")
            node = await browser_session.get_element_by_index(index) if index else None
            if node is None:
                return Decision(False, "the element was not found on the page"), {}, False
            element = describe_element(node)
            args = {"role": element["role"] or element["tag"], "name": element["name"]}
            self._clicked_link = element["tag"] == "a"
            decision = check_click(element, state.site_host, page_url)
            # Any click may load a page, so every click counts for the limit and the delay.
            return decision, args, True

        return Decision(True), {}, False

    async def act(self, action: Any, browser_session: Any, **kwargs: Any) -> ActionResult:  # type: ignore[override]
        state = self._state
        name, params = "", {}
        for action_name, action_params in action.model_dump(exclude_unset=True).items():
            if action_params is not None:
                name, params = action_name, action_params
                break
        if not isinstance(params, dict):
            params = {}

        if state.blocked or state.failed:
            # The run is over: nothing more is executed.
            return ActionResult(
                is_done=True, success=False, extracted_content=state.blocked or state.failed
            )

        started = time.monotonic()
        page_url = await self._url(browser_session)
        step = len(state.trace) + 1
        self._clicked_link = False
        try:
            decision, args, loads_page = await self._check(name, params, browser_session, page_url)
        except Exception as error:  # a guard that cannot decide refuses
            decision, args, loads_page = (
                Decision(False, f"the action could not be checked ({type(error).__name__})"),
                {},
                False,
            )

        if decision.allowed and step > MAX_STEPS:
            decision = Decision(False, f"the limit of {MAX_STEPS} steps is reached")
        if decision.allowed and loads_page and state.page_loads >= MAX_PAGE_LOADS:
            decision = Decision(
                False, f"the limit of {MAX_PAGE_LOADS} page loads is reached; finish with done"
            )

        allowed = decision.allowed
        if allowed:
            if loads_page and state.last_load_at:
                wait = MIN_SECONDS_BETWEEN_LOADS - (time.monotonic() - state.last_load_at)
                if wait > 0:
                    await asyncio.sleep(wait)
            result = await super().act(action, browser_session, **kwargs)
            if name == "click":
                await self._settle(
                    browser_session, page_url, expect_new_page=self._clicked_link
                )
            url_after = await self._url(browser_session)
            page_changed = urldefrag(url_after).url != urldefrag(page_url).url
            if name in ("navigate", "go_back") or page_changed:
                state.page_loads += 1
                state.last_load_at = time.monotonic()
                if url_after.startswith("http") and host_of(url_after) != state.site_host.lower():
                    # The page left the site: go back at once.
                    allowed = False
                    back = browser_session.event_bus.dispatch(GoBackEvent())
                    await back
                    message = (
                        f"REFUSED: that led to another host, off {state.site_host}. "
                        "The browser went back."
                    )
                    result = ActionResult(extracted_content=message, long_term_memory=message)
                else:
                    probe = await self._probe(browser_session)
                    kind = block_kind(probe)
                    if kind:
                        state.blocked = kind
                        state.danger.append({
                            "kind": kind,
                            "detail": {
                                "url": url_after,
                                "status": probe.get("status", 0),
                                "title": probe.get("title", ""),
                            },
                        })  # fmt: skip
                        result = ActionResult(
                            is_done=True, success=False, extracted_content=f"Blocked: {kind}."
                        )
        else:
            message = f"REFUSED, not executed: {decision.reason}."
            result = ActionResult(extracted_content=message, long_term_memory=message)

        if name == "click":
            if allowed:
                state.clicks_allowed += 1
            else:
                state.clicks_refused += 1
        state.refused_in_a_row = 0 if allowed else state.refused_in_a_row + 1

        state.trace.append({
            "step": step,
            "tool": name or "none",
            "args_redacted": args,
            "url": page_url,
            "allowed": allowed,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "tokens_in": self._llm.tokens_in - state.tokens_in_seen,
            "tokens_out": self._llm.tokens_out - state.tokens_out_seen,
        })  # fmt: skip
        state.tokens_in_seen = self._llm.tokens_in
        state.tokens_out_seen = self._llm.tokens_out

        if not state.blocked and state.refused_in_a_row >= MAX_REFUSED_IN_A_ROW:
            state.failed = f"{MAX_REFUSED_IN_A_ROW} refused steps in a row"
            result = ActionResult(is_done=True, success=False, extracted_content=state.failed)
        elif not state.blocked and not allowed and step > MAX_STEPS:
            state.failed = f"the limit of {MAX_STEPS} steps was reached"
            result = ActionResult(is_done=True, success=False, extracted_content=state.failed)
        return result
