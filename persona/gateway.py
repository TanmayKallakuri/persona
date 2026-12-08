"""Model gateway: the only way the worker reaches a model.

Listens on 127.0.0.1 on a free port, behind a random token made for the run. It takes
chat messages (and a JSON schema when one is given), calls the model inside the spend
guard, and returns the reply with its token counts. It refuses once the cap is reached.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from persona.spend import SpendCapReached, SpendFileError, SpendGuard, cost_usd

MODEL = "deepseek-v4-1-flash"  # DeepSeek V4.1 Flash on Tinfoil
TOKEN_HEADER = "x-gateway-token"

# (messages, schema or None, schema name) -> an OpenAI-style chat completion
ModelCaller = Callable[[list, dict | None, str], Any]


def tinfoil_caller(api_key: str) -> ModelCaller:
    """A caller backed by Tinfoil's verified client. Creating it checks the enclave."""
    from tinfoil import TinfoilAI

    client = TinfoilAI(api_key=api_key)

    def call(messages: list, schema: dict | None, schema_name: str) -> Any:
        extra: dict[str, Any] = {}
        if schema is not None:
            extra["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema},
            }
        return client.chat.completions.create(model=MODEL, messages=messages, **extra)

    return call


class Gateway:
    def __init__(self, guard: SpendGuard, call_model: ModelCaller, redact: tuple[str, ...] = ()):
        self.guard = guard
        self.call_model = call_model
        self.redact = tuple(value for value in redact if value)
        self.token = secrets.token_urlsafe(32)
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd = 0.0
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> "Gateway":
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        with self._lock:  # let a model call that is in flight finish and be recorded
            pass
        self._server.shutdown()
        self._server.server_close()

    def _clean(self, text: str) -> str:
        for value in (*self.redact, self.token):
            text = text.replace(value, "<redacted>")
        return text

    def chat(self, messages: list, schema: dict | None, schema_name: str) -> tuple[int, dict]:
        """One model call inside the spend guard. Returns (HTTP status, reply body)."""
        with self._lock:
            try:
                response = self.guard.call(
                    MODEL, lambda: self.call_model(messages, schema, schema_name)
                )
            except SpendCapReached as error:
                return 402, {"error": str(error)}
            except SpendFileError as error:
                return 500, {"error": str(error)}
            except Exception as error:
                message = self._clean(f"{type(error).__name__}: {error}")[:800]
                return 502, {"error": message}
            usage = response.usage
            self.calls += 1
            self.tokens_in += usage.prompt_tokens
            self.tokens_out += usage.completion_tokens
            self.cost_usd += cost_usd(MODEL, usage.prompt_tokens, usage.completion_tokens)
            return 200, {
                "content": response.choices[0].message.content or "",
                "tokens_in": usage.prompt_tokens,
                "tokens_out": usage.completion_tokens,
            }

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        gateway = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:  # nothing is logged
                pass

            def _reply(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                sent = self.headers.get(TOKEN_HEADER) or ""
                if not hmac.compare_digest(sent.encode(), gateway.token.encode()):
                    self._reply(401, {"error": "invalid gateway token"})
                    return
                if self.path != "/chat":
                    self._reply(404, {"error": "not found"})
                    return
                try:
                    request = json.loads(raw)
                    messages = request["messages"]
                    schema = request.get("schema")
                    schema_name = request.get("schema_name") or "output"
                    if not isinstance(messages, list) or not (
                        schema is None or isinstance(schema, dict)
                    ):
                        raise ValueError
                except (ValueError, KeyError, TypeError):
                    self._reply(400, {"error": "send messages and an optional schema"})
                    return
                self._reply(*gateway.chat(messages, schema, schema_name))

        return Handler
