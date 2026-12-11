# Backend

Supabase project `persona` (ref `ruvbwscqoueqjmecnrmo`, region us-west-1, free plan).

This folder is maintained from the planning chat. Coding agents working elsewhere in the repo do not edit it.

## What is here

- `migrations/`: the SQL already applied to the project, in order.
- `functions/ingest/`: the Edge Function that writes events, trace steps, danger rows and site records.
- `functions/dream/`: the Edge Function that runs a dreaming phase: it opens a dream, starts and finishes its jobs, and returns the read-back.

## Tables

| Table | Holds | Who can read |
| --- | --- | --- |
| `site_registry` | One record per site: summary, sign-in URL, account map, terms on agents, approval, and the addresses the signed-in reader may open | Any signed-in user |
| `events` | What a user did on a site | That user only |
| `traits` | Inferences about a user, with the events behind them | That user only |
| `danger_ledger` | Blocks and challenges the agent hit | That user only |
| `trace_steps` | Every agent step | That user only |
| `dreams` | One dreaming phase for one user: its sites and its job ceiling | That user only |
| `jobs` | One role on one site, one attempt, with its end state and counts | That user only |

No signed-in user can write to any table. Anonymous callers can read nothing.

An event must name a site that already has a `site_registry` row.

## Writing events

`POST https://ruvbwscqoueqjmecnrmo.supabase.co/functions/v1/ingest`

Headers:

- `Content-Type: application/json`
- `x-ingest-token`: the shared token. It lives in the function's secrets as `INGEST_TOKEN` and in the orchestrator's `.env`. It never goes to the model.

Body:

```json
{
  "user_id": "<uuid of the user>",
  "site": "bestbuy",
  "run_id": "<uuid, optional>",
  "events": [
    {
      "collector": "session",
      "type": "purchased",
      "occurred_at": "2026-11-01T00:00:00Z",
      "item_ref": "order-123/item-1",
      "merchant": "Best Buy",
      "category": "electronics",
      "amount": 19.99,
      "currency": "USD",
      "payload": {},
      "raw_ref": null
    }
  ]
}
```

- `collector` is one of `export`, `email`, `session`, `api`.
- `type` is one of `viewed`, `searched`, `saved`, `purchased`, `returned`, `reviewed`, `booked`.
- `collector`, `type`, `occurred_at` and `item_ref` are required. A batch holds 1 to 500 events.

Reply: `{"received": 1, "inserted": 1, "duplicates": 0}`.

An event with the same user, site, type, item and time as a stored one is skipped, so sending a batch twice inserts nothing the second time.

A purchase read from a signed-in account (`collector` `session`, `type` `purchased`) is one order line, and is stored once for its user, site and `item_ref`, whatever its time. The reading job builds that `item_ref` in code from the order page's own address and the item's name, so a later read of the same line adds nothing even when the extractor read another date. The first read stands: a wrong date in it is not corrected by a later one.

## Writing trace steps, danger rows and site records

Same endpoint, same header. Any mix of the four parts can go in one request, and `site` is always required. If one part is refused, nothing in the request is written.

```json
{
  "site": "bestbuy",
  "run_id": "<uuid, required with trace_steps or danger>",
  "user_id": "<uuid, required with events, otherwise optional>",
  "trace_steps": [
    {
      "step": 1,
      "tool": "navigate",
      "args_redacted": {},
      "url": "https://www.example.com/",
      "allowed": true,
      "latency_ms": 120,
      "tokens_in": 0,
      "tokens_out": 0,
      "model": "deepseek-v4-1-flash",
      "reason_code": null
    }
  ],
  "danger": [
    { "kind": "captcha", "detail": {}, "fallback_collector": "email" }
  ],
  "site_record": {
    "summary": "What the site is and what user data it holds.",
    "signin_url": "https://www.example.com/signin",
    "signed_in_marker": null,
    "account_map": {},
    "forbidden_patterns": [],
    "export_method": null,
    "agent_policy_quote": null,
    "agent_policy_checked_at": "2026-12-07",
    "collector_order": ["session"]
  }
}
```

