"""Step G: the restricted Kernel browser. Step L: a kept session in a Kernel profile.
No network: a fake client stands in for Kernel."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from kernel import APIStatusError, NotFoundError

from persona import browser as browser_module
from persona.browser import (
    PROFILE_NAME,
    BrowserNotRestricted,
    NoKeptSession,
    NotShown,
    SessionNotKept,
    kernel_browser,
    signin_browser,
)

KEY = "FAKE-KERNEL-KEY-5d1e"
CDP_URL = "wss://cdp.invalid/devtools/browser/made-up?token=FAKE-CDP-TOKEN"
HOSTS = ["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]
PROFILE = "persona-" + "4e5f" * 8


def reply(**changes):
    """What Kernel answers for a restricted browser that is as asked."""
    fields = {
        "session_id": "made-up-session",
        "cdp_ws_url": CDP_URL,
        "stealth": False,
        "proxy_id": None,
        "captcha_solver": SimpleNamespace(enabled=False),
        "network": SimpleNamespace(allowed_hosts=list(reversed(HOSTS)), private_hosts=[]),
    }
    fields.update(changes)
    return SimpleNamespace(**fields)


def person_reply(**changes):
    """What Kernel answers for a browser a person signs in with, when it is as asked."""
    fields = {"network": None, "profile": None, "chrome_policy": {"URLBlocklist": ["accounts.google.com"]}}
    return reply(**{**fields, **changes})


# Step J: what a reply may show for challenge handling and a proxy.
SWITCHED_ON = {
    "challenge_handling true": {"challenge_handling": True},
    "challenge_handling enabled": {"challenge_handling": SimpleNamespace(enabled=True)},
    "challenge_handling enabled, as a dict": {"challenge_handling": {"enabled": True}},
    "a proxy": {"proxy": SimpleNamespace(id="made-up-proxy", mode="default", name=None)},
    "a proxy, as a dict": {"proxy": {"id": "made-up-proxy", "mode": "direct"}},
}
SWITCHED_OFF = {
    "neither field": {},
    "both None": {"challenge_handling": None, "proxy": None},
    "challenge_handling false": {"challenge_handling": False},
    "challenge_handling not enabled": {"challenge_handling": SimpleNamespace(enabled=False)},
    "challenge_handling not enabled, as a dict": {"challenge_handling": {"enabled": False}},
}


PROXY_ID, PROXY_NAME = "made-up-proxy-id-77", "made-up-proxy-name-88"
SOLVER_ON = {"captcha_solver": SimpleNamespace(enabled=True)}

# Step J follow-up: Kernel's proxy field is the resolved configuration, so a browser with
# no proxy can carry one. Each case: the proxy's fields (None for no field at all), other
# changes to the reply, and the word the check names, or None when the reply is confirmed.
PROXY_CASES = {
    "no proxy field": (None, {}, None),
    "nothing in it": ({"id": None, "mode": None, "name": None}, {}, None),
    "direct": ({"id": None, "mode": "direct", "name": None}, {}, None),
    "direct, mode alone": ({"mode": "direct"}, {}, None),
    "default with the solver off": ({"id": None, "mode": "default", "name": None}, {}, None),
    "default with the solver on": ({"mode": "default"}, SOLVER_ON, "proxy (default)"),
    "default with no solver field": ({"mode": "default"}, {"captcha_solver": None}, "proxy (default)"),
    "an id with direct": ({"id": PROXY_ID, "mode": "direct"}, {}, "proxy (selected)"),
    "a name with direct": ({"mode": "direct", "name": PROXY_NAME}, {}, "proxy (selected)"),
    "an id with default": ({"id": PROXY_ID, "mode": "default"}, {}, "proxy (selected)"),
    "mode managed": ({"mode": "managed"}, {}, "proxy (other)"),
    "mode 5": ({"mode": 5}, {}, "proxy (other)"),
    "mode true": ({"mode": True}, {}, "proxy (other)"),
}
# A proxy field that is no configuration at all.
PROXY_NOT_A_PART = ("direct", PROXY_ID, True, 0, ["direct"])

RESTRICTED_TEXT = "Kernel did not confirm a browser restricted to the approved hosts."
OPEN_TEXT = "Kernel did not confirm a browser with no stealth, no proxy and no challenge handling."


def proxy_replies():
    """Each proxy case as (name, reply, word), with the proxy as an object and as a dict."""
    for name, (fields, changes, word) in PROXY_CASES.items():
        if fields is None:
            yield name, reply(**changes), word
            continue
        whole = {"id": None, "mode": None, "name": None, **fields}
        yield f"{name}, as an object", reply(proxy=SimpleNamespace(**whole), **changes), word
        yield f"{name}, as a dict", reply(proxy=dict(fields), **changes), word
    for value in PROXY_NOT_A_PART:
        yield f"the value {value!r}", reply(proxy=value), "proxy (other)"


class FakeKernel:
    def __init__(self, answer):
        self.answer = answer  # the reply to create, or the error it raises
        self.keys: list[str] = []
        self.created: list[dict] = []
        self.deleted: list[str] = []
        self.calls: list[str] = []  # the name of each call to Kernel, in order
        self.retrieved: list[str] = []  # each profile name Kernel was asked about
        self.saved: list[tuple] = []  # (browser id, keywords) of each save to a profile
        self.profile_answer: object = None  # an error to raise when a profile is asked about
        self.save_answer: object = None  # the reply to a save, or the error it raises
        self.restart_answer: object = None  # what Kernel says of the browser after a save
        self.asked_about: list[str] = []  # each browser Kernel was asked about
        self.view_answer: object = None  # the reply when a browser is to be shown, or the error
        self.views: list[tuple] = []  # (browser id, keywords) of each ask to show a browser
        self.browsers = SimpleNamespace(
            create=self.create, delete_by_id=self.delete, save_profile=self.save_profile,
            retrieve=self.browser_state, live_view=SimpleNamespace(create=self.live_view),
        )  # fmt: skip
        self.profiles = SimpleNamespace(retrieve=self.retrieve)

    def __call__(self, api_key):
        self.keys.append(api_key)
        return self

    def delete(self, session_id):
        self.calls.append("delete")
        self.deleted.append(session_id)

    def retrieve(self, name):
        self.calls.append("retrieve")
        self.retrieved.append(name)
        if isinstance(self.profile_answer, BaseException):
            raise self.profile_answer
        return SimpleNamespace(id="made-up-profile-id", name=name)

    def browser_state(self, session_id):
        self.calls.append("retrieve_browser")
        self.asked_about.append(session_id)
        if isinstance(self.restart_answer, BaseException):
            raise self.restart_answer
        return self.restart_answer

    def save_profile(self, session_id, **keywords):
        self.calls.append("save_profile")
        self.saved.append((session_id, keywords))
        if isinstance(self.save_answer, BaseException):
            raise self.save_answer
        return self.save_answer

    def live_view(self, session_id, **keywords):
        self.calls.append("live_view")
        self.views.append((session_id, keywords))
        if isinstance(self.view_answer, BaseException):
            raise self.view_answer
        return self.view_answer

    def create(self, *arguments, **keywords):
        assert not arguments
        self.calls.append("create")
        self.created.append(keywords)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class KernelBrowserTest(unittest.TestCase):
    def use(self, answer) -> FakeKernel:
        fake = FakeKernel(answer)
        patch = mock.patch.object(browser_module, "Kernel", fake)
        patch.start()
        self.addCleanup(patch.stop)
        return fake

    def test_with_no_hosts_the_call_is_the_one_made_before(self):
        fake = self.use(SimpleNamespace(session_id="s1", cdp_ws_url=CDP_URL, stealth=False, proxy_id=None))
        with kernel_browser(KEY) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)
            self.assertEqual(fake.deleted, [])
        self.assertEqual(fake.keys, [KEY])
        self.assertEqual(fake.created, [{"headless": True, "stealth": False}])
        self.assertEqual(fake.deleted, ["s1"])

    def test_with_no_hosts_stealth_or_a_proxy_still_stops_the_run(self):
        for changes in ({"stealth": True}, {"proxy_id": "made-up-proxy"}):
            fake = self.use(reply(**changes))
            with self.assertRaises(RuntimeError) as raised:
                with kernel_browser(KEY):
                    self.fail("the browser was yielded")
            self.assertNotIsInstance(raised.exception, BrowserNotRestricted)
            self.assertEqual(fake.deleted, ["made-up-session"])

    def test_with_no_hosts_challenge_handling_or_a_proxy_in_the_reply_stops_the_run(self):
        for name, changes in SWITCHED_ON.items():
            fake = self.use(reply(**changes))
            with self.assertRaises(RuntimeError, msg=name) as raised:
                with kernel_browser(KEY):
                    self.fail(f"the browser was yielded: {name}")
            self.assertNotIsInstance(raised.exception, BrowserNotRestricted, name)
            self.assertNotIn("cdp.invalid", str(raised.exception))
            self.assertEqual(fake.deleted, ["made-up-session"], name)
        for name, changes in SWITCHED_OFF.items():
            fake = self.use(reply(**changes))
            with kernel_browser(KEY) as cdp_url:
                self.assertEqual(cdp_url, CDP_URL, name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)

    def test_a_reply_with_challenge_handling_on_or_a_proxy_yields_nothing(self):
        for name, changes in SWITCHED_ON.items():
            fake = self.use(reply(**changes))
            with self.assertRaises(BrowserNotRestricted, msg=name) as raised:
                with kernel_browser(KEY, list(HOSTS)):
                    self.fail(f"the browser was yielded: {name}")
            self.assertEqual(len(fake.created), 1, name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)
            word = "proxy (selected)" if "proxy" in name else "challenge_handling"
            self.assertEqual(str(raised.exception), f"{RESTRICTED_TEXT} Not confirmed: {word}.", name)

    def test_a_reply_with_challenge_handling_off_and_no_proxy_is_confirmed(self):
        for name, changes in SWITCHED_OFF.items():
            fake = self.use(reply(**changes))
            with kernel_browser(KEY, list(HOSTS)) as cdp_url:
                self.assertEqual(cdp_url, CDP_URL, name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)

    def test_creating_a_browser_never_asks_for_stealth_a_proxy_or_challenge_handling(self):
        for hosts in (None, list(HOSTS)):
            fake = self.use(reply())
            with kernel_browser(KEY, hosts):
                pass
            (asked,) = fake.created
            self.assertIsNot(asked.get("stealth"), True)
            self.assertNotIn("proxy", asked)
            self.assertNotIn("proxy_id", asked)
            handling = asked.get("challenge_handling")
            self.assertIn(handling, (None, False, {"enabled": False}))

    def test_with_hosts_the_browser_is_created_restricted_and_deleted_on_exit(self):
        fake = self.use(reply())
        with kernel_browser(KEY, list(HOSTS)) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)
            self.assertEqual(fake.deleted, [])
        self.assertEqual(fake.keys, [KEY])
        self.assertEqual(
            fake.created,
            [
                {
                    "headless": True,
                    "captcha_solver": {"enabled": False},
                    "network": {"allowed_hosts": HOSTS, "private_hosts": []},
                }
            ],
        )
        self.assertEqual(fake.deleted, ["made-up-session"])

    def test_private_hosts_of_none_in_the_reply_is_empty(self):
        fake = self.use(reply(network=SimpleNamespace(allowed_hosts=list(HOSTS), private_hosts=None)))
        with kernel_browser(KEY, list(HOSTS)) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)
        self.assertEqual(fake.deleted, ["made-up-session"])

    def test_a_reply_that_does_not_confirm_the_restriction_yields_nothing(self):
        def network(hosts, private=()):
            return SimpleNamespace(allowed_hosts=list(hosts), private_hosts=list(private))

        replies = {
            "stealth true": reply(stealth=True),
            "a proxy_id": reply(proxy_id="made-up-proxy"),
            "solver enabled": reply(captcha_solver=SimpleNamespace(enabled=True)),
            "no captcha_solver": reply(captcha_solver=None),
            "no network": reply(network=None),
            "one host missing": reply(network=network(HOSTS[:1])),
            "one extra host": reply(network=network([*HOSTS, "other.example.com"])),
            "a private host": reply(network=network(HOSTS, ["10.0.0.0/8"])),
        }
        for name, answer in replies.items():
            fake = self.use(answer)
            with self.assertRaises(BrowserNotRestricted, msg=name) as raised:
                with kernel_browser(KEY, list(HOSTS)):
                    self.fail(f"the browser was yielded: {name}")
            self.assertEqual(len(fake.created), 1, name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)
            text = str(raised.exception)
            self.assertNotIn(KEY, text)
            self.assertNotIn("cdp.invalid", text)
            self.assertNotIn(HOSTS[0], text)

    def test_a_reply_with_a_field_left_out_yields_nothing(self):
        for missing in ("stealth", "captcha_solver", "network"):
            answer = reply()
            delattr(answer, missing)
            fake = self.use(answer)
            with self.assertRaises(BrowserNotRestricted, msg=missing):
                with kernel_browser(KEY, list(HOSTS)):
                    self.fail(f"the browser was yielded: {missing}")
            self.assertEqual(fake.deleted, ["made-up-session"], missing)

    def test_a_bad_list_raises_before_any_call_to_kernel(self):
        for hosts in ([], ["*.com"], ["https://a.example.com"], "a.example.com"):
            fake = self.use(reply())
            with self.assertRaises(BrowserNotRestricted, msg=hosts):
                with kernel_browser(KEY, hosts):
                    self.fail("the browser was yielded")
            self.assertEqual((fake.keys, fake.created, fake.deleted), ([], [], []), hosts)

    def test_an_error_from_kernel_shows_the_status_code_and_nothing_else(self):
        request = httpx.Request("POST", "https://api.invalid/browsers")
        body = {"code": "bad_request", "message": f"made-up body with {KEY} and {HOSTS[0]}"}
        error = APIStatusError(
            f"Error code: 400 - {body}", response=httpx.Response(400, request=request), body=body
        )
        fake = self.use(error)
        with self.assertRaises(BrowserNotRestricted) as raised:
            with kernel_browser(KEY, list(HOSTS)):
                self.fail("the browser was yielded")
        text = str(raised.exception)
        self.assertIn("400", text)
        self.assertNotIn(KEY, text)
        for host in HOSTS:
            self.assertNotIn(host, text)
        self.assertNotIn("made-up body", text)
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)
        self.assertEqual(len(fake.created), 1)
        self.assertEqual(fake.deleted, [])  # no browser was created

    def test_the_text_is_fixed_apart_from_the_status_code(self):
        plain, with_status = str(BrowserNotRestricted()), str(BrowserNotRestricted(400))
        self.assertEqual(plain, RESTRICTED_TEXT)
        self.assertEqual(with_status, f"{plain} HTTP 400.")
        self.assertIsNone(BrowserNotRestricted().what)

    # Step J follow-up: the proxy field, and the word for what was not confirmed.

    def test_the_proxy_field_decides_the_restricted_browser(self):
        for name, answer, word in proxy_replies():
            fake = self.use(answer)
            if word is None:
                with kernel_browser(KEY, list(HOSTS)) as cdp_url:
                    self.assertEqual(cdp_url, CDP_URL, name)
            else:
                with self.assertRaises(BrowserNotRestricted, msg=name) as raised:
                    with kernel_browser(KEY, list(HOSTS)):
                        self.fail(f"the browser was yielded: {name}")
                self.assertEqual(raised.exception.what, word, name)
                self.assertEqual(str(raised.exception), f"{RESTRICTED_TEXT} Not confirmed: {word}.", name)
            self.assertEqual(len(fake.created), 1, name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)

    def test_the_proxy_field_decides_the_browser_with_no_hosts(self):
        for name, answer, word in proxy_replies():
            fake = self.use(answer)
            if word is None:
                with kernel_browser(KEY) as cdp_url:
                    self.assertEqual(cdp_url, CDP_URL, name)
            else:
                with self.assertRaises(RuntimeError, msg=name) as raised:
                    with kernel_browser(KEY):
                        self.fail(f"the browser was yielded: {name}")
                self.assertNotIsInstance(raised.exception, BrowserNotRestricted, name)
                self.assertEqual(str(raised.exception), f"{OPEN_TEXT} Not confirmed: {word}. Stopping.", name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)

    def test_default_with_no_hosts_needs_the_reply_to_show_the_solver_off(self):
        # The reply the browser with no hosts got before step J: no solver field at all.
        bare = {"session_id": "s1", "cdp_ws_url": CDP_URL, "stealth": False, "proxy_id": None}
        for proxy, passes in (
            (None, True),
            ({"mode": "direct"}, True),
            ({"mode": "default"}, False),
        ):
            fake = self.use(SimpleNamespace(**bare, proxy=proxy))
            if passes:
                with kernel_browser(KEY) as cdp_url:
                    self.assertEqual(cdp_url, CDP_URL, proxy)
            else:
                with self.assertRaises(RuntimeError) as raised:
                    with kernel_browser(KEY):
                        self.fail("the browser was yielded")
                self.assertIn("Not confirmed: proxy (default).", str(raised.exception))
            self.assertEqual(fake.deleted, ["s1"], proxy)

    def test_each_failed_check_of_the_restricted_browser_names_its_word(self):
        def network(hosts, private=()):
            return SimpleNamespace(allowed_hosts=list(hosts), private_hosts=list(private))

        cases = {
            "stealth true": ({"stealth": True}, "stealth"),
            "stealth none": ({"stealth": None}, "stealth"),
            "stealth and a proxy": ({"stealth": True, "proxy": {"id": PROXY_ID}}, "stealth"),
            "a proxy_id": ({"proxy_id": PROXY_ID}, "proxy_id"),
            "a proxy_id and a proxy": ({"proxy_id": PROXY_ID, "proxy": {"id": PROXY_ID}}, "proxy_id"),
            "a selected proxy": ({"proxy": {"id": PROXY_ID, "name": PROXY_NAME}}, "proxy (selected)"),
            "challenge_handling": ({"challenge_handling": True}, "challenge_handling"),
            "solver enabled": (dict(SOLVER_ON), "captcha_solver"),
            "no captcha_solver": ({"captcha_solver": None}, "captcha_solver"),
            "no network": ({"network": None}, "allowed_hosts"),
            "one host missing": ({"network": network(HOSTS[:1])}, "allowed_hosts"),
            "one extra host": ({"network": network([*HOSTS, "other.example.com"])}, "allowed_hosts"),
            "a private host": ({"network": network(HOSTS, ["10.0.0.0/8"])}, "allowed_hosts"),
        }
        for name, (changes, word) in cases.items():
            fake = self.use(reply(**changes))
            with self.assertRaises(BrowserNotRestricted, msg=name) as raised:
                with kernel_browser(KEY, list(HOSTS)):
                    self.fail(f"the browser was yielded: {name}")
            self.assertEqual(raised.exception.what, word, name)
            # The whole text: the fixed sentence and the word. Nothing else from the reply.
            self.assertEqual(str(raised.exception), f"{RESTRICTED_TEXT} Not confirmed: {word}.", name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)

    def test_each_failed_check_of_the_browser_with_no_hosts_names_its_word(self):
        cases = {
            "stealth true": ({"stealth": True}, "stealth"),
            "a proxy_id": ({"proxy_id": PROXY_ID}, "proxy_id"),
            "a selected proxy": ({"proxy": {"id": PROXY_ID, "name": PROXY_NAME}}, "proxy (selected)"),
            "challenge_handling": ({"challenge_handling": {"enabled": True}}, "challenge_handling"),
        }
        for name, (changes, word) in cases.items():
            fake = self.use(reply(**changes))
            with self.assertRaises(RuntimeError, msg=name) as raised:
                with kernel_browser(KEY):
                    self.fail(f"the browser was yielded: {name}")
            self.assertEqual(str(raised.exception), f"{OPEN_TEXT} Not confirmed: {word}. Stopping.", name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)


def kernel_error(status: int, cls=APIStatusError):
    request = httpx.Request("POST", "https://api.invalid/x")
    body = {"code": "made_up", "message": f"made-up body with {KEY} and {PROFILE}"}
    return cls(f"Error code: {status} - {body}", response=httpx.Response(status, request=request), body=body)


def with_profile(**changes):
    """What Kernel answers for a restricted browser with the profile loaded as asked."""
    fields = {
        "profile": SimpleNamespace(id="made-up-profile-id", name=PROFILE),
        "profile_save_changes": False,
    }
    fields.update(changes)
    return reply(**fields)


class KeptSessionBrowserTest(KernelBrowserTest):
    """Step L: the connection's profile is loaded into the restricted browser and is not
    written back."""

    def test_the_profile_is_asked_about_then_loaded_and_never_written_back(self):
        fake = self.use(with_profile())
        with kernel_browser(KEY, list(HOSTS), PROFILE) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)
        self.assertEqual(fake.calls, ["retrieve", "create", "delete"])
        self.assertEqual(fake.retrieved, [PROFILE])
        self.assertEqual(
            fake.created,
            [
                {
                    "headless": True,
                    "captcha_solver": {"enabled": False},
                    "network": {"allowed_hosts": HOSTS, "private_hosts": []},
                    "profile": {"name": PROFILE, "save_changes": False},
                }
            ],
        )
        self.assertEqual(fake.saved, [])  # a reading browser never saves to the profile

    def test_a_browser_that_loads_a_kept_session_is_given_no_page_to_start_on(self):
        """Step R. Kernel restores the tabs a profile was saved with, and discards them when
        the browser is given a page to start on. The reading job has to see those tabs: one
        that shows a web page loaded before the page block was set."""
        fake = self.use(with_profile(start_url="https://shop.example/"))
        with kernel_browser(KEY, list(HOSTS), PROFILE) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)  # a word in the reply about it is not judged
        self.assertNotIn("start_url", fake.created[0])
        fake = self.use(reply())
        with kernel_browser(KEY, list(HOSTS)) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)
        self.assertNotIn("start_url", fake.created[0])

    def test_a_reply_that_does_not_confirm_the_profile_yields_nothing(self):
        other = SimpleNamespace(id="x", name="persona-" + "0" * 32)
        for name, changes in (
            ("no profile in the reply", {"profile": None}),
            ("another profile", {"profile": other}),
            ("the profile as a dict with another name", {"profile": {"name": other.name}}),
            ("no name", {"profile": SimpleNamespace(id="x", name=None)}),
            ("written back when the browser ends", {"profile_save_changes": True}),
            ("written back, as a word", {"profile_save_changes": "true"}),
            ("no word about writing back", {"profile_save_changes": None}),
            ("not written back, as a word", {"profile_save_changes": "false"}),
            ("not written back, as a number", {"profile_save_changes": 0}),
        ):
            fake = self.use(with_profile(**changes))
            with self.assertRaises(BrowserNotRestricted) as raised:
                with kernel_browser(KEY, list(HOSTS), PROFILE):
                    self.fail("the browser was yielded")
            self.assertEqual(raised.exception.what, "profile", name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)  # it is still deleted
        # A reply that leaves the field out altogether confirms nothing either.
        left_out = with_profile()
        del left_out.profile_save_changes
        self.use(left_out)
        with self.assertRaises(BrowserNotRestricted) as raised:
            with kernel_browser(KEY, list(HOSTS), PROFILE):
                self.fail("the browser was yielded")
        self.assertEqual(raised.exception.what, "profile")
        # The profile as a dict is read like an object.
        self.use(with_profile(profile={"id": "x", "name": PROFILE}))
        with kernel_browser(KEY, list(HOSTS), PROFILE) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)

    def test_an_error_from_the_delete_does_not_replace_what_happened_inside(self):
        for name, answer, make in (
            ("a reading browser", with_profile(), lambda: kernel_browser(KEY, list(HOSTS), PROFILE)),
            ("a restricted browser", reply(), lambda: kernel_browser(KEY, list(HOSTS))),
            ("a mapping browser", reply(network=None), lambda: kernel_browser(KEY)),
            ("the welcome's browser", reply(), lambda: signin_browser(KEY, list(HOSTS))),
        ):
            fake = self.use(answer)
            fake.browsers.delete_by_id = self.failing_delete(fake)
            with make():
                pass  # leaving the block deletes the browser, and the delete fails
            self.assertEqual(fake.calls[-1], "delete", name)
        # What the block raised is what leaves it, not the delete's error.
        fake = self.use(reply())
        fake.browsers.delete_by_id = self.failing_delete(fake)
        with self.assertRaises(KeyError):
            with signin_browser(KEY, list(HOSTS)):
                raise KeyError("what happened inside")
        self.assertEqual(fake.calls, ["create", "delete"])

    @staticmethod
    def failing_delete(fake):
        def delete(session_id):
            fake.calls.append("delete")
            raise kernel_error(503)

        return delete

    def test_a_browser_asked_for_without_a_profile_must_not_show_one(self):
        self.use(with_profile())
        with self.assertRaises(BrowserNotRestricted) as raised:
            with kernel_browser(KEY, list(HOSTS)):
                self.fail("the browser was yielded")
        self.assertEqual(raised.exception.what, "profile")

    def test_the_other_checks_still_come_first(self):
        self.use(with_profile(stealth=True, profile=None))
        with self.assertRaises(BrowserNotRestricted) as raised:
            with kernel_browser(KEY, list(HOSTS), PROFILE):
                self.fail("the browser was yielded")
        self.assertEqual(raised.exception.what, "stealth")

    def test_a_profile_kernel_does_not_hold_is_no_kept_session_and_no_browser_is_made(self):
        fake = self.use(with_profile())
        fake.profile_answer = kernel_error(404, NotFoundError)
        with self.assertRaises(NoKeptSession) as raised:
            with kernel_browser(KEY, list(HOSTS), PROFILE):
                self.fail("the browser was yielded")
        self.assertEqual(str(raised.exception), "Kernel holds no kept session for this connection.")
        self.assertIsNone(raised.exception.__cause__)
        self.assertEqual((fake.created, fake.deleted), ([], []))

    def test_another_error_about_the_profile_shows_the_status_code_and_nothing_else(self):
        fake = self.use(with_profile())
        fake.profile_answer = kernel_error(500)
        with self.assertRaises(BrowserNotRestricted) as raised:
            with kernel_browser(KEY, list(HOSTS), PROFILE):
                self.fail("the browser was yielded")
        text = str(raised.exception)
        self.assertIn("500", text)
        for hidden in (KEY, PROFILE, "made-up body"):
            self.assertNotIn(hidden, text)
        self.assertEqual((fake.created, fake.deleted), ([], []))

    def test_a_name_that_is_not_a_profile_name_never_reaches_kernel(self):
        for name in ("", "persona-", PROFILE + "0", PROFILE.upper(), "other-" + "4e5f" * 8,
                     PROFILE + "\n", 5, ["x"], b"persona-" + b"4e5f" * 8):  # fmt: skip
            fake = self.use(with_profile())
            with self.assertRaises(NoKeptSession):
                with kernel_browser(KEY, list(HOSTS), name):
                    self.fail("the browser was yielded")
            self.assertEqual((fake.keys, fake.calls), ([], []), name)
        self.assertTrue(PROFILE_NAME.fullmatch(PROFILE))

    def test_a_profile_is_never_loaded_into_a_browser_with_no_host_list(self):
        fake = self.use(with_profile())
        with self.assertRaises(ValueError):
            with kernel_browser(KEY, None, PROFILE):
                self.fail("the browser was yielded")
        self.assertEqual((fake.keys, fake.calls), ([], []))

    def test_nothing_downloads_a_profile(self):
        source = Path(browser_module.__file__).read_text(encoding="utf-8")
        self.assertNotIn(".download(", source)
        self.assertNotIn("profiles.delete", source)


class SigninBrowserTest(KernelBrowserTest):
    """Step L: the welcome's browser. Restricted, no profile loaded, kept only on keep()."""

    def test_it_is_created_restricted_with_no_profile_and_deleted_on_exit(self):
        fake = self.use(reply())
        with signin_browser(KEY, list(HOSTS)) as browser:
            self.assertEqual(browser.cdp_url, CDP_URL)
            self.assertNotIn(CDP_URL, repr(browser))
        self.assertEqual(fake.calls, ["create", "delete"])
        self.assertEqual(
            fake.created,
            [
                {
                    "headless": True,
                    "captcha_solver": {"enabled": False},
                    "network": {"allowed_hosts": HOSTS, "private_hosts": []},
                }
            ],
        )
        self.assertEqual((fake.saved, fake.deleted), ([], ["made-up-session"]))

    def test_a_browser_a_person_is_let_into_has_a_screen_and_no_host_list(self):
        """The site's own sign-in page loads parts of itself from hosts nobody can list
        beforehand. Kernel shows no headless browser."""
        fake = self.use(person_reply())
        with signin_browser(KEY, list(HOSTS), shown=True) as browser:
            self.assertEqual(browser.cdp_url, CDP_URL)
        self.assertEqual(
            fake.created,
            [
                {
                    "headless": False,
                    "kiosk_mode": True,
                    "viewport": {"width": 390, "height": 844},
                    "captcha_solver": {"enabled": False},
                    "chrome_policy": {"URLBlocklist": ["accounts.google.com"]},
                }
            ],
        )
        self.assertEqual(fake.calls, ["create", "delete"])  # not shown until show() is called

    def test_a_browser_a_person_is_let_into_is_yielded_only_when_the_reply_confirms_it(self):
        for changes, word in (
            ({"stealth": True}, "stealth"),
            ({"proxy_id": "made-up-proxy"}, "proxy_id"),
            ({"proxy": {"id": "made-up-proxy"}}, "proxy (selected)"),
            ({"captcha_solver": SimpleNamespace(enabled=True)}, "captcha_solver"),
            ({"captcha_solver": None}, "captcha_solver"),
            ({"challenge_handling": True}, "challenge_handling"),
            ({"chrome_policy": None}, "chrome_policy"),
            ({"chrome_policy": {"URLBlocklist": []}}, "chrome_policy"),
            ({"network": SimpleNamespace(allowed_hosts=None, private_hosts=["10.0.0.0/8"])}, "private_hosts"),
            ({"profile": SimpleNamespace(name=PROFILE)}, "profile"),
        ):
            with self.subTest(**changes):
                fake = self.use(person_reply(**changes))
                with self.assertRaises(BrowserNotRestricted) as raised:
                    with signin_browser(KEY, list(HOSTS), shown=True):
                        self.fail("a browser was yielded")
                self.assertEqual(raised.exception.what, word)
                self.assertEqual((fake.views, fake.deleted), ([], ["made-up-session"]))

    def test_only_a_browser_a_person_is_let_into_goes_without_a_host_list(self):
        """A reply that fits the person's browser confirms no other one."""
        for opened in (
            lambda: signin_browser(KEY, list(HOSTS)),
            lambda: kernel_browser(KEY, list(HOSTS)),
            lambda: kernel_browser(KEY, list(HOSTS), PROFILE),
        ):
            fake = self.use(person_reply())
            with self.assertRaises(BrowserNotRestricted) as raised:
                with opened():
                    self.fail("a browser was yielded")
            self.assertEqual(raised.exception.what, "allowed_hosts")
            self.assertEqual(fake.created[0]["network"], {"allowed_hosts": HOSTS, "private_hosts": []})
            self.assertNotIn("chrome_policy", fake.created[0])

    def test_show_asks_for_an_address_to_use_the_browser_for_a_while_and_returns_it(self):
        address = "https://made-up.invalid/live/view?token=FAKE-VIEW-TOKEN"
        fake = self.use(person_reply())
        fake.view_answer = SimpleNamespace(url=address, scope="control", expires_at=None)
        with signin_browser(KEY, list(HOSTS), shown=True) as browser:
            self.assertEqual(browser.show(480), address)
            self.assertNotIn("FAKE-VIEW-TOKEN", repr(browser))
        self.assertEqual(fake.views, [("made-up-session", {"scope": "control", "ttl_seconds": 480})])
        self.assertEqual(fake.calls, ["create", "live_view", "delete"])

    def test_show_gives_nothing_that_is_no_https_address_and_no_error_holds_kernels_words(self):
        for name, answer in (
            ("no address", SimpleNamespace(url=None)),
            ("view only", SimpleNamespace(url="https://made-up.invalid/live", scope="read")),
            ("no scope", SimpleNamespace(url="https://made-up.invalid/live")),
            ("not https", SimpleNamespace(url="http://made-up.invalid/live")),
            ("two lines", SimpleNamespace(url="https://made-up.invalid/live\nhttps://other.invalid/")),
            ("not a word", SimpleNamespace(url=5)),
            ("an error", kernel_error(409)),
        ):
            fake = self.use(person_reply())
            fake.view_answer = answer
            with signin_browser(KEY, list(HOSTS), shown=True) as browser:
                with self.assertRaises(NotShown) as raised:
                    browser.show(480)
            self.assertNotIn("made-up", str(raised.exception), name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)
        self.assertIn("409", str(raised.exception))

    def test_keep_saves_the_session_to_the_profile_by_name(self):
        fake = self.use(reply())
        fake.save_answer = SimpleNamespace(id="made-up-profile-id", name=PROFILE)
        with signin_browser(KEY, list(HOSTS)) as browser:
            self.assertIsNone(browser.keep(PROFILE))
            self.assertEqual(browser.cdp_url, CDP_URL)  # Kernel named no new one
        self.assertEqual(fake.saved, [("made-up-session", {"name": PROFILE})])
        self.assertEqual(fake.calls, ["create", "save_profile", "retrieve_browser", "delete"])
        self.assertEqual(fake.asked_about, ["made-up-session"])

    def test_after_the_save_the_restarted_browsers_connection_url_is_used(self):
        """Step R. The save restarts the browser, and the welcome connects to it again to
        look at the tabs the profile brought back."""
        new_url = "wss://made-up.invalid/browser/cdp?jwt=ANOTHER-FAKE-CDP-TOKEN"
        fake = self.use(reply())
        fake.save_answer = SimpleNamespace(id="made-up-profile-id", name=PROFILE)
        fake.restart_answer = SimpleNamespace(cdp_ws_url=new_url)
        with signin_browser(KEY, list(HOSTS)) as browser:
            browser.keep(PROFILE)
            self.assertEqual(browser.cdp_url, new_url)
            self.assertNotIn("ANOTHER-FAKE-CDP-TOKEN", repr(browser))
        # A reply with no usable URL, or an error, leaves the one from before the save.
        for name, answer in (
            ("no url", SimpleNamespace(cdp_ws_url=None)),
            ("an empty url", SimpleNamespace(cdp_ws_url="")),
            ("not a word", SimpleNamespace(cdp_ws_url=5)),
            ("as a dict with none", {"cdp_ws_url": None}),
            ("an error", kernel_error(500)),
        ):
            fake = self.use(reply())
            fake.save_answer = SimpleNamespace(id="made-up-profile-id", name=PROFILE)
            fake.restart_answer = answer
            with signin_browser(KEY, list(HOSTS)) as browser:
                self.assertIsNone(browser.keep(PROFILE), name)
                self.assertEqual(browser.cdp_url, CDP_URL, name)
        # A save Kernel did not confirm asks nothing about the browser.
        fake = self.use(reply())
        fake.save_answer = None
        with signin_browser(KEY, list(HOSTS)) as browser:
            with self.assertRaises(SessionNotKept):
                browser.keep(PROFILE)
        self.assertNotIn("retrieve_browser", fake.calls)

    def test_a_save_kernel_does_not_confirm_is_not_kept(self):
        for name, answer in (
            ("no reply", None),
            ("another profile", SimpleNamespace(id="x", name="persona-" + "0" * 32)),
            ("no name", SimpleNamespace(id="x", name=None)),
        ):
            fake = self.use(reply())
            fake.save_answer = answer
            with signin_browser(KEY, list(HOSTS)) as browser:
                with self.assertRaises(SessionNotKept) as raised:
                    browser.keep(PROFILE)
            self.assertEqual(str(raised.exception), "Kernel did not keep the session.", name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)

    def test_an_error_from_the_save_shows_the_status_code_and_nothing_else(self):
        fake = self.use(reply())
        fake.save_answer = kernel_error(409)
        with signin_browser(KEY, list(HOSTS)) as browser:
            with self.assertRaises(SessionNotKept) as raised:
                browser.keep(PROFILE)
        text = str(raised.exception)
        self.assertEqual(text, "Kernel did not keep the session. HTTP 409.")
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_a_name_that_is_not_a_profile_name_is_never_saved_to(self):
        fake = self.use(reply())
        with signin_browser(KEY, list(HOSTS)) as browser:
            for name in ("", "my-profile", PROFILE + "0", None, 5):
                with self.assertRaises(SessionNotKept):
                    browser.keep(name)
        self.assertEqual(fake.saved, [])

    def test_a_reply_that_does_not_confirm_the_restriction_yields_nothing(self):
        for changes, word in (
            ({"stealth": True}, "stealth"),
            ({"captcha_solver": SimpleNamespace(enabled=True)}, "captcha_solver"),
            ({"network": SimpleNamespace(allowed_hosts=[HOSTS[0]], private_hosts=[])}, "allowed_hosts"),
            ({"proxy": {"id": "made-up"}}, "proxy (selected)"),
            ({"profile": SimpleNamespace(id="x", name=PROFILE)}, "profile"),
        ):
            fake = self.use(reply(**changes))
            with self.assertRaises(BrowserNotRestricted) as raised:
                with signin_browser(KEY, list(HOSTS)):
                    self.fail("the browser was yielded")
            self.assertEqual(raised.exception.what, word)
            self.assertEqual(fake.deleted, ["made-up-session"], word)

    def test_a_bad_host_list_raises_before_any_call_to_kernel(self):
        for hosts in (None, [], ["*.com"]):
            fake = self.use(reply())
            with self.assertRaises(BrowserNotRestricted):
                with signin_browser(KEY, hosts):
                    self.fail("the browser was yielded")
            self.assertEqual((fake.keys, fake.calls), ([], []), hosts)


if __name__ == "__main__":
    unittest.main()
