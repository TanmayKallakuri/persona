"""Step 3c: the worker loads no .env and refuses to run with a key in its environment.

Runs in the worker environment (.venv-bu): python -m unittest discover -s tests_bu
"""

import os

os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["BROWSER_USE_CLOUD_SYNC"] = "false"
os.environ["BROWSER_USE_VERSION_CHECK"] = "false"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from persona.config import settings_held  # noqa: E402

PROBE = "PERSONA_DOTENV_PROBE"
PROBE_SCRIPT = f"""import os
import browser_use
print("probe:" + str({PROBE!r} in os.environ))
"""

# The operating-system variables a Python process needs to start, as in persona/runner.py.
OS_VARIABLES = (
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "APPDATA", "LOCALAPPDATA", "HOME", "TMPDIR", "LANG",
)  # fmt: skip


def child_environment(workdir: Path, **extra: str) -> dict[str, str]:
    """A child's environment, built the way the runner builds the worker's. No keys."""
    env = {name: os.environ[name] for name in OS_VARIABLES if name in os.environ}
    env.update(
        ANONYMIZED_TELEMETRY="false",
        BROWSER_USE_CLOUD_SYNC="false",
        BROWSER_USE_VERSION_CHECK="false",
        BROWSER_USE_CONFIG_DIR=str(workdir / "browser-use-config"),
        PYTHONUTF8="1",
    )
    env.update(extra)
    return env


def run_script(script: Path, workdir: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Start a script file the way the runner starts the worker."""
    return subprocess.run(
        [sys.executable, "-P", str(script)],
        env=env,
        cwd=workdir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=300,
    )


class DotenvSwitchTest(unittest.TestCase):
    def test_importing_browser_use_loads_a_dotenv_file_unless_the_switch_is_set(self):
        planted = Path(sys.prefix) / ".env"
        if planted.exists():
            self.fail(f"{planted} already exists. Move it away and run the test again.")
        with tempfile.TemporaryDirectory(prefix="persona-dotenv-") as folder:
            workdir = Path(folder)
            script = workdir / "probe.py"
            script.write_text(PROBE_SCRIPT, encoding="utf-8")
            without = child_environment(workdir)
            with_switch = child_environment(workdir, PYTHON_DOTENV_DISABLED="1")
            for env in (without, with_switch):
                self.assertEqual(settings_held(env), [])
                self.assertNotIn(PROBE, env)
            try:
                planted.write_text(f"{PROBE}=dummy\n", encoding="utf-8")
                leaked = run_script(script, workdir, without)
                kept_out = run_script(script, workdir, with_switch)
            finally:
                planted.unlink(missing_ok=True)
        # Without the switch the file is loaded: the test can see the leak.
        self.assertIn("probe:True", leaked.stdout)
        self.assertIn("probe:False", kept_out.stdout)


class WorkerRefusesKeysTest(unittest.TestCase):
    def test_the_worker_exits_with_code_3_and_names_the_setting_it_holds(self):
        with tempfile.TemporaryDirectory(prefix="persona-worker-") as folder:
            workdir = Path(folder)
            env = child_environment(workdir, PYTHON_DOTENV_DISABLED="1", KERNEL_API_KEY="dummy")
            self.assertEqual(settings_held(env), ["KERNEL_API_KEY"])
            done = run_script(REPO_ROOT / "worker" / "run.py", workdir, env)
        self.assertEqual(done.returncode, 3)
        self.assertIn("KERNEL_API_KEY", done.stdout)
        self.assertNotIn("dummy", done.stdout)


class NoLoginStoreTest(unittest.TestCase):
    def test_keyring_is_not_installed_in_the_worker_environment(self):
        # Step E: saved logins are read in the main environment only.
        with self.assertRaises(ImportError):
            import keyring  # noqa: F401


if __name__ == "__main__":
    unittest.main()
