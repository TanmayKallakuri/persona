"""Spend guard: every model call goes through SpendGuard.call.

It prices each call from the token counts the API returns and the model's prices in
models.toml, keeps the day's total in a git-ignored local file, and refuses a call once
the total has reached the cap.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Callable

from persona.config import DEFAULT_DAILY_CAP_USD, REPO_ROOT
from persona.models import Model

SPEND_PATH = REPO_ROOT / ".spend.json"


class SpendCapReached(Exception):
    """The day's total has reached the cap, so the call was not made."""


class SpendFileError(Exception):
    """The spend file cannot be read, so no call is allowed until it is fixed."""


class SpendGuard:
    def __init__(self, cap_usd: float = DEFAULT_DAILY_CAP_USD, path: Path = SPEND_PATH) -> None:
        self.cap_usd = cap_usd
        self.path = path

    def total_today(self) -> float:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return 0.0
        try:
            data = json.loads(text)
            if data["date"] != date.today().isoformat():
                return 0.0
            return float(data["total_usd"])
        except (ValueError, KeyError, TypeError):
            raise SpendFileError(
                f"Cannot read the spend total in {self.path}. Fix or delete the file."
            ) from None

    def check(self) -> None:
        total = self.total_today()
        if total >= self.cap_usd:
            raise SpendCapReached(
                f"Daily spend cap reached: ${total:.6f} spent today, cap is ${self.cap_usd:.2f}. "
                "The model was not called."
            )

    def record(self, model: Model, input_tokens: int, output_tokens: int) -> float:
        """Add one call's cost to the day's total and return that cost."""
        cost = model.cost_usd(input_tokens, output_tokens)
        total = self.total_today() + cost
        self.path.write_text(
            json.dumps({"date": date.today().isoformat(), "total_usd": total}),
            encoding="utf-8",
        )
        return cost

    def call(self, model: Model, make_call: Callable[[], Any]) -> Any:
        """Run one model call if under the cap, then record what it cost.

        make_call must return an OpenAI-style response with usage.prompt_tokens
        and usage.completion_tokens.
        """
        self.check()
        response = make_call()
        usage = getattr(response, "usage", None)
        if usage is None:
            raise RuntimeError("The API returned no token counts, so the call cannot be priced.")
        self.record(model, usage.prompt_tokens, usage.completion_tokens)
        return response
