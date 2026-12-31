# Step G follow-up: judge the fetch against a control, and retire the old sign-in script

Continue on `step-g-network`, on top of `8f1a2a6`. Everything in `docs/steps/step-g.md`
stands except what this file changes.

## Why

The live check exited 1 on one line:

```
Request from the page to the unlisted host: REACHED (HTTP 403)
```

The brief's rule was wrong, not Kernel. The planning chat reproduced it with a local
browser and a local server that answers 403 with the refusal header. For a cross-origin
`fetch` in `no-cors` mode, Chrome blocks the answer as an opaque response and strips every
header before Playwright sees it. Playwright then reports status 403 and no headers at
all, through `headers`, `all_headers()` and `header_value()` alike. In `cors` mode the
request simply fails, whether it was refused or reached. So the header can never prove a
refusal for a request made by the page. A control can.

The planning chat's review of `8f1a2a6` found nothing else to change: the three suites
pass (257, 71, 17), 30 planted faults were caught, and a dry run with a local browser
ended as it should with and without hosts.

## 1. `scripts/egress_check.py`: a control browser first

Same command as before. The script now uses two browsers, one after the other.

**The control.** Create a browser with no list, `kernel_browser(config.kernel_api_key)`.
Open the `--open` address, wait three seconds, and run the same `fetch` of the `--refuse`
address. Record what Playwright saw for that request: a status, a failed request, or
nothing. Then leave the block so the browser is deleted. Signed out, public pages only.

**The restricted browser.** Everything it does today.

**Judging the restricted fetch.** It is refused when one of these holds:

- status 403 with the header `x-kernel-proxy-error: network_policy_denied`:
  `refused (403 network_policy_denied)`;
- the request failed: `refused (request failed)`;
- status 403 without that header, and the control saw a response for the same address
  whose status is not 403: `refused (403, headers hidden)`.

Any other response is `REACHED (HTTP <status>)`. A 403 without the header when the control
did not see a non-403 response cannot be judged: `not judged`.

The navigation is judged as it is today.

**Printed lines**, seven now, in this order:

```
Kernel confirmed: <n> hosts allowed, CAPTCHA solver off, no proxy, stealth off
Listed page: HTTP <status>
Responses from listed hosts: <n>
Without the list, request from the page to the unlisted host: reached (HTTP <status>) | not reached (<what>)
Request from the page to the unlisted host: refused (<why>) | REACHED (HTTP <status>) | not judged
Navigation to the unlisted host: refused (<why>) | REACHED (HTTP <status>)
Other hosts the listed page asked for: <n> (<up to 10 host names>)
```

`<what>` is `HTTP 403`, `request failed` or `no request seen`.

**Exit code 0** only when all four hold: the listed page answered 200 to 399 in the
restricted browser, the control reached the unlisted host with a status that is not 403,
the restricted fetch was refused, and the navigation was refused.

If the control browser cannot be created or connected to, print one fixed line with no
key and no connection URL, and exit 1.

## 2. Retire `scripts/sign_in.py`

It creates a signed-in browser with no host list, which rule 11 forbids. A signed-in
browser is now created by the reading job only. Remove `scripts/sign_in.py`, the tests
that test only that script, and the lines about it in the root `README.md`. Change nothing
in `persona/signin.py` or in the tests of `sign_in` itself.

## 3. Tests

Update the tests of the egress check's verdict:

1. Exit 0: listed 200, control reached with 200, restricted fetch 403 with the header,
   navigation refused.
2. Exit 0: the same with a restricted fetch of 403 and no header (`403, headers hidden`).
3. Exit 0: the same with a restricted fetch that failed.
4. Exit 1, `REACHED (HTTP 200)`: the restricted fetch got 200.
5. Exit 1, `not judged`: restricted fetch 403 with no header, and the control saw 403.
6. Exit 1, `not judged`: the same, and the control saw a failed request, and again when
   it saw no request.
7. Exit 1: the control was not reached, even when both restricted requests were refused
   with the header.
8. Exit 1: a reached navigation, and a listed page of 403.
9. The seven lines come out in the order above.

Loosen nothing else.

## Done when

1. All three suites pass. Push to `step-g-network`.
2. Run the command in section 5 of `step-g.md` once, exactly as written. Report its
   printed lines and its exit code exactly, then stop. If it does not exit 0, change
   nothing and report.
3. No dream, no pull request.

Rules 9, 10 and 11 apply. Never run `scripts/set_login.py` and never read a password from
the login store. Never print keys, tokens, passwords or the browser's connection URL. Do
not merge any pull request.

DO NOT add new features, only fix and implement what is specified.
