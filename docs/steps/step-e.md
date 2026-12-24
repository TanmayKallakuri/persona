# Step E brief: sign-in by code

This is step E of the skeleton plan. It signs a browser in to a site with a stored login,
by code, before any worker or model exists for that browser. Nothing reads the account in
this step: that is step F.

Builds on `main` with pull requests 11 and 12 merged. One branch `step-e-sign-in` from
`main`, one pull request. `worker/` is not touched.

## The rule this step exists to keep

No model ever sees a password. The filler below is plain code in the main process. It runs
with no gateway and no worker started, so no model call can happen while a password is
typed. It types only on the host of the sign-in address that a person saved with the login,
never on an address a model or a page proposed.

The password must appear in none of these: printed output, a log, a trace row, a request to
ingest, an error message, the text of an exception, or `repr()` of any object.

Add rule 10 to `CLAUDE.md`, word for word:

> 10. Sign-in is done by code in the main process, before any worker or model call for that
>     browser. A password is typed only on the host of the sign-in address saved with the
>     login. It is never printed, logged, stored, put in an error or passed to a model.
>     Coding agents never run `scripts/set_login.py`, never pipe input into it, and never
>     read a password from the login store.

## 1. The login store

New `persona/login_store.py`.

- A `Login` has `username`, `password`, `signin_url` and `check_url`. Its `repr` does not
  show the password.
- The store has three operations: get a site's login (or `None`), set it, delete it.
- `KeyringLoginStore` keeps each login in the operating system's credential store through
  the `keyring` package: service `persona`, entry name the site key, value the four fields
  as JSON. On Windows that is Credential Manager. Add `keyring` to the main environment
  only, pinned to an exact version, and check its current documentation before use. It
  must not be installed in `.venv-bu`.
- `MemoryLoginStore` holds logins in memory, for tests.

This is the plug-in point: the phone app's own store replaces `KeyringLoginStore` later
behind the same three operations.

## 2. Saving a login

New `scripts/set_login.py --site <key>`, run by a person in their own terminal.

- `--site` must be a key of `SITES`.
- It asks for the username, the sign-in address and the check address with `input`, and
  for the password with `getpass`. `--delete` removes the site's login.
- It refuses: an address that is not `https`, a check address that is not on the site's
  host, an empty field, and a field over 300 characters.
- It prints that the login was saved, with the site key and the two hosts. Nothing else.

The check address is an account page that only a signed-in visitor can stay on.

## 3. The filler

New `persona/signin.py`: one function that takes a Playwright page, a `Login` and the
site's host, and returns the outcome and the steps it took. It never raises with a login
value in the message: any error from the page is turned into the outcome `signin_error`
carrying only the error's class name.

In order:

1. Open `signin_url`.
2. The page that loaded must be `https` on the host of `signin_url`. If not, stop with
   `signin_wrong_host`. Nothing is typed.
3. A response status of 403 or 429 stops with the danger kind `http_403` or `http_429`. A
   visible CAPTCHA frame stops with `captcha`. Nothing is typed.
4. Wait up to 15 seconds for a visible password field or a visible text or email field.
   Then:
   - exactly one visible password field, and exactly one visible text or email field
     before it: that pair is the form;
   - no visible password field and exactly one visible text or email field: type the
     username, press Enter, wait, check the host again as in 2, and then require exactly
     one visible password field;
   - anything else stops with `signin_form_unclear`. Nothing more is typed.
5. Type the username, type the password, press Enter in the password field, and wait for
   the page to settle.
6. Read the outcome, in this order:
   - a visible field for a one-time code (its `autocomplete` is `one-time-code`, or its
     name or id holds `otp`, `code` or `verification`): stop with the danger kind
     `unexpected_mfa`;
   - a visible CAPTCHA frame: `captcha`;
   - a visible password field is still on the page: `signin_rejected`;
   - otherwise open `check_url`. Signed in means the page that loaded has the host and the
     path of `check_url` and shows no password field. Anything else is
     `signin_not_confirmed`.

