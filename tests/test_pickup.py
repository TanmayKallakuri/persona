"""Step V: the pickup, the claim it sends, and the login store of a host with no
credential store. No network, no process and no database: all of them are made up."""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from persona import pickup as pickup_module
from persona.browser import kernel_browser, signin_browser
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError
from persona.guards import host_of
from persona.login_store import (
    LOGINS_FROM,
    EnvLoginStore,
    KeyringLoginStore,
    Login,
    LoginStoreError,
    MemoryLoginStore,
    login_variables,
)
from persona.logins import machine_logins, ready_sites
from persona.mapping import SITES
from persona.pickup import (
    DIRECT_VARIABLES,
    DREAM_SECONDS,
    GRACE_SECONDS,
    READS,
    SORT_SECONDS,
    STOP_SIGNALS,
    UNWANTED,
    WELCOME_SECONDS,
    StopFailed,
    _Stop,
    child_environment,
    command_for,
    interrupt_on_stop_signals,
    run_pickup,
    run_script,
)
from persona.signin import on_site

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
TOKEN = "made-up-ingest-token"
USER = "11111111-2222-4333-8444-555555555555"
DREAM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
CLAIM = "99999999-8888-4777-8666-555555555555"
URL = "https://backend.invalid/functions/v1/dream"
SITE = "practicesoftwaretesting"
SITE_HOSTS = {SITE: "practicesoftwaretesting.com", "other-shop": "other-shop.invalid"}
PASSWORD = "made-up pass word 9"

WELCOME = {"kind": "welcome", "user_id": USER, "site": SITE, "claim": CLAIM}
A_DREAM = {"kind": "dream", "dream_id": DREAM, "user_id": USER}
A_SORT = {"kind": "sort", "user_id": USER}


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_script", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def store_answering(*replies):
    """A store whose endpoint gives these replies in order, and the bodies it was sent."""
    sent: list[dict] = []
    left = list(replies)

    def post(url, token, body):
        sent.append(body)
        return left.pop(0)

    return DreamStore(URL, TOKEN, post=post, sleep=lambda seconds: None), sent


def login_environment(site: str = SITE, **changes) -> dict[str, str]:
    values = {
        "username": "someone@example.invalid",
        "password": PASSWORD,
        "signin_url": "https://practicesoftwaretesting.com/auth/login",
        "check_url": "https://practicesoftwaretesting.com/account",
    }
    values.update(changes)
    names = login_variables(site)
    return {names[field]: value for field, value in values.items() if value is not None}


class ClaimTest(unittest.TestCase):
    def test_a_claim_names_the_sites_the_caller_can_sign_in_to_and_nothing_else(self):
        store, sent = store_answering((200, json.dumps({"work": None})), (200, json.dumps({"work": None})))
        self.assertIsNone(store.claim([SITE, "other-shop"]))
        self.assertIsNone(store.claim([]))
        self.assertEqual(
            sent,
            [{"op": "claim", "signin_sites": [SITE, "other-shop"]}, {"op": "claim", "signin_sites": []}],
        )

    def test_a_welcome_and_a_dream_come_back_with_their_own_fields_only(self):
        extra = {"profile_name": "persona-" + "0" * 32, "note": "x"}
        store, _ = store_answering(
            (200, json.dumps({"work": {**WELCOME, **extra}})),
            (200, json.dumps({"work": {**A_DREAM, **extra}})),
        )
        self.assertEqual(store.claim([SITE]), WELCOME)
        self.assertEqual(store.claim([SITE]), A_DREAM)

    def test_a_welcome_says_when_nobody_is_to_be_waited_for(self):
        for said, kept in ((True, {"alone": True}), (False, {}), ("yes", {}), (1, {}), (None, {})):
            with self.subTest(said=said):
                store, _ = store_answering((200, json.dumps({"work": {**WELCOME, "alone": said}})))
                work = store.claim([SITE])
                self.assertEqual(work, {**WELCOME, **kept})
                self.assertEqual(command_for(work, "py")[8:], ["--alone"] if kept else [])
        store, _ = store_answering((200, json.dumps({"work": {**A_DREAM, "alone": True}})))
        self.assertEqual(store.claim([SITE]), A_DREAM)

    def test_a_reply_that_is_not_work_is_refused(self):
        bad = (
            {},
            {"work": "welcome"},
            {"work": {"kind": "sign_in", "user_id": USER, "site": SITE}},
            {"work": {"kind": "welcome", "user_id": USER}},
            {"work": {"kind": "welcome", "user_id": USER, "site": ""}},
            {"work": {"kind": "welcome", "user_id": USER, "site": SITE}},  # no claim to bind the welcome to
            {"work": {"kind": "welcome", "user_id": USER, "site": SITE, "claim": None}},
            {"work": {"kind": "dream", "user_id": USER, "dream_id": 7}},
            {"work": {"kind": "dream", "dream_id": DREAM}},
            [],
        )
        for reply in bad:
            with self.subTest(reply=reply):
                store, _ = store_answering((200, json.dumps(reply)))
                with self.assertRaises(DreamStoreError):
                    store.claim([SITE])

    def test_a_claim_says_that_sign_ins_are_running_only_when_they_are(self):
        store, bodies = store_answering((200, json.dumps({"work": None})), (200, json.dumps({"work": None})))
        self.assertIsNone(store.claim([SITE], beside=True))
        self.assertIsNone(store.claim([SITE], beside=False))
        self.assertEqual(bodies, [
            {"op": "claim", "signin_sites": [SITE], "beside": True}, {"op": "claim", "signin_sites": [SITE]},
        ])  # fmt: skip

    def test_a_claim_that_failed_is_not_sent_again(self):
        for status in (0, 500, 503, 400, 401):
            with self.subTest(status=status):
                store, sent = store_answering(
                    (status, json.dumps({"error": f"made-up refusal with {TOKEN}"})),
                    (200, json.dumps({"work": WELCOME})),
                )
                with self.assertRaises(DreamStoreError) as caught:
                    store.claim([SITE])
                self.assertEqual(len(sent), 1)
                self.assertNotIn(TOKEN, str(caught.exception))


class ReadMarksTest(unittest.TestCase):
    """The three calls a pickup makes about a read that follows a dream."""

    def test_each_call_names_the_dream_and_the_read_and_gives_the_answer_back(self):
        store, sent = store_answering(
            (200, json.dumps({"start": True})), (200, json.dumps({"start": False})),
            (200, json.dumps({"wanted": True})), (200, json.dumps({"wanted": False})),
            (200, json.dumps({"state": "done"})), (200, json.dumps({"state": "skipped"})),
        )  # fmt: skip
        self.assertIs(store.read_start(DREAM, "mail"), True)
        self.assertIs(store.read_start(DREAM, "bank"), False)
        self.assertIs(store.read_wanted(DREAM, "mail"), True)
        self.assertIs(store.read_wanted(DREAM, "mail"), False)
        self.assertEqual(store.read_end(DREAM, "mail", True), "done")
        self.assertEqual(store.read_end(DREAM, "bank", False), "skipped")
        self.assertEqual(
            sent,
            [
                {"op": "read_start", "dream_id": DREAM, "name": "mail"},
                {"op": "read_start", "dream_id": DREAM, "name": "bank"},
                {"op": "read_wanted", "dream_id": DREAM, "name": "mail"},
                {"op": "read_wanted", "dream_id": DREAM, "name": "mail"},
                {"op": "read_end", "dream_id": DREAM, "name": "mail", "ok": True},
                {"op": "read_end", "dream_id": DREAM, "name": "bank", "ok": False},
            ],
        )

    def test_the_mails_read_before_are_asked_for_and_the_new_ones_marked_by_id_alone(self):
        store, sent = store_answering(
            (200, json.dumps({"every_model": True, "ids": ["m1", "m2"]})), (200, json.dumps({"every_model": True, "ids": []})),
            (503, "down"), (200, json.dumps({"marked": 2})),
        )  # fmt: skip
        self.assertEqual(store.mail_known(USER, "a-model"), {"m1", "m2"})
        self.assertEqual(store.mail_known(USER, "a-model"), set())
        self.assertIsNone(store.mail_read(USER, "a-model", ["m3", "m4"]))  # asked again when the endpoint is down
        self.assertEqual(sent[0], {"op": "mail_known", "user_id": USER, "maker": "a-model"})
        self.assertEqual(sent[2], sent[3])
        self.assertEqual(sent[3], {"op": "mail_read", "user_id": USER, "maker": "a-model", "ids": ["m3", "m4"]})

    def test_a_list_of_read_mails_that_cannot_be_trusted_is_an_error_and_not_an_empty_list(self):
        for status, reply in (
            (400, json.dumps({"error": "no such op"})), (503, "down"), (200, "not json"), (200, "[]"), (200, json.dumps({"every_model": True})),
            (200, json.dumps({"every_model": True, "ids": "all"})), (200, json.dumps({"every_model": True, "ids": None})),
            (200, json.dumps({"every_model": True, "ids": ["m1", 7]})), (200, json.dumps({"every_model": True, "ids": ["m1", ""]})),
            # A backend that still hands out the ids of one model alone.
            (200, json.dumps({"ids": ["m1"]})), (200, json.dumps({"ids": []})), (200, json.dumps({"every_model": "yes", "ids": []})),
        ):  # fmt: skip
            store, sent = store_answering((status, reply))
            with self.subTest(reply=reply), self.assertRaises(DreamStoreError) as caught:
                store.mail_known(USER, "a-model")
            self.assertEqual((caught.exception.status, len(sent)), (status, 1))

    def test_only_a_plain_yes_is_a_yes(self):
        for reply in ({"start": "yes"}, {"start": 1}, {"start": None}):
            store, _ = store_answering((200, json.dumps(reply)))
            self.assertIs(store.read_start(DREAM, "mail"), False)
        store, _ = store_answering((200, json.dumps({"wanted": "true"})))
        self.assertIs(store.read_wanted(DREAM, "mail"), False)
        for call in (lambda s: s.read_start(DREAM, "mail"), lambda s: s.read_wanted(DREAM, "mail"), lambda s: s.read_end(DREAM, "mail", True)):
            store, _ = store_answering((200, json.dumps({"other": 1})))
            with self.assertRaises(DreamStoreError):
                call(store)

    def test_a_start_and_an_end_are_asked_again_when_the_endpoint_is_down_and_a_question_is_not(self):
        store, sent = store_answering((503, "down"), (200, json.dumps({"start": True})))
        self.assertIs(store.read_start(DREAM, "mail"), True)
        self.assertEqual(len(sent), 2)
        store, sent = store_answering((0, "no reply"), (503, "down"), (200, json.dumps({"state": "done"})))
        self.assertEqual(store.read_end(DREAM, "mail", True), "done")
        self.assertEqual(len(sent), 3)
        store, sent = store_answering((503, "down"), (200, json.dumps({"wanted": False})))
        with self.assertRaises(DreamStoreError):
            store.read_wanted(DREAM, "mail")
        self.assertEqual(len(sent), 1)


