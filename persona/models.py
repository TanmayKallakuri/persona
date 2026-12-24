"""Loads and checks models.toml: which model each role uses and what each model costs.

No role is tied to a model in code. To try another model for one command, set
PERSONA_MODEL_<ROLE> to the id of a model the file lists. The override
goes through the same checks as the file.

The provider facts live here, in PROVIDERS, not in the file. A role may name a rule from
persona/rules.py in place of a model: rule:<name>.
"""

from __future__ import annotations

import math
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from persona.config import REPO_ROOT
from persona.rules import JOB_RULES, RULES

MODELS_PATH = REPO_ROOT / "models.toml"
ROLES = ("main", "site_mapper", "account_reader", "extractor", "trait_maker")
OVERRIDE_PREFIX = "PERSONA_MODEL_"
JOB_RULE_ROLE = "account_reader"  # the one role a rule from JOB_RULES may fill


class ModelsError(Exception):
    """models.toml, or an override of it, is missing something or names something unknown."""


@dataclass(frozen=True)
class Provider:
    name: str
    private: bool  # true when the provider is an attested enclave
    api_key_setting: str | None  # the Config field that holds its key, or None when it has none


RULE_PROVIDER = "rule"
RULE_PREFIX = "rule:"

PROVIDERS: dict[str, Provider] = {
    # Anthropic's API, which runs Claude. It is no enclave: what a role sends there leaves
    # the private path.
    "anthropic": Provider("anthropic", private=False, api_key_setting="anthropic_api_key"),
    # No model in models.toml is on Tinfoil now. The provider stays for one that is put back.
    "tinfoil": Provider("tinfoil", private=True, api_key_setting="tinfoil_api_key"),
    # A rule is code in this process: nothing leaves the laptop, and it has no key.
    RULE_PROVIDER: Provider(RULE_PROVIDER, private=True, api_key_setting=None),
}


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    input_usd_per_million: float
    output_usd_per_million: float

    def cost_usd(self, input_tokens: int, output_tokens: int) -> float:
        return (
            input_tokens * self.input_usd_per_million
            + output_tokens * self.output_usd_per_million
        ) / 1_000_000


@dataclass(frozen=True)
class Models:
    providers: dict[str, Provider]
    models: dict[str, Model]
    roles: dict[str, str]  # role -> model id
    private_only_roles: tuple[str, ...]
    chat_models: tuple[str, ...] = ()  # what a person may pick for the chat, the default first

    def model_for(self, role: str) -> Model:
        if role not in self.roles:
            raise ModelsError(f"Unknown role {role!r}. The roles are {', '.join(ROLES)}.")
        return self.models[self.roles[role]]

    def provider_for(self, role: str) -> Provider:
        return self.providers[self.model_for(role).provider]


def _table(data: Mapping, name: str) -> Mapping:
    value = data.get(name)
    if not isinstance(value, Mapping) or not value:
        raise ModelsError(f"models.toml has no [{name}] section.")
    return value


def _price(entry: Mapping, model_id: str, name: str) -> float:
    value = entry.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ModelsError(f"Model {model_id!r} has no price {name}.")
    if not math.isfinite(value) or value < 0:
        raise ModelsError(f"Model {model_id!r}: {name} must be a number, zero or more.")
    return float(value)


def build_models(data: Mapping, environ: Mapping[str, str] | None = None) -> Models:
    """Check the parsed file plus any PERSONA_MODEL_<ROLE> override. Raises ModelsError."""
    environ = os.environ if environ is None else environ
    if "providers" in data:
        raise ModelsError(
            "models.toml has a providers section. Provider facts live in code, "
            "in PROVIDERS in persona/models.py. Remove the section."
        )
    providers = dict(PROVIDERS)

    models: dict[str, Model] = {}
    for model_id, entry in _table(data, "models").items():
        if not isinstance(entry, Mapping):
            raise ModelsError(f"Model {model_id!r} is not a table.")
        provider = entry.get("provider")
        if provider not in providers:
            raise ModelsError(f"Model {model_id!r} names the unknown provider {provider!r}.")
        if provider == RULE_PROVIDER:
            raise ModelsError(
                f"Model {model_id!r} cannot be on the provider {RULE_PROVIDER!r}. "
                f"A role names a rule as {RULE_PREFIX}<name>."
            )
        models[model_id] = Model(
            model_id,
            provider,
            _price(entry, model_id, "input_usd_per_million"),
            _price(entry, model_id, "output_usd_per_million"),
        )

    file_roles = _table(data, "roles")
    unknown = sorted(set(file_roles) - set(ROLES))
    if unknown:
        raise ModelsError(f"models.toml has an unknown role: {', '.join(unknown)}.")
    roles: dict[str, str] = {}
    for role in ROLES:
        source = "models.toml"
        model_id = file_roles.get(role)
        override_name = OVERRIDE_PREFIX + role.upper()
        override = (environ.get(override_name) or "").strip()
        if override:
            source, model_id = override_name, override
        if not model_id:
            raise ModelsError(f"models.toml names no model for the role {role!r}.")
        if isinstance(model_id, str) and model_id.startswith(RULE_PREFIX):
            # A rule needs no [models] entry: it is a model on the provider rule, at price 0.
            # A rule made per job can fill the account_reader role only.
            known, where = set(RULES), "RULES"
            if role == JOB_RULE_ROLE:
                known, where = known | set(JOB_RULES), "RULES or JOB_RULES"
            if model_id.removeprefix(RULE_PREFIX) not in known:
                raise ModelsError(
                    f"The role {role!r} names the rule {model_id!r} ({source}), "
                    f"which is not registered in {where} in persona/rules.py."
                )
            models[model_id] = Model(model_id, RULE_PROVIDER, 0.0, 0.0)
        if model_id not in models:
            raise ModelsError(
                f"The role {role!r} names the model {model_id!r} ({source}), "
                "which is not listed in models.toml."
            )
        roles[role] = model_id

    private_only = data.get("private_only_roles")
    if not isinstance(private_only, list) or not all(r in ROLES for r in private_only):
        raise ModelsError(f"private_only_roles must be a list of roles from {', '.join(ROLES)}.")
    for role in private_only:
        provider = providers[models[roles[role]].provider]
        if not provider.private:
            raise ModelsError(
                f"The role {role!r} is private-only, but its model {roles[role]!r} "
                f"is on the provider {provider.name!r}, which is not private."
            )

    # The chat's models. A person's own words go to them, on whichever provider each is on.
    chat = data.get("chat_models", [])
    if not isinstance(chat, list) or not all(isinstance(m, str) for m in chat) or len(set(chat)) != len(chat):
        raise ModelsError("chat_models must be a list of model ids, each named once.")
    for model_id in chat:
        if model_id not in models or model_id.startswith(RULE_PREFIX):
            raise ModelsError(f"chat_models names {model_id!r}, which is not listed in models.toml.")

    return Models(providers, models, roles, tuple(private_only), tuple(chat))


def load_models(path: Path = MODELS_PATH, environ: Mapping[str, str] | None = None) -> Models:
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise ModelsError(f"{path} is missing.") from None
    except tomllib.TOMLDecodeError as error:
        raise ModelsError(f"{path} is not valid TOML: {error}") from None
    return build_models(data, environ)
