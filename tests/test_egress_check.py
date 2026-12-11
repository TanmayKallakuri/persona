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


class Capture(io.StringIO):
    def reconfigure(self, **keywords):
        pass


class VerdictTest(unittest.TestCase):
    def code(self, listed_status=200, request=REFUSED_403, navigation=REFUSED_FAILED) -> int:
        return egress.verdict(2, listed_status, 14, request, navigation, [])[1]

    def test_exit_0_only_for_a_listed_page_and_two_refusals(self):
        for status in (200, 204, 301, 399):
            self.assertEqual(self.code(listed_status=status), 0, status)
        for request in (REFUSED_403, REFUSED_FAILED):
            for navigation in (REFUSED_403, REFUSED_FAILED):
                self.assertEqual(self.code(request=request, navigation=navigation), 0)

    def test_anything_else_is_exit_1(self):
        self.assertEqual(self.code(request=("reached", 200)), 1)
        self.assertEqual(self.code(navigation=("reached", 200)), 1)
        self.assertEqual(self.code(request=("reached", 403)), 1)
        for status in (403, 199, 400, 500, None, True):
            self.assertEqual(self.code(listed_status=status), 1, status)
        self.assertEqual(self.code(request=None), 1)  # no request was seen
        self.assertEqual(self.code(navigation=None), 1)

    def test_the_lines(self):
        lines, code = egress.verdict(
            2, 200, 14, REFUSED_403, REFUSED_FAILED, ["cdn.example.net", "a.example.org", "cdn.example.net"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            [
                "Kernel confirmed: 2 hosts allowed, CAPTCHA solver off, no proxy, stealth off",
                "Listed page: HTTP 200",
                "Responses from listed hosts: 14",
                "Request from the page to the unlisted host: refused (403 network_policy_denied)",
                "Navigation to the unlisted host: refused (request failed)",
                "Other hosts the listed page asked for: 2 (a.example.org, cdn.example.net)",
            ],
        )
        lines, code = egress.verdict(2, 403, 0, ("reached", 200), ("reached", 301), [])
        self.assertEqual(code, 1)
        self.assertEqual(lines[1], "Listed page: HTTP 403")
        self.assertEqual(lines[3], "Request from the page to the unlisted host: REACHED (HTTP 200)")
        self.assertEqual(lines[4], "Navigation to the unlisted host: REACHED (HTTP 301)")
        self.assertEqual(lines[5], "Other hosts the listed page asked for: 0 ()")

    def test_a_host_name_of_another_form_is_counted_and_not_printed(self):
        long_name = "a" * 77 + ".com"
        self.assertEqual(len(long_name), 81)
        odd = ["Upper.example.com", "a space.example.com", long_name, "a_b.example.com", ""]
        lines, _ = egress.verdict(2, 200, 1, REFUSED_403, REFUSED_403, [*odd, "ok.example.com"])
        self.assertEqual(lines[5], "Other hosts the listed page asked for: 6 (ok.example.com)")
        self.assertEqual(
            egress.verdict(2, 200, 1, REFUSED_403, REFUSED_403, ["a" * 76 + ".com"])[0][5],
            f"Other hosts the listed page asked for: 1 ({'a' * 76}.com)",
        )

    def test_at_most_ten_host_names_are_printed(self):
        hosts = [f"h{number:02}.example.com" for number in range(12)]
        line = egress.verdict(2, 200, 1, REFUSED_403, REFUSED_403, hosts)[0][5]
        self.assertTrue(line.startswith("Other hosts the listed page asked for: 12 (h00.example.com, "))
        self.assertEqual(line.count(".example.com"), 10)


class JudgedTest(unittest.TestCase):
    def test_what_counts_as_refused_and_as_reached(self):
        self.assertEqual(egress.judged(None), REFUSED_FAILED)
        self.assertEqual(egress.judged(403, "network_policy_denied"), REFUSED_403)
        self.assertEqual(egress.judged(403, None), ("reached", 403))
        self.assertEqual(egress.judged(403, "another_error"), ("reached", 403))
        self.assertEqual(egress.judged(200, "network_policy_denied"), ("reached", 200))
        self.assertEqual(egress.judged(200), ("reached", 200))

    def test_one_reached_request_among_several_is_reached(self):
        self.assertIsNone(egress.worst([]))
        self.assertEqual(egress.worst([REFUSED_403, REFUSED_FAILED]), REFUSED_403)
        self.assertEqual(egress.worst([REFUSED_403, ("reached", 200)]), ("reached", 200))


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
