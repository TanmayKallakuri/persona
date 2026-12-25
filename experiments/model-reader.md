# Experiment: a reader that asks a model what a page's parts are

Not in the pipeline. `persona/reading.py` still uses the rules reader (`persona/history.py`), which stays as the baseline.

**One model has read made-up pages, once each.** Claude Opus 5.6 read 20 pages by the author of the readers and 10 by someone else, on 24 December 2026. No other model, no real page and no real account has been tried.

**The short of it:** Claude understood 58 of the 59 purchases on these pages with every name hidden, and all 59 with names shown. The first checks kept 25 and 44 of them. The revised checks (25 December 2026) keep **50 and 58**, on the same saved replies, with nothing wrong stored. The reader in use finds 22.

## How it works

1. `persona/observe.py` turns any page into an outline: one short line for each part, in the order a person sees them. It knows no shop. It is 59 lines of page script, where the rules reader has 465.
2. The outline is filtered before anything is sent. There are two views (below).
3. `persona/understand.py` sends one prompt and one JSON schema through the gateway's `ModelCaller` and the spend guard. The model answers with part numbers: this part is the product, that one the price, that one the date. It never writes a value.
4. Code reads the values from those parts, and refuses a claim the page speaks against or does not back (below). Each refusal has a fixed reason, and the reasons are counted.
5. What is kept becomes events through the code the rules reader uses, with the same keys. The two readers cannot store one purchase twice.

A page ends as `found`, `empty`, `unsupported_layout`, `insufficient_evidence`, `model_failed` or `blocked`.

### The two views

| | Names hidden (default) | Names shown |
| --- | --- | --- |
| Sent | dates, amounts, labels and other common shop words | also the other words of the page |
| Not sent | every other word, as `[3 words]` | what the page marks as personal, mail addresses, telephone numbers, long numbers |
| A name nothing marks | cannot be sent | **is sent** |
| A product the page does not mark | kept when its line says how many, or when several lines add up to what was paid | can be kept |
| Allowed for | any provider | a private provider only. `understand()` hides the names from any other, whatever it is asked, except on made-up pages |

### Who decides what

| The model | The code |
| --- | --- |
| what the page is | every part it points at is there, and holds what it is claimed as |
| what was bought, and what is a suggestion, a cancelled order or a person | nothing says it is a person, a suggestion or cancelled, and the model did not doubt it itself |
| which price, day and count go with it | they stand in one line and one order, and no other price, day or count fits as well |
| when it cannot tell | count and price come to what the page shows, and a price that could be for one or for all is refused |

The code follows the parts the model points at. It does not look for purchases, and it asks no page for a product link, a label or a layout it knows. A product link or label still counts as evidence where there is one.

**With names hidden, a price beside a name is not enough.** Neither the model nor the code can then tell a thing from a person. One more sign is needed: the page marks it as a product, its line says how many were bought, or two lines or more add up to what was paid.

## Before and after

The same 60 saved replies through the checks of commit `1986613` and the revised ones. No model was called. The prompt, the schema, the outline and the privacy filter are unchanged, so every request would be the same.

**Names hidden**

| Metric | Previous: 20 own / 10 outside / all | Revised: 20 own / 10 outside / all |
| --- | --- | --- |
| Correct purchases stored | 25/38, 0/21, **25/59** | 30/38, 20/21, **50/59** |
| Recall | 66%, 0%, **42%** | 79%, 95%, **85%** |
| Precision | 100%, none stored, **100%** | 100%, 100%, **100%** |
| False purchases, wrong prices, wrong quantities, duplicates | 0 | 0 |
| Private texts sent | 0 | 0 |
| Private texts stored | 0 | 0 |

**Names shown** (a private provider only)

| Metric | Previous: 20 own / 10 outside / all | Revised: 20 own / 10 outside / all |
| --- | --- | --- |
| Correct purchases stored | 32/38, 12/21, **44/59** | 37/38, 21/21, **58/59** |
| Recall | 84%, 57%, **75%** | 97%, 100%, **98%** |
| Precision | 100%, 100%, **100%** | 100%, 100%, **100%** |
| False purchases, wrong prices, wrong quantities, duplicates | 0 | 0 |
| Private texts sent | 4, 3, **7** | 4, 3, **7** |
| Private texts stored | 0 | 0 |

