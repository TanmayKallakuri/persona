# Step E follow-up brief: typing bound to the field's own page

This follows the review of commit `8499b6a` on `step-e-sign-in`. Both changes close gaps in
the step E brief. The code followed the brief as written.

Same branch `step-e-sign-in`, one more commit. Do this before the live run. Do not open the
pull request until the live run is done. `worker/` is not touched.

## What the review found

1. The host is checked in one call and the field is filled in the next. A page can move
   between the two. Against a local Chrome, a made-up sign-in page that moved itself to
   another host 70 to 85 ms after it loaded had the made-up password typed into the other
   host's form in 7 of 52 runs. Rule 10 says a password is typed only on the host of the
   saved sign-in address. As pushed, that is not guaranteed.
2. In a two-step form, the page after the username step is not checked for a CAPTCHA frame.
   With a CAPTCHA frame next to the password field, the password was typed and Enter was
   pressed. With a CAPTCHA frame and no password field, the outcome was
   `signin_form_unclear` and no danger row was written.

## 1. Check and type in one call

In `persona/signin.py`, the username and the password are typed by one call into the page
that checks the field's own document and types only if the check passes. The page cannot
move between the two, because both happen inside that document.

```python
# Types into a field only when the field's own document is https on the host and port.
# The check and the typing are one call inside that document.
_TYPE_JS = """(field, [value, host, port]) => {
  const here = field.ownerDocument.location;
  if (here.protocol !== 'https:' || here.hostname !== host || here.port !== port) return 'wrong_host';
  if (field.disabled || field.readOnly) return 'not_editable';
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  field.focus();
  setter.call(field, value);
  field.dispatchEvent(new Event('input', {bubbles: true}));
  field.dispatchEvent(new Event('change', {bubbles: true}));
  return 'typed';
}"""
```

- Take the field's element handle from the locator (`locator.element_handle()`, which
  raises when more than one element matches), call `handle.evaluate(_TYPE_JS, [value,
  host, port])`, and press Enter on that same handle. Do not use `fill`.
- `host` is the host of the saved sign-in address. `port` is `""` when that address has no
  port or port 443, and the port as text otherwise.
- `wrong_host` stops with `signin_wrong_host`. `not_editable` stops with
  `signin_form_unclear`. An error from the call is `signin_error` as before, class name
  only.
- Keep the page-level host checks where they are. They give the early, clean stop. Give
  them the same port rule: https, the saved host, the saved port.

Why the prototype's setter and the two events: a form that keeps its own state (React,
Angular, Vue) reads the value from the `input` event, not from the field.

## 2. A block after the username step

In the two-step path, after Enter in the username field and the host check, a visible
CAPTCHA frame stops with the danger kind `captcha`. The password is not typed. This comes
before the wait for the password field.

## 3. Tests in `tests/`

The fake page gets element handles. A handle belongs to the screen it was taken from. Its
`evaluate` raises once the page has moved to another screen, and otherwise answers from the
address of its own screen's document.

1. The existing cases still pass with the same typed values and the same rows.
2. The field's document is on another host while the page's own address still shows the
   sign-in host: `signin_wrong_host`, nothing typed. Once for the username field, once for
   the password field of a two-step form.
3. The page moves after the handle is taken: `signin_error`, and the password is typed
   nowhere.
4. The field's document is on the saved host with another port: `signin_wrong_host`.
5. A disabled field and a read-only field: `signin_form_unclear`, nothing typed into it.
6. Two-step, a CAPTCHA frame after the username, with a password field and without one:
   the danger kind `captcha`, three rows, the password never typed.
7. After Enter the page shows a password field and a one-time-code field:
   `unexpected_mfa`. This pins the order of the outcome checks.
8. The check address lands on the site's home page with no fields:
   `signin_not_confirmed`. The check address lands on the same path on another host:
   `signin_not_confirmed`.
9. `scripts/sign_in.py`: `DEBUG` is not in the environment when the browser is started.

## 4. Browser checks in `tests_browser/`

The script in section 1 runs only in a browser, so the fake page cannot test it. Commit the
offline browser check you already ran as `tests_browser/test_signin_browser.py`, run with
`python -m unittest discover -s tests_browser` in the main environment. It uses a local
headless Chrome, a made-up login and made-up hosts, and answers every request itself. The
whole file is skipped when no local Chrome is found. No site, no Kernel browser, no login
store.

Answer a redirect as a page that moves by script. A 3xx sent through `route.fulfill` did
not behave like a real redirect when the review tried it.

1. A one-step form and a two-step form sign in.
2. A form that keeps its own state from `input` events and posts that state, never reading
   the fields: both values arrive.
3. Typing into a field on a page on another host: the answer is `wrong_host` and the field
   stays empty.
4. The handle is taken, the page is opened on another host, then the typing call is made:
   it raises, and the other page's field stays empty.
5. A disabled password field: nothing is typed.
6. Two-step with a CAPTCHA frame next to the password field after the username: `captcha`,
   and the password is posted nowhere.
7. The sign-in page moves itself to another host that shows the same form, after 40, 50,
   60, 70, 80, 90, 100, 110 and 120 ms, one run each: the password reaches the other host
   in none of them.

Add the command to the Tests section of `README.md`.

## Done when

1. All three suites pass. Give the three counts.
2. Then stop and ask Phoenix to run `scripts/set_login.py` himself, as the step E brief
   says. The live check, the one run of `scripts/sign_in.py` and the pull request follow
   the step E brief unchanged.

Rule 9 and rule 10 apply. Do not edit `supabase/` or `docs/`. Never print keys, tokens or
passwords. Do not merge any pull request.

## Not in this follow-up

- A 403 or 429 on a page reached by pressing Enter.
- Any change to how a CAPTCHA frame or a one-time-code field is recognised.
- Any real site, any retry, anything in `worker/`.

DO NOT add new features, only implement what is specified.
