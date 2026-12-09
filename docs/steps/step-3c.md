# Step 3c brief: the worker holds no keys, and the gateway keeps time

This is step A of the skeleton plan (spec, tab "Skeleton council"). It fixes two faults in
code that is already merged. It does not change what the model sees or what it may do.

Builds on `main` with pull requests 5 and 6 merged. One branch `step-3c-worker-isolation`
from `main`, one pull request. Run no site script until this step's own final check.

## Why

**Fault 1: the worker loads the keys.** Browser Use 0.13.14 calls `load_dotenv()` when it is
imported; six of its modules do. The search starts in Browser Use's own folder and walks
up. `.venv-bu` sits inside the repo, so the search reaches the repo's `.env` and loads it.
`worker_environment()` passes no key, yet the worker has held `TINFOIL_API_KEY`,
`KERNEL_API_KEY`, `INGEST_URL` and `INGEST_TOKEN` on every run, because they arrive after
the process starts. The installed python-dotenv does nothing when
`PYTHON_DOTENV_DISABLED=1` is set. Both facts were checked with a dummy value, in a child
started as a script file the way the worker starts: a `.env` above the worker environment
was loaded on `import browser_use`, and was not loaded with the switch set.

**Fault 2: the gateway waits without limit.** `tinfoil_caller` calls the model with no time
limit. The OpenAI client inside `TinfoilAI` waits up to 600 seconds and retries twice.
`Gateway.chat` holds its lock all that time, so when the worker gives up at 90 seconds its
next call queues behind the stuck one. `run_worker` also reads the gateway's totals before
the gateway has closed, so a call that finishes late is in the day's total but missing from
the run's printout.

## 1. The worker stops loading `.env`

- `worker_environment()` in `persona/runner.py` sets `PYTHON_DOTENV_DISABLED` to `1`.
- `worker/run.py` sets it as well, beside the three switches at the top of the file, before
  Browser Use is imported. Both files in `tests_bu/` do the same.
- New pure function in `persona/config.py`: `settings_held(environ)` returns the names from
  `REQUIRED_KEYS` that are present in the mapping it is given. Names only, never a value.
- `worker/run.py` calls it on `os.environ` twice: once before Browser Use is imported and
  once straight after. If it returns anything, the worker exits with code 3 and one line
  that lists the names. It prints no value.

## 2. The gateway keeps time

- `persona/gateway.py` gets a constant `MODEL_CALL_TIMEOUT_SECONDS = 75` and an exception
  `ModelCallTimeout`.
- `tinfoil_caller` builds its client with `timeout=MODEL_CALL_TIMEOUT_SECONDS` and turns the
  SDK's own retries off by setting `max_retries = 0` on the OpenAI client that `TinfoilAI`
  wraps (its `.client` attribute). When a call raises `openai.APITimeoutError`, the caller
  raises `ModelCallTimeout`.
- Do not copy the client and do not build a second one (`with_options`, `copy`,
  `OpenAI(...)`). The Tinfoil client carries the verified enclave connection, and a copy
  may not.
- `Gateway.chat` answers a `ModelCallTimeout` with status 504 and
  `{"error": "the model did not reply within 75 seconds"}`, adds one to a new
  `gateway.timeouts`, and releases the lock as for any other reply. A timed-out call has no
  token counts, so it adds nothing to the cost.
- The worker's own limit now comes from the main process. `persona/runner.py` gets
  `WORKER_MODEL_TIMEOUT_SECONDS = 90`. `worker_environment()` passes it as
  `PERSONA_LLM_TIMEOUT_SECONDS`. `worker/run.py` uses that value for `llm_timeout` in place
  of the number 90.
- `run_worker` builds its `WorkerRun` after the gateway has closed, so the totals include a
  call that finished while the gateway was closing. `WorkerRun` gains `model_timeouts`.
  `scripts/understand_site.py` prints it on its "Model calls" line.
- `README.md`: one line in the worker section saying that the worker environment sets
  `PYTHON_DOTENV_DISABLED` and why.

