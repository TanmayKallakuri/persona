# Step 8a brief: Amazon export collector (search history)

This is step B of the skeleton plan and the first half of spec step 8. It turns the founder's
own Amazon search history, from Amazon's official data export, into `searched` events in the
database. No model, no browser, no worker.

One branch `step-8a-amazon-export` from `main`, one pull request.

## The file is personal data

The export is a real person's search history. These rules come before everything else.

- Do not open, print, `cat`, `head`, copy or move the real file, and do not read it with any
  tool of your own. The only code that reads it is the script this step builds.
- The script prints counts and statuses only. Never a keyword, an item id, a query id, a
  time or any other value from a row. Error messages name a column and give a count, never
  a value.
- Nothing from the real file goes into the repo, a test, a log or the pull request.
- Tests use made-up rows that the test writes to a temporary file. `*.csv` is git-ignored;
  commit no CSV.

## What the file looks like

`Search Queries.csv`, inside the export's zip under `Your Shopping Search/`. UTF-8 with a
byte-order mark. 64 columns. Checked on 9 December 2026 from column names, counts and value
formats only: 167 rows, every row has 64 cells, `Query ID` is unique in every row, and every
`First Search Time (GMT)` has the form `YYYY-MM-DDTHH:MM:SSZ`.

## The allow-list

The collector reads these 18 columns, by exact header name, and nothing else. A column that
is not on this list never enters an event, whatever Amazon adds later. That is how the IP
address, the session id and the device columns stay on the laptop.

| Column header | Goes to | Rule |
| --- | --- | --- |
| `Query ID` | `item_ref` | `query:` followed by the value |
| `First Search Time (GMT)` | `occurred_at` | Must match `YYYY-MM-DDTHH:MM:SSZ` |
| `Department` | `category` | Text as it is |
| `Keywords` | `payload.keywords` | Text as it is |
| `Search Type (Keyword,Visual,Browse)` | `payload.search_type` | Text as it is |
| `First Search Domain` | `payload.search_domain` | Text as it is |
| `Last search Time (GMT)` | `payload.last_search_at` | Same form as the first time, else null |
| `Clicked Any Item (Y/N)` | `payload.clicked` | Flag |
| `Added Any Item (Y/N)` | `payload.added_to_cart` | Flag |
| `Purchased Any Item (Y/N)` | `payload.purchased` | Flag |
| `Query Reformulated (Y/N)` | `payload.reformulated` | Flag |
| `Query Abandoned (Y/N)` | `payload.abandoned` | Flag |
| `Number of Clicked Items` | `payload.clicked_items` | Whole number |
| `Number of Items Added to Cart` | `payload.cart_items` | Whole number |
| `Number of Items Ordered` | `payload.ordered_items` | Whole number |
| `Maximum Purchase Price` | `payload.max_purchase_price` | Number, or null |
| `First Added Item` | `payload.first_added_item` | Text, or null |
| `First Purchased Item` | `payload.first_purchased_item` | Text, or null |

- Flag: `yes` or `no` in any letter case becomes true or false. Anything else becomes null.
- Whole number: digits only become an integer. Anything else becomes null.
- `Not Applicable`, in any letter case, and an empty cell become null.
- Every event also has `collector` `export`, `type` `searched` and `merchant` `Amazon`.
  `amount`, `currency` and `raw_ref` are null.
- The payload holds exactly the 15 keys above, always all of them.

A row is skipped, and counted under its reason, when its `Query ID` is empty, when its first
search time does not match the form, or when its `Query ID` was already seen in this file.

If the file lacks any of the 18 headers, the script stops and names the missing headers.

## What to build

- `persona/collectors/amazon_export.py`: pure functions. One turns the file's rows into
  events plus a count per skip reason. It takes the parsed rows, not a path, so tests need
  no real file.
- `scripts/import_amazon_searches.py`:
  `--file <path>` takes the CSV or the export's zip. From a zip it reads the one member
  whose name ends in `Search Queries.csv`, in memory, and extracts nothing to disk.
  `--user <uuid>` is the owner of the events.
  Without `--send` it is a dry run. With `--send` it posts.
- Dry run prints: rows read, events built, rows skipped per reason, and
  `columns used: 18 of <n>`.
