import http.client
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
import openai

from persona.config import Config
from persona.gateway import (
    ANTHROPIC_MAX_TOKENS,
    MODEL_CALL_TIMEOUT_SECONDS,
    PROVIDER_CALLERS,
    TOKEN_HEADER,
    Gateway,
    ModelCallTimeout,
    anthropic_caller,
    anthropic_messages,
    caller_for,
    tinfoil_caller,
)
from persona.models import PROVIDERS, ModelsError, build_models
from persona.spend import SpendGuard

MODELS = {
    "private_only_roles": [],
    "models": {
        "model-a": {"provider": "tinfoil", "input_usd_per_million": 1.0, "output_usd_per_million": 2.0},
        "model-b": {"provider": "tinfoil", "input_usd_per_million": 3.0, "output_usd_per_million": 4.0},
    },
    "roles": {
        "main": "rule:first_job", "site_mapper": "model-b", "account_reader": "rule:reader_walk",
        "extractor": "model-b",
        "trait_maker": "model-b",
    },
}  # fmt: skip


def post(gateway: Gateway, token: str) -> tuple[int, dict]:
    """POST one chat request straight to 127.0.0.1 (http.client uses no proxy settings)."""
    port = int(gateway.address.rsplit(":", 1)[1])
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        body = json.dumps({"messages": [{"role": "user", "content": "hi"}]})
        connection.request("POST", "/chat", body, {TOKEN_HEADER: token})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.calls = []

    def fake_model(self, model_id, messages, schema, schema_name):
        self.calls.append(model_id)
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            choices=[SimpleNamespace(message=SimpleNamespace(content="hello"))],
        )

    def gateway(self, cap_usd: float, role: str = "site_mapper") -> Gateway:
        guard = SpendGuard(cap_usd=cap_usd, path=Path(self.folder.name) / "spend.json")
        models = build_models(MODELS, environ={})
        return Gateway(guard, models, role, {"tinfoil": self.fake_model, "rule": self.fake_model})

    def test_calls_the_model_of_the_role_and_prices_it(self):
        with self.gateway(cap_usd=1.0, role="site_mapper") as gateway:
            self.assertEqual(post(gateway, gateway.token)[0], 200)
            self.assertEqual(self.calls, ["model-b"])
            # 10 tokens in at $3 per million and 5 out at $4 per million.
            self.assertAlmostEqual(gateway.cost_usd, (10 * 3.0 + 5 * 4.0) / 1_000_000)
        with self.gateway(cap_usd=1.0, role="main") as gateway:
            self.assertEqual(post(gateway, gateway.token)[0], 200)
            self.assertEqual(self.calls, ["model-b", "rule:first_job"])
            self.assertEqual(gateway.cost_usd, 0.0)

    def test_refuses_a_call_without_the_right_token(self):
        with self.gateway(cap_usd=1.0) as gateway:
            status, _ = post(gateway, "wrong-token")
            self.assertEqual(status, 401)
            self.assertEqual(self.calls, [])
            status, body = post(gateway, gateway.token)
            self.assertEqual(status, 200)
            self.assertEqual(body, {"content": "hello", "tokens_in": 10, "tokens_out": 5})

    def test_refuses_once_the_cap_is_reached_and_does_not_call_the_model(self):
        with self.gateway(cap_usd=0.0) as gateway:
            status, body = post(gateway, gateway.token)
            self.assertEqual(status, 402)
            self.assertIn("cap", body["error"])
            self.assertEqual(self.calls, [])

    def test_a_model_timeout_is_a_504_that_costs_nothing_and_frees_the_gateway(self):
        replies = [ModelCallTimeout()]

        def model(model_id, messages, schema, schema_name):
            if replies:
                raise replies.pop()
            return self.fake_model(model_id, messages, schema, schema_name)

        guard = SpendGuard(cap_usd=1.0, path=Path(self.folder.name) / "spend.json")
        with Gateway(guard, build_models(MODELS, environ={}), "site_mapper", {"tinfoil": model}) as gateway:
            status, body = post(gateway, gateway.token)
            self.assertEqual(status, 504)
            self.assertEqual(
                body, {"error": f"the model did not reply within {MODEL_CALL_TIMEOUT_SECONDS} seconds"}
            )
            self.assertEqual(gateway.timeouts, 1)
            self.assertEqual(gateway.calls, 0)
            self.assertEqual(gateway.cost_usd, 0.0)
            self.assertEqual(guard.total_today(), 0.0)
            # The lock was released: the next call is answered at once (post waits 10 s at most).
            self.assertEqual(post(gateway, gateway.token)[0], 200)
            self.assertEqual(gateway.timeouts, 1)
            self.assertEqual(gateway.calls, 1)


