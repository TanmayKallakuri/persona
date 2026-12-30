"""The sorting of a stored password file's sites (step CK), with made-up sites and no network."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import site_sort
from persona.config import Config
from persona.dream_store import DreamStoreError
from persona.gateway import ModelCallTimeout
from persona.models import load_models
from persona.spend import SpendGuard
from scripts import sort_sites

USER = "6b0f7f0e-27c5-4a53-8f3c-0c5a1a0c6a11"
MODELS = load_models(environ={})
MODEL = MODELS.model_for(sort_sites.ROLE)


class Backend:
    """What the dream endpoint does with saved_sites_sort: batches of two, three tries."""

    def __init__(self, *sites):
        self.tries = dict.fromkeys(sites, 0)
        self.picks: dict[str, str] = {}
        self.calls = 0

    def saved_sites_sort(self, user_id, shown, read, other):
        assert user_id == USER
        self.calls += 1
        for site in shown:
            self.picks[site] = "read" if site in read else "other" if site in other else "never"
        left = sorted((site for site, tries in self.tries.items() if site not in self.picks and tries < 3), key=self.tries.get)
        for site in left[:2]:
            self.tries[site] += 1
        return left[:2]


class SortTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(5.0, Path(folder.name) / "spend.json")
        self.asked: list[tuple] = []
        self.lines: list[str] = []

    def sort(self, store, answers, guard=None):
        def caller(*asked):
            self.asked.append(asked)
            answer = answers(json.loads(asked[1][1]["content"]))
            if isinstance(answer, BaseException):
                raise answer
            text = answer if isinstance(answer, str) else json.dumps(answer)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=200),
            )

        return site_sort.sort_stored(store, USER, guard or self.guard, MODEL, caller, self.lines.append)

    def test_every_stored_site_is_sorted_through_the_spend_guard_and_none_is_printed(self):
        store = Backend("hulu.com", "bank.example", "forum.example")
        groups = {"hulu.com": "read", "bank.example": "never", "forum.example": "other"}

        def answer(sites):
            return {name: [site for site in sites if groups[site] == name] for name in ("read", "never", "other")}

        self.assertEqual(self.sort(store, answer), 0)
        self.assertEqual(store.picks, groups)
        model_id, messages, schema, schema_name = self.asked[0]
        self.assertEqual((model_id, schema, schema_name), (MODEL.id, site_sort.SCHEMA, site_sort.SCHEMA_NAME))
        # The domains and nothing else.
        self.assertEqual(messages, [{"role": "system", "content": site_sort.INSTRUCTIONS}, {"role": "user", "content": json.dumps(["hulu.com", "bank.example"])}])
        self.assertAlmostEqual(self.guard.total_today(), 2 * MODEL.cost_usd(1000, 200))
        self.assertEqual(self.lines[-1], "Sites sorted: 3. Calls with no answer that can be used: 0.")
        self.assertNotIn("hulu", " ".join(self.lines))

    def test_a_site_in_two_groups_or_in_none_is_never_and_one_nobody_sent_is_left_out(self):
        reply = {"read": ["hulu.com", "made-up.example", "twice.example", "hulu.com"], "never": ["twice.example"], "other": []}
        sites = ["hulu.com", "twice.example", "left-out.example"]
        self.assertEqual(site_sort.read_reply(json.dumps(reply), sites), {"read": ["hulu.com"], "other": []})
        for text in (None, "not json", "[]", '{"read": ["hulu.com"]}', '{"read": 1, "never": [], "other": []}', '{"read": [["a"]], "never": [], "other": []}'):
            self.assertIsNone(site_sort.read_reply(text, sites), text)

    def test_a_call_that_fails_costs_only_its_own_sites_a_second_try(self):
        store = Backend("a.example", "b.example", "c.example")
        failures = [ModelCallTimeout("a.example"), "not json"]

        def answer(sites):
            return failures.pop(0) if failures else {"read": sites, "never": [], "other": []}

        self.assertEqual(self.sort(store, answer), 0)
        self.assertEqual(store.picks, dict.fromkeys(("a.example", "b.example", "c.example"), "read"))
        self.assertEqual(self.lines[-1], "Sites sorted: 3. Calls with no answer that can be used: 2.")

    def test_a_model_that_never_answers_is_asked_three_times_for_a_site(self):
        self.assertEqual(self.sort(Backend("a.example"), lambda sites: RuntimeError("a.example")), 1)
        self.assertEqual(len(self.asked), 3)
        self.assertNotIn("a.example", " ".join(self.lines))

    def test_the_days_cap_stops_it_before_a_site_counts_as_shown(self):
        store = Backend("a.example")
        self.assertEqual(self.sort(store, lambda sites: {}, SpendGuard(0.0, self.guard.path)), 1)
        self.assertEqual((store.calls, self.asked), (0, []))
        # Reached on the way: what was answered is kept.
        store = Backend("a.example", "b.example", "c.example")
        cheap = SpendGuard(MODEL.cost_usd(1000, 200) / 2, self.guard.path)
        self.assertEqual(self.sort(store, lambda sites: {"read": sites, "never": [], "other": []}, cheap), 1)
        self.assertEqual(sorted(store.picks), ["a.example", "b.example"])
        self.assertIn("The day's spend cap was reached: the sorting stopped there.", self.lines)


class ScriptTest(unittest.TestCase):
    def test_it_sorts_for_the_one_user_with_a_private_model_and_the_days_cap(self):
        self.assertIn(sort_sites.ROLE, MODELS.private_only_roles)
        config = Config(tinfoil_api_key="t", kernel_api_key="k", ingest_url="https://made-up.invalid/functions/v1/ingest", ingest_token="i")
        given: list[tuple] = []

        def sort(*args):
            given.append(args)
            return 0

        with (
            mock.patch.object(sort_sites, "load_config", lambda: config),
            mock.patch.object(sort_sites, "caller_for", lambda provider, config: provider.name),
        ):
            self.assertEqual(sort_sites.main(["--user", USER], sort=sort), 0)
            ((store, user, guard, model, caller),) = given
            self.assertEqual((user, guard.cap_usd, model, caller), (USER, config.daily_cap_usd, MODEL, MODEL.provider))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(sort_sites.main(["--user", USER], sort=mock.Mock(side_effect=DreamStoreError(503, "hulu.com"))), 1)
            self.assertEqual(out.getvalue(), "The sorting stopped: the dream endpoint replied 503.\n")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            sort_sites.main(["--user", "not a user"])


if __name__ == "__main__":
    unittest.main()
