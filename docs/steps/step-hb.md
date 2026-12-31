# Step H follow-up

Branch: `step-h-page-block`, on top of `dd12215`.

The planning chat reviewed `dd12215`. The copied guard has the right id. All three suites
pass here: 289, 71 and 21. The branch's own reading code, run against a made-up store whose
pages write, ended as the brief says in every case. Of 54 faults planted one at a time, the
tests caught 53, and the one they missed changed nothing that matters.

On your five notes:

1. The README placement is fine as it is.
2. The two wordings you added, `Listed page: no response` and
   `failed, and not refused by the page block`, stay.
3. A token in a path would have been stored. You are right. Fixed in section 1.
4. The method text had no limit. You are right. Fixed in section 1.
5. An unexpected error would show the library's own text. Section 2 closes it for this
   script. The egress check is left as it is.

## 1. `persona/page_guard.py`

The reference file changed. Copy `docs/steps/step-h-page-guard.py` to
`persona/page_guard.py` again, word for word. After your commit both commands must print
`6115516433669d64d42937c8254235ea6dacb73c`:

```
git rev-parse origin/step-3-brief:docs/steps/step-h-page-guard.py
git rev-parse HEAD:persona/page_guard.py
```

What changed in it, and nothing else did:

- `method_for_trace(method)`: POST, PUT, PATCH and DELETE are written as they are. Any
  other method is written as `OTHER`. A page can spell a method as it likes, so its own
  text is never stored.
- `address_for_trace(url)`: a path segment is kept only when it is a plain lowercase word
  (it matches the whole of `[a-z][a-z._~-]{0,31}`) or a version (`v` and one or two
  digits). Every other segment is written as `*`. Empty segments stay empty.
- The refused list holds `(method_for_trace(method), address_for_trace(url))`.

## 2. `scripts/page_block_check.py`

In `main`, an error that nothing else handles, raised anywhere from creating the browser
to leaving it, prints one line and returns 1:

```
The check stopped on an unexpected error: <the error's class name>.
```

The error's own text is not printed. Catch `Exception`, not `BaseException`.

## 3. Tests

Update `tests/test_page_guard.py`. Loosen nothing else.

1. `address_for_trace`, each of these exactly:

   | Address | Result |
   |---|---|
   | `https://user:pw@shop.test:8443/api/cancel/123?token=abc#frag` | `https://shop.test:8443/api/cancel/*` |
   | `https://shop.test/reset/TOKEN123` | `https://shop.test/reset/*` |
   | `https://shop.test/api/v1/cart/8f3a2b9c/items` | `https://shop.test/api/v1/cart/*/items` |
   | `https://shop.test/api/v12/x` | `https://shop.test/api/v12/x` |
   | `https://shop.test/api/v123/x` | `https://shop.test/api/*/x` |
   | `https://shop.test/Account/Orders` | `https://shop.test/*/*` |
   | `https://shop.test/a%20b/c` | `https://shop.test/*/c` |
   | `https://shop.test/` | `https://shop.test/` |
   | `https://shop.test` | `https://shop.test` |
   | `https://shop.test//double//` | `https://shop.test//double//` |
   | `https://shop.test/persona-page-block-check` | the same |
   | `https://shop.test/api/track.json` | the same |
   | `https://shop.test/` and 32 times `a` | the same |
   | `https://shop.test/` and 33 times `a` | `https://shop.test/*` |
   | `https://[bad` | an empty text |

   An address of 200 segments `word` is cut to 300 characters.
2. `method_for_trace`: POST, PUT, PATCH and DELETE give themselves. CONNECT, TRACE, an
   empty text, `post` in lowercase and a text of 5,000 characters give `OTHER`.
3. `PageGuard._handle`: POST, PUT, PATCH, DELETE and `post` in lowercase are failed and
   listed under POST, PUT, PATCH, DELETE and POST. CONNECT, an empty method, a method of
   5,000 characters and a request whose `method` raises are failed and listed as `OTHER`.
   A write to `https://shop.test/api/orders/12345?x=1` is listed with the address
   `https://shop.test/api/orders/*`.
4. The check script: with `kernel_browser` replaced by one that raises
   `RuntimeError("made-up-secret-text")`, `main` returns 1, prints
   `The check stopped on an unexpected error: RuntimeError.` and prints `made-up-secret-text`
   nowhere.

## One more limit for the pull request text

7. A refused request's row holds its host and the plain words of its path. An id or a
   token in the path is written as `*`. A host name is written as it is, and a token made
   only of lowercase letters would be kept.

## Done when

1. All three suites pass. Push to `step-h-page-block`.
2. Check these three things. If one does not hold, stop and report:
   - the two `git rev-parse` commands in section 1 print the id given there;
   - `git diff --stat dd12215 HEAD -- persona worker scripts/dream.py` lists
     `persona/page_guard.py` and no other file;
   - the three suites passed on the commit you pushed.
3. Run the check command from the step H brief once, exactly as written there. Report its
   printed lines and its exit code exactly. If it does not exit 0, stop and report.
4. Then run one dream, once:

   ```
   python scripts/dream.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772 --sites practicesoftwaretesting --max-jobs 1
   ```

   Report its printed lines exactly. Expected: one `account_reader` job that ends `done`,
   with a line that ends in `writes blocked <n>`. The practice store rebuilds its data
   every hour, so the events will most likely be new ones and not duplicates. If the job
   is not an `account_reader` job or does not end `done`, change nothing and report.
5. No second dream and no pull request. The planning chat checks the result next.

Phoenix handing you this brief is his word for the one check command and the one dream.

Rules 9, 10, 11 and 12 apply. Never run `scripts/set_login.py` and never read a password
from the login store. Never print keys, tokens, passwords or the browser's connection URL.
Do not touch `supabase/` or `docs/`. Do not merge any pull request.

DO NOT add new features, only fix and implement what is specified.
