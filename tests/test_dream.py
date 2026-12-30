"""Step D: the dream loop. No browser, no model, no network: a fake backend that follows
the rules in the backend README, and a fake mapping function."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from persona.config import Config
from persona.dream import (
    CHOICE_SCHEMA,
    COUNT_NAMES,
    READER_RETRY_CODES,
    SLOT_SYSTEM_MESSAGE,
    ask_main_slot,
    build_candidates,
    job_line,
    job_runner,
    run_dream,
    slot_messages,
)
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.gateway import rule_caller
from persona.mapping import MappingResult, run_mapping
from persona.models import Model, load_models
from persona.reading import ReadingResult
from persona.runner import WorkerRun
from persona.spend import SpendCapReached, SpendGuard

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dream_script = load_script("dream")
clear_stop_script = load_script("clear_stop")
site_script = load_script("understand_site")

USER = "11111111-2222-4333-8444-555555555555"
TOKEN = "FAKE-INGEST-TOKEN-123"
MARKER = "MARKER-LEAK"
SITE_A, SITE_B = "lambdatest-playground", "practicesoftwaretesting"
OWN_A, OWN_B = "shop-a.example", "shop-b.example"  # sites out of a password file
SITE_A_URL = "https://ecommerce-playground.lambdatest.io/"
READ_ADDRESSES = [
    "https://practicesoftwaretesting.com/account/invoices",
    "https://practicesoftwaretesting.com/account/invoices/*",
]
ALLOWED_HOSTS = ["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]
PROFILE = "persona-" + "9c3d" * 8  # the name of a connection's Kernel profile
CONNECTION = "77777777-2222-4333-8444-555555555555"
RULE = Model("rule:first_job", "rule", 0.0, 0.0)
COUNTS = {
    "steps": 3, "refused_steps": 1, "page_loads": 2, "model_calls": 4, "model_timeouts": 0,
    "tokens_in": 100, "tokens_out": 50, "cost_usd": 0.001,
}  # fmt: skip
CONFIG = Config(
    tinfoil_api_key="dummy-tinfoil",
    kernel_api_key="dummy-kernel",
    ingest_url="https://backend.invalid/functions/v1/ingest",
    ingest_token=TOKEN,
)


def mapped(state: str = "done", reason_code: str | None = None) -> MappingResult:
    """What a made-up mapping job returns, with a marker in every part that is stored."""
    address = f"https://shop.invalid/{MARKER}"
    step = {
        "step": 1, "tool": "navigate", "args_redacted": {"url": address}, "url": address,
        "allowed": True, "reason_code": None, "latency_ms": 1, "tokens_in": 1, "tokens_out": 1,
        "model": "model-a",
    }  # fmt: skip
    return MappingResult(
        state=state,
        reason_code=reason_code,
        counts=dict(COUNTS),
        trace_steps=[step],
        danger=[{"kind": "http_403", "detail": {"title": MARKER}}] if state == "blocked" else [],
        site_record={"summary": MARKER} if state == "done" else None,
    )


class FakeBackend:
    """The dream endpoint, with the rules the backend README lists."""

    ROLES = ("site_mapper", "account_reader", "extractor")

    def __init__(self):
        self.dreams: dict[str, dict] = {}
        self.calls: list[dict] = []  # every body that arrived
        self.stored: dict[str, dict] = {}  # job id -> the parts finish_job stored
        self.fail_finish_job = 0  # how many of the next finish_job calls fail
        self.fail_status = 0  # when set, they fail with this status and not a lost connection
        self.refuse_op = ""  # when set, this op is answered 400
        self.purchases: set[str] = set()  # the item_ref of every purchase stored
        self.reader_sites: list[str] | None = None  # None: the read-back has no reader_sites
        self.read_addresses: object = list(READ_ADDRESSES)  # what start_job gives a reader job
        self.read_kinds: object = None  # and, for a site whose pages were found, what each holds
        self.allowed_hosts: object = list(ALLOWED_HOSTS)  # None: the reply has no allowed_hosts
        self.profile_name: object = PROFILE  # None: the reply has no profile_name
        self.waiting_sites: list[str] | None = None  # None: the read-back has no waiting_sites
        self.connections: dict[str, dict] = {}  # connection id -> what connection_signin stored
        self.stops: set[tuple] = set()  # (user id, site) of every stop that stands
        self.sends_stops = True  # False: the read-back has no stopped_sites

    STOP_CODES = ("signin_rejected", "page_block_lost", "page_block_not_set")

    def post(self, url: str, token: str, body: dict) -> tuple[int, str]:
        self.calls.append(body)
        if token != TOKEN:
            return 401, json.dumps({"error": "invalid token"})
        if body.get("op") == self.refuse_op:
            return 400, json.dumps({"error": f"made-up refusal with {TOKEN}"})
        if body.get("op") == "finish_job" and self.fail_finish_job:
            self.fail_finish_job -= 1
            if self.fail_status:
                return self.fail_status, json.dumps({"error": "made-up server error"})
            raise httpx.ConnectError("made-up connection failure")
        status, reply = self._op(body)
        return status, json.dumps(reply)

    def ops(self, name: str) -> list[dict]:
        return [body for body in self.calls if body.get("op") == name]

    def _readback(self, dream: dict, **extra) -> tuple[int, dict]:
        keys = ("dream_id", "status", "sites", "max_jobs", "jobs")
        if self.reader_sites is not None:
            extra["reader_sites"] = [site for site in dream["sites"] if site in self.reader_sites]
        if self.waiting_sites is not None:
            extra["waiting_sites"] = [site for site in dream["sites"] if site in self.waiting_sites]
        if self.sends_stops:
            extra["stopped_sites"] = sorted(
                site for user, site in self.stops if user == dream["user_id"]
            )
        return 200, json.loads(json.dumps({**{key: dream[key] for key in keys}, **extra}))

    def _job(self, job_id: object) -> tuple[dict | None, dict | None]:
        for dream in self.dreams.values():
            for job in dream["jobs"]:
                if job["job_id"] == job_id:
                    return dream, job
        return None, None

    def _finish_job(self, body: dict) -> tuple[int, dict]:
        dream, job = self._job(body.get("job_id"))
        if job is None:
            return 400, {"error": "unknown job"}
        if job["state"] != "running":  # a repeated finish changes nothing and stores nothing
            return self._readback(dream, job_id=job["job_id"], repeat=True)
        state, code = body.get("state"), body.get("reason_code")
        if state not in ("done", "failed", "blocked"):
            return 400, {"error": "state must be done, failed or blocked"}
        if state != "done" and not code:
            return 400, {"error": "failed and blocked need a reason_code"}
        for part in ("trace_steps", "danger"):
            if part in body and not body[part]:
                return 400, {"error": f"{part} must not be empty"}
        if "events" in body and not body["events"]:
            return 400, {"error": "events must not be empty"}
        if "events" in body and code in ("page_block_lost", "page_block_not_set"):
            return 400, {"error": "a job with no page block stores no events"}
        if job["role"] == "account_reader" and (
            state == "blocked" or (state == "failed" and code in self.STOP_CODES)
        ):
            self.stops.add((dream["user_id"], job["site"]))  # it stays until a founder clears it
        parts = {k: body[k] for k in ("trace_steps", "danger", "site_record", "events") if k in body}
        self.stored[job["job_id"]] = parts
        job.update(state=state, reason_code=code, counts=dict(body.get("counts") or {}))
        stored: dict = dict.fromkeys((k for k in parts if k != "events"), "stored")
        if "events" in parts:
            # A purchase is stored once for its user, site and item_ref.
            new = [e for e in parts["events"] if e["item_ref"] not in self.purchases]
            self.purchases.update(e["item_ref"] for e in new)
            stored.update(
                received=len(parts["events"]), inserted=len(new),
                duplicates=len(parts["events"]) - len(new),
            )  # fmt: skip
        return self._readback(dream, job_id=job["job_id"], stored=stored)

    def _open(self, body: dict) -> tuple[int, dict]:
        dream, abandoned = self.dreams.get(body.get("dream_id")), 0
        if dream is None:
            sites, max_jobs = body.get("sites"), body.get("max_jobs")
            # As the table: a dream may have no site since step BB.
            if not isinstance(sites, list) or len(sites) > 20:
                return 400, {"error": "a dream has at most 20 sites"}
            if len(set(sites)) != len(sites):
                return 400, {"error": "each site is given once"}
            if not isinstance(max_jobs, int) or not 1 <= max_jobs <= 50:
                return 400, {"error": "max_jobs must be 1 to 50"}
            dream = self.dreams[body["dream_id"]] = {
                "dream_id": body["dream_id"], "user_id": body.get("user_id"), "status": "open",
                "sites": list(sites), "max_jobs": max_jobs, "jobs": [],
            }  # fmt: skip
        else:
            for job in dream["jobs"]:
                if job["state"] == "running":
                    job.update(state="abandoned", reason_code="process_ended")
                    abandoned += 1
        return self._readback(dream, abandoned_now=abandoned)

    def _start_job(self, dream: dict, body: dict) -> tuple[int, dict]:
        role, site, jobs = body.get("role"), body.get("site"), dream["jobs"]
        earlier = [job for job in jobs if job["site"] == site and job["role"] == role]
        if dream["status"] != "open":
            return 400, {"error": "the dream is not open"}
        if role not in self.ROLES or site not in dream["sites"]:
            return 400, {"error": "unknown role or site"}
        if role == "account_reader" and site not in (self.reader_sites or []):
            return 400, {"error": "the site is not approved for a signed-in read"}
        if role == "account_reader" and (dream["user_id"], site) in self.stops:
            return 400, {"error": "this site is stopped"}
        if any(job["state"] == "running" for job in jobs):
            return 400, {"error": "a job is already running"}
        if len(jobs) >= dream["max_jobs"]:
            return 400, {"error": "the job ceiling is reached"}
        if len(earlier) >= 2 or any(job["state"] in ("done", "blocked") for job in earlier):
            return 400, {"error": "no more attempts for this site"}
        job = {
            "job_id": str(uuid.uuid4()), "seq": len(jobs) + 1, "role": role, "site": site,
            "attempt": len(earlier) + 1, "state": "running", "reason_code": None,
            "chosen_by": body.get("chosen_by"), "fallback": body.get("fallback"), "counts": {},
        }  # fmt: skip
        jobs.append(job)
        extra = {"job_id": job["job_id"]}
        if role == "account_reader" and self.read_addresses is not None:
            extra["read_addresses"] = self.read_addresses
            if self.read_kinds is not None:
                extra["read_kinds"] = self.read_kinds
        if role == "account_reader" and self.allowed_hosts is not None:
            extra["allowed_hosts"] = self.allowed_hosts
        if role == "account_reader" and self.profile_name is not None:
            extra["profile_name"] = self.profile_name
            extra["connection_id"] = CONNECTION
        return self._readback(dream, **extra)

    def _op(self, body: dict) -> tuple[int, dict]:
        op = body.get("op")
        if op == "finish_job":
            return self._finish_job(body)
        if op == "connection_open":
            if (body.get("user_id"), body.get("site")) in self.stops:
                return 400, {"error": "this site is stopped"}
            return 200, {
                "connection_id": CONNECTION, "site": body.get("site"),
                "profile_name": self.profile_name, "status": "new",
                "allowed_hosts": self.allowed_hosts,
            }  # fmt: skip
        if op == "connection_signin":
            self.connections[body.get("connection_id")] = body
            signed_in = body.get("outcome") == "signed_in"
            stopped = body.get("outcome") in ("signin_rejected", "captcha", "http_403", "http_429", "unexpected_mfa")
            return 200, {
                "connection_id": body.get("connection_id"),
                "status": "signed_in" if signed_in else "new", "stopped": stopped, "stored": {},
            }  # fmt: skip
        if op == "open":
            return self._open(body)
        if op == "clear_stop":
            if set(body) != {"op", "user_id", "site", "cleared_by"} or not body["cleared_by"]:
                return 400, {"error": "clear_stop takes user_id, site and cleared_by"}
            stop = (body["user_id"], body["site"])
            cleared = int(stop in self.stops)
            self.stops.discard(stop)
            return 200, {"cleared": cleared}
        dream = self.dreams.get(body.get("dream_id"))
        if dream is None:
            return 404, {"error": "unknown dream"}
        if op == "state":
            return self._readback(dream)
        if op == "start_job":
            return self._start_job(dream, body)
        if op == "finish":
            if body.get("status") not in ("finished", "stopped"):
                return 400, {"error": "status must be finished or stopped"}
            if dream["status"] == "open":
                dream["status"] = body["status"]
            return self._readback(dream)
        return 400, {"error": "unknown op"}


def readback(jobs=(), status="open", sites=(SITE_A, SITE_B), max_jobs=4) -> dict:
    """A made-up read-back. jobs are (site, state) pairs."""
    rows, seen = [], {}
    for number, (site, state) in enumerate(jobs, start=1):
        seen[site] = seen.get(site, 0) + 1
        rows.append({
            "job_id": f"job-{number}", "seq": number, "role": "site_mapper", "site": site,
            "attempt": seen[site], "state": state, "reason_code": None,
            "chosen_by": "rule:first_job", "fallback": False, "counts": dict(COUNTS),
        })  # fmt: skip
    return {
        "dream_id": "d", "status": status, "sites": list(sites), "max_jobs": max_jobs, "jobs": rows,
    }  # fmt: skip


class CandidatesTest(unittest.TestCase):
    def sites(self, **kwargs) -> list[tuple[str, int]]:
        candidates = build_candidates(readback(**kwargs))
        self.assertEqual(
            [c["id"] for c in candidates], [f"c{n}" for n in range(1, len(candidates) + 1)]
        )
        self.assertTrue(all(c["role"] == "site_mapper" for c in candidates))
        self.assertTrue(all(set(c) == {"id", "role", "site", "attempt"} for c in candidates))
        return [(c["site"], c["attempt"]) for c in candidates]

    def test_a_new_dream_gives_every_site_in_order(self):
        self.assertEqual(self.sites(), [(SITE_A, 1), (SITE_B, 1)])
        self.assertEqual(self.sites(sites=(SITE_B, SITE_A)), [(SITE_B, 1), (SITE_A, 1)])

    def test_a_done_site_and_a_blocked_site_are_left_out(self):
        self.assertEqual(self.sites(jobs=[(SITE_A, "done")]), [(SITE_B, 1)])
        self.assertEqual(self.sites(jobs=[(SITE_B, "blocked")]), [(SITE_A, 1)])
        self.assertEqual(self.sites(jobs=[(SITE_A, "failed"), (SITE_A, "done")]), [(SITE_B, 1)])

    def test_a_failed_and_an_abandoned_site_come_back_as_attempt_2(self):
        self.assertEqual(self.sites(jobs=[(SITE_A, "failed")]), [(SITE_A, 2), (SITE_B, 1)])
        self.assertEqual(self.sites(jobs=[(SITE_B, "abandoned")]), [(SITE_A, 1), (SITE_B, 2)])

    def test_a_site_with_two_jobs_is_left_out(self):
        self.assertEqual(self.sites(jobs=[(SITE_A, "failed"), (SITE_A, "failed")]), [(SITE_B, 1)])
        self.assertEqual(
            self.sites(jobs=[(SITE_A, "abandoned"), (SITE_A, "failed")]), [(SITE_B, 1)]
        )

    def test_a_running_job_a_closed_dream_and_a_reached_ceiling_give_none(self):
        self.assertEqual(self.sites(jobs=[(SITE_A, "running")]), [])
        self.assertEqual(self.sites(status="finished"), [])
        self.assertEqual(self.sites(status="stopped"), [])
        self.assertEqual(self.sites(jobs=[(SITE_A, "failed")], max_jobs=1), [])
        self.assertEqual(
            self.sites(jobs=[(SITE_A, "failed")], max_jobs=2), [(SITE_A, 2), (SITE_B, 1)]
        )


class DreamCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.guard = SpendGuard(cap_usd=1.0, path=self.folder / "spend.json")
        self.backend = FakeBackend()
        self.sleeps: list[float] = []
        self.store = DreamStore(
            dream_url(CONFIG.ingest_url), TOKEN, post=self.backend.post, sleep=self.sleeps.append
        )
        self.mapped_sites: list[str] = []
        self.read_sites: list[tuple] = []  # (site, addresses, hosts) of each reading job
        self.read_profiles: list[str] = []  # the profile name each reading job was given
        self.read_events: list[dict] = []  # the events each reading job returns
        self.read_results: list[ReadingResult] = []  # when not empty: what the next reading jobs return
        self.results: dict[str, list] = {}  # site -> what its next jobs return, or raise
        self.printed: list[str] = []
        self.dream_id = str(uuid.uuid4())
        self.addCleanup(self.assert_nothing_leaked)

    def assert_nothing_leaked(self):
        """Nothing printed in a test holds the fake token or a planted marker."""
        text = "\n".join(self.printed)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(MARKER, text)

    def mapping(self, site: str) -> MappingResult:
        self.mapped_sites.append(site)
        queued = self.results.get(site)
        result = queued.pop(0) if queued else mapped()
        if isinstance(result, BaseException):
            raise result
        return result

    def reading(
        self, site: str, addresses: list[str], hosts: list[str], profile_name: str = PROFILE
    ) -> ReadingResult:
        self.read_sites.append((site, addresses, hosts))
        self.read_profiles.append(profile_name)
        if self.read_results:
            return self.read_results.pop(0)
        step = {
            "step": 1, "tool": "signin_open", "args_redacted": {"url": READ_ADDRESSES[0]},
            "url": READ_ADDRESSES[0], "allowed": True, "reason_code": None, "latency_ms": 1,
            "tokens_in": 0, "tokens_out": 0,
        }  # fmt: skip
        counts = {
            **COUNTS, "pages_read": 2, "items_kept": len(self.read_events), "items_dropped": 1,
            "writes_blocked": 4,
        }  # fmt: skip
        return ReadingResult("done", None, counts, [step], events=list(self.read_events))

    def dream(self, new: bool = True, caller=rule_caller, model=RULE, guard=None, **kwargs) -> int:
        if new:
            kwargs.setdefault("sites", [SITE_A, SITE_B])
            kwargs.setdefault("max_jobs", 4)
        return run_dream(
            self.store, job_runner(self.mapping, self.reading), guard or self.guard, model,
            caller, self.dream_id, USER, out=self.printed.append, **kwargs,
        )  # fmt: skip

    def jobs(self) -> list[tuple]:
        return [
            (job["seq"], job["site"], job["attempt"], job["state"], job["reason_code"])
            for job in self.backend.dreams[self.dream_id]["jobs"]
        ]

    def status(self) -> str:
        return self.backend.dreams[self.dream_id]["status"]


class MainSlotTest(DreamCase):
    def caller_that_says(self, text: str):
        self.asked: list[tuple] = []

        def caller(model_id, messages, schema, schema_name):
            self.asked.append((model_id, messages, schema, schema_name))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            )

        return caller

    def ask(self, caller, model=RULE):
        candidates = build_candidates(readback())
        return ask_main_slot(self.guard, model, caller, candidates, readback())

    def test_a_valid_choice_is_taken(self):
        candidate, fallback = self.ask(self.caller_that_says('{"choice": "c2"}'))
        self.assertEqual((candidate["site"], fallback), (SITE_B, False))
        model_id, _, schema, schema_name = self.asked[0]
        self.assertEqual(
            (model_id, schema, schema_name), ("rule:first_job", CHOICE_SCHEMA, "choice")
        )
        self.assertEqual(self.ask(self.caller_that_says('{"choice": "stop"}')), (None, False))

    def test_a_reply_that_is_not_valid_falls_back_to_the_first_candidate(self):
        for reply in (
            "I would run the first one.",
            '{"choice": "c9"}',
            '{"choice": "c2", "why": "made up"}',
            '{"pick": "c2"}',
            '{"choice": 2}',
            '["c2"]',
            "",
        ):
            candidate, fallback = self.ask(self.caller_that_says(reply))
            self.assertEqual(
                (candidate["id"], candidate["site"], fallback), ("c1", SITE_A, True), reply
            )

    def test_a_caller_that_raises_falls_back(self):
        def caller(*arguments):
            raise RuntimeError("made-up failure")

        candidate, fallback = self.ask(caller)
        self.assertEqual((candidate["id"], fallback), ("c1", True))

    def test_the_call_is_made_inside_the_spend_guard(self):
        priced = Model("model-a", "tinfoil", 1.0, 2.0)
        self.ask(self.caller_that_says('{"choice": "c1"}'), model=priced)
        self.assertAlmostEqual(self.guard.total_today(), (10 * 1.0 + 5 * 2.0) / 1_000_000)
        capped = SpendGuard(cap_usd=0.0, path=self.folder / "capped.json")
        with self.assertRaises(SpendCapReached):  # a refusal by the guard is not a fallback
            ask_main_slot(capped, RULE, rule_caller, build_candidates(readback()), readback())

    def test_a_fallback_starts_the_job_with_fallback_true(self):
        self.assertEqual(self.dream(caller=self.caller_that_says("not json"), max_jobs=1), 0)
        started = self.backend.ops("start_job")
        self.assertEqual(
            [(b["site"], b["chosen_by"], b["fallback"]) for b in started],
            [(SITE_A, "rule:first_job", True)],
        )
        self.assertIn("fallback yes", "\n".join(self.printed))

    def test_a_dream_with_no_site_starts_no_job_asks_no_model_and_ends_finished(self):
        # A dream started from Google or a bank alone (step BB): the reads that follow it
        # are the pickup's. The runner has nothing to do and says so by finishing.
        caller = self.caller_that_says('{"choice": "stop"}')
        self.assertEqual(self.dream(caller=caller, sites=[], max_jobs=1), 0)
        self.assertEqual(self.status(), "finished")
        self.assertEqual(self.asked, [])
        self.assertEqual(self.backend.ops("start_job"), [])
        self.assertIn("Dream status: finished", self.printed)

    def test_stop_ends_the_dream_as_stopped(self):
        self.assertEqual(self.dream(caller=self.caller_that_says('{"choice": "stop"}')), 0)
        self.assertEqual(self.status(), "stopped")
        self.assertEqual(self.mapped_sites, [])
        self.assertEqual(self.backend.ops("start_job"), [])
        self.assertIn("Dream status: stopped", self.printed)

    def test_what_the_main_slot_is_sent_holds_only_the_named_keys(self):
        self.results[SITE_A] = [mapped("blocked", "http_403")]
        self.assertEqual(self.dream(caller=self.caller_that_says('{"choice": "c1"}')), 0)
        self.assertEqual(len(self.asked), 2)  # asked before each of the two jobs
        job_keys = {"seq", "role", "site", "attempt", "state", "reason_code", "counts"}
        for _, messages, _, _ in self.asked:
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertEqual(messages[0]["content"], SLOT_SYSTEM_MESSAGE)
            self.assertTrue(all(set(m) == {"role", "content"} for m in messages))
            content = json.loads(messages[1]["content"])
            self.assertEqual(set(content), {"candidates", "jobs", "max_jobs"})
            for candidate in content["candidates"]:
                self.assertEqual(set(candidate), {"id", "role", "site", "attempt"})
            for job in content["jobs"]:
                self.assertEqual(set(job), job_keys)
                self.assertEqual(job["counts"], COUNTS)
            sent = json.dumps(messages)
            for hidden in (MARKER, "shop.invalid", "https://", "job_id", "summary", TOKEN, USER):
                self.assertNotIn(hidden, sent)
            for job in self.backend.dreams[self.dream_id]["jobs"]:
                self.assertNotIn(job["job_id"], sent)
        # The markers did reach the store, so the check above is not empty.
        stored = json.dumps(self.backend.stored)
        self.assertIn(MARKER, stored)
        self.assertIn("danger", stored)
        second = json.loads(self.asked[1][1][1]["content"])
        self.assertEqual(
            [(j["site"], j["state"], j["reason_code"]) for j in second["jobs"]],
            [(SITE_A, "blocked", "http_403")],
        )

    def test_the_system_message_is_the_briefs_text(self):
        self.assertEqual(
            SLOT_SYSTEM_MESSAGE,
            "You plan a dreaming phase. You are given the jobs that can run next and the jobs "
            "that have run. Pick one eligible job to run next. Prefer untried accounts before retries. Cover all eligible accounts before stopping.\n\n"
            'Reply with JSON only: {"choice": "<the id of one candidate>"} or {"choice": "stop"}.',
        )
        job = {"seq": 1, "job_id": "made-up-job-id", "counts": {"steps": 1, "note": MARKER}}
        sent = json.dumps(slot_messages([], {"jobs": [job], "max_jobs": 3}))
        self.assertNotIn(MARKER, sent)
        self.assertNotIn("job_id", sent)


class LoopTest(DreamCase):
    def test_two_sites_give_two_jobs_in_order_and_the_dream_ends_finished(self):
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])
        self.assertEqual(self.jobs(), [(1, SITE_A, 1, "done", None), (2, SITE_B, 1, "done", None)])
        self.assertEqual(self.status(), "finished")
        # Each job was finished with what the mapping returned.
        for body in self.backend.ops("finish_job"):
            self.assertEqual(
                (body["state"], body["reason_code"], body["counts"]), ("done", None, COUNTS)
            )
            self.assertEqual(body["trace_steps"], mapped().trace_steps)
            self.assertEqual(body["site_record"], {"summary": MARKER})
            self.assertNotIn("danger", body)  # a part with nothing in it is left out
        self.assertEqual(
            [body["op"] for body in self.backend.calls],
            ["open", "start_job", "finish_job", "start_job", "finish_job", "finish"],
        )
        opened = self.backend.ops("open")[0]
        self.assertEqual(
            (opened["user_id"], opened["sites"], opened["max_jobs"]), (USER, [SITE_A, SITE_B], 4)
        )
        self.assertEqual(
            [line for line in self.printed if line.startswith("Job ")],
            [
                f"Job {seq}: site_mapper {site}, attempt 1, chosen by rule:first_job, "
                "fallback no, done, steps 3, refused 1, page loads 2, model calls 4, "
                "timed out 0, tokens 100 in 50 out, cost $0.001000"
                for seq, site in ((1, SITE_A), (2, SITE_B))
            ],
        )
        self.assertIn("Dream status: finished", self.printed)

    def test_a_failed_site_gets_its_second_attempt_and_no_third(self):
        self.results[SITE_A] = [mapped("failed", "no_site_record")] * 3
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_A, SITE_B])
        self.assertEqual(
            self.jobs(),
            [
                (1, SITE_A, 1, "failed", "no_site_record"),
                (2, SITE_A, 2, "failed", "no_site_record"),
                (3, SITE_B, 1, "done", None),
            ],
        )
        self.assertNotIn("site_record", self.backend.ops("finish_job")[0])
        self.assertIn("failed (no_site_record)", "\n".join(self.printed))

    def test_a_blocked_site_is_not_tried_again_and_its_danger_is_stored(self):
        self.results[SITE_A] = [mapped("blocked", "http_403")]
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])
        self.assertEqual(self.jobs()[0], (1, SITE_A, 1, "blocked", "http_403"))
        self.assertEqual(self.backend.ops("finish_job")[0]["danger"][0]["kind"], "http_403")

    def test_the_job_ceiling_ends_the_dream(self):
        self.results[SITE_A] = [mapped("failed", "no_site_record")] * 2
        self.assertEqual(self.dream(max_jobs=1), 0)
        self.assertEqual(self.mapped_sites, [SITE_A])
        self.assertEqual(self.status(), "finished")

    def test_resume_after_a_clean_stop(self):
        self.assertEqual(self.dream(stop_after=1), 0)
        self.assertEqual(self.mapped_sites, [SITE_A])
        self.assertEqual(self.status(), "open")
        self.assertEqual(self.backend.ops("finish"), [])
        self.assertIn("Dream status: open", self.printed)

        self.assertEqual(self.dream(new=False), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])  # only the second site ran
        self.assertEqual(self.jobs(), [(1, SITE_A, 1, "done", None), (2, SITE_B, 1, "done", None)])
        self.assertEqual(self.status(), "finished")
        resumed = self.backend.ops("open")[1]
        self.assertEqual(set(resumed), {"op", "dream_id", "user_id"})  # no sites, no ceiling
        self.assertFalse(any("abandoned" in line for line in self.printed))

        # A third run starts nothing.
        calls = len(self.backend.calls)
        self.assertEqual(self.dream(new=False), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])
        self.assertEqual([b["op"] for b in self.backend.calls[calls:]], ["open"])
        self.assertIn("The dream is not open: it is finished.", self.printed)

    def test_resume_after_a_kill(self):
        self.results[SITE_B] = [KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.dream()
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])
        self.assertEqual(len(self.backend.ops("finish_job")), 1)  # no finish for the killed job
        self.assertEqual(self.jobs()[1], (2, SITE_B, 1, "running", None))
        self.assertEqual(self.status(), "open")

        self.assertEqual(self.dream(new=False), 0)
        self.assertIn("Jobs marked abandoned: 1", self.printed)
        # The second site ran again as attempt 2. The first site did not run again.
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B, SITE_B])
        self.assertEqual(
            self.jobs(),
            [
                (1, SITE_A, 1, "done", None),
                (2, SITE_B, 1, "abandoned", "process_ended"),
                (3, SITE_B, 2, "done", None),
            ],
        )
        self.assertEqual(self.status(), "finished")

    def test_a_mapping_job_that_raises_is_not_finished(self):
        self.results[SITE_A] = [RuntimeError("made-up worker failure")]
        with self.assertRaises(RuntimeError):
            self.dream()
        self.assertEqual(self.backend.ops("finish_job"), [])
        self.assertEqual(self.jobs(), [(1, SITE_A, 1, "running", None)])

    def test_finish_job_is_tried_again_when_the_connection_fails_once(self):
        self.backend.fail_finish_job = 1
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])  # the mapping is not run twice
        self.assertEqual(len(self.backend.ops("finish_job")), 3)  # one of them failed
        self.assertEqual(self.sleeps, [2.0])
        self.assertEqual(len(self.backend.stored), 2)  # each job ended once
        self.assertEqual(self.status(), "finished")

    def test_finish_job_is_tried_again_on_a_500_and_a_repeat_changes_nothing(self):
        self.backend.fail_finish_job, self.backend.fail_status = 2, 503
        self.assertEqual(self.dream(max_jobs=1), 0)
        self.assertEqual(self.sleeps, [2.0, 2.0])
        job_id = self.backend.dreams[self.dream_id]["jobs"][0]["job_id"]
        again = self.store.finish_job(job_id, "failed", "no_site_record", {})
        self.assertIs(again["repeat"], True)
        self.assertEqual(self.jobs(), [(1, SITE_A, 1, "done", None)])

    def test_three_failures_of_finish_job_end_the_run_with_exit_code_1(self):
        self.backend.fail_finish_job = 3
        self.assertEqual(self.dream(), 1)
        self.assertEqual(self.mapped_sites, [SITE_A])
        self.assertEqual(len(self.backend.ops("finish_job")), 3)
        self.assertEqual(self.sleeps, [2.0, 2.0])
        self.assertEqual(self.jobs(), [(1, SITE_A, 1, "running", None)])
        self.assertIn(
            "The dream endpoint replied 0: the connection failed (ConnectError)", self.printed
        )

    def test_no_other_op_is_tried_again_and_a_refusal_ends_the_run(self):
        self.backend.refuse_op = "start_job"
        self.assertEqual(self.dream(), 1)
        self.assertEqual(len(self.backend.ops("start_job")), 1)
        self.assertEqual(self.mapped_sites, [])
        self.assertEqual(self.sleeps, [])
        self.assertIn(
            "The dream endpoint replied 400: made-up refusal with <token redacted>", self.printed
        )

    def test_an_unknown_dream_is_reported_with_its_status(self):
        with self.assertRaises(DreamStoreError) as raised:
            self.store.state(str(uuid.uuid4()))
        self.assertEqual((raised.exception.status, raised.exception.text), (404, "unknown dream"))
        self.assertEqual(self.dream(new=False), 1)  # a resume of a dream that does not exist
        self.assertTrue(self.printed[0].startswith("The dream endpoint replied 400: "))

    def test_a_reached_spend_cap_starts_no_job_and_leaves_the_dream_open(self):
        capped = SpendGuard(cap_usd=0.0, path=self.folder / "capped.json")
        self.assertEqual(self.dream(guard=capped), 1)
        self.assertEqual(self.backend.ops("start_job"), [])
        self.assertEqual(self.mapped_sites, [])
        self.assertEqual(self.status(), "open")
        self.assertEqual(self.backend.ops("finish"), [])
        self.assertTrue(any("Daily spend cap reached" in line for line in self.printed))

    def test_the_dream_address_is_the_ingest_address_with_its_last_segment_replaced(self):
        expected = "https://x.example.co/functions/v1/dream"
        self.assertEqual(dream_url("https://x.example.co/functions/v1/ingest"), expected)
        self.assertEqual(dream_url("https://x.example.co/functions/v1/ingest/"), expected)


class ReaderJobTest(DreamCase):
    """Step F1: a site approved for a signed-in read gets an account_reader job."""

    def test_a_site_in_reader_sites_gets_the_reader_role_and_others_the_mapper_role(self):
        candidates = build_candidates({**readback(), "reader_sites": [SITE_B]})
        self.assertEqual(
            [(c["id"], c["role"], c["site"], c["attempt"]) for c in candidates],
            [("c1", "site_mapper", SITE_A, 1), ("c2", "account_reader", SITE_B, 1)],
        )
        self.assertTrue(all(set(c) == {"id", "role", "site", "attempt"} for c in candidates))

    def test_attempts_and_end_states_are_counted_per_site_and_role(self):
        # A mapper job on the site, done or failed twice, says nothing about its reader job.
        for jobs in ([(SITE_B, "done")], [(SITE_B, "failed"), (SITE_B, "failed")]):
            candidates = build_candidates({**readback(jobs=jobs), "reader_sites": [SITE_B]})
            self.assertEqual(
                [(c["role"], c["site"], c["attempt"]) for c in candidates],
                [("site_mapper", SITE_A, 1), ("account_reader", SITE_B, 1)],
            )
        earlier = readback(jobs=[(SITE_B, "failed")])
        earlier["jobs"][0].update(role="account_reader", reason_code="worker_no_result")
        candidates = build_candidates({**earlier, "reader_sites": [SITE_B]})
        self.assertEqual(candidates[1], {"id": "c2", "role": "account_reader", "site": SITE_B, "attempt": 2})
        earlier["jobs"][0]["state"] = "done"
        candidates = build_candidates({**earlier, "reader_sites": [SITE_B]})
        self.assertEqual([c["site"] for c in candidates], [SITE_A])

    def test_a_missing_reader_sites_behaves_as_empty(self):
        for extra in ({}, {"reader_sites": []}, {"reader_sites": None}, {"reader_sites": SITE_B}):
            candidates = build_candidates({**readback(), **extra})
            self.assertEqual([c["role"] for c in candidates], ["site_mapper", "site_mapper"], extra)
        # The loop: a backend that sends no reader_sites gets mapper jobs only.
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.mapped_sites, [SITE_A, SITE_B])
        self.assertEqual(self.read_sites, [])
        self.assertEqual([body["role"] for body in self.backend.ops("start_job")], ["site_mapper"] * 2)

    def test_a_reader_job_is_given_the_addresses_from_the_start_reply(self):
        self.backend.reader_sites = [SITE_B]
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.mapped_sites, [SITE_A])
        self.assertEqual(self.read_sites, [(SITE_B, READ_ADDRESSES, ALLOWED_HOSTS)])
        self.assertEqual(
            [(body["role"], body["site"]) for body in self.backend.ops("start_job")],
            [("site_mapper", SITE_A), ("account_reader", SITE_B)],
        )
        self.assertEqual(self.jobs()[1], (2, SITE_B, 1, "done", None))
        self.assertEqual(self.status(), "finished")
        stored = self.backend.stored[self.backend.dreams[self.dream_id]["jobs"][1]["job_id"]]
        self.assertEqual(set(stored), {"trace_steps"})  # no site record
        self.assertIn(f"Job 2: account_reader {SITE_B}, attempt 1", "\n".join(self.printed))

    def test_a_start_reply_without_usable_addresses_fails_the_job_and_opens_nothing(self):
        too_many = [f"{READ_ADDRESSES[0]}/{number}" for number in range(21)]
        for addresses in (None, [], "https://practicesoftwaretesting.com/account", too_many, [READ_ADDRESSES[0], 5]):
            self.setUp()
            self.backend.reader_sites = [SITE_B]
            self.backend.read_addresses = addresses
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0, addresses)
            self.assertEqual(self.read_sites, [], addresses)
            self.assertEqual(self.mapped_sites, [], addresses)
            self.assertEqual(self.jobs(), [(1, SITE_B, 1, "failed", "address_not_approved")])
            finish = self.backend.ops("finish_job")[0]
            self.assertEqual(finish["counts"]["steps"], 0)
            self.assertNotIn("trace_steps", finish)
            self.assertNotIn("site_record", finish)

    def test_the_kinds_of_the_pages_go_with_the_addresses(self):
        kinds = dict.fromkeys(READ_ADDRESSES, "orders")
        for given, read in ((kinds, 1), ({}, 0), ({READ_ADDRESSES[0]: "bank"}, 0), ("orders", 0), ({"https://x": "orders"}, 0)):
            self.setUp()
            self.backend.reader_sites = [SITE_B]
            self.backend.read_kinds = given
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0, given)
            self.assertEqual(len(self.read_sites), read, given)
            if read:
                self.assertEqual(self.read_sites[0][1].kinds, kinds)
            else:
                self.assertEqual(self.jobs(), [(1, SITE_B, 1, "failed", "address_not_approved")])

    def test_a_start_reply_without_a_profile_name_fails_the_job_and_opens_nothing(self):
        for name in (None, "", "persona-", "persona-" + "9C3D" * 8, PROFILE + "0", ["x"], 5,
                     "another-" + "9c3d" * 8, PROFILE + "\n"):  # fmt: skip
            self.setUp()
            self.backend.reader_sites = [SITE_B]
            self.backend.profile_name = name
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0, name)
            self.assertEqual(self.read_sites, [], name)
            self.assertEqual(self.mapped_sites, [], name)
            self.assertEqual(self.jobs(), [(1, SITE_B, 1, "failed", "no_kept_session")])
            finish = self.backend.ops("finish_job")[0]
            self.assertEqual(finish["counts"]["steps"], 0)
            self.assertNotIn("trace_steps", finish)

    def test_a_reader_job_is_given_the_profile_name_from_the_start_reply(self):
        self.backend.reader_sites = [SITE_B]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertEqual(self.read_profiles, [PROFILE])
        # The main slot is sent no profile name and no connection id.
        self.assertNotIn(PROFILE, "\n".join(self.printed))
        self.assertNotIn(CONNECTION, "\n".join(self.printed))

    def test_a_site_that_waits_for_a_sign_in_gets_no_job_of_either_role(self):
        earlier = readback()
        for reader_sites in ([], [SITE_B]):
            candidates = build_candidates(
                {**earlier, "reader_sites": reader_sites, "waiting_sites": [SITE_B]}
            )
            self.assertNotIn(SITE_B, [candidate["site"] for candidate in candidates])
            self.assertTrue(all(candidate["role"] == "site_mapper" for candidate in candidates))
        # A waiting_sites that is missing or is not a list of texts behaves as empty.
        for waiting in (None, SITE_B, [5], {}):
            candidates = build_candidates({**earlier, "waiting_sites": waiting})
            self.assertIn(SITE_B, [candidate["site"] for candidate in candidates], waiting)
        # The loop: the waiting site is neither read nor mapped, and one line names it.
        self.backend.waiting_sites = [SITE_B]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=2), 0)
        self.assertEqual((self.read_sites, self.mapped_sites), ([], []))
        self.assertEqual(self.backend.ops("start_job"), [])
        self.assertIn(f"Waiting for a sign-in at the welcome: {SITE_B}", self.printed)
        self.assertIn("Dream status: finished", self.printed)

    def test_no_waiting_line_is_printed_when_no_site_waits(self):
        self.backend.reader_sites = [SITE_B]
        self.backend.waiting_sites = []
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertFalse([line for line in self.printed if line.startswith("Waiting")])

    def test_a_start_reply_without_usable_hosts_fails_the_job_and_opens_nothing(self):
        for hosts in (None, "practicesoftwaretesting.com", ["*.com"]):
            self.setUp()
            self.backend.reader_sites = [SITE_B]
            self.backend.allowed_hosts = hosts
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0, hosts)
            self.assertEqual(self.read_sites, [], hosts)
            self.assertEqual(self.mapped_sites, [], hosts)
            self.assertEqual(self.jobs(), [(1, SITE_B, 1, "failed", "hosts_not_approved")])
            finish = self.backend.ops("finish_job")[0]
            self.assertEqual(finish["counts"]["steps"], 0)
            self.assertNotIn("trace_steps", finish)
            self.assertNotIn("site_record", finish)

    def test_the_main_slots_messages_hold_no_address_for_a_dream_with_a_reader_job(self):
        self.backend.reader_sites = [SITE_B]
        asked: list[list] = []

        def caller(model_id, messages, schema, schema_name):
            asked.append(messages)
            return rule_caller(model_id, messages, schema, schema_name)

        self.assertEqual(self.dream(sites=[SITE_B, SITE_A], caller=caller), 0)
        self.assertEqual(self.read_sites, [(SITE_B, READ_ADDRESSES, ALLOWED_HOSTS)])
        self.assertEqual(len(asked), 2)  # asked before the reader job and after it
        job_keys = {"seq", "role", "site", "attempt", "state", "reason_code", "counts"}
        for messages in asked:
            content = json.loads(messages[1]["content"])
            self.assertEqual(set(content), {"candidates", "jobs", "max_jobs"})
            for candidate in content["candidates"]:
                self.assertEqual(set(candidate), {"id", "role", "site", "attempt"})
            for job in content["jobs"]:
                self.assertEqual(set(job), job_keys)
            sent = json.dumps(messages)
            for hidden in ("https://", "http://", "/account", "invoices", "read_addresses", "reader_sites"):
                self.assertNotIn(hidden, sent)
        first, second = (json.loads(messages[1]["content"]) for messages in asked)
        self.assertEqual(first["candidates"][0]["role"], "account_reader")
        self.assertEqual(
            [(job["role"], job["site"], job["state"]) for job in second["jobs"]],
            [("account_reader", SITE_B, "done")],
        )


def purchase(number: int) -> dict:
    """A made-up purchase event, with a marker where a name and an address would be."""
    address = f"{READ_ADDRESSES[0]}/{MARKER}"
    return {
        "collector": "session", "type": "purchased", "occurred_at": "2026-11-03T00:00:00Z",
        "item_ref": f"order:{number:016x}", "raw_ref": address,
        "payload": {"name": f"{MARKER} item {number}", "quantity": 1, "price": "$ 1.00"},
    }  # fmt: skip


class ReaderEventsTest(DreamCase):
    """Step F2: a reading job's events go to finish_job, and three numbers are printed."""

    def setUp(self):
        super().setUp()
        self.backend.reader_sites = [SITE_B]
        self.read_events = [purchase(1), purchase(2), purchase(3)]

    def test_a_jobs_line_ends_with_the_writes_blocked_when_the_count_is_there(self):
        job = {
            "seq": 1, "role": "account_reader", "site": SITE_B, "attempt": 1,
            "chosen_by": "rule:first_job", "fallback": False, "state": "done", "reason_code": None,
            "counts": {**COUNTS, "pages_read": 2, "items_kept": 3, "items_dropped": 1},
        }  # fmt: skip
        without = job_line(job)
        self.assertTrue(without.endswith(", pages read 2, items kept 3, items dropped 1"), without)
        self.assertNotIn("writes blocked", without)
        for count in (0, 7):
            job["counts"]["writes_blocked"] = count
            self.assertEqual(job_line(job), f"{without}, writes blocked {count}")
        # A mapping job's line has no such part, and a count that is not a number is left out.
        self.assertNotIn("writes blocked", job_line({**job, "counts": dict(COUNTS)}))
        job["counts"]["writes_blocked"] = "7"
        self.assertEqual(job_line(job), without)

    def test_the_loop_sends_events_to_finish_job_and_prints_the_three_numbers(self):
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        finish = self.backend.ops("finish_job")[0]
        self.assertEqual(finish["events"], self.read_events)
        self.assertNotIn("site_record", finish)
        self.assertEqual(
            {name: finish["counts"][name] for name in ("pages_read", "items_kept", "items_dropped")},
            {"pages_read": 2, "items_kept": 3, "items_dropped": 1},
        )
        # The page block's count is among the names a job sends when it finishes.
        self.assertIn("writes_blocked", COUNT_NAMES)
        self.assertEqual(finish["counts"]["writes_blocked"], 4)
        printed = "\n".join(self.printed)
        self.assertIn(", pages read 2, items kept 3, items dropped 1, writes blocked 4", printed)
        self.assertIn("Events: received 3, inserted 3, duplicates 0", self.printed)
        self.assertLess(
            self.printed.index("Events: received 3, inserted 3, duplicates 0"),
            self.printed.index("Dream status: finished"),
        )
        # No item name, no date and no address is printed.
        for hidden in ("item 1", "2026-11-03", "https://", "/account", "order:"):
            self.assertNotIn(hidden, printed)

    def test_a_second_dream_stores_the_same_purchases_as_duplicates(self):
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.dream_id = str(uuid.uuid4())
        self.read_events = [purchase(1), purchase(2), purchase(3), purchase(4)]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertIn("Events: received 4, inserted 1, duplicates 3", self.printed)

    def test_no_events_are_left_out_and_the_line_gives_zeros(self):
        self.read_events = []
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertNotIn("events", self.backend.ops("finish_job")[0])
        self.assertIn("Events: received 0, inserted 0, duplicates 0", self.printed)

    def test_a_mapping_job_prints_no_events_line_and_its_line_is_as_before(self):
        self.backend.reader_sites = []
        self.assertEqual(self.dream(sites=[SITE_A], max_jobs=1), 0)
        printed = "\n".join(self.printed)
        self.assertNotIn("Events:", printed)
        self.assertNotIn("pages read", printed)
        self.assertTrue(self.printed[0].endswith("cost $0.001000"))

    def test_the_main_slot_is_sent_the_new_counts_as_numbers_and_nothing_from_an_event(self):
        asked: list[list] = []

        def caller(model_id, messages, schema, schema_name):
            asked.append(messages)
            return rule_caller(model_id, messages, schema, schema_name)

        self.assertEqual(self.dream(sites=[SITE_B, SITE_A], caller=caller), 0)
        second = json.loads(asked[1][1]["content"])
        counts = second["jobs"][0]["counts"]
        self.assertEqual((counts["pages_read"], counts["items_kept"], counts["items_dropped"]), (2, 3, 1))
        self.assertTrue(all(isinstance(value, (int, float)) for value in counts.values()))
        sent = json.dumps(asked)
        for hidden in (MARKER, "https://", "item_ref", "payload", "stored", "inserted", "order:"):
            self.assertNotIn(hidden, sent)