- `--send` posts batches of at most 500 events through `persona.ingest.send`, with `site`
  `amazon`, the `user_id`, and one new `run_id` per invocation. It prints the `run_id`, each
  batch's HTTP status, and the totals of `received`, `inserted` and `duplicates`. A status
  other than 200 stops the script with the status and the reply text.
- `README.md`: a short section on how to run it, with the rules above in two lines.

The module imports nothing from `worker/`, Browser Use, Kernel or Tinfoil.

The backend is ready: the `amazon` row is in `site_registry`, the user exists, and an event
of this exact shape was stored once and skipped as a duplicate the second time, in a
transaction that was rolled back.

## Tests (in `tests/`, made-up rows only)

1. A made-up row becomes the event in the table above, field for field.
2. The marker test. Build a made-up file with all 64 real headers (listed below) and put a
   unique marker text in every column that is not on the allow-list. No marker appears
   anywhere in the events.
3. `Not Applicable`, an empty cell, an odd flag and an odd number each become null.
4. The three skip reasons are counted, and a skipped row produces no event.
5. A missing allow-listed header stops with an error that names it.
6. The dry run on a made-up file prints the counts and prints none of the made-up keywords,
   item ids or query ids.
7. The zip path: a made-up zip with a `Your Shopping Search/Search Queries.csv` member gives
   the same events as the bare CSV.
8. 1,001 made-up rows are sent as three batches (500, 500, 1), with `persona.ingest.send`
   replaced by a fake.

## Done when

1. `python -m unittest discover -s tests` passes in `.venv`. Give the count.
2. Dry run on the real file. Expected: rows read 167, events built 167, skipped 0, columns
   used 18 of 64. If the numbers differ, stop and report the numbers. Do not look into the
   file to find out why.
3. `--send` on the real file: status 200, received 167, inserted 167, duplicates 0.
4. `--send` again: received 167, inserted 0, duplicates 167.
5. One pull request. In the description: the test count and the printed lines of steps 2 to
   4. Counts only.

Rule 9 applies to every command that runs Persona code. Do not edit `supabase/` or `docs/`.
Never print keys or tokens.

DO NOT add new features, only implement what is specified.

## The 64 headers, for the made-up test file

`Added Any Item (Y/N)`, `All Department (APS) or Category`,
`Amazon Business Customer (Y/N)`, `Amazon Fresh (Y/N)`, `Amazon Fresh Customer (Y/N)`,
`App Version`, `Application / Browser Name`, `Application Name`, `Browse Node`,
`Clicked Any Item (Y/N)`, `Country Code`, `Customer IP`, `Department`, `Department Count`,
`Device Category`, `Device Model`, `Device Type ID`, `First Added Item`,
`First Browse Node`, `First Consumed Item (Subscription)`, `First Purchased Item`,
`First Search Domain`, `First Search Query String`, `First Search Time (GMT)`,
`Free Units Ordered`, `Highest Number of Shopping Refinements`,
`Is First Search From External Ad`, `Is From External Link (Y/N)`, `Item Borrowed (Y/N)`,
`Items Borrowed`, `Items Consumed (Subscription)`, `Keywords`, `Language of Preference`,
`Last Browse Node`, `Last Department`, `Last search Time (GMT)`, `Maximum Purchase Price`,
`Music Subscriber (Y/N)`, `Next Query Group via Click`, `Number of Clicked Items`,
`Number of Free Items Ordered`, `Number of Items Added to Cart`, `Number of Items Ordered`,
`Number of Paid Items Ordered`, `Number of Shopping Refinements`, `Operating System Name`,
`Operating System Version`, `Paid Purchase (Y/N)`, `Paid Units Ordered`,
`Prime Customer (Y/N)`, `Purchased Any Item (Y/N)`, `Query Abandoned (Y/N)`, `Query ID`,
`Query Reformulated (Y/N)`, `Search From External Site (Y/N)`, `Search Method`,
`Search Type (Keyword,Visual,Browse)`, `Server`, `Session ID`, `Shopping Refinement`,
`Shopping Refinement Pickers`, `Site Variant`, `Units Ordered`, `User Agent Info Family`.