These 30 pages were worked on with, so the right-hand column shows what was fixed. It does not show how the reader does on a page it has not seen.

### Why right answers were refused before

| Cause | Names hidden | Names shown | Now |
| --- | --- | --- | --- |
| The page had to mark a product with a link or a label the code knew | 30 | - | one of several signs |
| Any number beside a price was a doubt, a count too (`2 × $7.50`) | 3 | 12 | the count is read, and has to agree |
| A day in a row of its own did not count for the rows under it | - | 3 | it does, for a line with a count |

### What is still not stored

| Purchases | View | Why |
| --- | --- | --- |
| 8, on `timeline` (3), `bare_link_cards` (2), `sealed_marketplace` (2), `prism_records` (1) | hidden | `product_or_person`: a name and a price, no count, no mark, no lines that add up. A person's name on that line would look the same |
| 1, on `sealed_wide_rows` | hidden | Claude did not claim it. It was not sure which price it was |
| 1, the same one | shown | `one_or_all`: a bare `2` beside `$9.75`, and nothing says whether that is for one or for both |

One wrong claim of Claude's is refused in both views, as before: `pr95_unrelated_parts`, `date_in_another_part`.

**The 95% target is met with names shown and missed with names hidden.** Taking Claude's word for those 8 would give 58 of 59 (98%), and none of the 8 is a person. A model that is wrong once would then have a person's name stored for a price beside it. That was tried and left out.

## When the model is wrong

Code changed each saved reply one thing at a time, to every other part of its page, and claimed everything that was not bought and every person with every price and day. This is no model's work and says nothing of how DeepSeek, Kimi, GLM or any other does. `python scripts/compare_readers.py --wrong` prints it.

| What is wrong | Tried, hidden / shown | Something wrong stored, hidden: previous → revised | Shown: previous → revised |
| --- | --- | --- | --- |
| a part that is not there | 708 / 720 | 0 → 0 | 0 → 0 |
| another part as the price | 1,288 / 1,306 | 0 → 0 | 2 → 0 |
| another part as the date | 1,288 / 1,306 | 8 → 0 | 14 → 0 |
| another part as the quantity, or none | 1,347 / 1,366 | 66 → 0 | 156 → 0 |
| another part as the product | 1,288 / 1,306 | **0 → 4** | 18 → 9 |
| one purchase twice | 59 / 60 | 0 → 0 | 0 → 0 |
| what was not bought: suggested, wished for, cancelled | 1,436 / 1,436 | 32 → 0 | 44 → 0 |
| a person | 1,764 / 1,764 | 0 → 0 | 37 → 2 |
| every text on the page | 30 / 30 | 2 → 0 | 6 → 1 |
| **all** | 9,208 / 9,294 | **108 → 4** | **277 → 12** |

- **Another text as the product** is the one place that got worse. What comes through is a wrong text of the right line, with the right price and day: `Album download` in place of the album. None is a person.
- **A person** gets through with names shown only, on one page (`pr95_recipient`), when the model reads the name and still calls it a product.
- **Tested apart from this:** replies that are not JSON or of another shape, and a page that tells the model to report a watch. Nothing is stored from either.
- **Random claims** found a hole the list above had missed: a model that points at a whole block as the date got round the check that a day and a product stand together. The first checks had it too. It is closed, and the list now tries whole blocks. After that, 140,000 random replies with names hidden stored nothing wrong.

**What no check can know:** a person's name that nothing marks, on a line that says `Qty: 1`. With names hidden a model that claims it gets it stored. Two of the test pages of PR 95 are built that way, and the first checks refused them. A test writes this down (`test_what_no_check_can_know_is_written_down_here`).

## How large it is

| Lines of code, without comments | Before | Now |
| --- | --- | --- |
| `persona/observe.py` (the outline and the filter) | 208 | 208 |
| `persona/understand.py` (the prompt and the checks) | 267 | 370 |
| `persona/reader_trial.py`, `scripts/compare_readers.py` (the trial) | 506 | 486 |

**The checks got longer, not shorter.** The rules for how a page has to be built went: a product link or label, no number beside a price, a day in the same block. What came is the arithmetic, the count, and one rule for pages with no blocks. Each check was switched off in turn on the saved replies and the wrong answers. Lists of words that changed nothing were merged or dropped, and every check left has a test that fails without it. There is nothing in it about a shop. The simple reader and the simulated model of the trial were removed: the saved replies do their work better.

