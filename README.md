# Persona

Persona is a personal AI agent that builds a persona of a user from their own online accounts. The user connects their accounts once, subagents read each site in a cloud browser, and what they learn is stored as events and traits.

This repo holds the skeleton build. The design, the ten build steps and the open decisions live in the build spec:
https://claude.ai/artifact/5deYzCRSiNeqmrk8s8F9QT

## Status

Step 3 of 10: site understanding. `scripts/understand_site.py` sends an agent to a shopping site, signed out, and stores a proposed site record plus a trace of every step.

## Setup

1. Copy `.env.example` to `.env`.
2. Fill in the values. `.env` is git-ignored and is never committed.

There are two Python environments (Python 3.11 or newer). They are kept apart because Browser Use pins exact versions of its own dependencies.

Main environment, `.venv`: holds the keys, the spend guard and the ingest client.

```
python -m venv .venv
.venv/Scripts/python -m pip install -e .
```

Worker environment, `.venv-bu`: holds Browser Use 0.13.14 and nothing of ours. It gets no keys.

```
python -m venv .venv-bu
.venv-bu/Scripts/python -m pip install -r requirements-bu.lock
```

`requirements-bu.txt` is the one pin and `requirements-bu.lock` is the full frozen list. On macOS and Linux the interpreter is at `bin/python`, not `Scripts/python`.

## Run

Run everything with the main environment's Python.

```
python scripts/understand_site.py --site lambdatest-playground
```

The sites are `lambdatest-playground`, `practicesoftwaretesting` and `automationexercise`. A run:

1. Starts one Kernel cloud browser (headless, stealth off) and a model gateway on `127.0.0.1`.
2. Launches the worker, which attaches Browser Use to that browser. Every model call goes through the gateway to DeepSeek V4.1 Flash on Tinfoil, inside the spend guard.
3. Lets the agent navigate and read only. It can open same-site links and press navigation buttons. It cannot type, submit, run JavaScript or leave the site.
4. Checks the site record and sends it, with the trace, to the ingest endpoint.

It prints the step counts, the tokens, the cost and the stored site record. A block (HTTP 403 or 429, a CAPTCHA or a challenge page) ends the run, stores a danger row and is not retried.

`python scripts/hello.py` is the step 1 check: it reads the title of example.com in a Kernel browser and asks the model to describe it.

Model calls stop once the day's spend reaches `DAILY_CAP_USD` (default 5, set it in `.env` to change it). The day's total is kept in `.spend.json`, which is git-ignored.

## Tests

```
.venv/Scripts/python -m unittest discover -s tests
.venv-bu/Scripts/python -m unittest discover -s tests_bu
```

## Ground rules

- No secrets in the repo, in logs, or in anything a model can read.
- Login exports (CSV files of passwords) never enter the repo. All `.csv` files are git-ignored for that reason.
- The agent is read-only. It navigates and reads, and never buys, cancels, edits or submits.
- A site that blocks the agent is written to the danger ledger and is not retried.
