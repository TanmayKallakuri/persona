# Step 3b brief: model roles, block check, record quality

Builds on step 3 (pull request 4, which must be merged first). Four small changes, one
branch `step-3b-model-roles` from `main`, one pull request.

## 1. Swappable models

Founder decision, 8 December 2026: no role is tied to a model. Changing a model is a
one-line config change with no code change.

**New file `models.toml`** at the repo root. It is committed and holds no secrets.

- `[providers.<name>]`: `private` (true when the provider is an attested enclave) and
  `api_key_setting` (the name of the `Config` field that holds its key).
- `[models.<id>]`: `provider`, `input_usd_per_million`, `output_usd_per_million`.
- `[roles]`: `main`, `site_mapper`, `account_reader`, `extractor`, each naming a model id.
- `private_only_roles = ["account_reader", "extractor"]`.

Initial content:

| Model id | Provider | Input | Output |
| --- | --- | --- | --- |
| `deepseek-v4-1-flash` | tinfoil | 0.60 | 1.45 |
| `kimi-k3-1-pro` | tinfoil | 4.00 | 20.00 |
| `glm-5-3` | tinfoil | 1.80 | 5.75 |

Provider `tinfoil` has `private = true`. Every role starts on `deepseek-v4-1-flash`.

**Code:**

- `persona/models.py` loads and validates the file at start-up, before any browser starts.
  Every role must name a listed model. Every model must name a listed provider and have
  both prices. A private-only role must point at a private provider. A failure exits with a
  clear message.
- The price table in `persona/spend.py` goes away. `models.toml` is the one source of
  prices.
- The gateway has no model constant. A run is started for a role, and the gateway resolves
  the role to its model and provider. The worker never names a model.
- One caller function per provider. Only `tinfoil` exists today.
- For experiments, an environment variable `PERSONA_MODEL_<ROLE>` (for example
  `PERSONA_MODEL_SITE_MAPPER`) overrides the file for one command. It passes the same
  validation.
- `scripts/understand_site.py` runs as the `site_mapper` role. `scripts/hello.py` uses the
  `main` role.
- A run prints its role and model at the start. Each trace step sent to ingest carries
  `model`, the model id.

**Tests:** an unknown model, a missing price and a private-only role on a non-private
provider each fail validation; the override works; the gateway calls the role's model.

## 2. Block check

- A CAPTCHA element on a page is not a block by itself. `automationexercise.com` loaded
  normally with status 200 and was stopped only because a CAPTCHA widget sits on the page.
- A block is one of: HTTP 403 or 429; a challenge page (the title and challenge markers
  already in use); or a CAPTCHA that stands in the way, meaning its frame is visible and the
  page has under 200 characters of other visible text.
- Make the decision a pure function in `persona/guards.py` that takes the probe values, and
  test it.
- Then run `automationexercise` once. The earlier danger row was a false positive. The
  planning chat will annotate it.

## 3. Site record quality

- `agent_policy_quote`: a sentence from the site's own pages about automated use or testing.
  Lines from `robots.txt` do not count. No line breaks. Null when none is found.
- `forbidden_patterns`: only URL fragments that change something when opened or submitted.
  Pages such as register, account or admin are not forbidden patterns.
- Buttons named exactly "Toggle navigation" or "Toggle menu" join the navigation allowlist.
- Then run `lambdatest-playground` and `practicesoftwaretesting` once each.

## 4. Tests for the guard inside the worker

In `tests_bu`, drive `GuardedTools.act` with a fake browser session:

- A landing on another host goes back and is traced with `allowed=false`.
- The page-load limit refuses the next page load.
- Three refusals in a row end the run.
- An action outside the keep list is refused.

## Done when

1. The tests pass in both environments.
2. Each of the three sites has been run once, as the `site_mapper` role, with the model
   printed at the start. Each either stored a site record and trace or stopped on a real
   block.
3. With `DAILY_CAP_USD=0` the script refuses before starting a browser.
4. One pull request. In the description: per-site results as in step 3, and the role to
   model table that was used.

Rule 9 applies to every command that runs Persona code. Do not edit `supabase/` or `docs/`.
Never print keys, tokens or the CDP URL.

DO NOT add new features, only implement what is specified.
