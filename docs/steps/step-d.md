# Step D brief: the dream loop

This is step D of the skeleton plan (spec, tab "Skeleton council"). It builds the loop that
runs a dreaming phase: code builds the list of jobs that may run next, the main slot picks
one, the job runs, and its results and end state are stored and read back. The main slot
starts with a rule in it, not a model.

Builds on `main` with pull requests 9 and 10 merged. One branch `step-d-dream-loop` from
`main`, one pull request. `worker/` and `persona/guards.py` are not touched in this step.

## The backend is ready

A dream is stored through a new endpoint, `dream`, beside `ingest`: same host, same
`x-ingest-token` header, same token. Its address is `INGEST_URL` with the last path segment
replaced by `dream`. The full description is in
`git show origin/step-d-backend:supabase/README.md`, section "Running a dreaming phase".
Read it before writing code. In short:

- The body is a JSON object with an `op`: `open`, `start_job`, `finish_job`, `finish` or
  `state`.
- Every 200 reply is the read-back: `dream_id`, `status`, `sites`, `max_jobs` and `jobs`.
  Each job holds `job_id`, `seq`, `role`, `site`, `attempt`, `state`, `reason_code`,
  `chosen_by`, `fallback` and `counts`.
- The database holds the rules: one job at a time, at most two attempts per site, none
  after `done` or `blocked`, a job ceiling, and a finish that changes nothing when repeated.
- `open` on an existing dream marks a job left `running` as `abandoned`.
- A refused call is a 400 with `{"error": "..."}`.

## 1. Providers move into code, and a rule can fill a role

- `persona/models.py` gets the provider facts: `PROVIDERS` holds `tinfoil` (private, key in
  `tinfoil_api_key`) and `rule` (private, no key). `Provider.api_key_setting` may be `None`.
- `models.toml` loses its `[providers.tinfoil]` section. A `providers` section in the file
  is now an error that says provider facts live in code. A model's `provider` must be in
  `PROVIDERS` and must not be `rule`.
- A role may name a rule instead of a model: `rule:<name>`. It needs no `[models]` entry.
  It resolves to a model with that id, the provider `rule` and both prices 0. `<name>` must
  be registered in `RULES`, otherwise loading fails. The `PERSONA_MODEL_<ROLE>` override
  takes a rule the same way.
- New `persona/rules.py`: `RULES` maps a rule's name to a function that takes the chat
  messages and returns the reply text. It holds one rule, `first_job` (part 2).
- `persona/gateway.py`: `caller_for` returns a rule caller for the provider `rule`. Called
  with `(model_id, messages, schema, schema_name)`, it runs the rule named after `rule:`
  and returns an object shaped like a chat completion: `choices[0].message.content` is the
  rule's text, and `usage.prompt_tokens` and `usage.completion_tokens` are 0. So a rule
  goes through the spend guard and the gateway exactly as a model does.
- `models.toml`: `main = "rule:first_job"`. The other three roles stay as they are.
- `scripts/hello.py` uses the `site_mapper` role in place of `main`. Update the README line.

## 2. The main slot

New `persona/dream.py`. The main slot picks the next job from a list that code built.

- What it is sent, and nothing else: a system message with the text below, and one user
  message whose content is JSON with three keys. `candidates` is a list of
  `{"id", "role", "site", "attempt"}`. `jobs` is the jobs so far, each
  `{"seq", "role", "site", "attempt", "state", "reason_code", "counts"}`. `max_jobs` is the
  ceiling. No address, no page text, no site record, no job id.
- The system message, word for word:

  ```text
  You plan a dreaming phase. You are given the jobs that can run next and the jobs that have run. Pick one job to run next, or stop.

  Reply with JSON only: {"choice": "<the id of one candidate>"} or {"choice": "stop"}.
  ```

- The call is made inside the spend guard, with the caller of the `main` role, and with
  this schema under the name `choice`:
  `{"type": "object", "properties": {"choice": {"type": "string"}}, "required": ["choice"], "additionalProperties": false}`.
- The reply is valid when it is a JSON object with the one key `choice`, whose value is a
  candidate's id or `stop`. Anything else, or a call that fails for a reason other than the
  spend guard refusing it, is a fallback: the first candidate is taken and the job is
  started with `fallback` true.
- `chosen_by` is the id of the model in the main slot, here `rule:first_job`.
- The rule `first_job` reads the user message's JSON and replies
  `{"choice": "<id of the first candidate>"}`, or `{"choice": "stop"}` when there is none.

## 3. Candidates

Code builds the candidates from the read-back, in the order of the dream's `sites`. In this
step the only role is `site_mapper`. A site is a candidate when the dream is `open`, no job
is `running`, the number of jobs is under `max_jobs`, no `site_mapper` job on it ended
`done` or `blocked`, and it has had fewer than two. Ids are `c1`, `c2` and so on.

## 4. One mapping job

New `persona/mapping.py`. It holds what `scripts/understand_site.py` does today from
starting the worker to having the parts to store, as one function that both scripts call.
`SITES` moves there.

It returns the job's end state, its reason code, its counts, the trace steps (each with its
`model`), the danger rows and the site record, stamped and included only when it passed
validation.

| What the worker returned | `state` | `reason_code` |
| --- | --- | --- |
| Status `ok` and the record passes validation | `done` | none |
| Status `ok` and the record fails validation | `failed` | `record_not_valid` |
| Status `blocked` | `blocked` | the danger kind, such as `http_403` |
| No result | `failed` | `worker_no_result` |
| Anything else | `failed` | `no_site_record` |

`counts` holds `steps`, `refused_steps`, `page_loads`, `model_calls`, `model_timeouts`,
`tokens_in`, `tokens_out` and `cost_usd`.

