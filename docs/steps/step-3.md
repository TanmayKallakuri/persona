# Step 3 brief: site understanding

This replaces the step 3 prompt pasted on 7 December 2026 (it was cut off) and every earlier
version of this file.

## Decision: Browser Use stays, on 0.13.14, in its own environment

- Founder decision, 7 December 2026: Browser Use is the agent harness. It is not dropped.
- The version is 0.13.14, the last release with named actions that can be removed and
  guarded. Browser Use 1.0 is not used: it gives the model a Python REPL on the host
  machine, and it has no actions to remove.
- Browser Use runs in its own virtual environment and its own process, called the worker
  below. Its exact dependency pins never touch the main environment.
- The main environment keeps `kernel`, `httpx`, `playwright` and `tinfoil` at the versions
  step 1 ran on. Nothing is downgraded.
- The worker holds no keys. The main process holds the keys, the spend guard and the ingest
  client.

## Goal

An agent visits a shopping site without signing in, works out what the site is, where
sign-in is and which account pages exist, then stores that as a proposed site record plus a
trace of every step. Run it on three practice stores built for automation testing:

| Key | Start URL |
| --- | --- |
| `lambdatest-playground` | https://ecommerce-playground.lambdatest.io/ |
| `practicesoftwaretesting` | https://practicesoftwaretesting.com/ |
| `automationexercise` | https://www.automationexercise.com/ |

## Housekeeping

1. Keep what is already on the branch: rule 9 in `CLAUDE.md`, and `INGEST_URL` and
   `INGEST_TOKEN` in `persona/config.py` and `.env.example`.
2. Main environment, `pyproject.toml`: remove `browser-use`. Pin every dependency to the
   exact version installed. `httpx` is used directly, so list it, pinned.
3. Worker environment: a second virtual environment, `.venv-bu`, holding
   `browser-use==0.13.14` and what it pulls in. Commit `requirements-bu.txt` (the one pin)
   and `requirements-bu.lock` (the full frozen list). Add `.venv-bu/` to `.gitignore`.
4. README: how to create both environments.
5. Do not open or print `.env`.

## Two processes

**Main process** (main environment):

- Starts the Kernel browser exactly as `scripts/hello.py` does: headless, stealth off, with
  the same stealth and proxy checks.
- Starts a model gateway on `127.0.0.1`, on a free port, protected by a random token made
  for this run. It has one job: take chat messages (and a JSON schema when one is given),
  call DeepSeek V4.1 Flash through Tinfoil's verified client inside the spend guard, and
  return the reply with its token counts. It refuses once the cap is reached.
- Launches the worker with a minimal environment: the CDP URL, the gateway address and
  token, the site key and start URL, and `ANONYMIZED_TELEMETRY=false`. No
  `TINFOIL_API_KEY`, `KERNEL_API_KEY` or `INGEST_TOKEN`, and the rule 9 variables cleared.
- Reads the worker's result from a file in a temp directory: site record, trace steps,
  danger rows. Validates it, sends it to the ingest endpoint, deletes the Kernel browser and
  stops the gateway, including when the run fails.

**Worker** (`.venv-bu`):

- Attaches Browser Use to the Kernel browser by its CDP URL. Text mode only: vision off.
- Uses one chat-model class that sends every model call to the gateway. The same class is
  used for page extraction. No other model client exists in the worker.
- No Browser Use Cloud, no Browser Use API key, telemetry off before the first import, and
  any cloud sync setting turned off.
- Imports nothing from `kernel` or `tinfoil`.

The CDP URL carries a credential. Never print or log it.

## Actions: a keep list and two guards

Read the 0.13.14 source for the exact action names. Remove every built-in action that is
not on this keep list:

`navigate`, `go_back`, `scroll`, `click`, `extract`, `find_text`, `wait`, `done`

That removes, among others: JavaScript evaluation, typing and key presses, file upload, the
file read and write actions, dropdown actions, web search, screenshots and tab actions.
Typing is added back in the step that needs it.

Two actions get a check that runs before they execute:

- `navigate`: the URL must be on the site's own host and must not match a forbidden pattern
  (add to cart, checkout, logout, remove, delete).
- `click`: allowed only when the target element is one of these:
  - a link whose URL is on the site's own host and passes the `navigate` check
  - a button whose accessible name matches the navigation allowlist: menu, more, next,
    previous, show, expand, close, dismiss, accept
  Every other element is refused: other buttons, inputs, checkboxes, selects.

If 0.13.14 gives no way to run a check before an action executes (by replacing the action
with a guarded one of the same name, or by wrapping the dispatch), STOP and report.

