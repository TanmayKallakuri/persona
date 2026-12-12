# Step J: stops, guards, stored labels and one publish

Branch: `step-j`, cut from `main` (`4863337` or later). One pull request into `main`.

## Why

An outside review of main found faults, and every one was checked and holds. This step
fixes the ones that need no product decision. There are three work packages. They touch
different files, so they can be built at the same time by separate agents, each in its own
git worktree, and then merged into `step-j`. Use whichever way is faster. One agent owns
the final merge, runs the three suites on the merged branch and opens the pull request.

No live run in this step. Build against the two contracts below with fakes. The planning
chat applies the backend while you build.

## Contract 1: the `dream` endpoint

- Every reply that carries the dream's state also carries `"stopped_sites"`: a list of
  site keys that have a stop for this dream's user. A missing key means an empty list.
- The database records a stop for a user and a site when an `account_reader` job ends
  `blocked` with any code, or `failed` with `signin_rejected`, `page_block_lost` or
  `page_block_not_set`. A stop stays until a founder clears it.
- `start_job` of an `account_reader` job for a stopped site is refused: status 400,
  `{"error": "this site is stopped"}`.
- `finish_job` that carries events together with the code `page_block_lost` or
  `page_block_not_set` is refused: status 400.
- New op `clear_stop`: `{"op": "clear_stop", "user_id", "site", "cleared_by"}` gives
  `{"cleared": n}`.

## Contract 2: the `persona` endpoint

The ops `compute` and `store` go away. Do not call them. Every body carries `user_id`.
`maker` is `model:<model id>`. `version` is the label version, a whole number from 1 to 999.

| `op` | Also takes | Reply |
|---|---|---|
| `inputs` | `tz`, `maker`, `version`, `page` (from 0) | `{"searches": [{"id", "keywords", "month", "slot", "label"}], "page", "pages", "total"}`, 200 a page, oldest first. `label` is null or `{"state", "subject", "brand"}` as stored for that maker and version |
| `labels` | `maker`, `version`, `labels`: at most 200 of `{"id", "state", "subject", "brand"}` | `{"stored": n}` |
| `publish` | `tz`, `maker`, `version`, `traits` | `{"maker", "counted", "stored", "searches", "left_out"}` |
| `read` | | the persona object, now with `"left_out": {"sensitive", "unknown", "unlabelled"}` |

`state` is `labelled`, `sensitive` or `unknown`. With `labelled`, `subject` follows the
label rule and `brand` is null or follows it (30 characters at most). With `sensitive` or
`unknown`, `subject` and `brand` are null: nothing about a sensitive search is stored but
the fact that it is one. A label for an id is replaced by a later one.

`publish` is one transaction. The database:

1. Refuses unless at least 80% of the user's searches that have words carry a stored label
   of state `labelled` or `sensitive` for that maker and version. The error text is
   `labels cover <n> of <n> searches`.
2. Counts the behaviour traits over the searches that are not left out. A search is left
   out when its label is `sensitive` or `unknown`, or when it has words and no label.
3. Stores the traits sent, as `store` did, with one more check: every evidence id carries
   a `labelled` label, whose subject is the trait's subject for an `interest:` trait and
   whose brand is the trait's brand for a `brand:` trait.
4. Replaces the user's counted and labelled traits together. If anything is refused,
   nothing changes.

An empty `traits` list is allowed, and passes the same coverage check.

## Package A: stops and guards

Files: `persona/dream.py`, `persona/reading.py`, `persona/runner.py`, `persona/extract.py`,
`persona/collectors/amazon_export.py`, `persona/browser.py`, `persona/dream_store.py`,
`scripts/dream.py`, new `scripts/clear_stop.py`, and their tests.

1. **No blind second try.** In `build_candidates`, a site named in `stopped_sites` is
   never a candidate for `account_reader`. A second attempt at an `account_reader` job is
   allowed only when the earlier attempt ended `failed` with one of `worker_no_result`,
   `reader_not_finished`, `no_page_opened`, `order_page_not_read` or `extract_failed`.
   Any other code, known or not, gets no second attempt. Mapper jobs keep today's rule.
2. **A lost guard stops the read.** While the worker runs, the main process asks the
   guard `healthy()` at least once a second. When it is false, the worker is stopped at
   once, the way a timeout stops it. The job ends `failed` with `page_block_lost`.
3. **Nothing is kept from a job with no guard.** When a job ends `page_block_lost` or
   `page_block_not_set`: no extractor call is made, the held pages are dropped, the job
   returns no events, and `finish_job` is sent with no events. The trace rows stay.
4. **Same-name lines.** A name that stands on k lines of the page may be kept k times at
   most. The first keeps today's key. The i-th, from the second on, gets `<key>:<i>`.
   An item the model lists more often than the page shows it is still dropped.
5. **Importer.** A Query ID is marked as seen only after its row passed every check. A
   bad row no longer hides a later good row with the same id. A repeat of a good row is
   still skipped as repeated.
6. **Kernel's reply.** `_restricted` and the check on the unrestricted browser also fail
   when Kernel's reply shows `challenge_handling` switched on (the value true, or an
   object whose `enabled` is true) or a `proxy` that is not None. Creating a browser never
   passes `stealth=True`, `proxy`, `proxy_id` or a `challenge_handling` that is on.
7. **`scripts/clear_stop.py --user <uuid> --site <key>`** calls `clear_stop` with
   `cleared_by` `founder` and prints `Cleared: <n>`. `scripts/dream.py` prints one more
   line when the list is not empty: `Stopped sites: <keys>`.

