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
    BUSY_WAITS,
    MODEL_CALL_TIMEOUT_SECONDS,
    PROVIDER_CALLERS,
    TOKEN_HEADER,
    Gateway,
    ModelCallTimeout,
    caller_for,
    tinfoil_caller,
)
from persona.models import PROVIDERS, ModelsError, build_models
from persona.runner import WORKER_MODEL_TIMEOUT_SECONDS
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

    def test_the_agents_hands_are_there_only_when_given_and_blank_what_the_model_gets(self):
        def ask(gateway: Gateway, token: str, body: str) -> tuple[int, dict]:
            connection = http.client.HTTPConnection("127.0.0.1", int(gateway.address.rsplit(":", 1)[1]), timeout=10)
            try:
                connection.request("POST", "/hands", body, {TOKEN_HEADER: token})
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        with self.gateway(cap_usd=1.0) as gateway:
            self.assertEqual(ask(gateway, gateway.token, "{}")[0], 404)
        asked, sent = [], []
        gateway = self.gateway(cap_usd=1.0)
        gateway.hands = SimpleNamespace(take=lambda one: asked.append(one) or {"done": True}, blanked=lambda messages: [*messages, "blanked"])
        gateway.call_model = lambda model_id, messages, *_: sent.append(messages) or self.fake_model(model_id, messages, None, "")
        with gateway:
            self.assertEqual(ask(gateway, "wrong-token", "{}")[0], 401)
            self.assertEqual(ask(gateway, gateway.token, '{"do": "signed_in"}'), (200, {"done": True}))
            self.assertEqual(ask(gateway, gateway.token, "no json")[0], 200)
            self.assertEqual(asked, [{"do": "signed_in"}, None])
            self.assertEqual(post(gateway, gateway.token)[0], 200)
        self.assertEqual(sent, [[{"role": "user", "content": "hi"}, "blanked"]])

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

    def test_a_caller_can_be_given_a_time_limit_of_its_own(self):
        config = Config("dummy-key", "kernel-made-up", "https://backend.invalid/ingest", "token")
        caller_for(PROVIDERS["tinfoil"], config, 240)
        self.assertEqual(FakeTinfoil.built[0].kwargs, {"api_key": "dummy-key", "timeout": 240})

    def test_a_call_the_busy_provider_turned_away_is_asked_again_twice_and_no_other(self):
        def refused(kind, status):
            return kind("made up", response=httpx.Response(status, request=httpx.Request("POST", "https://model.invalid")), body=None)

        for seconds, error, asked in (
            (MODEL_CALL_TIMEOUT_SECONDS, refused(openai.RateLimitError, 429), 3),
            (MODEL_CALL_TIMEOUT_SECONDS, refused(openai.InternalServerError, 500), 1),
            (140, refused(openai.RateLimitError, 429), 1),  # a person waits for this one
        ):
            with self.subTest(seconds=seconds, error=type(error).__name__), mock.patch("persona.gateway.time.sleep") as sleep:
                call = tinfoil_caller("dummy-key", seconds)
                fake = FakeTinfoil.built[-1]
                fake.error = error
                with self.assertRaises(type(error)):
                    call("model-a", [], None, "")
                self.assertEqual((len(fake.requests), sleep.call_count), (asked, asked - 1))
        # The waits and the call together end before the worker gives up.
        self.assertLess(MODEL_CALL_TIMEOUT_SECONDS + sum(BUSY_WAITS), WORKER_MODEL_TIMEOUT_SECONDS)

    def test_an_sdk_timeout_comes_out_as_model_call_timeout(self):
        call = tinfoil_caller("dummy-key")
        fake = FakeTinfoil.built[0]
        fake.error = openai.APITimeoutError(request=httpx.Request("POST", "https://model.invalid"))
        with self.assertRaises(ModelCallTimeout):
            call("model-a", [{"role": "user", "content": "hi"}], None, "")
        self.assertEqual(len(fake.requests), 1)


class CallerForTest(unittest.TestCase):
    def test_the_provider_gets_its_own_key_from_the_settings(self):
        config = Config("tinfoil-made-up", "kernel-made-up", "https://backend.invalid/ingest", "token")
        seen: list = []
        with mock.patch.dict(PROVIDER_CALLERS, {"tinfoil": lambda key, seconds: seen.append((key, seconds)) or "the caller"}):
            self.assertEqual(caller_for(PROVIDERS["tinfoil"], config), "the caller")
        self.assertEqual(seen, [("tinfoil-made-up", MODEL_CALL_TIMEOUT_SECONDS)])
        self.assertNotIn("tinfoil-made-up", repr(config))


if __name__ == "__main__":
    unittest.main()
