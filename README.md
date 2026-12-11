# Persona

Persona is a personal AI agent that builds a persona of a user from their own online accounts. The user connects their accounts once, subagents read each site in a cloud browser, and what they learn is stored as events and traits.

This repo holds the skeleton build. The design, the ten build steps and the open decisions live in the build spec:
https://claude.ai/artifact/5deYzCRSiNeqmrk8s8F9QT

## Status

Step 3 of 10: site understanding. `scripts/understand_site.py` sends an agent to a shopping site, signed out, and stores a proposed site record plus a trace of every step. Step 3b made the models swappable: each role's model is set in `models.toml`. Step C1 tightened the tool layer: six actions, `https` only, a stored reason code for every refused step, and a short system prompt of our own in place of Browser Use's.

## Setup

1. Copy `.env.example` to `.env`.
2. Fill in the values. `.env` is git-ignored and is never committed.

There are two Python environments (Python 3.11 or newer). They are kept apart because Browser Use pins exact versions of its own dependencies.

Main environment, `.venv`: holds the keys, the spend guard and the ingest client.

```
python -m venv .venv
.venv/Scripts/python -m pip install -e .
```

Worker environment, `.venv-bu`: holds Browser Use 0.13.14 and nothing of ours. It gets no keys. The worker's environment sets `PYTHON_DOTENV_DISABLED=1`, because Browser Use calls `load_dotenv()` when it is imported and would otherwise load the repo's `.env`.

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
2. Launches the worker, which attaches Browser Use to that browser. Every model call goes through the gateway to the model of the `site_mapper` role, inside the spend guard.
3. Lets the agent navigate and read only. Its actions are `navigate`, `click`, `scroll`, `extract`, `wait` and `done`, and the arguments of each are checked before it runs.
   - Addresses must be `https` on the site's own host. A page that lands anywhere else is left at once.
   - A click on a same-site link opens the link's address and does not run the page's click handlers. Otherwise only a button with one of a short list of exact names can be pressed, such as "menu", "close", "accept", "more", "next" or "previous". Nothing inside a frame can be clicked.
   - It cannot type, submit, search, go back, open tabs, run JavaScript or leave the site.
   - A refused step is not run. Its trace row carries a reason code such as `url_off_site` or `button_not_listed`. The codes are listed in `persona/guards.py`.
4. Stamps the site record with the date and the collector order, checks it, and sends it, with the trace, to the ingest endpoint.

It prints the role and model, the step counts, the refused steps per reason code, the tokens, the cost and the stored site record. A block ends the run, stores a danger row and is not retried. A block is HTTP 403 or 429, a challenge page, or a CAPTCHA that stands in the way: its frame is visible and the page shows under 200 characters of other text. A CAPTCHA widget on a normal page is not a block.

`python scripts/hello.py` is the step 1 check: it reads the title of example.com in a Kernel browser and asks the model of the `site_mapper` role to describe it.

## Amazon export

`scripts/import_amazon_searches.py` turns the search history in Amazon's official data export into `searched` events. It uses no model, no browser and no worker.

```
python scripts/import_amazon_searches.py --file <path> --user <uuid>
python scripts/import_amazon_searches.py --file <path> --user <uuid> --send
```

`--file` is `Search Queries.csv` or the export's zip, which is read in memory. Without `--send` it is a dry run. With `--send` it posts the events in batches of at most 500.

The export is personal data: the script prints counts and statuses only, never a value from a row, and nothing from a real export goes into the repo, a test or a log.
It reads 18 columns by exact header name and nothing else, so the IP address, the session id and the device columns never enter an event.

## Models

`models.toml` lists the models with their prices and which model each role uses. The roles are `main`, `site_mapper`, `account_reader` and `extractor`. To move a role to another model, change its line under `[roles]`. No code changes.

