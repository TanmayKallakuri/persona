# Step G: the network block

Branch: `step-g-network`, cut from `main` (`7d867b6` or later).

## Why

Until now nothing below the tool layer stopped a request. A page script, or a model fooled
by text on a page, could send what the browser holds to any host. The council put a
network layer in front of any signed-in run on a real account.

Kernel has this built in. A browser created with `network.allowed_hosts` can reach only
those hosts: Kernel's egress refuses every other destination for navigations, subresources,
`fetch`, XHR and WebSockets, from the browser's first request. It is enforced outside the
page and outside our process. The pinned SDK (`kernel==0.160.0`) already has the setting.
Kernel's page on it: `browsers/egress-allowlists` in its docs.

So this step is small: a signed-in browser is created only with the hosts a founder
approved, and only when Kernel's reply confirms it.

## Already done by the planning chat

The backend is applied and is pull request 18 (`step-g-backend`). Do not touch `supabase/`.

- A founder approves a host list per site (`site_approve_hosts`).
- The reply to `start_job` for an `account_reader` job now carries `allowed_hosts` next to
  `read_addresses`: a list of 1 to 20 host names.
- A site is in `reader_sites` only when both approvals exist. `start_job` refuses a reader
  job on a site with no approved hosts.

## 1. A host list that can be used

In `persona/guards.py`, `allowed_hosts_ok(hosts) -> bool`. True only when `hosts` is a list
of 1 to 20 texts, each given once, each at most 253 characters, each matching the whole of

```
(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?
```

and, when it starts with `*.`, holding at least two labels after it. So `*.com`, an
uppercase name, a scheme, a port, a path and an IP address are all refused.

## 2. `persona/browser.py`

`kernel_browser(api_key, allowed_hosts=None)`.

- `allowed_hosts` is `None`: exactly today's call and today's check. Mapping jobs use this.
- `allowed_hosts` is given: a restricted browser.
  1. If `allowed_hosts_ok` is false, raise `BrowserNotRestricted` before any call to Kernel.
  2. Create it with exactly these arguments and no others:
     `headless=True, captcha_solver={"enabled": False},
     network={"allowed_hosts": <the list>, "private_hosts": []}`.
     No `stealth` argument (it is deprecated and cannot sit beside the solver setting) and
     no proxy argument.
  3. Before yielding, check Kernel's reply. All of these must hold:
     - `stealth` is false and `proxy_id` is `None`;
     - `captcha_solver` is there and its `enabled` is false;
     - `network` is there, its `allowed_hosts` holds the same hosts as the list (compared
       as sets), and its `private_hosts` is empty or `None`.

     If one does not hold, raise `BrowserNotRestricted`. The browser is deleted as always.
  4. If the create call raises one of the SDK's `APIError`s, raise `BrowserNotRestricted`
     from `None`. Its text may hold the HTTP status code when there is one. It never holds
     the key, the connection URL or Kernel's error body.

`BrowserNotRestricted` is a new `RuntimeError` in `persona/browser.py`. Its text is fixed
apart from that status code.

## 3. The reading job

`run_reading(config, guard, models, site, read_addresses, allowed_hosts, store, ...)`:
`allowed_hosts` is a new argument after `read_addresses`.

- After the reader slot check and before the login is read: if `allowed_hosts_ok` is
  false, the job is `failed` with the new reason code `hosts_not_approved`. No login is
  read and no browser is created.
- The browser is created with `browser(config.kernel_api_key, allowed_hosts)`.
- `BrowserNotRestricted` ends the job `failed` with the new reason code
  `browser_not_restricted`. No sign-in is tried and no worker runs.

Everything after the browser exists is unchanged.

## 4. The dream loop

`job_runner`'s `read_site` takes `(site, addresses, hosts)`. A reader job takes
`allowed_hosts` from the reply to `start_job`, the way it takes `read_addresses`. If
`allowed_hosts_ok` is false for it, the job ends `failed` with `hosts_not_approved` and
`read_site` is not called. `scripts/dream.py` passes the hosts on.

Add `hosts_not_approved` and `browser_not_restricted` to `REASON_CODES`.

## 5. `scripts/egress_check.py`

A live check that Kernel really refuses. Signed out, no model, no login, public pages only.

```
python scripts/egress_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/ --refuse https://example.com/
```

`--allow` is given one or more times. `--open` must be https on a host the list covers and
`--refuse` https on a host it does not cover: check both before anything is created.

It creates a restricted browser with `kernel_browser`, connects with `open_page`, and:

1. Opens the `--open` address and waits three seconds. Passes when the page's own response
   has a status from 200 to 399.
2. From that page, runs `fetch(<refuse address>, {mode: 'no-cors'})`. What counts is what
   Playwright saw for that request, not what the page saw. Refused: a response with status
   403 whose `x-kernel-proxy-error` header is `network_policy_denied`, or a request that
   failed. Reached: any other response.
