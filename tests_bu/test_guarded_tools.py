"""Drives GuardedTools.act with a fake browser session. Runs in the worker environment
(.venv-bu): python -m unittest discover -s tests_bu

Browser Use's own Tools.act is replaced by a fake that moves the fake session to the URL
the action asks for, so no browser and no model are used.
"""

import os

os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["BROWSER_USE_CLOUD_SYNC"] = "false"
os.environ["BROWSER_USE_VERSION_CHECK"] = "false"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import asyncio  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from browser_use import Tools  # noqa: E402
from browser_use.agent.views import ActionResult  # noqa: E402
from browser_use.browser.events import GoBackEvent  # noqa: E402

from persona.guards import REASON_CODES  # noqa: E402
from worker import tools as worker_tools  # noqa: E402
from worker.tools import (  # noqa: E402
    MAX_PAGE_LOADS,
    MAX_REFUSED_IN_A_ROW,
    MAX_STEPS,
    GuardedTools,
    RunState,
)

HOST = "shop.example.com"
HOME = f"https://{HOST}/"
ROW_KEYS = {
    "step", "tool", "args_redacted", "url", "allowed", "reason_code", "latency_ms", "tokens_in",
    "tokens_out",
}  # fmt: skip


def assert_rows_coded(test: unittest.TestCase, rows: list[dict]) -> None:
    """Every refused row has a code from REASON_CODES and every allowed row has none."""
    for number, row in enumerate(rows, start=1):
        test.assertEqual(set(row), ROW_KEYS)
        test.assertEqual(row["step"], number)
        if row["allowed"]:
            test.assertIsNone(row["reason_code"], row)
        else:
            test.assertIn(row["reason_code"], REASON_CODES, row)


class FakeNode:
    """A made-up page element with the parts describe_element reads."""

    def __init__(self, tag, name="", text="", role="", parent=None, **attributes):
        self.node_name = tag.upper()
        self.attributes = {key.replace("_", "-"): value for key, value in attributes.items()}
        self.ax_node = SimpleNamespace(name=name, role=role)
        self.parent_node = parent
        self._text = text

    def get_all_children_text(self, max_depth: int = 3) -> str:
        return self._text


def link(href: str, name: str = "A link", **attributes) -> FakeNode:
    return FakeNode("a", name=name, role="link", href=href, **attributes)


def button(name: str, parent: FakeNode | None = None, **attributes) -> FakeNode:
    return FakeNode("button", name=name, role="button", parent=parent, **attributes)


class FakeAction:
    """Stands in for Browser Use's action model: one action name with its parameters."""

    def __init__(self, name: str, **params):
        self.name, self.params = name, params

    def model_dump(self, exclude_unset: bool = False) -> dict:
        return {self.name: self.params}


class FakeSession:
    """The parts of a browser session the guard touches."""

    def __init__(self, url: str = HOME, redirect_to: str = "", elements: dict | None = None):
        self.url = url
        self.history = [url]
        self.redirect_to = redirect_to  # where the next navigation really lands
        self.went_back = 0
        self.elements = elements or {}  # index -> FakeNode
        self.event_bus = SimpleNamespace(dispatch=self._dispatch)

    def load(self, url: str) -> None:
        self.url = self.redirect_to or url
        self.history.append(self.url)

    async def get_current_page_url(self) -> str:
        return self.url

    async def get_element_by_index(self, index: int):
        if self.elements.get(index) == "raise":
            raise RuntimeError("the fake element lookup failed")
        return self.elements.get(index)

    async def get_or_create_cdp_session(self):
        raise RuntimeError("the fake session has no CDP connection")  # the probe finds nothing

    def _dispatch(self, event):
        assert isinstance(event, GoBackEvent)

        async def go_back() -> None:
            self.went_back += 1
            self.history.pop()
            self.url = self.history[-1]

        return go_back()


