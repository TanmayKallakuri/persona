"""Step J: scripts/traits.py with fakes. No network, no model. Step AV: the notes the
chat kept are made events first, and a note is an item like the rest."""

import contextlib
import dataclasses
import importlib.util
import io
import json
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona.config import Config
from persona.gateway import MODEL_CALL_TIMEOUT_SECONDS, ModelCallTimeout
from persona.models import load_models
from persona.persona_store import PersonaStoreError
from persona.pickup import READS
from persona.spend import SpendGuard
from persona.traits import INTERESTS_MESSAGE, JOIN_SCHEMA_NAME, JOINED_VERSION, SUBJECTS_MESSAGE, SYSTEM_MESSAGE

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script("traits")

USER = "11111111-1111-1111-1111-111111111111"
TZ = "America/Los_Angeles"
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", "made-up-token")
MODEL = load_models(environ={}).model_for("trait_maker")  # what models.toml names
MODEL_ID = MODEL.id
MAKER = f"model:{MODEL_ID}"
PAGE = 200

# Made-up searches. None of their words, subjects or brands may be printed.
SEARCHES = [
    {"id": "id-0", "words": "zorblat lantern", "month": "2026-01", "slot": "night", "label": None},
    {"id": "id-1", "words": "zorblat lantern small", "month": "2026-01", "slot": "night", "label": None},
    {"id": "id-2", "words": "quibblex lantern", "month": "2026-02", "slot": "night", "label": None},
    {"id": "id-3", "words": "private matter", "month": "2026-02", "slot": "night", "label": None},
    {"id": "id-4", "words": "something odd", "month": "2026-03", "slot": "night", "label": None},
]
NEVER_PRINTED = (
    "zorblat", "quibblex", "lantern", "camping", "private", "secret", "odd", "id-0", "desk", "lamps",
    "night", "weekend",
)  # fmt: skip


def many(n: int, label=None, words: str = "zorblat lantern") -> list[dict]:
    return [
        {"id": f"id-{i}", "words": f"{words} {i}", "month": "2026-01", "slot": "weekend_day", "label": label}
        for i in range(n)
    ]


def stored(subject: str = "camping lanterns", brand: str | None = None) -> dict:
    return {"state": "labelled", "subject": subject, "brand": brand}


def lines_of(messages: list) -> list[tuple[int, str]]:
    """The searches in the user message, as their numbers and words."""
    found = []
    for line in messages[-1]["content"].split("\n"):
        number, _, words = line.partition(": ")
        found.append((int(number), words))
    return found


def answer_by_words(call_number: int, messages: list) -> str:
    """A reply made from the words: private is sensitive, odd is skipped, a desk search
    is about desk lamps and every other one about camping lanterns."""
    labels = []
    for i, words in lines_of(messages):
        if "odd" in words:
            continue
        brand = next((b for b in ("zorblat", "quibblex") if b in words.split(" ")), None)
        labels.append(
            {
                "i": i,
                "subject": "secret subject" if "private" in words else "desk lamps" if "desk" in words else "camping lanterns",
                "brand": brand,
                "sensitive": "private" in words,
            }
        )
    return json.dumps({"labels": labels})


class FakeStore:
    def __init__(self, searches=SEARCHES, fail_at=None, left_out=2, orders=0, notes=(0, 0), joined=None):
        self.calls: list[tuple] = []
        self.noted: list[tuple] = []  # the notes calls, kept apart from the calls after them
        self.kept_notes = notes  # how many notes the user holds, and how many this call makes events
        self.searches = searches  # the items the backend hands out: searches and purchases
        self.fail_at = fail_at
        self.left_out = left_out
        self.orders = orders
        self.joined = joined or {}  # the joined labels stored on an earlier run, by id

    def _do(self, name, *args):
        self.calls.append((name, *args))
        if name == self.fail_at:
            raise PersonaStoreError(403, "made-up-error-text")

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]

    def notes(self, user_id):
        self.noted.append(("notes", user_id, len(self.calls)))
        if self.fail_at == "notes":
            raise PersonaStoreError(403, "made-up-error-text")
        return {"notes": self.kept_notes[0], "made": self.kept_notes[1]}

    def inputs(self, user_id, tz, maker, version, page):
        self._do("inputs", user_id, tz, maker, version, page)
        if not isinstance(self.searches, list):
            return {"items": self.searches, "page": page, "pages": 1, "total": 0}
        items = self.searches
        if version == JOINED_VERSION:
            items = [{**item, "label": self.joined.get(item["id"])} for item in items]
        return {
            "items": items[page * PAGE : (page + 1) * PAGE],
            "page": page,
            "pages": (len(self.searches) + PAGE - 1) // PAGE,
            "total": len(self.searches),
        }

    def labels(self, user_id, maker, version, labels):
        self._do("labels", user_id, maker, version, labels)
        return {"stored": len(labels)}

    def publish(self, user_id, tz, maker, version, traits):
        self._do("publish", user_id, tz, maker, version, traits)
        return {
            "maker": maker,
            "counted": 6,
            "stored": len(traits),
            "searches": sum(1 for item in self.searches if item.get("kind") != "purchased"),
            "purchases": sum(1 for item in self.searches if item.get("kind") == "purchased"),
            "orders": self.orders,
            "left_out": self.left_out,
        }


class Models:
    """The real models.toml, with the roles asked for kept."""

    def __init__(self, roles: list):
        self._models = load_models(environ={})
        self._roles = roles

    def model_for(self, role):
        self._roles.append(("model", role))
        return self._models.model_for(role)

    def provider_for(self, role):
        self._roles.append(("provider", role))
        return self._models.provider_for(role)