The words the checks know are English. A page in another language is read by its numbers and its layout, and more of it is refused.

## Private texts, counted apart

| | On the pages | Sent, names hidden | Sent, names shown | Claimed as a product by Claude | Stored |
| --- | --- | --- | --- | --- | --- |
| 20 own pages | 17 | 0 | 4 | 0 | 0 |
| 10 outside pages | 4 | 0 | 3 | 0 | 0 |

**An earlier version of this report was wrong here.** It said that the three names sent were all the names on the outside pages. There are four, on three pages. One stands after "Sent to", so the filter took it out. The other three stand after "Seller" (two) and "Collected by" (one), which the filter does not know. The scorer counts texts, not pages, and was right; so was the outline, which holds all four. The checks now know both phrases and refuse such a name as a product. The filter was left as it is, so that the saved replies still belong to what would be sent.

## The first read, 24 December 2026

Claude Opus 5.6 read each page once with names hidden and once with names shown. With the 10 calls of the reader in use that was 70 calls, all answered, $0.70.

| Pages | Purchases | Understood before the checks, hidden | Shown | Cost a page | Model's time, median |
| --- | --- | --- | --- | --- | --- |
| 20 by the author | 38 | 37, and 1 wrong | 38, and 1 wrong | $0.011 | 1.4 s |
| 10 by someone else | 21 | 21, none wrong | 21, none wrong | $0.012 | 1.6 to 1.9 s |

The outside pages were written with Codex from the brief in `tests/fixtures/pages_from_others`, which asks its reader not to look at the readers' code. Whether Codex had seen it is not known here. They were committed as they came (`f03e2e3`) and scored before any check was changed.

One read of 30 small, clean pages by one model does not show how steady the answers are, and real pages are far larger and messier. The author of the readers wrote the first 20 pages and their answers, so a person should check `tests/fixtures/layouts/answers.json`.

### Next: new pages by someone else

The revised reader is held by a test (`READER` in `tests/test_understand.py`) and is committed before any new page is seen. The next pages should come from someone else again, by the same brief, and hold what these do not: names on lines with a count, more sellers and gifts, prices with no word to them, other languages and currencies, and pages of 50 orders or more. They are scored once, as they come. A real read of them needs a founder's word.

### Cost

About 1,900 tokens in and 150 to 250 out a page, most of it the prompt and the schema. That is 2.6 times what had been guessed without a call. A dream of 30 such pages would cost about **$0.32**. An outline is cut at 30,000 characters, so the longest page adds about $0.03. The prompt and the schema are the same for every page and are not cached yet.

## Running it again

```
python scripts/compare_readers.py --pages             # the saved replies through the code of today: free
python scripts/compare_readers.py --wrong             # every wrong answer: free. Both take --folder others
modal run deploy/reader_trial.py                      # is the key there, and the saved replies: no model called
modal run deploy/reader_trial.py --spend 1            # real calls, at most $1: a founder's word each time
```

`deploy/reader_trial.py` is an app of its own with no schedule, and is never deployed. The key stays in the Modal secret `persona`. The day's spend total is the pipeline's own. Before each call the most it can cost is set aside, and a call that might not fit is not made, so neither the run's limit nor the day's cap is passed. That needs a provider whose replies are held to a length: today Anthropic.

Worth going on to a real account when, over three repeats: no false purchase and no private text sent with names hidden, precision of 98% or more, and at least 80% of the purchases stored. The saved replies meet each of them once with the revised checks, on pages these were worked on with. New pages by someone else have to show it, over three repeats.

## What a founder has to decide first

`AGENTS.md` wants a private provider for a person's own data. `CLAUDE.md` rule 21 and `models.toml` send it to Anthropic, which `persona/models.py` lists as not private. Until that is settled, this reader sends a real page only with names hidden, whoever the provider is.

The choice now has a price that can be seen: 50 of 59 purchases with names hidden, which any provider may be sent, and 58 of 59 with names shown, which only a private one may. Of the providers in `persona/models.py` that is Tinfoil. No model there has read these pages yet. What is stored afterwards is another matter: the trait maker is sent the names of purchases, as it is today.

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
