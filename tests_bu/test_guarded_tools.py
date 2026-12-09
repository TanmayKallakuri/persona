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
import sys  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from browser_use import Tools  # noqa: E402
from browser_use.agent.views import ActionResult  # noqa: E402
from browser_use.browser.events import GoBackEvent  # noqa: E402

from worker import tools as worker_tools  # noqa: E402
from worker.tools import MAX_PAGE_LOADS, MAX_REFUSED_IN_A_ROW, GuardedTools, RunState  # noqa: E402

HOST = "shop.example.com"
HOME = f"https://{HOST}/"


class FakeAction:
    """Stands in for Browser Use's action model: one action name with its parameters."""

    def __init__(self, name: str, **params):
        self.name, self.params = name, params

    def model_dump(self, exclude_unset: bool = False) -> dict:
        return {self.name: self.params}


class FakeSession:
    """The parts of a browser session the guard touches."""

    def __init__(self, url: str = HOME, redirect_to: str = ""):
        self.url = url
        self.history = [url]
        self.redirect_to = redirect_to  # where the next navigation really lands
        self.went_back = 0
        self.event_bus = SimpleNamespace(dispatch=self._dispatch)

    def load(self, url: str) -> None:
        self.url = self.redirect_to or url
        self.history.append(self.url)

    async def get_current_page_url(self) -> str:
        return self.url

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

        async def fake_act(tools, action, browser_session, **kwargs):
            (name, params), = action.model_dump().items()
            self.executed.append(name)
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

    def act(self, session, name, **params):
        return asyncio.run(self.tools.act(FakeAction(name, **params), session))

    def test_a_landing_on_another_host_goes_back_and_is_traced_as_refused(self):
        session = FakeSession(redirect_to="https://elsewhere.example.net/landing")
        result = self.act(session, "navigate", url=f"{HOME}partners")

        self.assertEqual(self.executed, ["navigate"])  # the URL itself passed the guard
        self.assertEqual(session.went_back, 1)
        self.assertEqual(session.url, HOME)
        self.assertIn("REFUSED", result.extracted_content)
        self.assertIs(self.state.trace[-1]["allowed"], False)
        self.assertEqual(self.state.trace[-1]["tool"], "navigate")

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


if __name__ == "__main__":
    unittest.main()