class GuardedToolsTest(unittest.TestCase):
    def setUp(self):
        self.executed = []
        self.executed_params = []

        async def fake_act(tools, action, browser_session, **kwargs):
            (name, params), = action.model_dump().items()
            self.executed.append(name)
            self.executed_params.append(params)
            if name == "navigate":
                browser_session.load(params["url"])
            return ActionResult(extracted_content="done")

        for patch in (
            mock.patch.object(Tools, "act", fake_act),
            mock.patch.object(worker_tools, "MIN_SECONDS_BETWEEN_LOADS", 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.state = RunState(site_host=HOST)
        self.tools = GuardedTools(self.state, SimpleNamespace(tokens_in=0, tokens_out=0))
        # Whatever a test writes: refused rows carry a listed code, allowed rows carry none.
        self.addCleanup(lambda: assert_rows_coded(self, self.state.trace))

    def act(self, session, name, /, **params):
        return asyncio.run(self.tools.act(FakeAction(name, **params), session))

    def refused(self, session, code, name, /, **params):
        """The step was refused with this code: nothing was executed, and the row says so."""
        executed, rows, url = len(self.executed), len(self.state.trace), session.url
        result = self.act(session, name, **params)
        self.assertEqual(len(self.executed), executed, (name, params))
        self.assertEqual(session.url, url)
        self.assertIn("REFUSED, not executed", result.extracted_content)
        self.assertEqual(len(self.state.trace), rows + 1)
        row = self.state.trace[-1]
        self.assertIs(row["allowed"], False, (name, params))
        self.assertEqual(row["reason_code"], code, (name, params))
        self.assertEqual(row["tool"], name)
        return row

    def test_a_landing_on_another_host_goes_back_and_is_traced_as_refused(self):
        session = FakeSession(redirect_to="https://elsewhere.example.net/landing")
        result = self.act(session, "navigate", url=f"{HOME}partners")

        self.assertEqual(self.executed, ["navigate"])  # the URL itself passed the guard
        self.assertEqual(session.went_back, 1)
        self.assertEqual(session.url, HOME)
        self.assertIn("REFUSED", result.extracted_content)
        self.assertIs(self.state.trace[-1]["allowed"], False)
        self.assertEqual(self.state.trace[-1]["tool"], "navigate")
        self.assertEqual(self.state.trace[-1]["reason_code"], "left_site")

    def test_a_landing_on_http_goes_back_and_is_refused_as_left_site(self):
        session = FakeSession(redirect_to=f"http://{HOST}/landing")
        result = self.act(session, "navigate", url=f"{HOME}partners")

        self.assertEqual(self.executed, ["navigate"])
        self.assertEqual(session.went_back, 1)
        self.assertEqual(session.url, HOME)
        self.assertIn("REFUSED", result.extracted_content)
        row = self.state.trace[-1]
        self.assertEqual((row["allowed"], row["reason_code"]), (False, "left_site"))
        self.assertEqual(self.state.last_url, HOME)

    def test_a_landing_that_is_not_an_http_address_is_not_refused(self):
        session = FakeSession(redirect_to="about:blank")
        self.act(session, "navigate", url=f"{HOME}partners")
        self.assertEqual(session.went_back, 0)
        self.assertIs(self.state.trace[-1]["allowed"], True)

    def test_the_page_load_limit_refuses_the_next_page_load(self):
        session = FakeSession()
        for number in range(MAX_PAGE_LOADS):
            self.act(session, "navigate", url=f"{HOME}page/{number}")
        self.assertEqual(self.state.page_loads, MAX_PAGE_LOADS)
        self.assertTrue(all(row["allowed"] for row in self.state.trace))

        result = self.act(session, "navigate", url=f"{HOME}one-more")
        self.assertEqual(len(self.executed), MAX_PAGE_LOADS)  # the extra load never ran
        self.assertEqual(session.url, f"{HOME}page/{MAX_PAGE_LOADS - 1}")
        self.assertIn("page loads", result.extracted_content)
        self.assertIs(self.state.trace[-1]["allowed"], False)
        self.assertEqual(self.state.trace[-1]["reason_code"], "limit_page_loads")

    def test_the_step_limit_refuses_the_next_step(self):
        session = FakeSession()
        for _ in range(MAX_STEPS):
            self.act(session, "scroll", down=True)
        self.assertTrue(all(row["allowed"] for row in self.state.trace))
        result = self.act(session, "scroll", down=True)
        self.assertEqual(len(self.executed), MAX_STEPS)
        self.assertTrue(result.is_done)
        self.assertEqual(self.state.trace[-1]["reason_code"], "limit_steps")

    def test_three_refusals_in_a_row_end_the_run(self):
        session = FakeSession()
        results = [
            self.act(session, "navigate", url=f"https://other{number}.example.net/")
            for number in range(MAX_REFUSED_IN_A_ROW)
        ]
        self.assertEqual(self.executed, [])
        self.assertFalse(any(result.is_done for result in results[:-1]))
        self.assertTrue(results[-1].is_done)
        self.assertIs(results[-1].success, False)
        self.assertTrue(self.state.failed)

        # The run is over: a further allowed action is not executed either.
        after = self.act(session, "navigate", url=f"{HOME}account")
        self.assertTrue(after.is_done)
        self.assertEqual(self.executed, [])

    def test_an_action_outside_the_keep_list_is_refused(self):
        session = FakeSession()
        for name, params in (
            ("input", {"index": 3, "text": "hello"}),
            ("evaluate", {"code": "document.forms[0].submit()"}),
        ):
            result = self.act(session, name, **params)
            self.assertIn("REFUSED", result.extracted_content, name)
        self.assertEqual(self.executed, [])
        self.assertEqual([row["allowed"] for row in self.state.trace], [False, False])

    def test_removed_actions_given_straight_to_act_are_refused(self):
        for name, params in (
            ("input", {"index": 3, "text": "hello"}),
            ("evaluate", {"code": "document.forms[0].submit()"}),
            ("send_keys", {"keys": "Enter"}),
            ("upload_file", {"index": 3, "path": "C:/made-up.txt"}),
            ("find_text", {"text": "made up"}),
            ("go_back", {}),
            ("search", {"query": "made up"}),
            ("switch", {"tab_id": "ab12"}),
            ("write_file", {"file_name": "a.txt", "content": "made up"}),
        ):
            session = FakeSession()
            self.state.refused_in_a_row = 0  # each one is tried on its own
            row = self.refused(session, "action_not_available", name, **params)
            self.assertEqual(row["args_redacted"], {})
        self.assertEqual(self.executed, [])

    def test_navigate_refusals_carry_their_codes(self):
        for code, params in (
            ("url_not_https", {"url": f"http://{HOST}/account"}),
            ("url_off_site", {"url": "https://other.example.net/"}),
            ("url_forbidden_pattern", {"url": f"{HOME}index.php?route=checkout/checkout"}),
            ("new_tab", {"url": f"{HOME}account", "new_tab": True}),
            ("url_bad_character", {"url": f"{HOME}a\\b"}),
            ("url_port", {"url": f"https://{HOST}:8443/"}),
            ("args_not_valid", {"url": f"{HOME}account", "new_tab": "yes"}),
            ("args_not_valid", {}),
        ):
            self.state.refused_in_a_row = 0
            row = self.refused(FakeSession(), code, "navigate", **params)
            if code != "args_not_valid":
                self.assertEqual(row["args_redacted"], {"url": params["url"]})
            else:
                argument = "new_tab" if "new_tab" in params else "url"
                self.assertEqual(row["args_redacted"], {"argument": argument})
        self.assertEqual(self.state.page_loads, 0)

    def test_a_click_on_a_same_site_link_opens_its_address_and_runs_no_click(self):
        page = f"{HOME}products/list"
        session = FakeSession(url=page, elements={7: link("../account?tab=orders", name="Orders")})
        result = self.act(session, "click", index=7)

        absolute = f"{HOME}account?tab=orders"
        self.assertEqual(self.executed, ["navigate"])  # one navigation, and no click
        self.assertEqual(self.executed_params, [{"url": absolute, "new_tab": False}])
        self.assertEqual(session.url, absolute)
        self.assertNotIn("REFUSED", result.extracted_content)
        row = self.state.trace[-1]
        self.assertEqual(row["tool"], "click")
        self.assertIs(row["allowed"], True)
        self.assertEqual(row["args_redacted"], {"role": "link", "name": "Orders", "url": absolute})
        self.assertEqual(row["url"], page)
        self.assertEqual((self.state.page_loads, self.state.clicks_allowed), (1, 1))

    def test_a_link_that_lands_off_the_site_goes_back(self):
        session = FakeSession(
            redirect_to="https://elsewhere.example.net/", elements={7: link("/partners")}
        )
        self.act(session, "click", index=7)
        self.assertEqual(self.executed, ["navigate"])
        self.assertEqual((session.went_back, session.url), (1, HOME))
        self.assertEqual(self.state.trace[-1]["reason_code"], "left_site")
        self.assertEqual(self.state.clicks_refused, 1)

    def test_link_refusals_carry_their_codes(self):
        for code, node in (
            ("url_off_site", link("https://other.example.net/deal")),
            ("link_new_tab", link("/account", target="_blank")),
            ("url_not_https", link("javascript:void(0)")),
            ("url_not_https", link(f"http://{HOST}/account")),
            ("url_forbidden_pattern", link("/cart/add?id=1")),
            ("link_same_page", link("#top")),
        ):
            self.state.refused_in_a_row = 0
            row = self.refused(FakeSession(elements={7: node}), code, "click", index=7)
            self.assertNotIn("url", row["args_redacted"])
        self.assertEqual(self.state.clicks_refused, 6)

    def test_nothing_inside_a_frame_can_be_clicked(self):
        frame = FakeNode("IFRAME", parent=FakeNode("div", parent=FakeNode("body")))
        inside = FakeNode("body", parent=FakeNode("html", parent=FakeNode("#document", parent=frame)))
        for node in (
            button("Close ad", parent=inside),
            button("Close", parent=inside),
            FakeNode("a", name="Offer", role="link", parent=inside, href="/account"),
            button("Close", parent=FakeNode("div", parent=FakeNode("frame"))),
        ):
            self.state.refused_in_a_row = 0
            self.refused(FakeSession(elements={7: node}), "element_in_frame", "click", index=7)
        # The same button outside a frame can be pressed.
        self.act(FakeSession(elements={7: button("Close", parent=FakeNode("div"))}), "click", index=7)
        self.assertEqual(self.executed, ["click"])
        self.assertIs(self.state.trace[-1]["allowed"], True)

    def test_button_and_element_refusals_carry_their_codes(self):
        form = FakeNode("form", parent=FakeNode("body"))
        for code, node in (
            ("button_not_listed", button("Close account")),
            ("button_in_form", button("Next", parent=FakeNode("div", parent=form))),
            ("element_not_clickable", FakeNode("input", name="Email", type="text")),
            ("element_not_clickable", FakeNode("span", name="Next")),
        ):
            self.state.refused_in_a_row = 0
            self.refused(FakeSession(elements={7: node}), code, "click", index=7)
        self.state.refused_in_a_row = 0
        session = FakeSession(elements={7: button("Next")})
        row = self.refused(session, "args_not_valid", "click", coordinate_x=10, coordinate_y=20)
        # The check meets the argument names it does not know before it looks for an index.
        self.assertEqual(row["args_redacted"], {"argument": "unknown"})
        self.state.refused_in_a_row = 0
        self.refused(session, "element_not_found", "click", index=99)
        self.state.refused_in_a_row = 0
        self.refused(FakeSession(elements={7: "raise"}), "check_failed", "click", index=7)

    def test_a_long_button_name_is_judged_whole_and_recorded_cut(self):
        name = "Close" + " -" * 80 + " account"
        row = self.refused(FakeSession(elements={7: button(name)}), "button_not_listed", "click", index=7)
        self.assertEqual(len(row["args_redacted"]["name"]), 120)

    def test_the_action_that_opens_a_link_is_a_navigation_and_nothing_else(self):
        opened = worker_tools.NavigateOnly(
            navigate=worker_tools.NavigateAction(url=f"{HOME}account", new_tab=False)
        )
        self.assertEqual(
            opened.model_dump(exclude_unset=True),
            {"navigate": {"url": f"{HOME}account", "new_tab": False}},
        )

    def test_the_value_of_a_form_field_never_reaches_the_trace(self):
        marker = "MARKER-VALUE-LEAK"
        field = FakeNode("input", type="text", value=marker)
        submit = FakeNode("input", type="submit", value=marker, parent=FakeNode("form"))
        for node in (field, submit):
            self.state.refused_in_a_row = 0
            row = self.refused(FakeSession(elements={7: node}), "element_not_clickable", "click", index=7)
            self.assertEqual(row["args_redacted"], {"role": "input", "name": ""})
        self.assertNotIn(marker, json.dumps(self.state.trace))

    def test_arguments_outside_their_rule_are_refused_and_the_row_names_the_argument(self):
        for name, params, argument in (
            ("scroll", {"pages": 1000}, "pages"),
            ("wait", {"seconds": 3600}, "seconds"),
            ("extract", {"query": "links", "output_schema": {"type": "object"}}, "output_schema"),
            ("extract", {"query": "q" * 5000}, "query"),
            ("done", {"data": {"summary": "x"}, "files_to_display": ["made-up.txt"]}, "files_to_display"),
            ("scroll", {"down": True, "made_up_speed": 9}, "unknown"),
            ("extract", {"query": "q", "already_collected": ["MARKER-ITEM"] * 101}, "already_collected"),
            ("extract", {"query": "q", "already_collected": ["MARKER-ITEM" + "x" * 490]}, "already_collected"),
            ("extract", {"query": "q", "already_collected": ["MARKER-ITEM", 5]}, "already_collected"),
            ("extract", {"query": "q", "already_collected": "MARKER-ITEM"}, "already_collected"),
        ):  # fmt: skip
            self.state.refused_in_a_row = 0
            row = self.refused(FakeSession(), "args_not_valid", name, **params)
            self.assertEqual(row["args_redacted"], {"argument": argument})
        trace = json.dumps(self.state.trace)
        self.assertNotIn("made_up_speed", trace)  # never a name the model made up
        self.assertNotIn("MARKER-ITEM", trace)  # never a value

    def test_extract_with_already_collected_records_the_count_and_no_item(self):
        items = ["MARKER-ITEM one", "MARKER-ITEM two", f"{HOME}MARKER-ITEM"]
        self.act(FakeSession(), "extract", query="more products", already_collected=items)
        self.assertEqual(self.executed, ["extract"])
        self.assertEqual(self.executed_params[0]["already_collected"], items)
        row = self.state.trace[-1]
        self.assertEqual((row["allowed"], row["reason_code"]), (True, None))
        self.assertEqual(
            row["args_redacted"], {"query": "more products", "already_collected_count": 3}
        )
        self.assertNotIn("MARKER-ITEM", json.dumps(self.state.trace))

    def test_a_button_tied_to_a_form_by_its_form_attribute_is_refused(self):
        outside = FakeNode("div", parent=FakeNode("body"))
        tied = button("Next", parent=outside, form="made-up-form")
        self.refused(FakeSession(elements={7: tied}), "button_in_form", "click", index=7)
        # The same button with no form attribute can be pressed.
        self.act(FakeSession(elements={7: button("Next", parent=outside)}), "click", index=7)
        self.assertEqual(self.executed, ["click"])
        self.assertIs(self.state.trace[-1]["allowed"], True)

    def test_allowed_actions_record_their_arguments(self):
        session = FakeSession()
        marker = "MARKER-DONE-DATA"
        for name, params, recorded in (
            ("scroll", {"down": False, "pages": 2.5, "index": 4}, {"down": False, "pages": 2.5, "index": 4}),
            (
                "extract",
                {"query": "q" * 300, "extract_links": True, "extract_images": False, "start_from_char": 100},
                {"query": "q" * 200, "extract_links": True, "extract_images": False, "start_from_char": 100},
            ),
            ("wait", {"seconds": 3}, {"seconds": 3}),
            ("done", {"data": {"summary": marker}, "success": True}, {"success": True}),
        ):
            self.act(session, name, **params)
            row = self.state.trace[-1]
            self.assertEqual((row["tool"], row["allowed"], row["reason_code"]), (name, True, None))
            self.assertEqual(row["args_redacted"], recorded)
        self.assertEqual(self.executed, ["scroll", "extract", "wait", "done"])
        self.assertEqual(self.executed_params[0], {"down": False, "pages": 2.5, "index": 4})
        self.assertNotIn(marker, json.dumps(self.state.trace))
        self.assertEqual(self.state.page_loads, 0)


if __name__ == "__main__":
    unittest.main()
