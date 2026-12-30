# Backend

Supabase project `persona` (ref `ruvbwscqoueqjmecnrmo`, region us-west-1, free plan).

This folder is maintained from the planning chat. Coding agents working elsewhere in the repo do not edit it.

## What is here

- `migrations/`: the SQL already applied to the project, in order.
- `functions/ingest/`: the Edge Function that writes events, trace steps, danger rows and site records.
- `functions/dream/`: the Edge Function that runs a dreaming phase: it opens a dream, starts and finishes its jobs, and returns the read-back.
- `functions/persona/`: the Edge Function that makes, stores and reads a user's traits.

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
| `account_connections` | One user's link to one site: its status, the name of the Kernel profile that keeps its signed-in session, and whether a sign-in was asked for and taken | The backend only |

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

A saved item read from a signed-in account's favourites or wish list (`collector` `session`, `type` `saved`) is stored once for its user, site and `item_ref` in the same way, with the day of the read as its time. `persona_words` gives the saved items that have a name, so they are labelled with the searches and purchases, and `persona_events` under a label scope keeps a saved item only when it is labelled (step AP, `20261217035717_step_ap_saved_items.sql`, applied on 16 December).

Recently viewed items (step AW, `20261217084116_step_aw_viewed_items.sql`, applied 17 December 2026): an item read from a signed-in account's recently viewed list (`collector` `session`, `type` `viewed`) is stored once for its user, site and `item_ref`, with the day of the read as its time. The reader takes a page for such a list only when a founder approved its address and a path segment is `recently-viewed`, `recently_viewed`, `recentlyviewed` or `browsing-history`. The migration adds the index and nothing else.

The chat (step AQ, `20261217043043_step_aq_chat.sql`, applied on 16 December) stores no conversation. `chat_notes` holds the notes the model chose from what a person said: `chat_begin` says whether a user may chat (a dream of theirs has started), `chat_notes_put` stores the notes of one message (three at most, 2,000 a user), and `chat_notes_for_dream` gives a user's notes with the sensitive ones first. The function `chat` (`supabase/functions/chat`) needs `CHAT_URL`, the address of the pipeline's chat endpoint on Modal (`https://personatesting01--persona-pickup-chat.us-east.modal.run`, an address and not a secret), beside the `INGEST_TOKEN` it shares with the other functions. Nothing reads the notes into a trait yet.

What the chat knows (step BI, `20261219010537_step_bi_chat_context.sql`, applied to the live project on 18 December): `chat_context(p_user_id)` gives what the `chat` function hands the model with each message. The newest dream as a status, two times and counts (`picked_up`, `sites_read` of `sites`, `calendar_read`, `new_items`, `traits_remade`), what is connected, how much is held by where it came from, and the user's traits, the surest first, 60 at most, each as its kind, name, confidence and value. No event's words, no mail, no note, no token, no address. It runs for the service role only. The function passes it to the pipeline's host as `context` and drops anything the app sends under that name. When it cannot be read, or is longer than 20,000 characters, the chat answers without it and the function logs one line.

What a dream read (step BJ, `20261219014520_step_bj_dream_reads.sql`, applied to the live project on 18 December): `dream_reads` holds one row for each read that follows a dream's sites (`calendar`, `mail`, `bank`, `traits`) with its state (`waiting`, `running`, `done`, `failed`, `skipped`) and two times. `pickup_claim` makes the four rows when it hands a dream out, and closes as `failed` any that still wait or run four hours later. The pickup calls `dream_read_start`, `dream_read_wanted` and `dream_read_end` through the `dream` endpoint (ops `read_start`, `read_wanted`, `read_end`). `dreams.skipped_at` is set by `app_skip_dream`, which now also ends a dream whose sites are done and whose reads still run: its waiting and running reads become `skipped`, a start of one answers no, and `dream_read_wanted` answers no for the one that runs. A dream that stopped on its own still gets its reads. Four helpers serve `app_state` and `chat_context`: `dream_is_working` (open, or reads not ended, not skipped, handed out less than four hours ago), `dream_reads_of`, `dream_ended_at` and `dream_kept` (what was stored for the user from the dream's start to the next dream's start, as numbers). `app_state` now gives a dream's `status` as `open` while it is at work, with `reads` and `kept`; `chat_context` gives the same and `skipped`, in place of `calendar_read`, `new_items` and `traits_remade`. All of it runs for the service role only, and none of it holds a word of anything read.

A skipped dream is stopped (step BK, `20261219015212_step_bk_skipped_is_stopped.sql`, applied to the live project on 18 December): `app_skip_dream` sets the status to `stopped` for every dream it ends, also one whose sites were already done, so the app and the chat no longer call a skipped dream finished.

The chat is told two dreams (step BL, `20261220001209_step_bl_chat_two_dreams.sql`, live since 19 December 2026): `chat_dream_of(p_dream_id)` gives one dream as the chat is told it, and `chat_context` now gives the newest dream as `dream` and the one before it as `dream_before`, so the chat can answer a question about the last dream while a new one runs. A dream's number of sites is `sites_to_read` (was `sites`), its end is `ended_at` (was `finished_at`), and what is held from sites is `items_from_sites` (was `site_items`): the first live answer took the one count for the other.

A mail is read once (step BN, `20261221005909_step_bn_mail_reads.sql`, live since 20 December 2026, with version 13 of the `dream` function): `mail_reads` keeps, for each user, the ids of the mails the extractor has dealt with and the model that read them, an id and nothing else of a mail. The mail read asks for them (`mail_reads_known`, op `mail_known` of the `dream` function), whichever model read them, and opens only the others, then marks the ones it has dealt with (`mail_reads_add`, op `mail_read`). Before the step every dream opened the same 150 mails and made a model call for each: about 250 of a dream's 270 seconds. To have a user's mail read again from the start, as after their mail events are deleted, delete their rows in `mail_reads` too. The reply says `every_model` since the ids are no longer handed out for one model alone. A mail read that cannot have the list, or gets one without `every_model`, opens no mail.

Best Buy, the first real site with a founder's own login (step BO, `20261221040126_step_bo_bestbuy.sql`, live since 20 December 2026): one row in `site_registry` with the sign-in address. It approves nothing by itself. Set the same evening on a founder's word: the read address `https://www.bestbuy.com/purchasehistory/purchases` (`site_approve_read`) and the host `www.bestbuy.com` (`site_approve_hosts`). Still to come: the row in `site_login_owners`, which a founder writes by hand.

Signing in again (step AS, `20261217052634_step_as_sign_in_again.sql`, applied 16 December 2026): `app_connect` on a connection that is `needs_sign_in` puts it back to `new` with a sign-in asked for, so the next pickup hands it to one welcome. Only the user's tap does this. A sign-in that ended with no session, and a site that is stopped, are not asked for again.

