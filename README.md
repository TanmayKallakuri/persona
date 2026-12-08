# Persona

Persona is a personal AI agent that builds a persona of a user from their own online accounts. The user connects their accounts once, subagents read each site in a cloud browser, and what they learn is stored as events and traits.

This repo holds the skeleton build. The design, the ten build steps and the open decisions live in the build spec:
https://claude.ai/artifact/5deYzCRSiNeqmrk8s8F9QT

## Status

Step 1 of 10: set up. `scripts/hello.py` proves the cloud browser and the model both connect.

## Setup

1. Copy `.env.example` to `.env`.
2. Fill in the keys. `.env` is git-ignored and is never committed.
3. Install the project (Python 3.11 or newer): `pip install -e .`

## Run

```
python scripts/hello.py
```

It starts one Kernel cloud browser, reads the title of example.com, asks DeepSeek V4.1 Flash on Tinfoil for a one-sentence description, and prints the reply, the token counts and the day's spend.

Model calls stop once the day's spend reaches `DAILY_CAP_USD` (default 5, set it in `.env` to change it). The day's total is kept in `.spend.json`, which is git-ignored.

Run the test with `python -m unittest discover -s tests`.

## Ground rules

- No secrets in the repo, in logs, or in anything a model can read.
- Login exports (CSV files of passwords) never enter the repo. All `.csv` files are git-ignored for that reason.
- The agent is read-only. It navigates and reads, and never buys, cancels, edits or submits.
- A site that blocks the agent is written to the danger ledger and is not retried.
