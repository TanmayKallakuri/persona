"""The browsers of Browser Use's cloud. No network: a made-up service answers."""

import unittest
from unittest import mock

import httpx

from persona import cloud_browser
from persona.browser import BrowserNotRestricted, NoKeptSession, NotShown, SessionNotKept, kernel_browser
from persona.cloud_browser import (
    LOOKS,
    cloud_kept_browser,
    cloud_signin_browser,
    for_forgetting,
    for_reading,
    forget,
    sender,
)
from persona.config import Config, ConfigError

BROWSER_ID, POLICY_ID = "3c90c3cc-0d44-4b50-8888-8dd25736052a", "6f1c2a4e-8b0d-4e7a-9f3c-2d5b7e9a1c40"
CDP_URL = "wss://made-up.invalid/?token=FAKE-CDP-TOKEN"
LIVE_URL = "https://live.made-up.invalid/?wss=FAKE-LIVE-TOKEN"
HOSTS = ["shop.example", "*.shop.example"]
NAME, OTHER_NAME = "persona-" + "4e5f" * 8, "persona-" + "6a7b" * 8


class Service:
    """Answers as Browser Use's documentation says (30 December 2026)."""

    def __init__(self, held=(), **changes) -> None:
        self.asked: list[tuple[str, str, object]] = []
        self.profiles = {f"{n:08d}-0000-4000-8000-000000000000": name for n, name in enumerate(held, 1)}  # id -> name
        self.in_use: str | None = None  # the profile of the browser that runs
        self.made = {"id": BROWSER_ID, "status": "active", "solveCaptchas": False, "cdpUrl": CDP_URL, "liveUrl": LIVE_URL}
        self.changes = changes
        self.costs = iter([("0", "0", "0"), ("0.004", "0.031", "6.2")])
        self.answers: dict = {}  # (method, path) -> the answers that come first

    def __call__(self, method, path, body=None):
        self.asked.append((method, path, body))
        first = self.answers.get((method, path))
        if first:
            return first.pop(0)
        if path.startswith("/profiles"):
            return self.profile(method, path, body)
        if (method, path) == ("POST", "/network-policies"):
            return 201, {"id": POLICY_ID, "allow": {"domains": []}, "block": {"domains": []}, **body}
        if (method, path) == ("POST", "/browsers"):
            self.in_use = body["profileId"]
            return 201, {**self.made, "profileId": self.in_use, **self.changes}
        if method == "GET":
            browser, proxy, size = next(self.costs, ("0", "0", "0"))
            return 200, {**self.made, "status": "stopped", "browserCost": browser, "proxyCost": proxy, "proxyUsedMb": size}
        if method == "PATCH":
            self.in_use = None
        return (204, None) if method == "DELETE" else (200, self.made)

    def profile(self, method, path, body):
        if method == "GET":
            # The search finds a part of a name too.
            query = path.partition("&query=")[2]
            return 200, {"items": [{"id": key, "name": name} for key, name in self.profiles.items() if query in (name or "")]}
        if method == "POST":
            key = f"9{len(self.profiles):07d}-0000-4000-8000-000000000000"
            self.profiles[key] = body["name"]
            return 201, {"id": key, "name": body["name"]}
        key = path.removeprefix("/profiles/")
        if key not in self.profiles:
            return 404, {"detail": "Profile not found"}
        if method == "PATCH":
            self.profiles[key] = body["name"]
            return 200, {"id": key, "name": body["name"]}
        if key == self.in_use:
            return 409, {"detail": "Profile is in use. Stop its sessions and try again."}
        del self.profiles[key]
        return 204, None

    def done(self) -> list[str]:
        """What was asked for besides profiles."""
        return [
            f"{method} {path.replace(BROWSER_ID, 'B').replace(POLICY_ID, 'P')}"
            for method, path, _ in self.asked if not path.startswith("/profiles")
        ]  # fmt: skip


ENDED = ["PATCH /browsers/B", "DELETE /network-policies/P"]


def body_of(service, path):
    return next(body for method, asked, body in service.asked if (method, asked) == ("POST", path))


