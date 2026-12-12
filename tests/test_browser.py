"""Step G: the restricted Kernel browser. No network: a fake client stands in for Kernel."""

import unittest
from types import SimpleNamespace
from unittest import mock

import httpx
from kernel import APIStatusError

from persona import browser as browser_module
from persona.browser import BrowserNotRestricted, kernel_browser

KEY = "FAKE-KERNEL-KEY-5d1e"
CDP_URL = "wss://cdp.invalid/devtools/browser/made-up?token=FAKE-CDP-TOKEN"
HOSTS = ["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]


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
        self.browsers = SimpleNamespace(create=self.create, delete_by_id=self.deleted.append)

    def __call__(self, api_key):
        self.keys.append(api_key)
        return self

    def create(self, *arguments, **keywords):
        assert not arguments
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


if __name__ == "__main__":
    unittest.main()
