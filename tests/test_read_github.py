"""Step GH: the script that asks the backend to read a user's GitHub account. No network."""

import contextlib
import importlib.util
import io
import json
import unittest
from pathlib import Path

import httpx

from persona.config import Config

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
USER = "11111111-1111-1111-1111-111111111111"
TOKEN = "made-up-ingest-token"
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", TOKEN)

spec = importlib.util.spec_from_file_location("read_github", SCRIPTS / "read_github.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


class ReadGithubTest(unittest.TestCase):
    def run_script(self, reply, argv=("--user", USER)):
        printed, calls = [], []

        def post(url, token, body):
            calls.append((url, token, body))
            if isinstance(reply, Exception):
                raise reply
            return reply

        code = script.main(list(argv), post=post, out=printed.append, config=CONFIG)
        return code, printed, calls

    def test_it_asks_the_github_function_once_and_prints_counts(self):
        code, printed, calls = self.run_script(
            (200, json.dumps({"starred": 40, "made": 6, "new": 3})), ("--user", USER.upper())
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("https://backend.example/functions/v1/github", TOKEN, {"op": "read", "user_id": USER})])
        self.assertEqual(printed, ["GitHub read: 40 starred projects and 6 of their own, 3 new."])

    def test_a_read_that_did_not_happen_is_said_in_fixed_words(self):
        for reply, said in (
            ((409, '{"error": "not_connected"}'), "The github endpoint replied 409: No GitHub account is connected for this user."),
            ((409, '{"error": "needs_sign_in"}'), "The github endpoint replied 409: GitHub no longer takes the connection. The user has to connect GitHub again in the app."),
            ((502, '{"error": "something with a secret in it"}'), "The github endpoint replied 502: the account was not read"),
            ((502, '{"error": ["not_connected"]}'), "The github endpoint replied 502: the account was not read"),
            ((200, "not json"), "The github endpoint replied 200: the account was not read"),
            ((200, '{"starred": true, "made": 1, "new": 1}'), "The github endpoint replied 200: the account was not read"),
            ((200, '{"starred": 1, "made": -1, "new": 1}'), "The github endpoint replied 200: the account was not read"),
            (httpx.ConnectError("boom"), "The github endpoint was not reached (ConnectError)."),
            ((200, "[" * 100_000), "The github endpoint replied 200: the account was not read"),
        ):  # fmt: skip
            code, printed, _ = self.run_script(reply)
            self.assertEqual((code, printed), (1, [said]))

    def test_a_user_that_is_no_uuid_is_refused(self):
        for argv in (("--user", "me"), ()):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                self.run_script((200, "{}"), argv)
            self.assertEqual(stopped.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
