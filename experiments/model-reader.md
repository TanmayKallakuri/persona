# Experiment: a reader that asks a model what a page's parts are

Not in the pipeline. `persona/reading.py` still uses the rules reader (`persona/history.py`), which stays as the baseline.

**One model has read made-up pages, once each.** Claude Opus 5.6 read 20 pages by the author of the readers and 10 by someone else, on 24 December 2026. No other model, no real page and no real account has been tried.

**The short of it:** on the pages by someone else the reader in use finds none of 21 purchases. Claude understands all 21, also with every name hidden. The checks behind it then refuse all 21 with names hidden, and 9 with names shown.

## How it works

1. `persona/observe.py` turns any page into an outline: one short line for each part, in the order a person sees them. It knows no shop. It is 59 lines of page script, where the rules reader has 465.
2. The outline is filtered before anything is sent. There are two views (below).
3. `persona/understand.py` sends one prompt and one JSON schema through the gateway's `ModelCaller` and the spend guard. The model answers with part numbers: this part is the product, that one the price, that one the date. It never writes a value.
4. Code reads the values from those parts, and refuses a claim the page does not bear out. Each refusal has a fixed reason, and the reasons are counted.
5. What is kept becomes events through the code the rules reader uses, with the same keys. The two readers cannot store one purchase twice.

A page ends as `found`, `empty`, `unsupported_layout`, `insufficient_evidence`, `model_failed` or `blocked`.

### The two views

| | Names hidden (default) | Names shown |
| --- | --- | --- |
| Sent | dates, amounts, labels and other common shop words | also the other words of the page |
| Not sent | every other word, as `[3 words]` | what the page marks as personal, mail addresses, telephone numbers, long numbers |
| A name nothing marks | cannot be sent | **is sent** |
| A product the page does not mark | cannot be kept: nobody could tell it from a person | can be kept |
| Allowed for | any provider | a private provider only. `understand()` hides the names from any other, whatever it is asked, except on made-up pages |

## Results on 10 pages by someone else

Written with Codex from the brief in `tests/fixtures/pages_from_others`, which asks its reader not to look at the readers' code. Whether Codex had seen it is not known here. The pages were committed as they came (`f03e2e3`) and scored once, with the readers as they were. 21 purchases. 20 calls, all answered, **$0.24**.

| Reader | Understood, before the checks | Stored | False purchases | Private texts sent | Page status right | Cost a page | Model's time, median (longest) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| rules (in use) | - | **0 of 21** | 0 | 0 | 2 of 10 | nothing: it called no model | - |
| new reader, names hidden | **21 of 21**, none wrong | **0 of 21** | 0 | 0 | 2 of 10 | $0.013 | 1.9 s (4.3) |
| new reader, names shown | **21 of 21**, none wrong | **12 of 21** | 0 | 3 | 7 of 10 | $0.011 | 1.6 s (1.8) |

- **The checks are the whole of the loss.** Names hidden: 21 times `name_was_hidden`, because no page marks its products in a way the reader knows. Names shown: 9 times `not_an_items_price`, because the price stands with its count (`2 × $7.50`, `1 at $94.00`).
- **No answer could have done much better.** Every right way to point at each purchase was tried on the checks: at most 0 of 21 pass with names hidden, and 13 with names shown.
- **What was not bought stayed out.** Suggestions, a cancelled order and the three people on the pages were set aside or left alone in both views, and the page nobody can read was left unread.
- **The three private texts** went out with names shown, which is every one on these pages. That view stays for private providers only.
- **How far it goes:** 21 of 21 still leaves room for a true rate near 87%. The pages are small and clean, and one read does not show how steady the answers are.

Once a check is changed because of these pages, they are no longer a fair test of it. The change then needs new pages by someone else.

## Results on 20 pages by the author

One read of each page by Claude Opus 5.6.

20 made-up pages with 38 purchases. The answers were written by hand from the pages. 50 calls, all answered, **$0.47**.

| Reader | Precision | Recall, all pages | Recall, 5 sealed pages | False purchases | Private texts sent | Cost a page | Model's time, median (longest) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| rules (in use) | 100% | 58% (22/38) | 33% (4/12) | 0 | 0 | $0.002 | 1.4 s (1.8) |
| new reader, names hidden | 100% | 66% (25/38) | 33% (4/12) | 0 | 0 | $0.011 | 1.4 s (3.2) |
| new reader, names shown | 100% | 84% (32/38) | 50% (6/12) | 0 | 4 | $0.011 | 1.4 s (1.9) |

The **sealed** pages were written after the reader's code was committed (`233aa03`) and scored without changing it. One thing was added to the reader since: names go to no provider that is not private. The results are the same with it.

### What Claude understood, before the checks

| | Right purchases found | Wrong ones named | On the sealed pages |
| --- | --- | --- | --- |
| names hidden | 37 of 38 | 1 | 11 of 12, none wrong |
| names shown | 38 of 38 | 1 | 12 of 12, none wrong |

- **The model is not what limits this reader. The checks are.** They dropped 12 right answers with names hidden and 6 with names shown, and stopped 1 wrong one in each view (a suggestion in the row under a past order, from PR 95).
- **Claude hardly needed the names.** With every product and person shown only as `[2 words]` it still pointed at 37 of 38 purchases, and never at a person. This was not expected: the simulated trial had suggested that a model has to read names, and so needs a private provider. For Claude on these pages it does not.
- **Where the right answers went.** Names hidden: 9 because the page does not mark the product and the model could not read it (`name_was_hidden`), 3 because the price stands with its count (`2 × $8.20`). Names shown: 3 for that count, 3 for item rows under a wide row with the date.
- **It read what no check can know.** "You added … to your wish list" was left out in both views. A simulated model that claims everything gets it stored.

