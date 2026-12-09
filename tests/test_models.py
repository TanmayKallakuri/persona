import copy
import unittest

from persona.models import ROLES, ModelsError, build_models, load_models

GOOD = {
    "private_only_roles": ["account_reader", "extractor"],
    "providers": {
        "tinfoil": {"private": True, "api_key_setting": "tinfoil_api_key"},
        "open": {"private": False, "api_key_setting": "tinfoil_api_key"},
    },
    "models": {
        "model-a": {"provider": "tinfoil", "input_usd_per_million": 0.6, "output_usd_per_million": 1.45},
        "model-b": {"provider": "tinfoil", "input_usd_per_million": 4.0, "output_usd_per_million": 20.0},
        "model-open": {"provider": "open", "input_usd_per_million": 1.0, "output_usd_per_million": 1.0},
    },
    "roles": {role: "model-a" for role in ROLES},
}  # fmt: skip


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
    def test_the_committed_file_is_valid_and_every_role_has_a_model(self):
        models = load_models(environ={})
        for role in ROLES:
            self.assertIn(models.model_for(role).id, models.models)

    def test_an_unknown_model_fails(self):
        with self.assertRaisesRegex(ModelsError, "not listed"):
            build_models(changed(roles__site_mapper="no-such-model"), environ={})

    def test_a_missing_price_fails(self):
        with self.assertRaisesRegex(ModelsError, "no price"):
            build_models(changed(**{"models__model-a__output_usd_per_million": None}), environ={})

    def test_an_unknown_provider_fails(self):
        with self.assertRaisesRegex(ModelsError, "unknown provider"):
            build_models(changed(**{"models__model-a__provider": "nowhere"}), environ={})

    def test_a_private_only_role_on_a_non_private_provider_fails(self):
        with self.assertRaisesRegex(ModelsError, "not private"):
            build_models(changed(roles__extractor="model-open"), environ={})
        # A role that is not private-only may use it.
        models = build_models(changed(roles__site_mapper="model-open"), environ={})
        self.assertEqual(models.model_for("site_mapper").id, "model-open")

    def test_the_override_changes_one_role(self):
        models = build_models(GOOD, environ={"PERSONA_MODEL_SITE_MAPPER": "model-b"})
        self.assertEqual(models.model_for("site_mapper").id, "model-b")
        self.assertEqual(models.model_for("main").id, "model-a")

    def test_the_override_passes_the_same_validation(self):
        with self.assertRaisesRegex(ModelsError, "PERSONA_MODEL_MAIN"):
            build_models(GOOD, environ={"PERSONA_MODEL_MAIN": "no-such-model"})
        with self.assertRaisesRegex(ModelsError, "not private"):
            build_models(GOOD, environ={"PERSONA_MODEL_EXTRACTOR": "model-open"})


if __name__ == "__main__":
    unittest.main()
