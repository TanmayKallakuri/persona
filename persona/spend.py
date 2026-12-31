"""Spend guard: every model call goes through SpendGuard.call.

It prices each call from the token counts the API returns and the model's prices in
models.toml, keeps the day's total in a git-ignored local file, and refuses a call once
the total has reached the cap. PERSONA_SPEND_FILE names another place for that file.

Several scripts may spend at the same time (step CM): each reads and writes the file with no
other in between, so nothing that was spent is lost from the total.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows: scripts run one after another there
    fcntl = None

# Whether scripts that run at the same time can share the spend file here.
SHARED = fcntl is not None

from persona.config import DEFAULT_DAILY_CAP_USD, REPO_ROOT
from persona.models import Model

SPEND_PATH = REPO_ROOT / ".spend.json"
# Set on a host whose machine starts clean each time: the day's total has to be in a place
# that lasts, or the cap would never be reached there.
SPEND_FILE = "PERSONA_SPEND_FILE"


def spend_path(environ=None) -> Path:
    """Where the day's total is kept: the file named by PERSONA_SPEND_FILE, or the one in
    the repo folder."""
    named = (os.environ if environ is None else environ).get(SPEND_FILE, "").strip()
    return Path(named) if named else SPEND_PATH


@contextmanager
def _alone(path: Path) -> Iterator[None]:
    """Hold the spend file for this process and thread alone. The lock is a file in this
    machine's temp folder: a host's Volume may not know locks."""
    if not SHARED:
        yield
        return
    name = hashlib.sha256(str(path.absolute()).encode()).hexdigest()[:16]
    with open(Path(tempfile.gettempdir()) / f"persona-spend-{name}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # let go when the file is closed, or its process ends
        yield


class SpendCapReached(Exception):
    """The day's total has reached the cap, so the call was not made."""


class SpendFileError(Exception):
    """The spend file cannot be read, so no call is allowed until it is fixed."""


class SpendGuard:
    def __init__(self, cap_usd: float = DEFAULT_DAILY_CAP_USD, path: Path | None = None) -> None:
        self.cap_usd = cap_usd
        self.path = spend_path() if path is None else path

    def total_today(self) -> float:
        with _alone(self.path):
            return self._total()

    def _total(self) -> float:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if not self.path.parent.is_dir():
                # Found before a call is made: a call that cannot be recorded is not made.
                raise SpendFileError(
                    f"The folder for the spend file {self.path} is missing, so no call is allowed."
                ) from None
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
        with _alone(self.path):
            total = self._total() + cost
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
