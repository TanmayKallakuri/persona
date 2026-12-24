"""EXPERIMENTAL. The trial of the page readers, once, where the model's key already is.

    modal run deploy/reader_trial.py                 # is the key there, and no model called
    modal run deploy/reader_trial.py --spend 1       # real calls, on made-up pages only
    modal run deploy/reader_trial.py --folder others --spend 0.5   # on the pages someone else wrote

It is an app of its own, started by a person by hand. It has no schedule and is never
deployed, and it is not in deploy/modal_app.py: a run of that file makes an app of all that
is in it. It starts no pickup, no dream and no sign-in, and opens no page but the made-up
ones it brings (tests/fixtures/layouts and tests/fixtures/pages_from_others).

What the container holds: the code, the made-up pages and a headless browser. Of the Modal
secret `persona` the script is handed the model's key and the day's cap and nothing else. It
says whether the key is there and never what it is. The day's spend total is the pipeline's
own file on the Volume, so this run counts on it and is held by it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import modal

REPO = Path(__file__).resolve().parent.parent
HOME = "/persona"
STATE = "/state"
SECRET = "persona"
KEY = "ANTHROPIC_API_KEY"
HANDED_ON = (KEY, "DAILY_CAP_USD", "PERSONA_SPEND_FILE", "PERSONA_TRIAL_BROWSER", "PLAYWRIGHT_BROWSERS_PATH", "PATH", "HOME")
MODEL = "claude-opus-5-6"
MOST_USD = 1.0  # what a founder agreed to, on 24 December 2026
FOLDERS = ("persona", "scripts", "tests/fixtures/layouts", "tests/fixtures/pages_from_others")
FILES = ("pyproject.toml", "README.md", "models.toml")
SECONDS = 30 * 60


def build_image() -> modal.Image:
    image = modal.Image.debian_slim(python_version="3.13")
    for name in FOLDERS:
        image = image.add_local_dir(REPO / name, f"{HOME}/{name}", copy=True, ignore=["**/__pycache__", "**/*.pyc"])
    for name in FILES:
        image = image.add_local_file(REPO / name, f"{HOME}/{name}", copy=True)
    return image.run_commands(
        f"python -m pip install --no-cache-dir -e {HOME}",
        "python -m playwright install --with-deps chromium",
    )


app = modal.App("persona-reader-trial")
state = modal.Volume.from_name("persona-state")  # the pipeline's own: it has to be there
image = build_image() if modal.is_local() else modal.Image.debian_slim(python_version="3.13")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    volumes={STATE: state},
    # The day's spend total lives on the Volume, as for the pickup: one cap for all.
    env={"PERSONA_SPEND_FILE": f"{STATE}/spend.json", "PERSONA_TRIAL_BROWSER": ""},
    max_containers=1,
    timeout=SECONDS,
    retries=0,  # a run that failed is not started again by Modal
)
def trial(spend: float = 0.0, folder: str = "own") -> dict:
    """The script's own lines are printed as they come. Returns what the model replied to the
    made-up pages, or nothing when no model was called."""
    held = bool(os.environ.get(KEY, "").strip())
    print(f"{KEY}: {'present' if held else 'absent'}")
    asked = [sys.executable, "-u", f"{HOME}/scripts/compare_readers.py", "--pages", "--folder", folder]
    replies = Path("/tmp/reader-run.json")
    if spend:
        if not held:
            raise RuntimeError("The key is not in the secret. Nothing was sent.")
        if not 0 < spend <= MOST_USD:
            raise RuntimeError(f"A run may cost ${MOST_USD:.2f} at most. Nothing was sent.")
        asked += ["--model", MODEL, "--spend", str(spend), "--save", str(replies)]
    try:
        ended = subprocess.run(asked, cwd=HOME, env={name: os.environ[name] for name in HANDED_ON if name in os.environ})
    finally:
        if spend:
            state.commit()  # what this run spent counts against the day's cap
    print(f"The script ended with exit code {ended.returncode}.")
    return json.loads(replies.read_text(encoding="utf-8")) if replies.exists() else {}


@app.local_entrypoint()
def main(spend: float = 0.0, folder: str = "own", save: str = "out/reader-run.json") -> None:
    found = trial.remote(spend, folder)
    if found:
        path = REPO / save  # out/ is git-ignored
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(found, indent=1), encoding="utf-8")
        print(f"Saved here: {save}, {len(found['replies'])} pages read")
