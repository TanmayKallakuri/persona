"""Step I: scripts/traits.py with fakes. No network, no model."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona.config import Config
from persona.gateway import ModelCallTimeout
from persona.persona_store import PersonaStoreError
from persona.spend import SpendGuard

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
MODEL_ID = "deepseek-v4-1-flash"

# Made-up searches. None of their words, subjects or brands may be printed.
SEARCHES = [
    {"id": "id-0", "keywords": "zorblat lantern", "month": "2026-01"},
    {"id": "id-1", "keywords": "zorblat lantern small", "month": "2026-01"},
    {"id": "id-2", "keywords": "quibblex lantern", "month": "2026-02"},
    {"id": "id-3", "keywords": "private matter", "month": "2026-02"},
    {"id": "id-4", "keywords": "something odd", "month": "2026-03"},
]
REPLY = {
    "labels": [
        {"i": 0, "subject": "camping lanterns", "brand": "zorblat", "sensitive": False},
        {"i": 1, "subject": "camping lanterns", "brand": "zorblat", "sensitive": False},
        {"i": 2, "subject": "camping lanterns", "brand": "quibblex", "sensitive": False},
        {"i": 3, "subject": "secret subject", "brand": None, "sensitive": True},
    ]
}
NEVER_PRINTED = ("zorblat", "quibblex", "lantern", "camping", "private", "secret", "odd", "id-0")


class FakeStore:
    def __init__(self, searches=SEARCHES, fail_at=None):
        self.calls: list[tuple] = []
        self.searches = searches
        self.fail_at = fail_at

    def _do(self, name, *args):
        self.calls.append((name, *args))
        if name == self.fail_at:
            raise PersonaStoreError(403, "made-up-error-text")

    def compute(self, user_id, tz):
        self._do("compute", user_id, tz)
        return {"maker": "sql:behaviour_v1", "searches": 167, "traits": 5}

    def inputs(self, user_id, tz):
        self._do("inputs", user_id, tz)
        return {"searches": self.searches}

    def store(self, user_id, maker, traits):
        self._do("store", user_id, maker, traits)
        return {"maker": maker, "stored": len(traits)}


class ScriptCase(unittest.TestCase):
    def run_script(self, store, answer, argv=("--user", USER, "--tz", TZ)):
        """Run main with the store, the model caller and the spend file replaced."""
        self.asked = []

        def caller(model_id, messages, schema, schema_name):
            self.asked.append(model_id)
            if isinstance(answer, BaseException):
                raise answer
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=answer))],
                usage=SimpleNamespace(prompt_tokens=2000, completion_tokens=500),
            )

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.spend_path = Path(folder.name) / "spend.json"
        out, err = io.StringIO(), io.StringIO()
        out.reconfigure = err.reconfigure = lambda **_: None
        with (
            mock.patch.object(script, "load_config", lambda: CONFIG),
            mock.patch.object(script, "caller_for", lambda provider, config: caller),
            mock.patch.object(script, "PersonaStore", lambda url, token: store),
            mock.patch.object(
                script, "SpendGuard", lambda cap_usd: SpendGuard(cap_usd=cap_usd, path=self.spend_path)
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = script.main(list(argv))
        self.assertEqual(err.getvalue(), "")
        return code, out.getvalue()


class TraitsScriptTest(ScriptCase):
    def test_the_six_lines_exactly_and_the_calls_in_order(self):
        store = FakeStore()
        code, printed = self.run_script(store, json.dumps(REPLY))
        self.assertEqual(code, 0)
        self.assertEqual(
            printed.splitlines(),
            [
                "Counted traits: 5 from 167 searches",
                "Searches read for labelling: 5",
                "Labelled: 3, left out as sensitive: 1, not labelled: 1",
                "Subject traits: 1, brand traits: 1",
                "Stored: 2 labelled traits",
                f"Model: {MODEL_ID}, tokens 2000 in 500 out, cost $0.001925",
            ],
        )
        self.assertEqual([call[0] for call in store.calls], ["compute", "inputs", "store"])
        self.assertEqual(store.calls[0], ("compute", USER, TZ))
        self.assertEqual(store.calls[1], ("inputs", USER, TZ))
        _, user, maker, traits = store.calls[2]
        self.assertEqual((user, maker), (USER, f"model:{MODEL_ID}"))
        self.assertEqual(
            [(t["name"], t["evidence"]) for t in traits],
            [
                ("interest:camping lanterns", ["id-2", "id-1", "id-0"]),
                ("brand:zorblat", ["id-1", "id-0"]),
            ],
        )
        self.assertEqual(self.asked, [MODEL_ID])
        # The call was priced by the spend guard.
        self.assertGreater(SpendGuard(path=self.spend_path).total_today(), 0)

    def test_inputs_is_called_with_the_tz_value(self):
        store = FakeStore()
        code, _ = self.run_script(store, json.dumps(REPLY), ("--user", USER, "--tz", "Europe/Vienna"))
        self.assertEqual(code, 0)
        self.assertEqual(store.calls[0], ("compute", USER, "Europe/Vienna"))
        self.assertEqual(store.calls[1], ("inputs", USER, "Europe/Vienna"))

    def test_nothing_from_the_searches_is_printed(self):
        for store, answer in (
            (FakeStore(), json.dumps(REPLY)),
            (FakeStore(), "zorblat is not json"),
            (FakeStore(fail_at="store"), json.dumps(REPLY)),
        ):
            _, printed = self.run_script(store, answer)
            for word in NEVER_PRINTED:
                self.assertNotIn(word, printed.lower())

    def test_a_label_failure_prints_its_line_stores_nothing_and_exits_1(self):
        for answer, label_code in (
            (ModelCallTimeout(), "label_timeout"),
            ("not json", "label_reply_not_valid"),
            (RuntimeError("made-up"), "label_call_failed"),
        ):
            store = FakeStore()
            code, printed = self.run_script(store, answer)
            self.assertEqual(code, 1)
            self.assertEqual(
                printed.splitlines(),
                [
                    "Counted traits: 5 from 167 searches",
                    "Searches read for labelling: 5",
                    f"Labelling failed: {label_code}",
                ],
            )
            self.assertEqual([call[0] for call in store.calls], ["compute", "inputs"])

    def test_a_backend_error_prints_its_status_and_exits_1(self):
        for fail_at, lines_before in (("compute", 0), ("inputs", 1), ("store", 4)):
            store = FakeStore(fail_at=fail_at)
            code, printed = self.run_script(store, json.dumps(REPLY))
            self.assertEqual(code, 1, fail_at)
            lines = printed.splitlines()
            self.assertEqual(len(lines), lines_before + 1, fail_at)
            self.assertEqual(lines[-1], "The backend refused the call: 403")
            self.assertNotIn("made-up-error-text", printed)
            self.assertEqual(store.calls[-1][0], fail_at)

    def test_a_reply_with_no_list_of_searches_is_a_backend_error(self):
        no_id = [{"keywords": "zorblat lantern", "month": "2026-01"}]
        for searches in ("text", ["text"], no_id):
            store = FakeStore(searches=searches)
            code, printed = self.run_script(store, json.dumps(REPLY))
            self.assertEqual(code, 1)
            self.assertEqual(printed.splitlines()[-1], "The backend refused the call: 200")
            self.assertEqual(self.asked, [])
            self.assertEqual([call[0] for call in store.calls], ["compute", "inputs"])

    def test_an_empty_trait_list_is_still_stored(self):
        store = FakeStore(searches=SEARCHES[:1])
        code, printed = self.run_script(store, json.dumps(REPLY))
        self.assertEqual(code, 0)
        self.assertEqual(store.calls[-1], ("store", USER, f"model:{MODEL_ID}", []))
        self.assertIn("Subject traits: 0, brand traits: 0", printed)
        self.assertIn("Stored: 0 labelled traits", printed)

        store = FakeStore(searches=[])
        code, printed = self.run_script(store, json.dumps(REPLY))
        self.assertEqual(code, 0)
        self.assertEqual(store.calls[-1], ("store", USER, f"model:{MODEL_ID}", []))
        self.assertEqual(self.asked, [])
        self.assertEqual(
            printed.splitlines()[1:],
            [
                "Searches read for labelling: 0",
                "Labelled: 0, left out as sensitive: 0, not labelled: 0",
                "Subject traits: 0, brand traits: 0",
                "Stored: 0 labelled traits",
                f"Model: {MODEL_ID}, tokens 0 in 0 out, cost $0.000000",
            ],
        )


if __name__ == "__main__":
    unittest.main()