The providers are listed in code, in `PROVIDERS` in `persona/models.py`: `tinfoil`, and `rule`. A role may name a rule from `persona/rules.py` in place of a model, as `rule:<name>`. A rule needs no `[models]` entry, costs nothing, and goes through the spend guard as a model does. The `main` role is `rule:first_job`.

The file is checked at start-up, before any browser starts. Every role must name a listed model or a registered rule, every model needs a provider from the list in code and both prices, and the roles in `private_only_roles` must use a private provider. A `providers` section in the file is an error.

To try another model for one command, set `PERSONA_MODEL_<ROLE>`, for example `PERSONA_MODEL_SITE_MAPPER=kimi-k3-1-pro`. It goes through the same checks.

Model calls stop once the day's spend reaches `DAILY_CAP_USD` (default 5, set it in `.env` to change it). The day's total is kept in `.spend.json`, which is git-ignored.

## Dreaming phase

`scripts/dream.py` runs a dreaming phase: code builds the list of jobs that may run next, the main slot picks one, the job runs, and its results and end state are stored. The main slot is whatever fills the `main` role. It is sent site keys, counts, states and codes only.

```
python scripts/dream.py --user <uuid> --sites lambdatest-playground,practicesoftwaretesting
python scripts/dream.py --user <uuid> --dream <dream id>
```

The first starts a new dream and prints its id. The second picks a dream up again: a job left running by a process that ended is marked abandoned, and its site gets its second attempt. `--max-jobs N` sets the job ceiling (default: twice the number of sites) and `--stop-after N` ends the process after N jobs and leaves the dream open.

A reading job's line now ends with `writes blocked <n>`: the requests the page block refused while the signed-in pages were read.

In this step every job is a `site_mapper` job. A site gets at most two attempts, and none after a job on it ended `done` or `blocked`.

## Sign-in

```
python scripts/set_login.py --site practicesoftwaretesting
```

It is run by a person in their own terminal. It asks for the username, the sign-in address, the check address and the password, and saves them in the operating system's credential store (Credential Manager on Windows). The check address is an account page that only a signed-in visitor can stay on. `--delete` removes the site's login.

The rule: sign-in is done by code in the main process, before any worker or model call for that browser. A password is typed only on the host of the sign-in address saved with the login. It is never printed, logged, stored, put in an error or passed to a model. Coding agents never run `scripts/set_login.py`, never pipe input into it, and never read a password from the login store.

`scripts/page_block_check.py` is a live check, signed out, that the page block works on Kernel: a restricted browser, the block set, and a GET, a POST and a DELETE asked from a listed page.

```
python scripts/page_block_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/
```

## Persona

```
python scripts/traits.py --user <uuid> --tz America/Los_Angeles
python scripts/persona_page.py --user <uuid> [--out out/persona.html]
```

The first makes a user's traits from their stored searches: the database counts the behaviour traits, one call to the `trait_maker` role labels the searches, and code makes the subject and brand traits and stores them with the ids of the events behind them. The second reads the stored persona and writes one self-contained page: a check view for the founders, showing what the persona holds and which events are behind each line. Users are never shown it. Both print counts only.

The page is written to `out/persona.html` unless `--out` names another path. `out/` is git-ignored: the page holds personal data and never goes into git.

## Tests

```
.venv/Scripts/python -m unittest discover -s tests
.venv-bu/Scripts/python -m unittest discover -s tests_bu
.venv/Scripts/python -m unittest discover -s tests_browser
```

`tests_browser` runs the sign-in filler in a local headless Chrome against made-up pages on made-up hosts. It answers every request itself, and is skipped when no local Chrome is found.

## Ground rules

- No secrets in the repo, in logs, or in anything a model can read.
- Login exports (CSV files of passwords) never enter the repo. All `.csv` files are git-ignored for that reason.
- The agent is read-only. It navigates and reads, and never buys, cancels, edits or submits.
- A site that blocks the agent is written to the danger ledger and is not retried.