class CommandTest(unittest.TestCase):
    def test_a_welcome_runs_the_welcome_script_for_the_user_and_the_site(self):
        self.assertEqual(
            command_for(WELCOME, "py"),
            ["py", str(SCRIPTS / "welcome.py"), "--user", USER, "--site", SITE, "--claim", CLAIM],
        )

    def test_the_dream_is_told_ready_with_its_id_and_one_try(self):
        store, sent = store_answering((200, json.dumps({"told": "sent"})), (503, "{}"), (200, json.dumps({"told": "sent"})))
        self.assertEqual(store.dream_ready(DREAM), "sent")
        self.assertRaises(DreamStoreError, store.dream_ready, DREAM)
        self.assertEqual(sent, [{"op": "ready", "dream_id": DREAM}] * 2)

    def test_a_dream_runs_the_dream_script_and_picks_the_dream_up(self):
        self.assertEqual(
            command_for(A_DREAM, "py"),
            ["py", str(SCRIPTS / "dream.py"), "--user", USER, "--dream", DREAM],
        )

    def test_both_scripts_exist_and_take_these_arguments(self):
        for work in (WELCOME, A_DREAM):
            command = command_for(work, "py")
            self.assertTrue(Path(command[1]).is_file())
            source = Path(command[1]).read_text(encoding="utf-8")
            for flag in (part for part in command[2:] if part.startswith("--")):
                self.assertIn(f'"{flag}"', source)

    def test_a_value_no_script_takes_gives_no_command(self):
        bad = (
            {**WELCOME, "user_id": "not-a-uuid"},
            {**WELCOME, "user_id": "--site"},
            {**WELCOME, "site": "--user"},
            {**WELCOME, "site": "Shop A"},
            {**WELCOME, "site": "shop/../a"},
            {**WELCOME, "site": "a" * 61},
            {**WELCOME, "claim": "--user"},
            {**WELCOME, "claim": "not-a-claim"},
            {**A_DREAM, "dream_id": "--stop-after"},
            {**A_DREAM, "user_id": ""},
        )
        for work in bad:
            with self.subTest(work=work):
                self.assertIsNone(command_for(work, "py"))

    def test_a_uuid_is_passed_in_its_plain_form(self):
        loud = {**A_DREAM, "user_id": USER.upper(), "dream_id": "{" + DREAM + "}"}
        self.assertEqual(command_for(loud, "py")[2:], ["--user", USER, "--dream", DREAM])


class ChildEnvironmentTest(unittest.TestCase):
    def setUp(self):
        self.environ = {
            "PATH": "/usr/bin",
            "TINFOIL_API_KEY": "made-up-tinfoil",
            "KERNEL_API_KEY": "made-up-kernel",
            "INGEST_URL": "https://backend.invalid/functions/v1/ingest",
            "INGEST_TOKEN": TOKEN,
            LOGINS_FROM: "environment",
            **login_environment(),
            **login_environment("other-shop"),
        }

    def test_a_dream_is_given_no_part_of_any_login(self):
        env = child_environment(self.environ, A_DREAM)
        self.assertEqual([name for name in env if name.startswith("PERSONA_LOGIN_")], [])
        self.assertNotIn(PASSWORD, env.values())
        for name in ("PATH", "TINFOIL_API_KEY", "KERNEL_API_KEY", "INGEST_URL", "INGEST_TOKEN", LOGINS_FROM):
            self.assertEqual(env[name], self.environ[name])

    def test_a_welcome_is_given_the_login_of_its_own_site_and_no_other(self):
        env = child_environment(self.environ, WELCOME)
        self.assertEqual(
            sorted(name for name in env if name.startswith("PERSONA_LOGIN_")),
            sorted(login_variables(SITE).values()),
        )
        self.assertEqual(env[LOGINS_FROM], "environment")
        other = child_environment(self.environ, {**WELCOME, "site": "other-shop"})
        self.assertEqual(
            sorted(name for name in other if name.startswith("PERSONA_LOGIN_")),
            sorted(login_variables("other-shop").values()),
        )

    def test_a_login_variable_written_in_another_case_reaches_nobody(self):
        odd = {"persona_login_practicesoftwaretesting_password": PASSWORD, "Persona_Login_Other_Shop_Password": PASSWORD}
        for work in (WELCOME, A_DREAM):
            env = child_environment({**self.environ, **odd}, work)
            self.assertEqual([name for name in odd if name in env], [])

    def test_the_proxy_and_certificate_variables_of_rule_9_are_left_out(self):
        rule_9 = (
            "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
            "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
        )  # fmt: skip
        self.assertEqual({name.upper() for name in rule_9}, set(DIRECT_VARIABLES))
        claude_md = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        for name in rule_9:
            self.assertIn(name, claude_md)
        for work in (WELCOME, A_DREAM):
            env = child_environment({**self.environ, **{name: "http://proxy.invalid:1" for name in rule_9}}, work)
            self.assertEqual([name for name in rule_9 if name in env], [])
            self.assertEqual(env["PATH"], "/usr/bin")


class Endpoint:
    """A made-up dream endpoint that hands out the queued work once each."""

    def __init__(self, *queue):
        self.queue = list(queue)
        self.claims: list[list[str]] = []
        self.beside: list[bool] = []  # whether each claim said that sign-ins run
        self.knows_rounds = True  # a backend from before step CM does not
        self.fail_at: int | None = None
        # What the endpoint was asked about the reads, and what it answers.
        self.marks: list[tuple] = []
        self.ready: list[tuple] = []  # the dreams whose person was to be told, and after how many marks
        self.told = "sent"
        self.skipped_from: str | None = None  # this read and the ones after it must not start
        self.unwanted: set[str] = set()  # reads that are not wanted any more while they run
        self.broken: set[str] = set()  # the calls ("start", "wanted", "end") that get no answer

    def claim(self, signin_sites, beside=False):
        self.claims.append(signin_sites)
        self.beside.append(beside)
        if self.fail_at == len(self.claims):
            raise DreamStoreError(503, "made-up refusal")
        if beside and self.knows_rounds and self.queue and self.queue[0]["kind"] == "dream":
            return None
        return self.queue.pop(0) if self.queue else None

    def _asked(self, call: str, *args) -> None:
        self.marks.append((call, *args))
        if call in self.broken:
            raise DreamStoreError(503, "made-up refusal")

    def read_start(self, dream_id, name):
        self._asked("start", dream_id, name)
        if self.skipped_from == name:
            self.skipped_from = "every"
        return self.skipped_from != "every"

    def read_wanted(self, dream_id, name):
        self._asked("wanted", dream_id, name)
        return name not in self.unwanted

    def read_end(self, dream_id, name, ok):
        self._asked("end", dream_id, name, ok)
        return "done" if ok else "failed"

    def dream_ready(self, dream_id):
        self.ready.append((dream_id, len(self.marks)))
        if "ready" in self.broken:
            raise DreamStoreError(503, "made-up refusal")
        return self.told