Test accounts (step AU, `20261217055344_step_au_test_accounts.sql`, applied 16 December 2026; the app account was added to `test_users` the same day on a founder's word): `test_users` names the accounts a founder marked for testing, and a row is added only on a founder's word. For such an account `app_start_dream` is not held to one start a day, `app_state` says `testing`, and `app_skip_dream` (the eighth `app_` function) ends its open dream: the running job is closed as `abandoned` with `dream_skipped`, the dream as `stopped`. Any other account is refused with `not a test account`.

A dream with no site (step BB, `20261218055727_step_bb_dream_without_a_site.sql`, applied 17 December 2026): `dreams.sites` may be empty, and `app_start_dream` starts a dream for a person with no signed-in site when a Google account is connected or a bank is. Such a dream starts no job and ends at once, and the pickup then reads the mail, the calendar and the bank and makes the traits as after any dream. With neither it is refused as before (`no site is signed in`).

A dream needs Google (step BD, `20261218222431_step_bd_dream_needs_google.sql`, applied 18 December 2026): a founder's word of 18 December 2026. `app_start_dream` starts a dream only for a person whose Google account is connected, and refuses anyone else with `google is not connected`, whatever else is connected. This takes back the part of step BB that let a bank alone start a dream, and a signed-in site alone no longer starts one either. With Google connected, the signed-in sites and the bank are read as before, and a dream may still have no site.

The notes feed the dream (step AV, `20261217084104_step_av_chat_notes_feed_the_dream.sql`, applied 17 December 2026): `chat_notes_to_events` makes one event of each note of a user that is not one yet, on the line `chat` with the type `said` and the collector `chat`, and returns counts only. The trait maker calls it first, through the op `notes` of the `persona` function. `persona_words` then gives what a person said, and the items they looked at (type `viewed`), beside the searches, the purchases and the saved items, so a note is labelled like the rest and its event can stand behind a trait. A `said` event counts only when its note id names a note of the same user in `chat_notes`: one the ingest path stored with no note behind it is in no words and among no persona events. One a model labels sensitive stays out of every trait, as any other item does. `inputs` hands the notes out first, the sensitive ones before the others and then the newest first (a founder's word of 16 December 2026), and every other item after them, oldest first as before. `persona_read` does not show a note's text. A brand label has to be a word of the note, so the persona can show that one word as a brand. The note's text is now stored twice: in `chat_notes` and in the payload of its event.

A bank lands only with the person who connected it (step AX, `20261218223935_step_ax_plaid_finish.sql`, applied 18 December 2026): a bank is no longer attached when Plaid's page is finished. `app_plaid_begin` now takes the app's own return address, the `plaid` function keeps the bank's token in the Vault with the try (`plaid_link_back`, `plaid_link_answer`, `plaid_link_refused`) and sends the browser back to the app with a link code, and `app_plaid_finish` (the ninth `app_` function) attaches the bank only for the user who began, as `app_google_finish` does for Google. A wrong or late code ends the try and its token goes with it. `plaid_link_user`, `plaid_link_held` and `plaid_item_keep` are dropped. `plaid_items` is not touched: a bank that is connected stays connected. The migration deletes the rows of `plaid_links`, so a try under way ends. Apply it, then deploy `plaid`, then ship the app. Not done: `/item/remove` for a bank whose try was never finished. Known and not closed: the key in the `done` address is made before Plaid's page and rides in it. A forwarded start address is closed, since the sender holds only the state. But somebody who runs the start themselves, forwards Plaid's page, and can learn the `done` address from their own copy of that page (NOT CONFIRMED whether Plaid's page reveals it) gets the link code if they reach `done` first after the other person connects. There is one arrival, and one that comes more than a few seconds before the bank is connected ends the try. The window is wider if the other person closes the tab on Plaid's last screen. Google's flow has no such race. This needs a founder's word before any outsider or production key.

The bank's transactions are read rightly, and a bank is let go at Plaid (step AY, `20261218224037_step_ay_plaid_read.sql`, applied 18 December 2026, after step AX). `plaid_transactions` says which Plaid transactions name an event, and the `plaid` function keeps a read through `plaid_events_keep` and no longer through `ingest_events`. A bank connected again is a new Item with new transaction ids: its transaction names the event already kept from another connection of the same bank (same bank name, moment, amount, currency and merchant), and two transactions of one connection are always two events. A transaction is looked up for the connection that sent it, so what one bank says never changes or removes another bank's event. A changed transaction changes its event in place, and a removed one takes its event with it once no connection names it. A trait names 200 events at most and counts them all, so when a real bank's event goes, or its merchant changes (then its labels go too), the user's traits of every maker that can count a bank purchase are deleted: `sql:buying_v1` and `model:...`. `sql:behaviour_v1` and `sql:calendar_v1` count no purchase and stay. The next traits run makes them again. A bank whose row is deleted, and a try that ends with a bank nobody attached, no longer lose their token at once (a try for a bank the user has connected already is the same Item, so its token is thrown away and nothing is queued): the Vault secret's id is queued in `plaid_item_removals` (no token, no user id), the function's `forget` op tells Plaid `/item/remove` for each (`plaid_removals_held`, 50 a call, only the tokens of the function's own Plaid environment, and it first clears tries older than two hours) and then `plaid_removal_done` deletes the token and the row. `python scripts/forget_plaid_items.py` asks for it and prints counts. Nothing runs it on a schedule. The `webhook` door now checks Plaid's signature (the `Plaid-Verification` header, ES256, the key asked of Plaid by its id once and held while the instance lives, the body's SHA-256, five minutes) and answers 401 to a call that fails. Nothing is done on the word of one that passes. Apply the migration, then deploy `plaid` at once: the old function still writes through `ingest_events`, and what it writes is taken up later by its transaction id. Purchases stored twice before this step are not cleaned up.

Known and not closed in step AY. (1) Two connections with the same bank name that are really two logins of one person merge two real purchases that share day, amount and merchant into one event: `occurred_at` is midnight when the bank gives no time, so the moment is usually the day. Telling them apart needs something of the account, which rule 19 forbids. It needs a founder's word before real banks. (2) An event stays while any connection names it, and a `plaid_items` row is never deleted, so after a bank is connected again and its old Item is dead, a purchase the bank removes is never deleted. (3) The one statement that names old events does so only for a user with one bank. A user with two banks today gets nothing named, so a bank connected again later stores their old purchases once more. A bank with no name never merges. (4) The removal queue hands out the oldest 50: fifty Items that Plaid keeps refusing would block the ones behind them. (5) After "delete everything" the bank's token stays in the Vault, usable, until someone runs `scripts/forget_plaid_items.py`. Nothing schedules it, as nothing schedules `scripts/forget_kept_sessions.py`. It needs a founder's word: on the pickup's schedule, or by hand.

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
      "model": "claude-opus-5-6",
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
| `start_job` | `dream_id`, `role`, `site`, `chosen_by`, `fallback` | Starts the next job and returns its `job_id`. For an `account_reader` job it also returns that site's `read_addresses` and `allowed_hosts`, and the `connection_id` and `profile_name` of the user's connection |
| `finish_job` | `job_id`, `state`, `reason_code`, `counts`, and optionally `trace_steps`, `danger`, `site_record`, `events` | Stores what the job produced and its end state, in one transaction |
| `finish` | `dream_id`, `status` (`finished` or `stopped`) | Closes the dream |
| `state` | `dream_id` | Returns the read-back and changes nothing |
| `clear_stop` | `user_id`, `site`, `cleared_by` | Clears the stop on a site for a user. Sent by a person only |
| `connection_open` | `user_id`, `site` | Makes the user's connection to the site, or returns the one there is. Refused for a site that is not approved or is stopped |
| `connection_signin_started` | `connection_id`, and `claim` from a pickup's welcome | Marks that a welcome is about to type the login. Refused while the site is stopped or another welcome is at work on the connection, and for a claim that is no longer current or already had its pass. Sent by the welcome only, once |
| `connection_signin` | `connection_id`, `run_id`, `outcome`, and optionally `trace_steps` | Records what a welcome sign-in ended with. Sent by the welcome only |
| `connection_account_name` | `connection_id`, `name` | Stores the name the site shows for the signed-in account, for the app's greeting. Refused for a connection that is not signed in and for a text that is not a name. Sent by the welcome only, once, after the kept session is recorded |
| `kept_sessions_pending` | `after` | The Kernel profiles queued for deletion, 100 at a time |
| `kept_session_done` | `id` | Marks one queued profile as deleted at Kernel |
| `claim` | `signin_sites`: the sites the caller holds a usable login for | Hands out one piece of work the app asked for and marks it as taken: `{"work": {"kind": "welcome", "user_id", "site", "claim"}}`, `{"work": {"kind": "dream", "dream_id", "user_id"}}`, `{"work": {"kind": "sort", "user_id"}}` for a password file whose sites the model has not all looked at (step CK), or `{"work": null}` when nothing waits. A welcome is handed out only for a site in the list. Sent by a pickup only |

Every reply is the read-back, except the replies to `clear_stop` and the two connection ops: `{"dream_id", "status", "sites", "reader_sites", "waiting_sites", "stopped_sites", "max_jobs", "jobs": [...]}`. `reader_sites` lists the dream's sites that hold both approvals a signed-in read needs, the addresses to read and the hosts the browser may reach, and that the dream's user has a signed-in connection to. `waiting_sites` lists the sites that hold both approvals and have no such connection. Each job holds `job_id`, `seq`, `role`, `site`, `attempt`, `state`, `reason_code`, `chosen_by`, `fallback` and `counts`. It holds site keys, counts, states and codes only: no address, no page text, no payload. `open` adds `abandoned_now`, `start_job` adds `job_id` (and `read_addresses` and `allowed_hosts` for an `account_reader` job, which is the one place an address or a host is returned), and `finish_job` adds `job_id` and `stored` (what ingest would have replied), or `repeat: true`.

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
- An `account_reader` job starts only on a site that is approved for a signed-in read and has approved hosts, and only when the dream's user has a signed-in connection to it. The job row keeps the connection's id.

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

## The persona: traits with the events behind them

Nobody is shown the persona. It is what an agent runs on. A trait is stored only with the ids of the events behind it.

A site can be marked `practice` in `site_registry`. The three practice stores are. Their events are stored and traced like any others, and they are left out of every trait and of everything `persona` returns.

A trait has a `kind` (`behaviour`, `interest` or `brand`) and a `maker`: `sql:<name>` when it was counted in the database, `model:<model id>` when a model labelled the events and code grouped them.

Send a POST to the function URL, with `persona` in place of `ingest`, the same `x-ingest-token` header and a JSON object. `user_id` is always required.

| `op` | Also takes | Does |
|---|---|---|
| `compute` | `tz`, an IANA zone name, `UTC` when left out | Counts the behaviour traits from the user's searches, inside the database, and replaces the earlier ones. Returns `{"maker", "searches", "traits"}`. Fewer than 20 searches make no trait. |
| `inputs` | `tz` | Returns `{"searches": [{"id", "keywords", "month", "slot"}]}`: the latest 400 searches that have words, oldest first. This is the least a model needs to label them. |
| `store` | `maker`, `traits` | Replaces every model-made trait of the user with the list sent. Returns `{"maker", "stored"}`. |
| `read` | | Returns `{"user_id", "read_at", "sources", "traits"}`, each trait with its count of evidence and the latest 12 events behind it. |

The six counted traits are `search_to_purchase`, `price_when_buying`, `search_rhythm`, `rewords_searches`, `search_cadence` and `activity_by_time`. Step K adds a seventh, `shopping_sittings`. Times are taken in the user's zone. `slot` and `activity_by_time` name five parts of the week by the clock: `weekday_early` (6 to 9), `weekday_daytime` (9 to 17), `weekday_evening` (17 to 23), `weekend_day` (6 to 23 on Saturday and Sunday) and `night` (23 to 6, any day). They are not called working and not working, because when a user works is not known.

`store` refuses the whole call unless: `maker` is `model:` and a model id; there are at most 100 traits; each has `kind` `interest` or `brand`, a `name` that is the kind, a colon and 1 to 59 characters of lowercase letters, digits, spaces and `& + . / ' -`, starting with a letter or digit; a `value` that is an object of at most 4,000 characters; a `confidence` from 0 to 1; and 1 to 200 `evidence` ids that are all events of that user outside practice sites. No name may be given twice. The time span of a trait is taken from its evidence, not from the caller.

The same token that writes events can now read a user's searches and traits. It should become two tokens before anyone but a founder holds one.

## Labels and publishing (step J)

The persona endpoint's ops are now `inputs`, `labels`, `publish` and `read`. `compute` and `store` are gone from the endpoint; traits change only through `publish`.

- `event_labels` keeps what a model said about one search, per maker and label version: `labelled` with a subject and maybe a brand, `sensitive`, or `unknown`. For a sensitive or unknown search only the state is stored.
- A search is left out of every trait when its label is `sensitive` or `unknown`, or when it has words and no label. Searches with no words still count toward the counted traits. A search, a purchase, a saved item or an item looked at that any model ever marked `sensitive` is left out for every model (`event_marked_sensitive`), whatever a later model calls it. The labels themselves stay as they are. A note is not left out for that.
- `inputs` gives the searches 200 a page, oldest first, each with its stored label for the maker and version asked for. An item any model marked sensitive is handed out as `sensitive` for every maker and version, except a note.
- `labels` stores at most 200 labels a call and replaces an earlier label for the same search. A label that says `sensitive` is not replaced by one that says anything else, except a note's.
- `publish` is one transaction: it refuses unless labels of state `labelled` or `sensitive` cover at least 80% of the searches that have words (an item any model marked sensitive counts as covered); it counts the behaviour traits over the searches that are not left out; it checks that every event behind a subject or a brand carries that subject or brand as its label; and it replaces the counted and labelled traits together. If anything is refused, nothing changes.
- `read` shows only what was published this way, with `left_out` counts. Traits stored before step J are not shown until a publish replaces them.

Inside `persona_publish` and `persona_read_scoped` the setting `persona.label_scope` narrows `persona_events` for the length of the transaction. It is empty everywhere else.

Checked on 12 December 2026 (UTC) in a transaction that was rolled back, on the founder's real searches with made-up labels, by count and shape only: 165 searches with words read on one page; a publish at 60% coverage refused with the stored traits untouched; 26 of 26 bad calls refused (labels of the wrong shape, an id given twice, a stranger's id, a practice-store event, 201 labels, a wrong maker or version, evidence that the labels do not support, a sensitive search as evidence, an unknown time zone, another label version); a publish with two traits gave 6 counted and 2 labelled traits from 159 searches with 5 sensitive and 3 unknown left out; no left-out search was among any trait's evidence or in what `read` returned; an empty publish cleared the labelled traits; a stranger was shown nothing; only the service role can use the new tables and functions; 200 events before and after. After the migration was applied, the six function bodies in the database match this folder's file byte for byte. The `persona` function is deployed as version 2 and has not been called over HTTP yet.

## The persona from purchases (step O)

Migration `20261213081536_persona_from_purchases`, applied on 13 December 2026.

Checked in the project right after: each of the nine functions is the file's own text (compared by fingerprint), each runs with the caller's rights, and only the service role may call them.

Checked the same day in a transaction that was rolled back, with a made-up account that had six made-up purchases in four orders on a site that is no practice store, one purchase with no page address, one with no name, one search, and one purchase on a practice store: eight items could be labelled (seven purchases and the search); a purchase the reader read had no slot and kept its own month, and only the search had a sitting; eight labels were stored, one of them sensitive; the publish counted 6 purchases in 4 orders and made the three buying traits, with the sensitive purchase left out; the order size was taken from the 3 orders that were whole and said 1 order had an item left out; the days were UTC days; the founder's rows were as before (226 events, 37 traits, 165 labels).

Persona asks no user for an export, so a user's persona has to come from what the reader stores, and that is purchases. Before this step only a search could be labelled and every trait was counted from searches.

- `persona_purchases` gives a user's purchases that have an item name, outside practice sites. A bank purchase has no item name and is named by its merchant (step AO, `20261216223551_step_ao_bank_names.sql`, applied on 16 December); one stored with a day only is not counted as a time of day. `persona_words` gives those and the searches that have words: what a model may label.
- With the label scope set, `persona_events` keeps a purchase only when it carries a label of state `labelled`. A purchase with no name cannot be labelled, so it is left out, and it is in none of the three left-out numbers: those count searches with words and purchases with a name. A search is treated as before: one with no words is kept.
- `inputs` returns `{"items": [...]}` in place of `{"searches": [...]}`. Each item has `id`, `kind` (`searched` or `purchased`), `words`, `month`, `slot`, `sitting` and `label`. A purchase the session reader stored has no slot, and its month is the month of the date the page showed, in no time zone. Only a search has a sitting.
- `labels` takes a label for a purchase.
- `publish` checks the 80% over searches and purchases together, and counts the buying traits with the behaviour traits. Its reply adds `purchases`, the purchases in the persona, and `orders`, the orders the buying traits were counted from. `counted` is the sum of both kinds of counted traits.
- `traits_compute_buying` makes up to three traits with the maker `sql:buying_v1`, from three orders on: `buying_cadence`, `order_size` and `buying_days`. An order is a site and the address of the page its items were read on (`raw_ref`); a purchase stored with no such address is in none of them. `order_size` is taken from the orders with no stored item left out, needs three of those, and has their items as its evidence. A date the reader read is not moved into the user's time zone; a purchase stored with its time is.
- `persona_read` shows UTC days whatever the time zone of the session that asks. A date the reader read is stored at midnight UTC, and a session west of UTC showed it as the day before.
- The label rule changed with the prompt, so the label version is 3. The first run after this labels every stored search again.

`supabase/tests/test_persona_from_purchases.py` tests it against a throwaway Postgres, like `test_app_door.py`.

Not checked against the project: nothing here has run on Supabase. On 13 December 2026 (UTC) the project held 167 searches, all with words, and 59 purchases, all from the practice store, so applying this changes no stored trait until a real account is read.

## Sittings (step K)

A sitting is a run of a user's searches on one site in which no search comes more than 30 minutes after the one before. `persona_sittings(user)` numbers them over every real search, so a search that is left out of the persona still holds its neighbours together. The number is the same for the searches of one sitting and carries no order.

- `inputs` gives each search its `sitting`. The code that groups labels adds `sittings` to a subject's or a brand's value: in how many sittings it came up. A group with a search that has no number gets no count. No sitting number is sent to a model.
- `publish` counts a seventh behaviour trait, `shopping_sittings`: `sittings`, `searches`, `searches_per_sitting`, `single_search_sittings`, `single_search_share`, `longest_sitting_searches`, `median_minutes` (the middle length of a sitting with more than one search) and `gap_minutes` (30). It is counted over the searches that are in the persona.
- `price_when_buying` now carries `basis`: `highest purchase price after each search`. Its numbers were always that. The name did not say so.
- No score and no threshold changes. Whether a subject seen in one sitting should count for less is the founders' call.

Checked on 12 December 2026 in a transaction that was rolled back, on the founder's real searches, by count and shape only. 167 searches fall into 68 sittings. Neighbours in time share a sitting exactly when they are 30 minutes or less apart, and no practice event has one. All 165 searches on the `inputs` page carry a number. Under the published labels the database counted 7 traits from 162 searches: 67 sittings, 2.42 searches in each, 34 of them a single search, 13 in the longest, 3.3 minutes the middle length. No counted trait had a sensitive search behind it. The three function bodies in that transaction matched this folder's file byte for byte.

Applied on 12 December 2026 as migration `20261212104256`. It went in as a patch of the live function texts, so that little was retyped, and the migration itself refuses to finish unless the three bodies it leaves match this folder's file. After it: the three bodies match the file byte for byte, only the service role can run `persona_sittings`, all 165 searches on the `inputs` page carry a sitting, and no stored trait or event changed.

## Stops that outlive a dream (step J)

- `site_stops` keeps one open stop per user and site. A trigger on `jobs` opens it when an `account_reader` job ends `blocked` with any code, or `failed` with `signin_rejected`, `page_block_lost` or `page_block_not_set`.
- A new `account_reader` job for a stopped site is refused in any dream: `this site is stopped`. Mapper jobs are not affected.
- A job that ends `page_block_lost` or `page_block_not_set` and has stored events is refused, and the events go with it.
- Every dream state now carries `stopped_sites`. The old function lives on as `dream_state_base`.
- Only a person clears a stop: the `dream` endpoint's op `clear_stop` with `user_id`, `site` and `cleared_by`.

Checked on 12 December 2026 (UTC) in a transaction that was rolled back, with made-up dreams for the founder's user on the practice store: a rejected sign-in opened a stop; a second attempt in that dream and a first attempt in a new dream were both refused; the new dream's state listed the stop; a blocked mapper job opened none; clearing needed a name, cleared one and then none; a plain failure opened none; a lost page block with an event was refused with the event gone and the job still running, and the same without events was accepted and opened a stop; a blocked job kept its event and opened a stop. After the migration was applied, the three function bodies match this folder's file byte for byte, and there are 0 stops, 200 events, 8 jobs and 7 dreams as before. The `dream` function is redeployed with `clear_stop` and has not been called over HTTP since.

## Connections and kept sessions (step L)

- `account_connections` holds one connection per user and site. Its `profile_name` is fixed when the row is made: `persona-` and the connection's id as 32 hex digits. That is the name of the Kernel profile that keeps the user's signed-in session for the site. Its `status` is `new`, `signed_in` or `needs_sign_in`.
- `connection_open` makes the connection or returns the one there is, with the site's approved hosts. It is refused for a site that lacks either approval, and for a site that is stopped for the user.
- `connection_signin` records the outcome of a welcome sign-in and stores its trace rows under the given `run_id`. `signed_in` sets the status and `signed_in_at`. `http_403`, `http_429`, `captcha` and `unexpected_mfa` also store a danger row, and those four and `signin_rejected` open a stop. Any other outcome is recorded and changes nothing else.
- `job_start` starts an `account_reader` job only when the dream's user has a connection to the site in status `signed_in`, sets the job's `connection_id` and returns the profile name.
- The trigger on `jobs` sets the connection to `needs_sign_in` when its job ends `failed` with `session_not_signed_in` or `no_kept_session`, and stamps `checked_at` when its job ends `done`. Neither code opens a stop: the site waits for the user, not for a founder.
- Nothing in the database signs anyone in, and nothing sets a connection back to `signed_in` except a recorded welcome.
- Migration `20261212230607_stale_job_keeps_a_fresh_sign_in` (from Claude Code's review): the trigger sets `needs_sign_in` only when the job started at or after the connection's last sign-in. A job that was already running when the user signed in again no longer undoes that sign-in. Checked on 12 December 2026 in a rolled-back transaction: a job started after the sign-in set `needs_sign_in`; a job started a minute before it left `signed_in`; the same instant and a connection with no sign-in time both set `needs_sign_in`. The function body in the database matches the file.

Not built: a consent version, an expiry and a way to revoke a connection. They belong with the work that comes before any outsider's data.

Checked on 12 December 2026 (UTC) in a transaction that was rolled back, with made-up dreams for the founder's user on the practice store: with no connection the site was listed as waiting and a reader job was refused; `connection_open` made one connection and returned the same one again; a failed welcome left it `new` and stored its trace row; `signed_in` moved the site from waiting to reader sites; the job carried the connection's id and the reply named its profile; a job that ended `session_not_signed_in` set `needs_sign_in`, moved the site back to waiting, opened no stop and left no second job to start; a job that ended `done` kept `signed_in`; `no_kept_session` set `needs_sign_in`; `signin_rejected` opened a stop and a new `connection_open` was refused; `captcha` stored one danger row and opened a stop; an unapproved site and an outcome that is no reason code were both refused. After the migration was applied, the five function bodies match this folder's file byte for byte, the two new functions run for the service role only, the table has row level security on with no policy, and there are 0 connections, 213 events, 9 jobs, 8 dreams and 0 stops as before.
## The app's door (step N)

Migration `20261213081153_app_door`, applied on 13 December 2026.

Checked in the project right after: each of the seven functions is the file's own text (compared by fingerprint), no policy is left in `public`, the signed-in and anonymous roles hold no privilege on any table, the trigger and both foreign keys are there, and the service role holds a read of the queue and an update of `done_at` only.

Checked the same day in a transaction that was rolled back, with a made-up account: `app_state` listed the one approved site as not connected with no dream; `app_connect` made the connection and returned only the site and its status; a site that is not approved was refused; a dream with no site signed in was refused; a table read and a read of the queue as the signed-in user were refused; `app_state` with no sign-in was refused; `app_delete_everything` removed the account and its connection, queued the one profile name and left the founder's rows as they were (226 events, 37 traits, 1 connection, 10 dreams, 1 stop); a call from the deleted account's token was refused; the service role read the one queued entry, could not mark it done in its first hour and could not change its time. Not checked in the project: two calls at once, which only the tests against a throwaway Postgres cover.

- The seven read policies for the signed-in role are dropped, and that role's table privileges with them. After it, every table is the backend's only.
- Four functions run for the signed-in role and no other: `app_state`, `app_connect`, `app_start_dream`, `app_delete_everything`. Each is `security definer`, reads the user from `auth.uid()` and raises `sign in first` without one.
- `app_start_dream` returns the state when a dream is already open, refuses a second start within 24 hours (not for a test account), and refuses when Google is not connected (step BD). It opens the dream over the user's signed-in sites that are still approved and not stopped, with twice as many jobs as sites.
- `site_stops` and `persona_published` get a cascading foreign key to `auth.users`, as the other tables that hold a `user_id` have. `event_labels` goes with its events.
- `app_delete_everything` deletes the account in `auth.users`, and every row of the user goes with it, one written while the delete runs too. It deletes the user's dreams and connections first, so that it waits for a job that is finishing or a welcome that is being recorded before it locks the account.
- A trigger on `account_connections` queues the row's Kernel profile name in `kept_session_deletions` whenever a row is deleted. The table holds profile names and times, and no user id. Nothing else adds to it: the service role may read it and set `done_at`, and may change no name and no time.
- `kept_sessions_pending(after)` and `kept_session_done(id)` are for the runner, through the `dream` endpoint's ops of the same names. They run for the service role only. The read gives 100 entries at a time, oldest first, above the id it is given. An entry cannot be marked done in its first hour.
- `supabase/tests/test_app_door.py` tests all of it against a throwaway Postgres built from `supabase/tests/bootstrap.sql` and the migration files. It is run by hand and is not one of the three suites.

## What the app's greeting needs (step X)

Migration `20261215094232_welcome`, applied on 15 December 2026. Checked after: the two function bodies in the project have the same md5 as the ones in the file; the column and its length check are there; `anon` runs neither function, `authenticated` runs `app_state` and not `connection_account_name`, and the service role runs both. No name was stored when this was written: the one connection signed in from the app had its welcome before this step.

- `account_connections` gets `account_name`: the name the site shows for the signed-in account, at most 60 characters. It goes when the connection goes, and with everything else when the user deletes everything.
- `connection_account_name(connection_id, name)` stores it, for the service role only, through the `dream` endpoint's op of the same name. Runs of blanks become one. It refuses a text that is empty, longer than 60, or holds a digit, an at sign or a control character (`not a name`), and a connection that is missing or not signed in. The welcome holds the name to letters and a few marks before it sends it.
- `app_state` gives `name`: the account name of the caller's newest connection that is signed in and has one, or null. It is the first thing a signed-in user is shown that was read from a site, and it is their own. In `dream` it gives `items_kept`: the sum of what the dream's reading jobs that ended `done` counted as kept. A count that is not a number is passed over.
- `supabase/tests/test_app_door.py` tests it.

## Work that waits for a pickup (step V)

Migration `20261215081824_pickup`, applied on 15 December 2026. Checked after: the six function bodies in the project have the same md5 as the ones in the file; the six columns and the two indexes are there; `anon` can run none of the six functions, `authenticated` can run the three `app_` ones and no other, and the service role can run `pickup_claim` and `connection_signin_started`. Before it, the project held one connection that was new with no outcome: the app shows it as not connected until Connect is tapped. No pickup had taken work when this was written.

- `account_connections` gets `signin_asked_at`, `signin_claimed_at`, `signin_claim` and `signin_started_at`, and `dreams` gets `runner_asked_at` and `runner_claimed_at`.
- `app_connect` refuses a site that is not a practice site: the sign-in a pickup makes uses a login that is one for the site, not the user's own. Otherwise it asks for the sign-in: it sets `signin_asked_at` on a connection that is new and has no sign-in asked for, started or ended. One exception: a sign-in closed as `process_ended` with no start ever marked is asked for again, with the claim and the outcome cleared. `app_start_dream` sets `runner_asked_at` on the dream it opens. A connection or a dream made through the `dream` endpoint has neither mark.
- `connection_signin_started(connection_id, claim)` is what a welcome sends before it types, through the op of the same name. It sets `signin_started_at` and clears the outcome of the pass before. It is refused while the site is stopped for the user, and while a start less than 15 minutes old has no outcome: one welcome at a time for a connection. With a `claim` (a pickup's welcome) it is also refused unless the connection is new, the claim is the current `signin_claim`, and no welcome has started or ended on it: code makes one pass and never a second. With no claim (a founder's welcome) a start after an ended pass is allowed. The reply gives back the claim that was checked (`claim`, null when none was named), and the welcome requires its own. Service role only.
- `pickup_claim(signin_sites)` runs for the service role only, through the op `claim`. One call hands out one piece: the oldest sign-in that was asked for, or else the oldest open dream that was asked for. A sign-in is handed out only when its site is in `signin_sites` (with no list, none is), is a practice site, is still approved and is not stopped for the user, and when no welcome has started on it. The piece is marked as taken in the same transaction, and a row another claim holds is skipped, so two pickups never get the same piece. A sign-in is handed out with a new `signin_claim`, which the welcome gives back when it marks its start. What is taken is never handed out again.
- Before it hands anything out, each call closes what was lost: a new connection whose sign-in was taken or started more than 15 minutes ago with no outcome gets the outcome `process_ended`, and a dream that was taken, is still open and has had no job start or end for an hour is set to `stopped` with its running job `abandoned` (`process_ended`). A dream nobody took is never stopped by it. A `connection_signin` that arrives after `process_ended` replaces it, and still opens its stop.
- `app_site_status` is the one place that says what the app is told about a connection, and `app_state` and `app_connect` both use it. Two statuses are new. `signin_failed`: a sign-in started and kept no session, recorded or not. `signin_retry`: the sign-in was closed as `process_ended` with no start marked, and can be asked for again. A new connection that no sign-in was asked for and no welcome started is `not_connected`, so the app offers Connect. `new` now means that a sign-in was asked for or started and has not ended.
- `supabase/tests/test_pickup.py` tests it against the throwaway Postgres, with the other two files in that folder.

## Whose login is saved for a real site (step Y)

Migration `20261216000610_own_login`, applied on 15 December 2026 (Pacific). Checked after: the twelve function bodies, the four triggers, the table and every grant in the project are the same as in a database built from the file (one md5 over 57 lines). The cut at apply changed no row: the two sites that are not practice sites had no connection.

- A welcome signs in with the login saved for the site. For a practice site that is a test account. For a real site it is one person's own account, and a welcome for anybody else would keep that person's session in another user's connection.
- `site_login_owners (site, user_id, added_by, added_at)` says whose login is saved for a real site: one user for a site. A founder writes the row by hand, in SQL, after that person saved their own login. The service role reads it and nobody but the database owner writes it. It goes with the user's account and with the site's registry row. A row for a practice site changes nothing.
- What the database knows is the row, not which login a machine holds. The row has to name the person whose login was saved, on every machine that holds one for the site.
- `site_login_is_for(site, user_id)` is the one question: true for a practice site, and for a real site only for the user the row names. Service role only.
- `connection_signin_started` asks it before it gives the start mark, for a pickup's welcome and for one run by hand. A welcome types nothing without the mark, so the saved login is typed only for the user the row names, and a row that was taken away stops a sign-in that was already asked for or handed out. The refusal says `the login saved for this site is not this user's`.
- `connection_open` asks it too, with the same words. A welcome calls it first, before it reads the login, and again just before it saves the session. So a welcome for the wrong user stops with nothing read, and one whose row was taken away while it ran ends as `session_not_kept`.
- `app_connect`, `pickup_claim` and `app_state` ask the same question in place of "is a practice site". A real site is listed in the app only for the user the row names. `app_connect` refuses everybody else with the words it uses for a site that does not exist.
- Reading. When a row of `site_login_owners` is written, changed or removed, every signed-in connection to that site of a user the row does not name is set to `needs_sign_in` (`site_login_cut`). A dream reads only with a connection that is `signed_in`, so it no longer reads with that one. The kept session itself stays at Kernel until a founder deletes the connection row and runs `scripts/forget_kept_sessions.py`.
- `job_start` asks the question as well, at the point where a reader is given the profile to load. A status set to `signed_in` by hand does not get a kept session loaded for a user the row does not name (`the login saved for this site is not this user's`).
- A connection keeps its `id`, `user_id`, `site` and `profile_name` for good: an update that changes one is refused for every role, the owner included (`a connection keeps its user, its site and its profile`). When the migration is applied, connections that were already signed in get the same cut once. A row moved to another user would take the kept session with it. Nothing in the pipeline changes them.
- Practice sites and site keys. `site_registry.practice` is set, and a site's key is changed, by the database owner only: the trigger refuses every role that neither owns the table nor is a superuser (`only the database owner marks a practice site or renames a site`). Without the second part the service role could rename a spare practice row to a real site's key. The pipeline still writes the rest of a site's row. When a site stops being a practice site, its signed-in connections are cut in the same way.
- `connection_signin` asks the question last. A sign-in the site confirmed for a user the row no longer names is recorded with the outcome `login_not_this_users`, and the connection does not become `signed_in`. Every other outcome is recorded as it came, and a rejection or a block still stops the site. The reply carries the outcome as it was recorded, and the welcome goes by the reply: it prints that outcome, stores no account name and ends with 1. The session it had already kept stays in the connection's profile at Kernel. Nothing loads it, because `job_start` asks the question.
- A reading job that is already running when a cut lands reads to its end (20 minutes at most). The cut holds from the next job on.
- What this does not cover. The service role reads every table, so whoever holds the service key reads every user's stored rows. These checks are about the kept session and the saved login: nothing the pipeline can write gets one person's signed-in account opened for another user. A profile name that was ever queued for deletion is never given to a new connection (`this profile belonged to a connection that is gone`), so a kept session that is still at Kernel after an account was deleted cannot be put under another user.
- The seven functions that were there before (`app_connect`, `app_state`, `connection_open`, `connection_signin`, `connection_signin_started`, `pickup_claim`, `job_start`) differ from the live ones only in these lines. A site still has to be approved, with read addresses and hosts, before a connection is opened.
- `supabase/tests/test_pickup.py` tests it (21 tests, one of them with a table owner that is not a superuser, as on Supabase), and `test_app_door.py` counts the table among those that hold a user's rows and go with the account.

## Connecting Google (step Z)

Migration `20261216000857_step_z_google`, applied on 15 December 2026 (Pacific), and the Edge Function `google`, deployed the same day as version 1 with JWT checking off. Checked after: the thirteen function bodies, both triggers, both tables, their constraints and every grant are the same as in a database built from the file (one md5 over 123 lines), and the project's own `google_is_app_address` and `google_challenge` answer as the tests expect. Over HTTP, with no sign-in waiting: `start` and `callback` answer 400 with the plain sentence, another address 404, and the pipeline's door 401 without the token. A whole sign-in has not been run yet.

A user connects their Google account once, on Google's own page in the system browser. Persona never sees the Google password. The backend keeps a refresh token and the pipeline reads with short-lived access tokens: no browser, no sign-in by code.

- `app_google_begin(return_to)`: for the signed-in user. Makes a sign-in in `google_signins` (one for a user: a new one replaces the one before, with its token) and returns its `state`, 64 random hex characters. `return_to` has to be the app's own address, letter for letter (`google_is_app_address`): `persona://google` for the built app, or `exp://127.0.0.1:<port>/--/google` (also `localhost`) for Expo Go on the machine it runs on, which is the simulator. Never a web page, and never a host the one who began could choose, an address on the network included: Expo Go would load that host's app on another person's phone and hand it the link code. So in the simulator the app has to be opened from `exp://127.0.0.1:8081`, and Expo Go on a real phone cannot connect Google: that needs a build of the app, which has `persona://google`. The `exp://` address is for development and comes out before the app ships. A sign-in also gets a proof key (PKCE): a random `verifier` that never leaves the backend.
- `GET /functions/v1/google/start?state=`: the app opens this in the system browser. The function checks the state (`google_signin_peek`: waiting, not answered, not older than 10 minutes) and sends the browser to Google with the scopes below, `access_type=offline`, `prompt=consent select_account` and the S256 challenge of the sign-in's proof key. A state that is not waiting gets a plain sentence, not a redirect.
- `GET /functions/v1/google/callback`: Google sends the browser back. The function asks `google_signin_peek` again (a sign-in that is no longer waiting gets a plain sentence, and nothing is traded or ended), trades the code for tokens, server to server, with the proof key's verifier, and hands the refresh token to `google_signin_answer`, which puts it in the Vault, keeps Google's account id, address and name and the granted scopes with the sign-in, and makes a link code. The browser is sent to `return_to?google=ok&code=<link code>`. A user who said no goes back with `google=cancelled`, a trade that failed with `google=failed`, and in both the sign-in is deleted (`google_signin_refused`). A token that cannot be kept is revoked at Google, best effort.
- `app_google_finish(code)`: for the signed-in user. The code is looked up in the caller's own sign-in, by its hash, within 10 minutes of the answer. Right: the account moves to `google_connections` and the reply is `{connected: true}`. Wrong or late: the sign-in is deleted with its token and the reply is `{connected: false}`. One try.
- Why the link code: without it, somebody could begin a sign-in as themselves, send the start address to another person and have that person's Google account connected to their own user. With it, the code lands in the other person's app, which is not signed in as the one who began. Why the proof key: Google trades a code only for the verifier whose challenge the code was asked with, so a code taken from one sign-in cannot be handed to the callback of another.
- `google_connections (user_id, status, google_sub, email, name, scopes, token_secret, connected_at, checked_at)`: one for a user. `token_secret` is the id of the refresh token in the Vault (`supabase_vault`): the token is in no table of ours. A secret is deleted when the sign-in or the connection that names it goes, and both go with the account.
- `POST /functions/v1/google` with `x-ingest-token`, `{"op": "access_token", "user_id": ...}`: the pipeline's door. `google_refresh_token` gives the function the token of a connected account, the function gets an access token from Google and returns `{access_token, expires_in, scopes}`. 409 `not_connected`: no connected account. 409 `needs_sign_in`: Google answered `invalid_grant`, and the account is marked (`google_token_checked`), after which no token is handed out until the user connects again. 502: Google did not answer, which says nothing about the token.
- Scopes, all read only: `openid`, `email`, `profile`, `calendar.events.readonly`, `gmail.readonly`. The user may grant only some: what was granted is in `scopes`.
- `app_state` gains `google: {status, email}` (`not_connected`, `connected`, `needs_sign_in`) and uses Google's name for `name` when no signed-in site gave one.
- Who may do what: a user and a visitor hold no right on the two tables or the Vault. The app's two functions go by `auth.uid()`. The five `google_` functions and the two helpers run for the service role only. The service role cannot insert a connection or a sign-in by hand, and of a connection it can change only `status` and `checked_at`. It can read the Vault itself: holding the service key means that.
- The function needs three secrets: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` (both set on 15 December 2026, by a founder) and `INGEST_TOKEN`. Platform JWT checking has to be off, as for the other functions: a browser carries no key.
- Known about revoking: when a token cannot be kept, the function revokes it at Google, and Google's revoke may end the whole grant for the account and not the one token. So a connect-again that fails at its last step can also end the connection that was working. The app then says to connect again.
- Not done: revoking a token at Google when the database throws it away (a deleted connection or account, a wrong or late link code, a sign-in that was replaced or cleared away); clearing unfinished sign-ins on a schedule (they are cleared when anybody begins one, so a sign-in that was answered and never finished keeps its token in the Vault until then); checking a connection nobody uses (the status is what the last use of the token showed, and while the Google client is in Testing a consent ends after 7 days); telling a partial consent from a full one in the app (what was granted is in `scopes`); reading the calendar or the mail (the next steps).
- Order: this migration is applied after step Y's (`own_login`). It re-declares `app_state` from step Y's version and refuses to run when `site_login_is_for` is not there. The app is updated after the migration is applied and the function is deployed: before that the button ends in "Google did not connect".
- The platform's own request log keeps the address of each request. For the callback that is the state and Google's code, which is used once and is traded by then. The function's code logs nothing.
- Tests: `supabase/tests/test_google.py` (25, against the throwaway Postgres with a stand-in for the Vault from `bootstrap.sql`) and `supabase/functions/google/core_test.ts` (20, `deno test`, with stand-ins for the environment, the database and fetch).

## A bank through Plaid (step AE)

`20261216072041_step_ae_plaid.sql` (applied to the live project on 15 December) adds `plaid_links` (a bank connection a user began: the state of the start address, then the Plaid page), `plaid_items` (a connected bank; its access token is in the Vault, named by `token_secret`), the app's seventh function `app_plaid_begin`, and the functions the `plaid` function calls: `plaid_link_peek`, `plaid_link_begin`, `plaid_link_user`, `plaid_link_held`, `plaid_item_keep`, `plaid_items_held`, `plaid_synced`, all for the service role only. `app_state` tells the app of the bank by its name. It also adds the lines `plaid` and `plaid_sandbox` to `site_registry`. The function `plaid` is deployed with JWT checking off, like `google`: its doors go by a state the app's user made, by a link token the backend holds, or by the ingest token.

## Plaid's test bank is a practice site (step AG)

`20261216084934_step_ag_plaid_sandbox_is_practice.sql` (applied to the live project on 16 December) sets `practice` on the line `plaid_sandbox`, so that its made-up spending is left out of every persona. A founder's word, 16 December 2026.

## The calendar in the persona (step AH, not applied yet)

`20261216201106_step_ah_calendar_traits.sql` adds `persona_calendar` (the events that count: with a time, begun, blocking the user's time, set up by the user or answered yes or maybe, not a setting) and `traits_compute_calendar`, which counts three traits with no model: `calendar_load`, `calendar_hours` and `calendar_routine`. One count runs at a time for a user. `persona_publish` makes them with the other counted traits, and `google_calendar_forget` deletes them with the events. No title and no place goes into a trait. The same file changes `plaid_link_begin` (step AE): it now says whether it kept the page, and a second page for the same try is not kept.

## Reading the Google calendar (step AA)

Migration `20261216012455_step_aa_google_calendar`, applied on 15 December 2026 (Pacific), and the `read_calendar` op of the Edge Function `google` (`calendar.ts`), deployed when this step was merged. Checked after the migration: the three function bodies, the trigger, the two tables with their columns, checks, index and comments, and every grant in the project are the same as in a database built from the files (one md5 over 78 catalog lines).

- `POST /functions/v1/google` with `x-ingest-token`, `{"op": "read_calendar", "user_id": ...}`: one read of the user's own calendar. The function gets an access token for the connected account, asks Google for the events, hands all of them to `google_calendar_replace` and answers `{events, from, to, cut_short}`. The access token is used inside the function and goes nowhere else. The reply holds counts and the window, never an event.
- What is asked for is what is kept. The request names its fields (`fields=`), so Google's reply holds for each event only: its id, its status, its title and place, its start and end, the series it belongs to, Google's kind of event, whether it blocks the time, whether the user organizes it, for each guest whether it is the user or a room and what was answered, and when it was made and changed. No description, no guest's name or address, no link, no attachment reaches the function.
- Links are taken out of a title and a place, with whatever follows them up to the next blank: people paste a join link there and it carries its passcode. That covers anything with `://`, anything that starts with `www.`, a host with a path, and the links written without slashes (`tel:`, `mailto:`, `sip:`, `msteams:` and the like, so a dial-in number with its PIN goes too). A mail address on its own goes as well, and so do control characters. Only the first 2,000 characters of a title or a place are looked through. The table refuses a title or a place that still holds `://` or a control character. A passcode typed as plain words ("passcode 123456") is not recognized and stays.
- A birthday is not kept: Google makes those from the user's contacts, and they are called by another person's name. The table refuses the kind.
- The window: events that end after a year ago and start before two months from now, each meeting of a repeating series on its own (`singleEvents`). At most four pages of 2,500. A calendar with more is cut short and the read says so.
- An event that is cancelled, or that the function does not understand (no id or one that is not plain printable text, no start or end, an end before the start, a moment that is not RFC 3339), is left out. Odd values in an event that is understood are left empty: a title is cut at 500 characters, a time before 1970 is dropped (Google marks some old events with the year 0000).
- `google_calendar_events (user_id, google_sub, event_id, series_id, status, title, place, all_day, starts_at, ends_at, start_date, end_date, time_zone, kind, busy, mine, guests, my_answer, made_at, changed_at, read_at)`: one row for an event, as the last read saw it. An event with a time has `starts_at` and `ends_at`. One that lasts whole days has `start_date` and `end_date`, and the end date is the first day after it. `guests` is a number: who they are is not kept, and a room is not counted. `busy` is false for an event marked free and for an invitation the user declined.
- `google_calendar_reads (user_id, google_sub, read_from, read_to, events, cut_short, read_at)`: one row for a user, what the last read covered.
- `google_calendar_replace(user_id, token_secret, from, to, events, cut_short)`: the one way in, for the service role too (it runs with its owner's rights, and the service role holds only SELECT on the two tables). It deletes the user's events and inserts the read's in one transaction, and two reads for one user wait for each other, so the table is never half of one read and half of another. A read with one event a column refuses keeps nothing, and what was kept before stays.
- A read is kept only for the connection it was made with. `google_refresh_token` also returns `token_secret` now, the id of the Vault secret (not the token). The function hands it back with the events, and the read is refused (`this is not the connection the calendar was read with`) unless the user's connection still has that secret, is connected and holds the calendar scope. Google is asked for seconds: without this, a user who connected another account in that time would get the first account's events under the second. The Google account on the rows is the connection's own, never the caller's.
- The calendar goes with the account, and with the Google connection: when the connection is removed, names another Google account, or is made again without the calendar scope, the events and the read row are deleted.
- Who may do what: a user and a visitor hold no right on either table or on the function. The service role reads both tables and cannot insert, change or delete a row of either by hand.
- A calendar the user did not agree to (the scope is not among the granted ones) is not asked for: 409 `calendar_not_granted`, and Google is not called at all. 409 `not_connected` and `needs_sign_in` as for `access_token`. 502 when Google does not answer or the database does not take the read: nothing is changed.
- The caller waits 170 seconds for a read (`persona/google_read.py`), longer than the platform lets the function run. When the request went out and no answer came, or the backend failed in any way but the function's own two 502 replies (which are sent before anything is written), the script says that it does not know whether the read was kept, and does not ask again.
- Not done: a dream does not start a read (a founder runs `scripts/read_google_calendar.py`); the app says nothing about the calendar; only the user's own calendar is read, not others they can see; nothing is made of the events yet.
- What a person did, as evidence (step CB, `20261229205323_step_cb_calendar_interests.sql`): `google_calendar_replace` also makes events of the line `google_calendar`, type `booked`, one for each title and UTC month of what a read kept: begun, confirmed, not declined and not unanswered, no focus time and no working location. Only the title and the first moment are stored. A later read takes out what it no longer finds in its window; what is older stays. `persona_words` hands them out as the kind `calendar`. They go with the Google connection, and so does every labelled trait that has one of them behind it. `dream_kept` and `chat_context` do not count them as items from sites. The pipeline that knows the kind went live first: an older one would label a title as shopping. `supabase/tests/test_calendar_interests.py` tests it (12).
- Tests: `supabase/tests/test_google_calendar.py` (15), `supabase/functions/google/calendar_test.ts` (23), `tests/test_google_read.py` (13), and one in `tests/test_modal_host.py` for the function that starts a read by hand on Modal.

## eBay (step M)

Migration `20261212195934_ebay_site` adds the `site_registry` row `ebay`: read through eBay's own API only, not approved for any browser read, no hosts, not a practice site. `scripts/import_ebay_orders.py` stores its `purchased` events through `ingest`, with the collector `api`. On 12 December 2026 the row exists and holds 0 events: the importer has not been run against eBay.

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

For the persona, on 11 December 2026 (UTC), in a transaction that was rolled back, on the founder's real searches and by count and shape only:

- The three practice stores are marked, and none of their 33 events is among the 167 events a persona may use.
- `traits_compute_behaviour` made six traits from 167 searches, each with 1 to 200 evidence ids that are all that user's events. A second run gave the same and replaced the first. The hour and weekday counts, the month counts and the five slot counts each add up to 167.
- An unknown time zone and a missing user were refused. A user with no searches got no trait.
- `time_slot` gave the right slot for eight made-up moments, one of them given in UTC.
- `trait_inputs` returned 165 searches with exactly `id`, `keywords`, `month` and `slot`, and none for a stranger.
- `traits_store` stored two traits, then replaced them with one, and counting again did not remove it. It refused 22 bad calls, among them the SQL maker, a bad name, a value that is not an object, a confidence of 2, no evidence, 201 evidence ids, an id that belongs to nobody, an id from a practice store, the same name twice, and another user with this user's evidence. A refused call left the stored traits as they were.
- `persona_read` returned one source, the traits with at most 12 events each, a label on every event, and nothing for a stranger.
- Only the service role can run the six functions. No event was added or removed.

After the migration was applied: the six function bodies in the database match this folder's file byte for byte, a second rolled-back check on the live functions gave six traits again, and there are 200 events and no stored trait. The `persona` function is deployed, version 1, with platform JWT checking off. It has not been called over HTTP yet.

## API keys

- The three functions reach the database with the project's secret key named `default`, read from `SUPABASE_SECRET_KEYS`. There is no fallback to the legacy `service_role` key. If the named key is missing, the call fails with `no database secret key named default is available to this function`.
- Supabase's migration guide says the legacy `anon` and `service_role` keys keep working until the end of 2026. Nothing in this project uses them: the laptop's `.env` holds no Supabase key, and callers send only `x-ingest-token`.
- Checked on 12 December 2026 in the API gateway's logs, by the kind of key and never by its value. The 12 database calls of the step J live run used a new secret key. So did the 3 made after this change was deployed: persona `read`, dream `state`, and an ingest call that the database refuses before it writes anything.
- The legacy keys were turned off in the dashboard on 12 December 2026, under Settings, API Keys, where they can be turned back on. The dashboard's list of connected apps held one app, the Claude connector, and it works with them off. After the switch all three functions answered as before. The dashboard says a disabled key is refused in the `apikey` header and stays valid as a JWT, so retiring the old tokens fully means rotating the JWT secret. That is not done.
- One secret key for each function was considered and left out. Every function is handed every key in `SUPABASE_SECRET_KEYS`, so a key of its own would not keep one function's key from another.
- The functions are deployed from the repo's files with the Supabase CLI, not pasted: `supabase functions deploy <name> --project-ref <ref> --no-verify-jwt --use-api`.
- One exception: versions 6 and 7 of `dream` (15 December 2026: the ops `claim` and `connection_signin_started`, then `connection_account_name`) were deployed through the Supabase connector from the text of `supabase/functions/dream/index.ts`, because no machine with the CLI was at hand. JWT checking is off as before. The first deploy from the CLI replaces it with the file itself.

A sign-in code the user types into the app (step BR, `20261221090022_step_br_signin_code.sql`, applied 21 December 2026): the table `signin_codes` (one row for a connection: when the welcome asked, the code until it is taken, when it was given and taken), `signin_code_want`, `signin_code_take` and `signin_code_close` for the pipeline (ops of the same names in the `dream` function, by connection id), and `app_signin_code(p_site, p_code)`, the tenth `app_` function. `app_state` is replaced with one more key for a site, `code_wanted`. Order to go live: apply the migration, deploy `dream`, deploy Modal, ship the app. Until `dream` is redeployed the welcome's ask fails and a code step ends `signin_code_not_received`. An app from before this step ignores `code_wanted`.

A sign-in the person does themselves (step BS, `20261221173219_step_bs_user_signin.sql`, applied 21 December 2026): the table `signin_views` (one row for a connection: the address at which the welcome's browser can be used, when it was put, when the person said they were done), `signin_view_put`, `signin_view_done` and `signin_view_close` for the pipeline (ops of the same names in the `dream` function), and `app_signin_view(p_site)` and `app_signin_done(p_site)`, the eleventh and twelfth `app_` functions. `app_state` is replaced with one more key for a site, `view_wanted`. `app_site_status` and `app_connect` are replaced so that the four outcomes of a sign-in the person did not finish read `signin_retry` and may be asked for again. Order to go live: apply the migration, deploy `dream`, deploy Modal, ship the app.

GitHub as a source (step GH, `20261229205435_step_gh_github.sql`, applied 29 December 2026): the `github` function has three doors, `start` and `callback` for the browser and `read` for the pipeline. The app begins with `app_github_begin` and ends with `app_github_finish`, the thirteenth and fourteenth `app_` functions, as with Google. No scope is asked for, and a token that comes with one is given back. The token is in the Vault and is used only inside the function. A read keeps the newest 100 stars and the newest 100 public projects of the person's own as events (site `github`, type `saved`, `star:<id>` or `repo:<id>`) through `github_items_keep`, and takes out what it no longer finds in the span it read. `persona_words` hands them out as the kind `github`. They go with the connection. `persona_words`, `app_state`, `pickup_claim`, `dream_reads_of`, `dream_kept` and `chat_context` are changed in place: a later migration that declares one of them anew starts from the live text, or the GitHub lines are lost. The function needs the secrets `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`, and answers 503 without them.

Sites from a person's own password file (step CI, `20261229213530_step_ci_own_logins.sql`, applied 29 December 2026): a real site is a row that `app_signin_login`, the fifteenth `app_` function, makes when the first person hands over a login for it. The key is the login's domain, and `own_login` marks the row. Nobody writes one by hand, and the rows of Best Buy, Target and Prime Video that were approved by hand are closed. The function takes a login only from a user who has connected Google, refuses Google's, YouTube's and GitHub's domains, and asks for the sign-in as `app_connect` does. The login waits in the Vault, `signin_logins` holds only where, and `signin_login_take` (an op of the `dream` function) hands it to the welcome of that sign-in once and wipes it. `pickup_claim` wipes one whose sign-in has ended or that waited six hours, and hands out these sign-ins to every pickup. `connection_pages_put` (an op too) keeps the pages the welcome found and the hosts they need in `account_connections.read_pages` and `read_hosts`, and `job_start` gives a dream those, with `read_kinds`, and nothing from the site's row. `dream_sites` names the 20 signed-in sites that were read the longest ago; `app_start_dream` and `pickup_claim` use it. The `chat` function has a second request, `{sites: [...]}`: the domains of a password file, which the model sorts, for a user who has connected Google. `app_state`, `app_connect`, `app_start_dream`, `job_start`, `pickup_claim` and `dream_open` are changed in place: a later migration that declares one of them anew starts from the live text, or these lines are lost.

The password file is stored first (step CK, `20261230025004_step_ck_saved_logins.sql`, applied 30 December 2026 with version 17 of the `dream` function and version 6 of the `chat` function): a founder's word of 30 December 2026. `app_logins_put` stores the logins of the file before a model is asked anything, 200 a call, and takes the place of `app_signin_login`. The username, the password and the address are one entry in the Vault and in no table. `saved_sites` has one row for a person and a site, with what the model made of the site's name. `saved_logins` has one row for a person, a site, a host and a username: a SHA-256 digest of those, the Vault's id, and the connection that uses the login. The key `(user_id, site, digest)` keeps a second import from adding anything twice, and a changed password goes over the old one. Both tables have row security with no policy, and no role holds a right to them, the service role neither: they are reached only through the functions. A trigger on `saved_logins` takes the Vault's entry out with the row, whatever takes the row away. A key over the connection, the person and the site makes sure that a login is only ever tied to its owner's own connection to that site.

The app's five functions go by `auth.uid()`: `app_logins_put`, `app_logins` (sites, usernames and hosts, never a password), `app_logins_forget` (one site's logins, or all), `app_logins_sort` (try again what the model gave no answer for) and `app_signin_saved` (ask for a sign-in with a stored login, and make the site's row when nobody has). The service role's are `saved_sites_claim`, which `pickup_claim` asks before any sign-in, `saved_sites_sort` (an op of the `dream` function: keep the model's answer for the sites it was shown, hand out the next 25) and `signin_login_take`, the only one that gives a password: to the welcome of a sign-in that has started, once for that sign-in, and never for a site the model put aside. A started sign-in has 60 minutes and had 15, and the reads of a dream have ten hours and had four, because the model has the time it needs. The `chat` function sorts no sites any more. `pickup_claim`, `app_state` and the functions with those two times are changed in place: a later migration that declares one of them anew starts from the live text. The pipeline goes first, then the `dream` function, the migration, the `chat` function and the app. `tests/test_own_logins.py` tests it.

## Deployment notes

- All three functions are deployed with platform JWT checking off, because each checks `x-ingest-token` itself.
- `INGEST_TOKEN` is set in the function's secrets. If it is ever missing, every call returns 503 and nothing can be written.
- Event content is stored as plain JSON in `payload` for the test ground. Production encrypts it with per-user keys before it reaches this table.
