"""Loads settings from .env. Key values are never printed or put in error messages."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = REPO_ROOT / ".env"

REQUIRED_KEYS = ("TINFOIL_API_KEY", "KERNEL_API_KEY", "INGEST_URL", "INGEST_TOKEN")
# For a founder's test of another browser for sign-ins (persona/cloud_browser.py).
OPTIONAL_KEYS = ("SIGNIN_BROWSER", "BROWSER_USE_API_KEY")
DEFAULT_DAILY_CAP_USD = 15.0


class ConfigError(Exception):
    """A required setting is missing or malformed."""


@dataclass(frozen=True)
class Config:
    tinfoil_api_key: str = field(repr=False)
    kernel_api_key: str = field(repr=False)
    ingest_url: str
    ingest_token: str = field(repr=False)
    daily_cap_usd: float = DEFAULT_DAILY_CAP_USD
    signin_browser: str = ""  # Kernel's, unless it names the one of persona/cloud_browser.py
    browser_use_api_key: str = field(default="", repr=False)


def settings_held(environ) -> list[str]:
    """The names of settings that are present in the mapping. Names only, never a value."""
    return [name for name in (*REQUIRED_KEYS, *OPTIONAL_KEYS) if name in environ]


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines. Blank lines and # comments are skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name.strip()] = value
    return values


def load_config(env_path: Path = ENV_PATH) -> Config:
    """Read settings from .env; a variable set in the process environment wins."""
    values = read_env_file(env_path)
    for name in (*REQUIRED_KEYS, *OPTIONAL_KEYS, "DAILY_CAP_USD"):
        if os.environ.get(name, "").strip():
            values[name] = os.environ[name].strip()

    missing = [name for name in REQUIRED_KEYS if not values.get(name)]
    if missing:
        raise ConfigError(
            f"Missing {' and '.join(missing)}. "
            f"Copy .env.example to .env and set the value in {env_path}."
        )

    raw_cap = values.get("DAILY_CAP_USD", "")
    if raw_cap == "":
        cap = DEFAULT_DAILY_CAP_USD
    else:
        try:
            cap = float(raw_cap)
        except ValueError:
            raise ConfigError("DAILY_CAP_USD must be a number of dollars, such as 5.") from None
        if not math.isfinite(cap) or cap < 0:
            raise ConfigError("DAILY_CAP_USD must be a number of dollars, zero or more.")

    return Config(
        tinfoil_api_key=values["TINFOIL_API_KEY"],
        kernel_api_key=values["KERNEL_API_KEY"],
        ingest_url=values["INGEST_URL"],
        ingest_token=values["INGEST_TOKEN"],
        daily_cap_usd=cap,
        signin_browser=values.get("SIGNIN_BROWSER", ""),
        browser_use_api_key=values.get("BROWSER_USE_API_KEY", ""),
    )
