"""Main-process side of one run: Kernel browser, model gateway, then the worker process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from persona.browser import kernel_browser
from persona.config import REPO_ROOT, Config
from persona.gateway import Gateway, caller_for
from persona.models import Models
from persona.spend import SpendGuard

WORKER_SCRIPT = REPO_ROOT / "worker" / "run.py"
WORKER_TIMEOUT_SECONDS = 20 * 60
# The worker's own wait for one model reply. The gateway's limit is lower.
WORKER_MODEL_TIMEOUT_SECONDS = 90

# The operating-system variables a Python process needs to start. No keys, and none of
# the proxy or certificate variables from CLAUDE.md rule 9. The temp folder is set per run.
_OS_VARIABLES = (
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "USERPROFILE", "HOMEDRIVE",
    "HOMEPATH", "APPDATA", "LOCALAPPDATA", "HOME", "LANG",
)  # fmt: skip


@dataclass
class WorkerRun:
    result: dict | None  # what the worker wrote, or None if it wrote nothing
    log_tail: str  # end of the worker's output, with secrets removed
    model_calls: int
    model_timeouts: int
    tokens_in: int
    tokens_out: int
    cost_usd: float


def worker_python() -> Path:
    folder = REPO_ROOT / ".venv-bu"
    return folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def worker_temp_folder(workdir: Path) -> Path:
    return workdir / "tmp"


def worker_environment(
    cdp_url: str, gateway: Gateway, site: str, start_url: str, workdir: Path
) -> dict[str, str]:
    env = {name: os.environ[name] for name in _OS_VARIABLES if name in os.environ}
    env.update(
        PERSONA_CDP_URL=cdp_url,
        PERSONA_GATEWAY_URL=gateway.address,
        PERSONA_GATEWAY_TOKEN=gateway.token,
        PERSONA_SITE=site,
        PERSONA_START_URL=start_url,
        PERSONA_RESULT_PATH=str(workdir / "result.json"),
        PERSONA_LLM_TIMEOUT_SECONDS=str(WORKER_MODEL_TIMEOUT_SECONDS),
        # Browser Use calls load_dotenv() when it is imported, and the search would reach
        # the repo's .env. This switch makes python-dotenv load nothing.
        PYTHON_DOTENV_DISABLED="1",
        ANONYMIZED_TELEMETRY="false",
        BROWSER_USE_CLOUD_SYNC="false",
        BROWSER_USE_VERSION_CHECK="false",
        BROWSER_USE_CONFIG_DIR=str(workdir / "browser-use-config"),
        PYTHONUTF8="1",
        NO_PROXY="127.0.0.1,localhost",
    )
    # The worker's temp folder is inside the run folder, which is deleted after the run.
    temp = str(worker_temp_folder(workdir))
    env.update(TEMP=temp, TMP=temp, TMPDIR=temp)
    return env


def run_worker(
    config: Config,
    guard: SpendGuard,
    models: Models,
    role: str,
    site: str,
    start_url: str,
    extra_args: tuple[str, ...] = (),
) -> WorkerRun:
    """Start the browser and the gateway, run the worker, and clean up whatever happens.

    The run is for one role; the gateway resolves the role to its model and provider.
    """
    if not worker_python().is_file():
        raise RuntimeError("The worker environment .venv-bu is missing. See the README.")

    provider = models.provider_for(role)
    callers = {provider.name: caller_for(provider, config)}
    secrets = (config.tinfoil_api_key, config.kernel_api_key, config.ingest_token)
    with (
        tempfile.TemporaryDirectory(prefix="persona-run-") as folder,
        Gateway(guard, models, role, callers, redact=secrets) as gateway,
        kernel_browser(config.kernel_api_key) as cdp_url,
    ):
        workdir = Path(folder)
        worker_temp_folder(workdir).mkdir()
        log_path = workdir / "worker.log"
        timed_out = False
        with log_path.open("wb") as log:
            try:
                subprocess.run(
                    [str(worker_python()), "-P", str(WORKER_SCRIPT), *extra_args],
                    env=worker_environment(cdp_url, gateway, site, start_url, workdir),
                    cwd=workdir,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=WORKER_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                timed_out = True

        # The CDP URL carries a credential in its query or path. Redact the whole URL
        # and each long piece of it, in case a library prints only part.
        cdp_parts = urlsplit(cdp_url)
        cdp_pieces = [value for _, value in parse_qsl(cdp_parts.query)]
        cdp_pieces += cdp_parts.path.split("/")
        hidden = [cdp_url, gateway.token, *secrets, *(p for p in cdp_pieces if len(p) > 8)]

        def clean(text: str) -> str:
            for value in filter(None, hidden):
                text = text.replace(value, "<redacted>")
            return text

        result = None
        result_path = workdir / "result.json"
        if result_path.is_file():
            try:
                result = json.loads(clean(result_path.read_text(encoding="utf-8")))
            except ValueError:
                result = None
        log_text = clean(log_path.read_text(encoding="utf-8", errors="replace"))
        tail = "\n".join(log_text.splitlines()[-40:])
        if timed_out:
            tail += f"\nThe worker was stopped after {WORKER_TIMEOUT_SECONDS} seconds."

    # The gateway has closed, so the totals include a call that finished while it closed.
    return WorkerRun(
        result,
        tail,
        gateway.calls,
        gateway.timeouts,
        gateway.tokens_in,
        gateway.tokens_out,
        gateway.cost_usd,
    )
