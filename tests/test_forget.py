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
        self.queue: list[dict] = [{"id": 1, "profile_name": FIRST}, {"id": 2, "profile_name": SECOND}]
        self.raw_pending: object = None  # a reply sent as it is, whatever was asked
        self.held: set[int] = set()  # ids in their first hour: the database does not mark them
        self.done: set[int] = set()
        self.pending_status = 200
        self.fails_from_read = 0  # the queue read that starts failing, counted from 1
        self.done_status = 200
        self.calls: list[dict] = []  # every body the backend got
        self.kernel_keys: list[str] = []
        self.deleted: list[str] = []  # each name Kernel was asked to delete
        self.kernel_answers: dict[str, BaseException] = {}
        self.cloud: list[str] = []  # each name Browser Use was asked to delete
        self.cloud_fails: set[str] = set()
        self.printed: list[str] = []
        self.store = DreamStore(
            "https://backend.invalid/functions/v1/dream", TOKEN, post=self.post,
            sleep=lambda seconds: None,
        )  # fmt: skip

    def reads(self) -> list[dict]:
        return [body for body in self.calls if body["op"] == "kept_sessions_pending"]

    def post(self, url, token, body):
        self.assertEqual(token, TOKEN)
        self.calls.append(body)
        if body["op"] == "kept_sessions_pending":
            failing = self.fails_from_read and len(self.reads()) >= self.fails_from_read
            if self.pending_status != 200 or failing:
                return self.pending_status if not failing else 503, json.dumps(
                    {"error": f"made-up refusal with {TOKEN}"}
                )
            if self.raw_pending is not None:
                return 200, json.dumps({"pending": self.raw_pending})
            # What the database does: not done, above the asked id, oldest first, 100 at most.
            left = [e for e in self.queue if e["id"] not in self.done and e["id"] > body["after"]]
            return 200, json.dumps({"pending": left[:100]})
        self.assertEqual(body["op"], "kept_session_done")
        if self.done_status != 200:
            return self.done_status, json.dumps({"error": "made-up refusal"})
        if body["id"] in self.held or body["id"] in self.done:
            return 200, json.dumps({"done": False})
        self.done.add(body["id"])
        return 200, json.dumps({"done": True})

    def make_kernel(self, api_key):
        self.kernel_keys.append(api_key)

        def delete(name):
            self.deleted.append(name)
            if name in self.kernel_answers:
                raise self.kernel_answers[name]

        return SimpleNamespace(profiles=SimpleNamespace(delete=delete))

    def at_browser_use(self, name):
        self.cloud.append(name)
        return name not in self.cloud_fails

    def forget(self) -> int:
        code = forget_kept_sessions(CONFIG, self.store, self.at_browser_use, make_kernel=self.make_kernel, out=self.printed.append)
        text = "\n".join(self.printed)
        for hidden in (KEY, TOKEN, FIRST, SECOND, THIRD, "persona-"):
            self.assertNotIn(hidden, text)  # counts only
        return code

    def marked(self) -> list[int]:
        return [body["id"] for body in self.calls if body["op"] == "kept_session_done"]

    def count(self, name: str) -> int:
        lines = [line for line in self.printed if line.startswith(f"  {name}: ")]
        self.assertEqual(len(lines), 1, name)
        return int(lines[0].rsplit(" ", 1)[1])


