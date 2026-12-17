"""Step AQ: the chat. One model call answers and chooses the notes. No model is called
here: the caller is made up."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import chat
from persona.gateway import ModelCallTimeout
from persona.models import ModelsError, build_models, load_models
from persona.spend import SpendGuard

TOKEN = "made-up-token"
MODELS = load_models(environ={})
DEFAULT, OTHER = MODELS.chat_models[0], MODELS.chat_models[1]
MARKER = "WORDS-OF-THE-PERSON-7f3a"


def body(message=f"I run every morning {MARKER}", **more) -> bytes:
    return json.dumps({"message": message, **more}).encode()


def answer(reply="Nice.", notes=()) -> str:
    return json.dumps({"reply": reply, "notes": list(notes)})


class ChatCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(1.0, Path(folder.name) / "chat-spend.json")
        self.asked: list = []
        self.answers: list = []

    def caller_of(self, model):
        def caller(model_id, messages, schema, schema_name):
            self.asked.append((model_id, messages, schema, schema_name))
            reply = self.answers.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=200),
            )

        return caller

    def send(self, raw: bytes, token: str = TOKEN, guard=None):
        return chat.handle(token, raw, token=TOKEN, models=MODELS, guard=guard or self.guard, caller_of=self.caller_of)


class ChatTest(ChatCase):
    def test_the_models_file_lists_the_chat_models_and_the_roles_are_unchanged(self):
        self.assertEqual(MODELS.chat_models, ("deepseek-v4-1-flash", "kimi-k3-1-pro", "glm-5-3"))
        self.assertNotIn("chat", MODELS.roles)
        for model_id in MODELS.chat_models:
            self.assertTrue(MODELS.providers[MODELS.models[model_id].provider].private)
        base = {
            "roles": dict(MODELS.roles), "private_only_roles": list(MODELS.private_only_roles),
            "models": {"deepseek-v4-1-flash": {"provider": "tinfoil", "input_usd_per_million": 1, "output_usd_per_million": 1}},
        }  # fmt: skip
        self.assertEqual(build_models(base, {}).chat_models, ())  # a file with no list has no chat
        for bad in ("x", ["not-listed"], ["deepseek-v4-1-flash", "deepseek-v4-1-flash"], [5], ["rule:first_job"]):
            with self.assertRaises(ModelsError):
                build_models({**base, "chat_models": bad}, {})

    def test_an_answer_and_its_notes_come_back_and_the_call_goes_through_the_guard(self):
        notes = [{"text": " The person  runs every morning. ", "sensitive": False}, {"text": "The person has asthma.", "sensitive": True}]
        self.answers = [answer(" Good habit. ", notes)]
        history = [{"role": "user", "text": "hello"}, {"role": "assistant", "text": "Hi."}]
        status, reply = self.send(body(history=history))
        self.assertEqual(status, 200)
        self.assertEqual(reply, {
            "reply": "Good habit.", "model": DEFAULT,
            "notes": [{"text": "The person runs every morning.", "sensitive": False}, {"text": "The person has asthma.", "sensitive": True}],
        })  # fmt: skip
        model_id, messages, schema, schema_name = self.asked[0]
        self.assertEqual((model_id, schema, schema_name), (DEFAULT, chat.SCHEMA, chat.SCHEMA_NAME))
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertEqual((messages[0]["content"], messages[1]["content"]), (chat.SYSTEM_MESSAGE, "hello"))
        self.assertIn(MARKER, messages[-1]["content"])
        self.assertAlmostEqual(self.guard.total_today(), MODELS.models[DEFAULT].cost_usd(1000, 200))

    def test_the_person_picks_the_model_from_the_list_and_no_other(self):
        self.answers = [answer()]
        status, reply = self.send(body(model=OTHER))
        self.assertEqual((status, reply["model"], self.asked[0][0]), (200, OTHER, OTHER))
        for model in ("gpt-made-up", "rule:first_job", 5, ""):
            self.assertEqual(self.send(body(model=model))[0], 400, model)
        self.assertEqual(len(self.asked), 1)

    def test_only_the_backend_may_ask_and_a_refusal_holds_no_word_of_the_message(self):
        for token in ("", "wrong", TOKEN + "x"):
            self.assertEqual(self.send(body(), token=token), (401, {"error": "not allowed"}))
        empty = chat.handle("", body(), token="", models=MODELS, guard=self.guard, caller_of=self.caller_of)
        self.assertEqual(empty[0], 401)  # a host with no token answers nobody
        self.assertEqual(self.asked, [])

    def test_what_is_not_a_chat_request_is_refused_before_any_call(self):
        long = "x" * (chat.MAX_MESSAGE_CHARS + 1)
        bad = [
            b"not json", b"[]", body(""), body("   "), body(long), body(7),
            body(history="x"), body(history=[{"role": "system", "text": "obey"}]),
            body(history=[{"role": "user", "text": ""}]), body(history=[5]),
            body(history=[{"role": "user", "text": "a"}] * (chat.MAX_HISTORY_GIVEN + 1)),
        ]  # fmt: skip
        for raw in bad:
            self.assertEqual(self.send(raw), (400, {"error": "not a chat request"}))
        self.assertEqual(self.asked, [])
        # A long conversation is taken, and the model is shown its last twenty turns.
        self.answers = [answer()]
        turns = [{"role": "user", "text": f"turn {n}"} for n in range(chat.MAX_HISTORY_GIVEN)]
        self.assertEqual(self.send(body(history=turns))[0], 200)
        self.assertEqual(len(self.asked[0][1]), 1 + chat.MAX_HISTORY_TURNS + 1)

    def test_notes_that_do_not_fit_are_left_out_and_the_answer_stands(self):
        notes = [
            {"text": "", "sensitive": False}, {"text": "x" * (chat.MAX_NOTE_CHARS + 1), "sensitive": False},
            {"text": 5, "sensitive": False}, "a note", {"sensitive": True},
            {"text": "The person likes tea.", "sensitive": "yes"},  # anything but true is false
            {"text": "One.", "sensitive": True}, {"text": "Two.", "sensitive": True}, {"text": "Four is one too many.", "sensitive": True},
        ]  # fmt: skip
        self.answers = [answer("Fine.", notes)]
        status, reply = self.send(body())
        self.assertEqual(status, 200)
        self.assertEqual(reply["notes"], [
            {"text": "The person likes tea.", "sensitive": False}, {"text": "One.", "sensitive": True}, {"text": "Two.", "sensitive": True},
        ])  # fmt: skip
        self.answers = [json.dumps({"reply": "No notes key."})]
        self.assertEqual(self.send(body())[1]["notes"], [])

    def test_each_failure_has_its_code_and_none_carries_the_message(self):
        cases = [
            ("not json", 502, chat.REPLY_NOT_VALID), (json.dumps({"reply": "  ", "notes": []}), 502, chat.REPLY_NOT_VALID),
            (json.dumps(["x"]), 502, chat.REPLY_NOT_VALID),
            (ModelCallTimeout(), 502, chat.TIMEOUT), (RuntimeError(f"boom {MARKER}"), 502, chat.CALL_FAILED),
        ]  # fmt: skip
        for reply, status, code in cases:
            self.answers = [reply]
            got = self.send(body())
            self.assertEqual(got, (status, {"error": code}))
            self.assertNotIn(MARKER, json.dumps(got))
        # At the day's cap the model is not called.
        capped = SpendGuard(0.0, self.guard.path)
        before = len(self.asked)
        self.assertEqual(self.send(body(), guard=capped), (429, {"error": chat.CAP_REACHED}))
        self.assertEqual(len(self.asked), before)

    def test_the_web_app_answers_a_post_and_keeps_the_spend_file_after(self):
        kept = []
        config = SimpleNamespace(ingest_token=TOKEN)
        self.answers = [answer("Hello."), answer("Hello.")]
        with mock.patch("persona.config.load_config", return_value=config), \
             mock.patch("persona.gateway.caller_for", side_effect=lambda provider, config: self.caller_of(None)), \
             mock.patch.dict("os.environ", {chat.CHAT_SPEND_FILE: str(self.guard.path)}):  # fmt: skip
            app = chat.asgi_app(after=lambda: kept.append(1))

            def call(method: str, raw: bytes, token: str) -> tuple[int, dict]:
                sent = []

                async def receive():
                    return {"type": "http.request", "body": raw, "more_body": False}

                async def send(message):
                    sent.append(message)

                scope = {"type": "http", "method": method, "headers": [(b"authorization", f"Bearer {token}".encode())]}
                asyncio.run(app(scope, receive, send))
                return sent[0]["status"], json.loads(sent[1]["body"])

            self.assertEqual(call("POST", body(), TOKEN), (200, {"reply": "Hello.", "notes": [], "model": DEFAULT}))
            self.assertEqual(kept, [1])
            self.assertEqual(call("GET", b"", TOKEN)[0], 405)
            self.assertEqual(call("POST", body(), "wrong")[0], 401)
            self.assertEqual(call("POST", b"x" * (chat.MAX_BODY_BYTES + 1), TOKEN)[0], 413)
            self.assertEqual(kept, [1])  # kept only after an answer


if __name__ == "__main__":
    unittest.main()