class ScriptCase(unittest.TestCase):
    def run_script(self, store, answer=answer_by_words, argv=("--user", USER, "--tz", TZ), config=CONFIG, interests=()):
        """Run main with the store, the model caller and the spend file replaced. answer
        is a function of the call's number and messages, a text, or an error to raise, for
        the label calls. interests is what the joining call answers, or its error."""
        self.asked: list[tuple] = []
        self.joining: list[tuple] = []
        self.roles: list[tuple] = []
        self.caps: list[float] = []
        self.limits: set[int] = set()  # the seconds a label call was given
        self.join_limits: set[int] = set()

        def caller(seconds, model_id, messages, schema, schema_name):
            (self.join_limits if schema_name == JOIN_SCHEMA_NAME else self.limits).add(seconds)
            if schema_name == JOIN_SCHEMA_NAME:
                self.joining.append((model_id, messages))
                content = interests if isinstance(interests, (str, BaseException)) else json.dumps({"interests": list(interests)})
            else:
                self.asked.append((model_id, messages))
                content = answer(len(self.asked), messages) if callable(answer) else answer
            if isinstance(content, BaseException):
                raise content
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                usage=SimpleNamespace(prompt_tokens=2000, completion_tokens=500),
            )

        def guard(cap_usd):
            self.caps.append(cap_usd)
            return SpendGuard(cap_usd=cap_usd, path=self.spend_path)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.spend_path = Path(folder.name) / "spend.json"
        out, err = io.StringIO(), io.StringIO()
        out.reconfigure = err.reconfigure = lambda **_: None
        with (
            mock.patch.object(script, "load_config", lambda: config),
            mock.patch.object(script, "load_models", lambda: Models(self.roles)),
            mock.patch.object(script, "caller_for", lambda provider, config, seconds: partial(caller, seconds)),
            mock.patch.object(script, "PersonaStore", lambda url, token: store),
            mock.patch.object(script, "SpendGuard", guard),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = script.main(list(argv))
        self.assertEqual(err.getvalue(), "")
        # A run starts with the notes line (step AV). It is kept here, and the tests read
        # what the run printed after it.
        self.notes_line, printed = "", out.getvalue()
        if printed.startswith("Notes: "):
            self.notes_line, _, printed = printed.partition("\n")
        return code, printed


class TraitsScriptTest(ScriptCase):
    def test_the_five_lines_exactly_and_the_calls_in_order(self):
        store = FakeStore()
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(
            printed.splitlines(),
            [
                "Read: 5 searches and 0 purchases, already labelled: 0",
                "Labelled now: 3 in 1 calls, sensitive: 1, not labelled: 1",
                "Subject traits: 1, brand traits: 1",
                "Published: 6 counted and 2 labelled traits from 5 searches and 0 purchases in 0 orders, 2 left out",
                f"Model: {MODEL_ID}, tokens 2000 in 500 out, cost ${MODEL.cost_usd(2000, 500):.6f}",
            ],
        )
        self.assertEqual(store.names(), ["inputs", "labels", "publish"])
        self.assertEqual(store.calls[0], ("inputs", USER, TZ, MAKER, 3, 0))
        self.assertEqual(
            store.calls[1],
            (
                "labels",
                USER,
                MAKER,
                3,
                [
                    {"id": "id-0", "state": "labelled", "subject": "camping lanterns", "brand": "zorblat"},
                    {"id": "id-1", "state": "labelled", "subject": "camping lanterns", "brand": "zorblat"},
                    {"id": "id-2", "state": "labelled", "subject": "camping lanterns", "brand": "quibblex"},
                    # Nothing about a sensitive search is stored but the fact that it is one.
                    {"id": "id-3", "state": "sensitive", "subject": None, "brand": None},
                    # The reply did not label this one.
                    {"id": "id-4", "state": "unknown", "subject": None, "brand": None},
                ],
            ),
        )
        _, user, tz, maker, version, traits = store.calls[2]
        self.assertEqual((user, tz, maker, version), (USER, TZ, MAKER, 3))
        self.assertEqual(
            [(t["name"], t["evidence"]) for t in traits],
            [
                ("interest:camping lanterns", ["id-2", "id-1", "id-0"]),
                ("brand:zorblat", ["id-1", "id-0"]),
            ],
        )
        self.assertEqual([model_id for model_id, _ in self.asked], [MODEL_ID])
        # The call was priced by the spend guard.
        self.assertGreater(SpendGuard(path=self.spend_path).total_today(), 0)

    def test_the_notes_are_made_events_before_anything_is_read_and_only_counts_are_printed(self):
        store = FakeStore(notes=(7, 2))
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(self.notes_line, "Notes: 7 kept, 2 made events now")
        self.assertEqual(len(printed.splitlines()), 5)
        # One call, for the user, before the first page was asked for.
        self.assertEqual(store.noted, [("notes", USER, 0)])
        self.assertEqual(store.names(), ["inputs", "labels", "publish"])

    def test_a_notes_reply_with_no_counts_prints_zeros(self):
        store = FakeStore(notes=("seven", None))
        self.assertEqual(self.run_script(store)[0], 0)
        self.assertEqual(self.notes_line, "Notes: 0 kept, 0 made events now")

    def test_when_the_notes_call_is_refused_nothing_is_read_and_no_model_is_called(self):
        store = FakeStore(fail_at="notes")
        code, printed = self.run_script(store)
        self.assertEqual((code, printed), (1, "The backend refused the call: 403\n"))
        self.assertEqual((store.calls, self.asked), ([], []))

    def test_notes_and_items_looked_at_are_labelled_with_the_rest_and_a_note_is_cited(self):
        """The backend hands the notes out first, the sensitive one leading. Each goes to
        the model as a line that says what it is, and its id stands behind the trait."""
        items = [
            {"id": "id-20", "kind": "said", "words": "private matter of the person", "month": "2026-03",
             "slot": None, "sitting": None, "label": None},
            {"id": "id-21", "kind": "said", "words": "The person collects every zorblat lantern", "month": "2026-03",
             "slot": None, "sitting": None, "label": None},
            dict(SEARCHES[0], kind="searched"),
            dict(SEARCHES[2], kind="searched"),
            {"id": "id-22", "kind": "viewed", "words": "quibblex lantern, large", "month": "2026-03",
             "slot": None, "sitting": None, "label": None},
        ]  # fmt: skip
        store = FakeStore(searches=items, notes=(2, 2))
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.asked[0][1][-1]["content"].splitlines(),
            [
                "0: said: private matter of the person",
                "1: said: The person collects every zorblat lantern",
                "2: zorblat lantern",
                "3: quibblex lantern",
                "4: viewed: quibblex lantern, large",
            ],
        )
        # The note the model marked sensitive is labelled like the rest, with its own subject.
        self.assertEqual([entry["state"] for entry in store.calls[1][4]], ["labelled"] * 5)
        self.assertEqual(store.calls[1][4][0]["subject"], "secret subject")
        traits = {t["name"]: t for t in store.calls[-1][5]}
        # The note first, then the other items newest first.
        self.assertEqual(traits["interest:camping lanterns"]["evidence"], ["id-21", "id-22", "id-2", "id-0"])
        self.assertEqual(traits["brand:zorblat"]["evidence"], ["id-21", "id-0"])
        for word in NEVER_PRINTED + ("collects", "matter", "said", "viewed", "id-2"):
            self.assertNotIn(word, (self.notes_line + printed).lower())

    def test_a_note_stored_as_sensitive_is_labelled_again_and_a_search_stored_so_is_not(self):
        """Labels stored before notes were let into traits: the note goes to the model
        again, the search stays out."""
        marked = {"state": "sensitive", "subject": None, "brand": None}
        items = [
            {"id": "id-20", "kind": "said", "words": "The person wants a zorblat lantern", "month": "2026-03",
             "slot": None, "sitting": None, "label": marked},
            {**SEARCHES[0], "kind": "searched", "label": marked},
            {**SEARCHES[2], "kind": "searched", "label": stored("camping lanterns")},
        ]  # fmt: skip
        store = FakeStore(searches=items, notes=(1, 0))
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        ((_, messages),) = self.asked
        self.assertEqual(messages[-1]["content"].splitlines(), ["0: said: The person wants a zorblat lantern"])
        self.assertEqual(
            store.calls[1][4], [{"id": "id-20", "state": "labelled", "subject": "camping lanterns", "brand": "zorblat"}]
        )
        self.assertIn("Labelled now: 1 in 1 calls, sensitive: 0, not labelled: 0", printed)

    def test_what_the_person_did_is_joined_with_what_they_bought_and_only_counts_are_printed(self):
        items = [
            {"id": "id-0", "kind": "purchased", "words": "zorblat mat", "month": "2026-01", "slot": None, "sitting": None, "label": None},
            {"id": "id-1", "kind": "calendar", "words": "zorblat class", "month": "2026-02", "slot": None, "sitting": None, "label": None},
            {"id": "id-2", "kind": "calendar", "words": "zorblat class", "month": "2026-03", "slot": None, "sitting": None, "label": None},
            {"id": "id-3", "kind": "calendar", "words": "quibblex", "month": "2026-03", "slot": None, "sitting": None, "label": None},
        ]
        subjects = ["camping mats", "camping", "camping", "no topic"]
        store = FakeStore(searches=items)
        code, printed = self.run_script(
            store,
            answer=json.dumps({"labels": [{"i": i, "subject": s, "brand": None, "sensitive": False} for i, s in enumerate(subjects)]}),
            interests=[{"interest": "camping", "subjects": ["camping", "camping mats"], "sensitive": False}],
        )
        self.assertEqual(code, 0)
        ((_, messages),) = self.joining
        self.assertNotIn("no topic", messages[-1]["content"])
        (publish,) = [call for call in store.calls if call[0] == "publish"]
        (trait,) = publish[-1]
        self.assertEqual((trait["name"], sorted(trait["evidence"])), ("interest:camping", ["id-0", "id-1", "id-2"]))
        self.assertIn("Of the 3, from the calendar: 3\n", printed)
        self.assertIn("Interests with the calendar behind them: 1, 1 of them with something else too\n", printed)
        for word in NEVER_PRINTED:
            self.assertNotIn(word, printed)

    def test_the_role_used_is_trait_maker(self):
        self.run_script(FakeStore())
        self.assertEqual(self.roles, [("model", "trait_maker"), ("provider", "trait_maker")])

    def test_the_spend_guard_is_built_with_the_days_cap_from_the_config(self):
        self.run_script(FakeStore(), config=dataclasses.replace(CONFIG, daily_cap_usd=0.75))
        self.assertEqual(self.caps, [0.75])
        # Every label call goes through that guard: at its cap, none is made.
        store = FakeStore()
        code, printed = self.run_script(store, config=dataclasses.replace(CONFIG, daily_cap_usd=0.0))
        self.assertEqual((code, self.asked), (1, []))
        self.assertEqual(printed.splitlines()[-1], "Labelling failed: label_call_failed")
        self.assertEqual(store.names(), ["inputs"])

    def test_the_tz_value_goes_to_inputs_and_to_publish(self):
        store = FakeStore()
        code, _ = self.run_script(store, argv=("--user", USER, "--tz", "Europe/Vienna"))
        self.assertEqual(code, 0)
        self.assertEqual(store.calls[0], ("inputs", USER, "Europe/Vienna", MAKER, 3, 0))
        self.assertEqual(store.calls[-1][:5], ("publish", USER, "Europe/Vienna", MAKER, 3))

    def test_paging_reads_every_page(self):
        store = FakeStore(searches=many(450, stored()))
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(store.names(), ["inputs", "inputs", "inputs", "publish"])
        self.assertEqual([call[5] for call in store.calls[:3]], [0, 1, 2])
        self.assertEqual(printed.splitlines()[0], "Read: 450 searches and 0 purchases, already labelled: 450")
        self.assertEqual(self.asked, [])
        # The one trait holds searches of every page, newest first.
        (trait,) = store.calls[-1][5]
        self.assertEqual(trait["value"]["searches"], 450)
        self.assertEqual(trait["evidence"][:2], ["id-449", "id-448"])

    def test_searches_that_carry_a_label_are_not_sent_to_a_model_again(self):
        searches = [
            {**SEARCHES[0], "label": stored("camping lanterns", "zorblat")},
            {**SEARCHES[1], "label": None},
            {**SEARCHES[2], "label": {"state": "unknown", "subject": None, "brand": None}},
            {**SEARCHES[3], "label": {"state": "sensitive", "subject": None, "brand": None}},
            {"id": "id-5", "words": "zorblat lantern large", "month": "2026-03", "label": None},
            {"id": "id-6", "words": "zorblat lantern red", "month": "2026-03"},
        ]
        store = FakeStore(searches=searches)
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(
            printed.splitlines()[:3],
            [
                "Read: 6 searches and 0 purchases, already labelled: 2",
                "Labelled now: 4 in 1 calls, sensitive: 0, not labelled: 0",
                "Subject traits: 1, brand traits: 1",
            ],
        )
        # The one stored as unknown is asked again with the ones that carry no label.
        ((_, messages),) = self.asked
        self.assertEqual(
            lines_of(messages),
            [
                (0, "zorblat lantern small"), (1, "quibblex lantern"), (2, "zorblat lantern large"),
                (3, "zorblat lantern red"),
            ],
        )  # fmt: skip
        self.assertEqual([label["id"] for label in store.calls[1][4]], ["id-1", "id-2", "id-5", "id-6"])
        # The stored label and the new ones make one trait together.
        traits = store.calls[-1][5]
        self.assertEqual(
            [(t["name"], t["evidence"]) for t in traits],
            [
                ("interest:camping lanterns", ["id-6", "id-5", "id-2", "id-1", "id-0"]),
                ("brand:zorblat", ["id-6", "id-5", "id-1", "id-0"]),
            ],
        )

    def test_a_stored_label_that_does_not_fit_the_rule_is_made_again(self):
        searches = many(3, {"state": "labelled", "subject": "one two three four", "brand": None})
        searches += [{"id": "id-9", "words": "zorblat lantern 9", "label": {"state": "made up"}}]
        store = FakeStore(searches=searches)
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(printed.splitlines()[0], "Read: 4 searches and 0 purchases, already labelled: 0")
        self.assertEqual(len(store.calls[1][4]), 4)

    def test_165_searches_make_5_calls_of_40_at_most(self):
        store = FakeStore(searches=many(165))
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual([len(lines_of(messages)) for _, messages in self.asked], [40, 40, 40, 40, 5])
        self.assertEqual(store.names(), ["inputs"] + ["labels"] * 5 + ["publish"])
        self.assertEqual([len(call[4]) for call in store.calls[1:6]], [40, 40, 40, 40, 5])
        # Each chunk's labels are stored before the next call is made.
        self.assertEqual(store.calls[2][4][0]["id"], "id-40")
        self.assertEqual(
            printed.splitlines(),
            [
                "Read: 165 searches and 0 purchases, already labelled: 0",
                "Labelled now: 165 in 5 calls, sensitive: 0, not labelled: 0",
                "Subject traits: 1, brand traits: 1",
                "Published: 6 counted and 2 labelled traits from 165 searches and 0 purchases in 0 orders, 2 left out",
                f"Model: {MODEL_ID}, tokens 10000 in 2500 out, cost ${MODEL.cost_usd(10000, 2500):.6f}",
            ],
        )
        self.assertAlmostEqual(SpendGuard(path=self.spend_path).total_today(), MODEL.cost_usd(10000, 2500))

    def test_no_searches_make_no_call_and_an_empty_list_is_still_published(self):
        store = FakeStore(searches=[], left_out=0)
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(self.asked, [])
        self.assertEqual(store.calls, [("inputs", USER, TZ, MAKER, 3, 0), ("publish", USER, TZ, MAKER, 3, [])])
        self.assertEqual(
            printed.splitlines(),
            [
                "Read: 0 searches and 0 purchases, already labelled: 0",
                "Labelled now: 0 in 0 calls, sensitive: 0, not labelled: 0",
                "Subject traits: 0, brand traits: 0",
                "Published: 6 counted and 0 labelled traits from 0 searches and 0 purchases in 0 orders, 0 left out",
                f"Model: {MODEL_ID}, tokens 0 in 0 out, cost $0.000000",
            ],
        )

    def test_the_second_chunks_messages_hold_the_subjects_line_and_the_first_chunks_do_not(self):
        # 30 searches about one subject, then 10 about another, then a second chunk.
        searches = many(30) + many(60, words="desk thing")[30:]
        store = FakeStore(searches=searches)
        code, _ = self.run_script(store)
        self.assertEqual(code, 0)
        first, second = (messages for _, messages in self.asked)
        self.assertEqual([m["role"] for m in first], ["system", "user"])
        self.assertEqual([m["role"] for m in second], ["system", "system", "user"])
        self.assertEqual(second[0]["content"], SYSTEM_MESSAGE)
        self.assertEqual(
            second[1]["content"],
            "Subjects already used for this person. Reuse one when it fits: camping lanterns; desk lamps",
        )
        for _, messages in self.asked:
            self.assertEqual(messages[0], {"role": "system", "content": SYSTEM_MESSAGE})
            self.assertNotIn(SUBJECTS_MESSAGE, messages[0]["content"] + messages[-1]["content"])

    def test_no_keyword_id_or_slot_of_another_search_is_in_the_subjects_line(self):
        searches = many(100)
        searches[0]["label"] = stored("garden hoses", "quibblex")
        store = FakeStore(searches=searches)
        code, _ = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.asked), 3)
        for _, messages in self.asked[1:]:
            self.assertEqual(
                messages[1]["content"], SUBJECTS_MESSAGE + "camping lanterns; garden hoses"
            )
            for word in ("zorblat", "quibblex", "id-", "weekend", "2026", "0", "1"):
                self.assertNotIn(word, messages[1]["content"])

    def test_subjects_of_stored_labels_are_in_use_from_the_first_call_most_used_first(self):
        searches = (
            many(2, stored("  Garden   HOSES "))
            + many(5, stored("desk lamps"))[2:]
            + many(6, {"state": "sensitive", "subject": None, "brand": None})[5:]
            + many(8)[6:]
        )
        store = FakeStore(searches=searches)
        code, _ = self.run_script(store)
        self.assertEqual(code, 0)
        ((_, messages),) = self.asked
        self.assertEqual(messages[1], {"role": "system", "content": SUBJECTS_MESSAGE + "desk lamps; garden hoses"})

    def test_a_call_has_longer_than_a_workers_call_and_three_fit_in_the_time_of_the_read(self):
        # The first dream on Kimi, 27 December 2026: 40 items were not labelled within 75 seconds.
        self.run_script(FakeStore())
        (limit,) = self.limits
        self.assertGreater(limit, MODEL_CALL_TIMEOUT_SECONDS)
        (seconds,) = [seconds for name, _, _, _, seconds in READS if name == "traits"]
        self.assertLess(3 * limit, seconds)

    def test_the_joining_call_has_longer_and_fits_beside_two_label_calls_at_their_limit(self):
        # The first read of a calendar brings many more subjects than any run before it.
        self.run_script(FakeStore(searches=[*many(3), {**many(1, words="desk")[0], "id": "id-9"}]))
        (limit,), (joining,) = self.limits, self.join_limits
        self.assertGreater(joining, limit)
        (seconds,) = [seconds for name, _, _, _, seconds in READS if name == "traits"]
        self.assertLess(2 * limit + joining, seconds)

    def test_a_failed_third_chunk_leaves_two_labels_calls_made_and_no_publish(self):
        for failure, label_code in (
            (ModelCallTimeout(), "label_timeout"),
            ("zorblat is not json", "label_reply_not_valid"),
            (RuntimeError("made-up zorblat"), "label_call_failed"),
        ):

            def answer(number, messages):
                return failure if number == 3 else answer_by_words(number, messages)

            store = FakeStore(searches=many(165))
            code, printed = self.run_script(store, answer)
            self.assertEqual(code, 1)
            self.assertEqual(
                printed.splitlines(),
                ["Read: 165 searches and 0 purchases, already labelled: 0", f"Labelling failed: {label_code}"],
            )
            self.assertEqual(len(self.asked), 3)
            self.assertEqual(store.names(), ["inputs", "labels", "labels"])
            self.assertEqual(sum(len(call[4]) for call in store.calls[1:]), 80)

    def coverage_run(self, odd: int, private: int = 10):
        """100 searches: odd of them get no label, private of them are sensitive."""
        searches = many(100)
        for search in searches[:odd]:
            search["words"] = "something odd"
        for search in searches[-private:]:
            search["words"] = "private matter"
        store = FakeStore(searches=searches)
        code, printed = self.run_script(store)
        return store, code, printed.splitlines()

    def test_coverage_of_79_in_100_does_not_publish(self):
        store, code, lines = self.coverage_run(odd=21)
        self.assertEqual(code, 1)
        self.assertEqual(
            lines,
            [
                "Read: 100 searches and 0 purchases, already labelled: 0",
                "Labelled now: 69 in 3 calls, sensitive: 10, not labelled: 21",
                "Not published: labels cover 79 of 100 searches and purchases",
            ],
        )
        # What was labelled is stored all the same.
        self.assertEqual(store.names(), ["inputs", "labels", "labels", "labels"])

    def test_coverage_of_80_in_100_publishes(self):
        store, code, lines = self.coverage_run(odd=20)
        self.assertEqual(code, 0)
        self.assertEqual(lines[1], "Labelled now: 70 in 3 calls, sensitive: 10, not labelled: 20")
        self.assertEqual(lines[2], "Subject traits: 1, brand traits: 1")
        self.assertEqual(len(lines), 5)
        self.assertEqual(store.names(), ["inputs", "labels", "labels", "labels", "publish"])
        (interest, brand) = store.calls[-1][5]
        self.assertEqual(interest["value"]["searches"], 70)

    def test_stored_labels_count_towards_the_coverage_and_unknown_ones_are_asked_again(self):
        unknown = {"state": "unknown", "subject": None, "brand": None}
        # The model gives nothing usable again: the two stay unknown and are stored so.
        nothing = json.dumps({"labels": []})
        store = FakeStore(searches=many(4, stored()) + many(5, unknown)[4:])
        code, printed = self.run_script(store, answer=nothing)
        self.assertEqual(code, 0)
        self.assertEqual(printed.splitlines()[1], "Labelled now: 0 in 1 calls, sensitive: 0, not labelled: 1")
        store = FakeStore(searches=many(3, stored()) + many(5, unknown)[3:])
        code, printed = self.run_script(store, answer=nothing)
        self.assertEqual(code, 1)
        self.assertEqual(
            printed.splitlines(),
            [
                "Read: 5 searches and 0 purchases, already labelled: 3",
                "Labelled now: 0 in 1 calls, sensitive: 0, not labelled: 2",
                "Not published: labels cover 3 of 5 searches and purchases",
            ],
        )
        self.assertEqual(store.names(), ["inputs", "labels"])

    def test_a_chunk_that_came_back_unlabelled_is_labelled_on_the_next_run(self):
        # One bad reply left most of the items unknown, and nothing could be published.
        unknown = {"state": "unknown", "subject": None, "brand": None}
        store = FakeStore(searches=many(2, stored()) + many(8, unknown)[2:])
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(
            printed.splitlines()[:2],
            [
                "Read: 8 searches and 0 purchases, already labelled: 2",
                "Labelled now: 6 in 1 calls, sensitive: 0, not labelled: 0",
            ],
        )
        self.assertEqual(store.names(), ["inputs", "labels", "publish"])

    def test_a_left_out_object_is_printed_as_its_sum(self):
        store = FakeStore(left_out={"sensitive": 1, "unknown": 1, "unlabelled": 3})
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        self.assertEqual(
            printed.splitlines()[3],
            "Published: 6 counted and 2 labelled traits from 5 searches and 0 purchases in 0 orders, 5 left out",
        )

    def test_nothing_from_the_searches_is_printed(self):
        mixed = many(90) + many(100, words="desk thing")[90:]
        mixed[0]["label"] = stored("garden hoses", "quibblex")
        for store, answer in (
            (FakeStore(), answer_by_words),
            (FakeStore(searches=mixed), answer_by_words),
            (FakeStore(), "zorblat is not json"),
            (FakeStore(searches=[dict(SEARCHES[4])]), answer_by_words),
            (FakeStore(fail_at="labels"), answer_by_words),
            (FakeStore(fail_at="publish"), answer_by_words),
        ):
            _, printed = self.run_script(store, answer)
            self.assertTrue(printed)
            for word in NEVER_PRINTED:
                self.assertNotIn(word, printed.lower())

    def test_a_backend_error_prints_its_status_and_exits_1(self):
        for fail_at, lines_before in (("inputs", 0), ("labels", 1), ("publish", 3)):
            store = FakeStore(fail_at=fail_at)
            code, printed = self.run_script(store)
            self.assertEqual(code, 1, fail_at)
            lines = printed.splitlines()
            self.assertEqual(len(lines), lines_before + 1, fail_at)
            self.assertEqual(lines[-1], "The backend refused the call: 403")
            self.assertNotIn("made-up-error-text", printed)
            self.assertEqual(store.calls[-1][0], fail_at)

    def test_purchases_are_labelled_with_the_searches_and_counted_in_what_is_printed(self):
        items = [dict(item, kind="searched") for item in SEARCHES[:3]] + [
            {"id": "id-7", "kind": "purchased", "words": "zorblat lantern, large", "month": "2026-03",
             "slot": None, "sitting": None, "label": None},
            {"id": "id-8", "kind": "purchased", "words": "quibblex lantern", "month": "2026-03",
             "slot": None, "sitting": None, "label": {"state": "labelled", "subject": "camping lanterns", "brand": None}},
        ]  # fmt: skip
        store = FakeStore(searches=items, left_out=0, orders=2)
        code, printed = self.run_script(store)
        self.assertEqual(code, 0)
        lines = printed.splitlines()
        self.assertEqual(lines[0], "Read: 3 searches and 2 purchases, already labelled: 1")
        self.assertEqual(lines[1], "Labelled now: 4 in 1 calls, sensitive: 0, not labelled: 0")
        self.assertEqual(lines[3], "Published: 6 counted and 2 labelled traits from 3 searches and 2 purchases in 2 orders, 0 left out")
        # The purchase with no label went to the model as one line, its name.
        self.assertEqual(self.asked[0][1][-1]["content"].splitlines()[-1], "3: zorblat lantern, large")
        stored = store.calls[1][4]
        self.assertEqual([entry["id"] for entry in stored], ["id-0", "id-1", "id-2", "id-7"])
        traits = {t["name"]: t for t in store.calls[2][5]}
        self.assertEqual(
            (traits["interest:camping lanterns"]["value"]["searches"], traits["interest:camping lanterns"]["value"]["purchases"]),
            (3, 2),
        )
        self.assertEqual(traits["brand:zorblat"]["evidence"], ["id-7", "id-1", "id-0"])
        for line in lines:
            self.assertNotIn("lantern", line.lower())

    def test_a_reply_with_no_list_of_searches_is_a_backend_error(self):
        no_id = [{"words": "zorblat lantern", "month": "2026-01"}]
        for searches in ("text", ["text"], no_id):
            store = FakeStore(searches=searches)
            code, printed = self.run_script(store)
            self.assertEqual(code, 1)
            self.assertEqual(printed.splitlines(), ["The backend refused the call: 200"])
            self.assertEqual(self.asked, [])
            self.assertEqual(store.names(), ["inputs"])