- `trace_steps`: `step`, `tool` and `allowed` are required. 1 to 500 per request. A step already stored for the same run is skipped. `model` is optional: the id of the model that chose the step, as named in `models.toml`. A missing or blank `model` is stored as null. `reason_code` is optional: why a refused step was refused, as a short code from the fixed list in `persona/guards.py`. It is lower-case letters, digits and underscores, at most 40 characters, and a request holding any other value is refused. A missing or blank `reason_code` is stored as null.
- `danger`: `kind` is one of `captcha`, `challenge`, `http_403`, `http_429`, `unexpected_mfa`, `tos_notice`, `blocked_action`. 1 to 50 per request. One row is kept per run, site and kind.
- `site_record`: stored as a proposal. A new proposal replaces the last one. `approved_by`, `approved_at` and `readonly_post_allowlist` cannot be sent here: a person sets them in the database. Once a site is approved, ingest can no longer change its record.
- The caller redacts before sending. `args_redacted`, `url` and `detail` must never hold a password, a verification code, a cookie or a session token.

Reply: one entry per part sent, for example `{"site_record": "proposed", "trace_steps": {"received": 1, "inserted": 1, "duplicates": 0}, "danger": {"received": 1, "inserted": 1, "duplicates": 0}}`. Event counts stay at the top level as before.

## Running a dreaming phase

`POST https://ruvbwscqoueqjmecnrmo.supabase.co/functions/v1/dream`, with the same `x-ingest-token` header as ingest. The body is a JSON object with an `op`:

| `op` | Fields | What it does |
| --- | --- | --- |
| `open` | `dream_id`, `user_id`, and for a new dream `sites` and `max_jobs` | Creates the dream, or picks an existing one up again. On an existing dream a job left running is marked `abandoned` with the code `process_ended` |
| `start_job` | `dream_id`, `role`, `site`, `chosen_by`, `fallback` | Starts the next job and returns its `job_id`. For an `account_reader` job it also returns that site's `read_addresses` and `allowed_hosts` |
| `finish_job` | `job_id`, `state`, `reason_code`, `counts`, and optionally `trace_steps`, `danger`, `site_record`, `events` | Stores what the job produced and its end state, in one transaction |
| `finish` | `dream_id`, `status` (`finished` or `stopped`) | Closes the dream |
| `state` | `dream_id` | Returns the read-back and changes nothing |

Every reply is the read-back: `{"dream_id", "status", "sites", "reader_sites", "max_jobs", "jobs": [...]}`. `reader_sites` lists the dream's sites that hold both approvals a signed-in read needs: the addresses to read and the hosts the browser may reach. Each job holds `job_id`, `seq`, `role`, `site`, `attempt`, `state`, `reason_code`, `chosen_by`, `fallback` and `counts`. It holds site keys, counts, states and codes only: no address, no page text, no payload. `open` adds `abandoned_now`, `start_job` adds `job_id` (and `read_addresses` and `allowed_hosts` for an `account_reader` job, which is the one place an address or a host is returned), and `finish_job` adds `job_id` and `stored` (what ingest would have replied), or `repeat: true`.

The rules are in the database, not in the caller:

- A dream has 1 to 20 sites, each a site key given once, and a ceiling of 1 to 50 jobs. A resume does not change them.
- `role` is `site_mapper`, `account_reader` or `extractor`. A job's site must be one of the dream's sites.
- One job runs at a time. A site gets at most two attempts per role, and none after a job on it ended `done` or `blocked`.
- A job ends `done`, `failed` or `blocked`. `failed` and `blocked` need a `reason_code` in the same format as on trace steps.
- The job's id is the `run_id` of everything it stores, and the user and the site come from the dream and the job, never from the caller.
- Finishing a job that has already ended changes nothing and stores nothing.
- `counts` keeps numbers only, under these names: `steps`, `refused_steps`, `page_loads`, `model_calls`, `model_timeouts`, `tokens_in`, `tokens_out`, `cost_usd`, `pages_read`, `items_kept`, `items_dropped`, `writes_blocked`.
- A job never changes the record of an approved site. The proposal is left out, `stored` says `kept_approved`, and the trace is still stored.
- `chosen_by` is a rule name such as `rule:first_job` or a model id: lower-case letters, digits and `_ . : -`, at most 80 characters.
- An `account_reader` job starts only on a site that is approved for a signed-in read and has approved hosts.

A status other than 200 carries `{"error": "..."}`. 400 is a refused call, 404 an unknown dream.

## Approving a site for a signed-in read

The signed-in reader may open only the addresses in `site_registry.read_addresses`. A person sets that list. No endpoint and no job can write it.

```sql
select public.site_approve_read(
  'practicesoftwaretesting',
  'phoenix',
  '["https://practicesoftwaretesting.com/account/invoices",
    "https://practicesoftwaretesting.com/account/invoices/*"]'::jsonb
);
```

It is run with the service role, from the SQL editor or by the planning chat on a founder's word. It stores the list, the approver and the time, and from then on a job cannot change the site's record.

