# Step H: the page block

Branch: `step-h-page-block`, cut from `main` (`145a5b5` or later).

## Why

The network block is by host. A write to an approved host passes it. The tool layer stops
the agent from asking for a write, and nothing stops the page.

The planning chat ran main's own reading code against a made-up store whose account pages
try to write the way a real shop's do: a tracking POST and a beacon on every page, and on
each invoice page a DELETE of that invoice and a form posted from a hidden frame. The job
ended `done` with every order read, and every one of those writes reached the store.

This step closes that. While a signed-in page is read, a second connection to the browser,
held by the main process, fails every request that is not a read. The request never leaves
the browser. With it on, the same run ends `done` with the same orders, and none of the
writes made during the read reaches the store.

This is the third layer of the read-only guard: the tool allow-list, the network block,
the page block.

## Already done by the planning chat

- The backend is applied and is pull request 20 (`step-h-backend`). `job_finish` keeps one
  more count name, `writes_blocked`. Do not touch `supabase/`.
- The guard itself is written and tried: `docs/steps/step-h-page-guard.py` on this branch.
  Section 1 says what to do with it.

## 1. `persona/page_guard.py`

Copy `docs/steps/step-h-page-guard.py` to `persona/page_guard.py`, word for word. Read it
with `git show origin/step-3-brief:docs/steps/step-h-page-guard.py`. After your commit,
these two commands must print the same id, `5839d0a21d53d6e5020bb5b07115cd70b893b5d7`:

```
git rev-parse origin/step-3-brief:docs/steps/step-h-page-guard.py
git rev-parse HEAD:persona/page_guard.py
```

Change nothing in it. If a test or your platform needs it to be different, stop and report
what and why. What it does:

- `page_guard(cdp_url)` is a context manager. It starts a thread that connects Playwright
  (the async API) to the browser and puts a route on every context: a request whose method
  is GET, HEAD or OPTIONS is passed on, every other request is failed with
  `blockedbyclient`. It yields a `PageGuard`. Leaving the block disconnects and ends the
  thread. The browser itself stays open.
- It raises `PageGuardError` when the block cannot be set. The text is fixed and holds no
  part of the connection URL.
- `PageGuard.refused` is the first 50 refused requests as `(method, address)`. The address
  is scheme, host, port and path: no query, no fragment, no user info, at most 300
  characters. `PageGuard.refused_count` is the full count.
- `PageGuard.healthy()` is true while the thread runs, the connection is up and no write
  failed to be failed. A request whose method cannot be read is treated as a write.

It was tried here on Linux only. On Windows the thread runs Playwright's async API on the
thread's own event loop. If the browser tests in section 7 fail there for that reason,
stop and report. Do not redesign it.

## 2. `persona/guards.py`

Three more reason codes at the end of `REASON_CODES`, with these comments:

```
"page_block_not_set",  # signed in: the page block could not be set before the read
"page_block_lost",  # signed in: the page block was not in place when the read ended
"write_blocked",  # signed in: the page asked for something other than a read
```

## 3. `persona/reading.py`

`run_reading` gets one more parameter after `signin`: `block: Callable = page_guard`.

1. The block is set after sign-in is confirmed and before the worker runs, on the job's
   `ExitStack`, so it is left before the browser is deleted:
   `blocked = stack.enter_context(block(cdp_url))`. Sign-in is itself a write, so the
   block is not on during sign-in.
2. `PageGuardError` there ends the job `failed` with `page_block_not_set`. The sign-in rows
   are kept, and the worker is not run.
3. Straight after the worker's run returns, still inside the stack, take three things from
   the guard: `healthy()`, the `refused` list and `refused_count`.
4. Trace rows. After the worker's rows and before the extractor's rows, one row for each
   request in `refused`, in order, numbered on from the last worker row:
   `tool` is `page_request`, `args_redacted` is `{"method": <method>}`, `url` is the
   address, `allowed` is false, `reason_code` is `write_blocked`, `model` is `None`. The
   other fields are `None`.
