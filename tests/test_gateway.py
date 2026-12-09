import http.client
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from persona.gateway import TOKEN_HEADER, Gateway
from persona.models import build_models
from persona.spend import SpendGuard

MODELS = {
    "private_only_roles": [],
    "providers": {"tinfoil": {"private": True, "api_key_setting": "tinfoil_api_key"}},
    "models": {
        "model-a": {"provider": "tinfoil", "input_usd_per_million": 1.0, "output_usd_per_million": 2.0},
        "model-b": {"provider": "tinfoil", "input_usd_per_million": 3.0, "output_usd_per_million": 4.0},
    },
    "roles": {
        "main": "model-a", "site_mapper": "model-b", "account_reader": "model-a",
        "extractor": "model-a",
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
        return Gateway(guard, models, role, {"tinfoil": self.fake_model})

    def test_calls_the_model_of_the_role_and_prices_it(self):
        with self.gateway(cap_usd=1.0, role="site_mapper") as gateway:
            self.assertEqual(post(gateway, gateway.token)[0], 200)
            self.assertEqual(self.calls, ["model-b"])
            # 10 tokens in at $3 per million and 5 out at $4 per million.
            self.assertAlmostEqual(gateway.cost_usd, (10 * 3.0 + 5 * 4.0) / 1_000_000)
        with self.gateway(cap_usd=1.0, role="main") as gateway:
            self.assertEqual(post(gateway, gateway.token)[0], 200)
            self.assertEqual(self.calls, ["model-b", "model-a"])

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


if __name__ == "__main__":
    unittest.main()
