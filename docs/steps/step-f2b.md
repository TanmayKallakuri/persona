# Step F2 follow-up: read the real page shape, and four fixes

Continue on the branch `step-f2-extractor`, on top of `957aca7`. Everything in
`docs/steps/step-f2.md` stands except what this file changes.

## Why

The planning chat ran the branch's reading job against a local copy of the store. Two
things would have made the live dream end `done` with no events, and neither is in the
code you were asked to write wrongly:

1. **The rule goes blind after its fourth turn.** From its fifth step Browser Use 0.13.14
   adds a note of its own (`PLANNING NUDGE: ...`) as a second user message after the state
   message, every turn. `_last_user_text` then reads the note, finds no `<browser_state>`,
   and the rule no longer knows which page it is on. In F1 nobody saw it, because the links
   were already queued. In F2 it means only the first order page is read.
2. **The brief's fixture was not shaped like the real page.** On the practice store's
   invoice page the invoice number, date, total, address and payment details are values of
   read-only `<input>` fields, which `innerText` leaves out. Each product row has a line
   break inside its name cell, so `innerText` puts the name and the price on two lines.
   With `innerText` alone there is no date on the page and no item passes rule 4.

It also closes the two things you found in rule 4, and one end state that said `done` when
it should not.

## Before you start

- Files on the briefs branch, read with
  `git show origin/step-3-brief:docs/steps/<name>`. Copy them byte for byte and check the
  SHA-256 of each copy:

  | Briefs branch file | Goes to | SHA-256 |
  |---|---|---|
  | `step-f2b-read-page.js` | section 2 | `df365985f9365ad431906cc33c41fab6af569cfce4bb8dd2b4a7a2b0d073eee7` |
  | `step-f2b-invoice-page.html` | `tests/fixtures/invoice_page.html` | `e0e6e57940b16cba735dd3d7089551b1423a37b6ebb1508a1b5e4dc6bfd4bcaa` |
  | `step-f2b-invoice-page-hostile.html` | `tests/fixtures/invoice_page_hostile.html` | `21395725c2a3dc5910df3b60ecb0df3169e224fbfce29743cba95f0acf8fb594` |
  | `step-f2b-invoice-page.txt` | replaces `tests/fixtures/invoice_page.txt` | `7d95ef1f8edfa1f181c31dc8508349ee57be008c30dd1ce2a526791a92178993` |
  | `step-f2b-invoice-page-hostile.txt` | replaces `tests/fixtures/invoice_page_hostile.txt` | `64ba84de1c2640864f6800884061a06e444d5555b5046a1b21428ea16c279596` |

- Add the two `.html` fixtures to `.gitattributes` as `-text`, like the others.
- Do not touch `supabase/`, `docs/`, `persona/signin.py`, `persona/login_store.py`,
  `scripts/set_login.py`, the system message or the reply schema in `persona/extract.py`,
  or `scripts/extract_check.py`. No backend change is needed.

## 1. The rule reads Browser Use's state message

Browser Use sends the system message, then the state message, then its own notes as
further user messages (`MessageHistory.get_messages`). The state message is the first
message whose role is `user`.

In `persona/rules.py`, `_last_user_text` becomes the text of the **first** message whose
role is `user`, and is renamed to say so. Nothing else in the rule changes. A later user
message is never read, whatever it holds.

## 2. The page read

### The script

Put the text of `step-f2b-read-page.js`, word for word, in a new module
`persona/page_read.py` as `READ_PAGE_JS`. The module imports nothing from Browser Use, so
the worker and `tests_browser` both use the same text. It replaces `_TEXT_JS`.

The script is read-only. It returns an object with three parts:

- `text`: three blocks joined by newlines and cut to 30,000 characters.
  1. One line for each read-only or disabled field that is shown and holds a value, as
     `label: value`, or the value alone when the field has no label. Only `textarea` and
     `input` of type `text`, `date`, `datetime-local` or `number`. A field is skipped when
     its label, id, name or autocomplete matches
     `card|cvv|cvc|iban|account.?num|routing|passw|secret|token|code`. At most 100 fields.
  2. One line for each table row that is shown: its cells, each with its whitespace made
     one space and trimmed, empty cells left out, joined by tabs. At most 300 rows.
  3. `document.body.innerText`, as today.
