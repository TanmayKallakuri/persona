import copy
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import models as models_module
from persona.config import Config
from persona.gateway import caller_for, rule_caller
from persona.models import MODELS_PATH, PROVIDERS, ROLES, ModelsError, Provider, build_models, load_models
from persona.rules import RULES, first_job
from persona.spend import SpendGuard

GOOD = {
    "private_only_roles": ["account_reader", "extractor"],
    "models": {
        "model-a": {"provider": "tinfoil", "input_usd_per_million": 0.6, "output_usd_per_million": 1.45},
        "model-b": {"provider": "tinfoil", "input_usd_per_million": 4.0, "output_usd_per_million": 20.0},
        "model-open": {"provider": "open", "input_usd_per_million": 1.0, "output_usd_per_million": 1.0},
    },
    "roles": {role: "model-a" for role in ROLES},
}  # fmt: skip

# A made-up provider that is not private, so the private-only check has something to refuse.
OPEN = Provider("open", private=False, api_key_setting="tinfoil_api_key")


def changed(**changes):
    data = copy.deepcopy(GOOD)
    for path, value in changes.items():
        *parents, last = path.split("__")
        target = data
        for name in parents:
            target = target[name]
        if value is None:
            del target[last]
        else:
            target[last] = value
    return data


class ModelsTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(models_module.PROVIDERS, {"open": OPEN})
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_committed_file_is_valid_and_every_role_has_a_model(self):
        models = load_models(environ={})
        for role in ROLES:
            self.assertIn(models.model_for(role).id, models.models)

    def test_the_committed_file_puts_a_rule_in_the_main_slot_at_price_zero(self):
        models = load_models(environ={})
        main = models.model_for("main")
        self.assertEqual(main.id, "rule:first_job")
        self.assertEqual(main.provider, "rule")
        self.assertEqual((main.input_usd_per_million, main.output_usd_per_million), (0.0, 0.0))
        self.assertEqual(main.cost_usd(1_000_000, 1_000_000), 0.0)
        provider = models.provider_for("main")
        self.assertEqual((provider.name, provider.private, provider.api_key_setting), ("rule", True, None))

    def test_the_committed_file_names_one_private_model_for_every_model_job_and_the_chat(self):
        models = load_models(environ={})
        jobs = ("site_mapper", "extractor", "trait_maker")
        self.assertEqual({models.model_for(role).id for role in jobs}, {"kimi-k3-1-pro"})
        self.assertEqual(models.chat_models, ("kimi-k3-1-pro",))
        # Nothing else is listed but the two rules, so no other model can be named.
        self.assertEqual(set(models.models), {"kimi-k3-1-pro", "rule:first_job", "rule:reader_walk"})
        model, provider = models.model_for("extractor"), models.provider_for("extractor")
        self.assertEqual((model.input_usd_per_million, model.output_usd_per_million), (4.00, 20.00))
        self.assertEqual((provider.name, provider.private, provider.api_key_setting), ("tinfoil", True, "tinfoil_api_key"))

    def test_the_roles_that_read_a_users_data_are_private_only(self):
        models = load_models(environ={})
        self.assertIn("trait_maker", ROLES)
        self.assertEqual(models.private_only_roles, ("account_reader", "extractor", "trait_maker"))
        self.assertTrue(models.provider_for("account_reader").private)
        # A committed file that lists a model on a provider that is not private and names it is refused.
        with MODELS_PATH.open("rb") as file:
            data = tomllib.load(file)
        data["models"]["model-open"] = GOOD["models"]["model-open"]
        with self.assertRaisesRegex(ModelsError, "not private"):
            build_models({**data, "model": "model-open"}, environ={})
        for role in ("extractor", "trait_maker"):
            self.assertTrue(models.provider_for(role).private)
            with self.assertRaisesRegex(ModelsError, "not private"):
                build_models(data, environ={f"PERSONA_MODEL_{role.upper()}": "model-open"})

    def test_the_only_provider_of_a_model_is_the_private_one(self):
        with MODELS_PATH.open("rb") as file:
            data = tomllib.load(file)
        self.assertEqual(set(PROVIDERS) - {"open"}, {"tinfoil", "rule"})
        data["models"]["claude-opus-5-6"] = {**GOOD["models"]["model-b"], "provider": "anthropic"}
        with self.assertRaisesRegex(ModelsError, "unknown provider"):
            build_models({**data, "model": "claude-opus-5-6"}, environ={})
        # A file that asks for a private-only trait maker is still held to it.
        with self.assertRaises(ModelsError):
            build_models(
                changed(
                    private_only_roles=["account_reader", "extractor", "trait_maker"],
                    roles__trait_maker="model-open",
                )
            )

    def test_the_provider_facts_are_in_code(self):
        self.assertEqual(
            PROVIDERS["tinfoil"], Provider("tinfoil", private=True, api_key_setting="tinfoil_api_key")
        )
        self.assertEqual(PROVIDERS["rule"], Provider("rule", private=True, api_key_setting=None))

    def test_a_providers_section_in_the_file_fails(self):
        section = {"tinfoil": {"private": True, "api_key_setting": "tinfoil_api_key"}}
        with self.assertRaisesRegex(ModelsError, "live in code"):
            build_models(changed(providers=section), environ={})

    def test_an_unknown_model_fails(self):
        with self.assertRaisesRegex(ModelsError, "not listed"):
            build_models(changed(roles__site_mapper="no-such-model"), environ={})

    def test_a_missing_price_fails(self):
        with self.assertRaisesRegex(ModelsError, "no price"):
            build_models(changed(**{"models__model-a__output_usd_per_million": None}), environ={})

    def test_an_unknown_provider_fails(self):
        with self.assertRaisesRegex(ModelsError, "unknown provider"):
            build_models(changed(**{"models__model-a__provider": "nowhere"}), environ={})

    def test_a_model_cannot_be_on_the_provider_rule(self):
        with self.assertRaisesRegex(ModelsError, "cannot be on the provider 'rule'"):
            build_models(changed(**{"models__model-a__provider": "rule"}), environ={})

    def test_a_role_may_name_a_rule_and_an_unknown_rule_fails(self):
        models = build_models(changed(roles__main="rule:first_job"), environ={})
        self.assertEqual(models.model_for("main").provider, "rule")
        self.assertEqual(models.model_for("site_mapper").id, "model-a")
        with self.assertRaisesRegex(ModelsError, "not registered in RULES"):
            build_models(changed(roles__main="rule:no_such_rule"), environ={})
        with self.assertRaisesRegex(ModelsError, "not registered in RULES"):
            build_models(changed(roles__main="rule:"), environ={})

    def test_a_private_only_role_may_use_a_rule(self):
        models = build_models(changed(roles__extractor="rule:first_job"), environ={})
        self.assertEqual(models.model_for("extractor").id, "rule:first_job")

    def test_a_private_only_role_on_a_non_private_provider_fails(self):
        with self.assertRaisesRegex(ModelsError, "not private"):
            build_models(changed(roles__extractor="model-open"), environ={})
        # Roles that are not private-only may use it.
        models = build_models(changed(private_only_roles=[], roles={role: "model-open" for role in ROLES}), environ={})
        self.assertEqual(models.model_for("site_mapper").id, "model-open")

    def test_the_one_model_fills_every_role_that_names_nothing_and_the_chat(self):
        rules = {"main": "rule:first_job", "account_reader": "rule:reader_walk"}
        for name in ("model-a", "model-b"):
            models = build_models({**changed(roles=rules), "model": name}, environ={})
            self.assertEqual({models.model_for(role).id for role in ("site_mapper", "extractor", "trait_maker")}, {name})
            self.assertEqual((models.model_for("main").provider, models.chat_models), ("rule", (name,)))
        with self.assertRaisesRegex(ModelsError, "names no model for the role 'site_mapper'"):
            build_models(changed(roles=rules), environ={})
        with self.assertRaisesRegex(ModelsError, "not listed"):
            build_models({**changed(roles=rules), "model": "no-such-model"}, environ={})

    def test_a_second_model_is_refused_in_the_file_and_in_an_override(self):
        with self.assertRaisesRegex(ModelsError, "One model does every job"):
            build_models(changed(roles__site_mapper="model-b"), environ={})
        with self.assertRaisesRegex(ModelsError, "One model does every job"):
            build_models(GOOD, environ={"PERSONA_MODEL_SITE_MAPPER": "model-b"})

    def test_the_override_moves_every_model_job_at_once(self):
        environ = {f"PERSONA_MODEL_{role.upper()}": "model-b" for role in ROLES}
        models = build_models(GOOD, environ=environ)
        self.assertEqual({models.model_for(role).id for role in ROLES}, {"model-b"})
        self.assertEqual(models.chat_models, ("model-b",))

    def test_the_override_takes_a_rule_the_same_way(self):
        models = build_models(GOOD, environ={"PERSONA_MODEL_MAIN": "rule:first_job"})
        self.assertEqual(models.model_for("main").provider, "rule")
        with self.assertRaisesRegex(ModelsError, "PERSONA_MODEL_MAIN"):
            build_models(GOOD, environ={"PERSONA_MODEL_MAIN": "rule:no_such_rule"})

    def test_the_override_passes_the_same_validation(self):
        with self.assertRaisesRegex(ModelsError, "PERSONA_MODEL_MAIN"):
            build_models(GOOD, environ={"PERSONA_MODEL_MAIN": "no-such-model"})
        with self.assertRaisesRegex(ModelsError, "not private"):
            build_models(GOOD, environ={"PERSONA_MODEL_EXTRACTOR": "model-open"})


