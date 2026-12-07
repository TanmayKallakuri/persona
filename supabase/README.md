# Backend

Supabase project `persona` (ref `ruvbwscqoueqjmecnrmo`, region us-west-1, free plan).

This folder is maintained from the planning chat. Coding agents working elsewhere in the repo do not edit it.

## What is here

- `migrations/`: the SQL already applied to the project, in order.
- `functions/ingest/`: the Edge Function that is the only way events get written.

## Tables

| Table | Holds | Who can read |
| --- | --- | --- |
| `site_registry` | One record per site: sign-in URL, account map, terms on agents, approval | Any signed-in user |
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

## What has been checked

In the database, on 7 December 2026:

- The same batch sent twice inserted its rows once.
- Each of two test users saw only their own events.
- A signed-in user could not insert, and could not call `ingest_events`.
- An anonymous caller could not read `site_registry`.
- Supabase's security advisor reported no findings.

Not yet checked: a real HTTP call to the endpoint. That needs `INGEST_TOKEN` to be set first.

## Deployment notes

- The function is deployed with platform JWT checking off, because it checks `x-ingest-token` itself.
- Until `INGEST_TOKEN` is set in the function's secrets, every call returns 503 and nothing can be written.
- Event content is stored as plain JSON in `payload` for the test ground. Production encrypts it with per-user keys before it reaches this table.
