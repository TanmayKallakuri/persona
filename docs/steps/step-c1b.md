# Step C1 follow-up: three small changes on pull request 10

One more commit on the existing branch `step-c1-tool-layer`. No new branch and no new pull
request.

## Why

In the three live runs, all four `args_not_valid` refusals were `extract`, and each was
followed at once by an allowed `extract` on the same page. Browser Use's own description of
`extract`, which the model sees in the reply schema, tells it to pass `already_collected`
when it reads more than one page. The step C1 brief refused `already_collected` unless it
was empty. That rule was the brief's mistake, and it cost a step in every run.

The trace could not confirm which argument it was, because a row refused for its arguments
records nothing. That is fixed here too.

The third change closes a gap the pull request itself listed under "Not checked".

## 1. `already_collected` is allowed, within limits

In `check_arguments`, for `extract`:

- `already_collected` may be absent, or a list of at most 100 items, each a text of at most
  500 characters. Anything else is refused with `args_not_valid`.
- When it holds at least one item, the trace row records `already_collected_count`: the
  number of items. Never the items.

## 2. A row refused for its arguments says which argument

Every row refused with `args_not_valid` records exactly `{"argument": "<name>"}` in
`args_redacted`, and nothing else:

- the argument's name, when it is one of the names `check_arguments` knows for that action;
- `unknown`, when the refusal is for an argument name it does not know;
- `arguments`, when the arguments are not an object.

Never a value, and never a name the model made up. The text shown to the model stays as it
is. Rows refused with any other code record what they record today.

## 3. A button tied to a form by its `form` attribute

In `describe_element`, `in_form` is also true when the element has a `form` attribute. A
listed button that would submit a form this way is refused with `button_in_form`.

## Tests

Made-up elements and arguments only. Add to the existing files.

1. `extract` with an `already_collected` of three items is allowed. Its row records
   `already_collected_count` 3, and no item's text appears anywhere in the trace.
2. `extract` with 101 items, with an item of 501 characters, with an item that is not text,
   and with a value that is not a list: each is refused with `args_not_valid`, and the row
   records `{"argument": "already_collected"}`.
3. Each `args_not_valid` case the tests already hold (`scroll` with `pages` 1000, `wait`
   with `seconds` 3600, `extract` with an `output_schema`, `extract` with a query of 5,000
   characters, `done` with `files_to_display` set) records its argument's name. `scroll`
   with an unknown argument records `unknown`, and the made-up name appears nowhere in the
   trace. A click with coordinates and no index records `unknown` or `index`, whichever the
   check meets first; assert the one the code gives.
4. A button named "Next" that sits in no `form` element but has a `form` attribute is
   refused with `button_in_form`. The same button with no `form` attribute is allowed.

## Live run

After every test passes, one run and no more, whatever the result:

```
python scripts/understand_site.py --site practicesoftwaretesting
```

## Done when

1. Both suites pass. Give both counts.
2. The run got reply 200 from ingest. Give the lines the script printed, without the site
   record's text.
3. The commit is pushed to `step-c1-tool-layer`, and the pull request's description has a
   short "Follow-up" section with the counts and the printed lines.

Rule 9 applies to every command that runs Persona code. Do not edit `supabase/` or `docs/`.
Never print keys or tokens. Do not merge any pull request.

DO NOT add new features, only implement what is specified.
