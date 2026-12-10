# Backend

Supabase project `persona` (ref `ruvbwscqoueqjmecnrmo`, region us-west-1, free plan).

This folder is maintained from the planning chat. Coding agents working elsewhere in the repo do not edit it.

## What is here

- `migrations/`: the SQL already applied to the project, in order.
- `functions/ingest/`: the Edge Function that is the only way anything gets written.

## Tables

| Table | Holds | Who can read |
| --- | --- | --- |
| `site_registry` | One record per site: summary, sign-in URL, account map, terms on agents, approval | Any signed-in user |
| `events` | What a user did on a site | That user only |
| `traits` | Inferences about a user, with the events behind them | That user only |
| `danger_ledger` | Blocks and challenges the agent hit | That user only |
| `trace_steps` | Every agent step | That user only |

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

## Deployment notes

- The function is deployed with platform JWT checking off, because it checks `x-ingest-token` itself.
- `INGEST_TOKEN` is set in the function's secrets. If it is ever missing, every call returns 503 and nothing can be written.
- Event content is stored as plain JSON in `payload` for the test ground. Production encrypts it with per-user keys before it reaches this table.