class Capture(io.StringIO):
    def reconfigure(self, **kwargs):  # the scripts call this on the real streams
        pass


def run_main(script, *arguments: str) -> tuple[int, str]:
    printed = Capture()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
        try:
            code = script.main(list(arguments))
        except SystemExit as stop:  # argparse refused the arguments
            code = stop.code
    return code, printed.getvalue()


class DreamScriptTest(DreamCase):
    def setUp(self):
        super().setUp()
        self.reads_with: list = []  # the browser each reading job was given
        self.backend.reader_sites = [OWN_A, OWN_B]
        for patch in (
            mock.patch.object(dream_script, "load_config", lambda: CONFIG),
            mock.patch.object(dream_script, "caller_for", return_value=self.pick),
            mock.patch.object(dream_script, "SpendGuard", lambda cap_usd: self.guard),
            mock.patch.object(dream_script, "DreamStore", self.make_store),
            mock.patch.object(
                dream_script,
                "run_agent_reading",
                lambda config, guard, models, site, addresses, hosts, profile_name, browser: self.reads_with.append(browser)
                or self.reading(site, addresses, hosts, profile_name),
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def pick(self, model_id, messages, schema, schema_name):
        self.assertEqual(model_id, "kimi-k3-1-pro")
        candidates = json.loads(messages[-1]["content"])["candidates"]
        selected = next((c for c in candidates if c["role"] == "account_reader"), candidates[0])
        reply = json.dumps({"choice": selected["id"]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                               usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5))

    def test_model_can_pick_an_eligible_reader_ahead_of_the_first_site(self):
        self.backend.reader_sites = [OWN_B]
        code, printed = self.main("--sites", f"{OWN_A},{OWN_B}", "--stop-after", "1")
        self.assertEqual(code, 0)
        self.assertEqual(self.read_sites, [(OWN_B, READ_ADDRESSES, ALLOWED_HOSTS)])
        self.assertIn("chosen by kimi-k3-1-pro, fallback no", printed)

    def test_a_job_reads_with_the_browser_of_its_site(self):
        with mock.patch.object(dream_script, "for_reading", lambda config: lambda site: f"the browser of {site}"):
            self.assertEqual(self.main("--sites", f"{OWN_A},{OWN_B}", "--stop-after", "1")[0], 0)
        self.assertEqual(self.reads_with, [f"the browser of {OWN_A}"])

    def test_a_site_that_is_not_from_a_password_file_is_not_read_and_starts_no_browser(self):
        dream_id = str(uuid.uuid4())
        for reader_sites in ([SITE_B], []):  # with a kept session, and without a record of the site
            self.backend.reader_sites = reader_sites
            self.backend.dreams.clear()
            self.make_store("https://backend.invalid/functions/v1/dream", TOKEN).open(dream_id, USER, [SITE_B], 2)
            code, printed = self.main("--dream", dream_id)
            self.assertEqual(code, 0)
            self.assertIn(f"{SITE_B}, attempt 1, chosen by kimi-k3-1-pro, fallback no, failed (site_not_read)", printed)
        self.assertEqual((self.read_sites, self.mapped_sites, self.reads_with), ([], [], []))

    def test_browser_use_named_without_its_key_starts_no_dream(self):
        with mock.patch.object(dream_script, "load_config", lambda: replace(CONFIG, signin_browser="browser-use")):
            self.assertEqual(self.main("--sites", OWN_A)[0], 1)
        self.assertEqual(self.backend.ops("open"), [])

    def make_store(self, url: str, token: str) -> DreamStore:
        self.assertEqual(url, "https://backend.invalid/functions/v1/dream")
        return DreamStore(url, token, post=self.backend.post, sleep=self.sleeps.append)

    def main(self, *arguments: str) -> tuple[int, str]:
        code, printed = run_main(dream_script, "--user", USER, *arguments)
        self.printed.append(printed)
        return code, printed

    def test_stop_after_then_resume_runs_each_site_once(self):
        code, printed = self.main("--sites", f"{OWN_A},{OWN_B}", "--stop-after", "1")
        self.assertEqual(code, 0)
        first_line = printed.splitlines()[0]
        self.assertTrue(first_line.startswith("Dream id: "))
        dream_id = first_line.removeprefix("Dream id: ")
        self.assertEqual(self.backend.ops("open")[0]["max_jobs"], 4)  # twice the number of sites
        self.assertEqual([site for site, *_ in self.read_sites], [OWN_A])
        self.assertEqual(self.backend.dreams[dream_id]["status"], "open")
        self.assertIn(
            f"Job 1: account_reader {OWN_A}, attempt 1, chosen by kimi-k3-1-pro, fallback no, done",
            printed,
        )
        self.assertIn("Dream status: open", printed)

        code, printed = self.main("--dream", dream_id)
        self.assertEqual(code, 0)
        self.assertEqual([site for site, *_ in self.read_sites], [OWN_A, OWN_B])
        self.assertEqual(self.backend.dreams[dream_id]["status"], "finished")
        self.assertIn(f"Job 2: account_reader {OWN_B}", printed)
        self.assertIn("Dream status: finished", printed)

        code, printed = self.main("--dream", dream_id)
        self.assertEqual(code, 0)
        self.assertEqual([site for site, *_ in self.read_sites], [OWN_A, OWN_B])
        self.assertEqual(len(self.backend.ops("start_job")), 2)

    def test_the_script_runs_a_reading_job_for_an_approved_site(self):
        self.backend.reader_sites = [OWN_B]
        code, printed = self.main("--sites", OWN_B, "--max-jobs", "1")
        self.assertEqual(code, 0)
        self.assertEqual(self.read_sites, [(OWN_B, READ_ADDRESSES, ALLOWED_HOSTS)])
        self.assertEqual(self.mapped_sites, [])
        self.assertIn(f"Job 1: account_reader {OWN_B}, attempt 1", printed)
        self.assertIn("Dream status: finished", printed)
        for hidden in ("https://", "/account"):
            self.assertNotIn(hidden, printed)

    def test_the_arguments_are_checked_before_anything_starts(self):
        for arguments in (
            (),  # a new dream needs --sites
            ("--sites", "no-such-site"),
            ("--sites", OWN_A, "--max-jobs", "0"),
            ("--sites", OWN_A, "--dream", str(uuid.uuid4())),
            ("--dream", "not-a-uuid"),
        ):
            code, _ = self.main(*arguments)
            self.assertEqual(code, 2, arguments)
        self.assertEqual(self.backend.calls, [])

    def test_the_script_prints_the_stopped_sites_after_the_jobs(self):
        self.backend.stops.add((USER, OWN_B))
        code, printed = self.main("--sites", f"{OWN_A},{OWN_B}")
        self.assertEqual(code, 0)
        self.assertEqual([site for site, *_ in self.read_sites], [OWN_A])  # the stopped site was not read
        lines = printed.splitlines()
        self.assertEqual(lines[-1], f"Stopped sites: {OWN_B}")
        self.assertEqual(lines[-3], "Dream status: finished")
        # With no stop there is no such line.
        self.backend.stops.clear()
        code, printed = self.main("--sites", OWN_A)
        self.assertNotIn("Stopped", printed)


def read_job(state: str, reason_code: str | None, events: tuple = ()) -> ReadingResult:
    """What a made-up reading job returns."""
    step = {
        "step": 1, "tool": "signin_open", "args_redacted": {"url": READ_ADDRESSES[0]},
        "url": READ_ADDRESSES[0], "allowed": True, "reason_code": None, "latency_ms": 1,
        "tokens_in": 0, "tokens_out": 0,
    }  # fmt: skip
    counts = {**COUNTS, "pages_read": 0, "items_kept": 0, "items_dropped": 0, "writes_blocked": 0}
    return ReadingResult(state, reason_code, counts, [step], events=list(events))


NO_RETRY_CODES = (
    "signin_rejected", "no_login_stored", "made_up_code", "page_block_lost", "page_block_not_set",
    "signin_error", "browser_not_restricted", "hosts_not_approved", None,
)  # fmt: skip


class StopsTest(DreamCase):
    """Step J: a stopped site is not read, and a reader job gets no blind second try."""

    def setUp(self):
        super().setUp()
        self.backend.reader_sites = [SITE_B]

    def reader_jobs(self, *jobs: tuple) -> dict:
        """A read-back whose jobs are account_reader jobs on the second site: (state, code)."""
        made = readback(jobs=[(SITE_B, state) for state, _ in jobs])
        for row, (_, code) in zip(made["jobs"], jobs):
            row.update(role="account_reader", reason_code=code)
        return {**made, "reader_sites": [SITE_B]}

    def candidates(self, made: dict) -> list[tuple]:
        return [(c["role"], c["site"], c["attempt"]) for c in build_candidates(made)]

    def test_a_stopped_site_is_never_a_candidate_for_the_reader(self):
        both = [("site_mapper", SITE_A, 1), ("account_reader", SITE_B, 1)]
        made = self.reader_jobs()
        self.assertEqual(self.candidates(made), both)
        self.assertEqual(
            self.candidates({**made, "stopped_sites": [SITE_B]}), [("site_mapper", SITE_A, 1)]
        )
        # A stop is about the signed-in read: the mapper job of a stopped site stays.
        self.assertEqual(self.candidates({**made, "stopped_sites": [SITE_A]}), both)
        # A missing key is an empty list, and so is anything that is not a list.
        for stopped in ([], None, SITE_B, {SITE_B: True}):
            self.assertEqual(self.candidates({**made, "stopped_sites": stopped}), both, stopped)
        # A stopped site is left out whatever its earlier job says.
        made = self.reader_jobs(("failed", "worker_no_result"))
        self.assertEqual(self.candidates(made)[1], ("account_reader", SITE_B, 2))
        self.assertEqual(
            self.candidates({**made, "stopped_sites": [SITE_B]}), [("site_mapper", SITE_A, 1)]
        )

    def test_a_second_reader_attempt_only_after_one_of_the_five_codes(self):
        self.assertEqual(
            READER_RETRY_CODES,
            {"worker_no_result", "reader_not_finished", "no_page_opened", "order_page_not_read",
             "extract_failed"},
        )  # fmt: skip
        for code in sorted(READER_RETRY_CODES):
            made = self.reader_jobs(("failed", code))
            self.assertEqual(self.candidates(made)[1:], [("account_reader", SITE_B, 2)], code)
            # And no third.
            made = self.reader_jobs(("failed", code), ("failed", code))
            self.assertEqual(self.candidates(made), [("site_mapper", SITE_A, 1)], code)
        for code in NO_RETRY_CODES:
            made = self.reader_jobs(("failed", code))
            self.assertEqual(self.candidates(made), [("site_mapper", SITE_A, 1)], code)
        # Only a job that ended failed: not one that was blocked, abandoned or done.
        for state, code in (
            ("blocked", "captcha"), ("blocked", "worker_no_result"),
            ("abandoned", "process_ended"), ("abandoned", "worker_no_result"), ("done", None),
        ):  # fmt: skip
            made = self.reader_jobs((state, code))
            self.assertEqual(self.candidates(made), [("site_mapper", SITE_A, 1)], (state, code))

    def test_a_mapper_job_keeps_its_rule_whatever_the_code(self):
        for code in ("no_site_record", "signin_rejected", "made_up_code", None):
            made = readback(jobs=[(SITE_A, "failed")])
            made["jobs"][0]["reason_code"] = code
            self.assertEqual(self.candidates(made)[0], ("site_mapper", SITE_A, 2), code)
        # Stopped or not, a site that is not approved for a signed-in read is mapped.
        made = {**readback(), "stopped_sites": [SITE_A, SITE_B]}
        self.assertEqual(
            self.candidates(made), [("site_mapper", SITE_A, 1), ("site_mapper", SITE_B, 1)]
        )

    def test_signin_rejected_no_login_stored_and_an_unknown_code_get_no_second_attempt(self):
        for code in ("signin_rejected", "no_login_stored", "made_up_code"):
            self.setUp()
            self.read_results = [read_job("failed", code)]
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=4), 0, code)
            self.assertEqual(self.jobs(), [(1, SITE_B, 1, "failed", code)])
            self.assertEqual(len(self.read_sites), 1, code)
            self.assertEqual(len(self.backend.ops("start_job")), 1, code)
            self.assertEqual(self.status(), "finished")

    def test_worker_no_result_gets_one_second_attempt(self):
        self.read_results = [read_job("failed", "worker_no_result")] * 3
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=4), 0)
        self.assertEqual(
            self.jobs(),
            [(1, SITE_B, 1, "failed", "worker_no_result"), (2, SITE_B, 2, "failed", "worker_no_result")],
        )
        self.assertEqual(len(self.read_sites), 2)
        self.assertEqual(self.status(), "finished")
        self.assertFalse(any(line.startswith("Stopped sites") for line in self.printed))

    def test_a_stopped_site_is_skipped_although_its_earlier_jobs_are_in_another_dream(self):
        self.read_results = [read_job("failed", "signin_rejected")]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=4), 0)
        self.assertEqual(self.backend.stops, {(USER, SITE_B)})
        self.assertEqual(len(self.read_sites), 1)
        self.assertEqual(self.printed[-1], f"Stopped sites: {SITE_B}")

        # A new dream holds no job for the site, and the site is still not read.
        first, self.dream_id = self.dream_id, str(uuid.uuid4())
        self.printed.clear()
        self.assertEqual(self.dream(), 0)
        self.assertEqual(self.backend.dreams[self.dream_id]["jobs"][0]["site"], SITE_A)
        self.assertEqual(self.jobs(), [(1, SITE_A, 1, "done", None)])
        self.assertEqual(len(self.read_sites), 1)
        self.assertEqual(self.mapped_sites, [SITE_A])
        self.assertEqual(
            [body["role"] for body in self.backend.ops("start_job") if body["dream_id"] != first],
            ["site_mapper"],
        )
        self.assertEqual(self.status(), "finished")
        self.assertEqual(self.printed[-2:], ["  " + job_line(self.backend.dreams[self.dream_id]["jobs"][0]), f"Stopped sites: {SITE_B}"])

        # A stop for another user does not stop this one, and a cleared stop is gone.
        self.assertEqual(self.store.clear_stop(USER, SITE_B, "founder"), 1)
        self.backend.stops.add(("99999999-2222-4333-8444-555555555555", SITE_B))
        self.dream_id = str(uuid.uuid4())
        self.printed.clear()
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertEqual(len(self.read_sites), 2)
        self.assertFalse(any(line.startswith("Stopped sites") for line in self.printed))

    def test_the_line_names_every_stopped_site_and_is_left_out_when_there_is_none(self):
        self.backend.reader_sites = []
        self.assertEqual(self.dream(), 0)
        self.assertFalse(any("Stopped" in line for line in self.printed))
        self.backend.stops = {(USER, SITE_B), (USER, SITE_A)}
        self.dream_id = str(uuid.uuid4())
        self.printed.clear()
        self.assertEqual(self.dream(stop_after=1), 0)
        self.assertEqual(self.printed[-1], f"Stopped sites: {SITE_A}, {SITE_B}")
        # A backend that sends no stopped_sites: no line.
        self.backend.sends_stops = False
        self.dream_id = str(uuid.uuid4())
        self.printed.clear()
        self.assertEqual(self.dream(), 0)
        self.assertFalse(any("Stopped" in line for line in self.printed))

    def test_finish_carries_no_events_for_a_job_that_had_no_guard(self):
        for code in ("page_block_lost", "page_block_not_set"):
            self.setUp()
            # Even a job that wrongly returned events: none is sent.
            self.read_results = [read_job("failed", code, (purchase(1), purchase(2)))]
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=4), 0, code)
            finish, = self.backend.ops("finish_job")
            self.assertNotIn("events", finish)
            self.assertEqual((finish["state"], finish["reason_code"]), ("failed", code))
            self.assertEqual(len(finish["trace_steps"]), 1)  # the trace rows stay
            self.assertEqual(self.jobs(), [(1, SITE_B, 1, "failed", code)])  # and no second try
            self.assertEqual(self.backend.purchases, set())
            self.assertIn("Events: received 0, inserted 0, duplicates 0", self.printed)
            self.assertEqual(self.printed[-1], f"Stopped sites: {SITE_B}")
        # Any other code sends them as before.
        self.setUp()
        self.read_results = [read_job("failed", "extract_failed", (purchase(1),))]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertEqual(self.backend.ops("finish_job")[0]["events"], [purchase(1)])

    def test_a_blocked_job_that_kept_nothing_sends_no_events(self):
        # A blocked walk whose page block was lost returns no events: none is sent.
        self.read_results = [read_job("blocked", "captcha", ())]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=4), 0)
        finish, = self.backend.ops("finish_job")
        self.assertNotIn("events", finish)
        self.assertEqual((finish["state"], finish["reason_code"]), ("blocked", "captcha"))
        self.assertEqual(len(finish["trace_steps"]), 1)  # the trace rows stay
        self.assertEqual(self.backend.purchases, set())
        self.assertIn("Events: received 0, inserted 0, duplicates 0", self.printed)

    def test_the_word_for_what_kernel_did_not_confirm_is_printed_after_the_job_line(self):
        job = read_job("failed", "browser_not_restricted", ())
        job.detail = "proxy (default)"
        self.read_results = [job]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        line = "Kernel did not confirm: proxy (default)"
        self.assertEqual(self.printed.count(line), 1)
        before = self.printed[self.printed.index(line) - 1]
        self.assertTrue(before.startswith("Job 1: account_reader"), before)
        self.assertIn("failed (browser_not_restricted)", before)
        # A job with no word prints no such line.
        self.setUp()
        self.read_results = [read_job("failed", "browser_not_restricted", ())]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertFalse(any(text.startswith("Kernel did not confirm") for text in self.printed))

    def test_which_way_the_page_block_was_not_set_is_printed_after_the_job_line(self):
        """Step R. One reason code has two causes: the block could not be set, or a tab
        already showed a web page. The job's fixed word says which."""
        for word in ("tab", "block"):
            self.setUp()
            job = read_job("failed", "page_block_not_set", ())
            job.detail = word
            self.read_results = [job]
            self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0, word)
            line = f"Page block not set: {word}"
            self.assertEqual(self.printed.count(line), 1, word)
            before = self.printed[self.printed.index(line) - 1]
            self.assertIn("failed (page_block_not_set)", before)
            self.assertFalse(any(text.startswith("Kernel did not confirm") for text in self.printed))
            self.assertEqual(self.printed[-1], f"Stopped sites: {SITE_B}")  # still a stop
        # A job with no word prints no such line, and another code's word keeps its own line.
        self.setUp()
        self.read_results = [read_job("failed", "page_block_not_set", ())]
        self.assertEqual(self.dream(sites=[SITE_B], max_jobs=1), 0)
        self.assertFalse(any(text.startswith("Page block not set") for text in self.printed))

    def test_the_fake_backend_follows_the_contract(self):
        started = self.store.open(self.dream_id, USER, [SITE_B], 4)
        self.assertEqual(started["stopped_sites"], [])
        job_id = self.store.start_job(self.dream_id, "account_reader", SITE_B, RULE.id, False)["job_id"]
        with self.assertRaises(DreamStoreError) as raised:
            self.store.finish_job(job_id, "failed", "page_block_lost", {}, events=[purchase(1)])
        self.assertEqual(raised.exception.status, 400)
        after = self.store.finish_job(job_id, "failed", "page_block_lost", {})
        self.assertEqual(after["stopped_sites"], [SITE_B])
        with self.assertRaises(DreamStoreError) as raised:
            self.store.start_job(self.dream_id, "account_reader", SITE_B, RULE.id, False)
        self.assertEqual((raised.exception.status, raised.exception.text), (400, "this site is stopped"))