The filler never retries, never tries a second form and never solves anything. One pass.

Each step is a trace row with `tool` one of `signin_open`, `signin_fill_username`,
`signin_fill_password`, `signin_submit`, `signin_check`. `args_redacted` holds the address
for the open and check steps, passed through `text_for_trace`, and is `{}` for the others.
`allowed` is false on the step that stopped, with the outcome as its `reason_code`. The
rows carry no `model`.

New reason codes, in the same format as the others: `signin_wrong_host`,
`signin_form_unclear`, `signin_rejected`, `signin_not_confirmed`, `signin_error`,
`no_login_stored`.

## 4. The script

New `scripts/sign_in.py --site <key>`:

1. Gets the site's login from the store. With none, it prints that
   `scripts/set_login.py` must be run first and ends with exit code 1. No browser starts.
2. Starts a Kernel browser with `kernel_browser`, connects Playwright to it the way
   `scripts/hello.py` does, and runs the filler. No gateway, no worker, no model call.
3. Sends the trace rows, and a danger row when there is one, through `ingest` under a new
   run id.
4. Prints the outcome, the reason code when there is one, the number of steps and the
   ingest reply. The browser is deleted whatever happens.

`README.md`: a short "Sign-in" section with the two commands and the rule above.

## Tests

In `tests/`. No browser and no network: a fake page that records everything typed into it.
The password in every test is a marker text.

1. One-step form: both fields are filled, Enter is pressed, the check address confirms, and
   the outcome is signed in.
2. Two-step form: the same outcome.
3. The sign-in address lands on another host: `signin_wrong_host`, and nothing was typed.
4. After the username step the page is on another host: the password is never typed.
5. Two password fields, and no fields at all: `signin_form_unclear`, nothing typed.
6. A password field still visible after Enter: `signin_rejected`.
7. A one-time-code field after Enter: the danger kind `unexpected_mfa`, nothing more typed.
8. A 403 on open, and a CAPTCHA frame: the matching danger kind, nothing typed.
9. The check address leads back to the sign-in page: `signin_not_confirmed`.
10. The fake page raises an error whose message holds the marker: the outcome is
    `signin_error` and the marker is not in it.
11. Across all of the above, the marker appears nowhere in the outcome, the trace rows,
    the body sent to ingest, anything printed, or `repr()` of the login.
12. The login store: a round trip in `MemoryLoginStore`, and `KeyringLoginStore` with the
    `keyring` module faked stores under the service `persona` and the site key.
13. `set_login.py` with `input` and `getpass` faked: it refuses an `http` address, a check
    address on another host, an unknown site and a field over 300 characters, and what it
    prints never holds the password.
14. `sign_in.py` with no stored login ends with exit code 1 and starts no browser.
15. In `tests_bu/`: `import keyring` fails in the worker environment.

## Live check

After every test passes, stop and ask Phoenix to run this himself, in his own terminal:

```
python scripts/set_login.py --site practicesoftwaretesting
```

He enters the store's published test account, the sign-in address
`https://practicesoftwaretesting.com/auth/login` and the check address
`https://practicesoftwaretesting.com/account`. When he says it is saved, run once:

```
python scripts/sign_in.py --site practicesoftwaretesting
```

Expected: signed in, five trace rows stored, reply 200. Whatever the outcome, do not run it
a second time and do not change the filler to make it pass. Report the printed lines.

## Done when

1. Both suites pass. Give both counts.
2. The one live run is reported with its printed lines.
3. One pull request, with the counts, the printed lines and anything unexpected.

Rule 9 applies to every command that runs Persona code. Do not edit `supabase/` or `docs/`.
Never print keys, tokens or passwords. Do not merge any pull request.

## Not in this step

- Reading anything from the signed-in account, and any worker or model run on a signed-in
  browser. That is step F.
- Sign-in inside the dream loop.
- Any real site. `SITES` stays as it is.
- Entering a verification code, solving a CAPTCHA, or any second attempt.

DO NOT add new features, only implement what is specified.