- Every address is https on the host of the site's sign-in address, a path only: no port, query, fragment, encoded character or dot segment.
- An address is exact, or ends in `/*`, which stands for exactly one more path segment.
- The list holds 1 to 20 addresses, each once. The first is exact: the reader starts there.

To withdraw an approval, a person sets `read_addresses` back to `[]` in the SQL editor. The site then leaves `reader_sites`.

## Approving the hosts a signed-in browser may reach

A signed-in browser is created with a Kernel egress allowlist, so it can reach only the hosts in `site_registry.allowed_hosts`. A person sets that list. No endpoint and no job can write it.

```sql
select public.site_approve_hosts(
  'practicesoftwaretesting',
  'phoenix',
  '["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]'::jsonb
);
```

It is run with the service role, from the SQL editor or by the planning chat on a founder's word. It stores the list with `hosts_approved_by` and `hosts_approved_at`. It does not touch the read approval.

- Every entry is a lowercase host name of two or more labels: no scheme, port, path or IP address.
- An entry may start with one `*.`, which stands for subdomains at any depth and not for the name itself. A wildcard needs two labels after it.
- The list holds 1 to 20 hosts, each once, and must cover the host of the site's sign-in address.

Kernel applies its own rules on top when the browser is created, such as refusing a wildcard over a public suffix. To withdraw an approval, a person sets `allowed_hosts` back to `[]` in the SQL editor. The site then leaves `reader_sites` and no reader job starts on it.

## What has been checked

In the database, on 7 December 2026:

- The same batch sent twice inserted its rows once.
- Each of two test users saw only their own events.
- A signed-in user could not insert, and could not call `ingest_events`.
- An anonymous caller could not read `site_registry`.

For `ingest_batch`, also on 7 December 2026, in a transaction that was rolled back:

- A site record was stored as an unapproved proposal.
- Approval fields and the POST allowlist were refused.
- Trace steps and a danger row sent twice were stored once.
- Events sent through it returned the same reply as before.
- Events with no user, logs with no run id and an empty request were refused.
- A request with one bad part wrote nothing.
- An approved site could not be changed.
- Signed-in and anonymous callers could not run it.

Supabase's security advisor shows one notice, about leaked-password protection in Supabase Auth. It does not concern these tables and matters once real users sign up.

Over HTTP, on 7 December 2026, with the token set:

- The same event sent twice returned 200 both times: one insert, then one duplicate.
- A wrong token returned 401.
- One row was in `events` afterwards.

Over HTTP, on 8 and 9 December 2026, from the step 3 and step 3b runs:

- Site records for three practice stores were stored as unapproved proposals.
- Ten runs stored 133 trace steps.
- One danger row was stored. It was a false alarm from the first block check and is marked `false_alarm` in its `detail`.

For `model` on trace steps, on 9 December 2026, in a transaction that was rolled back:

- A step sent with a model stored it. A step sent without one, or with a blank one, stored null.
- A step sent twice for the same run was stored once.
- The 133 steps stored before the column existed were set to `deepseek-v4-1-flash`, the only model used up to then.

Over HTTP, on 9 December 2026:

- The step 3c run stored 23 trace steps, each with its `model`.
- The Amazon export collector stored 167 `searched` events for the founder user. A second send stored none.

For `reason_code` on trace steps, on 9 December 2026, in a transaction that was rolled back:

- A refused step sent with a code stored it. A step sent without one, or with a blank one, stored null.
- A step sent twice for the same run was stored once.
- A code with spaces or other characters, and a code of 41 characters, were refused, and the error named no value.
- The 156 steps stored before the column existed were unchanged, with no code.
- Events sent through the same function returned the same reply as before.

Not yet checked over HTTP: `reason_code` on trace steps. The step C runs are the first to send it.

For `dreams` and `jobs`, on 10 December 2026 (UTC), in a transaction that was rolled back:

- A new dream opened with no jobs, and a job started as attempt 1 in state `running`.
- A second job while one was running, a site outside the dream, a bad end state, and closing the dream while a job ran were each refused.
- Finishing a job stored its two trace steps and its site record under the job's id and the dream's user. A text value and an unknown name in `counts` were dropped.
- Finishing the same job again changed nothing and stored nothing.
- Opening the dream again marked the running job `abandoned`, and a late finish of that job changed nothing. The site then got attempt 2 and no third.
- A `failed` job with no reason code was refused. A `blocked` job stored its danger row, and its site got no further job.
- Another user could not open the dream. A closed dream took no new job, and closing it twice left it as it was.
- On an approved site the stored record was unchanged and the trace was still stored.
- The job ceiling, a new dream without sites, a bad site key and a repeated site were each refused.
- Nothing was left behind: no dream, no job, and the 167 events and 216 trace steps were unchanged.

