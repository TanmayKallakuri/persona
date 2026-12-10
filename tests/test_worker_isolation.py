"""Step 3c: the worker is given no keys, and a run's totals include a late model call."""

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import runner
from persona.config import REQUIRED_KEYS, Config, settings_held
from persona.gateway import MODEL_CALL_TIMEOUT_SECONDS, TOKEN_HEADER
from persona.models import build_models
from persona.spend import SpendGuard

MODELS = {
    "private_only_roles": [],
    "providers": {"tinfoil": {"private": True, "api_key_setting": "tinfoil_api_key"}},
    "models": {
        "model-a": {"provider": "tinfoil", "input_usd_per_million": 1.0, "output_usd_per_million": 2.0},
    },
    "roles": {
        "main": "model-a", "site_mapper": "model-a", "account_reader": "model-a",
        "extractor": "model-a",
    },
}  # fmt: skip


class SettingsHeldTest(unittest.TestCase):
    def test_returns_the_names_present_and_nothing_from_the_values(self):
        environ = {"KERNEL_API_KEY": "dummy-one", "INGEST_TOKEN": "dummy-two", "PATH": "x"}
        held = settings_held(environ)
        self.assertEqual(sorted(held), ["INGEST_TOKEN", "KERNEL_API_KEY"])
        self.assertNotIn("dummy", " ".join(held))
        self.assertEqual(list(settings_held({"PATH": "x"})), [])
        self.assertEqual(sorted(settings_held(dict.fromkeys(REQUIRED_KEYS, ""))), sorted(REQUIRED_KEYS))


class WorkerEnvironmentTest(unittest.TestCase):
    def test_holds_the_two_switches_and_none_of_the_required_keys(self):
        gateway = SimpleNamespace(address="http://127.0.0.1:1", token="gateway-token")
        with mock.patch.dict(os.environ, dict.fromkeys(REQUIRED_KEYS, "dummy")):
            env = runner.worker_environment(
                "ws://cdp.invalid", gateway, "site", "https://shop.example.com/", Path("workdir")
            )
        self.assertEqual(env["PYTHON_DOTENV_DISABLED"], "1")
        self.assertEqual(
            env["PERSONA_LLM_TIMEOUT_SECONDS"], str(runner.WORKER_MODEL_TIMEOUT_SECONDS)
        )
        self.assertEqual(settings_held(env), [])
        self.assertNotIn("dummy", env.values())

    def test_holds_no_proxy_and_a_temp_folder_inside_the_run_folder(self):
        gateway = SimpleNamespace(address="http://127.0.0.1:1", token="gateway-token")
        with tempfile.TemporaryDirectory() as folder:
            workdir = Path(folder)
            parent = {**dict.fromkeys(REQUIRED_KEYS, "dummy"), "TEMP": "elsewhere", "TMP": "elsewhere", "TMPDIR": "elsewhere"}
            with mock.patch.dict(os.environ, parent):
                env = runner.worker_environment(
                    "ws://cdp.invalid", gateway, "site", "https://shop.example.com/", workdir
                )
            self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost")
            for name in ("TEMP", "TMP", "TMPDIR"):
                self.assertEqual(Path(env[name]), runner.worker_temp_folder(workdir), name)
                self.assertEqual(Path(env[name]).parent, workdir, name)
            self.assertEqual(settings_held(env), [])
            self.assertNotIn("dummy", env.values())

    def test_the_gateway_gives_up_before_the_worker_does(self):
        self.assertLess(MODEL_CALL_TIMEOUT_SECONDS, runner.WORKER_MODEL_TIMEOUT_SECONDS)


class RunWorkerTotalsTest(unittest.TestCase):
    def test_a_call_that_finishes_after_the_worker_returns_is_counted(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        models = build_models(MODELS, environ={})
        config = Config(
            tinfoil_api_key="dummy-tinfoil",
            kernel_api_key="dummy-kernel",
            ingest_url="https://ingest.invalid",
            ingest_token="dummy-ingest",
        )
        call_started = threading.Event()
        posts: list[threading.Thread] = []

        def slow_model(model_id, messages, schema, schema_name):
            call_started.set()
            time.sleep(0.5)
            return SimpleNamespace(
                usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=500),
                choices=[SimpleNamespace(message=SimpleNamespace(content="late"))],
            )

        def post_one_call(url: str, token: str) -> None:
            connection = http.client.HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=10)
            try:
                body = json.dumps({"messages": [{"role": "user", "content": "hi"}]})
                connection.request("POST", "/chat", body, {TOKEN_HEADER: token})
                connection.getresponse().read()
            except OSError:
                pass  # the gateway may close before the reply is read
            finally:
                connection.close()

        def fake_worker(command, env, **kwargs):
            """Starts one model call and returns while the gateway is still waiting on it."""
            # The worker's temp folder was created inside the run folder before it started.
            self.assertTrue(Path(env["TEMP"]).is_dir())
            self.assertEqual(Path(env["TEMP"]).parent, Path(kwargs["cwd"]))
            thread = threading.Thread(
                target=post_one_call,
                args=(env["PERSONA_GATEWAY_URL"], env["PERSONA_GATEWAY_TOKEN"]),
            )
            thread.start()
            posts.append(thread)
            self.assertTrue(call_started.wait(timeout=10))

        @contextmanager
        def fake_browser(api_key):
            yield "ws://cdp.invalid/devtools/browser/fake"

        before = guard.total_today()
        with (
            mock.patch.object(runner, "kernel_browser", fake_browser),
            mock.patch.object(runner, "worker_python", lambda: Path(sys.executable)),
            mock.patch.object(runner, "caller_for", lambda provider, config: slow_model),
            mock.patch.object(runner.subprocess, "run", fake_worker),
        ):
            run = runner.run_worker(
                config, guard, models, "site_mapper", "site", "https://shop.example.com/"
            )
        for thread in posts:
            thread.join(timeout=10)

        self.assertEqual(len(posts), 1)
        self.assertEqual(run.model_calls, 1)
        self.assertEqual(run.model_timeouts, 0)
        self.assertEqual((run.tokens_in, run.tokens_out), (1000, 500))
        self.assertGreater(run.cost_usd, 0)
        self.assertAlmostEqual(run.cost_usd, guard.total_today() - before)


if __name__ == "__main__":
    unittest.main()
