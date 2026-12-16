"""Step AA: asking the backend to read a Google calendar, with fakes. No network."""

import contextlib
import importlib.util
import io
import json
import unittest
from pathlib import Path

import httpx

from persona.config import Config
from persona import google_read
from persona.google_read import CalendarRead, GoogleReadError, google_url, read_calendar

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
USER = "11111111-1111-1111-1111-111111111111"
TOKEN = "made-up-ingest-token"
URL = "https://backend.example/functions/v1/google"
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", TOKEN)
DONE = {"events": 412, "from": "2025-12-15T20:00:00.000Z", "to": "2027-02-13T20:00:00.000Z", "cut_short": False}
# Nothing of an event, and nothing Google or the function said, may be passed on.
MARKER = "SECRET-EVENT-TITLE ya29.made-up-access-token"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script("read_google_calendar")


class ReadCalendarTest(unittest.TestCase):
    def setUp(self):
        self.calls: list[tuple] = []
        self.reply: tuple[int, str] | Exception = (200, json.dumps(DONE))

    def post(self, url, token, body):
        self.calls.append((url, token, body))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def read(self) -> CalendarRead:
        return read_calendar(URL, TOKEN, USER, post=self.post)

    def test_the_google_endpoint_sits_beside_ingest(self):
        for ingest in (CONFIG.ingest_url, CONFIG.ingest_url + "/", "  " + CONFIG.ingest_url + "?x=1#y "):
            self.assertEqual(google_url(ingest), URL)

    def test_a_read_is_asked_for_once_and_answers_with_counts(self):
        self.assertEqual(self.read(), CalendarRead(412, DONE["from"], DONE["to"], False))
        self.assertEqual(self.calls, [(URL, TOKEN, {"op": "read_calendar", "user_id": USER})])
        self.reply = (200, json.dumps({**DONE, "events": 0, "cut_short": True, "title": MARKER}))
        self.assertEqual(self.read(), CalendarRead(0, DONE["from"], DONE["to"], True))

    def test_a_refusal_is_told_in_fixed_words_and_never_tried_again(self):
        for status, body, said in (
            (409, {"error": "not_connected"}, "Google is not connected for this user."),
            (409, {"error": "needs_sign_in"}, "Google no longer accepts Persona's access. The user has to connect again."),
            (409, {"error": "calendar_not_granted"}, "The user did not let Persona read the calendar."),
            (502, {"error": "Google did not give the calendar"}, "the calendar was not read"),
            (502, {"error": f"something else {MARKER}"}, "the calendar was not read"),
            (401, {"error": "invalid token"}, "the calendar was not read"),
            (500, MARKER, "the calendar was not read"),
            (409, {"error": ["not_connected"]}, "the calendar was not read"),
        ):
            with self.subTest(status=status, body=body):
                self.setUp()
                self.reply = (status, body if isinstance(body, str) else json.dumps(body))
                with self.assertRaises(GoogleReadError) as caught:
                    self.read()
                self.assertEqual((caught.exception.status, caught.exception.reason), (status, said))
                self.assertNotIn("SECRET", str(caught.exception))
                self.assertNotIn(TOKEN, str(caught.exception))
                self.assertEqual(len(self.calls), 1)  # a failed read is not sent again

    def test_a_connection_that_fails_is_told_without_its_details(self):
        for error in (httpx.ConnectError(f"could not reach {URL} with {TOKEN}"), httpx.ConnectTimeout("x"), httpx.InvalidURL("x")):
            self.setUp()
            self.reply = error
            with self.assertRaises(GoogleReadError) as caught:
                self.read()
            said = (caught.exception.status, caught.exception.reason, caught.exception.unknown)
            self.assertEqual(said, (0, f"the connection failed ({type(error).__name__})", False))
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertEqual(len(self.calls), 1)

    def test_a_request_that_went_out_and_got_no_answer_may_have_been_kept(self):
        """The function goes on after the caller gave up: the read is not known to have failed."""
        for error in (httpx.ReadTimeout(f"slow {TOKEN}"), httpx.ReadError("cut"), httpx.RemoteProtocolError("closed"), httpx.WriteTimeout("x")):
            self.setUp()
            self.reply = error
            with self.assertRaises(GoogleReadError) as caught:
                self.read()
            said = (caught.exception.status, caught.exception.reason, caught.exception.unknown)
            self.assertEqual(said, (0, f"no answer came ({type(error).__name__})", True))
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertEqual(len(self.calls), 1)  # and it is not asked again

    def test_a_failure_of_the_backend_that_is_not_the_functions_own_word_may_have_come_after_the_read_was_kept(self):
        for status, body, unknown in (
            (502, {"error": "Google did not give the calendar"}, False),
            (502, {"error": "the calendar was not kept"}, False),
            (502, {"error": "Bad Gateway"}, True),  # not the function speaking
            (502, "<html>Bad Gateway</html>", True),
            (500, {"error": "the google function failed"}, True),
            (504, {"error": "Gateway Timeout"}, True),
            (546, "", True),  # the platform ended the function
            (503, {"error": "Google is not set up for this function"}, True),
            (409, {"error": "not_connected"}, False),
            (400, {"error": "user_id must be a UUID"}, False),
            (401, {"error": "invalid token"}, False),
        ):
            with self.subTest(status=status, body=body):
                self.setUp()
                self.reply = (status, body if isinstance(body, str) else json.dumps(body))
                with self.assertRaises(GoogleReadError) as caught:
                    self.read()
                self.assertEqual(caught.exception.unknown, unknown)
                self.assertEqual(len(self.calls), 1)

    def test_a_read_is_waited_for_longer_than_the_platform_lets_it_run(self):
        self.assertGreater(google_read.READ_TIMEOUT_SECONDS, 150)
        seen = {}

        class Client:
            def __init__(self, **options):
                seen.update(options)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, json, headers):
                seen.update(url=url, json=json, headers=headers)
                return httpx.Response(200, text="{}")

        real, google_read.httpx.Client = google_read.httpx.Client, Client
        try:
            self.assertEqual(google_read.http_post(URL, TOKEN, {"op": "read_calendar"}), (200, "{}"))
        finally:
            google_read.httpx.Client = real
        self.assertEqual((seen["timeout"], seen["trust_env"]), (google_read.READ_TIMEOUT_SECONDS, False))
        self.assertEqual(seen["headers"]["x-ingest-token"], TOKEN)

    def test_a_reply_that_is_no_count_of_a_read_is_not_taken_for_one(self):
        for body in (
            "not json", [], {}, {**DONE, "events": "412"}, {**DONE, "events": -1}, {**DONE, "events": True},
            {**DONE, "events": 1.5}, {**DONE, "from": None}, {**DONE, "to": 7}, {**DONE, "cut_short": "no"},
            {k: v for k, v in DONE.items() if k != "cut_short"},
        ):  # fmt: skip
            with self.subTest(body=body):
                self.reply = (200, body if isinstance(body, str) else json.dumps(body))
                with self.assertRaises(GoogleReadError) as caught:
                    self.read()
                self.assertEqual((caught.exception.status, caught.exception.reason), (200, "the reply holds no count of a read"))