Not yet checked over HTTP: the `dream` function. The step D runs are the first to call it.

For `read_addresses`, on 10 December 2026 (UTC), in a transaction that was rolled back:

- Eighteen bad lists were refused and changed nothing: plain http, another host, a host that only starts with the site's, the site's name placed before an `@`, a port, a query, a fragment, an encoded character, a dot segment, a trailing slash, a host with no path, a `*` in the middle, a pattern in first place, a repeat, an empty list, 21 addresses, and values that are not a list of text.
- An unknown site, a site with no sign-in address and a blank approver were refused.
- A good list was stored with its approver and time, and the site then appeared in the dream's `reader_sites`.
- An `account_reader` job was refused on a site that is not approved. On the approved site it started, and its reply carried the list.
- The read-back, the jobs in it, a mapper job's start reply and the finish reply held no address.
- A second read of the site in the same dream was refused, because the site was already done for that role.

After the migration was applied: no site is approved, the step D dream's `reader_sites` is empty, and only the service role can run `site_approve_read`, `dream_state` and `job_start`.

Over HTTP, on 10 December 2026, from the step F1 run:

- Phoenix approved the practice store for its invoice list and the single invoice pages under it.
- One dream ran one `account_reader` job on it. The start reply carried the two addresses, and the job stored 20 trace steps under the dream's user and ended `done`.

For purchases read from a signed-in account, on 10 December 2026, in a transaction that was rolled back:

- Two order lines were stored once. The same two sent again, and sent again with another date, stored nothing.
- The rule held for session purchases only: the same `item_ref` as an export purchase at another time, and as two session views at two times, was stored.
- An export event sent twice was stored once, as before.
- A reading job's finish stored its one new event under the job and the dream's user, reported two duplicates, and kept `pages_read`, `items_kept` and `items_dropped`. A text value and an unknown name in `counts` were dropped.
- The read-back held no item name and no address.

After the migration was applied: 167 events as before, none of them from a session.

Over HTTP, on 10 December 2026, from the step F2 runs: one dream's reader job stored 10 purchase events from six order pages, and a second dream read the same 10 and stored none.

For `allowed_hosts`, on 11 December 2026 (UTC), in a transaction that was rolled back:

- Twenty-two bad lists were refused and changed nothing: a value that is not a list, an empty list, an uppercase name, a scheme, a port, a path, an IPv4 address, an IPv6 address, a CIDR, a bare `*`, `*.com`, a `*` in the middle, two wildcards, a one-label name, a trailing dot, a space, an underscore, a number, a repeat, a list without the sign-in host, a wildcard alone (it does not cover the bare host), and look-alike hosts.
- A list of 21 hosts, a blank approver and an unknown site were refused.
- A good list was stored with its approver and time, and the read approval was left as it was.
- Before the approval the site was not in `reader_sites` and an `account_reader` job was refused. After it, the site was listed, the job started, and its reply carried both lists.
- A mapper job's start reply carried neither list.

After the migration was applied: no site has approved hosts, so no reader job starts until a founder approves a list. Only the service role can run `site_approve_hosts`.

Over HTTP, on 11 December 2026 (UTC), from the step G run: Phoenix approved two hosts for the practice store, and one dream's reader job read six order pages inside the restricted browser and stored 13 purchase events. None was a duplicate, because the practice store rebuilds its data every hour and the invoices were new ones.

For `writes_blocked`, on 11 December 2026 (UTC), in a transaction that was rolled back:

- A reading job's finish kept `writes_blocked` as a number next to the older names, and dropped an unknown name.
- A text value under `writes_blocked` was dropped.
- Two trace steps with the tool `page_request`, not allowed, with the reason code `write_blocked`, were stored.
- Only the service role can run `job_finish`, as before, and no event was added or removed.

After the migration was applied: 190 events, 6 jobs, 5 dreams and 359 trace steps, as before.

## Deployment notes

- Both functions are deployed with platform JWT checking off, because each checks `x-ingest-token` itself.
- `INGEST_TOKEN` is set in the function's secrets. If it is ever missing, every call returns 503 and nothing can be written.
- Event content is stored as plain JSON in `payload` for the test ground. Production encrypts it with per-user keys before it reaches this table.