class CloudBrowserTest(unittest.TestCase):
    def test_it_is_asked_for_without_a_solver_or_a_recording_and_says_its_cost(self):
        service, waited = Service(), []
        with cloud_signin_browser(service, HOSTS, waited.append) as browser:
            self.assertEqual(browser.cdp_url, CDP_URL)
            self.assertEqual(body_of(service, "/network-policies")["block"], {"domains": ["accounts.google.com"]})
            (profile_id,) = service.profiles
            self.assertEqual(body_of(service, "/browsers"), {
                "solveCaptchas": False, "proxyCountryCode": "us", "networkPolicyId": POLICY_ID, "profileId": profile_id,
                "timeout": 60, "enableRecording": False, "allowResizing": False,
            })  # fmt: skip
            self.assertEqual(browser.rows, [])
            self.assertEqual(browser.show(420), LIVE_URL)
        self.assertEqual(service.done()[2:], [*ENDED, "GET /browsers/B", "GET /browsers/B"])
        self.assertEqual(next(body for method, path, body in service.asked if method == "PATCH"), {"action": "stop"})
        (row,) = browser.rows
        self.assertEqual(row["args_redacted"], {"browser": "browser-use", "browser_usd": "0.004", "proxy_usd": "0.031", "proxy_mb": "6.2"})
        self.assertEqual(len(waited), 1)

    def test_a_session_that_is_not_kept_is_deleted_and_so_is_one_a_cut_off_welcome_left(self):
        service = Service(held=["persona-not-kept", OTHER_NAME])
        with cloud_signin_browser(service, HOSTS, lambda _: None):
            self.assertEqual(sorted(service.profiles.values()), sorted([OTHER_NAME, "persona-not-kept"]))  # the new one
        self.assertEqual(list(service.profiles.values()), [OTHER_NAME])
        for stop in (RuntimeError, KeyboardInterrupt):
            service = Service()
            with self.assertRaises(stop), cloud_signin_browser(service, HOSTS, lambda _: None):
                raise stop()
            self.assertEqual(service.profiles, {})

    def test_a_kept_session_takes_the_connections_name_in_place_of_the_one_before(self):
        service = Service(held=[NAME, OTHER_NAME])
        with cloud_signin_browser(service, HOSTS, lambda _: None) as browser:
            browser.keep(NAME)
            kept = service.in_use
        self.assertEqual(service.profiles, {"00000002-0000-4000-8000-000000000000": OTHER_NAME, kept: NAME})

    def test_a_session_is_not_called_kept_when_a_step_of_it_failed(self):
        held = "00000001-0000-4000-8000-000000000000"
        for ask, answers in (
            (("GET", f"/profiles?pageSize=100&query={NAME}"), [(503, None)]),
            (("DELETE", f"/profiles/{held}"), [(409, None)] * LOOKS),
            (("PATCH", None), [(500, None)]),
            (("PATCH", None), [(200, {"name": "another"})]),
        ):
            service = Service(held=[NAME])
            with cloud_signin_browser(service, HOSTS, lambda _: None) as browser:
                service.answers[(ask[0], ask[1] or f"/profiles/{service.in_use}")] = answers
                self.assertRaises(SessionNotKept, browser.keep, NAME)
            self.assertLessEqual(list(service.profiles), [held])  # what this sign-in made is deleted
        with cloud_signin_browser(Service(), HOSTS, lambda _: None) as browser:
            for name in ("persona-not-kept", NAME + "/x", "", None):
                self.assertRaises(SessionNotKept, browser.keep, name)

    def test_an_address_that_is_none_is_not_shown(self):
        for shown in (None, "", "http://live.made-up.invalid/", "https://live.made-up.invalid/ x"):
            with cloud_signin_browser(Service(liveUrl=shown), HOSTS, lambda _: None) as browser:
                self.assertRaises(NotShown, browser.show, 420)

    def test_it_is_stopped_whatever_happens(self):
        for stop in (RuntimeError, KeyboardInterrupt):
            service = Service()
            with self.assertRaises(stop), cloud_signin_browser(service, HOSTS, self.fail):
                raise stop()
            self.assertEqual(service.done()[2:], ENDED)
        # A stop that did not get through is asked for again: the browser costs until then.
        service = Service()
        service.answers[("PATCH", f"/browsers/{BROWSER_ID}")] = [(0, None), (503, None)]
        with cloud_signin_browser(service, HOSTS, lambda _: None):
            pass
        self.assertEqual(service.done().count("PATCH /browsers/B"), 3)

    def test_what_a_reply_does_not_confirm_is_not_used(self):
        for what, changes in (
            ("captcha_solver", {"solveCaptchas": True}), ("captcha_solver", {"solveCaptchas": None}),
            ("profile", {"profileId": POLICY_ID}), ("profile", {"profileId": None}),
            ("status", {"status": "stopped"}), ("cdp_url", {"cdpUrl": None}), ("cdp_url", {"cdpUrl": "ws://made-up.invalid/"}),
        ):  # fmt: skip
            for opened in (
                lambda service: cloud_signin_browser(service, HOSTS, self.fail),
                lambda service: cloud_kept_browser(service, HOSTS, NAME),
            ):
                service = Service(held=[NAME], **changes)
                with self.assertRaises(BrowserNotRestricted) as raised, opened(service):
                    self.fail("it was used")
                self.assertEqual(raised.exception.what, what)
                self.assertEqual(service.done()[2:], ENDED)
                self.assertEqual(list(service.profiles.values()), [NAME])
        for listed in ({"defaultAction": "allow"}, {"allow": {"domains": ["shop.example", "else.example"]}}, {"allow": None}):
            service = Service(held=[NAME])
            asked = {"defaultAction": "block", "allow": {"domains": ["shop.example"]}, "block": {"domains": []}}
            service.answers[("POST", "/network-policies")] = [(201, {"id": POLICY_ID, **asked, **listed})]
            with self.assertRaises(BrowserNotRestricted) as raised, cloud_kept_browser(service, HOSTS, NAME):
                self.fail("it was used")
            self.assertEqual(raised.exception.what, "network policy")
            self.assertEqual(service.done(), ["POST /network-policies", "DELETE /network-policies/P"])

    def test_a_refusal_says_its_status_and_nothing_of_the_reply(self):
        for path, status, what in (
            ("/profiles", 403, "profile (HTTP 403)"), ("/network-policies", 401, "network policy (HTTP 401)"),
            ("/browsers", 402, "browser (HTTP 402)"), ("/browsers", 0, "browser (HTTP 0)"),
        ):  # fmt: skip
            service = Service()
            service.answers[("POST", path)] = [(status, {"detail": "Insufficient credits, says the reply"})]
            with self.assertRaises(BrowserNotRestricted) as raised, cloud_signin_browser(service, HOSTS, self.fail):
                self.fail("it was used")
            self.assertEqual(raised.exception.what, what)
            self.assertNotIn("credits", str(raised.exception))
            ended = {"/profiles": [], "/network-policies": ["POST /network-policies"]}
            self.assertEqual(service.done()[-1:], ended.get(path, ["DELETE /network-policies/P"]))
            self.assertEqual(service.profiles, {})
        service = Service()
        with self.assertRaises(BrowserNotRestricted), cloud_signin_browser(service, ["https://shop.example"], self.fail):
            self.fail("it was used")
        self.assertEqual(service.asked, [])

    def test_a_cost_that_is_never_said_or_is_no_amount_is_left_out(self):
        service, waited = Service(), []
        service.costs = iter([("a lot", None, "0")] * LOOKS)
        with cloud_signin_browser(service, HOSTS, waited.append) as browser:
            pass
        self.assertEqual(browser.rows[0]["args_redacted"], {"browser": "browser-use", "proxy_mb": "0"})
        self.assertEqual(len(waited), LOOKS)

    def test_the_key_goes_to_the_service_directly_and_into_no_error(self):
        asked = []

        def answer(request):
            asked.append(request)
            if len(asked) == 1:
                return httpx.Response(201, json={"id": POLICY_ID})
            if len(asked) == 2:
                return httpx.Response(502, text="<html>")
            raise httpx.ConnectError("made-up failure")

        client = httpx.Client

        def direct(**given):
            self.assertIs(given.pop("trust_env"), False)
            return client(transport=httpx.MockTransport(answer), **given)

        with mock.patch.object(cloud_browser.httpx, "Client", direct):
            send = sender("FAKE-KEY")
            self.assertEqual(send("POST", "/network-policies", {"name": "x"}), (201, {"id": POLICY_ID}))
            self.assertEqual(send("DELETE", "/network-policies/x"), (0, None))
            self.assertEqual(send("GET", "/browsers/x"), (0, None))
        self.assertEqual(str(asked[0].url), "https://api.browser-use.com/api/v4/network-policies")
        self.assertEqual(asked[0].headers["X-Browser-Use-API-Key"], "FAKE-KEY")


