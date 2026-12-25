"""Model gateway: the only way the worker reaches a model.

Listens on 127.0.0.1 on a free port, behind a random token made for the run. It takes
chat messages (and a JSON schema when one is given), calls the model inside the spend
guard, and returns the reply with its token counts. It refuses once the cap is reached.

A gateway is started for a role. It resolves the role to its model and provider from
models.toml, so the worker never names a model. Each provider has one caller function
here, and every caller takes and gives the same shapes, so a model is changed in
models.toml and nowhere else.

When it is started with a page collector, it also takes the text of the pages the worker
read, at POST /page. Without one that path is 404.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Callable

from persona.config import Config
from persona.models import RULE_PREFIX, Models, ModelsError, Provider
from persona.rules import RULES
from persona.spend import SpendCapReached, SpendFileError, SpendGuard

TOKEN_HEADER = "x-gateway-token"

# How long the gateway waits for a model reply. Lower than the worker's own limit
# (WORKER_MODEL_TIMEOUT_SECONDS in persona/runner.py), so the gateway gives up first.
MODEL_CALL_TIMEOUT_SECONDS = 75


class ModelCallTimeout(Exception):
    """The model did not reply within MODEL_CALL_TIMEOUT_SECONDS."""

# (model id, messages, schema or None, schema name) -> an OpenAI-style chat completion
ModelCaller = Callable[[str, list, dict | None, str], Any]


# What a Tinfoil call is given beyond its messages. Nothing, in the pipeline: only the reader's
# trial (scripts/compare_readers.py) puts a reply limit here, in its own process.
TINFOIL_LIMITS: dict[str, Any] = {}


def tinfoil_caller(api_key: str) -> ModelCaller:
    """A caller backed by Tinfoil's verified client. Creating it checks the enclave."""
    import openai
    from tinfoil import TinfoilAI

    client = TinfoilAI(api_key=api_key, timeout=MODEL_CALL_TIMEOUT_SECONDS)
    # No retries by the SDK. Set on the OpenAI client that TinfoilAI wraps, which reads it
    # at request time. The client is never copied: it carries the verified connection.
    client.client.max_retries = 0

    def call(model_id: str, messages: list, schema: dict | None, schema_name: str) -> Any:
        extra: dict[str, Any] = dict(TINFOIL_LIMITS)
        if schema is not None:
            extra["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema},
            }
        try:
            return client.chat.completions.create(model=model_id, messages=messages, **extra)
        except openai.APITimeoutError:
            raise ModelCallTimeout from None

    return call


# What a Claude call is given beyond its messages. Thinking cannot be switched off on
# these models and counts toward the reply's tokens, so the reply is given room for both.
# The effort is the lowest: a call has MODEL_CALL_TIMEOUT_SECONDS to answer in.
ANTHROPIC_MAX_TOKENS = 16000
ANTHROPIC_EFFORT = "low"


def _anthropic_part(part: Any) -> dict | None:
    """One part of an OpenAI-style message as a Claude content block, or None for an
    empty one (Claude refuses an empty text block)."""
    if isinstance(part, dict) and part.get("type") == "image_url":
        image = part.get("image_url")
        url = image.get("url") if isinstance(image, dict) else image
        if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
            kind, _, data = url[len("data:"):].partition(";base64,")
            return {"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}}
        if isinstance(url, str) and url:
            return {"type": "image", "source": {"type": "url", "url": url}}
        return None
    if isinstance(part, dict) and part.get("type") == "text":
        part = part.get("text")
    text = part if isinstance(part, str) else json.dumps(part, default=str)
    return {"type": "text", "text": text} if text.strip() else None


def anthropic_messages(messages: list) -> tuple[str, list[dict]]:
    """OpenAI-style chat messages as Claude takes them: the system text on its own, and
    turns that start with the user, end with the user and never repeat a role."""
    system: list[str] = []
    turns: list[dict] = []
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if content is None:  # an assistant turn that only called tools
            content = json.dumps(message.get("tool_calls") or "", default=str)
        parts = content if isinstance(content, list) else [content]
        blocks = [block for block in map(_anthropic_part, parts) if block is not None]
        if role in ("system", "developer"):
            system.extend(block["text"] for block in blocks if block["type"] == "text")
            continue
        role = "assistant" if role == "assistant" else "user"
        if not blocks:
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})
    go_on = {"type": "text", "text": "Go on."}
    if not turns or turns[0]["role"] == "assistant":
        turns.insert(0, {"role": "user", "content": [dict(go_on)]})
    if turns[-1]["role"] == "assistant":  # a reply cannot be started for Claude
        turns.append({"role": "user", "content": [dict(go_on)]})
    return "\n\n".join(system), turns


def anthropic_caller(api_key: str) -> ModelCaller:
    """A caller backed by Anthropic's API, which runs Claude. It takes and gives what
    every caller does: OpenAI-style messages in, a reply shaped like a chat completion out.
    A schema is asked for as Claude's JSON output, since Claude takes no forced tool call."""
    import anthropic

    if not api_key:
        raise ModelsError(
            "ANTHROPIC_API_KEY is not set. Put it in .env, or in the host's secret store."
        )
    client = anthropic.Anthropic(api_key=api_key, timeout=MODEL_CALL_TIMEOUT_SECONDS, max_retries=0)

    def call(model_id: str, messages: list, schema: dict | None, schema_name: str) -> Any:
        system, turns = anthropic_messages(messages)
        output: dict[str, Any] = {"effort": ANTHROPIC_EFFORT}
        if schema is not None:
            # The SDK's own helper puts a schema into the form the API takes.
            output["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        extra: dict[str, Any] = {"system": system} if system else {}
        try:
            reply = client.messages.create(
                model=model_id,
                max_tokens=ANTHROPIC_MAX_TOKENS,
                messages=turns,
                output_config=output,
                **extra,
            )
        except anthropic.APITimeoutError:
            raise ModelCallTimeout from None
        text = "".join(block.text for block in reply.content if block.type == "text")
        usage = reply.usage
        cached = (usage.cache_creation_input_tokens or 0) + (usage.cache_read_input_tokens or 0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=SimpleNamespace(
                prompt_tokens=usage.input_tokens + cached, completion_tokens=usage.output_tokens
            ),
        )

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


# One caller function per provider: provider name -> (api key or None -> ModelCaller).
PROVIDER_CALLERS: dict[str, Callable[[Any], ModelCaller]] = {
    "anthropic": anthropic_caller,
    "tinfoil": tinfoil_caller,
    "rule": lambda _no_key: rule_caller,
}


def caller_for(provider: Provider, config: Config) -> ModelCaller:
    """The caller for a provider, given its key from the Config field the provider names."""
    if provider.name not in PROVIDER_CALLERS:
        raise ModelsError(f"There is no caller function for the provider {provider.name!r}.")
    key = getattr(config, provider.api_key_setting) if provider.api_key_setting else None
    return PROVIDER_CALLERS[provider.name](key)


class Gateway:
    def __init__(
        self,
        guard: SpendGuard,
        models: Models,
        role: str,
        callers: dict[str, ModelCaller],  # provider name -> caller
        redact: tuple[str, ...] = (),
        pages: Any = None,  # a page collector: anything with take(url, text) -> bool
    ):
        self.guard = guard
        self.pages = pages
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