Tests: each rule above, and these in particular. A guard that turns unhealthy during the
walk: the worker is stopped, zero extractor calls, zero events, `finish_job` carries none. The
existing test that expects events after a lost guard is replaced. `signin_rejected`,
`no_login_stored` and an unknown code get no second attempt; `worker_no_result` gets one.
A stopped site is skipped although its earlier jobs are in another dream. Two lines with
one name on one order give two events with different keys, and reading the page twice
gives the same two keys. A bad first row and a good second row with one Query ID give one
event. A reply with `challenge_handling` on, and one with a proxy, both stop the job.

## Package B: stored labels and one publish

Files: `persona/traits.py`, `persona/persona_store.py`, `scripts/traits.py`,
`persona/templates/persona_page.html`, and their tests.

1. `LABEL_VERSION = 2` in `persona/traits.py`. `PersonaStore` gets `inputs(user_id, tz,
   maker, version, page)`, `labels(user_id, maker, version, labels)`, `publish(user_id,
   tz, maker, version, traits)` and `read(user_id)`. `compute` and `store` are removed.
2. `scripts/traits.py`, in order:
   - Read every page of `inputs`.
   - Searches that already carry a label are not sent to a model again.
   - The rest are labelled in chunks of 40, one call after another, each through the
     spend guard. From the second chunk on, the messages hold one more system message
     after the first: `Subjects already used for this person. Reuse one when it fits: `
     followed by up to 60 subjects in use, most used first, joined by `; `. Subjects come
     from stored labels and earlier chunks, and each went through `clean_label`.
   - After each chunk its results are sent with `labels`: `labelled` with subject and
     brand, `sensitive`, or `unknown` for a search the reply did not label.
   - A chunk whose call fails ends the run: `Labelling failed: <code>`, exit 1. What
     earlier chunks stored stays, so the next run goes on from there.
   - If the labels of state `labelled` or `sensitive` cover less than 80% of the searches
     read, nothing is published: `Not published: labels cover <n> of <n> searches`, exit 1.
   - Otherwise `traits_from_labels` over all `labelled` searches, then `publish`.
3. It prints exactly these lines, counts only:

   ```
   Searches read: <n>, already labelled: <n>
   Labelled now: <n> in <n> calls, sensitive: <n>, not labelled: <n>
   Subject traits: <n>, brand traits: <n>
   Published: <n> counted and <n> labelled traits from <n> searches, <n> left out
   Model: <model id>, tokens <n> in <n> out, cost $<x>
   ```

   A backend error prints `The backend refused the call: <status>` and exits 1.
4. `traits_from_labels` is unchanged. `label_searches` labels one chunk and takes the
   subjects in use.
5. Copy `docs/steps/step-j-persona-page.html` to `persona/templates/persona_page.html`,
   word for word. After your commit both commands must print
   `7d166a3f5043bb48278a8dec392f3faa5bff3d71`:

   ```
   git rev-parse origin/step-3-brief:docs/steps/step-j-persona-page.html
   git rev-parse HEAD:persona/templates/persona_page.html
   ```

   What changed in it: the left-out line is built from `left_out`; the price card is
   named for what the number is and shows no currency sign.

Tests: the bodies of the four calls; paging reads every page; labelled searches are not
sent again; chunks of 40 with 165 searches make 5 calls and with 0 make none; the second
chunk's messages hold the subjects line and the first chunk's do not; no keyword, id or
slot of another search appears in the subjects line; a failed third chunk leaves two
`labels` calls made and no `publish`; coverage of 79% does not publish and 80% does; a
sensitive search is sent as `sensitive` with null subject and brand; the five printed
lines exactly; nothing printed holds a search, a subject or a brand; the role used is
`trait_maker`; the spend guard is built with the day's cap from the config. Browser tests:
the new sample draws six counted cards, the left-out line shows its three numbers, the
page shows no `$`, and a hostile `left_out` sets nothing and adds no element.

## Package C: the repo checks itself

Files: `.gitattributes`, new `.github/workflows/tests.yml`, `README.md`, `CLAUDE.md`.

1. `.gitattributes`: `persona/templates/persona_page.html -text`.
2. A GitHub Actions workflow that runs on every pull request and on pushes to `main`:
   the three suites, in the two environments the README describes, with no secret and no
   network call to a model, Kernel or Supabase. If a suite cannot run there, say why in
   the pull request and leave it out; do not weaken a test to make it pass.
3. `CLAUDE.md` rule 14, word for word:

   ```
   14. A stop on a site is cleared only by a founder running scripts/clear_stop.py.
       Coding agents never run it. A job that ends blocked, with a rejected sign-in or
       with a lost page block is never tried again by code.
   ```

## Limits to carry in the pull request text

1. A stop is kept per user and site. There is no per-account connection yet.
2. Labels are still one model's reading. Subjects can differ between chunks, though each
   chunk is shown the subjects in use.
3. Sensitive searches are left out of every trait. Which searches are sensitive is the
   model's call, and a sensitive search it does not mark is not left out.
4. The check on Kernel's reply covers the field names known on 11 December 2026.

## Done when

1. All three suites pass on the merged `step-j`. Push it.
2. The two `git rev-parse` commands print the id given above.
3. Open one pull request into `main`. Its description is the whole report: what each
   package built, the three test counts, anything this brief did not cover and what you
   did about it, the four limits, and whether the workflow ran green on GitHub.
4. In chat, print only the pull request number.

No live run, no dream, no call to a real endpoint. Do not touch `supabase/` or `docs/`.
Do not merge any pull request. Never run `scripts/set_login.py` or `scripts/clear_stop.py`,
and never read a password from the login store. Never print keys, tokens, passwords or
the browser's connection URL.

DO NOT add new features, only fix and implement what is specified.
