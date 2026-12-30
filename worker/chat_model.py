"""The worker's only model client: every call goes to the main process's gateway.

The worker holds no model key. The gateway calls the model through Tinfoil's verified
client inside the spend guard and returns the reply with its token counts.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

import httpx
from browser_use.llm.exceptions import ModelProviderError
from browser_use.llm.messages import BaseMessage
from browser_use.llm.openai.serializer import OpenAIMessageSerializer
from browser_use.llm.schema import SchemaOptimizer
from browser_use.llm.views import ChatInvokeCompletion, ChatInvokeUsage

TOKEN_HEADER = "x-gateway-token"


def strip_code_fence(text: str) -> str:
    """Some models wrap JSON in a markdown code fence."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


class GatewayChat:
    """A Browser Use chat model backed by the gateway."""

    _verified_api_keys = True  # there is no key here to verify
    model = "persona-gateway"  # the worker never names a model: the gateway picks it

    def __init__(
        self,
        gateway_url: str,
        gateway_token: str,
        on_invalid_reply: Callable[[str], None] | None = None,
    ) -> None:
        self._url = gateway_url.rstrip("/") + "/chat"
        self._token = gateway_token
        # The gateway gives up on a reply before this, and says so.
        self._timeout = int(os.environ.get("PERSONA_LLM_TIMEOUT_SECONDS", "300"))
        # Called with the reply text when a reply fails the reply schema, before the raise.
        self._on_invalid_reply = on_invalid_reply
        self.tokens_in = 0
        self.tokens_out = 0
        self.last_reply = ""

    async def post_page(self, url: str, text: str) -> int:
        """Give the main process the text of a page. Returns the HTTP status, or 0 when
        the gateway could not be reached."""
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=300) as client:
                response = await client.post(
                    self._url.removesuffix("/chat") + "/page",
                    json={"url": url, "text": text},
                    headers={TOKEN_HEADER: self._token},
                )
        except httpx.HTTPError:
            return 0
        return response.status_code

    async def ask_hands(self, asked: dict) -> dict:
        """Have the main process do one thing (persona/agent.py): type, end the sign-in or
        read a page. It may wait for a mailed code or for a model call of its own."""
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=self._timeout) as client:
                response = await client.post(
                    self._url.removesuffix("/chat") + "/hands", json=asked, headers={TOKEN_HEADER: self._token}
                )
            reply = response.json()
        except (httpx.HTTPError, ValueError):
            return {}
        return reply if response.status_code == 200 and isinstance(reply, dict) else {}

    @property
    def provider(self) -> str:
        return "persona-gateway"

    @property
    def name(self) -> str:
        return self.model

    @property
    def model_name(self) -> str:
        return self.model

    async def ainvoke(
        self, messages: list[BaseMessage], output_format: type | None = None, **kwargs: Any
    ) -> ChatInvokeCompletion:
        payload: dict[str, Any] = {
            "messages": json.loads(
                json.dumps(OpenAIMessageSerializer.serialize_messages(messages), default=str)
            )
        }
        if output_format is not None:
            payload["schema"] = SchemaOptimizer.create_optimized_json_schema(output_format)
            payload["schema_name"] = output_format.__name__

        try:
            # trust_env=False: the gateway is on 127.0.0.1, never through a proxy.
            async with httpx.AsyncClient(trust_env=False, timeout=self._timeout) as client:
                response = await client.post(
                    self._url, json=payload, headers={TOKEN_HEADER: self._token}
                )
        except httpx.HTTPError as error:
            raise ModelProviderError(
                message=f"gateway unreachable: {type(error).__name__}", model=self.name
            ) from None

        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code != 200:
            raise ModelProviderError(
                message=str(data.get("error") or f"gateway replied {response.status_code}"),
                status_code=response.status_code,
                model=self.name,
            )

        content = data["content"]
        self.last_reply = content
        self.tokens_in += data["tokens_in"]
        self.tokens_out += data["tokens_out"]
        usage = ChatInvokeUsage(
            prompt_tokens=data["tokens_in"],
            prompt_cached_tokens=None,
            prompt_cache_creation_tokens=None,
            prompt_image_tokens=None,
            completion_tokens=data["tokens_out"],
            total_tokens=data["tokens_in"] + data["tokens_out"],
        )
        if output_format is None:
            return ChatInvokeCompletion(completion=content, usage=usage)
        try:
            parsed = output_format.model_validate_json(strip_code_fence(content))
        except ValueError as error:
            if self._on_invalid_reply is not None:
                self._on_invalid_reply(content)
            raise ModelProviderError(
                message=f"the model reply did not match the schema: {str(error)[:300]}",
                model=self.name,
            ) from None
        return ChatInvokeCompletion(completion=parsed, usage=usage)