class ClearStopTest(DreamCase):
    """Step J: a founder clears a stop with scripts/clear_stop.py."""

    def setUp(self):
        super().setUp()
        for patch in (
            mock.patch.object(clear_stop_script, "load_config", lambda: CONFIG),
            mock.patch.object(clear_stop_script, "DreamStore", self.make_store),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def make_store(self, url: str, token: str) -> DreamStore:
        self.assertEqual(url, "https://backend.invalid/functions/v1/dream")
        return DreamStore(url, token, post=self.backend.post, sleep=self.sleeps.append)

    def main(self, *arguments: str) -> tuple[int, str]:
        code, printed = run_main(clear_stop_script, *arguments)
        self.printed.append(printed)
        return code, printed

    def test_the_store_sends_the_op_and_returns_the_number(self):
        self.backend.stops.add((USER, SITE_B))
        self.assertEqual(self.store.clear_stop(USER, SITE_B, "founder"), 1)
        self.assertEqual(
            self.backend.calls,
            [{"op": "clear_stop", "user_id": USER, "site": SITE_B, "cleared_by": "founder"}],
        )
        self.assertEqual(self.backend.stops, set())
        self.assertEqual(self.store.clear_stop(USER, SITE_B, "founder"), 0)

    def test_a_reply_without_the_number_is_an_error(self):
        for reply in ('{"cleared": "1"}', '{"cleared": true}', '{"jobs": []}', "[1]", "not JSON"):
            store = DreamStore("https://backend.invalid/dream", TOKEN, post=lambda *_: (200, reply))
            with self.assertRaises(DreamStoreError) as raised:
                store.clear_stop(USER, SITE_B, "founder")
            self.assertEqual(
                (raised.exception.status, raised.exception.text),
                (200, "the reply holds no cleared count"),
                reply,
            )

    def test_a_refusal_is_not_tried_again_and_shows_no_token(self):
        self.backend.refuse_op = "clear_stop"
        with self.assertRaises(DreamStoreError) as raised:
            self.store.clear_stop(USER, SITE_B, "founder")
        self.assertEqual(raised.exception.text, "made-up refusal with <token redacted>")
        self.assertEqual((len(self.backend.calls), self.sleeps), (1, []))

    def test_the_script_clears_as_founder_and_prints_the_one_line(self):
        self.backend.stops.add((USER, SITE_B))
        code, printed = self.main("--user", USER, "--site", SITE_B)
        self.assertEqual((code, printed), (0, "Cleared: 1\n"))
        self.assertEqual(
            self.backend.calls,
            [{"op": "clear_stop", "user_id": USER, "site": SITE_B, "cleared_by": "founder"}],
        )
        code, printed = self.main("--user", USER, "--site", SITE_B)
        self.assertEqual((code, printed), (0, "Cleared: 0\n"))

    def test_the_scripts_arguments_are_checked_before_any_call(self):
        for arguments in (
            (),
            ("--user", USER),
            ("--site", SITE_B),
            ("--user", "not-a-uuid", "--site", SITE_B),
            ("--user", USER, "--site", "no-such-site"),
        ):
            code, _ = self.main(*arguments)
            self.assertEqual(code, 2, arguments)
        self.assertEqual(self.backend.calls, [])

    def test_a_refusal_ends_the_script_with_exit_code_1(self):
        self.backend.refuse_op = "clear_stop"
        code, printed = self.main("--user", USER, "--site", SITE_B)
        self.assertEqual(code, 1)
        self.assertEqual(
            printed, "The dream endpoint replied 400: made-up refusal with <token redacted>\n"
        )
        self.assertNotIn("Cleared", printed)


def worker_run(result: dict | None) -> WorkerRun:
    return WorkerRun(result, "the end of the worker's output", 4, 1, 100, 50, 0.001)


def worker_result(status: str = "ok", **changes) -> dict:
    """What a made-up worker run wrote."""
    result = {
        "status": status,
        "reason": "",
        "site_record": {
            "summary": "A made-up shop.",
            "signin_url": f"{SITE_A_URL}login",
            "account_map": {"register": f"{SITE_A_URL}register"},
            "forbidden_patterns": ["checkout"],
            "agent_policy_quote": None,
        },
        "trace_steps": [
            {
                "step": 1, "tool": "navigate", "args_redacted": {"url": SITE_A_URL}, "url": "",
                "allowed": True, "reason_code": None, "latency_ms": 5, "tokens_in": 60,
                "tokens_out": 30, "extra": "dropped",
            },
            {
                "step": 2, "tool": "click", "args_redacted": {"role": "button", "name": "Buy"},
                "url": SITE_A_URL, "allowed": False, "reason_code": "button_not_listed",
                "latency_ms": 1, "tokens_in": 40, "tokens_out": 20,
            },
        ],
        "danger": [],
        "counts": {"steps": 2, "page_loads": 1, "clicks_allowed": 0, "clicks_refused": 1},
    }  # fmt: skip
    result.update(changes)
    return result


class MappingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        self.models = load_models(environ={})
        self.model = self.models.model_for("site_mapper").id
        self.day = date(2001, 2, 3)

    def map(self, result: dict | None) -> MappingResult:
        def fake_run(config, guard, models, role, site, start_url):
            self.assertEqual((role, site, start_url), ("site_mapper", SITE_A, SITE_A_URL))
            return worker_run(result)

        return run_mapping(CONFIG, self.guard, self.models, SITE_A, today=self.day, run=fake_run)

    def test_a_good_run_is_done_with_a_stamped_record_and_a_model_on_every_step(self):
        job = self.map(worker_result())
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(job.site_record["agent_policy_checked_at"], "2001-02-03")
        self.assertEqual(job.site_record["collector_order"], ["session"])
        self.assertEqual([row["model"] for row in job.trace_steps], [self.model, self.model])
        self.assertEqual(
            [row["reason_code"] for row in job.trace_steps], [None, "button_not_listed"]
        )
        self.assertNotIn("extra", job.trace_steps[0])
        self.assertEqual(
            job.counts,
            {
                "steps": 2, "refused_steps": 1, "page_loads": 1, "model_calls": 4,
                "model_timeouts": 1, "tokens_in": 100, "tokens_out": 50, "cost_usd": 0.001,
            },
        )  # fmt: skip
        self.assertEqual(job.danger, [])

    def test_each_row_of_the_state_table(self):
        job = self.map(worker_result(site_record={"summary": "x"}))
        self.assertEqual(
            (job.state, job.reason_code, job.site_record), ("failed", "record_not_valid", None)
        )
        self.assertTrue(job.problems)
        on_http = worker_result()
        on_http["site_record"]["signin_url"] = "http://ecommerce-playground.lambdatest.io/login"
        self.assertEqual(self.map(on_http).reason_code, "record_not_valid")

        danger = [{"kind": "http_403", "detail": {"status": 403}, "extra": 1}]
        job = self.map(worker_result("blocked", reason="http_403", site_record=None, danger=danger))
        self.assertEqual(
            (job.state, job.reason_code, job.site_record), ("blocked", "http_403", None)
        )
        self.assertEqual(job.danger, [{"kind": "http_403", "detail": {"status": 403}}])

        job = self.map(None)
        self.assertEqual((job.state, job.reason_code), ("failed", "worker_no_result"))
        self.assertEqual((job.trace_steps, job.danger, job.site_record), ([], [], None))
        self.assertEqual(job.log_tail, "the end of the worker's output")
        self.assertEqual(job.counts["model_calls"], 4)

        job = self.map(worker_result("failed", reason="3 refused steps in a row", site_record=None))
        self.assertEqual(
            (job.state, job.reason_code, job.site_record), ("failed", "no_site_record", None)
        )
        self.assertEqual(len(job.trace_steps), 2)


class SiteScriptTest(unittest.TestCase):
    def run_site(self, result: dict | None) -> tuple[int, str, list[dict]]:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        bodies: list[dict] = []

        def fake_send(url, token, body):
            self.assertEqual((url, token), (CONFIG.ingest_url, TOKEN))
            bodies.append(body)
            return 200, '{"site_record":"proposed"}'

        def fake_mapping(config, guard, models, site):
            # The real function, with the worker run replaced by a made-up one.
            return run_mapping(
                config, guard, models, site, run=lambda *arguments: worker_run(result)
            )

        with (
            mock.patch.object(site_script, "load_config", lambda: CONFIG),
            mock.patch.object(site_script, "SpendGuard", lambda cap_usd: guard),
            mock.patch.object(site_script, "run_mapping", fake_mapping),
            mock.patch("persona.ingest.send", fake_send),
        ):
            code, printed = run_main(site_script, "--site", SITE_A)
        self.assertNotIn(TOKEN, printed)
        return code, printed, bodies

    def test_it_sends_the_same_body_as_before(self):
        code, printed, bodies = self.run_site(worker_result())
        self.assertEqual(code, 0)
        (body,) = bodies
        # No danger rows, so no danger part.
        self.assertEqual(set(body), {"site", "run_id", "trace_steps", "site_record"})
        self.assertEqual(body["site"], SITE_A)
        self.assertEqual(str(uuid.UUID(body["run_id"])), body["run_id"])
        model = load_models(environ={}).model_for("site_mapper").id
        self.assertEqual(
            body["trace_steps"][1],
            {
                "step": 2, "tool": "click", "args_redacted": {"role": "button", "name": "Buy"},
                "url": SITE_A_URL, "allowed": False, "reason_code": "button_not_listed",
                "latency_ms": 1, "tokens_in": 40, "tokens_out": 20, "model": model,
            },
        )  # fmt: skip
        self.assertEqual(body["trace_steps"][0]["model"], model)
        self.assertEqual(
            body["site_record"],
            {
                **worker_result()["site_record"],
                "agent_policy_checked_at": date.today().isoformat(),
                "collector_order": ["session"],
            },
        )
        lines = printed.splitlines()
        for line in (
            f"Role: site_mapper, model: {model}",
            f"Site: {SITE_A} ({SITE_A_URL})",
            f"Run id: {body['run_id']}",
            "Starting the browser, the model gateway and the worker...",
            "Status: ok",
            "Steps: 2, page loads: 1, clicks allowed: 0, clicks refused: 1",
            "Refused steps: 1 (button_not_listed 1)",
            "Model calls: 4, timed out: 1, tokens: 100 in, 50 out",
            "Cost of this run: $0.001000",
            'Ingest replied 200: {"site_record":"proposed"}',
            "Stored site record:",
        ):
            self.assertIn(line, lines)

    def test_a_blocked_run_sends_the_danger_rows_and_no_record(self):
        danger = [{"kind": "http_403", "detail": {"status": 403}}]
        code, printed, bodies = self.run_site(
            worker_result("blocked", reason="http_403", site_record=None, danger=danger)
        )
        self.assertEqual(code, 1)
        self.assertEqual(set(bodies[0]), {"site", "run_id", "trace_steps", "danger"})
        self.assertEqual(bodies[0]["danger"], danger)
        self.assertIn("Status: blocked (http_403)", printed)
        self.assertIn('Blocked: http_403 {"status": 403}', printed)

    def test_a_record_that_fails_validation_is_not_sent(self):
        code, printed, bodies = self.run_site(worker_result(site_record={"summary": "x"}))
        self.assertEqual(code, 1)
        self.assertEqual(set(bodies[0]), {"site", "run_id", "trace_steps"})
        self.assertIn("The site record failed validation and was not sent:", printed)

    def test_no_result_stores_nothing(self):
        code, printed, bodies = self.run_site(None)
        self.assertEqual((code, bodies), (1, []))
        self.assertIn("The worker wrote no result. End of its output:", printed)
        self.assertIn("Status: failed (the worker wrote no result)", printed)
        self.assertIn("Nothing to store.", printed)


if __name__ == "__main__":
    unittest.main()
