# Step F1 brief: the signed-in reader walks its approved pages

Step F is cut in two. F1 signs in inside the dream loop and walks the approved account
pages with a rule in the reader slot. Nothing is read out of the pages yet: F2 adds the
extractor and the events.

Branch `step-f1-reader-walk` from main. One pull request. `supabase/` and `docs/` are not
touched: the backend half is pull request 14 and is already applied.

## What the planning chat checked first

A dry run in the planning chat's own workspace: Browser Use 0.13.14, a local Chrome and a
made-up store shaped like the practice store, with made-up data. The merged code was used
unchanged except where said.

- `sign_in` ran over CDP, Playwright disconnected, and the tab stayed open and signed in.
- The existing worker then attached to the same browser, and a rule answered through the
  real gateway. It opened the account pages and the store served them as signed in.
- Browser Use does not show a link's address in the page tree by default. With `href` added
  to the agent's `include_attributes`, a link prints as `[97]<a href=/account/invoices/01JINV0001 />`.
- A rule answers at once, so a page that loads its data after opening is still empty on the
  next turn. A `wait` of 3 seconds fixed it. `wait` sleeps one second less than asked, so a
  wait of 1 does nothing.
- A real turn from that run is in `docs/steps/step-f1-state-invoices.txt` on the briefs
  branch. Copy it to `tests/fixtures/reader_state_invoices.txt` byte for byte, as UTF-8 with
  its tab characters. In PowerShell `>` writes UTF-16, so do not use it for this.

## What the backend now gives you

- The read-back has `reader_sites`: the dream's sites that are approved for a signed-in
  read. Treat a missing key as an empty list.
- The reply to `start_job` for an `account_reader` job has `read_addresses`: a list of
  texts. Each is an exact https address, or ends in `/*` for exactly one more path segment.
  The first is exact. `start_job` refuses the role on a site that is not approved.

## 1. Approved addresses

In `persona/guards.py`, `approved_address(url, read_addresses) -> bool`. True only when the
address is https on the host of the list's addresses, with no port other than 443, no query
and no fragment, and its path equals an exact address's path, or is a pattern's path plus
one segment of `[A-Za-z0-9._~-]`, 1 to 100 characters, that is not `.` or `..`. Nothing is
trimmed: a trailing slash is another address. A wrong type is False, never raised.

New reason codes: `address_not_approved`, `no_page_opened`, `reader_not_finished`.

## 2. The worker's reader mode

The worker is in reader mode when `PERSONA_READ_ADDRESSES` (a JSON list) is set. The start
address is the first address in the list and the site's host is that address's host.

- `navigate`: after today's checks, the address must be approved, else refused with
  `address_not_approved`.
- `click` on a link: today's checks, and the link's address must be approved. It is then
  opened as a navigation, as today.
- `click` on a button: refused. No button name is allowed signed in.
- After any page load, the page that loaded must be approved. If it is not, handle it as
  today's landing off the site (refused, the browser goes back), with `address_not_approved`.
- `extract`: refused with `action_not_available`. In this step page text has no way out of
  the worker.
- `scroll`, `wait` and `done` as today.
- The agent gets `include_attributes` set to Browser Use's defaults plus `href`, a short
  task text of its own that lists the approved addresses, and a small output model for
  `done` with one field, `pages_opened`.
- The result file has `status`, the trace rows, the danger rows, the counts, and
  `pages_opened`: page loads that landed on an approved address, counted by the guard, not
  taken from `done`.

The mapper mode does not change. Its tests pass as they are.

## 3. The rule `reader_walk`

In `persona/rules.py`. One object per job, made from the job's read addresses, called with
the chat messages and returning the reply text. `models.toml` names it:
`account_reader = "rule:reader_walk"`, and `build_models` accepts the name.

From the last user message it reads only the `<browser_state>` block: the current address
(the `Tab <id>: <address>` line for the `Current tab` id) and every `href=<value>`. It
never reads the task or the history, and it keeps no page text.

- The worker's first action opens the first address. The rule's queue starts with the
  other exact addresses, in list order.
- On the turn after a page was opened, it replies `wait` with 3 seconds.
- On the turn after a wait: if the current address is approved, it joins each `href` to
  the current address and queues the ones that match a pattern, in page order, each once,
  up to 6 pattern pages per job. Then it opens the next queued address with `navigate`,
  or, when the queue is empty, replies `done` with `pages_opened` and `success` true.
- If the current address is not approved, it queues nothing from that page.
- The reply has the shape in the worker's system prompt, one action, and fixed short texts
  that hold nothing from the page.

## 4. One reading job

`persona/reading.py`, beside `persona/mapping.py`, returns the same parts for `finish_job`
with no site record.

