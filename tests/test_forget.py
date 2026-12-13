"""Step N: deleting kept sessions at Kernel after their owner deleted everything. No
network: a fake backend and a fake Kernel."""

import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from kernel import APIStatusError, NotFoundError

from persona import forget as forget_module
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError
from persona.forget import forget_kept_sessions

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("forget_script", ROOT / "scripts" / "forget_kept_sessions.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

TOKEN = "FAKE-INGEST-TOKEN-321"
KEY = "FAKE-KERNEL-KEY-77aa"
CONFIG = Config(
    tinfoil_api_key="dummy", kernel_api_key=KEY,
    ingest_url="https://backend.invalid/functions/v1/ingest", ingest_token=TOKEN,
)  # fmt: skip
FIRST = "persona-" + "1a" * 16
SECOND = "persona-" + "2b" * 16
THIRD = "persona-" + "3c" * 16


def kernel_error(status: int, cls=APIStatusError):
    request = httpx.Request("DELETE", "https://api.invalid/x")
    body = {"message": f"made-up body with {KEY}"}
    return cls(f"Error code: {status}", response=httpx.Response(status, request=request), body=body)


class ForgetCase(unittest.TestCase):
    def setUp(self):
        self.pending: object = [{"id": 1, "profile_name": FIRST}, {"id": 2, "profile_name": SECOND}]
        self.pending_status = 200
        self.done_status = 200
        self.calls: list[dict] = []  # every body the backend got
        self.kernel_keys: list[str] = []
        self.deleted: list[str] = []  # each name Kernel was asked to delete
        self.kernel_answers: dict[str, BaseException] = {}
        self.printed: list[str] = []
        self.store = DreamStore(
            "https://backend.invalid/functions/v1/dream", TOKEN, post=self.post,
            sleep=lambda seconds: None,
        )  # fmt: skip

    def post(self, url, token, body):
        self.assertEqual(token, TOKEN)
        self.calls.append(body)
        if body["op"] == "kept_sessions_pending":
            if self.pending_status != 200:
                return self.pending_status, json.dumps({"error": f"made-up refusal with {TOKEN}"})
            return 200, json.dumps({"pending": self.pending})
        self.assertEqual(body["op"], "kept_session_done")
        if self.done_status != 200:
            return self.done_status, json.dumps({"error": "made-up refusal"})
        return 200, json.dumps({"done": True})

    def make_kernel(self, api_key):
        self.kernel_keys.append(api_key)

        def delete(name):
            self.deleted.append(name)
            if name in self.kernel_answers:
                raise self.kernel_answers[name]

        return SimpleNamespace(profiles=SimpleNamespace(delete=delete))

    def forget(self) -> int:
        code = forget_kept_sessions(CONFIG, self.store, make_kernel=self.make_kernel, out=self.printed.append)
        text = "\n".join(self.printed)
        for hidden in (KEY, TOKEN, FIRST, SECOND, THIRD):
            self.assertNotIn(hidden, text)  # counts only
        return code

    def marked(self) -> list[int]:
        return [body["id"] for body in self.calls if body["op"] == "kept_session_done"]


class ForgetTest(ForgetCase):
    def test_each_queued_session_is_deleted_at_kernel_and_marked_done(self):
        self.assertEqual(self.forget(), 0)
        self.assertEqual((self.kernel_keys, self.deleted, self.marked()), ([KEY], [FIRST, SECOND], [1, 2]))
        self.assertEqual(
            self.printed,
            ["Kept sessions queued: 2", "  deleted: 2", "  already gone: 0", "  failed: 0",
             "  not marked: 0", "  refused: 0"],
        )  # fmt: skip

    def test_a_session_kernel_no_longer_holds_counts_as_deleted(self):
        self.kernel_answers[FIRST] = kernel_error(404, NotFoundError)
        self.assertEqual(self.forget(), 0)
        self.assertEqual(self.marked(), [1, 2])
        self.assertIn("  already gone: 1", self.printed)
        self.assertIn("  deleted: 1", self.printed)

    def test_a_session_kernel_fails_to_delete_stays_queued_and_the_rest_go_on(self):
        self.kernel_answers[FIRST] = kernel_error(503)
        self.assertEqual(self.forget(), 1)
        self.assertEqual((self.deleted, self.marked()), ([FIRST, SECOND], [2]))
        self.assertIn("  failed: 1", self.printed)

    def test_an_entry_that_is_no_profile_name_never_reaches_kernel(self):
        self.pending = [
            {"id": 1, "profile_name": "my-profile"}, {"id": 2, "profile_name": FIRST.upper()},
            {"id": 3, "profile_name": None}, {"id": True, "profile_name": FIRST},
            {"id": "5", "profile_name": FIRST}, "not an object", {"id": 7, "profile_name": THIRD},
        ]  # fmt: skip
        self.assertEqual(self.forget(), 1)
        self.assertEqual((self.deleted, self.marked()), ([THIRD], [7]))
        self.assertIn("  refused: 6", self.printed)

    def test_an_empty_queue_makes_no_kernel_client(self):
        self.pending = []
        self.assertEqual(self.forget(), 0)
        self.assertEqual((self.kernel_keys, self.deleted), ([], []))
        self.assertEqual(self.printed[0], "Kept sessions queued: 0")

    def test_a_session_that_cannot_be_marked_is_said_and_ends_with_1(self):
        self.done_status = 400
        self.assertEqual(self.forget(), 1)
        self.assertEqual(self.deleted, [FIRST, SECOND])  # both are gone at Kernel
        self.assertIn("  not marked: 2", self.printed)
        self.assertIn("  deleted: 0", self.printed)

    def test_a_backend_that_refuses_the_queue_deletes_nothing(self):
        self.pending_status = 401
        self.assertEqual(self.forget(), 1)
        self.assertEqual((self.kernel_keys, self.deleted), ([], []))
        self.assertIn("The dream endpoint replied 401", self.printed[0])

    def test_a_reply_that_is_no_list_is_an_error(self):
        for pending in ({"id": 1}, "x", None, 5):
            self.setUp()
            self.pending = pending
            with self.assertRaises(DreamStoreError):
                self.store.kept_sessions_pending()
            self.assertEqual(self.forget(), 1)
            self.assertEqual(self.deleted, [])

    def test_marking_is_tried_three_times(self):
        answers = [(503, "{}"), (0, ""), (200, json.dumps({"done": True}))]
        store = DreamStore(
            "https://backend.invalid/functions/v1/dream", TOKEN,
            post=lambda url, token, body: answers.pop(0), sleep=lambda seconds: None,
        )  # fmt: skip
        self.assertIs(store.kept_session_done(4), True)
        self.assertEqual(answers, [])

    def test_only_this_module_deletes_a_profile_and_nothing_downloads_one(self):
        for path in (ROOT / "persona").rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("profiles.download", source, path.name)
            if path.name != "forget.py":
                self.assertNotIn("profiles.delete", source, path.name)
        self.assertEqual(Path(forget_module.__file__).read_text(encoding="utf-8").count("profiles.delete("), 1)


class ScriptTest(ForgetCase):
    def test_the_script_runs_the_queue_once(self):
        class Capture(list):
            def reconfigure(self, **kwargs):
                pass

        with (
            mock.patch.object(script, "load_config", lambda: CONFIG),
            mock.patch.object(script, "DreamStore", lambda url, token: self.store),
            mock.patch.object(
                script, "forget_kept_sessions",
                lambda config, store: forget_kept_sessions(
                    config, store, make_kernel=self.make_kernel, out=self.printed.append
                ),
            ),
            mock.patch.object(script.sys, "stdout", Capture()),
            mock.patch.object(script.sys, "stderr", Capture()),
        ):  # fmt: skip
            self.assertEqual(script.main(), 0)
        self.assertEqual(self.deleted, [FIRST, SECOND])


if __name__ == "__main__":
    unittest.main()
