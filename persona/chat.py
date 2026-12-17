"""The chat: a person talks with Persona while a dream runs.

One model call answers the last message and chooses what, if anything, is worth keeping
about the person. Only those notes go on to the database. The conversation comes from the
phone with each message and is kept nowhere here: not stored, not printed, not logged.

The model call is made here, on the pipeline's host, because the private provider's own
client and the spend guard are here. The chat has a daily cap of its own.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from persona.gateway import ModelCallTimeout, ModelCaller
from persona.models import Model, Models
from persona.spend import SpendCapReached, SpendGuard

MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_TURNS = 20  # what of the conversation the model is shown
MAX_HISTORY_GIVEN = 60  # more than this in a request and it is refused
MAX_REPLY_CHARS = 8000
MAX_NOTES = 3
MAX_NOTE_CHARS = 200
MAX_BODY_BYTES = 400_000
CHAT_DAILY_CAP_USD = 1.00
CHAT_SPEND_FILE = "PERSONA_CHAT_SPEND_FILE"

CAP_REACHED = "chat_cap_reached"
TIMEOUT = "chat_timeout"
CALL_FAILED = "chat_call_failed"
REPLY_NOT_VALID = "chat_reply_not_valid"

SYSTEM_MESSAGE = """You are Persona, a personal assistant. The person is chatting with you while Persona learns about them from their own accounts. Answer the last message the way a helpful, plain-spoken assistant would: directly, briefly, with no filler.

Then decide whether the person's LAST message told you something about themselves that is worth remembering for a long time: a preference, a plan, a routine, a goal, a person in their life, something about their health, their money or their work.
- Most messages hold nothing like that. Then give no notes. A question they asked, small talk, and anything you said yourself are never notes.
- A note is one short sentence that starts with "The person" and says only what the person wrote. Do not guess and do not add to it.
- sensitive is true when the note is about health, money, family or relationships, beliefs, or anything else a person would call private.
- At most three notes.

