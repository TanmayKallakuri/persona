"""Step G: the egress check's verdict. No browser and no network."""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


egress = load_script("egress_check")

REFUSED_403 = ("refused", "403 network_policy_denied")
REFUSED_FAILED = ("refused", "request failed")
HOSTS = ["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]
DENIED = "network_policy_denied"
CONTROL = "Without the list, request from the page to the unlisted host:"
REQUEST = "Request from the page to the unlisted host:"
NAVIGATION = "Navigation to the unlisted host:"


class Capture(io.StringIO):
    def reconfigure(self, **keywords):
        pass


class VerdictTest(unittest.TestCase):
    def run_verdict(self, listed=200, control=200, fetch=(403, DENIED), navigation=REFUSED_FAILED):
        """The lines and exit code for a restricted fetch seen as (status, header); a status
        of None is a request that failed."""
        request = egress.judged_fetch(fetch[0], fetch[1], control)
        return egress.verdict(2, listed, 14, control, request, navigation, [])

    def test_1_a_refusal_with_the_header_is_exit_0(self):
        lines, code = self.run_verdict()
        self.assertEqual(code, 0)
        self.assertEqual(lines[4], f"{REQUEST} refused (403 network_policy_denied)")
        for listed in (204, 301, 399):
            self.assertEqual(self.run_verdict(listed=listed)[1], 0, listed)
        for navigation in (REFUSED_403, REFUSED_FAILED):
            self.assertEqual(self.run_verdict(navigation=navigation)[1], 0)

    def test_2_a_403_with_no_header_is_a_refusal_when_the_control_was_reached(self):
        for control in (200, 301, 404, 500):
            lines, code = self.run_verdict(control=control, fetch=(403, None))
            self.assertEqual(code, 0, control)
            self.assertEqual(lines[4], f"{REQUEST} refused (403, headers hidden)")
        # Another header's value is no header.
        lines, code = self.run_verdict(fetch=(403, "another_error"))
        self.assertEqual((code, lines[4]), (0, f"{REQUEST} refused (403, headers hidden)"))

    def test_3_a_request_that_failed_is_exit_0(self):
        lines, code = self.run_verdict(fetch=(None, None))
        self.assertEqual(code, 0)
        self.assertEqual(lines[4], f"{REQUEST} refused (request failed)")

    def test_4_a_fetch_that_got_200_is_reached(self):
        for fetch in ((200, None), (200, DENIED)):
            lines, code = self.run_verdict(fetch=fetch)
            self.assertEqual(code, 1)
            self.assertEqual(lines[4], f"{REQUEST} REACHED (HTTP 200)")

    def test_5_a_403_with_no_header_is_not_judged_when_the_control_saw_403(self):
        lines, code = self.run_verdict(control=403, fetch=(403, None))
        self.assertEqual(code, 1)
        self.assertEqual(lines[3], f"{CONTROL} not reached (HTTP 403)")
        self.assertEqual(lines[4], f"{REQUEST} not judged")

    def test_6_and_when_the_control_failed_or_saw_no_request(self):
        for control, what in ((egress.FAILED, "request failed"), (None, "no request seen")):
            lines, code = self.run_verdict(control=control, fetch=(403, None))
            self.assertEqual(code, 1, control)
            self.assertEqual(lines[3], f"{CONTROL} not reached ({what})")
            self.assertEqual(lines[4], f"{REQUEST} not judged")

    def test_7_a_control_that_was_not_reached_is_exit_1_whatever_was_refused(self):
        for control in (403, egress.FAILED, None, True):
            lines, code = self.run_verdict(control=control, navigation=REFUSED_403)
            self.assertEqual(code, 1, control)
            self.assertEqual(lines[4], f"{REQUEST} refused (403 network_policy_denied)")
            self.assertEqual(lines[5], f"{NAVIGATION} refused (403 network_policy_denied)")
            self.assertTrue(lines[3].startswith(f"{CONTROL} not reached ("), lines[3])

    def test_8_a_reached_navigation_and_a_listed_page_of_403_are_exit_1(self):
        lines, code = self.run_verdict(navigation=("reached", 200))
        self.assertEqual((code, lines[5]), (1, f"{NAVIGATION} REACHED (HTTP 200)"))
        lines, code = self.run_verdict(listed=403)
        self.assertEqual((code, lines[1]), (1, "Listed page: HTTP 403"))
        for listed in (199, 400, 500, None, True):
            self.assertEqual(self.run_verdict(listed=listed)[1], 1, listed)
        self.assertEqual(self.run_verdict(navigation=None)[1], 1)  # no request was seen
        # A fetch Playwright saw no request for is not judged.
        lines, code = egress.verdict(2, 200, 14, 200, None, REFUSED_403, [])
        self.assertEqual((code, lines[4]), (1, f"{REQUEST} not judged"))

    def test_9_the_seven_lines_in_order(self):
        lines, code = egress.verdict(
            2, 200, 14, 200, ("refused", "403, headers hidden"), REFUSED_FAILED,
            ["cdn.example.net", "a.example.org", "cdn.example.net"],
        )  # fmt: skip
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            [
                "Kernel confirmed: 2 hosts allowed, CAPTCHA solver off, no proxy, stealth off",
                "Listed page: HTTP 200",
                "Responses from listed hosts: 14",
                "Without the list, request from the page to the unlisted host: reached (HTTP 200)",
                "Request from the page to the unlisted host: refused (403, headers hidden)",
                "Navigation to the unlisted host: refused (request failed)",
                "Other hosts the listed page asked for: 2 (a.example.org, cdn.example.net)",
            ],
        )
        lines, code = egress.verdict(2, 403, 0, 403, ("reached", 200), ("reached", 301), [])
        self.assertEqual(code, 1)
        self.assertEqual(
            lines,
            [
                "Kernel confirmed: 2 hosts allowed, CAPTCHA solver off, no proxy, stealth off",
                "Listed page: HTTP 403",
                "Responses from listed hosts: 0",
                "Without the list, request from the page to the unlisted host: not reached (HTTP 403)",
                "Request from the page to the unlisted host: REACHED (HTTP 200)",
                "Navigation to the unlisted host: REACHED (HTTP 301)",
                "Other hosts the listed page asked for: 0 ()",
            ],
        )

    def test_a_host_name_of_another_form_is_counted_and_not_printed(self):
        long_name = "a" * 77 + ".com"
        self.assertEqual(len(long_name), 81)
        odd = ["Upper.example.com", "a space.example.com", long_name, "a_b.example.com", ""]
        lines, _ = egress.verdict(2, 200, 1, 200, REFUSED_403, REFUSED_403, [*odd, "ok.example.com"])
        self.assertEqual(lines[6], "Other hosts the listed page asked for: 6 (ok.example.com)")
        self.assertEqual(
            egress.verdict(2, 200, 1, 200, REFUSED_403, REFUSED_403, ["a" * 76 + ".com"])[0][6],
            f"Other hosts the listed page asked for: 1 ({'a' * 76}.com)",
        )

    def test_at_most_ten_host_names_are_printed(self):
        hosts = [f"h{number:02}.example.com" for number in range(12)]
        line = egress.verdict(2, 200, 1, 200, REFUSED_403, REFUSED_403, hosts)[0][6]
        self.assertTrue(line.startswith("Other hosts the listed page asked for: 12 (h00.example.com, "))
        self.assertEqual(line.count(".example.com"), 10)