class RuleCallerTest(unittest.TestCase):
    MESSAGES = [
        {"role": "system", "content": "made up"},
        {"role": "user", "content": '{"candidates": [{"id": "c1"}, {"id": "c2"}], "jobs": []}'},
    ]

    def test_first_job_picks_the_first_candidate_or_stops(self):
        self.assertEqual(RULES["first_job"], first_job)
        self.assertEqual(first_job(self.MESSAGES), '{"choice": "c1"}')
        none = [{"role": "user", "content": '{"candidates": [], "jobs": []}'}]
        self.assertEqual(first_job(none), '{"choice": "stop"}')

    def test_the_rule_caller_returns_the_completion_shape_with_no_tokens(self):
        config = Config(
            tinfoil_api_key="dummy-tinfoil", kernel_api_key="dummy-kernel",
            ingest_url="https://ingest.invalid", ingest_token="dummy-ingest",
        )  # fmt: skip
        caller = caller_for(PROVIDERS["rule"], config)
        self.assertIs(caller, rule_caller)
        response = caller("rule:first_job", self.MESSAGES, {"type": "object"}, "choice")
        self.assertEqual(response.choices[0].message.content, '{"choice": "c1"}')
        self.assertEqual((response.usage.prompt_tokens, response.usage.completion_tokens), (0, 0))

    def test_a_rule_goes_through_the_spend_guard_and_costs_nothing(self):
        models = load_models(environ={})
        with tempfile.TemporaryDirectory() as folder:
            guard = SpendGuard(cap_usd=1.0, path=Path(folder) / "spend.json")
            priced = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=1000))
            guard.call(models.model_for("site_mapper"), lambda: priced)
            before = guard.total_today()
            self.assertGreater(before, 0)
            model = models.model_for("main")
            response = guard.call(model, lambda: rule_caller(model.id, self.MESSAGES, None, ""))
            self.assertEqual(response.choices[0].message.content, '{"choice": "c1"}')
            self.assertEqual(guard.total_today(), before)
            # The cap still applies to a rule: a reached cap refuses the call.
            from persona.spend import SpendCapReached

            with self.assertRaises(SpendCapReached):
                SpendGuard(cap_usd=before, path=guard.path).call(model, lambda: None)


if __name__ == "__main__":
    unittest.main()
