"""Step W: the pickup, hosted on Modal.

    modal deploy deploy/modal_app.py

Modal starts `pickup` every two minutes. Each start takes one piece of the work the app
asked for (a sign-in or a dream), runs it with scripts/pickup.py and ends. Only one
container runs at a time, so two starts never overlap: a start that comes while a dream
is being run waits for it.

What the container holds:

- the code the pipeline runs, and nothing else from the folder this is deployed from: no
  .env, no app, no tests, no docs;
- the main environment (pyproject.toml) and the worker's own environment, .venv-bu;
- the Modal secret `persona`: the four keys and the practice store's test login. A
  person puts it there with deploy/make_modal_secret.py. This file never reads a value;
- for the pickup only, the Modal secret `persona-logins-shops`: the usernames and the
  passwords of real sites, put there by the person whose accounts they are, with
  deploy/logins_from_csv.py. It has to be there before this file is deployed;
- a Volume for the spend guard's daily total, so the cap holds from one start to the next.

One more function is started by a founder by hand and has no schedule:

    modal run deploy/modal_app.py::read_google_calendar --user-id <uuid>

It asks the backend for one read of that user's Google calendar (step AA) and prints
counts. It needs the keys only to ask: the Google token never comes here.

A third reads the receipts in that user's Gmail with the extractor model (step AC) and
prints counts:

    modal run deploy/modal_app.py::read_mail --user-id <uuid> --limit 150

A fourth asks the backend to read what that user bought with the banks they connected
through Plaid (step AE) and prints counts. The Plaid token never comes here:

    modal run deploy/modal_app.py::sync_plaid --user-id <uuid>

A fifth labels that user's stored searches and purchases with the trait maker model
and publishes their traits (scripts/traits.py). It prints counts:

    modal run deploy/modal_app.py::make_traits --user-id <uuid> --tz America/Los_Angeles

A sixth runs the model test ground (scripts/compare_models.py) where the keys are. It
reads no user's data and stores nothing. With no argument it does the screen test on the
practice store:

    modal run deploy/modal_app.py::compare_models --jobs screen --screen-sites practicesoftwaretesting,bestbuy

A seventh stores the viewing history a person downloaded from a service (scripts/import_history.py).
The file is read on the machine this is started from, handed over in the call and kept
nowhere. It prints counts, and stores nothing without --send:

    modal run deploy/modal_app.py::import_history --user-id <uuid> --file ~/Downloads/NetflixViewingHistory.csv

This file is read twice: on the machine that deploys it, and again inside the container.
It imports nothing of the pipeline, so it loads where the pipeline is not installed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import modal

REPO = Path(__file__).resolve().parent.parent
HOME = "/persona"  # the code's folder in the container
STATE = "/state"  # where the Volume is mounted
CHAT_IDLE_SECONDS = 300
CHAT_SECONDS = 150
SECRET = "persona"
# The usernames and passwords of real sites, put by their owner into a secret of their
# own. Only the pickup is given it, and a welcome is handed only its own site's login.
SITE_LOGINS = "persona-logins-shops"
# Where each real site is signed in to and where a sign-in is checked. Addresses, not
# secrets. A check address is an account page that sends a visitor who is not signed in
# somewhere else.
SITE_ADDRESSES = {
    "PERSONA_LOGIN_BESTBUY_SIGNIN_URL": "https://www.bestbuy.com/identity/global/signin",
    "PERSONA_LOGIN_BESTBUY_CHECK_URL": "https://www.bestbuy.com/purchasehistory/purchases",
}

# Everything that goes into the image, by name. Nothing else in the folder is sent.
FOLDERS = ("persona", "scripts", "worker")
FILES = ("pyproject.toml", "README.md", "models.toml", "requirements-bu.txt", "requirements-bu.lock")

EVERY_MINUTES = 2
# A dream has three hours in scripts/pickup.py, and one start runs one piece.
TIMEOUT_SECONDS = 4 * 60 * 60
# One request to the backend, which reads at most four pages from Google.
READ_SECONDS = 10 * 60
# One read of the receipts in a mailbox: a model call for each mail.
MAIL_SECONDS = 2 * 60 * 60
# The test ground: every candidate on every shop in both ways, a model call for each step.
COMPARE_SECONDS = 2 * 60 * 60


def build_image() -> modal.Image:
    image = modal.Image.debian_slim(python_version="3.13")
    for name in FOLDERS:
        image = image.add_local_dir(REPO / name, f"{HOME}/{name}", copy=True, ignore=["**/__pycache__", "**/*.pyc"])
    for name in FILES:
        image = image.add_local_file(REPO / name, f"{HOME}/{name}", copy=True)
    return image.run_commands(
        f"python -m pip install --no-cache-dir -e {HOME}",
        f"python -m venv {HOME}/.venv-bu",
        # The lock is the Windows worker's frozen list. Given as constraints it pins every
        # package this environment shares with it, and installs none that only Windows needs.
        f"{HOME}/.venv-bu/bin/python -m pip install --no-cache-dir"
        f" -r {HOME}/requirements-bu.txt -c {HOME}/requirements-bu.lock",
    )


# A run started by hand (`modal run`) makes an app of its own from this file, and Modal
# starts that app's schedule too: a second pickup, which could take a dream and would end
# with the run (seen on 20 December 2026: its "Nothing waits." lines in a hand-started
# run's output). So the pickup has its schedule only where this file is deployed. Inside a
# container nothing is scheduled from here: the app already is what it was made as.
DEPLOYING = not modal.is_local() or sys.argv[1:2] == ["deploy"]

app = modal.App("persona-pickup")
state = modal.Volume.from_name("persona-state", create_if_missing=True)
# The files exist only where this is deployed from. Inside the container the image is
# already built, and the plain one stands in for it.
image = build_image() if modal.is_local() else modal.Image.debian_slim(python_version="3.13")


@app.function(
    image=image,
    schedule=modal.Period(minutes=EVERY_MINUTES) if DEPLOYING else None,
    secrets=[modal.Secret.from_name(SECRET), modal.Secret.from_name(SITE_LOGINS)],
    volumes={STATE: state},
    env={
        # The welcome reads the login from the secret: there is no credential store here.
        "PERSONA_LOGINS_FROM": "environment",
        **SITE_ADDRESSES,
        # The container starts clean each time, so the day's spend total lives on the Volume.
        "PERSONA_SPEND_FILE": f"{STATE}/spend.json",
    },
    max_containers=1,
    timeout=TIMEOUT_SECONDS,
    retries=0,  # nothing is run twice
    memory=1024,
)
def pickup() -> None:
    try:
        ended = subprocess.run([sys.executable, f"{HOME}/scripts/pickup.py", "--max", "1"], cwd=HOME)
    finally:
        state.commit()  # what this start spent is kept for the next
    if ended.returncode != 0:
        raise RuntimeError(f"The pickup ended with exit code {ended.returncode}. Its own lines above say why.")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    timeout=READ_SECONDS,
    retries=0,  # a read that failed is not tried again by code
)
def read_google_calendar(user_id: str) -> None:
    # The id goes to the script as one argument, never through a shell. The script
    # refuses anything that is not a UUID.
    ended = subprocess.run([sys.executable, f"{HOME}/scripts/read_google_calendar.py", "--user", user_id], cwd=HOME)
    if ended.returncode != 0:
        raise RuntimeError(f"The read ended with exit code {ended.returncode}. Its own lines above say why.")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    volumes={STATE: state},
    # The day's spend total lives on the Volume, as for the pickup: one cap for both.
    env={"PERSONA_SPEND_FILE": f"{STATE}/spend.json"},
    max_containers=1,
    timeout=MAIL_SECONDS,
    retries=0,  # a read that failed is not started again by Modal
)
def read_mail(user_id: str, limit: int = 150) -> None:
    # Both go to the script as arguments of their own, never through a shell. The script
    # refuses a user that is not a UUID and a limit that is not a number.
    try:
        ended = subprocess.run(
            [sys.executable, "-u", f"{HOME}/scripts/read_mail.py", "--user", user_id, "--limit", str(limit)], cwd=HOME
        )
    finally:
        state.commit()  # what this read spent counts against the day's cap
    if ended.returncode != 0:
        raise RuntimeError(f"The read ended with exit code {ended.returncode}. Its own lines above say why.")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    timeout=READ_SECONDS,
    retries=0,  # a read that failed is not tried again by code
)
def sync_plaid(user_id: str) -> None:
    # The id goes to the script as one argument, never through a shell. The script
    # refuses anything that is not a UUID.
    ended = subprocess.run([sys.executable, f"{HOME}/scripts/sync_plaid.py", "--user", user_id], cwd=HOME)
    if ended.returncode != 0:
        raise RuntimeError(f"The read ended with exit code {ended.returncode}. Its own lines above say why.")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    timeout=READ_SECONDS,
    retries=0,  # an import that failed is not tried again by code
)
def store_history(user_id: str, source: str, data: bytes, send: bool) -> None:
    # The file goes to the script on its standard input: it is written to no disk here. The
    # script refuses a user that is not a UUID and a source it does not know.
    asked = [sys.executable, f"{HOME}/scripts/import_history.py", "--source", source, "--user", user_id, "--file", "-"]
    ended = subprocess.run(asked + (["--send"] if send else []), cwd=HOME, input=data)
    if ended.returncode != 0:
        raise RuntimeError(f"The import ended with exit code {ended.returncode}. Its own lines above say why.")


@app.local_entrypoint()
def import_history(user_id: str, file: str, source: str = "netflix", send: bool = False) -> None:
    store_history.remote(user_id, source, Path(file).expanduser().read_bytes(), send)


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    volumes={STATE: state},
    # The day's spend total lives on the Volume, as for the pickup: one cap for all.
    env={"PERSONA_SPEND_FILE": f"{STATE}/spend.json"},
    max_containers=1,
    timeout=60 * 60,
    retries=0,  # a run that failed is not started again by Modal
)
def make_traits(user_id: str, tz: str = "America/Los_Angeles") -> None:
    # Both go to the script as arguments of their own, never through a shell. The script
    # refuses a user that is not a UUID. -u: its count lines show as they are printed.
    try:
        ended = subprocess.run(
            [sys.executable, "-u", f"{HOME}/scripts/traits.py", "--user", user_id, "--tz", tz], cwd=HOME
        )
    finally:
        state.commit()  # what this run spent counts against the day's cap
    if ended.returncode != 0:
        raise RuntimeError(f"The run ended with exit code {ended.returncode}. Its own lines above say why.")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    volumes={STATE: state},
    # The day's spend total lives on the Volume, as for the pickup: one cap for all.
    env={"PERSONA_SPEND_FILE": f"{STATE}/spend.json"},
    max_containers=1,
    timeout=COMPARE_SECONDS,
    retries=0,  # a run that failed is not started again by Modal
)
def compare_models(jobs: str = "screen", models: str = "", screen_sites: str = "", ways: str = "") -> None:
    # Each value goes to the script as one argument of its own, never through a shell. The
    # script refuses a job, a model, a shop or a way it does not know.
    asked = [sys.executable, "-u", f"{HOME}/scripts/compare_models.py", "--jobs", jobs]
    for flag, value in (("--models", models), ("--screen-sites", screen_sites), ("--ways", ways)):
        if value:
            asked += [flag, value]
    try:
        ended = subprocess.run(asked, cwd=HOME)
    finally:
        state.commit()  # what this run spent counts against the day's cap
    if ended.returncode != 0:
        raise RuntimeError(f"The run ended with exit code {ended.returncode}. Its own lines above say why.")


@app.function(
    image=image,
    secrets=[modal.Secret.from_name(SECRET)],
    volumes={STATE: state},
    # The chat's spending has a file, and so a daily cap, of its own.
    env={"PERSONA_CHAT_SPEND_FILE": f"{STATE}/chat-spend.json"},
    max_containers=1,
    scaledown_window=CHAT_IDLE_SECONDS,  # it stays up between the messages of one talk
    timeout=CHAT_SECONDS,
)
@modal.asgi_app()
def chat():
    # The chat answers a person live, so it is a web app and not a script. Only the
    # backend's chat function may ask: it sends the shared token. This is the one place
    # the pipeline's code is imported here, and it runs in the container only.
    from persona.chat import asgi_app

    return asgi_app(after=state.commit)  # what a message spent counts against the day's cap