class JoiningTest(ScriptCase):
    """The second question to the same model: which subjects one broader interest explains."""

    ITEMS = [
        {"id": "id-0", "kind": "purchased", "words": "zorblat lantern", "month": "2026-01", "label": stored()},
        {"id": "id-1", "kind": "searched", "words": "tent pegs", "month": "2026-02", "label": stored("tent pegs")},
        {"id": "id-2", "kind": "viewed", "words": "a small stove", "month": "2026-03", "label": stored("camp stoves")},
        {"id": "id-3", "kind": "searched", "words": "desk lamp", "month": "2026-03", "label": stored("desk lamps")},
        {"id": "id-4", "kind": "searched", "words": "private", "month": "2026-03", "label": {"state": "sensitive"}},
    ]
    CAMPING = {"interest": "camping", "subjects": ["camping lanterns", "tent pegs", "camp stoves"], "sensitive": False}
    JOINED = {
        "id-0": stored("camping"), "id-1": stored("camping"), "id-2": stored("camping"),
        "id-3": stored("desk lamps"), "id-4": {"state": "sensitive"},
    }  # fmt: skip

    def test_items_of_three_sources_stand_behind_one_interest_and_the_first_labels_stay(self):
        store = FakeStore(searches=self.ITEMS)
        code, printed = self.run_script(store, interests=[self.CAMPING])
        self.assertEqual(code, 0)
        self.assertEqual(self.asked, [])  # every item had its first label
        ((model_id, messages),) = self.joining
        self.assertEqual(model_id, MODEL_ID)
        # The model is sent subjects and counts: no item's words, no id and nothing sensitive.
        self.assertEqual(
            messages[-1]["content"].splitlines(),
            ["camp stoves: 1", "camping lanterns: 1", "desk lamps: 1", "tent pegs: 1"],
        )
        self.assertEqual([(c[0], c[3 if c[0] == "labels" else 4]) for c in store.calls],
                         [("inputs", 3), ("inputs", 103), ("labels", 103), ("publish", 103)])  # fmt: skip
        self.assertEqual({e["id"]: e["subject"] or e["state"] for e in store.calls[2][4]},
                         {"id-0": "camping", "id-1": "camping", "id-2": "camping", "id-3": "desk lamps", "id-4": "sensitive"})  # fmt: skip
        ((name, evidence),) = [(t["name"], t["evidence"]) for t in store.calls[-1][5]]
        self.assertEqual((name, evidence), ("interest:camping", ["id-2", "id-1", "id-0"]))
        lines = printed.splitlines()
        self.assertEqual(lines[2], "Joined: 3 subjects into 1 interests")
        self.assertEqual(lines[-1], f"Model: {MODEL_ID}, tokens 2000 in 500 out, cost ${MODEL.cost_usd(2000, 500):.6f}")
        for word in NEVER_PRINTED + ("tent", "stove"):
            self.assertNotIn(word, printed.lower())

    def test_with_nothing_new_no_call_is_made_and_the_same_is_published(self):
        store = FakeStore(searches=self.ITEMS, joined=self.JOINED)
        self.assertEqual(self.run_script(store, interests=RuntimeError("made-up"))[0], 0)
        self.assertEqual(self.joining, [])
        self.assertEqual(store.names(), ["inputs", "inputs", "publish"])
        self.assertEqual([t["name"] for t in store.calls[-1][5]], ["interest:camping"])

    def test_a_new_item_makes_one_call_that_names_the_interests_found_before(self):
        new = {"id": "id-5", "kind": "purchased", "words": "tent pegs, ten", "month": "2026-04", "label": stored("tent pegs")}
        store = FakeStore(searches=[*self.ITEMS, new], joined=self.JOINED)
        self.assertEqual(self.run_script(store, interests=[self.CAMPING])[0], 0)
        ((_, messages),) = self.joining
        self.assertTrue(messages[0]["content"].endswith(INTERESTS_MESSAGE + "camping"))
        self.assertEqual([e["id"] for e in store.calls[2][4]], ["id-5"])  # only what changed is stored
        self.assertEqual([len(t["evidence"]) for t in store.calls[-1][5]], [4])

    def test_a_purchase_the_backend_hands_out_as_sensitive_is_not_asked_about_counted_or_labelled(self):
        """An earlier model marked id-9 sensitive and this one once called it ordinary. The
        backend hands it out as sensitive for the first and for the joined labels."""
        marked = {"state": "sensitive", "subject": None, "brand": None}
        one = {"kind": "purchased", "words": "private matter", "month": "2026-04"}
        lamps = [{**one, "id": f"id-{i}", "words": "desk lamp", "label": stored("desk lamps", "zorblat")} for i in (6, 7)]
        new = {**one, "id": "id-8", "words": "tent pegs, ten", "label": None}
        store = FakeStore(searches=[*self.ITEMS[:3], *lamps, {**one, "id": "id-9", "label": marked}, new],
                          joined={**self.JOINED, **{i["id"]: i["label"] for i in lamps}, "id-9": marked})  # fmt: skip
        code, printed = self.run_script(store, interests=[self.CAMPING])
        self.assertEqual(code, 0)
        self.assertEqual([m[-1]["content"] for _, m in self.asked], ["0: tent pegs, ten"])
        ((_, messages),) = self.joining
        self.assertEqual(messages[-1]["content"].splitlines(), ["camping lanterns: 2", "desk lamps: 2", "camp stoves: 1", "tent pegs: 1"])
        # Its old labels are not written over, and with two desk lamps left there is no interest in them.
        self.assertEqual({e["id"] for c in store.calls if c[0] == "labels" for e in c[4]}, {"id-8"})
        self.assertEqual({t["name"]: t["evidence"] for t in store.calls[-1][5]},
                         {"interest:camping": ["id-8", "id-2", "id-1", "id-0"], "brand:zorblat": ["id-7", "id-6"]})  # fmt: skip
        self.assertNotIn("private", printed.lower())

    def test_a_failed_call_publishes_the_first_labels_when_nothing_was_joined_before(self):
        for answer, code_word in ((ModelCallTimeout(), "label_timeout"), (RuntimeError("x"), "label_call_failed"),
                                  ("not json", "label_reply_not_valid")):  # fmt: skip
            store = FakeStore(searches=SEARCHES + self.ITEMS[3:4])
            code, printed = self.run_script(store, interests=answer)
            self.assertEqual(code, 0)
            self.assertIn(f"Joining failed: {code_word}", printed.splitlines())
            self.assertEqual({c[3] for c in store.calls if c[0] == "labels"}, {3})
            self.assertEqual((store.calls[-1][0], store.calls[-1][4]), ("publish", 3))
            self.assertEqual([t["name"] for t in store.calls[-1][5]], ["interest:camping lanterns", "brand:zorblat"])

    def test_a_failed_call_keeps_the_interests_found_before_and_marks_nothing_as_done(self):
        new = {"id": "id-5", "kind": "purchased", "words": "tent pegs, ten", "month": "2026-04", "label": stored("tent pegs")}
        for answer in (ModelCallTimeout(), RuntimeError("x"), "not json"):
            store = FakeStore(searches=[new, *self.ITEMS], joined=self.JOINED)
            code, printed = self.run_script(store, interests=answer)
            # Nothing is written. The new item has no joined label, so it is left out and asked about again.
            self.assertEqual((code, store.names()), (0, ["inputs", "inputs", "publish"]))
            self.assertEqual(store.calls[-1][4], 103)
            self.assertEqual([(t["name"], t["evidence"]) for t in store.calls[-1][5]],
                             [("interest:camping", ["id-2", "id-1", "id-0"])])  # fmt: skip
            self.assertIn("Joining failed: ", printed)
        store = FakeStore(searches=[new, *self.ITEMS], joined=self.JOINED)
        self.run_script(store, interests=[self.CAMPING])
        self.assertEqual(len(self.joining), 1)
        self.assertEqual([len(t["evidence"]) for t in store.calls[-1][5]], [4])

    # Three purchases of one month, joined as running on an earlier run, and an older one that is new.
    BOUGHT = [
        {"id": f"id-{n}", "kind": "purchased", "words": f"{brand} {subject}", "month": "2026-03", "label": stored(subject, brand)}
        for n, (subject, brand) in enumerate((("shoes", "second"), ("shoes", "first"), ("vest", "second"), ("watch", "third")))
    ]
    RUNNING = {item["id"]: stored("running", item["label"]["brand"]) for item in BOUGHT[1:]}

    def test_an_older_purchase_and_a_timeout_do_not_undo_an_interest(self):
        store = FakeStore(searches=self.BOUGHT, joined=self.RUNNING)
        code, printed = self.run_script(store, interests=ModelCallTimeout())
        # Three of four items have joined labels, under 80%: the persona of the last run stays as it is.
        self.assertEqual((code, store.names()), (1, ["inputs", "inputs"]))
        self.assertIn("Not published: labels cover 3 of 4 searches and purchases", printed.splitlines())
        # With enough of them the same interest is published again, from the same three purchases.
        rest = {"id": "id-9", "kind": "searched", "words": "desk lamp", "month": "2026-03", "label": stored("desk lamps")}
        store = FakeStore(searches=[*self.BOUGHT, rest], joined={**self.RUNNING, "id-9": stored("desk lamps")})
        self.assertEqual(self.run_script(store, interests=ModelCallTimeout())[0], 0)
        self.assertEqual(store.names(), ["inputs", "inputs", "publish"])
        self.assertEqual([(t["name"], t["evidence"]) for t in store.calls[-1][5]], [("interest:running", ["id-3", "id-2", "id-1"])])

    def test_a_joining_that_works_takes_the_older_purchase_in(self):
        store = FakeStore(searches=self.BOUGHT, joined=self.RUNNING)
        interests = [{"interest": "running", "subjects": ["shoes", "vest", "watch"], "sensitive": False}]
        self.assertEqual(self.run_script(store, interests=interests)[0], 0)
        self.assertEqual([e["id"] for e in store.calls[2][4]], ["id-0"])
        self.assertEqual([(t["name"], len(t["evidence"])) for t in store.calls[-1][5]],
                         [("interest:running", 4), ("brand:second", 2)])  # fmt: skip

    # An earlier run joined shoes and vests as running. The bibs stood alone, and the lamps are an interest of one subject.
    HELD = [
        {"id": f"id-{n}", "kind": "purchased", "words": f"made-up {subject}", "month": f"2026-0{1 + n % 3}", "label": stored(subject)}
        for n, subject in enumerate(("shoes", "shoes", "vests", "bibs", "bibs", "lamps", "lamps", "lamps"))
    ]
    HELD_JOINED = {i["id"]: stored("running") if i["label"]["subject"] in ("shoes", "vests") else i["label"] for i in HELD}

    def interests_after(self, subjects, *entries):
        """What is published after one new item of each subject: each interest's confidence and items."""
        new = [{"id": f"new-{n}", "kind": "purchased", "words": "made-up", "month": "2026-04", "label": stored(subject)}
               for n, subject in enumerate(subjects)]  # fmt: skip
        store = FakeStore(searches=[*self.HELD, *new], joined=self.HELD_JOINED)
        interests = [{"interest": name, "subjects": named, "sensitive": sensitive} for name, named, sensitive in entries]
        self.assertEqual(self.run_script(store, interests=interests)[0], 0)
        self.assertEqual(len(self.joining), len(subjects) and 1)
        return {t["name"].removeprefix("interest:"): (t["confidence"], len(t["evidence"])) for t in store.calls[-1][5]}

    def test_an_interest_with_no_new_item_keeps_its_name_its_items_and_its_confidence(self):
        before = self.interests_after([])
        self.assertEqual(before, {"running": (0.3, 3), "lamps": (0.3, 3)})
        for reply in (
            [("race days", ["shoes", "vests", "bibs"], False)],  # another name, and old items taken in
            [("running", ["shoes", "vests", "bibs"], False)],  # the same name, and old items taken in
            [("footwear", ["shoes", "bibs"], False)],  # taken apart
            [("evenings", ["shoes", "vests", "lamps"], False)],  # two of them made one
            [],  # not found again
        ):
            self.assertEqual(self.interests_after(["kettles"], *reply), before, reply)

    def test_a_new_item_of_a_known_subject_makes_its_interest_grow_and_changes_no_other(self):
        reply = ("race days", ["shoes", "vests", "bibs"], False)
        self.assertEqual(self.interests_after(["shoes"], reply), {"running": (0.4, 4), "lamps": (0.3, 3)})

    def test_a_failed_call_does_not_keep_an_interest_whose_items_are_gone(self):
        # Of the three subjects behind camping only the lanterns are left.
        left = [{**self.ITEMS[0], "id": f"id-0{n}"} for n in range(3)]
        others = [{**self.ITEMS[3], "id": f"id-3{n}"} for n in range(20)]
        new = {**self.ITEMS[1], "id": "id-5"}
        joined = {item["id"]: stored("camping") for item in left} | {item["id"]: stored("desk lamps") for item in others}
        store = FakeStore(searches=[*left, *others, new], joined=joined)
        self.assertEqual(self.run_script(store, interests=ModelCallTimeout())[0], 0)
        self.assertEqual([(t["name"], len(t["evidence"])) for t in store.calls[-1][5]], [("interest:desk lamps", 20)])

    def test_one_subject_is_not_joined_and_costs_no_call(self):
        store = FakeStore(searches=many(5, label=stored()))
        self.assertEqual(self.run_script(store, interests=RuntimeError("made-up"))[0], 0)
        self.assertEqual((self.joining, store.names()), ([], ["inputs", "publish"]))

    def test_more_than_200_joined_labels_are_stored_in_parts(self):
        items = many(250, label=stored()) + [{**self.ITEMS[1], "id": "id-900"}]
        store = FakeStore(searches=items)
        self.assertEqual(self.run_script(store)[0], 0)
        self.assertEqual([len(c[4]) for c in store.calls if c[0] == "labels"], [200, 51])


if __name__ == "__main__":
    unittest.main()