class FakeTinfoil:
    """Stands in for tinfoil.TinfoilAI: records how it was built and what it was asked."""

    built: list["FakeTinfoil"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.client = SimpleNamespace(max_retries=2)  # the wrapped OpenAI client
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.requests: list[dict] = []
        self.error: Exception | None = None
        FakeTinfoil.built.append(self)

    def create(self, **kwargs):
        self.requests.append(kwargs)
        if self.error is not None:
            raise self.error
        return "reply"


class TinfoilCallerTest(unittest.TestCase):
    def setUp(self):
        FakeTinfoil.built = []
        patcher = mock.patch("tinfoil.TinfoilAI", FakeTinfoil)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sets_the_time_limit_and_turns_retries_off_on_the_one_client(self):
        call = tinfoil_caller("dummy-key")
        self.assertEqual(len(FakeTinfoil.built), 1)
        fake = FakeTinfoil.built[0]
        self.assertEqual(fake.kwargs, {"api_key": "dummy-key", "timeout": MODEL_CALL_TIMEOUT_SECONDS})
        self.assertEqual(fake.client.max_retries, 0)

        messages = [{"role": "user", "content": "hi"}]
        self.assertEqual(call("model-a", messages, None, ""), "reply")
        self.assertEqual(fake.requests, [{"model": "model-a", "messages": messages}])
        self.assertEqual(len(FakeTinfoil.built), 1)  # no second client was built

    def test_an_sdk_timeout_comes_out_as_model_call_timeout(self):
        call = tinfoil_caller("dummy-key")
        fake = FakeTinfoil.built[0]
        fake.error = openai.APITimeoutError(request=httpx.Request("POST", "https://model.invalid"))
        with self.assertRaises(ModelCallTimeout):
            call("model-a", [{"role": "user", "content": "hi"}], None, "")
        self.assertEqual(len(fake.requests), 1)


if __name__ == "__main__":
    unittest.main()


SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "maxItems": 50, "items": {"type": "string"}}},
    "required": ["items"],
}
PICTURE = "data:image/png;base64,iVBORw0KGgo="


def claude_reply(text: str) -> dict:
    """A reply as Anthropic's API sends one: Claude thinks first, then answers."""
    return {
        "id": "msg_made_up", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": [
            {"type": "thinking", "thinking": "made-up thinking", "signature": "made-up"},
            {"type": "text", "text": text},
        ],
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 900, "output_tokens": 200, "cache_creation_input_tokens": 60, "cache_read_input_tokens": 40},
    }  # fmt: skip


class AnthropicMessagesTest(unittest.TestCase):
    def test_the_system_text_is_taken_out_and_the_turns_start_and_end_with_the_user(self):
        system, turns = anthropic_messages([
            {"role": "system", "content": "Rules."},
            {"role": "assistant", "content": "Earlier answer."},
            {"role": "user", "content": [{"type": "text", "text": "Look."}, {"type": "image_url", "image_url": {"url": PICTURE}}]},
            {"role": "user", "content": "And this."},
            {"role": "system", "content": [{"type": "text", "text": "More rules."}]},
            {"role": "assistant", "content": None, "tool_calls": [{"name": "made_up"}]},
        ])  # fmt: skip
        self.assertEqual(system, "Rules.\n\nMore rules.")
        self.assertEqual([turn["role"] for turn in turns], ["user", "assistant", "user", "assistant", "user"])
        self.assertEqual(turns[0]["content"], [{"type": "text", "text": "Go on."}])
        # Two user messages in a row are one turn, and the picture is Claude's kind of block.
        self.assertEqual(turns[2]["content"], [
            {"type": "text", "text": "Look."},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}},
            {"type": "text", "text": "And this."},
        ])  # fmt: skip
        self.assertIn("made_up", turns[3]["content"][0]["text"])
        self.assertEqual(turns[4]["content"], [{"type": "text", "text": "Go on."}])  # no reply is started for Claude

    def test_an_empty_message_makes_no_block_and_a_picture_at_an_address_is_passed_as_one(self):
        system, turns = anthropic_messages([
            {"role": "user", "content": ""},
            {"role": "user", "content": [{"type": "text", "text": "  "}, {"type": "image_url", "image_url": "https://shop.invalid/a.png"}]},
        ])  # fmt: skip
        self.assertEqual(system, "")
        self.assertEqual(turns, [{"role": "user", "content": [{"type": "image", "source": {"type": "url", "url": "https://shop.invalid/a.png"}}]}])


