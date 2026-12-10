"""Rules that can fill a role in place of a model.

A rule takes the chat messages a model would be sent and returns the reply text. A role
names one in models.toml as rule:<name>.
"""

from __future__ import annotations

import json
from typing import Callable


def first_job(messages: list) -> str:
    """The main slot's first rule: pick the first candidate, or stop when there is none."""
    content = next(m["content"] for m in reversed(messages) if m.get("role") == "user")
    candidates = json.loads(content)["candidates"]
    return json.dumps({"choice": candidates[0]["id"] if candidates else "stop"})


RULES: dict[str, Callable[[list], str]] = {"first_job": first_job}
