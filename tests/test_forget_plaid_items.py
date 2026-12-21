"""Step AY: the script that asks the backend to have Plaid remove the banks that are gone.
No network."""

import importlib.util
import json
import unittest
from pathlib import Path

import httpx

from persona.config import Config

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
TOKEN = "made-up-ingest-token"
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", TOKEN)

spec = importlib.util.spec_from_file_location("forget_plaid_items", SCRIPTS / "forget_plaid_items.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


class ForgetPlaidItemsTest(unittest.TestCase):
    def run_script(self, reply):
        printed, calls = [], []

        def post(url, token, body):
            calls.append((url, token, body))
            if isinstance(reply, Exception):
                raise reply
            return reply

        code = script.main(post=post, out=printed.append, config=CONFIG)
        return code, printed, calls

    def test_it_asks_the_plaid_function_once_names_no_bank_and_prints_counts(self):
        code, printed, calls = self.run_script((200, json.dumps({"queued": 3, "removed": 2, "gone": 1, "failed": 0})))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("https://backend.example/functions/v1/plaid", TOKEN, {"op": "forget"})])
        self.assertEqual(printed, ["Plaid Items queued: 3", "  removed: 2", "  already gone: 1", "  failed: 0"])
        code, printed, _ = self.run_script((200, json.dumps({"queued": 0, "removed": 0, "gone": 0, "failed": 0})))
        self.assertEqual((code, printed[0]), (0, "Plaid Items queued: 0"))

    def test_an_item_that_was_not_removed_is_a_failure_and_a_full_batch_asks_for_another_run(self):
        code, printed, _ = self.run_script((200, json.dumps({"queued": 2, "removed": 1, "gone": 0, "failed": 1})))
        self.assertEqual((code, printed[-1]), (1, "An Item that was not removed stays queued. Run this again."))
        code, printed, _ = self.run_script((200, json.dumps({"queued": 50, "removed": 50, "gone": 0, "failed": 0})))
        self.assertEqual((code, printed[-1]), (0, "One call takes 50 at most: run this again for the rest."))

    def test_a_reply_that_is_no_count_is_said_in_fixed_words(self):
        for reply, said in (
            ((502, '{"error": "something with a secret in it"}'), "The plaid endpoint replied 502: the queue was not worked."),
            ((401, '{"error": "invalid token"}'), "The plaid endpoint replied 401: the queue was not worked."),
            ((200, "not json"), "The plaid endpoint replied 200: the queue was not worked."),
            ((200, '{"queued": true, "removed": 1, "gone": 0, "failed": 0}'), "The plaid endpoint replied 200: the queue was not worked."),
            ((200, '{"queued": 1, "removed": -1, "gone": 0, "failed": 0}'), "The plaid endpoint replied 200: the queue was not worked."),
            ((200, '{"queued": 1, "removed": 1, "gone": 0}'), "The plaid endpoint replied 200: the queue was not worked."),
            ((200, "[" * 100_000), "The plaid endpoint replied 200: the queue was not worked."),
            (httpx.ConnectError("boom"), "The plaid endpoint was not reached (ConnectError)."),
            (httpx.InvalidURL("Invalid port"), "The plaid endpoint was not reached (InvalidURL)."),
        ):
            code, printed, _ = self.run_script(reply)
            self.assertEqual((code, printed), (1, [said]))


if __name__ == "__main__":
    unittest.main()