Checked against tinfoil 0.15.0 and the openai package it installs: `TinfoilAI.__init__`
takes `timeout` and has no `max_retries` argument; `TinfoilAI.client` is the OpenAI client
and `TinfoilAI.chat` is that client's `chat`; the client reads its `max_retries` attribute
at request time; the defaults are 600 seconds and 2 retries.

## 3. Tests

In `tests/` (main environment):

1. `settings_held` returns the names that are present, and nothing from the values.
2. `worker_environment()` holds `PYTHON_DOTENV_DISABLED=1` and
   `PERSONA_LLM_TIMEOUT_SECONDS`, and holds none of `REQUIRED_KEYS` even when the parent
   environment has all four set to dummy values.
3. `MODEL_CALL_TIMEOUT_SECONDS` is lower than `WORKER_MODEL_TIMEOUT_SECONDS`.
4. Gateway: a caller that raises `ModelCallTimeout` gets status 504, `timeouts` is 1, the
   cost is unchanged, and the next call returns 200 without waiting.
5. `tinfoil_caller`, with `tinfoil.TinfoilAI` replaced by a fake: the fake was built with
   `timeout=MODEL_CALL_TIMEOUT_SECONDS`; its `.client.max_retries` is 0 afterwards; the call
   went through that same object; an `openai.APITimeoutError` comes out as
   `ModelCallTimeout`.
6. `run_worker`, with `kernel_browser`, `worker_python`, `caller_for` and `subprocess.run`
   replaced by fakes, so no browser, no worker and no real model client start: the fake
   worker starts one slow model call through the gateway and returns before it finishes. The returned `WorkerRun` counts that call, and its `cost_usd` equals the
   change in the spend file. This test fails on `main` today.

In `tests_bu/` (worker environment):

7. The proof for fault 1. Plant a file named `.env` that holds only
   `PERSONA_DOTENV_PROBE=dummy` in the root folder of the worker environment
   (`sys.prefix`). Browser Use's search finds that file before it can reach the repo's
   `.env`. If a `.env` is already there, fail with a clear message and touch nothing.
   Start two child processes. Each runs a small script file that imports `browser_use` and
   prints whether `PERSONA_DOTENV_PROBE` is in its environment. Write the script to a
   temporary folder and start it as `sys.executable -P <script>` with that folder as the
   working directory, the way the runner starts the worker. Do not use `python -c`:
   python-dotenv then searches from the working directory instead, and the child would
   read the repo's real `.env`. Neither child is given any of `REQUIRED_KEYS`.
   - Without `PYTHON_DOTENV_DISABLED`: prints `True`. This shows the test can see the leak.
   - With `PYTHON_DOTENV_DISABLED=1`: prints `False`.
   Remove the planted file in a `finally`.
8. `worker/run.py`, started as a child process whose environment the test builds, with
   `KERNEL_API_KEY=dummy` as its only name from `REQUIRED_KEYS`, exits with code 3. Its
   output names `KERNEL_API_KEY` and does not contain `dummy`.

## Done when

1. `python -m unittest discover -s tests` passes in `.venv` and
   `python -m unittest discover -s tests_bu` passes in `.venv-bu`. Give both counts.
2. `python scripts/hello.py` still gets a model reply. This is the real Tinfoil client with
   the time limit set and retries off.
3. One run: `python scripts/understand_site.py --site lambdatest-playground`. It stores a record
   and a trace as before. Note the day's spend total before and after. The difference
   equals the run's printed cost.
4. One pull request. In the description: both test counts, the tokens and cost of the
   `hello.py` call, the run's row as in the step 3b table, and the spend total before and
   after the run.

## Not in this step

Do not build any of these here. They are later steps: removing `find_text` or any other
action, the system prompt, the frame check, proxy settings, package hashes, a watchdog
thread in the gateway.

The 75-second limit is the client's wait for the reply. A reply that arrives a few bytes at
a time could pass it. The worker's own 90-second limit still stands behind it.

After this step is merged the founders rotate the Tinfoil key, the Kernel key and the
ingest token. There is nothing for Claude Code to do there.

Rule 9 applies to every command that runs Persona code. Do not edit `supabase/` or `docs/`.
Never print keys, tokens or the CDP URL.

DO NOT add new features, only fix what is specified.
