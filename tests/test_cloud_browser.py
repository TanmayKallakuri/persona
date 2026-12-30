"""The browser of a sign-in at Browser Use's cloud. No network: a made-up service answers."""

import unittest
from unittest import mock

import httpx

from persona import cloud_browser
from persona.browser import BrowserNotRestricted, NotShown, SessionNotKept
from persona.cloud_browser import COST_LOOKS, cloud_signin_browser, sender

BROWSER_ID, POLICY_ID = "3c90c3cc-0d44-4b50-8888-8dd25736052a", "6f1c2a4e-8b0d-4e7a-9f3c-2d5b7e9a1c40"
CDP_URL = "wss://made-up.invalid/?token=FAKE-CDP-TOKEN"
HOSTS = ["shop.example", "*.shop.example"]


class Service:
    """Answers as Browser Use's documentation says (30 December 2026)."""

    def __init__(self, **changes) -> None:
        self.asked: list[tuple[str, str, object]] = []
        self.made = {"id": BROWSER_ID, "status": "active", "solveCaptchas": False, "profileId": None, "cdpUrl": CDP_URL, **changes}
        self.costs = iter([("0", "0", "0"), ("0.004", "0.031", "6.2")])
        self.answers: dict = {}  # (method, path) -> the answers that come first

    def __call__(self, method, path, body=None):
        self.asked.append((method, path, body))
        first = self.answers.get((method, path))
        if first:
            return first.pop(0)
        if (method, path) == ("POST", "/network-policies"):
            return 201, {"id": POLICY_ID, **body}
        if (method, path) == ("POST", "/browsers"):
            return 201, self.made
        if method == "GET":
            browser, proxy, size = next(self.costs, ("0", "0", "0"))
            return 200, {**self.made, "status": "stopped", "browserCost": browser, "proxyCost": proxy, "proxyUsedMb": size}
        return (204, None) if method == "DELETE" else (200, self.made)

    def done(self) -> list[str]:
        return [f"{method} {path.replace(BROWSER_ID, 'B').replace(POLICY_ID, 'P')}" for method, path, _ in self.asked]


ENDED = ["PATCH /browsers/B", "DELETE /network-policies/P"]


class CloudBrowserTest(unittest.TestCase):
    def test_it_is_asked_for_without_a_solver_a_profile_or_a_recording_and_says_its_cost(self):
        service, waited = Service(), []
        with cloud_signin_browser(service, HOSTS, waited.append) as browser:
            self.assertEqual(browser.cdp_url, CDP_URL)
            self.assertEqual(service.asked[0][2]["block"], {"domains": ["accounts.google.com"]})
            self.assertEqual(service.asked[1], ("POST", "/browsers", {
                "solveCaptchas": False, "proxyCountryCode": "us", "networkPolicyId": POLICY_ID, "timeout": 60,
                "enableRecording": False, "allowResizing": False,
            }))  # fmt: skip
            self.assertEqual(browser.rows, [])
            # Nothing is kept there, and the person is not let in.
            self.assertRaises(SessionNotKept, browser.keep, "persona-" + "4e5f" * 8)
            self.assertRaises(NotShown, browser.show, 420)
        self.assertEqual(service.done()[2:], ["PATCH /browsers/B", "GET /browsers/B", "GET /browsers/B", "DELETE /network-policies/P"])
        self.assertEqual(service.asked[2][2], {"action": "stop"})
        (row,) = browser.rows
        self.assertEqual(row["args_redacted"], {"browser": "browser-use", "browser_usd": "0.004", "proxy_usd": "0.031", "proxy_mb": "6.2"})
        self.assertEqual(len(waited), 1)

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

    def test_what_the_reply_does_not_confirm_is_not_used(self):
        for what, changes in (
            ("captcha_solver", {"solveCaptchas": True}), ("captcha_solver", {"solveCaptchas": None}), ("profile", {"profileId": POLICY_ID}),
            ("status", {"status": "stopped"}), ("cdp_url", {"cdpUrl": None}), ("cdp_url", {"cdpUrl": "ws://made-up.invalid/"}),
        ):  # fmt: skip
            service = Service(**changes)
            with self.assertRaises(BrowserNotRestricted) as raised, cloud_signin_browser(service, HOSTS, self.fail):
                self.fail("it was used")
            self.assertEqual(raised.exception.what, what)
            self.assertEqual(service.done()[2:], ENDED)

    def test_a_refusal_says_its_status_and_nothing_of_the_reply(self):
        for path, status, what in (("/network-policies", 401, "network policy (HTTP 401)"), ("/browsers", 402, "browser (HTTP 402)"), ("/browsers", 0, "browser (HTTP 0)")):
            service = Service()
            service.answers[("POST", path)] = [(status, {"detail": "Insufficient credits, says the reply"})]
            with self.assertRaises(BrowserNotRestricted) as raised, cloud_signin_browser(service, HOSTS, self.fail):
                self.fail("it was used")
            self.assertEqual(raised.exception.what, what)
            self.assertNotIn("credits", str(raised.exception))
            self.assertEqual(service.done()[-1], "DELETE /network-policies/P" if path == "/browsers" else "POST /network-policies")
        service = Service()
        with self.assertRaises(BrowserNotRestricted), cloud_signin_browser(service, ["https://shop.example"], self.fail):
            self.fail("it was used")
        self.assertEqual(service.asked, [])

    def test_a_cost_that_is_never_said_or_is_no_amount_is_left_out(self):
        service, waited = Service(), []
        service.costs = iter([("a lot", None, "0")] * COST_LOOKS)
        with cloud_signin_browser(service, HOSTS, waited.append) as browser:
            pass
        self.assertEqual(browser.rows[0]["args_redacted"], {"browser": "browser-use", "proxy_mb": "0"})
        self.assertEqual(len(waited), COST_LOOKS)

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


if __name__ == "__main__":
    unittest.main()