- `fields` and `rows`: how many lines blocks 1 and 2 hold.

An editable field, a password field and a hidden field are never read.

### The guard

- The call's value must be an object whose `text` is a string. Anything else is an empty
  text, which is `page_not_taken` as today. The text is cut to 30,000 characters again in
  Python.
- `fields` is used when it is a whole number from 0 to 100 and `rows` when it is a whole
  number from 0 to 300. Otherwise the number is 0. A boolean is not a whole number.
- An allowed `extract` row's arguments are `query` as today, plus `chars` (the length of
  the text that was given), `fields` and `rows`. Three numbers and nothing from the page.
  A refused `extract` row is as today.
- The text is still written nowhere in the worker.

## 3. Rule 4 of section 5, tightened

An item is kept when all of these hold on one line of the page:

- its `name`, cleaned, equals a whole cell, compared without regard to case, **and that
  cell holds at least one letter** (`str.isalpha()` is true for one of its characters);
- its `price`, with all whitespace removed, is found inside another cell of that same
  line, compared the same way, **and that cell, with all whitespace removed, looks like a
  price**: the whole of it matches `[^0-9]{0,4}[0-9](?:[0-9.,']*[0-9])?[^0-9]{0,4}`.

The price stored is the first other cell on the line that passes both price checks. The
rest of section 5 stands.

With `tests/fixtures/invoice_page.txt` (new) at
`https://store.review-check.example/account/invoices/01JINV0001`:

| Reply item (`name` / `price`) | Result |
|---|---|
| `Combination Pliers` / `$14.15` | kept, key `01JINV0001:530a2de2bd2df0f8`, price stored `$14.15` |
| `Claw Hammer with Shock Reduction Grip` / `$13.41` | kept, key `01JINV0001:32571415f629d2f9`, price stored `$13.41` |
| `Thor Hammer` / `$ 11.14` | kept, key `01JINV0001:280ebfcc64436728`, price stored `$11.14` |
| `Product` / `Price` | dropped: the heading row, its price cell has no digit |
| `Quantity` / `Total` | dropped, the same way |
| `$14.15` / `$14.15` | dropped: the name cell holds no letter |
| `1` / `$14.15` | dropped: the name cell holds no letter |
| `Total` / `$ 52.11` | dropped: no cell is `Total` on a line with that price |
| `Total: $ 52.11` / `$ 52.11` | dropped: a field line is one cell |
| `Street` / `98` | dropped |
| `Invoice Number` / `2026` | dropped |
| `Claw Hammer` / `$13.41` | dropped: not a whole cell |
| `Gift Card 500` / `$ 500.00` | dropped: not on the page |

The order date `2026-11-03 14:22:10`, and `2026-11-03`, are both found inside the cell
`Invoice Date: 2026-11-03 14:22:10`, and both read as 2026-11-03.

The keys and dates the F2 brief gives for both fixtures are unchanged. Only the stored
price texts lose their space.

## 4. An order page that was opened and not read

A job must not end `done` when the walk opened an order page whose text was never held.

- **Worker.** The guard keeps the different order page addresses it confirmed. The reader
  mode result gains a sixth part, `order_pages_opened`, their number. A page whose block
  check could not run is not confirmed, so it is not counted, as today.
- **Reading job.** `order_pages_opened` is read like `pages_opened`: anything that is not
  a whole number is 0. The end state rule gains one line, after the `extract_failed` line:
  if the walk ended `done`, no call failed, and `order_pages_opened` is greater than the
  number of pages held, the job is `failed` with the new reason code `order_page_not_read`.
  Events are stored as in every case.
- Add `order_page_not_read` to `REASON_CODES`. No new count.

## 5. Tests

Update the tests that read the old fixture text. Loosen nothing else.

`tests`:

1. Replace `test_it_reads_only_the_browser_state_of_the_last_user_message`: the messages
   are a system message, a user message with the real state, an assistant message, and a
   last user message that itself holds a `<browser_state>` block with another current tab
   and planted `href=` values. The rule acts on the first user message only.
