import http.client
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from persona.gateway import TOKEN_HEADER, Gateway
from persona.spend import SpendGuard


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

    def fake_model(self, messages, schema, schema_name):
        self.calls.append(messages)
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            choices=[SimpleNamespace(message=SimpleNamespace(content="hello"))],
        )

    def gateway(self, cap_usd: float) -> Gateway:
        guard = SpendGuard(cap_usd=cap_usd, path=Path(self.folder.name) / "spend.json")
        return Gateway(guard, self.fake_model)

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