class ScriptTest(unittest.TestCase):
    def run_script(self, argv, result) -> tuple[int, list[str], list[tuple]]:
        printed: list[str] = []
        calls: list[tuple] = []

        def read(url, token, user_id):
            calls.append((url, token, user_id))
            if isinstance(result, Exception):
                raise result
            return result

        code = script.main(argv, read=read, out=printed.append, config=CONFIG)
        return code, printed, calls

    def test_it_prints_how_many_events_were_kept_and_the_days_covered(self):
        code, printed, calls = self.run_script(["--user", USER.upper()], CalendarRead(412, DONE["from"], DONE["to"], False))
        self.assertEqual(code, 0)
        self.assertEqual(printed, ["Calendar read: 412 events kept, 2025-12-15 to 2027-02-13"])
        self.assertEqual(calls, [(URL, TOKEN, USER)])  # the id as a UUID is written, and the endpoint beside ingest

    def test_it_says_when_the_calendar_was_cut_short_and_prints_no_moment_it_cannot_read(self):
        code, printed, _ = self.run_script(["--user", USER], CalendarRead(10000, f"x{MARKER}", "", True))
        self.assertEqual(code, 0)
        self.assertEqual(
            printed,
            ["Calendar read: 10000 events kept, unknown to unknown",
             "The calendar holds more than one read takes: the latest events are missing."],
        )  # fmt: skip

    def test_a_read_that_was_refused_ends_with_1_and_says_why(self):
        code, printed, _ = self.run_script(["--user", USER], GoogleReadError(409, "Google is not connected for this user."))
        self.assertEqual(code, 1)
        self.assertEqual(printed, ["The google endpoint replied 409: Google is not connected for this user.", "Nothing was changed."])
        self.assertNotIn(TOKEN, "\n".join(printed))

    def test_a_read_with_no_answer_is_not_called_unchanged(self):
        code, printed, calls = self.run_script(["--user", USER], GoogleReadError(0, "no answer came (ReadTimeout)", unknown=True))
        self.assertEqual(code, 1)
        self.assertEqual(printed, ["The google endpoint replied 0: no answer came (ReadTimeout)", "It is not known whether the read was kept."])
        self.assertEqual(len(calls), 1)

    def test_a_user_that_is_no_uuid_is_refused_before_anything_is_sent(self):
        for argv in (["--user", "me"], ["--user", ""], []):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                self.run_script(argv, CalendarRead(1, DONE["from"], DONE["to"], False))
            self.assertEqual(stopped.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
