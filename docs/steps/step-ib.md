# Step I follow-up: parts of the week, and the page is a check view

Branch: `step-i-persona`, on top of your last commit there. If the pull request is already
open, this commit adds to it. Do the step I brief first if it is not finished.

## Why

Two things changed after the step I brief was written.

- **Nobody is shown the persona.** It is what an agent will run on, so the user does not
  have to read anything. The page stays, as a check view for the founders: what the
  persona holds, and which events are behind each line. Its wording changed to say so.
- **A subject should carry when it happens.** The backend is applied now, and `inputs`
  returns one more field on each search: `slot`, the part of the week the search fell in,
  by the clock in the user's time zone. The database also counts a sixth trait,
  `activity_by_time`.

The five slot names, and nothing else, are:
`weekday_early`, `weekday_daytime`, `weekday_evening`, `weekend_day`, `night`.
They are named by the clock. Do not call them working or not working anywhere: when a user
works is not known.

## The backend change, as a contract

| `op` | Body | Reply |
|---|---|---|
| `inputs` | `user_id`, `tz` (an IANA zone name, `UTC` when left out) | `{"searches": [{"id", "keywords", "month", "slot"}]}` |

`compute` now makes six traits. Nothing else in the contract changed.

## 1. `persona/persona_store.py`

`inputs(user_id, tz)` sends `tz` in the body beside `user_id`.

## 2. `persona/traits.py`

In `traits_from_labels`, each trait's `value` gets two more keys, for subjects and for
brands alike:

- `"slots"`: an object from slot name to the number of the group's searches in that slot.
  Only the five names above are counted. A search with no `slot`, or with any other text
  there, is counted in no slot. Slots with no search are left out.
- `"busiest_slot"`: the slot with the largest count. On a tie, the name that comes first
  in alphabetical order. When `slots` is empty, the key is left out.

Nothing else in the value, the confidence, the order or the evidence changes. The slot is
never sent to the model: `messages_for` stays as it is.

## 3. `scripts/traits.py`

Pass the `--tz` value to `inputs` as well as to `compute`. The six printed lines stay
exactly as they are.

## 4. The page

Copy `docs/steps/step-ib-persona-page.html` to `persona/templates/persona_page.html`, word
for word, in place of the earlier copy. After your commit both commands must print
`f711f90cbe5bb4b3ef14cafd6c03ee37fc2bab9b`:

```
git rev-parse origin/step-3-brief:docs/steps/step-ib-persona-page.html
git rev-parse HEAD:persona/templates/persona_page.html
```

What changed in it, and nothing else did:

- The title is `Persona check view`, the wording speaks about the user and not to them,
  and the footer says the page is for the founders and users are never shown it.
- A card for `activity_by_time`, with the five slots.
- A subject or brand card whose value has a known `busiest_slot` shows one more line,
  `Mostly ` and the slot's name.

In `README.md`, the line about the page says it is a check view for the founders.

## 5. Tests

Update the step I tests. Loosen nothing else.

`tests/`:

1. `PersonaStore.inputs("u", "America/Los_Angeles")` sends a body with exactly `op`,
   `user_id` and `tz`.
2. `traits_from_labels`:
   - three searches on one subject with the slots `night`, `night` and `weekend_day` give
     `slots` `{"night": 2, "weekend_day": 1}` and `busiest_slot` `night`;
   - two in `weekend_day` and two in `night` give `busiest_slot` `night`;
   - searches with no `slot`, with `slot` `lunch` and with `slot` `5` give `slots` `{}`
     and a value with no `busiest_slot` key;
   - a brand trait carries the two keys the same way;
   - the earlier confidence, share, order and evidence tests still pass unchanged.
3. `messages_for`: no slot name appears in the messages built from searches that have one.
4. `scripts/traits.py` with fakes: `inputs` is called with the `--tz` value.

`tests_browser/`:

1. The sample persona from the new reference file draws six counted cards, three subject
   cards and one brand card, and the page's title is `Persona check view`.
2. A subject trait whose `busiest_slot` is `weekend_day` shows the text `Mostly weekend`.
   One with no `busiest_slot`, one where it is `lunch` and one where it is an object show
   no line that starts with `Mostly`.
3. An `activity_by_time` trait whose `timezone` is
   `<img src=x onerror=window.HACKED=1>` and whose `by_slot` is a text: `window.HACKED`
   is not set, the page raised no error, and the page holds no `img` element.
4. The earlier three browser tests still pass, with six counted cards where the brief
   said five.

## One more limit for the pull request text

8. A part of the week is named by the clock in the time zone given on the command line.
   It says nothing about whether the user was working.

## Done when

1. All three suites pass. Push to `step-i-persona`.
2. Check these two things. If one does not hold, stop and say so in the pull request:
   - the two `git rev-parse` commands in section 4 print the id given there;
   - the three suites passed on the commit you pushed.
3. Put the report in the pull request description, under the step I report: what changed,
   the three test counts, anything this brief did not cover and what you did about it, and
   limit 8. Open the pull request into `main` if it is not open yet.
4. In chat, print only the pull request number.

No live run, no dream. Do not touch `supabase/` or `docs/`. Do not merge any pull request.
Never run `scripts/set_login.py` and never read a password from the login store. Never
print keys, tokens, passwords or the browser's connection URL.

DO NOT add new features, only fix and implement what is specified.