1. Take the login from the login store. None: `failed`, `no_login_stored`, no browser.
2. Start one Kernel browser for the whole job. It is deleted whatever happens. Connect
   Playwright the way `scripts/sign_in.py` does and run `sign_in`. The helper that opens
   the page moves to one shared place and removes `DEBUG` from the environment itself, so
   no caller can forget. If Playwright cannot connect, the job ends `failed` with
   `signin_error`.
3. Not signed in: a danger kind ends the job `blocked` with that kind and one danger row.
   Any other outcome ends it `failed` with the outcome as the reason code. No worker runs.
4. Signed in: Playwright disconnects, then the worker runs on the same browser as the
   `account_reader` role, in reader mode, with a new `reader_walk` as the role's caller.
   `run_worker` learns to take a browser that is already open, a caller for the role and
   the read addresses. Called as today, it behaves as today.
5. Trace: the sign-in rows first, with no model, then the worker's rows renumbered to
   follow them, each with the reader's model id.
6. End state: no result from the worker, `failed` and `worker_no_result`. Blocked,
   `blocked` and the kind. The agent finished and `pages_opened` is 1 or more, `done`.
   Finished with none, `failed` and `no_page_opened`. Anything else, `failed` and
   `reader_not_finished`.
7. Counts as in mapping, with `steps` the number of trace rows.

Rule 10 holds: the password is typed by `sign_in` before the worker or the gateway exists,
and appears in no result, row, error or printed line.

## 5. The dream loop

- `build_candidates`: a site in `reader_sites` gets an `account_reader` candidate, any
  other site a `site_mapper` candidate. Attempts and end states are counted per site and
  role, as today.
- The job runner is given the candidate and the reply to `start_job`. For a reader job it
  takes `read_addresses` from that reply. If they are not a list of 1 to 20 texts, the job
  is finished `failed` with `address_not_approved` and nothing is opened.
- What the main slot is sent does not change. It never holds an address.
- `scripts/dream.py` wires the reading job with `KeyringLoginStore`.

## 6. Tests

In `tests/`:

1. `approved_address`: exact and pattern addresses pass. Refused: http, another host, a
   port, a query, a fragment, a trailing slash, two segments under a pattern, none under a
   pattern, `..`, an encoded character, an address that only starts with an approved one,
   and a value that is not text.
2. `reader_walk` on the fixture, with the read addresses
   `https://store.review-check.example/account/invoices` and
   `https://store.review-check.example/account/invoices/*`: after a page is opened it
   waits 3 seconds. After the wait
   it queues the three invoice addresses and opens the first. It never opens `/account`,
   `/account/profile` or `/auth/logout`. With no address left it replies `done`. Seven
   pattern links on a page queue six. A current address that is not approved queues
   nothing. No reply holds an invoice number or a date from the fixture.
3. The reading job, with a fake sign-in and a fake worker run: each end state in section 4,
   the rows numbered 1 to n with the sign-in rows first and without a model, no worker run
   when sign-in fails, no browser when no login is stored, the browser deleted when
   Playwright cannot connect, and the password marker nowhere in the result or in anything printed.
4. The dream loop: a site in `reader_sites` gets the reader role and others the mapper
   role, a missing `reader_sites` behaves as empty, a start reply with no addresses ends
   the job as section 5 says, and the main slot's messages hold no address for a dream
   with a reader job.
5. The shared page helper removes `DEBUG` before Playwright starts.

In `tests_bu/`:

6. Reader mode decisions: an approved `navigate` allowed, one off the list refused, a link
   click on and off the list, a button refused, `extract` refused, and a landing off the
   list refused with the browser sent back.
7. `href` is in the agent's `include_attributes` in reader mode only, and the action set
   is still the keep list in both modes.
8. The mapper mode's existing tests pass unchanged.

`tests_browser/` is not changed.

## Done when

1. All three suites pass. Give the three counts.
2. Push the branch, then stop and report. Do not open the pull request and do not run a
   dream. The planning chat runs its dry run against the branch first.
3. After Phoenix says to go on, and says the practice store is approved for reading, run
   one dream, once:
   `python scripts/dream.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772 --sites practicesoftwaretesting --max-jobs 1`
   Expected: one `account_reader` job that ends `done`, and the dream `finished`. Then run
   it again with `--dream <that id>`: it starts nothing. Report the printed lines exactly
   and open the pull request with them. If the job does not end `done`, or its role is
   `site_mapper` (the site was not approved after all), report and stop. Do not start
   another dream.

Rule 9 and rule 10 apply. Never run `scripts/set_login.py` and never read a password from
the login store. Never print keys, tokens or passwords. Do not merge any pull request.

## Not in this step

- Reading text out of a page, the extractor, events. That is F2.
- A model in the reader slot. Buttons, forms, typing, "show more".
- Any real site. `SITES` stays as it is.
- Any change to the mapper's behaviour, to `tests_browser/` or to sign-in.

DO NOT add new features, only implement what is specified.