class ForgetTest(ForgetCase):
    def test_each_queued_session_is_deleted_at_kernel_and_marked_done(self):
        self.assertEqual(self.forget(), 0)
        self.assertEqual((self.kernel_keys, self.deleted, self.marked()), ([KEY], [FIRST, SECOND], [1, 2]))
        self.assertEqual(
            self.printed,
            ["Kept sessions queued: 2", "  deleted: 2", "  already gone: 0", "  failed: 0",
             "  refused: 0", "  done: 2", "  waiting: 0", "  not marked: 0"],
        )  # fmt: skip
        self.assertEqual([body["after"] for body in self.reads()], [0, 2])

    def test_a_session_kernel_no_longer_holds_counts_as_gone(self):
        self.kernel_answers[FIRST] = kernel_error(404, NotFoundError)
        self.assertEqual(self.forget(), 0)
        self.assertEqual(self.marked(), [1, 2])
        self.assertEqual((self.count("already gone"), self.count("deleted"), self.count("done")), (1, 1, 2))

    def test_a_session_kernel_fails_to_delete_stays_queued_and_the_rest_go_on(self):
        for error in (kernel_error(503), kernel_error(401), RuntimeError(f"made-up error with {KEY}"),
                      httpx.ConnectError("made-up network error")):  # fmt: skip
            self.setUp()
            self.kernel_answers[FIRST] = error
            self.assertEqual(self.forget(), 1, error)
            self.assertEqual((self.deleted, self.marked()), ([FIRST, SECOND], [2]), error)  # asked once each
            self.assertEqual((self.count("failed"), self.count("done")), (1, 1), error)
            self.assertEqual(self.done, {2})

    def test_it_is_deleted_at_browser_use_too_and_stays_queued_when_that_failed(self):
        self.kernel_answers[FIRST] = kernel_error(404, NotFoundError)
        self.cloud_fails = {SECOND}
        self.assertEqual(self.forget(), 1)
        self.assertEqual((self.cloud, self.marked()), ([FIRST, SECOND], [1]))
        self.assertEqual((self.count("failed"), self.count("done")), (1, 1))

    def test_an_entry_in_its_first_hour_is_deleted_now_and_stays_queued(self):
        """A welcome that was running when its user deleted everything can still write the
        profile, so the database does not mark an entry done in its first hour."""
        self.held = {1}
        self.assertEqual(self.forget(), 0)  # waiting is not a failure
        self.assertEqual((self.deleted, self.marked()), ([FIRST, SECOND], [1, 2]))
        self.assertEqual((self.count("deleted"), self.count("waiting"), self.count("done")), (2, 1, 1))
        self.assertEqual(self.done, {2})
        again = "A waiting entry is deleted once more by a run after its first hour. Run this again then."
        self.assertEqual(self.printed[-1], again)
        # The next run asks Kernel again for the one that waited, and after the hour it is done.
        self.setUp()
        self.queue = [{"id": 1, "profile_name": FIRST}]
        self.kernel_answers[FIRST] = kernel_error(404, NotFoundError)
        self.assertEqual(self.forget(), 0)
        self.assertEqual((self.deleted, self.count("already gone"), self.count("done")), ([FIRST], 1, 1))
        self.assertNotIn(again, self.printed)

    def test_a_queue_longer_than_one_read_is_read_to_its_end(self):
        self.queue = [{"id": n, "profile_name": f"persona-{n:032x}"} for n in range(1, 251)]
        self.held = set(range(1, 121))  # more waiting entries than one read holds
        self.kernel_answers["persona-" + f"{130:032x}"] = kernel_error(503)
        self.assertEqual(self.forget(), 1)
        self.assertEqual(self.deleted, [entry["profile_name"] for entry in self.queue])  # each asked once
        self.assertEqual([body["after"] for body in self.reads()], [0, 100, 200, 250])
        self.assertEqual(self.printed[0], "Kept sessions queued: 250")
        self.assertEqual((self.count("waiting"), self.count("failed"), self.count("done")), (120, 1, 129))
        self.assertEqual(self.kernel_keys, [KEY])  # one client for the run
        self.assertNotIn("The queue was not read to its end. Run this again.", self.printed)

    def test_a_queue_longer_than_the_most_reads_of_a_run_is_left_and_said(self):
        with mock.patch.object(forget_module, "MAX_BATCHES", 3):
            self.queue = [{"id": n, "profile_name": f"persona-{n:032x}"} for n in range(1, 401)]
            self.assertEqual(self.forget(), 1)
        self.assertEqual((len(self.deleted), len(self.reads())), (300, 3))
        self.assertEqual(self.printed[-1], "The queue was not read to its end. Run this again.")
        self.assertEqual(forget_module.MAX_BATCHES, 50)

    def test_a_read_that_fails_part_way_says_so_with_the_counts(self):
        self.queue = [{"id": n, "profile_name": f"persona-{n:032x}"} for n in range(1, 151)]
        self.fails_from_read = 2
        self.assertEqual(self.forget(), 1)
        self.assertEqual(len(self.deleted), 100)
        self.assertIn("The dream endpoint replied 503", self.printed[0])
        self.assertEqual((self.printed[1], self.count("done")), ("Kept sessions queued: 100", 100))
        self.assertEqual(self.printed[-1], "The queue was not read to its end. Run this again.")

    def test_an_entry_that_is_no_profile_name_never_reaches_kernel(self):
        self.raw_pending = [
            {"id": 1, "profile_name": "my-profile"}, {"id": 2, "profile_name": FIRST.upper()},
            {"id": 3, "profile_name": None}, {"id": True, "profile_name": FIRST},
            {"id": "5", "profile_name": FIRST}, "not an object", {"id": 7, "profile_name": THIRD},
            {"id": 8, "profile_name": SECOND + "/x"}, {"id": 9, "profile_name": SECOND + "\n"},
        ]  # fmt: skip
        with mock.patch.object(forget_module, "MAX_BATCHES", 1):
            self.assertEqual(self.forget(), 1)
        self.assertEqual((self.deleted, self.marked()), ([THIRD], [7]))
        self.assertEqual(self.count("refused"), 8)

    def test_a_read_with_no_id_to_read_on_from_ends_the_run(self):
        self.raw_pending = [{"id": "5", "profile_name": FIRST}, "not an object"]
        self.assertEqual(self.forget(), 1)
        self.assertEqual((len(self.reads()), self.deleted, self.count("refused")), (1, [], 2))
        self.assertEqual(self.printed[-1], "The queue was not read to its end. Run this again.")

    def test_a_refused_name_does_not_hide_the_entries_behind_it(self):
        self.queue = [{"id": 1, "profile_name": "my-profile"}, {"id": 2, "profile_name": SECOND}]
        self.assertEqual(self.forget(), 1)
        self.assertEqual((self.deleted, self.marked()), ([SECOND], [2]))
        self.assertEqual([body["after"] for body in self.reads()], [0, 2])

    def test_an_empty_queue_makes_no_kernel_client(self):
        self.queue = []
        self.assertEqual(self.forget(), 0)
        self.assertEqual((self.kernel_keys, self.deleted), ([], []))
        self.assertEqual(self.printed[0], "Kept sessions queued: 0")

    def test_a_session_that_cannot_be_marked_is_said_and_ends_with_1(self):
        self.done_status = 400
        self.assertEqual(self.forget(), 1)
        self.assertEqual(self.deleted, [FIRST, SECOND])  # both are gone at Kernel
        self.assertEqual((self.count("not marked"), self.count("deleted"), self.count("done")), (2, 2, 0))

    def test_a_backend_that_refuses_the_queue_deletes_nothing(self):
        self.pending_status = 401
        self.assertEqual(self.forget(), 1)
        self.assertEqual((self.kernel_keys, self.deleted), ([], []))
        self.assertEqual(len(self.printed), 1)
        self.assertIn("The dream endpoint replied 401", self.printed[0])

    def test_a_reply_that_is_no_list_is_an_error(self):
        for pending in ({"id": 1}, "x", 5):
            self.setUp()
            self.raw_pending = pending
            with self.assertRaises(DreamStoreError):
                self.store.kept_sessions_pending()
            self.assertEqual(self.forget(), 1)
            self.assertEqual(self.deleted, [])

    def test_the_read_sends_where_it_left_off(self):
        self.store.kept_sessions_pending()
        self.store.kept_sessions_pending(140)
        self.assertEqual(
            self.calls,
            [{"op": "kept_sessions_pending", "after": 0}, {"op": "kept_sessions_pending", "after": 140}],
        )

    def test_marking_is_tried_three_times_and_tells_done_from_waiting(self):
        answers = [(503, "{}"), (0, ""), (200, json.dumps({"done": True}))]
        store = DreamStore(
            "https://backend.invalid/functions/v1/dream", TOKEN,
            post=lambda url, token, body: answers.pop(0), sleep=lambda seconds: None,
        )  # fmt: skip
        self.assertIs(store.kept_session_done(4), True)
        self.assertEqual(answers, [])
        for reply in ({"done": False}, {"done": "yes"}, {"done": 1}):
            store = DreamStore(
                "https://backend.invalid/functions/v1/dream", TOKEN,
                post=lambda url, token, body: (200, json.dumps(reply)),
            )  # fmt: skip
            self.assertIs(store.kept_session_done(4), False, reply)

    def test_only_this_module_deletes_a_profile_and_nothing_downloads_one(self):
        for folder in ("persona", "scripts"):
            for path in (ROOT / folder).rglob("*.py"):
                source = path.read_text(encoding="utf-8")
                self.assertNotIn("profiles.download", source, path.name)
                if (folder, path.name) != ("persona", "forget.py"):
                    self.assertNotIn("profiles.delete", source, path.name)
        self.assertEqual(Path(forget_module.__file__).read_text(encoding="utf-8").count("profiles.delete("), 1)


class ScriptTest(ForgetCase):
    def test_the_script_runs_the_queue_once(self):
        class Capture(list):
            def reconfigure(self, **kwargs):
                pass

        with (
            mock.patch.object(script, "load_config", lambda: CONFIG),
            mock.patch.object(script, "for_forgetting", lambda config: self.at_browser_use),
            mock.patch.object(script, "DreamStore", lambda url, token: self.store),
            mock.patch.object(
                script, "forget_kept_sessions",
                lambda config, store, at_browser_use: forget_kept_sessions(
                    config, store, at_browser_use, make_kernel=self.make_kernel, out=self.printed.append
                ),
            ),
            mock.patch.object(script.sys, "stdout", Capture()),
            mock.patch.object(script.sys, "stderr", Capture()),
        ):  # fmt: skip
            self.assertEqual(script.main(), 0)
        self.assertEqual((self.deleted, self.cloud), ([FIRST, SECOND], [FIRST, SECOND]))


if __name__ == "__main__":
    unittest.main()