A part with nothing in it is left out, not sent as an empty list: the backend refuses an
empty `trace_steps` or `danger`.

`scripts/understand_site.py` calls this function, still sends through `ingest`, and prints
the same lines as today.

## 5. The store

New `persona/dream_store.py`: one function per `op`. It posts with `httpx`,
`trust_env=False`, a 30 second limit and the `x-ingest-token` header, as `persona/ingest.py`
does. A 200 returns the read-back. Any other status raises an error that carries the status
and the error text, with the token removed from it.

`finish_job` is tried up to three times, two seconds apart, when the connection fails or
the status is 500 or above. That is safe because a repeated finish changes nothing. No
other `op` is retried.

## 6. The loop and the script

The loop, in `persona/dream.py`, takes the store, the mapping function and the main slot's
caller as arguments, so tests can pass fakes.

1. `open`. Print how many jobs were marked abandoned, when any were.
2. If the dream is not `open`, print its state and end.
3. Build the candidates. If there are none, `finish` with `finished` and end.
4. Check the spend guard. If the cap is reached, print that, leave the dream open and end
   with exit code 1.
5. Ask the main slot. On `stop`, `finish` with `stopped` and end.
6. `start_job`, run the mapping job, `finish_job` with everything it returned, print one
   line for the job, and go to step 3.

If the process is interrupted or the mapping job raises, the loop does not finish the job.
The job stays `running` and the next `open` marks it abandoned. The browser and the worker
are still cleaned up by `run_worker`, as today.

`scripts/dream.py`:

- `--user <uuid>`: required.
- `--sites a,b`: required for a new dream. Each must be a key of `SITES`.
- `--max-jobs N`: default twice the number of sites.
- `--dream <uuid>`: pick an existing dream up again. `--sites` and `--max-jobs` are then
  not needed.
- `--stop-after N`: end this process after N jobs and leave the dream open.

It prints the dream id first, then one line per job, then the dream's status and its jobs.
A job line holds the sequence number, role, site, attempt, what chose it, whether it was a
fallback, the end state with its reason code, and the counts. It never prints a site
record's text, a key or a token.

`README.md`: a short "Dreaming phase" section with the commands, and the Models section
brought in line with part 1.

## Tests

In `tests/`. No browser, no model, no network: a fake store and a fake mapping function.
The fake store follows the rules listed in the backend README.

1. Models: the committed `models.toml` loads, and `main` is `rule:first_job` on the
   provider `rule` at price 0. An unknown rule name fails. A `providers` section in the
   file fails. A model on an unknown provider fails. A private-only role may use a rule.
   Update the existing model tests to the new shape.
2. The rule caller returns the completion shape with 0 tokens, and a call through
   `SpendGuard.call` leaves the day's total unchanged.
3. Candidates: a new dream gives every site in order. A `done` site and a `blocked` site
   are left out. A site that `failed` once, and one `abandoned` once, come back as attempt
   2. A site with two jobs is left out. A running job, a closed dream and a reached
   ceiling each give none.
4. The main slot: a valid choice is taken. A reply that is not JSON, one that names an
   unknown id, one with a second key, and a caller that raises each fall back to the first
   candidate with `fallback` true. `stop` ends the dream as `stopped`.
5. What the main slot is sent holds exactly the keys in part 2. Marker texts planted in a
   fake job's site record, trace addresses and danger detail appear nowhere in it.
6. Two sites give two jobs in order, each finished with what the mapping returned, and the
   dream ends `finished`.
7. Resume after a clean stop: with `--stop-after 1` one job runs and the dream stays open.
   A second run with the same dream id runs only the second site.
8. Resume after a kill: the fake mapping raises `KeyboardInterrupt` during the second job.
   No finish is sent for it. A second run marks it abandoned, runs the second site as
   attempt 2, and does not run the first site again.
9. `finish_job` that fails to connect once and then succeeds ends the job once, and the
   mapping is not run twice. Three failures end the run with exit code 1.
10. A spend cap that is already reached starts no job, leaves the dream open and gives exit
    code 1.
11. `understand_site.py` with the mapping function faked sends the same body as before:
    `site`, `run_id`, the trace steps with `model` and `reason_code`, the danger rows and
    the stamped site record.
12. Nothing the scripts print in these tests holds the fake token or a planted marker.

## Live check

After every test passes, three commands, in this order:

```
python scripts/dream.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772 --sites lambdatest-playground,practicesoftwaretesting --stop-after 1
python scripts/dream.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772 --dream <the dream id it printed>
python scripts/dream.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772 --dream <the same dream id>
```

Expected: the first runs one job, on `lambdatest-playground`, and leaves the dream open.
The second runs one job, on `practicesoftwaretesting`, and the dream ends `finished`. The
third starts nothing. If a job ends `failed`, the loop will give that site its second
attempt by itself: let it, and report it. Do not run any command a fourth time, and do not
change a prompt, a guard or a limit to make a run pass.

If the `dream` endpoint answers with anything other than what the backend README
describes, stop and report the status and the error text. Do not work around it.

## Done when

1. `python -m unittest discover -s tests` passes in `.venv` and
   `python -m unittest discover -s tests_bu` still passes in `.venv-bu`. Give both counts.
2. The three commands behaved as expected. Give the lines each printed.
3. One pull request. In the description: the test counts, the printed lines, and anything
   the endpoint did that the backend README does not describe.

Rule 9 applies to every command that runs Persona code. Do not edit `supabase/` or `docs/`.
Never print keys or tokens. Do not merge any pull request.

## Not in this step

- A model in the main slot. Only the rule runs live.
- Sign-in, the signed-in reader, the extractor, and any role other than `site_mapper`.
- Jobs in parallel.
- Any change to `worker/`, the guards or the prompts.

DO NOT add new features, only implement what is specified.
