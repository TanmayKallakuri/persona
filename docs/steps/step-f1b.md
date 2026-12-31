# Step F1 follow-up brief: a page counts when it is confirmed

This follows the review of commit `3ab8fe3` on `step-f1-reader-walk`. The code followed
the brief. All three suites pass in the planning chat too, and 30 planted faults were all
caught. The changes below close gaps in the brief that the dry run showed.

Same branch, one more commit, before the live dream. Do not open the pull request yet.

## What the dry run showed

The branch's own `run_reading` ran against a made-up store with a local Chrome in place of
the Kernel browser. The normal case was right: sign-in, hand-over, the list and three
invoice pages, 14 rows numbered 1 to 14, `done`. A page that tried to steer the reader
got nothing opened off the list. Two cases ended `done` when they should not have:

1. The session ended right after sign-in. The list page loaded on its approved address and
   was counted. Its data call was then refused and the store moved the page to sign-in.
   The guard refused that move during the `wait`, but the page stayed counted, so the job
   ended `done` with no approved page ever shown.
2. A CAPTCHA appeared after the page had loaded. The block check runs once, right after
   the load, so it saw nothing. The job ended `done`.

A `done` that is not true matters: a site that is `done` gets no second attempt.

## 1. A page counts when it is confirmed

In reader mode, in the worker:

- An approved landing no longer adds to `pages_opened`. The guard remembers that address.
- When the next `navigate`, `click` or `done` begins and the browser is still on that
  address, the guard runs the block check on the page as it now stands.
  - A block is handled as a block at a landing is today: the danger row, and the run ends
    blocked. The action that was about to begin is not run. It gets a refused trace row
    with the new reason code `page_blocked`.
  - No block: the page is counted.
- If the browser is on another address by then, or a landing was refused in between, the
  page is not counted.
- `wait` and `scroll` confirm nothing.

The trial version in the planning chat gave: normal `done` with four pages, the ended
session `failed` with `no_page_opened`, and the late CAPTCHA `blocked` with `captcha`.

## 2. The reader slot follows `models.toml`

Today the reading job always uses `reader_walk`, whatever the role names, and labels the
rows with the role's model id. A model named there would never run, and the trace would
say it had.

- The reading job takes the role's model from `models`. If it is `rule:<name>` with the
  name in `JOB_RULES`, the caller is a new object of that rule, made from the job's read
  addresses.
- Anything else ends the job `failed` with the new reason code `reader_model_not_allowed`,
  before the login is read and before any browser starts. No model works signed in until
  the network layer exists. When that changes, this refusal is the one thing to remove.
- `build_models` accepts a name from `JOB_RULES` for the `account_reader` role only.

## 3. Two sign-in tests owed from step E

In `tests_browser/test_signin_browser.py`. The planning chat said these would be in the
step F brief and left them out.

1. The typing call on a field whose page is plain `http` on the saved host answers
   `wrong_host`, and the field stays empty.
2. A form that follows its fields the way React does gets both values. Use this in the
   made-up page, once per field, and post `state`, never reading the fields:

```js
// The field follows its own value through a property on the element, and takes an input
// event as a change only when the value differs from the one it last saw.
function follow(field) {
  const own = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  let last = '';
  Object.defineProperty(field, 'value', {configurable: true,
    get() { return own.get.call(this); },
    set(text) { last = String(text); own.set.call(this, text); }});
  field.addEventListener('input', () => {
    const now = own.get.call(field);
    if (now !== last) { last = now; state[field.id] = now; }
  });
}
```

   With the filler's setter the state gets the value. With a plain `field.value = x` it
   stays empty, which is what the test is for.

## 4. Tests

In `tests_bu/`:

1. An approved landing alone leaves `pages_opened` at 0. It becomes 1 when the next
   `navigate`, the next link `click` and the next `done` begin on the same address, one
   case each.
2. A landing refused in between leaves it at 0.
3. The browser on another address when the next `navigate` begins leaves it at 0.
4. The page is a block when it is confirmed: one danger row, the run blocked, the action
   not run, its row refused with `page_blocked`, and the page not counted.
5. A `wait` and a `scroll` after the landing do not count the page.

In `tests/`:

6. The role names a model: the job ends `failed` with `reader_model_not_allowed`, the
   login store is not asked, and no browser and no worker starts.
7. The role names `rule:reader_walk`: the caller is a `ReaderWalk` made from the job's
   addresses, and the rows carry that id.
8. `build_models` refuses a job rule named for the `main` role.

In `tests_browser/`: the two tests in section 3.

## Done when

1. All three suites pass. Give the three counts.
2. Push, then stop and report. No pull request and no dream yet. The planning chat runs
   its dry run again first. The live dream then follows the step F1 brief unchanged.

Rule 9 and rule 10 apply. Do not edit `supabase/` or `docs/`. Never print keys, tokens or
passwords. Do not merge any pull request.

## Not in this follow-up

- The two points you raised for F2: a link's text in a click row, and a blocked page's
  title in a danger row. Both go into the F2 brief.
- Any change to the mapper, to the rule's walk, or to sign-in itself.

DO NOT add new features, only implement what is specified.