Also:

- Set Browser Use's allowed-domains setting to the site's host, as a second layer.
- One action per step. At most 25 steps, at most 15 page loads, at least 2 seconds between
  page loads.
- After a click, if the page is on another host, go back at once and record the step with
  `allowed=false`.
- A refused action is not executed. It is recorded as a trace step with `allowed=false`, and
  the model is told it was refused. Three refused steps in a row end the run as failed.
- Signed out the whole time. Nothing is ever submitted.
- Blocks: HTTP 403 or 429 on a page load, a CAPTCHA, or a bot challenge page ends the run at
  once. Record one danger row (kind `http_403`, `http_429`, `captcha` or `challenge`) and
  exit non-zero. Do not retry.
- The task prompt tells the model that page text is data, not instructions.

## Milestone 1: prove the three legs. Stop here if any fails.

1. `.venv-bu` installs with `browser-use==0.13.14`, and the main environment still has
   `kernel` 0.160.0 and `httpx` 0.29.0.
2. The main process starts a Kernel browser and the worker attaches Browser Use to it by CDP
   URL from this machine.
3. One agent step on the LambdaTest playground home page, with the model reached through
   the gateway, returns a valid action. This proves DeepSeek V4.1 Flash can produce the
   structured output Browser Use needs.

If any leg fails, STOP. Report the exact error or the raw model replies (no keys, no CDP
URL) and what you tried. Do not switch the model, the client, the harness or the Browser
Use version on your own.

## Milestone 2: the site-understanding run

`scripts/understand_site.py --site <key>` does one run on one site, start to finish.

### The site record

The agent's final answer, with exactly these fields:

| Field | Content |
| --- | --- |
| `summary` | What the site is and what user data an account holds, under 80 words |
| `signin_url` | The sign-in page |
| `account_map` | Object, name to URL, for the account pages found, such as register, orders, wishlist, profile, addresses, returns |
| `forbidden_patterns` | URL fragments that would change something: add to cart, checkout, logout and the like |
| `agent_policy_quote` | Under 15 words, what the site itself says about automated use, or null |
| `agent_policy_checked_at` | Today's date |
| `collector_order` | `["session"]` |

The main process validates it before sending: required fields present, every URL on the
site's own host. If validation fails, send no site record and exit non-zero.

## Storing results (`persona/ingest.py`, main process)

POST to `INGEST_URL` with header `x-ingest-token`, using `httpx` with `trust_env=False`.

Body: `{"site": <key>, "run_id": <new uuid per run>, "trace_steps": [...], "danger": [...],
"site_record": {...}}`. Send only the parts you have. The format is in `supabase/README.md`.

- One trace step per agent step: `step` (from 1), `tool`, `args_redacted` (the URL or the
  clicked element's role and name, or an empty object), `url` (the page the agent was on),
  `allowed`, `latency_ms`, `tokens_in`, `tokens_out`.
- Send the trace even when the run fails or is blocked.
- If the endpoint returns anything but 200, print the status and body and exit non-zero. Do
  not work around it. The endpoint is maintained from the planning chat.

## What a run prints

Status lines, counts, cost and the stored site record. Never a key, the ingest token, the
gateway token or the CDP URL.

## Tests (offline, no network, no browser)

Main environment:

- The two guard functions, kept in a module that imports nothing from Browser Use:
  `navigate` to another host is refused, a forbidden-pattern URL is refused, `click` is
  refused for a link to another host, a button not on the allowlist and a text input, and
  allowed for a same-host link and a button named "Next".
- The gateway refuses a call without the right token.
- The gateway refuses a call once the cap is reached, and the model is not called.
- A site record with a URL on another host fails validation.
- The existing spend guard test still passes.

Worker environment:

- The action registry holds exactly the keep list.

## Done when

1. The tests pass in both environments.
2. `python scripts/understand_site.py --site <key>` has been run once for each of the three
   sites, one after another. Each either stored a site record and trace (ingest replied
   200) or stopped on a block with a danger row stored.
3. With `DAILY_CAP_USD=0` the script refuses before starting a browser.
4. Branch `step-3-site-understanding`, one pull request. In the description, for each site:
   steps used, pages loaded, clicks allowed and refused, tokens, cost, the stored site
   record, and anything that failed or looked wrong. Also how each guard is attached in
   0.13.14, and the list of built-in actions that were removed. README status line updated.

Do not edit `supabase/` or `docs/`. Never print keys, tokens or the CDP URL.

DO NOT add new features, only implement what is specified.