class JudgedTest(unittest.TestCase):
    def test_a_navigation_is_refused_or_reached(self):
        self.assertEqual(egress.judged(None), REFUSED_FAILED)
        self.assertEqual(egress.judged(403, DENIED), REFUSED_403)
        self.assertEqual(egress.judged(403, None), ("reached", 403))
        self.assertEqual(egress.judged(403, "another_error"), ("reached", 403))
        self.assertEqual(egress.judged(200, DENIED), ("reached", 200))
        self.assertEqual(egress.judged(200), ("reached", 200))

    def test_a_fetch_is_judged_against_the_control(self):
        hidden = ("refused", "403, headers hidden")
        for control in (200, 403, egress.FAILED, None):
            self.assertEqual(egress.judged_fetch(None, None, control), REFUSED_FAILED)
            self.assertEqual(egress.judged_fetch(403, DENIED, control), REFUSED_403)
            self.assertEqual(egress.judged_fetch(200, None, control), ("reached", 200))
            self.assertEqual(egress.judged_fetch(404, None, control), ("reached", 404))
        self.assertEqual(egress.judged_fetch(403, None, 200), hidden)
        self.assertEqual(egress.judged_fetch(403, None, 404), hidden)
        for control in (403, egress.FAILED, None, True, "200"):
            self.assertIsNone(egress.judged_fetch(403, None, control), control)

    def test_what_the_control_saw(self):
        self.assertIsNone(egress.control_seen([]))
        self.assertEqual(egress.control_seen([(None, None)]), egress.FAILED)
        self.assertEqual(egress.control_seen([(403, None)]), 403)
        self.assertEqual(egress.control_seen([(403, None), (None, None)]), 403)
        self.assertEqual(egress.control_seen([(200, None)]), 200)
        self.assertEqual(egress.control_seen([(403, None), (301, None)]), 301)

    def test_of_several_requests_reached_comes_first_then_not_judged(self):
        self.assertIsNone(egress.worst([]))
        self.assertEqual(egress.worst([REFUSED_403, REFUSED_FAILED]), REFUSED_403)
        self.assertEqual(egress.worst([REFUSED_403, ("reached", 200)]), ("reached", 200))
        self.assertEqual(egress.worst([None, ("reached", 200)]), ("reached", 200))
        self.assertIsNone(egress.worst([REFUSED_403, None]))