5. Counts. `refused_steps` does not count `page_request` rows: a request the page block
   failed is not a step of the agent's. A new count, `writes_blocked`, is `refused_count`.
   It is in the counts of every reading result, 0 when the block was never set.
6. End state. When `healthy()` was false and the walk's state is not `blocked`, the job is
   `failed` with `page_block_lost`, whatever the walk's own state was. A `blocked` walk
   stays `blocked` with its own code. This is decided before the extractor runs, so the
   existing `extract_failed` and `order_page_not_read` checks, which apply only to a `done`
   job, are unchanged. The pages that were held are still extracted and their events are
   still returned, as for any walk that failed.
7. A blocked write does not fail the job by itself. Shops send tracking writes on every
   page, and those are expected and recorded.

## 4. `persona/dream.py`

- `COUNT_NAMES` gets `writes_blocked`.
- `job_line` adds `, writes blocked <n>` after the items part when the count is there.

## 5. `scripts/page_block_check.py`

A live check, signed out, that the block works on Kernel with two connections at once. No
login, no worker, no model, no store.

```
python scripts/page_block_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/
```

`--allow` is given one or more times and the list must pass `allowed_hosts_ok`. `--open`
is one https address whose host is on the list. A bad argument exits 2 before any browser
is created.

1. Create a restricted browser with `kernel_browser(key, hosts)`, as rule 11 says.
2. Set the block with `page_guard(cdp_url)`.
3. With `open_page(cdp_url)`, open the `--open` address and take its HTTP status.
4. From that page, with `fetch`, ask its own origin for the made-up path
   `/persona-page-block-check` three times: GET, POST with an empty body, DELETE. For each,
   take either the HTTP status or the fact that the call failed. The path does not exist,
   so a write that got through would be answered with an error and change nothing.
5. Take `refused`, `refused_count` and `healthy()` from the guard, then leave everything.

It prints exactly these eight lines and nothing else:

```
Kernel confirmed: <n> hosts allowed, CAPTCHA solver off, no proxy, stealth off
Page block set: yes
Listed page: HTTP <status>
Read from the page (GET): reached (HTTP <status>)
Write from the page (POST): refused
Write from the page (DELETE): refused
Requests the page block refused: <count>
Page block in place at the end: yes
```

The other wordings: `Page block set: no`, `Read from the page (GET): failed`,
`Write from the page (POST): REACHED (HTTP <status>)`, the same for DELETE, and
`Page block in place at the end: no`. When the block cannot be set, the lines after
`Page block set: no` are left out.

A write counts as refused only when both hold: the call failed in the page, and the guard's
`refused` list holds that method with the address `<origin>/persona-page-block-check`.

Exit 0 only when all hold: the block was set, the listed page's status is 200 to 399, the
GET reached (any HTTP status), both writes were refused, and the block was in place at the
end. Otherwise exit 1. A browser that Kernel did not confirm exits 1 with the one line
`Kernel did not confirm a restricted browser.`

Put the verdict in one function that takes the plain facts and returns the lines and the
exit code, so it can be tested with no browser. Never print the connection URL, a key or
an error body.

## 6. `CLAUDE.md` and `README.md`

Rule 12, word for word:

```
12. While a signed-in page is read, the page block is on: a second connection from the main
    process fails every request that is not GET, HEAD or OPTIONS. If it cannot be set, or
    is not in place when the read ends, the job fails. It is never switched off, loosened
    or worked around to make a site read.
```

In `README.md`: the check command from section 5 next to the egress check, and one line
saying a reading job's line now ends with `writes blocked <n>`.

## 7. Tests

`tests/` (fakes, no browser):

1. `address_for_trace`: `https://user:pw@shop.test:8443/api/cancel/123?token=abc#frag`
   gives `https://shop.test:8443/api/cancel/123`. A text that cannot be parsed gives an
   empty text. An address of 500 characters is cut to 300.