Reply with JSON only: {"reply": "your answer", "notes": [{"text": "The person ...", "sensitive": false}]}"""

SCHEMA_NAME = "chat_turn"
SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "notes": {
            "type": "array",
            "maxItems": MAX_NOTES,
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "sensitive": {"type": "boolean"}},
                "required": ["text", "sensitive"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["reply", "notes"],
    "additionalProperties": False,
}

_SPACE = re.compile(r"\s+")
_ROLES = ("user", "assistant")


@dataclass
class Request:
    message: str
    history: list[dict]  # {"role": "user" | "assistant", "content": text}, oldest first
    model_id: str


@dataclass
class Turn:
    code: str | None  # None when the call worked, else one of the four chat codes
    reply: str = ""
    notes: list[dict] = field(default_factory=list)  # {"text": ..., "sensitive": bool}
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


def read_request(raw: bytes, chat_models: tuple[str, ...]) -> Request | None:
    """The request as the chat takes it, or None when it is not one. It never raises."""
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict) or not chat_models:
        return None
    message, history, model_id = data.get("message"), data.get("history", []), data.get("model")
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= MAX_MESSAGE_CHARS:
        return None
    if not isinstance(history, list) or len(history) > MAX_HISTORY_GIVEN:
        return None
    turns = []
    for entry in history:
        if not isinstance(entry, dict):
            return None
        role, text = entry.get("role"), entry.get("text")
        if role not in _ROLES or not isinstance(text, str) or not 1 <= len(text) <= MAX_REPLY_CHARS:
            return None
        turns.append({"role": role, "content": text})
    if model_id is None:
        model_id = chat_models[0]
    if model_id not in chat_models:
        return None
    return Request(message.strip(), turns[-MAX_HISTORY_TURNS:], model_id)


def messages_for(request: Request) -> list[dict]:
    return [{"role": "system", "content": SYSTEM_MESSAGE}, *request.history, {"role": "user", "content": request.message}]


def read_reply(text: object) -> tuple[str, list[dict]] | None:
    """The answer and the notes of one model reply, or None when it cannot be used.

    A note that does not fit is left out and the answer stands: one line of 1 to 200
    characters with a true or false beside it. At most three are kept."""
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    reply = data.get("reply")
    if not isinstance(reply, str) or not reply.strip():
        return None
    notes = []
    given = data.get("notes")
    for note in given if isinstance(given, list) else []:
        if not isinstance(note, dict) or not isinstance(note.get("text"), str):
            continue
        line = _SPACE.sub(" ", note["text"]).strip()
        if not 1 <= len(line) <= MAX_NOTE_CHARS or not line.isprintable():
            continue
        notes.append({"text": line, "sensitive": note.get("sensitive") is True})
        if len(notes) == MAX_NOTES:
            break
    return reply.strip()[:MAX_REPLY_CHARS], notes


def chat_turn(guard: SpendGuard, model: Model, caller: ModelCaller, request: Request) -> Turn:
    """One model call through the spend guard. It never raises: a call that fails comes
    back with its code."""
    turn = Turn(None)
    try:
        response: Any = guard.call(model, lambda: caller(model.id, messages_for(request), SCHEMA, SCHEMA_NAME))
        turn.tokens_in = response.usage.prompt_tokens
        turn.tokens_out = response.usage.completion_tokens
        turn.cost_usd = model.cost_usd(turn.tokens_in, turn.tokens_out)
        read = read_reply(response.choices[0].message.content)
        if read is None:
            turn.code = REPLY_NOT_VALID
        else:
            turn.reply, turn.notes = read
    except SpendCapReached:
        turn.code = CAP_REACHED
    except ModelCallTimeout:
        turn.code = TIMEOUT
    except Exception:  # the spend file, the provider, or a reply with no text
        turn.code = CALL_FAILED
    return turn


def handle(
    token_sent: str, raw: bytes, *, token: str, models: Models, guard: SpendGuard,
    caller_of: Callable[[Model], ModelCaller],
) -> tuple[int, dict]:  # fmt: skip
    """One request from the backend's chat function: the HTTP status and the reply. Only
    the backend holds the token. Nothing of a message is in an error."""
    if not token or not hmac.compare_digest(token_sent.encode(), token.encode()):
        return 401, {"error": "not allowed"}
    request = read_request(raw, models.chat_models)
    if request is None:
        return 400, {"error": "not a chat request"}
    model = models.models[request.model_id]
    try:
        caller = caller_of(model)
    except Exception:
        return 502, {"error": CALL_FAILED}
    turn = chat_turn(guard, model, caller, request)
    if turn.code == CAP_REACHED:
        return 429, {"error": CAP_REACHED}
    if turn.code is not None:
        return 502, {"error": turn.code}
    return 200, {"reply": turn.reply, "notes": turn.notes, "model": model.id}


def asgi_app(after: Callable[[], None] | None = None):
    """The chat as a web app with no framework: POST a request, get the reply as JSON.
    after runs when a request is done (the host keeps the spend file with it)."""
    from persona.config import load_config
    from persona.gateway import caller_for
    from persona.models import load_models

    config, models = load_config(), load_models()
    guard = SpendGuard(CHAT_DAILY_CAP_USD, Path(os.environ[CHAT_SPEND_FILE]))
    callers: dict[str, ModelCaller] = {}

    def caller_of(model: Model) -> ModelCaller:
        if model.provider not in callers:
            callers[model.provider] = caller_for(models.providers[model.provider], config)
        return callers[model.provider]

    async def app(scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        status, body = 405, {"error": "POST only"}
        if scope["method"] == "POST":
            raw, more = b"", True
            while more and len(raw) <= MAX_BODY_BYTES:
                part = await receive()
                raw += part.get("body", b"")
                more = part.get("more_body", False)
            headers = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope["headers"]}
            sent = headers.get("authorization", "").removeprefix("Bearer ").strip()
            if len(raw) > MAX_BODY_BYTES:
                status, body = 413, {"error": "too long"}
            else:
                status, body = await asyncio.to_thread(
                    handle, sent, raw, token=config.ingest_token, models=models, guard=guard, caller_of=caller_of
                )
        data = json.dumps(body).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": data})
        if after is not None and status == 200:
            try:
                after()
            except Exception:  # the answer was sent: a spend file that is not kept is not the person's fault
                pass

    return app
