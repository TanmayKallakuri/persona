"""Model gateway: the only way the worker reaches a model.

Listens on 127.0.0.1 on a free port, behind a random token made for the run. It takes
chat messages (and a JSON schema when one is given), calls the model inside the spend
guard, and returns the reply with its token counts. It refuses once the cap is reached.

A gateway is started for a role. It resolves the role to its model and provider from
models.toml, so the worker never names a model. Each provider has one caller function
here, and every caller takes and gives the same shapes, so a model is changed in
models.toml and nowhere else.

When it is started with a page collector, it also takes the text of the pages the worker
read, at POST /page. Without one that path is 404. The same goes for the hands of the person's
agent (persona/agent.py), at POST /hands: with them, what they blank out is taken out of every
message before the model gets it.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Callable

from persona.config import Config
from persona.models import RULE_PREFIX, Models, ModelsError, Provider
from persona.rules import RULES
from persona.spend import SpendCapReached, SpendFileError, SpendGuard

TOKEN_HEADER = "x-gateway-token"

# The model takes the time it needs (a founder's word of 30 December 2026). This only ends a
# call whose connection hangs. Lower than the worker's own limit
# (WORKER_MODEL_TIMEOUT_SECONDS in persona/runner.py), so the gateway gives up first.
MODEL_CALL_TIMEOUT_SECONDS = 600
# Several sign-ins may ask the model at once. A call the provider turned away because it has
# too many (429) was not made and costs nothing: it is asked again after these waits, which
# with the call itself stay below the worker's limit. No other failed call is asked again, and
# none with a shorter time limit of its own: there a person or a page waits for the answer.
BUSY_WAITS = (5, 15)


class ModelCallTimeout(Exception):
    """The model did not reply within the caller's time limit."""

# (model id, messages, schema or None, schema name) -> an OpenAI-style chat completion
ModelCaller = Callable[[str, list, dict | None, str], Any]


def tinfoil_caller(api_key: str, seconds: int = MODEL_CALL_TIMEOUT_SECONDS) -> ModelCaller:
    """A caller backed by Tinfoil's verified client. Creating it checks the enclave."""
    import openai
    from tinfoil import TinfoilAI

    client = TinfoilAI(api_key=api_key, timeout=seconds)
    # No retries by the SDK. Set on the OpenAI client that TinfoilAI wraps, which reads it
    # at request time. The client is never copied: it carries the verified connection.
    client.client.max_retries = 0
    waits = BUSY_WAITS if seconds >= MODEL_CALL_TIMEOUT_SECONDS else ()

    def call(model_id: str, messages: list, schema: dict | None, schema_name: str) -> Any:
        extra: dict[str, Any] = {}
        if schema is not None:
            extra["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema},
            }
        for wait in (*waits, None):
            try:
                return client.chat.completions.create(model=model_id, messages=messages, **extra)
            except openai.APITimeoutError:
                raise ModelCallTimeout from None
            except openai.RateLimitError:
                if wait is None:
                    raise
                time.sleep(wait)

    return call


def _rule_completion(text: str) -> Any:
    """A rule's text shaped like a chat completion, with no tokens used."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0),
    )


def rule_caller(model_id: str, messages: list, schema: dict | None, schema_name: str) -> Any:
    """Run the rule named after "rule:" and return its text shaped like a chat completion.

    No tokens are used, so a rule goes through the spend guard and the gateway as a model
    does and costs nothing.
    """
    return _rule_completion(RULES[model_id.removeprefix(RULE_PREFIX)](messages))


def job_rule_caller(rule: Callable[[list], str]) -> ModelCaller:
    """A caller for one job, backed by a rule object made for that job."""

    def call(model_id: str, messages: list, schema: dict | None, schema_name: str) -> Any:
        return _rule_completion(rule(messages))

    return call


# One caller function per provider: provider name -> (api key or None, and a time limit when
# one is given -> ModelCaller).
PROVIDER_CALLERS: dict[str, Callable[..., ModelCaller]] = {
    "tinfoil": tinfoil_caller,
    "rule": lambda *_no_key: rule_caller,
}


def caller_for(provider: Provider, config: Config, seconds: int = MODEL_CALL_TIMEOUT_SECONDS) -> ModelCaller:
    """The caller for a provider, given its key from the Config field the provider names.
    seconds is how long one call may take."""
    if provider.name not in PROVIDER_CALLERS:
        raise ModelsError(f"There is no caller function for the provider {provider.name!r}.")
    key = getattr(config, provider.api_key_setting) if provider.api_key_setting else None
    return PROVIDER_CALLERS[provider.name](key, seconds)


class Gateway:
    def __init__(
        self,
        guard: SpendGuard,
        models: Models,
        role: str,
        callers: dict[str, ModelCaller],  # provider name -> caller
        redact: tuple[str, ...] = (),
        pages: Any = None,  # a page collector: anything with take(url, text) -> bool
        hands: Any = None,  # what the person's agent can ask for: take(asked) -> dict, blanked(messages)
    ):
        self.guard = guard
        self.pages = pages
        self.hands = hands
        self.role = role
        self.model = models.model_for(role)
        if self.model.provider not in callers:
            raise ModelsError(f"No caller was given for the provider {self.model.provider!r}.")
        self.call_model = callers[self.model.provider]
        self.redact = tuple(value for value in redact if value)
        self.token = secrets.token_urlsafe(32)
        self.calls = 0
        self.timeouts = 0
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
        if self.hands is not None:
            messages = self.hands.blanked(messages)
        with self._lock:
            try:
                response = self.guard.call(
                    self.model, lambda: self.call_model(self.model.id, messages, schema, schema_name)
                )
            except SpendCapReached as error:
                return 402, {"error": str(error)}
            except SpendFileError as error:
                return 500, {"error": str(error)}
            except ModelCallTimeout:
                # No token counts came back, so nothing is added to the cost.
                self.timeouts += 1
                return 504, {
                    "error": f"the model did not reply within {MODEL_CALL_TIMEOUT_SECONDS} seconds"
                }
            except Exception as error:
                message = self._clean(f"{type(error).__name__}: {error}")[:800]
                return 502, {"error": message}
            usage = response.usage
            self.calls += 1
            self.tokens_in += usage.prompt_tokens
            self.tokens_out += usage.completion_tokens
            self.cost_usd += self.model.cost_usd(usage.prompt_tokens, usage.completion_tokens)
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
                if self.path == "/page" and gateway.pages is not None:
                    try:
                        page = json.loads(raw)
                        url, text = page["url"], page["text"]
                    except (ValueError, KeyError, TypeError):
                        url, text = None, None
                    if gateway.pages.take(url, text):
                        self._reply(200, {"taken": True})
                    else:
                        self._reply(409, {"error": "the page was not taken"})
                    return
                if self.path == "/hands" and gateway.hands is not None:
                    try:
                        asked = json.loads(raw)
                    except ValueError:
                        asked = None
                    self._reply(200, gateway.hands.take(asked))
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
