# Pages for the trial, written by someone else

Thank you for doing this. The readers have only been tried on pages by the person who wrote the readers. Yours show what they really do. Please do not look at the readers' code or the other test pages first.

## What to make

About **10 web pages**, each one an "your orders" or "purchase history" page of a shop you make up. Any layout you can think of: a table, cards, a timeline, receipts, something odd. Write them by hand or with any tool you like, but not with Claude, which is what is being tested.

Please include:

- at least 2 pages with things that were **not** bought: suggestions, a wish list, a cancelled order;
- at least 2 pages with a **person's name** on them: who it was sent to, who sold it;
- 1 page with **no orders** that says so;
- 1 page where even you cannot tell which price or date belongs to what.

**Make everything up.** Names, addresses, order numbers, all of it. Never save a page of your own account, not even with parts taken out.

## How to hand them in

1. Put each page in this folder as one file: `my_first_page.html`. Small letters, digits and `_` only. No pictures, scripts or styles from the internet: they are not loaded.
2. Add each page to `answers.json`:

```json
{
  "pages": {
    "my_first_page": {
      "about": "cards with two items each",
      "status": "found",
      "purchases": [
        ["Blue Kettle", "24.50", "2026-11-03", 1],
        ["Tea Towels, 3 pack", "9.00", "2026-11-03", 2]
      ],
      "private": ["Sam Placeholder"],
      "not_bought": ["Red Toaster"]
    }
  }
}
```

- `status`: `found` when there are purchases, `empty` when the page says there are none, `not_read` when a careful person could not tell.
- `purchases`: the name as the page shows it, the price of **one**, the day it was ordered as year-month-day (none later than 1 December 2026), and how many.
- `private`: every personal text on the page. `not_bought`: what is shown and was not bought. Leave them as `[]` when there is none.

If a purchase is there but its price for one or its day cannot be told, leave it out.

## Check them

```
python scripts/compare_readers.py --folder others --check
```

It says what does not fit and scores nothing.