2. `PageGuard._handle`, run with `asyncio.run` and a fake route:
   - GET, HEAD and OPTIONS call `continue_` once, never `abort`, and are not counted;
   - POST, PUT, PATCH, DELETE, CONNECT, `post` in lowercase and an empty method call
     `abort("blockedbyclient")` once, never `continue_`, and are counted with the method in
     uppercase and the address without its query;
   - 51 writes give a count of 51 and 50 kept;
   - `continue_` raising leaves the guard not lost;
   - `abort` raising makes the guard lost;
   - a request whose `method` raises is failed like a write.
3. `run_reading`, with a fake for `block`:
   - the order of calls is browser, sign-in, block entered with the browser's connection
     URL, worker, block left, browser deleted;
   - sign-in that does not succeed never enters the block;
   - `PageGuardError` ends `failed` with `page_block_not_set`, keeps the sign-in rows, does
     not run the worker, and the browser is deleted;
   - two refused requests give two `page_request` rows after the worker's rows and before
     the `extract_items` rows, with the fields in section 3, steps numbered without a gap,
     `refused_steps` unchanged and `writes_blocked` 2;
   - 50 kept with a count of 60 gives 50 rows and `writes_blocked` 60;
   - not healthy at the end: a walk that ended ok is `failed` with `page_block_lost` and
     still returns the events of its held pages; a walk that failed is `failed` with
     `page_block_lost`; a blocked walk stays `blocked` with its own code;
   - a worker run that raises still leaves the block and deletes the browser;
   - every result holds `writes_blocked`, 0 where the block was never set.
4. `job_line` with and without `writes_blocked`, and the count is among the names a job
   sends when it finishes.
5. The reason code tests: 43 codes, the three new ones among the reader's.
6. The check's verdict: exit 0 only with every condition in section 5. One test each for:
   block not set, listed status 403, GET failed, POST reached, DELETE reached, a write that
   failed in the page but is missing from the refused list, and block not in place at the
   end. Each gives exit 1 and the wording in section 5.

`tests_browser/` (a real local Chrome), a new file. Chrome is launched by Playwright with
`--remote-debugging-port` on a free port, a small HTTP server on `127.0.0.1` serves the
pages and records every request it receives, and the test's own connection sets no route.
The planning chat checked that this set-up works.

1. Without the guard, the test page's writes arrive. This is the control.
2. With the guard, loading the same page: the GET arrives, and none of these arrive: a
   `fetch` POST, PUT, PATCH and DELETE, an XHR POST, `navigator.sendBeacon`, a form posted
   from a frame, a POST from a frame on another origin (`localhost` beside `127.0.0.1`),
   a POST from a worker, and a POST fired one second after the page loaded. Each is in
   `refused` with its method. `healthy()` is true.
3. Closing the browser while the guard is on makes `healthy()` false.
4. `page_guard` on an address where nothing listens raises `PageGuardError`, and the
   error's text holds no part of that address.

Update the tests that call `run_reading`. Loosen nothing.

## Limits to carry in the pull request text

1. The block judges by method alone. A site that changes something on a GET is not
   stopped by it. A site that needs a POST to show its orders cannot be read until a
   per-site exception exists, which is not built.
2. It does not see WebSocket messages or requests from a shared worker. In a tab that
   another connection opens straight at an address, beacon and keepalive requests can
   pass; the tool layer already refuses new tabs.
3. It is off during sign-in, because sign-in is a write. That includes the page the
   sign-in check opens.
4. Mapping jobs are not covered.
5. Every request waits for a round trip to the main process, so pages load slower. A page
   that is not finished when it is read shows as fewer fields and rows.
6. At most 50 refused requests are kept as rows. The count is complete.

## Done when

1. All three suites pass. Push to `step-h-page-block`.
2. Then run the command in section 5 once, exactly as written. Phoenix handing you this
   brief is his word for that one command. Report its printed lines and its exit code
   exactly, then stop. If it does not exit 0, change nothing and report.
3. No dream, no pull request. The planning chat reviews the branch next.

Rules 9, 10 and 11 apply. Never run `scripts/set_login.py` and never read a password from
the login store. Never print keys, tokens, passwords or the browser's connection URL. Do
not merge any pull request.

DO NOT add new features, only fix and implement what is specified.