2. A walk of one list page and three order pages where every turn from the fifth has a
   second user message `PLANNING NUDGE: You have taken 5 steps without creating a plan.`
   after the state message. The actions are: wait, navigate, then wait, extract, navigate
   for each order page, with `done` in place of the last navigate.
3. Rule 4: every row of the table in section 3, and both forms of the order date.
4. The hostile fixture (new) at `.../01JINV0002`: a careful reply gives the two keys the
   F2 brief names, dated 2026-11-19. A reply that also offers `Gift Card 500` and the date
   `2031-01-01` gives no events. The same reply with the date `2026-11-19` gives the two.
5. End state: the walk `done`, three order pages opened, two held, both calls worked:
   `failed` with `order_page_not_read`, and the events of the two pages are in the result.
   The same with one call failed: `extract_failed`. Three opened and three held: `done`.
   The walk `blocked`: stays `blocked`. `order_pages_opened` missing, a boolean or a text:
   read as 0.

`tests_bu`:

6. Browser Use's own order: on a real reader `Agent`'s message manager, set the state
   message, add a note with `_add_context_message`, take `get_messages()` and serialize it
   the way `GatewayChat.ainvoke` does. The list is system, state, note, and the rule's
   reply to it is the walk's action for that state, not `done`.
7. The guard takes the object: the text is posted to `/page`, and the allowed row's
   arguments are `query`, `chars`, `fields` and `rows`. A value that is not an object, or
   whose `text` is not a string, is `page_not_taken`. `fields` of 101, of -1, of `true`
   and of `"9"` are each recorded as 0, and the same for `rows` with 301.
8. `order_pages_opened`: three order pages confirmed gives 3, the same order page
   confirmed twice counts once, the list page is not counted, and a page whose block
   check could not run is not counted. It is in the reader mode result.

`tests_browser` (real Chrome, `page.set_content`, then evaluate `READ_PAGE_JS`):

9. `invoice_page.html` gives exactly the text of `invoice_page.txt`, with `fields` 9 and
   `rows` 4. `invoice_page_hostile.html` gives exactly `invoice_page_hostile.txt`, with
   `fields` 9 and `rows` 3. Neither text holds `wrench` (an editable search box),
   `do-not-read-1` (a hidden field), `1122AB` (a field labelled Postal code) or
   `0987654321` (a field labelled Account Number).
   If a text differs from its fixture, do not change the fixture. Stop and report which
   lines differ, by number.
10. One small page each, nothing of the field's value in the text and `fields` 0: a
    read-only password field, a hidden input, an editable text field, a read-only field
    with `display: none`, one with `visibility: hidden`, one labelled
    `Credit Card Number`, one with `autocomplete="one-time-code"`, a disabled checkbox.
11. A disabled field with `aria-label="Order date"` and the value `2026-11-03` gives the
    line `Order date: 2026-11-03`. A table row whose cell holds a `<br>` gives one line of
    tab-separated cells. A row with `display: none` is left out. A page of 40,000
    characters gives a text of 30,000.

## Limits to carry in the pull request text

1. A product line whose name cell holds more than the name (a discount badge, a rental
   note), or whose price cell holds two prices, is dropped unless the model copies the
   name cell whole.
2. A model that gives the quantity as the price gets the quantity cell stored as the price
   text.
3. A label and a money value that sit in two cells of one table row (a `Total` row inside
   a table) can be kept if the model offers it as an item.
4. The skip list also skips harmless fields, such as a postal code.
5. A page read before its data arrived gives a short text. The `extract` row's numbers
   show it. Nothing else does.

## Done when

1. All three suites pass.
2. Push to `step-f2-extractor`, then stop and report: the three test counts, and anything
   in this brief that did not fit the code. No pull request, no `extract_check.py` and no
   dream. The planning chat runs its dry run against the branch first.
3. Steps 3 to 5 of the F2 brief follow on Phoenix's word, as written there.

Rule 9 and rule 10 apply. Never run `scripts/set_login.py` and never read a password from
the login store. Never print keys, tokens or passwords. Do not merge any pull request.

DO NOT add new features, only fix and implement what is specified.
