# Step J follow-up: Kernel's proxy field, a stricter guard rule, then the live step

Branch: `step-j`, on top of `f6524c0`. The commit adds to pull request 25.

> Built by the planning chat as commit `888c9ea` on 12 December, after Phoenix moved the
> coding there. One difference from the text below: a proxy with an id or a name is named
> `proxy (selected)`, a name fails like an id, and `direct` and `none` are never named.
> The live step in section 4 has not been run.

## Why

The review of `f6524c0` passed: three suites here (413, 71, 32), the trait script end to
end against a made-up endpoint, its real labels and traits accepted by the real database
functions in a rolled-back transaction, and 24 of 24 planted faults caught. Two things
change before the live step, both raised in your report.

1. **The proxy rule in the brief was wrong.** Kernel's kit (0.160.0) types the reply's
   `proxy` as the resolved proxy configuration with `id`, `mode` and `name`, and says
   `direct` forces no proxy while `default` means Kernel's stealth proxy only for a
   browser with CAPTCHA solving on, and direct egress otherwise. So a browser with no
   proxy can come back with a `proxy` object. Refusing every object would stop every job.
2. **A read whose page block is not in place at the end keeps nothing, whatever state it
   ended in.** Today a walk that ends `blocked` with a lost block keeps its events.

## 1. `persona/browser.py`

A reply's `proxy` (an object or a dict) is accepted only in these cases:

- it is None;
- its `id` is None and its `mode` is None or `direct`;
- its `id` is None, its `mode` is `default`, and the same reply shows `captcha_solver`
  with `enabled` false and `stealth` false.

Anything else fails the check: an `id`, any other mode, a mode that is not text. This
holds for `_restricted` and for the check on the unrestricted browser. `proxy_id` must
still be None in both. Nothing new is passed when a browser is created.

When a check fails, the error names what was not confirmed, and nothing else from the
reply: one of `stealth`, `proxy_id`, `proxy`, `challenge_handling`, `captcha_solver`,
`allowed_hosts`. For `proxy` it adds the mode as one of the words `direct`, `default`,
`none` or `other`. The dream's output line for that job shows the same words.

## 2. `persona/reading.py`

When the page block is not held at the end of the walk, the held pages are dropped, no
extractor call is made and the job returns no events, in every state. A walk that ended
`blocked` keeps its state and code. Any other walk ends `failed` with `page_block_lost`,
as today.

## 3. Tests

- The proxy cases above, as an object and as a dict, for both checks: None; `direct`;
  `default` with the solver off; `default` with the solver on; `default` with no solver
  field; an `id` with `direct`; mode `managed`; mode `5`.
- Each failing check names the right word, and for a proxy the right mode word. The text
  holds nothing else from the reply.
- A blocked walk whose block is not held: state `blocked` with its code, zero extractor
  calls, zero events, `finish_job` sent with none.
- The existing step J tests still pass. Update the ones that expected any proxy to fail.

## 4. The live step

Phoenix pasting this brief's prompt is his word for the three commands below, once each,
in this order, and only after all three suites pass on your new commit and it is pushed.

1. `python scripts/traits.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772 --tz America/Los_Angeles`
   Expected: five lines, the first `Searches read: 165, already labelled: 0`, the fourth
   starting `Published: 6 counted and`, exit 0. If it prints `Labelling failed`,
   `Not published` or `The backend refused the call`, or exits with anything but 0: do
   not run it again, skip command 2, and go on to command 3.
2. Only if command 1 exited 0:
   `python scripts/persona_page.py --user 582f389f-353a-4cdc-bd07-af3a8bfe7772`
   Do not open, read, print or commit `out/persona.html`.
3. One dream for the practice store with one job at most, with the command the README
   gives and the same user. Expected: one `account_reader` job that ends done. Whatever
   it ends with, do not run a second dream and do not clear a stop.

Add a section "Live run" at the end of pull request 25's description: the printed lines
of each command exactly, the exit codes, and how many seconds each took. Nothing else
from the run.

## Done when

1. All three suites pass on the new commit, it is pushed, and the workflow is green.
2. The description of pull request 25 has what this follow-up built, the three test
   counts, anything the brief did not cover, and the "Live run" section.
3. In chat, print only the pull request number and the three exit codes.

No second run of any command. No code change after the live step. Do not touch
`supabase/` or `docs/`. Do not merge any pull request. Never run `scripts/set_login.py`
or `scripts/clear_stop.py`. Never print keys, tokens, passwords, the browser's connection
URL or anything from Kernel's reply beyond the words named above.

DO NOT add new features, only fix and implement what is specified.
