"""Step R: scripts/kept_tab_check.py, with a made-up Kernel and made-up browsers."""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona.browser import (
    PROFILE_NAME,
    BrowserConnectError,
    BrowserNotRestricted,
    NoKeptSession,
    SessionNotKept,
)
from persona.page_guard import PageGuardError
from persona.welcome import RESTORE_LOOKS, SETTLE_SECONDS

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
spec = importlib.util.spec_from_file_location("kept_tab_check", SCRIPTS / "kept_tab_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

KEY = "FAKE-KERNEL-KEY-4c2e"
NAME = "persona-" + "0" * 32
CDP_URL = "wss://cdp.invalid/devtools/browser/made-up?token=FAKE-CDP-TOKEN"
PAGE = "https://ecommerce-playground.lambdatest.io/"
HOSTS = ["ecommerce-playground.lambdatest.io"]
GOOD_LINES = [
    "Saved at once: page opened yes, tab moved yes, saved yes, web pages after the save: 1",
    "Loaded as a reading job does: page block set yes, web pages at the start: 1",
    f"Saved after {SETTLE_SECONDS:g} s: page opened yes, tab moved yes, saved yes, "
    "web pages after the save: 0",
    "Loaded as a reading job does: page block set yes, web pages at the start: 0",
]


class Tab:
    def __init__(self, case, url: str = "about:blank") -> None:
        self.case, self.url = case, url
        self.context = SimpleNamespace(pages=[self])

    def goto(self, address):
        self.case.events.append(f"tab sent to {address}")
        if self.case.opens or address == "about:blank":
            self.url = address


class KeptTabCheckTest(unittest.TestCase):
    def setUp(self):
        self.events: list[str] = []
        self.printed: list[str] = []
        self.opens = True  # whether the store's page opens
        self.keeps = True
        self.block_sets = True
        self.block_fails_on: set[int] = set()  # the loads, counted from 1, whose block fails
        self.loads = 0
        self.reconnects = True
        self.not_restricted: str | None = None
        # The web pages the restarted browser brings back: after a save at once, and after
        # a save made after the wait.
        self.brought_back = {0.0: 1, SETTLE_SECONDS: 0}
        # The web pages a browser that loads the profile starts with. None: the ones the
        # last save brought back, as Kernel does.
        self.starts_with: int | None = None
        self.gone_after_the_save = False  # the restarted browser dropped the connection
        self.holds_a_profile = True
        self.addCleanup(self.assert_nothing_leaked)

    def assert_nothing_leaked(self):
        text = "\n".join(self.printed)
        for hidden in (KEY, NAME, CDP_URL, "FAKE-CDP-TOKEN"):
            self.assertNotIn(hidden, text)

    def wait(self, seconds: float) -> None:
        self.events.append(f"waited {seconds:g}")

    @contextlib.contextmanager
    def browser(self, api_key, hosts):
        self.assertEqual((api_key, hosts), (KEY, HOSTS))
        if self.not_restricted:
            raise BrowserNotRestricted(what=self.not_restricted)
        self.events.append("signed-out browser started")
        case = self
        case.saved_in_this_browser = False

        class Restricted:
            cdp_url = CDP_URL

            def keep(self, profile_name):
                case.assertEqual(profile_name, NAME)
                case.assertEqual(case.events[-1], "playwright disconnected")
                case.events.append("saved to the profile")
                if not case.keeps:
                    raise SessionNotKept(409)
                case.saved_in_this_browser = True

        try:
            yield Restricted()
        finally:
            self.events.append("browser deleted")

    @contextlib.contextmanager
    def loader(self, api_key, hosts, profile_name):
        self.assertEqual((api_key, hosts, profile_name), (KEY, HOSTS, NAME))
        if not self.holds_a_profile:
            raise NoKeptSession()
        self.events.append("profile loaded")
        self.loading = True
        try:
            yield CDP_URL
        finally:
            self.loading = False
            self.events.append("browser deleted")

    @contextlib.contextmanager
    def guard(self, cdp_url):
        self.assertEqual(cdp_url, CDP_URL)
        self.loads += 1
        if not self.block_sets or self.loads in self.block_fails_on:
            raise PageGuardError()
        self.events.append("block set")
        yield SimpleNamespace()

    def tabs(self, web: int) -> Tab:
        first = Tab(self, PAGE if web else "about:blank")
        first.context.pages.extend(SimpleNamespace(url=PAGE) for _ in range(max(web - 1, 0)))
        return first

    @contextlib.contextmanager
    def page(self, cdp_url):
        self.assertEqual(cdp_url, CDP_URL)
        held = self.brought_back[self.settle] if hasattr(self, "settle") else 0
        if getattr(self, "loading", False):
            tab = self.tabs(held if self.starts_with is None else self.starts_with)
        elif getattr(self, "saved_in_this_browser", False):
            if not self.reconnects:
                raise BrowserConnectError("Could not connect to the Kernel browser.")
            tab = self.tabs(held)
            if self.gone_after_the_save:
                tab.is_closed = lambda: True
        else:
            tab = Tab(self)
        self.events.append("playwright connected")
        try:
            yield tab
        finally:
            self.events.append("playwright disconnected")

    def run_check(self) -> int:
        real = check.left_the_site

        def left(tab, wait, settle_seconds):
            self.settle = settle_seconds  # which round this browser belongs to
            return real(tab, wait, settle_seconds)

        with mock.patch.object(check, "left_the_site", left):
            return check.run_check(
                KEY, browser=self.browser, loader=self.loader, page=self.page,
                guard=self.guard, wait=self.wait, out=self.printed.append,
            )  # fmt: skip

    def test_a_good_run_prints_four_lines(self):
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.printed, GOOD_LINES)
        self.assertEqual(self.events[-1], "browser deleted")
        # Each round: the store's page, the blank page, the wait, the save, the looks.
        first = self.events[: self.events.index("profile loaded")]
        self.assertEqual(
            first,
            ["signed-out browser started", "playwright connected", f"tab sent to {PAGE}",
             "tab sent to about:blank", "waited 0", "playwright disconnected",
             "saved to the profile", "playwright connected", *["waited 1"] * RESTORE_LOOKS,
             "playwright disconnected", "browser deleted"],
        )  # fmt: skip
        self.assertIn(f"waited {SETTLE_SECONDS:g}", self.events)
        # A load opens nothing: the block is set and the tabs are counted.
        loads = [index for index, event in enumerate(self.events) if event == "profile loaded"]
        self.assertEqual(len(loads), 2)
        self.assertEqual(
            self.events[loads[0] : loads[0] + 3],
            ["profile loaded", "block set", "playwright connected"],
        )
        self.assertEqual(sum(1 for event in self.events if event.startswith("tab sent")), 4)

    def test_the_count_is_the_most_seen_at_any_one_look(self):
        class Flicker:
            """A tab that shows a web page at the second look only."""

            context = None

            def __init__(self) -> None:
                self.looks = 0

            @property
            def url(self) -> str:
                self.looks += 1
                return PAGE if self.looks == 2 else "about:blank"

        self.assertEqual(check.most_web_pages(Flicker(), self.wait), 1)
        self.assertEqual(self.events, ["waited 1"] * RESTORE_LOOKS)

    def test_a_save_at_once_that_comes_back_blank_is_still_a_good_run(self):
        self.brought_back[0.0] = 0
        self.assertEqual(self.run_check(), 0)
        self.assertTrue(self.printed[0].endswith("web pages after the save: 0"))

    def test_a_web_page_after_the_waited_save_is_exit_1(self):
        self.brought_back[SETTLE_SECONDS] = 2
        self.assertEqual(self.run_check(), 1)
        self.assertTrue(self.printed[2].endswith("web pages after the save: 2"))

    def test_a_load_after_the_waited_save_that_starts_on_a_web_page_is_exit_1(self):
        self.starts_with = 1
        self.assertEqual(self.run_check(), 1)
        self.assertEqual(
            self.printed[3],
            "Loaded as a reading job does: page block set yes, web pages at the start: 1",
        )
        # After the save at once a web page at the start is what is expected: exit 0 above.

    def test_a_restarted_browser_that_dropped_the_connection_is_not_seen_as_blank(self):
        self.gone_after_the_save = True
        self.assertEqual(self.run_check(), 1)
        self.assertTrue(self.printed[2].endswith("saved yes, web pages after the save: not seen"))

    def test_a_profile_kernel_does_not_hold_stops_the_check(self):
        self.holds_a_profile = False
        self.assertEqual(self.run_check(), 1)
        self.assertEqual(self.printed[-1], "Kernel holds no profile to load.")
        self.assertEqual(len(self.printed), 2)  # the first save's line, then this one

    def test_a_page_block_that_cannot_be_set_is_exit_1(self):
        self.block_sets = False
        self.assertEqual(self.run_check(), 1)
        self.assertIn(
            "Loaded as a reading job does: page block set no, web pages at the start: not seen",
            self.printed,
        )

    def test_a_page_block_that_fails_in_the_first_load_only_is_still_exit_1(self):
        self.block_fails_on = {1}
        self.assertEqual(self.run_check(), 1)
        self.assertEqual(
            self.printed[1],
            "Loaded as a reading job does: page block set no, web pages at the start: not seen",
        )
        self.assertEqual(self.printed[2:], GOOD_LINES[2:])  # the waited round was clean

    def test_a_page_that_does_not_open_saves_nothing(self):
        self.opens = False
        self.assertEqual(self.run_check(), 1)
        self.assertNotIn("saved to the profile", self.events)
        self.assertTrue(self.printed[0].startswith("Saved at once: page opened no, tab moved no"))
        self.assertEqual(len(self.printed), 2)  # one line a round, and no load

    def test_a_save_kernel_did_not_confirm_and_a_browser_that_is_gone(self):
        self.keeps = False
        self.assertEqual(self.run_check(), 1)
        self.assertNotIn("profile loaded", self.events)
        self.assertIn("saved no, web pages after the save: not seen", self.printed[0])
        self.setUp()
        self.reconnects = False
        self.assertEqual(self.run_check(), 1)
        self.assertIn("saved yes, web pages after the save: not seen", self.printed[0])

    def test_a_browser_kernel_did_not_confirm_stops_the_check(self):
        self.not_restricted = "proxy (default)"
        self.assertEqual(self.run_check(), 1)
        self.assertEqual(
            self.printed,
            ["Kernel did not confirm a restricted browser.", "Kernel did not confirm: proxy (default)"],
        )  # fmt: skip

    def test_an_unexpected_error_prints_its_class_name_only(self):
        def broken(*arguments):
            raise RuntimeError(f"made-up failure with {CDP_URL}")

        self.assertEqual(
            check.run_check(
                KEY, browser=broken, loader=self.loader, page=self.page,
                guard=self.guard, wait=self.wait, out=self.printed.append,
            ),  # fmt: skip
            1,
        )
        self.assertEqual(self.printed, ["The check stopped on an unexpected error: RuntimeError."])

    def test_the_check_never_works_on_the_store_that_is_signed_in_to(self):
        self.assertEqual(check.SITE, "lambdatest-playground")
        source = (SCRIPTS / "kept_tab_check.py").read_text(encoding="utf-8")
        self.assertNotIn("practicesoftwaretesting", source)
        self.assertNotIn("argparse", source)  # no site, no profile name from the command line

    def test_the_throwaway_profile_can_belong_to_no_connection_and_is_never_deleted(self):
        """A connection's profile is named for its id, a random one, whose hex is never all
        zeros. Only persona/forget.py deletes a profile at Kernel, so this one is left."""
        self.assertEqual(check.CHECK_PROFILE, "persona-" + "0" * 32)
        self.assertTrue(PROFILE_NAME.fullmatch(check.CHECK_PROFILE))  # keep() takes it
        source = (SCRIPTS / "kept_tab_check.py").read_text(encoding="utf-8")
        self.assertNotIn("profiles.", source)  # nothing is asked of, or deleted from, Kernel's profiles
        self.assertNotIn("Kernel(", source)

    def test_the_script_takes_no_arguments(self):
        printed = io.StringIO()
        printed.reconfigure = lambda **keywords: None
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = check.main(["--site", "practicesoftwaretesting"])
        self.assertEqual(code, 2)
        self.assertEqual(printed.getvalue().strip(), "This check takes no arguments.")


if __name__ == "__main__":
    unittest.main()