3. Navigates to the `--refuse` address. Refused and reached are judged the same way, and a
   navigation error counts as refused.

It prints these lines and nothing else:

```
Kernel confirmed: <n> hosts allowed, CAPTCHA solver off, no proxy, stealth off
Listed page: HTTP <status>
Responses from listed hosts: <n>
Request from the page to the unlisted host: refused (<why>) | REACHED (HTTP <status>)
Navigation to the unlisted host: refused (<why>) | REACHED (HTTP <status>)
Other hosts the listed page asked for: <n> (<up to 10 host names>)
```

`<why>` is `403 network_policy_denied` or `request failed`. A host name is printed only
when it is 1 to 80 characters of `a-z 0-9 . -`; others are counted and not printed. These
are a public page's hosts, read signed out. It never prints the connection URL, a key or
any page text.

Exit code 0 only when step 1 passes and steps 2 and 3 are both refused. If the browser
could not be created, print the `BrowserNotRestricted` text and exit 1.

Put the verdict in a small pure function so it can be tested without a browser.

## 6. `CLAUDE.md`

Add rule 11, word for word:

```
11. A signed-in browser is created only with Kernel's egress allowlist set to the hosts a
    founder approved for that site, and only after Kernel's reply confirms the list, no
    proxy, no stealth and no CAPTCHA solver. The allowlist only refuses destinations.
    Rule 3 stands.
```

## 7. Tests

`tests`:

1. `allowed_hosts_ok`. True for `["practicesoftwaretesting.com", "api.practicesoftwaretesting.com"]`,
   for `["shop.xn--bcher-kva.example", "*.practicesoftwaretesting.com"]` and for 20 hosts.
   False for: a text, an empty list, 21 hosts, an uppercase name, `https://a.example.com`,
   `a.example.com:443`, `a.example.com/x`, `8.8.8.8`, `[2001:4860:4860::8888]`,
   `8.8.4.0/24`, `*`, `*.com`, `api.*.com`, `*.*.example.com`, `localhost`,
   `a.example.com.`, `evil .com`, `a_b.example.com`, a number in the list, a host given
   twice, and a name of 254 characters.
2. `kernel_browser` with a fake Kernel client in place of `Kernel`:
   - no hosts: `create` is called with `headless=True, stealth=False` and nothing else;
   - hosts: `create` is called once with exactly the arguments in section 2, the CDP URL
     is yielded, and the browser is deleted on exit;
   - each of these replies raises `BrowserNotRestricted`, yields nothing and still deletes
     the browser: stealth true; a `proxy_id`; solver enabled; no `captcha_solver`; no
     `network`; one host missing from `allowed_hosts`; one extra host in it; a
     `private_hosts` with one entry;
   - a bad list raises `BrowserNotRestricted` and `create` is never called;
   - `create` raising an `APIStatusError` with status 400 raises `BrowserNotRestricted`
     whose text holds `400` and holds neither the key nor a host name.
3. `run_reading`: hosts `None`, `[]` and `["*.com"]` each end `failed` with
   `hosts_not_approved`, with the login store and the browser never called. A browser that
   raises `BrowserNotRestricted` ends `failed` with `browser_not_restricted`, with sign-in
   and the worker never called. With good hosts the browser is called with the key and
   exactly that list.
4. `job_runner`: a start reply with no `allowed_hosts`, with a text, and with `["*.com"]`
   each end `failed` with `hosts_not_approved` and `read_site` is not called. A good reply
   calls `read_site` with the site, the addresses and the hosts.
5. The egress check's verdict: exit 0 only for a listed status of 200 to 399 with both
   refusals. A reached request, a reached navigation and a listed status of 403 each give
   exit 1. A host name with an uppercase letter, a space or 81 characters is not printed.

Update the tests that call `run_reading`, `read_site` or `kernel_browser`. Loosen nothing.

## Limits to carry in the pull request text

1. The block is by host. A write to an allowed host is not stopped here: the tool layer
   stops the agent from making one, and the page block is not built.
2. A refused request leaves no row of ours. A list that is too tight shows as order pages
   with no fields and no rows.
3. Browsers for mapping jobs are not restricted.
4. Kernel's own limits apply: this is not isolation of the whole browser machine, and
   Kernel's own infrastructure is always reachable.

## Done when

1. All three suites pass. Push to `step-g-network`.
2. Then run the command in section 5 once, exactly as written. Phoenix handing you this
   brief is his word for that one command. Report its printed lines and its exit code
   exactly, then stop. If it does not exit 0, change nothing and report.
3. No dream, no pull request. The planning chat reviews the branch next.
4. After that, on Phoenix's word: one dream on the practice store, then the pull request.

Rules 9 and 10 apply. Never run `scripts/set_login.py` and never read a password from the
login store. Never print keys, tokens, passwords or the browser's connection URL. Do not
merge any pull request.

DO NOT add new features, only fix and implement what is specified.
