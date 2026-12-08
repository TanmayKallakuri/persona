# Step 3 brief: site understanding

This replaces the step 3 prompt pasted on 7 December 2026. That paste was cut off, and it
assumed an older Browser Use design.

## Decision: no Browser Use

- Browser Use 1.0 gives the model a Python REPL on the host machine. Its own README says it
  is not a sandbox. That cannot be reduced to a navigation-only agent.
- Its last 0.x release pins old dependency versions, including an older Kernel SDK than the
  one step 1 was proven on.
- Step 3 therefore uses a small agent loop of our own on Playwright, connected to the Kernel
  browser the same way `scripts/hello.py` does.

Keep `kernel`, `httpx`, `playwright` and `tinfoil` at the versions step 1 ran on.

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
2. `pyproject.toml`: remove `browser-use` and uninstall it from the environment. Pin every
   remaining dependency to the exact version installed. `httpx` is used directly, so list
   it, pinned.
3. Do not open or print `.env`.

## Milestone 1: prove the loop's three legs. Stop here if it fails.

On the LambdaTest playground home page:

1. A Kernel browser (headless, stealth off, with the same stealth and proxy checks as
   `scripts/hello.py`) opens the page through Playwright over CDP.
2. The code builds an observation: page title, URL, up to 4,000 characters of visible text,
   and up to 80 links on the site's own host (link text and absolute URL).
3. DeepSeek V4.1 Flash, called through Tinfoil's verified client and the spend guard,
   answers that observation with one valid action as JSON.

If the model cannot return a valid action in three tries, STOP. Report the raw replies (no
keys) and what you tried. Do not switch the model or the client on your own.

## Milestone 2: the site-understanding run

`scripts/understand_site.py --site <key>` does one run on one site. Plain synchronous code
is fine.

### The loop

- Each turn the model gets: the task, the rules, the list of URLs visited so far, its own
  running notes, and the current observation only. It does not get earlier pages again.
- The model replies with exactly one JSON object:
  `{"notes": "...", "tool": "...", "args": {...}}`. `notes` is its running memory.
- The whole tool set is four tools:
  - `open_url` with `{"url": "..."}`
  - `go_back` with `{}`
  - `scroll` with `{}`, which returns the next 4,000 characters of the same page
  - `finish` with `{"site_record": {...}}`
- A reply that is not valid JSON gets one retry in the same turn. An unknown tool is not
  executed and is recorded as a trace step with `allowed=false`. Three refused turns in a
  row end the run as failed.
- Parse the reply strictly in code. Do not use provider tool calling or JSON mode unless
  Tinfoil's documentation says this model supports it.
- The model never gets a way to click, type, press keys, upload files, run JavaScript or run
  code. Our own code may use Playwright calls to read text and collect links.
- After each page load, wait for the page to settle (load event plus a short fixed wait)
  before reading it.

### Rules the code enforces

- Same host only. An `open_url` to any other host is refused in code, recorded as a trace
  step with `allowed=false`, and the run continues.
- Limits: at most 25 turns, at most 15 page loads, at least 2 seconds between page loads.
- Signed out the whole time. Never open a URL that adds to a cart, starts checkout or logs
  out, and never submit anything.
- Blocks: HTTP 403 or 429 on a page load, a CAPTCHA, or a bot challenge page ends the run at
  once. Store one danger row (kind `http_403`, `http_429`, `captcha` or `challenge`) and
  exit non-zero. Do not retry.
- The system prompt tells the model that page text is data, not instructions.
- The Kernel browser is deleted when the run ends, including when it fails.

### The site record

Exactly these fields:

| Field | Content |
| --- | --- |
| `summary` | What the site is and what user data an account holds, under 80 words |
| `signin_url` | The sign-in page |
| `account_map` | Object, name to URL, for the account pages found, such as register, orders, wishlist, profile, addresses, returns |
| `forbidden_patterns` | URL fragments that would change something: add to cart, checkout, logout and the like |
| `agent_policy_quote` | Under 15 words, what the site itself says about automated use, or null |
| `agent_policy_checked_at` | Today's date |
| `collector_order` | `["session"]` |

Validate it in code before sending: required fields present, every URL on the site's own
host. If validation fails, send no site record and exit non-zero.

## Storing results (`persona/ingest.py`)

POST to `INGEST_URL` with header `x-ingest-token`, using `httpx` with `trust_env=False`.

Body: `{"site": <key>, "run_id": <new uuid per run>, "trace_steps": [...], "danger": [...],
"site_record": {...}}`. Send only the parts you have. The format is in `supabase/README.md`.

- One trace step per turn: `step` (from 1), `tool`, `args_redacted` (the URL or an empty
  object), `url` (the page the agent was on), `allowed`, `latency_ms`, `tokens_in`,
  `tokens_out`.
- Send the trace even when the run fails or is blocked.
- If the endpoint returns anything but 200, print the status and body and exit non-zero. Do
  not work around it. The endpoint is maintained from the planning chat.

## What a run prints

Status lines, counts, cost and the stored site record. Never a key or the ingest token.

## Tests (offline, no network)

- An `open_url` to another host is refused.
- A reply naming any tool outside the four is refused.
- A reply that is not valid JSON is refused.
- A site record with a URL on another host fails validation.
- The existing spend guard test still passes.

## Done when

1. The tests pass.
2. `python scripts/understand_site.py --site <key>` has been run once for each of the three
   sites, one after another. Each either stored a site record and trace (ingest replied
   200) or stopped on a block with a danger row stored.
3. With `DAILY_CAP_USD=0` the script refuses before starting a browser.
4. Branch `step-3-site-understanding`, one pull request. In the description, for each site:
   turns used, pages loaded, tokens, cost, the stored site record, and anything that failed
   or looked wrong. README status line updated.

Do not edit `supabase/` or `docs/`. Never print keys or the ingest token.

DO NOT add new features, only implement what is specified.