class PickupTest(unittest.TestCase):
    def setUp(self):
        self.runs: list[dict] = []
        self.codes: dict[str, object] = {}
        self.lines: list[str] = []
        self.environ = {"PATH": "/usr/bin", "HTTPS_PROXY": "http://proxy.invalid:1", **login_environment()}

    def run_script(self, command, env, seconds, wanted=None):
        self.runs.append({"command": command, "env": env, "seconds": seconds, "wanted": wanted})
        result = self.codes.get(Path(command[1]).name, 0)
        if isinstance(result, BaseException):
            raise result
        # A read asks while it runs, as the real one does. One that is not wanted is stopped.
        if wanted is not None and not wanted():
            return UNWANTED
        return result

    def pickup(self, endpoint, sites=(SITE,), **keywords) -> int:
        keywords.setdefault("reads", ())  # the reads after a dream have their own tests below
        return run_pickup(endpoint, sites, run=self.run_script, environ=self.environ, out=self.lines.append, **keywords)

    def test_nothing_waits(self):
        endpoint = Endpoint()
        self.assertEqual(self.pickup(endpoint), 0)
        self.assertEqual((len(endpoint.claims), self.runs), (1, []))
        self.assertEqual(self.lines, ["Nothing waits."])

    def test_every_claim_names_the_sites_this_machine_can_sign_in_to(self):
        endpoint = Endpoint(A_DREAM)
        self.pickup(endpoint, sites=("other-shop", SITE))
        self.assertEqual(endpoint.claims, [["other-shop", SITE]] * 2)
        none = Endpoint(A_DREAM)
        self.pickup(none, sites=())  # no login on this machine: dreams are still taken
        self.assertEqual(none.claims, [[], []])
        self.assertEqual(len(self.runs), 2)

    def test_each_piece_is_run_once_in_the_order_it_was_handed_out(self):
        endpoint = Endpoint(WELCOME, A_DREAM)
        self.assertEqual(self.pickup(endpoint), 0)
        self.assertEqual(len(endpoint.claims), 3)  # two pieces, then the answer that nothing waits
        self.assertEqual(
            [run["command"][1:] for run in self.runs],
            [
                [str(SCRIPTS / "welcome.py"), "--user", USER, "--site", SITE, "--claim", CLAIM],
                [str(SCRIPTS / "dream.py"), "--user", USER, "--dream", DREAM],
            ],
        )
        self.assertEqual(self.lines[-1], "Pieces of work taken: 2. Not ended well: 0.")

    def test_a_stored_password_file_is_sorted_by_a_script_that_is_given_no_login(self):
        self.assertEqual(self.pickup(Endpoint(A_SORT, WELCOME)), 0)
        sort, _ = self.runs
        self.assertEqual(sort["command"][1:], [str(SCRIPTS / "sort_sites.py"), "--user", USER])
        self.assertTrue((SCRIPTS / "sort_sites.py").is_file())
        self.assertEqual(sort["seconds"], SORT_SECONDS)
        self.assertNotIn(PASSWORD, sort["env"].values())
        self.assertIn("The sort ended with exit code 0.", self.lines)

    def test_a_script_gets_its_deadline_and_its_own_environment(self):
        self.pickup(Endpoint(WELCOME, A_DREAM))
        welcome, dream = self.runs
        self.assertEqual((welcome["seconds"], dream["seconds"]), (WELCOME_SECONDS, DREAM_SECONDS))
        # The database closes a started sign-in after 60 minutes: the script and its grace end before.
        self.assertLess(WELCOME_SECONDS + 2 * GRACE_SECONDS, 60 * 60)
        for run in self.runs:
            self.assertNotIn("HTTPS_PROXY", run["env"])
        self.assertIn(PASSWORD, welcome["env"].values())
        self.assertNotIn(PASSWORD, dream["env"].values())

    def test_a_script_that_fails_is_not_run_again_and_the_next_piece_still_runs(self):
        self.codes["welcome.py"] = 1
        endpoint = Endpoint(WELCOME, A_DREAM)
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual([Path(run["command"][1]).name for run in self.runs], ["welcome.py", "dream.py"])
        self.assertIn("The welcome ended with exit code 1.", self.lines)
        self.assertEqual(self.lines[-1], "Pieces of work taken: 2. Not ended well: 1.")

    def test_a_script_stopped_at_its_deadline_is_not_run_again(self):
        self.codes["dream.py"] = None  # what run_script gives for a script it had to stop
        endpoint = Endpoint(A_DREAM, WELCOME)
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual([Path(run["command"][1]).name for run in self.runs], ["dream.py", "welcome.py"])
        self.assertIn(
            "The dream was stopped at its deadline of 360 minutes, with everything it started. It is not run again.",
            self.lines,
        )
        self.assertEqual(self.lines[-1], "Pieces of work taken: 2. Not ended well: 1.")

    def test_a_script_that_cannot_be_started_is_named_by_the_error_class_only(self):
        self.codes["welcome.py"] = FileNotFoundError(2, "No such file", "/made/up/python")
        self.assertEqual(self.pickup(Endpoint(WELCOME)), 1)
        self.assertEqual(len(self.runs), 1)
        self.assertIn("The welcome could not be started (FileNotFoundError). It is not run again.", self.lines)
        self.assertNotIn("/made/up/python", "\n".join(self.lines))

    def test_a_piece_with_a_value_no_script_takes_is_not_run(self):
        endpoint = Endpoint({**WELCOME, "site": "--user"}, A_DREAM)
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual([Path(run["command"][1]).name for run in self.runs], ["dream.py"])
        self.assertIn("Took a welcome that holds a value no script takes. It is not run.", self.lines)

    def test_a_claim_the_endpoint_refuses_ends_the_run_and_is_not_sent_again(self):
        endpoint = Endpoint(WELCOME, A_DREAM)
        endpoint.fail_at = 2
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual((len(endpoint.claims), len(self.runs)), (2, 1))
        self.assertEqual(self.lines[-2:], ["The dream endpoint replied 503: made-up refusal", "Stopped. The claim is not sent again."])

    def test_a_run_takes_no_more_than_its_limit(self):
        endpoint = Endpoint(*[A_DREAM] * 5)
        self.assertEqual(self.pickup(endpoint, max_pieces=3), 0)
        self.assertEqual((len(endpoint.claims), len(self.runs), len(endpoint.queue)), (3, 3, 2))

    def test_no_line_names_a_user_a_dream_or_a_login_value(self):
        self.codes["welcome.py"] = 1
        self.pickup(Endpoint(WELCOME, A_DREAM, {**A_DREAM, "user_id": "x"}))
        text = "\n".join(self.lines)
        for secret in (USER, DREAM, CLAIM, PASSWORD, "someone@example.invalid", TOKEN):
            self.assertNotIn(secret, text)

    # Step AJ: after a dream the pickup runs the reads for the dream's user.

    def names(self) -> list[str]:
        return [Path(run["command"][1]).name for run in self.runs]

    def test_after_a_dream_each_read_runs_once_in_order_for_the_dreams_user(self):
        endpoint = Endpoint(WELCOME, A_DREAM)
        self.assertEqual(self.pickup(endpoint, reads=READS), 0)
        self.assertEqual(
            self.names(),
            ["welcome.py", "dream.py", "read_google_calendar.py", "read_mail.py", "sync_plaid.py", "read_github.py", "traits.py"],
        )
        reads = self.runs[2:]
        self.assertEqual(
            [run["command"][2:] for run in reads],
            [["--user", USER]] * 4 + [["--user", USER, "--tz", "America/Los_Angeles"]],
        )
        self.assertEqual([run["seconds"] for run in reads], [5 * 60, 60 * 60, 5 * 60, 3 * 60, 120 * 60])
        for run in reads:  # what a dream is given: no proxy variable and no part of a login
            self.assertNotIn("HTTPS_PROXY", run["env"])
            self.assertNotIn(PASSWORD, run["env"].values())
        self.assertEqual(self.lines[-1], "Reads run after dreams: 5. Not ended well: 0.")
        # Each read is marked before it runs and after, by its name, for the dream. The
        # welcome and the dream itself are not reads: nothing asks about them.
        self.assertEqual(
            [mark for mark in endpoint.marks if mark[0] != "wanted"],
            [step for name in ("calendar", "mail", "bank", "github", "traits") for step in (("start", DREAM, name), ("end", DREAM, name, True))],
        )
        self.assertEqual([run["wanted"] is not None for run in self.runs], [False, False, True, True, True, True, True])

    def test_the_person_is_told_once_after_the_last_read(self):
        endpoint = Endpoint(WELCOME, A_DREAM)
        self.codes["traits.py"] = 1
        self.pickup(endpoint, reads=READS)
        self.assertEqual(endpoint.ready, [(DREAM, len(endpoint.marks))])  # nothing was marked after it
        self.assertIn("The mail that the dream is ready: sent.", self.lines)
        for told, line in (("not_set_up", "not_set_up"), ("person@example.invalid", "unknown")):
            endpoint = Endpoint(A_DREAM)
            endpoint.told = told
            self.pickup(endpoint, reads=READS)
            self.assertIn(f"The mail that the dream is ready: {line}.", self.lines)
        self.assertNotIn("person@example.invalid", "\n".join(self.lines))
        # A backend that cannot send it changes nothing about the dream.
        endpoint = Endpoint(A_DREAM)
        endpoint.broken = {"ready"}
        self.assertEqual(self.pickup(endpoint, reads=READS), 0)
        self.assertEqual(len(endpoint.ready), 1)
        self.assertIn("The person could not be told (the dream endpoint replied 503).", self.lines)

    def test_a_dream_the_person_skipped_gets_none_of_its_reads(self):
        endpoint = Endpoint(A_DREAM)
        endpoint.skipped_from = "calendar"
        self.assertEqual(self.pickup(endpoint, reads=READS), 0)
        self.assertEqual(self.names(), ["dream.py"])
        self.assertEqual([mark[0] for mark in endpoint.marks], ["start"] * 5)  # nothing ran, so nothing ended
        for name in ("calendar read", "mail read", "bank read", "GitHub read", "traits run"):
            self.assertIn(f"The {name} is not run: the dream was skipped.", self.lines)
        self.assertNotIn("Reads run after dreams", "\n".join(self.lines))

    def test_a_skip_between_two_reads_stops_the_ones_that_have_not_run(self):
        endpoint = Endpoint(A_DREAM)
        endpoint.skipped_from = "bank"
        self.pickup(endpoint, reads=READS)
        self.assertEqual(self.names(), ["dream.py", "read_google_calendar.py", "read_mail.py"])
        self.assertEqual(self.lines[-1], "Reads run after dreams: 2. Not ended well: 0.")

    def test_a_read_that_is_skipped_while_it_runs_is_stopped_and_is_not_a_failure(self):
        endpoint = Endpoint(A_DREAM)
        endpoint.unwanted = {"mail"}
        endpoint.skipped_from = "bank"
        self.pickup(endpoint, reads=READS)
        self.assertEqual(self.names(), ["dream.py", "read_google_calendar.py", "read_mail.py"])
        self.assertIn("The mail read was stopped, with everything it started: the dream was skipped.", self.lines)
        # It is marked as not ended well, and the database keeps it as skipped.
        self.assertIn(("end", DREAM, "mail", False), endpoint.marks)
        self.assertEqual(self.lines[-1], "Reads run after dreams: 2. Not ended well: 0.")

    def test_a_read_whose_start_cannot_be_marked_still_runs_and_is_not_asked_about(self):
        endpoint = Endpoint(A_DREAM)
        endpoint.broken = {"start"}
        self.pickup(endpoint, reads=READS)
        self.assertEqual(len(self.runs), 6)
        self.assertEqual([run["wanted"] for run in self.runs], [None] * 6)
        self.assertEqual({mark[0] for mark in endpoint.marks}, {"start"})  # no end for a read that was never marked
        self.assertIn("The mail read's start could not be marked (the dream endpoint replied 503). It runs unmarked.", self.lines)

    def test_a_question_or_an_end_that_gets_no_answer_does_not_stop_a_read(self):
        endpoint = Endpoint(A_DREAM)
        endpoint.broken = {"wanted", "end"}
        self.pickup(endpoint, reads=READS)
        self.assertEqual(len(self.runs), 6)  # no answer counts as still wanted
        self.assertIn("The bank read's end could not be marked (the dream endpoint replied 503).", self.lines)
        self.assertEqual(self.lines[-1], "Reads run after dreams: 5. Not ended well: 0.")

    def test_the_read_scripts_exist_and_take_these_arguments(self):
        for _, _, script, arguments, _ in READS:
            source = (SCRIPTS / script).read_text(encoding="utf-8")
            for flag in ("--user", *(part for part in arguments if part.startswith("--"))):
                self.assertIn(f'"{flag}"', source)

    def test_a_dream_and_its_reads_fit_in_the_ten_hours_one_start_has(self):
        scripts = [DREAM_SECONDS, *(seconds for *_, seconds in READS)]
        self.assertLess(sum(scripts) + len(scripts) * 2 * GRACE_SECONDS, 10 * 60 * 60)

    def test_a_read_that_does_not_end_well_is_not_run_again_and_the_next_still_runs(self):
        self.codes["read_google_calendar.py"] = 1
        self.codes["read_mail.py"] = None  # stopped at its deadline
        self.codes["sync_plaid.py"] = FileNotFoundError(2, "No such file", "/made/up/python")
        self.assertEqual(self.pickup(Endpoint(A_DREAM), reads=READS), 0)  # the reads do not change the exit code
        self.assertEqual(self.names(), ["dream.py", "read_google_calendar.py", "read_mail.py", "sync_plaid.py", "read_github.py", "traits.py"])
        for line in (
            "The calendar read ended with exit code 1.",
            "The mail read was stopped at its deadline of 60 minutes, with everything it started. It is not run again.",
            "The bank read could not be started (FileNotFoundError). It is not run again.",
            "The traits run ended with exit code 0.",
        ):
            self.assertIn(line, self.lines)
        self.assertEqual(
            self.lines[-2:],
            ["Pieces of work taken: 1. Not ended well: 0.", "Reads run after dreams: 5. Not ended well: 3."],
        )

    def test_the_reads_follow_a_dream_that_failed_and_none_follows_a_dream_that_never_started(self):
        self.codes["dream.py"] = None
        self.pickup(Endpoint(A_DREAM), reads=READS)
        self.assertEqual(len(self.runs), 6)
        self.runs.clear()
        self.codes["dream.py"] = FileNotFoundError(2, "No such file", "/made/up/python")
        self.pickup(Endpoint(A_DREAM, {**A_DREAM, "user_id": "x"}, WELCOME), reads=READS)
        self.assertEqual(self.names(), ["dream.py", "welcome.py"])

    def test_no_line_about_a_read_names_the_user(self):
        self.codes["sync_plaid.py"] = 1
        endpoint = Endpoint(A_DREAM)
        endpoint.unwanted = {"mail"}
        endpoint.broken = {"end"}
        self.pickup(endpoint, reads=READS)
        text = "\n".join(self.lines)
        for secret in (USER, DREAM, PASSWORD, TOKEN):
            self.assertNotIn(secret, text)

    def test_the_pickup_starts_scripts_and_does_nothing_of_theirs_itself(self):
        source = (ROOT / "persona" / "pickup.py").read_text(encoding="utf-8")
        for name in ("run_welcome", "run_dream", "sign_in", "KeyringLoginStore", "EnvLoginStore", "shell=True", "connection_signin", "clear_stop"):
            self.assertNotIn(name, source)
        self.assertEqual(pickup_module.SCRIPTS, SCRIPTS)


