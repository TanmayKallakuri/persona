"""Step AE: the script that asks the backend to read a user's banks. No network."""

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

spec = importlib.util.spec_from_file_location("sync_plaid", SCRIPTS / "sync_plaid.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


class SyncPlaidTest(unittest.TestCase):
    def run_script(self, reply, argv=("--user", USER)):
        printed, calls = [], []

        def post(url, token, body):
            calls.append((url, token, body))
            if isinstance(reply, Exception):
                raise reply
            return reply

        code = script.main(list(argv), post=post, out=printed.append, config=CONFIG)
        return code, printed, calls

    def test_it_asks_the_plaid_function_once_and_prints_counts(self):
        reply = (200, json.dumps({"banks": 1, "seen": 420, "kept": 310, "new": 300, "cut_short": False}))
        code, printed, calls = self.run_script(reply, ("--user", USER.upper()))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("https://backend.example/functions/v1/plaid", TOKEN, {"op": "sync", "user_id": USER})])
        self.assertEqual(printed, ["Plaid read: 1 banks, 420 transactions seen, 310 of them purchases, 300 new."])
        _, printed, _ = self.run_script((200, json.dumps({"banks": 1, "seen": 9, "kept": 4, "new": 1, "changed": 2, "removed": 3})))
        self.assertEqual(printed[-1], "2 purchases kept before were changed and 3 removed.")
        for counts in ({"changed": 0, "removed": 0}, {"changed": True, "removed": 1}, {"changed": 1}):
            _, printed, _ = self.run_script((200, json.dumps({"banks": 1, "seen": 9, "kept": 4, "new": 1, **counts})))
            self.assertEqual(len(printed), 1)
        _, printed, _ = self.run_script((200, json.dumps({"banks": 1, "seen": 5000, "kept": 9, "new": 9, "cut_short": True})))
        self.assertEqual(printed[-1], "A bank holds more than one read takes: run it again for the rest.")
        _, printed, _ = self.run_script((200, json.dumps({"banks": 1, "failed": 2, "seen": 3, "kept": 2, "new": 2})))
        self.assertEqual(printed[-1], "2 banks could not be read. Nothing was changed for them.")

    def test_a_read_that_did_not_happen_is_said_in_fixed_words(self):
        for reply, said in (
            ((409, '{"error": "not_connected"}'), "The plaid endpoint replied 409: No bank is connected for this user."),
            ((502, '{"error": "something with a secret in it"}'), "The plaid endpoint replied 502: the banks were not read"),
            ((200, "not json"), "The plaid endpoint replied 200: the banks were not read"),
            ((200, '{"banks": true, "seen": 1, "kept": 1, "new": 1}'), "The plaid endpoint replied 200: the banks were not read"),
            ((200, '{"banks": -1, "seen": 1, "kept": 1, "new": 1}'), "The plaid endpoint replied 200: the banks were not read"),
            (httpx.ConnectError("boom"), "The plaid endpoint was not reached (ConnectError)."),
            (httpx.InvalidURL("Invalid port"), "The plaid endpoint was not reached (InvalidURL)."),
            ((200, "[" * 100_000), "The plaid endpoint replied 200: the banks were not read"),
        ):
            code, printed, _ = self.run_script(reply)
            self.assertEqual((code, printed), (1, [said]))

    def test_a_user_that_is_no_uuid_is_refused(self):
        for argv in (("--user", "me"), ()):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                self.run_script((200, "{}"), argv)
            self.assertEqual(stopped.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