class KeptBrowserTest(unittest.TestCase):
    """The browser a dream reads with."""

    def test_it_has_the_kept_session_and_reaches_the_sites_hosts_alone(self):
        service = Service(held=[OTHER_NAME, NAME, NAME + "-old"])
        with cloud_kept_browser(service, [*HOSTS, "img.elsewhere.example"], NAME) as cdp_url:
            self.assertEqual(cdp_url, CDP_URL)
            self.assertEqual(service.in_use, "00000002-0000-4000-8000-000000000000")
        policy = body_of(service, "/network-policies")
        self.assertEqual((policy["defaultAction"], policy["allow"]), ("block", {"domains": ["img.elsewhere.example", "shop.example"]}))
        self.assertNotIn("block", policy)
        self.assertIs(body_of(service, "/browsers")["solveCaptchas"], False)
        self.assertEqual(service.done()[2:], ENDED)
        self.assertEqual(len(service.profiles), 3)  # a read deletes and renames none

    def test_without_one_session_of_that_name_no_browser_is_started(self):
        for held, name in (((), NAME), ((OTHER_NAME,), NAME), ((NAME, NAME), NAME), ((NAME,), "persona-not-kept"), ((NAME,), None)):
            service = Service(held=held)
            with self.assertRaises(NoKeptSession), cloud_kept_browser(service, HOSTS, name):
                self.fail("it was used")
            self.assertEqual(service.done(), [])
        # A service that cannot say is not taken for one that holds none: the person would be
        # asked to sign in again for it.
        service = Service(held=[NAME])
        service.answers[("GET", f"/profiles?pageSize=100&query={NAME}")] = [(503, None)]
        with self.assertRaises(BrowserNotRestricted) as raised, cloud_kept_browser(service, HOSTS, NAME):
            self.fail("it was used")
        self.assertEqual(raised.exception.what, "profiles (HTTP 503)")

    def test_a_session_is_forgotten_by_its_name_and_only_a_delete_that_worked_counts(self):
        service, waited = Service(held=[NAME, OTHER_NAME, NAME]), []
        first = "00000001-0000-4000-8000-000000000000"
        service.answers[("DELETE", f"/profiles/{first}")] = [(409, None), (409, None)]  # let go of a little later
        self.assertIs(forget(service, NAME, waited.append), True)
        self.assertEqual((list(service.profiles.values()), len(waited)), ([OTHER_NAME], 2))
        self.assertIs(forget(service, NAME, self.fail), True)  # none is held: nothing to delete
        for ask, answers in ((("DELETE", f"/profiles/{first}"), [(500, None)] * LOOKS), (("GET", f"/profiles?pageSize=100&query={NAME}"), [(0, None)])):
            service = Service(held=[NAME])
            service.answers[ask] = answers
            self.assertIs(forget(service, NAME, lambda _: None), False)

    def test_a_site_is_read_where_the_person_was_signed_in(self):
        off = Config("made-up", "made-up", "https://backend.invalid/functions/v1/ingest", "made-up")
        on = Config("made-up", "made-up", "https://backend.invalid/functions/v1/ingest", "made-up", signin_browser="browser-use", browser_use_api_key="made-up")
        for config, site, kernels in ((off, "shop.example", True), (on, "shop.example", False), (on, "lambdatest-playground", True)):
            self.assertEqual(for_reading(config)(site) is kernel_browser, kernels, site)
        with mock.patch.object(cloud_browser, "sender", lambda key: Service(held=[NAME])):
            with for_reading(on)("shop.example")("the Kernel key", HOSTS, NAME) as cdp_url:
                self.assertEqual(cdp_url, CDP_URL)
            self.assertIs(for_forgetting(on)(NAME), True)
        # What was kept there is deleted there, whatever the setting says today.
        self.assertRaises(ConfigError, for_forgetting, off)


if __name__ == "__main__":
    unittest.main()