# A script that starts a helper of its own, as the dream script starts its worker. Each
# writes the time into its own file four times a second for as long as it lives.
BEATING = """
import subprocess, sys, time
from pathlib import Path
folder, mode = Path(sys.argv[1]), sys.argv[2]
if mode == "deaf":
    # Ignored before the helper is started, so the helper ignores it too: an interrupt
    # stops neither, and only killing the whole group does.
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)
if mode in ("parent", "deaf"):
    subprocess.Popen([sys.executable, __file__, str(folder), "helper"])
if mode == "tidy":
    try:
        (folder / "started").write_text("x")
        time.sleep(60)
    except KeyboardInterrupt:
        (folder / "tidied").write_text("x")
        sys.exit(130)
name = folder / ("beat-" + mode)
try:
    for count in range(240):
        name.write_text(str(count))
        time.sleep(0.25)
except KeyboardInterrupt:
    sys.exit(130)
"""


class RunScriptTest(unittest.TestCase):
    """Real processes: what the deadline does to a script and to what the script started."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.script = self.folder / "beating.py"
        self.script.write_text(BEATING, encoding="utf-8")

    def command(self, mode: str) -> list[str]:
        return [sys.executable, "-I", str(self.script), str(self.folder), mode]

    def beats(self) -> dict[str, str]:
        return {file.name: file.read_text() for file in self.folder.glob("beat-*")}

    def wait_for(self, *names: str) -> None:
        end = time.monotonic() + 20
        while time.monotonic() < end and not all((self.folder / name).exists() for name in names):
            time.sleep(0.05)

    def assert_all_stopped(self) -> None:
        before = self.beats()
        time.sleep(1.0)
        self.assertEqual(self.beats(), before, "something the script started is still running")

    def test_a_script_that_ends_by_itself_gives_its_exit_code(self):
        code = run_script([sys.executable, "-I", "-c", "import sys; sys.exit(7)"], dict(os.environ), 30)
        self.assertEqual(code, 7)

    def test_at_its_deadline_a_script_is_stopped_with_the_helper_it_started(self):
        started = time.monotonic()
        code = run_script(self.command("parent"), dict(os.environ), 2.0, grace=5)
        self.assertIsNone(code)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(set(self.beats()), {"beat-parent", "beat-helper"})  # both were running
        self.assert_all_stopped()

    def test_a_script_that_is_not_wanted_any_more_is_stopped_with_the_helper_it_started(self):
        asked = []

        def wanted() -> bool:
            asked.append(time.monotonic())
            return len(asked) < 3  # yes twice, then no

        started = time.monotonic()
        code = run_script(self.command("parent"), dict(os.environ), 60, grace=5, wanted=wanted, wanted_every=0.5)
        self.assertEqual(code, UNWANTED)
        self.assertEqual(len(asked), 3)
        self.assertLess(time.monotonic() - started, 30)  # long before its deadline of a minute
        self.assertTrue(self.beats(), "the script never ran")
        self.assert_all_stopped()

    def test_a_script_that_stays_wanted_runs_to_its_end_and_one_that_ends_first_is_not_asked(self):
        asked = []
        code = run_script(
            [sys.executable, "-I", "-c", "import sys, time; time.sleep(1.2); sys.exit(7)"],
            dict(os.environ), 30, wanted=lambda: asked.append(1) or True, wanted_every=0.5,
        )  # fmt: skip
        self.assertEqual(code, 7)
        self.assertGreaterEqual(len(asked), 1)
        asked.clear()
        run_script([sys.executable, "-I", "-c", "pass"], dict(os.environ), 30, wanted=lambda: asked.append(1) or True)
        self.assertEqual(asked, [])  # it ended before the first question was due
        # No exit code of a script can be taken for the stop.
        self.assertLess(UNWANTED, -255)

    def test_a_script_is_asked_first_so_that_it_can_close_what_it_opened(self):
        code = run_script(self.command("tidy"), dict(os.environ), 1.5, grace=10)
        self.assertIsNone(code)
        self.assertTrue((self.folder / "started").exists())
        # On POSIX it got the interrupt and unwound. On Windows no signal makes a script in the
        # background unwind (see _signal_tree): there it is ended outright and closes nothing.
        self.assertEqual((self.folder / "tidied").exists(), os.name == "posix")

    @unittest.skipUnless(os.name == "posix", "an interrupt for a background script is POSIX only")
    def test_a_script_and_a_helper_that_do_not_stop_when_asked_are_killed_after_the_grace_period(self):
        started = time.monotonic()
        code = run_script(self.command("deaf"), dict(os.environ), 2.0, grace=1.5)
        self.assertIsNone(code)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(set(self.beats()), {"beat-deaf", "beat-helper"})  # both outlived the ask
        self.assert_all_stopped()

    # A pickup in a process of its own, as scripts/pickup.py sets it up, running one script.
    DRIVER = (
        "import os, sys; from persona.pickup import interrupt_on_stop_signals, run_script;"
        "interrupt_on_stop_signals();"
        "run_script([sys.executable, '-I', sys.argv[1], sys.argv[2], sys.argv[3]], dict(os.environ),"
        " float(sys.argv[5]), grace=float(sys.argv[4]));"
        "open(os.path.join(sys.argv[2], 'went-on'), 'w').close()"  # what a pickup that was not interrupted does next
    )

    def pickup_process(self, mode: str, grace: float, deadline: float = 600) -> subprocess.Popen:
        process = subprocess.Popen(
            [sys.executable, "-c", self.DRIVER, str(self.script), str(self.folder), mode, str(grace), str(deadline)],
            cwd=str(ROOT), stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(process.kill)
        self.wait_for("beat-" + mode, "beat-helper")
        return process

    @unittest.skipUnless(os.name == "posix", "signals for a background script are POSIX only")
    def test_a_pickup_that_is_told_to_end_stops_its_script_first(self):
        for sign in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sign=sign.name):
                for file in self.folder.glob("beat-*"):
                    file.unlink()
                pickup = self.pickup_process("parent", grace=5)
                pickup.send_signal(sign)
                pickup.wait(timeout=20)
                self.assertNotEqual(pickup.returncode, -sign)  # it was not killed by the signal: it handled it
                self.assert_all_stopped()
        self.assertIn(signal.SIGTERM, STOP_SIGNALS)
        self.assertIn(signal.SIGHUP, STOP_SIGNALS)

    # The same with a round of two sign-ins, one of which does not listen.
    ROUND_DRIVER = (
        "import os, sys; from persona.pickup import interrupt_on_stop_signals, run_pickup, run_script;"
        "interrupt_on_stop_signals();"
        "modes = ['parent', 'deaf'];"
        "work = dict(kind='welcome', user_id=sys.argv[3], site='shop-a', claim=sys.argv[3]);"
        "store = type('Store', (), {'claim': lambda self, sites, beside=False: work if len(taken) < 2 else None})();"
        "taken = [];"
        "run = lambda command, env, seconds: (taken.append(1), run_script("
        "[sys.executable, '-I', sys.argv[1], sys.argv[2], modes.pop()], dict(os.environ), 600, grace=3))[1];"
        "run_pickup(store, ['shop-a'], run=run, at_once=2);"
        "open(os.path.join(sys.argv[2], 'went-on'), 'w').close()"
    )

    @unittest.skipUnless(os.name == "posix", "signals for a background script are POSIX only")
    def test_a_pickup_that_is_told_to_end_stops_every_script_of_a_round(self):
        pickup = subprocess.Popen(
            [sys.executable, "-c", self.ROUND_DRIVER, str(self.script), str(self.folder), USER],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )  # fmt: skip
        self.addCleanup(pickup.kill)
        self.wait_for("beat-parent", "beat-deaf", "beat-helper")
        pickup.send_signal(signal.SIGTERM)
        pickup.send_signal(signal.SIGTERM)
        said, _ = pickup.communicate(timeout=20)
        self.assert_all_stopped()
        self.assertFalse((self.folder / "went-on").exists())
        self.assertEqual(said, "Took a welcome.\nTook a welcome.\n")  # neither met a deadline

    @unittest.skipUnless(os.name == "posix", "signals for a background script are POSIX only")
    def test_a_second_signal_while_the_script_is_being_stopped_does_not_leave_it_behind(self):
        pickup = self.pickup_process("deaf", grace=3)  # deaf: the stop has to wait out the grace and kill
        pickup.send_signal(signal.SIGINT)
        time.sleep(1.0)
        pickup.send_signal(signal.SIGINT)  # an impatient second Ctrl+C, during the grace
        pickup.send_signal(signal.SIGTERM)
        pickup.send_signal(signal.SIGHUP)  # and the terminal hangs up
        pickup.wait(timeout=20)
        self.assert_all_stopped()

    @unittest.skipUnless(os.name == "posix", "signals for a background script are POSIX only")
    def test_a_signal_that_comes_while_a_script_is_stopped_at_its_deadline_waits_for_the_stop(self):
        pickup = self.pickup_process("deaf", grace=6, deadline=1)
        time.sleep(3.0)  # past the deadline: the script was asked to stop, ignores it, and has 6 seconds
        self.assertIsNone(pickup.poll())
        self.assertFalse((self.folder / "went-on").exists())
        pickup.send_signal(signal.SIGTERM)  # the first signal, in the middle of the stop
        pickup.wait(timeout=30)
        self.assert_all_stopped()  # the stop was not cut short: the deaf script was killed
        self.assertFalse((self.folder / "went-on").exists())  # and then the pickup ended: the signal was not lost

    def test_a_pickup_that_is_interrupted_takes_its_script_with_it(self):
        """With no handler set (run_script called from elsewhere), Ctrl+C raises where it lands."""
        raised = []

        def interrupted(self_, timeout=None):
            if not raised:  # the first look for the script's end
                raised.append(timeout)
                self.wait_for("beat-parent", "beat-helper")
                raise KeyboardInterrupt
            return real_wait(self_, timeout=timeout)

        real_wait = subprocess.Popen.wait
        with mock.patch.object(subprocess.Popen, "wait", interrupted), self.assertRaises(KeyboardInterrupt):
            run_script(self.command("parent"), dict(os.environ), 600, grace=5)
        self.assert_all_stopped()

    def test_the_script_runs_in_the_repo_folder_with_no_input_and_the_given_environment(self):
        probe = (
            "import os, sys, pathlib;"
            "pathlib.Path(sys.argv[1]).write_text(os.getcwd() + '|' + os.environ.get('MADE_UP', '') + '|'"
            " + str('HTTPS_PROXY' in os.environ) + '|' + repr(sys.stdin.read()))"
        )
        out = self.folder / "probe.txt"
        env = {name: value for name, value in os.environ.items() if name != "HTTPS_PROXY"}
        # This test stands somewhere else and has something waiting on its own input, so that
        # a script which inherited either would show it.
        here = os.getcwd()
        reading, writing = os.pipe()
        os.write(writing, b"typed ahead")
        os.close(writing)
        own_input = os.dup(0)
        os.chdir(self.folder)
        os.dup2(reading, 0)
        try:
            code = run_script([sys.executable, "-I", "-c", probe, str(out)], {**env, "MADE_UP": "yes"}, 30)
        finally:
            os.dup2(own_input, 0)
            os.close(own_input)
            os.close(reading)
            os.chdir(here)
        self.assertEqual(code, 0)
        self.assertEqual(out.read_text(), f"{ROOT}|yes|False|''")


class SideBySideTest(PickupTest):
    """Sign-ins that run at the same time (step CM)."""

    def setUp(self):
        super().setUp()
        self.most = 0
        self.now: list[str] = []
        self.lock = threading.Lock()
        self.together = threading.Event()
        self.ends = threading.Event()
        self.ends.set()

    def run_script(self, command, env, seconds, wanted=None):
        name = Path(command[1]).name
        with self.lock:
            self.now.append(name)
            self.most = max(self.most, len(self.now))
            if len(self.now) == 2:
                self.together.set()
        try:
            if name == "welcome.py":
                self.together.wait(2)
                self.ends.wait(5)
            else:
                self.assertEqual(self.now, [name])  # a dream has the machine for itself
            return super().run_script(command, env, seconds, wanted)
        finally:
            with self.lock:
                self.now.remove(name)

    def ran(self) -> list[str]:
        return [Path(run["command"][1]).name for run in self.runs]

    def test_sign_ins_run_side_by_side_and_a_dream_only_after_the_last(self):
        endpoint = Endpoint(*[WELCOME] * 5, A_DREAM)
        self.assertEqual(self.pickup(endpoint, at_once=2), 0)
        self.assertEqual(self.most, 2)
        self.assertEqual(self.ran(), ["welcome.py"] * 5 + ["dream.py"])
        self.assertEqual((endpoint.beside[0], set(endpoint.beside[1:-2])), (False, {True}))
        self.assertEqual(self.lines[-1], "Pieces of work taken: 6. Not ended well: 0.")

    def test_a_round_is_one_piece_and_leaves_the_dream_to_the_next_look(self):
        endpoint = Endpoint(*[WELCOME] * 3, A_DREAM)
        self.assertEqual(self.pickup(endpoint, at_once=4, max_pieces=1), 0)
        self.assertEqual((self.ran(), endpoint.queue), (["welcome.py"] * 3, [A_DREAM]))

    def test_a_backend_that_does_not_know_of_rounds_hands_out_a_dream_that_waits_for_the_last(self):
        endpoint = Endpoint(WELCOME, WELCOME, A_DREAM, WELCOME)
        endpoint.knows_rounds = False
        self.assertEqual(self.pickup(endpoint, at_once=3, max_pieces=1), 0)
        self.assertEqual((self.ran(), endpoint.queue), (["welcome.py"] * 2 + ["dream.py"], [WELCOME]))

    def test_one_that_fails_takes_no_other_with_it_and_is_not_run_again(self):
        self.codes["welcome.py"] = 1
        endpoint = Endpoint(*[WELCOME] * 3, {**WELCOME, "site": "Not A Site"})
        self.assertEqual(self.pickup(endpoint, at_once=2), 1)
        self.assertEqual(len(self.runs), 3)
        self.assertEqual(self.lines[-1], "Pieces of work taken: 4. Not ended well: 4.")
        self.codes["welcome.py"] = OSError("made up")
        self.assertEqual(self.pickup(Endpoint(WELCOME, WELCOME), at_once=2), 1)
        self.assertIn("The welcome could not be started (OSError). It is not run again.", self.lines)

    def test_a_claim_that_fails_beside_a_sign_in_ends_the_look_after_it(self):
        endpoint = Endpoint(WELCOME, WELCOME)
        endpoint.fail_at = 2
        self.assertEqual(self.pickup(endpoint, at_once=2), 1)
        self.assertEqual((len(self.runs), len(endpoint.claims)), (1, 2))
        self.assertEqual(self.lines[-1], "Stopped. The claim is not sent again.")

    def test_a_script_that_cannot_be_stopped_ends_the_pickup_once_the_others_have_ended(self):
        self.codes["welcome.py"] = StopFailed("made up")
        endpoint = Endpoint(*[WELCOME] * 4)
        with self.assertRaises(StopFailed):
            self.pickup(endpoint, at_once=2)
        self.assertLessEqual(len(self.runs), 3)
        self.assertEqual((_Stop.holding, self.now), (False, []))

    def test_after_two_hours_a_round_takes_no_new_sign_in(self):
        with mock.patch.object(pickup_module, "ROUND_SECONDS", 0):
            self.assertEqual(self.pickup(Endpoint(*[WELCOME] * 3), at_once=2, max_pieces=1), 0)
        self.assertEqual(len(self.runs), 1)

    def test_a_sign_in_that_is_asked_for_while_one_runs_does_not_wait_for_it(self):
        endpoint = Endpoint(WELCOME)
        self.ends.clear()

        def ask_later():
            while len(endpoint.claims) < 3:
                time.sleep(0.01)
            endpoint.queue.append(WELCOME)
            self.together.wait(5)
            self.ends.set()

        threading.Thread(target=ask_later, daemon=True).start()
        with mock.patch.object(pickup_module, "ASK_AGAIN_SECONDS", 0.02):
            self.assertEqual(self.pickup(endpoint, at_once=2), 0)
        self.assertEqual((len(self.runs), self.most), (2, 2))


for _name in dir(PickupTest):  # they have run above, one after another
    if _name.startswith("test_"):
        setattr(SideBySideTest, _name, None)


class StopSignalTest(unittest.TestCase):
    """The stop-signal handler, called the way the interpreter calls it: between any two lines."""

    def setUp(self):
        self.handlers: dict = {}
        self.fresh()
        self.addCleanup(self.fresh)
        with mock.patch.object(signal, "signal", lambda sign, handler: self.handlers.__setitem__(sign, handler)):
            interrupt_on_stop_signals()
        self.signal = self.handlers[signal.SIGINT]
        self.stopped: list = []
        self.waits: list = []

    def fresh(self) -> None:
        _Stop.asked = _Stop.holding = _Stop.noted = False

    def run_script(self, script, seconds: float = 60, stop=None):
        """run_script with a made-up script and a made-up stop. The interrupt it raises is
        expected: what the test looks at is what happened before it."""
        stop = stop or (lambda process, grace: self.stopped.append(process))
        with (
            mock.patch.object(subprocess, "Popen", script),
            mock.patch.object(pickup_module, "_stop_tree", stop),
            self.assertRaises(KeyboardInterrupt),
        ):
            run_script(["made-up"], {}, seconds)
        self.assertEqual((_Stop.holding, _Stop.noted), (False, False))  # nothing is left held

    def script(self, when_started=None, when_waited=None):
        test = self

        class Script:
            def __init__(self, *arguments, **named):
                if when_started:
                    when_started()

            def wait(self, timeout=None):
                test.waits.append(timeout)
                if len(test.waits) > 500:
                    raise AssertionError("the pickup waits for this script without end")
                if when_waited:
                    when_waited()
                raise subprocess.TimeoutExpired("made-up", timeout)  # it runs on

        return Script

    def test_one_handler_takes_ctrl_c_and_every_signal_that_would_end_the_pickup(self):
        self.assertEqual(set(self.handlers), {signal.SIGINT, *STOP_SIGNALS})
        self.assertEqual(len(set(self.handlers.values())), 1)

    def test_the_first_signal_interrupts_and_every_later_one_does_nothing(self):
        with self.assertRaises(KeyboardInterrupt):
            self.signal(signal.SIGTERM, None)
        for sign in self.handlers:
            self.signal(sign, None)  # at any time after

    def test_a_signal_while_a_script_runs_stops_the_script_and_then_interrupts(self):
        script = self.script(when_waited=lambda: self.signal(signal.SIGTERM, None))
        self.run_script(script)
        self.assertEqual([type(process) for process in self.stopped], [script])
        self.assertEqual(self.waits, [pickup_module.LOOK_SECONDS])  # seen at the next look, not after the script's hours
        self.assertLessEqual(pickup_module.LOOK_SECONDS, 1)
        self.signal(signal.SIGINT, None)  # raised once: a later signal does nothing

    def test_a_signal_while_a_script_is_being_started_stops_that_script(self):
        script = self.script(when_started=lambda: self.signal(signal.SIGTERM, None))  # raised there, nobody would know of the script
        self.run_script(script)
        self.assertEqual([type(process) for process in self.stopped], [script])
        self.assertEqual(self.waits, [])  # it did not wait for the script first

    def test_a_signal_while_a_script_is_stopped_at_its_deadline_waits_for_the_stop(self):
        order = []

        def stopping(process, grace):
            order.append("the stop begins")
            self.signal(signal.SIGTERM, None)
            order.append("the stop ends")

        self.run_script(self.script(), seconds=0, stop=stopping)
        self.assertEqual(order, ["the stop begins", "the stop ends"])  # stopped once, and to its end

    def test_a_stop_that_fails_does_not_lose_the_signal(self):
        def failing(process, grace):
            self.stopped.append(process)
            raise OSError("made-up")

        # Told to end while the script runs, and the stop then fails.
        self.run_script(self.script(when_waited=lambda: self.signal(signal.SIGTERM, None)), stop=failing)
        self.assertEqual(len(self.stopped), 1)  # and the stop is not tried twice

        def signalled_then_failing(process, grace):
            self.signal(signal.SIGTERM, None)
            failing(process, grace)

        # Told to end in the middle of a deadline stop that fails.
        self.fresh()
        self.stopped = []
        self.run_script(self.script(), seconds=0, stop=signalled_then_failing)
        self.assertEqual(len(self.stopped), 1)

    def test_a_signal_while_a_script_fails_to_start_is_raised_and_not_the_failure(self):
        def failing():
            self.signal(signal.SIGTERM, None)
            raise OSError("made-up")

        self.run_script(self.script(when_started=failing))
        self.assertEqual(self.stopped, [])

    def test_a_script_that_fails_to_start_leaves_nothing_held(self):
        with mock.patch.object(subprocess, "Popen", mock.Mock(side_effect=OSError("made-up"))), self.assertRaises(OSError):
            run_script(["made-up"], {}, 5)
        self.assertFalse(_Stop.holding)
        with self.assertRaises(KeyboardInterrupt):  # so the next signal interrupts as usual
            self.signal(signal.SIGTERM, None)

    def test_with_no_signal_the_deadline_stops_the_script_once_and_none_is_returned(self):
        script = self.script(when_waited=lambda: time.sleep(0.05))  # each look takes a little while
        with mock.patch.object(subprocess, "Popen", script), mock.patch.object(pickup_module, "_stop_tree", lambda process, grace: self.stopped.append(process)):
            self.assertIsNone(run_script(["made-up"], {}, 0.2))
        self.assertEqual([type(process) for process in self.stopped], [script])
        self.assertTrue(self.waits and all(0 < wait <= pickup_module.LOOK_SECONDS for wait in self.waits))
        self.assertFalse(_Stop.holding)

    def test_a_script_that_cannot_be_stopped_ends_the_pickup_and_no_more_work_is_taken(self):
        """It may still be running with no deadline: the pickup does not go on beside it."""
        with (
            mock.patch.object(subprocess, "Popen", self.script()),
            mock.patch.object(pickup_module, "_signal_tree", mock.Mock(side_effect=FileNotFoundError("made-up"))),
            self.assertRaises(StopFailed) as caught,
        ):
            run_script(["made-up"], {}, 0)
        self.assertEqual(str(caught.exception), "FileNotFoundError")  # the class only, nothing of the command
        self.assertFalse(_Stop.holding)
        self.assertFalse(issubclass(StopFailed, OSError))  # run_pickup takes an OSError as a script that did not start

        claims = []

        class Store:
            def claim(self, signin_sites):
                claims.append(signin_sites)
                return dict(A_DREAM)

        def run(command, env, seconds):
            raise StopFailed("FileNotFoundError")

        with self.assertRaises(StopFailed):
            run_pickup(Store(), [SITE], run=run, environ={}, out=lambda line: None)
        self.assertEqual(len(claims), 1)

    def test_an_error_while_waiting_stops_the_script_and_goes_on_up(self):
        def broken():
            raise RuntimeError("made-up")

        script = self.script(when_waited=broken)
        with (
            mock.patch.object(subprocess, "Popen", script),
            mock.patch.object(pickup_module, "_stop_tree", lambda process, grace: self.stopped.append(process)),
            self.assertRaises(RuntimeError),
        ):
            run_script(["made-up"], {}, 60)
        self.assertEqual([type(process) for process in self.stopped], [script])
        self.assertFalse(_Stop.holding)


class EndpointTest(unittest.TestCase):
    """The dream endpoint is TypeScript and has no test of its own here: this reads its text."""

    def test_the_endpoint_passes_on_the_two_values_the_pickup_and_its_welcome_send(self):
        text = (ROOT / "supabase" / "functions" / "dream" / "index.ts").read_text(encoding="utf-8")
        start = text.index("case 'connection_signin_started':")
        self.assertIn("p_claim: value('claim')", text[start : text.index("break", start)])
        claim = text.index("case 'claim':")
        self.assertIn("p_signin_sites: value('signin_sites')", text[claim : text.index("break", claim)])
        name = text.index("case 'connection_account_name':")
        self.assertIn("p_connection_id: value('connection_id'), p_name: value('name')", text[name : text.index("break", name)])


class EnvLoginStoreTest(unittest.TestCase):
    def store(self, environ) -> EnvLoginStore:
        return EnvLoginStore(environ, SITE_HOSTS)

    def test_the_four_variables_are_named_for_the_site(self):
        self.assertEqual(
            login_variables("lambdatest-playground"),
            {
                "username": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_USERNAME",
                "password": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_PASSWORD",
                "signin_url": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_SIGNIN_URL",
                "check_url": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_CHECK_URL",
            },
        )
        self.assertFalse(LOGINS_FROM.startswith("PERSONA_LOGIN_"))

    def test_a_site_with_no_variable_has_no_login(self):
        self.assertIsNone(self.store({}).get(SITE))
        self.assertIsNone(self.store(login_environment("other-shop")).get(SITE))

    def test_a_full_login_is_read_and_its_repr_hides_the_password(self):
        login = self.store(login_environment()).get(SITE)
        self.assertEqual(
            login,
            Login(
                "someone@example.invalid",
                PASSWORD,
                "https://practicesoftwaretesting.com/auth/login",
                "https://practicesoftwaretesting.com/account",
            ),
        )
        self.assertNotIn(PASSWORD, repr(login))

    def test_a_login_that_set_login_would_refuse_is_refused_and_never_quoted(self):
        cases = {
            "no usable username": {"username": None},
            "no usable password": {"password": "   "},
            "no usable signin_url": {"signin_url": None},
            "no usable check_url": {"check_url": "h" * 301},
            "sign-in address": {"signin_url": "http://practicesoftwaretesting.com/auth/login"},
            "check address": {"check_url": "https://elsewhere.invalid/account"},
            "check address ": {"check_url": "http://practicesoftwaretesting.com/account"},
            "check address  ": {"check_url": "https://practicesoftwaretesting.com.elsewhere.invalid/account"},
        }
        for words, change in cases.items():
            with self.subTest(change=change):
                environ = login_environment(**change)
                with self.assertRaises(LoginStoreError) as caught:
                    self.store(environ).get(SITE)
                message = str(caught.exception)
                self.assertIn(words.strip(), message)
                for value in environ.values():
                    self.assertNotIn(value, message)

    def test_a_site_whose_host_is_not_known_has_no_usable_login(self):
        with self.assertRaises(LoginStoreError):
            EnvLoginStore(login_environment(), {}).get(SITE)
        # Also when its check address has no https host to compare with.
        for address in ("http://practicesoftwaretesting.com/account", "practicesoftwaretesting.com/account"):
            with self.assertRaises(LoginStoreError):
                EnvLoginStore(login_environment(check_url=address), {}).get(SITE)

    def test_the_store_only_reads(self):
        environ = login_environment()
        before = dict(environ)
        store = self.store(environ)
        with self.assertRaises(LoginStoreError):
            store.set(SITE, Login("a", "b", "https://a.invalid/", "https://a.invalid/"))
        with self.assertRaises(LoginStoreError):
            store.delete(SITE)
        self.assertEqual(environ, before)


class LoginsTest(unittest.TestCase):
    def test_the_keyring_is_read_unless_the_host_says_environment(self):
        keyring = object()
        with mock.patch("persona.logins.KeyringLoginStore", lambda: keyring):
            self.assertIs(machine_logins({}), keyring)
            self.assertIs(machine_logins({LOGINS_FROM: "keyring"}), keyring)
            self.assertIs(machine_logins(login_environment()), keyring)  # variables alone do not switch
        with mock.patch("persona.logins.KeyringLoginStore", lambda: self.fail("the keyring was asked")):
            store = machine_logins({LOGINS_FROM: "environment", **login_environment()})
        self.assertIsInstance(store, EnvLoginStore)
        self.assertEqual(store.get(SITE).password, PASSWORD)

    def test_a_pickup_leaves_the_logins_in_its_environment_and_the_welcome_takes_them_out(self):
        other = {"PATH": "/usr/bin", "TINFOIL_API_KEY": "made-up", LOGINS_FROM: "environment"}
        odd = {"persona_login_other_shop_password": "another made-up"}
        environ = {**other, **login_environment(), **odd}
        before = dict(environ)
        machine_logins(environ)  # as a pickup asks: it hands them on to the welcome it starts
        self.assertEqual(environ, before)
        store = machine_logins(environ, take=True)  # as the welcome asks
        self.assertEqual(environ, other)  # no process started from here on inherits a login
        self.assertEqual(store.get(SITE).password, PASSWORD)  # the store still holds it
        self.assertNotIn(PASSWORD, repr(store.get(SITE)))

    def test_the_welcome_takes_login_variables_out_on_a_machine_that_reads_the_keyring_too(self):
        environ = {"PATH": "/usr/bin", **login_environment()}  # set by mistake beside a keyring
        with mock.patch("persona.logins.KeyringLoginStore", lambda: "the keyring"):
            self.assertEqual(machine_logins(environ, take=True), "the keyring")
        self.assertEqual(environ, {"PATH": "/usr/bin"})

    def test_every_site_has_a_host_for_its_check_address(self):
        from persona.guards import host_of
        from persona.mapping import SITES

        for site, address in SITES.items():
            names = login_variables(site)
            host = host_of(address)
            full = {names["username"]: "u", names["password"]: "p", names["signin_url"]: f"https://{host}/in", names["check_url"]: f"https://{host}/me"}
            self.assertIsNone(machine_logins({LOGINS_FROM: "environment"}).get(site))
            self.assertEqual(machine_logins({LOGINS_FROM: "environment", **full}).get(site).check_url, f"https://{host}/me")

    def test_ready_sites_are_those_with_a_login_that_passes_the_checks(self):
        logins = MemoryLoginStore()
        self.assertEqual(ready_sites(logins), ([], []))
        logins.set(SITE, Login("u", "p", "https://a.invalid/in", "https://a.invalid/me"))
        self.assertEqual(ready_sites(logins), ([SITE], []))
        self.assertEqual(ready_sites(logins, ["other-shop"]), ([], []))

    def test_a_login_that_cannot_be_used_is_said_without_its_value_and_its_site_is_not_ready(self):
        environ = {
            LOGINS_FROM: "environment",
            **login_environment(),
            **login_environment("automationexercise", check_url="https://elsewhere.invalid/account"),
            **login_environment("lambdatest-playground", password=None),
        }
        sites, problems = ready_sites(machine_logins(environ))
        self.assertEqual(sites, [SITE])
        self.assertEqual(len(problems), 2)
        text = "\n".join(problems)
        self.assertIn("automationexercise", text)
        self.assertIn("lambdatest-playground", text)
        for value in (PASSWORD, "someone@example.invalid", "elsewhere.invalid"):
            self.assertNotIn(value, text)

    def test_a_credential_store_that_cannot_be_opened_makes_no_site_ready(self):
        class Broken:
            def get(self, site):
                raise RuntimeError(f"made-up failure that quotes {PASSWORD}")

        sites, problems = ready_sites(Broken(), [SITE])
        self.assertEqual(sites, [])
        self.assertEqual(problems, [f"The login store could not be read for {SITE} (RuntimeError)."])


CONFIG = Config("made-up-tinfoil", "made-up-kernel", "https://backend.invalid/functions/v1/ingest", TOKEN)


class WelcomeScriptTest(unittest.TestCase):
    """What the welcome script does before it hands over to run_welcome."""

    def setUp(self):
        self.welcome = load_script("welcome")
        self.ran: list[dict] = []

    def main(self, *arguments: str, site=SITE, environ=None, keyring="the keyring", config=CONFIG) -> int:
        def run_welcome(config, store, logins, user, site, claim=None, mail_code=None, agent=None, browser=None, kept_browser=None, alone=False):
            # The store reads what it was given: the login is looked at while the script runs.
            login = logins.get(site) if isinstance(logins, EnvLoginStore) else None
            self.ran.append({
                "store": store, "logins": logins, "login": login, "user": user, "site": site, "claim": claim,
                "agent": agent, "browser": browser, "kept": kept_browser, "environment": dict(self.welcome.os.environ),
            })  # fmt: skip
            return 0

        with (
            mock.patch.object(self.welcome, "load_config", lambda: config),
            mock.patch.object(self.welcome, "DreamStore", lambda url, token: "the store"),
            mock.patch.object(self.welcome, "run_welcome", run_welcome),
            mock.patch("persona.logins.KeyringLoginStore", (lambda: keyring) if keyring else (lambda: self.fail("the keyring was asked"))),
            mock.patch.dict(self.welcome.os.environ, environ or {}),
            mock.patch("sys.stderr"),
        ):
            try:
                return self.welcome.main(["--user", USER, "--site", site, *arguments])
            except SystemExit as stop:
                return stop.code

    def test_its_only_flags_are_the_user_the_site_the_claim_and_whether_nobody_is_waited_for(self):
        source = (SCRIPTS / "welcome.py").read_text(encoding="utf-8")
        self.assertEqual(sorted(set(part for part in source.split('"') if part.startswith("--"))), ["--alone", "--claim", "--site", "--user"])

    def test_by_hand_it_is_a_founders_pass_with_no_claim_and_reads_the_keyring(self):
        self.assertEqual(self.main(), 0)
        (ran,) = self.ran
        self.assertEqual((ran["store"], ran["logins"], ran["user"], ran["site"], ran["claim"]), ("the store", "the keyring", USER, SITE, None))
        self.assertIsNone(ran["agent"])

    def test_a_domain_is_a_site_out_of_a_password_file_and_the_agent_with_the_one_model_goes_there(self):
        self.assertEqual(self.main("--claim", CLAIM, site="shop.example"), 0)
        (ran,) = self.ran
        self.assertEqual(ran["site"], "shop.example")
        with (
            mock.patch("persona.agent.run_worker", side_effect=RuntimeError("no worker in this test")) as run,
            mock.patch("persona.agent.caller_for", lambda provider, config: (provider.name, config)),
        ):
            visited = ran["agent"]("the browser's address", "shop.example", "https://shop.example/", None)
        self.assertEqual((visited.outcome, visited.pages), ("find_call_failed", []))
        (config, guard, models, role, site, start), keywords = run.call_args
        self.assertEqual((config, guard.cap_usd, site, start), (CONFIG, CONFIG.daily_cap_usd, "shop.example", "https://shop.example/"))
        self.assertEqual(models.model_for(role).id, "kimi-k3-1-pro")
        self.assertEqual((keywords["cdp_url"], keywords["role_caller"]), ("the browser's address", ("tinfoil", CONFIG)))
        for bad in ("shop", "https://shop.example", "shop.example/orders", "SHOP.example", "co.uk."):
            self.assertEqual(self.main(site=bad), 2, bad)

    def test_the_browser_is_kernels_unless_the_setting_names_the_other_one(self):
        """Browser Use's cloud is used on sites out of a password file alone."""
        on = replace(CONFIG, signin_browser="browser-use", browser_use_api_key="made-up")
        for config, site, kernels in (
            (CONFIG, "shop.example", True),
            (replace(on, signin_browser=""), "shop.example", True),
            (replace(on, signin_browser="kernel"), "shop.example", True),
            (on, "shop.example", False),
            (on, SITE, True),  # a practice site
        ):
            self.ran = []
            self.assertEqual(self.main(site=site, config=config), 0)
            self.assertEqual(self.ran[0]["browser"] is signin_browser, kernels, (config.signin_browser, site))
            self.assertEqual(self.ran[0]["kept"] is kernel_browser, kernels)
        self.ran = []
        self.assertEqual(self.main(site="shop.example", config=replace(on, browser_use_api_key="")), 1)
        self.assertEqual(self.ran, [])

    def test_a_pickup_names_its_claim_and_the_welcome_passes_it_on(self):
        self.assertEqual(self.main("--claim", CLAIM.upper()), 0)
        self.assertEqual(self.ran[0]["claim"], CLAIM)
        # A claim that is no id is refused before anything runs.
        for bad in ("yes", "", "--site"):
            self.ran = []
            self.assertEqual(self.main("--claim", bad), 2)
            self.assertEqual(self.ran, [])

    def test_on_a_host_with_its_logins_in_the_environment_the_login_is_taken_out_before_anything_runs(self):
        environ = {LOGINS_FROM: "environment", **login_environment()}
        self.assertEqual(self.main("--claim", CLAIM, environ=environ, keyring=None), 0)
        (ran,) = self.ran
        self.assertIsInstance(ran["logins"], EnvLoginStore)
        self.assertEqual((ran["login"].password, ran["user"], ran["site"]), (PASSWORD, USER, SITE))
        self.assertEqual([name for name in ran["environment"] if name.upper().startswith("PERSONA_LOGIN_")], [])
        self.assertNotIn(PASSWORD, ran["environment"].values())