### How far this goes

One read of 20 small pages by one model. It does not show how steady the answers are. The same author wrote the pages, the answers and the readers, so a person should check `tests/fixtures/layouts/answers.json`. 38 of 39 right still leaves room for a true precision near 87%. Real pages are far larger and messier.

### Next: the checks

A person decides on this first. Today a claim is refused unless the page confirms it. The proposal is to refuse it when the page speaks against it:

1. **A price with its count.** Take the amount for one from `2 × $7.50` when the sum bears it out or the page says `each`. Refuse it when it could be either.
2. **A name nothing marks.** With names hidden, keep what the model calls the product when it stands with its own price and date, and nothing marks it as a person, a suggestion or a cancelled order. This is the larger step: the check no longer proves that the text is a product, it trusts the model where the page is silent. A person's name could then be stored if the model is wrong. In the 59 claims it made with names hidden it never took a person for a product.

What is sent to a model stays as it is. Every saved reply can be put through the new checks for free. Then new pages by someone else, with more people, sellers and gifts on them, are scored once.

### Cost

About 1,900 tokens in and 150 to 250 out a page, most of it the prompt and the schema. That is 2.6 times what had been guessed without a call. A dream of 30 such pages would cost about **$0.32**. An outline is cut at 30,000 characters, so the longest page adds about $0.03. The prompt and the schema are the same for every page and are not cached yet.

## Running it again

```
python scripts/compare_readers.py --replay            # the real replies through the code of today: free (also with --folder others)
python scripts/compare_readers.py                     # simulated models: free
modal run deploy/reader_trial.py                      # is the key there, and the simulated trial: no model called
modal run deploy/reader_trial.py --spend 1            # real calls, at most $1: a founder's word each time
```

`deploy/reader_trial.py` is an app of its own with no schedule, and is never deployed. The key stays in the Modal secret `persona`. The day's spend total is the pipeline's own. Before each call the most it can cost is set aside, and a call that might not fit is not made, so neither the run's limit nor the day's cap is passed. That needs a provider whose replies are held to a length: today Anthropic.

Simulated models are still of use for the code around a model. **best** points at the answers and shows what the checks let through at most: 66% with names hidden, 84% shown, which is exactly what Claude reached. **worst** claims every text as a purchase and shows what the checks alone do not stop: 1 false purchase with names hidden, 3 with names shown.

Worth going on to a real account when, over three repeats: no false purchase and no private text sent with names hidden, precision of 98% or more, and at least 80% of what the checks let through. The pages by the author met each of them once. The pages by someone else do not: there the checks let nothing through with names hidden, so that has to change first.

## What a founder has to decide first

`AGENTS.md` wants a private provider for a person's own data. `CLAUDE.md` rule 21 and `models.toml` send it to Anthropic, which `persona/models.py` lists as not private. Until that is settled, this reader sends a real page only with names hidden, whoever the provider is.

The real read makes this less pressing for this reader than it looked: names can stay hidden from any provider, and Claude still finds the purchases. What is stored afterwards is another matter: the trait maker is sent the names of purchases, as it is today.

## Plan for one authorized account on Kernel

Nothing here has been run. Each step needs a founder's word, and the next one starts only when the one before was clean.

**Before:** the decision above; PR 95 and 96 merged; the made-up pages passed with a real model; one account whose owner agreed, signed in by its owner through the welcome; one exact history address and its hosts approved; no stop on the site.

| Step | What runs | What is printed | Go on when |
| --- | --- | --- | --- |
| 1 | The outline on a practice store, on Kernel. No model. | parts, characters, cut or not | it is made, and the page block held |
| 2 | The outline of the one real page. No model. | the same, and how many of the owner's own strings (name, street, mail address, typed in by the owner and kept in memory) are in the filtered text | that number is 0 |
| 3 | One model call, names hidden. Nothing is stored. | status, claims, kept, refused by reason, tokens, seconds, cost | the owner, looking at the page, finds no wrong purchase |
| 4 | The same page again. | how many events are new | none is |
| 5 | Steps 3 and 4 with names shown, on a private provider only. | the same | as above |

**Always on, as for any read today:** egress allowlist confirmed by Kernel's reply, no proxy, stealth or CAPTCHA solver, kept profile loaded and never written, page block set before the page opens and healthy at the end, GET only, one page, no retry, browser deleted, a cap of $0.25.

**Stop at once when:** the session is not signed in (nobody signs in again), the block is lost, the page is a block or a CAPTCHA, anything private is counted, or the cap is reached. What was read is dropped.

**Still to build for it:** `OBSERVE_JS` returns what `READ_HISTORY_JS` returns and was run over CDP with the worker's own call, so the worker needs one switch for the script and `run_reading` one dry-run branch. Neither was made here, because both touch the reader in use.

## What can be carried to another model

- The prompt and the schema: `SYSTEM_MESSAGE` and `SCHEMA` in `persona/understand.py`.
- The pages and answers: `tests/fixtures/layouts` and `tests/fixtures/pages_from_others`.
- Why answers fail: the refusal reasons, counted for each page with `--pages`.
- The marking: `persona/reader_trial.py`.

None of it holds anything of a person.
