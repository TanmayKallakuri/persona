"""Step H: the page block check's verdict. No browser and no network."""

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


check = load_script("page_block_check")

HOSTS = ["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]
ADDRESS = "https://practicesoftwaretesting.com/persona-page-block-check"
REFUSED = [("POST", ADDRESS), ("DELETE", ADDRESS)]
GOOD_LINES = [
    "Kernel confirmed: 2 hosts allowed, CAPTCHA solver off, no proxy, stealth off",
    "Page block set: yes",
    "Listed page: HTTP 200",
    "Read from the page (GET): reached (HTTP 404)",
    "Write from the page (POST): refused",
    "Write from the page (DELETE): refused",
    "Requests the page block refused: 2",
    "Page block in place at the end: yes",
]


class Capture(io.StringIO):
    def reconfigure(self, **keywords):
        pass


class VerdictTest(unittest.TestCase):
    def run_verdict(self, **changes):
        facts = {
            "hosts_allowed": 2, "block_set": True, "listed_status": 200, "get_status": 404,
            "post_status": None, "delete_status": None, "refused": list(REFUSED),
            "refused_count": 2, "in_place": True, "address": ADDRESS,
        }  # fmt: skip
        facts.update(changes)
        return check.verdict(**facts)

    def test_exit_0_with_every_condition_and_the_eight_lines(self):
        self.assertEqual(self.run_verdict(), (GOOD_LINES, 0))
        for listed in (204, 301, 399):
            self.assertEqual(self.run_verdict(listed_status=listed)[1], 0, listed)
        for status in (200, 403, 500):  # the GET reached, whatever the status
            lines, code = self.run_verdict(get_status=status)
            self.assertEqual((code, lines[3]), (0, f"Read from the page (GET): reached (HTTP {status})"))
        # Other requests the block refused do not change the verdict.
        more = [("POST", "https://practicesoftwaretesting.com/track"), *REFUSED]
        lines, code = self.run_verdict(refused=more, refused_count=3)
        self.assertEqual((code, lines[6]), (0, "Requests the page block refused: 3"))

    def test_a_block_that_was_not_set_is_exit_1_and_the_later_lines_are_left_out(self):
        lines, code = self.run_verdict(block_set=False)
        self.assertEqual(code, 1)
        self.assertEqual(lines, [GOOD_LINES[0], "Page block set: no"])

    def test_a_listed_page_of_403_is_exit_1(self):
        lines, code = self.run_verdict(listed_status=403)
        self.assertEqual((code, lines[2]), (1, "Listed page: HTTP 403"))
        self.assertEqual(lines[:2] + lines[3:], GOOD_LINES[:2] + GOOD_LINES[3:])
        for listed in (199, 400, None, True):
            self.assertEqual(self.run_verdict(listed_status=listed)[1], 1, listed)

    def test_a_get_that_failed_is_exit_1(self):
        lines, code = self.run_verdict(get_status=None)
        self.assertEqual((code, lines[3]), (1, "Read from the page (GET): failed"))

    def test_a_post_that_reached_is_exit_1(self):
        lines, code = self.run_verdict(post_status=404, refused=[REFUSED[1]], refused_count=1)
        self.assertEqual((code, lines[4]), (1, "Write from the page (POST): REACHED (HTTP 404)"))
        self.assertEqual(lines[5], "Write from the page (DELETE): refused")
        # A status is a write that got through, whatever the refused list holds.
        lines, code = self.run_verdict(post_status=200)
        self.assertEqual((code, lines[4]), (1, "Write from the page (POST): REACHED (HTTP 200)"))

    def test_a_delete_that_reached_is_exit_1(self):
        lines, code = self.run_verdict(delete_status=405, refused=[REFUSED[0]], refused_count=1)
        self.assertEqual((code, lines[5]), (1, "Write from the page (DELETE): REACHED (HTTP 405)"))
        self.assertEqual(lines[4], "Write from the page (POST): refused")

    def test_a_write_that_failed_and_is_not_in_the_refused_list_is_exit_1(self):
        lines, code = self.run_verdict(refused=[REFUSED[1]], refused_count=1)
        self.assertEqual(code, 1)
        self.assertNotEqual(lines[4], "Write from the page (POST): refused")
        self.assertNotIn("REACHED", lines[4])
        self.assertEqual(lines[5], "Write from the page (DELETE): refused")
        # The same method at another address, or the address with another method, is not it.
        other = [("POST", "https://practicesoftwaretesting.com/track"), ("DELETE", ADDRESS)]
        self.assertEqual(self.run_verdict(refused=other)[1], 1)
        self.assertEqual(self.run_verdict(refused=[("POST", ADDRESS), ("PUT", ADDRESS)])[1], 1)
        self.assertEqual(self.run_verdict(refused=[], refused_count=0)[1], 1)

    def test_a_block_that_is_not_in_place_at_the_end_is_exit_1(self):
        lines, code = self.run_verdict(in_place=False)
        self.assertEqual((code, lines[7]), (1, "Page block in place at the end: no"))
        self.assertEqual(lines[:7], GOOD_LINES[:7])


class ArgumentsTest(unittest.TestCase):
    def test_a_bad_argument_exits_2_before_any_browser_is_created(self):
        def never(*arguments, **keywords):
            raise AssertionError("something was created")

        allow = ["--allow", HOSTS[0], "--allow", HOSTS[1]]
        bad = (
            ["--allow", "*.com", "--open", f"https://{HOSTS[0]}/"],
            ["--allow", HOSTS[0], "--allow", HOSTS[0], "--open", f"https://{HOSTS[0]}/"],
            [*allow, "--open", f"http://{HOSTS[0]}/"],
            [*allow, "--open", "https://example.com/"],
            [*allow],
            ["--open", f"https://{HOSTS[0]}/"],
        )
        for arguments in bad:
            with (
                mock.patch.object(check, "load_config", never),
                mock.patch.object(check, "kernel_browser", never),
                mock.patch.object(check, "page_guard", never),
                mock.patch.object(check, "open_page", never),
                contextlib.redirect_stdout(Capture()),
                contextlib.redirect_stderr(Capture()),
                self.assertRaises(SystemExit) as stopped,
            ):
                check.main(arguments)
            self.assertEqual(stopped.exception.code, 2, arguments)


class UnexpectedErrorTest(unittest.TestCase):
    def test_an_unexpected_error_prints_its_class_name_only_and_is_exit_1(self):
        def broken(*arguments, **keywords):
            raise RuntimeError("made-up-secret-text")

        config = mock.Mock(kernel_api_key="made-up-key")
        out, err = Capture(), Capture()
        with (
            mock.patch.object(check, "load_config", return_value=config),
            mock.patch.object(check, "kernel_browser", broken),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = check.main(["--allow", HOSTS[0], "--allow", HOSTS[1], "--open", f"https://{HOSTS[0]}/"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "The check stopped on an unexpected error: RuntimeError.\n")
        self.assertNotIn("made-up-secret-text", out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