class PickupScriptTest(unittest.TestCase):
    def setUp(self):
        self.script = load_script("pickup")

    def main(self, arguments, pickup, sleep=None, sites=lambda: [SITE]):
        with (
            mock.patch.object(self.script, "load_config", lambda: CONFIG),
            mock.patch("builtins.print"),
            # The real one would change what a signal does to the test run itself.
            mock.patch.object(self.script, "interrupt_on_stop_signals") as self.signals,
        ):
            return self.script.main(arguments, pickup=pickup, sleep=sleep or self.fail, sites=sites)

    def test_it_makes_stop_signals_interrupt_it_before_it_takes_any_work(self):
        order: list[str] = []

        def pickup(store, signin_sites, max_pieces, at_once):
            order.append("pickup" if self.signals.called else "pickup before the signals were set")
            return 0

        self.assertEqual(self.main([], pickup), 0)
        self.assertEqual(order, ["pickup"])
        self.signals.assert_called_once_with()

    def test_a_single_look_that_is_interrupted_ends_with_an_error_and_no_traceback(self):
        def pickup(store, signin_sites, max_pieces, at_once):
            raise KeyboardInterrupt

        self.assertEqual(self.main([], pickup), 1)

    def test_it_runs_once_by_default_with_the_sites_this_machine_can_sign_in_to(self):
        calls: list = []

        def pickup(store, signin_sites, max_pieces, at_once):
            calls.append((store, signin_sites, max_pieces))
            return 1

        self.assertEqual(self.main([], pickup), 1)
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0][0], DreamStore)
        self.assertEqual(calls[0][1:], ([SITE], pickup_module.MAX_PIECES))

    def test_max_limits_what_one_look_takes(self):
        limits: list[int] = []

        def pickup(store, signin_sites, max_pieces, at_once):
            limits.append(max_pieces)
            if len(limits) == 3:
                raise KeyboardInterrupt
            return 0

        self.assertEqual(self.main(["--max", "1"], pickup), 0)
        self.assertEqual(self.main(["--max", "3", "--every", "30"], pickup, lambda seconds: None), 0)
        self.assertEqual(limits, [1, 3, 3])
        for value in ("0", "-1", "many", "1.5", str(pickup_module.MAX_PIECES + 1)):
            with self.subTest(value=value), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                self.main(["--max", value], self.fail)

    def test_at_once_says_how_many_sign_ins_run_side_by_side(self):
        given: list[int] = []

        def pickup(store, signin_sites, max_pieces, at_once):
            given.append(at_once)
            return 0

        with mock.patch.object(self.script, "SHARED", True):
            for arguments in ([], ["--at-once", "4"]):
                self.assertEqual(self.main(arguments, pickup), 0)
            for value in ("0", "many", str(pickup_module.MOST_AT_ONCE + 1)):
                with self.subTest(value=value), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                    self.main(["--at-once", value], self.fail)
        self.assertEqual(given, [1, 4])
        # Without a lock the day's total would lose what two scripts spend at once.
        with mock.patch.object(self.script, "SHARED", False), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            self.main(["--at-once", "2"], self.fail)

    def test_every_keeps_looking_until_it_is_stopped_by_hand_and_asks_for_the_sites_each_time(self):
        looks: list[list[str]] = []
        waits: list[float] = []
        ready = [[], [SITE], [SITE, "other-shop"]]

        def pickup(store, signin_sites, max_pieces, at_once):
            looks.append(signin_sites)
            return 1  # a look that went badly does not end the watch

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 3:
                raise KeyboardInterrupt

        self.assertEqual(self.main(["--every", "45"], pickup, sleep, sites=lambda: ready[len(looks)]), 0)
        self.assertEqual((looks, waits), (ready, [45, 45, 45]))

    def test_every_takes_ten_seconds_or_more(self):
        for value in ("9", "0", "-5", "soon", "1.5"):
            with self.subTest(value=value), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                self.main(["--every", value], self.fail)

    def test_the_sites_come_from_this_machines_logins_and_a_bad_login_is_said_once(self):
        lines: list[str] = []
        environ = {LOGINS_FROM: "environment", **login_environment(), **login_environment("automationexercise", password=None)}
        with mock.patch.dict(self.script.os.environ, environ):
            self.assertEqual(self.script.sites_to_sign_in(out=lines.append), [SITE])
            self.assertEqual(self.script.os.environ[login_variables(SITE)["password"]], PASSWORD)  # left for the welcome
        self.assertEqual(len(lines), 1)
        self.assertIn("automationexercise", lines[0])
        self.assertNotIn(PASSWORD, lines[0])

    def test_a_machine_with_no_login_says_so_and_names_no_site(self):
        lines: list[str] = []
        self.assertEqual(self.script.sites_to_sign_in(MemoryLoginStore(), out=lines.append), [])
        self.assertEqual(lines, ["This machine holds no usable login: sign-ins on a practice site are left waiting."])

    def test_a_welcome_for_a_site_out_of_a_password_file_is_given_no_login_of_this_machine(self):
        person_site = "shop.example"
        environ = {**login_environment(person_site), **login_environment(), "PATH": "/usr/bin"}
        given = child_environment(environ, {"kind": "welcome", "site": person_site})
        self.assertEqual(given, {"PATH": "/usr/bin"})
        # A welcome that types a saved login is still given its own, and only its own.
        given = child_environment(environ, {"kind": "welcome", "site": SITE})
        self.assertEqual(set(given) - {"PATH"}, set(login_variables(SITE).values()))


if __name__ == "__main__":
    unittest.main()
