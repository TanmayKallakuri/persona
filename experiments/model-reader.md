# Experiment: a reader that asks a model what a page's parts are

Not in the pipeline. `persona/reading.py` still uses the rules reader (`persona/history.py`), which stays as the baseline.

**No model has read any page yet.** Every number below comes from a simulated model. They show what the code around a model does, and nothing about how well Claude, DeepSeek, Kimi, GLM or any other model reads.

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

## Results, all simulated

`python scripts/compare_readers.py` on 20 made-up pages with 38 purchases. The answers were written by hand from the pages.

- **best** is a model that is never wrong. Its recall is the ceiling the outline and the checks leave to any model.
- **worst** is a model that claims every text as a purchase. It shows what the checks alone do not stop.

| Reader | Precision | Recall, all pages | Recall, 5 sealed pages | False purchases | Private texts sent |
| --- | --- | --- | --- | --- | --- |
| rules (baseline) | 100% | 58% | 33% | 0 | 0 |
| plain (one date, one price, one marked product) | 90% | 47% | 17% | 1 | 0 |
| model, names hidden, best | 100% | 66% | 33% | 0 | 0 |
| model, names shown, best | 100% | 84% | 50% | 0 | 4 |
| model, names hidden, worst | 91% | 55% | 33% | 1 | 0 |
| model, names shown, worst | 85% | 58% | 33% | 3 | 4 |

A second read added no event for any reader.

The **sealed** pages were written after the reader's code was committed (`233aa03`) and scored without changing it. They are the fairest pages here, and the hardest. One thing was added to the reader since: the rule above about who is shown names. The results are the same with it.

What the numbers say:

- **Names hidden is safe and hardly better than the rules.** On fresh pages its ceiling is the same.
- **Reading names is where a model can win**, and it needs a private provider. The four private texts sent are names no page marks: two from the PR 95 pages and two sellers.
- **The checks now cost more than the outline.** On the sealed pages a perfect model still loses 6 of 12 purchases: 3 to a price written with its count (`2 × $8.20`), 3 to item rows under a wide row with the date. The second is refused on purpose, because PR 95 asked that a table alone join nothing. They were left as they are: patching each one is the cycle this experiment is meant to end.
- **Some mistakes only reading can stop.** A dated, priced wish ("you added … to your wish list") passes every check. A model has to understand the sentence.

Limits of the trial: the same author wrote the pages, the answers and the readers, so a person should check `tests/fixtures/layouts/answers.json`. Made-up pages are far smaller than real ones.

### Cost and time

Simulated, at four characters to a token and the listed price of Claude Opus 5.6: about 630 tokens in and 80 out, or **$0.004 a page**. That leaves out the schema and a model's thinking. An outline is cut at 30,000 characters, so a very long real page could cost about $0.03. A dream of 30 such pages would then cost up to about $1. Making the outline took about 0.1 s a page, most of it opening the page. How long a model takes is not known.

## What needs a real model call

Precision, recall, abstaining, tokens, latency, cost and how steady the answers are. One command measures them, on the made-up pages only, so no personal data is involved:

```
python scripts/compare_readers.py --model claude-opus-5-6 --spend 1 --pages --save out/reader-run.json
```

It needs a founder's word because it costs money, and `ANTHROPIC_API_KEY` in `.env` and no other setting. `--spend` caps the run, and the run counts on the day's total. It stops when the first call fails. `--save` keeps the replies, so the checks can be worked on without paying again. One read of each page does not show how steady the answers are: `--repeat 3` does. An open-weight model needs only an entry in `models.toml` and a provider in `persona/models.py`; the prompt, the schema and the marking stay the same.

Worth going on to a real account when, over three repeats: no false purchase and no private text sent with names hidden, precision of 98% or more, and at least 80% of what the checks let through.

## What a founder has to decide first

`AGENTS.md` wants a private provider for a person's own data. `CLAUDE.md` rule 21 and `models.toml` send it to Anthropic, which `persona/models.py` lists as not private. Until that is settled, this reader sends a real page only with names hidden, whoever the provider is.

The choice this experiment puts numbers on: stay with names hidden and gain little, or put the extractor on a private provider and let the model read names.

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
- The pages and answers: `tests/fixtures/layouts`.
- Why answers fail: the refusal reasons, counted for each page with `--pages`.
- The marking: `persona/reader_trial.py`.

None of it holds anything of a person.