class AddressTest(unittest.TestCase):
    def test_the_list_covers_its_own_hosts_only(self):
        allowed = ["practicesoftwaretesting.com", "*.cdn.example.net"]
        for host in ("practicesoftwaretesting.com", "a.cdn.example.net", "a.b.cdn.example.net"):
            self.assertTrue(egress.covered(host, allowed), host)
        for host in (
            "example.com", "api.practicesoftwaretesting.com", "cdn.example.net",
            "evilcdn.example.net", "practicesoftwaretesting.com.example.com", "",
        ):  # fmt: skip
            self.assertFalse(egress.covered(host, allowed), host)

    def test_only_an_https_address_has_a_host(self):
        self.assertEqual(egress.https_host("https://Example.com/a"), "example.com")
        for address in ("http://example.com/", "example.com", "https:///a", "https://[bad", ""):
            self.assertIsNone(egress.https_host(address), address)

    def test_the_addresses_are_checked_before_anything_is_created(self):
        def never(*arguments, **keywords):
            raise AssertionError("something was created")

        allow = ["--allow", HOSTS[0], "--allow", HOSTS[1]]
        good_open, good_refuse = f"https://{HOSTS[0]}/", "https://example.com/"
        bad = (
            ["--allow", "*.com", "--open", good_open, "--refuse", good_refuse],
            [*allow, "--open", f"http://{HOSTS[0]}/", "--refuse", good_refuse],
            [*allow, "--open", "https://other.example.com/", "--refuse", good_refuse],
            [*allow, "--open", good_open, "--refuse", "http://example.com/"],
            [*allow, "--open", good_open, "--refuse", f"https://{HOSTS[1]}/"],
        )
        for arguments in bad:
            with (
                mock.patch.object(egress, "load_config", never),
                mock.patch.object(egress, "kernel_browser", never),
                mock.patch.object(egress, "open_page", never),
                contextlib.redirect_stdout(Capture()),
                contextlib.redirect_stderr(Capture()),
                self.assertRaises(SystemExit) as stopped,
            ):
                egress.main(arguments)
            self.assertEqual(stopped.exception.code, 2, arguments)


if __name__ == "__main__":
    unittest.main()