class AnthropicCallerTest(unittest.TestCase):
    """The real SDK builds the request and reads the reply. Only the network is made up."""

    def caller(self, answer):
        import anthropic
        import httpx2

        self.sent: list = []

        def handler(request):
            self.sent.append(request)
            if isinstance(answer, BaseException):
                raise answer
            return httpx2.Response(200, json=answer)

        real = anthropic.Anthropic

        def made(**options):
            self.options = options
            return real(**options, http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))

        with mock.patch("anthropic.Anthropic", made):
            return anthropic_caller("sk-ant-made-up")

    def test_a_schema_is_asked_for_as_json_output_and_the_reply_has_the_shape_every_caller_gives(self):
        call = self.caller(claude_reply('{"items": ["a"]}'))
        self.assertEqual((self.options["timeout"], self.options["max_retries"]), (MODEL_CALL_TIMEOUT_SECONDS, 0))
        messages = [{"role": "system", "content": "Rules."}, {"role": "user", "content": "A page."}]
        reply = call("claude-opus-5-6", messages, SCHEMA, "order_items")
        self.assertEqual(reply.choices[0].message.content, '{"items": ["a"]}')  # the thinking is not in it
        # What was cached counts as input too.
        self.assertEqual((reply.usage.prompt_tokens, reply.usage.completion_tokens), (1000, 200))

        request = self.sent[0]
        self.assertEqual((request.method, request.url.path), ("POST", "/v1/messages"))
        self.assertEqual(request.headers["authorization"], "Bearer sk-ant-made-up")
        sent = json.loads(request.content)
        self.assertEqual(
            (sent["model"], sent["max_tokens"], sent["system"]), ("claude-opus-5-6", ANTHROPIC_MAX_TOKENS, "Rules.")
        )
        self.assertEqual(sent["messages"], [{"role": "user", "content": [{"type": "text", "text": "A page."}]}])
        self.assertEqual(sent["output_config"]["effort"], "low")
        asked = sent["output_config"]["format"]
        self.assertEqual(asked["type"], "json_schema")
        # In the form the API takes: closed objects, and a limit it does not enforce as words.
        self.assertIs(asked["schema"]["additionalProperties"], False)
        self.assertNotIn("maxItems", asked["schema"]["properties"]["items"])
        self.assertIn("maxItems: 50", asked["schema"]["properties"]["items"]["description"])
        # Claude Opus 5.6 refuses each of these: a forced tool, a sampling setting, thinking switched off.
        for refused in ("tool_choice", "tools", "temperature", "top_p", "top_k", "thinking"):
            self.assertNotIn(refused, sent)

    def test_without_a_schema_the_reply_is_plain_text_and_no_format_is_asked_for(self):
        call = self.caller(claude_reply("Hello."))
        reply = call("claude-opus-5-6", [{"role": "user", "content": "Say hello."}], None, "output")
        self.assertEqual(reply.choices[0].message.content, "Hello.")
        sent = json.loads(self.sent[0].content)
        self.assertEqual(sent["output_config"], {"effort": "low"})
        self.assertNotIn("system", sent)

    def test_an_sdk_timeout_comes_out_as_model_call_timeout(self):
        import httpx2

        call = self.caller(httpx2.ReadTimeout("made-up timeout"))
        with self.assertRaises(ModelCallTimeout):
            call("claude-opus-5-6", [{"role": "user", "content": "hi"}], None, "output")
        self.assertEqual(len(self.sent), 1)  # not tried again

    def test_with_no_key_the_setting_is_named_and_nothing_is_called(self):
        with self.assertRaises(ModelsError) as raised:
            anthropic_caller("")
        self.assertIn("ANTHROPIC_API_KEY", str(raised.exception))

    def test_the_provider_gets_its_own_key_from_the_settings(self):
        config = Config("tinfoil-made-up", "kernel-made-up", "https://backend.invalid/ingest", "token", anthropic_api_key="sk-ant-made-up")
        seen: list = []
        with mock.patch.dict(PROVIDER_CALLERS, {"anthropic": lambda key: seen.append(key) or "the caller"}):
            self.assertEqual(caller_for(PROVIDERS["anthropic"], config), "the caller")
        self.assertEqual(seen, ["sk-ant-made-up"])
        self.assertNotIn("sk-ant-made-up", repr(config))
        self.assertFalse(PROVIDERS["anthropic"].private)
