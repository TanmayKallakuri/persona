# Persona plan, 11 December 2026

The plan is to fix the faults the outside review found, move sign-in onto Kernel with its evasion switched off, bring data in through official exports and eBay's API before any real-site browser reading, and get the pipeline off the laptop. Almost all of it is free. The one bill in sight is Kernel at $30 a month.

This merges two documents: the research report (`docs/planning/research/Persona buy or build services.md`) and the outside engineering review (`docs/planning/reviews/2026-12-11-engineering-review.md`). The review's code claims were all checked against main and hold. The research rests on vendors' documentation read on 10 and 11 December; no service was tried and no vendor was contacted.

**Rule from Phoenix, 11 December:** Persona only buys services that can be bought directly. Nothing in this plan depends on a sales call, an application or a question to a vendor. Where a vendor's documentation leaves something open, it gets settled by testing.

## Where things stand

- Proven live: a signed-in, read-only read of a practice store with the host allowlist and the write block on; the Amazon search export loaded (167 searches); the first persona stored (35 traits, each with its events).
- Limits: one laptop, one user, one founder's own data. No real retailer has been read through the browser.

## Decisions for Phoenix and Sidd

| # | Decision | What the review and the research say | Until it is decided |
|---|---|---|---|
| 1 | The first way in for data | Both say official exports and APIs first, browser reading second. Trade press reports, not verified at the source, say Amazon blocked another company's agent in September 2026 for not identifying itself, storing customers' logins and reading order history. | Export parsers and the eBay reader get built. No real-site browser run. |
| 2 | The sign-in promise | A code sent by SMS or email always needs the user, at every vendor looked at. "Gives the login once, then takes no part" holds only if the first sign-in, code included, happens while the user is present at onboarding and the session is kept afterwards. | Sign-in work assumes that shape. |
| 3 | Kernel's built-in anti-detection | Kernel's sign-in service turns a CAPTCHA solver and a proxy on by default. Both can be turned off, though the exact setting is not confirmed. Every Kernel browser, including the ones Persona runs today, also carries anti-detection settings with no documented off switch. Whether that fits rule 3 is the founders' reading to make. | Solver and proxy stay off. The rest is settled by testing on the practice store, not by asking Kernel. |
| 4 | Sensitive activity | The review proposes one opt-in, "Use my full history", that brings health, money, religion and similar activity into the persona. Today those searches are kept out of subjects and brands only. A privacy lawyer should confirm what consent has to look like before any outsider's data. | Sensitive searches stay out, and the code is made consistent with that. |
| 5 | Encryption | The review wants it before a pilot. The research's pick is AWS KMS at about $1 a month; commercial vaults start near $995 a month. It was parked on 10 December. | Parked for founder testing. Required before any outsider. |
| 6 | Knot | The one paid data feed worth a trial: item-level orders from Amazon, Walmart, Target, DoorDash, Uber Eats and others. Access goes through its sales team and no price is published. It also needs the user present to link each store. | Decided on 11 December: out. It cannot be bought without going through its sales team, and the one alternative with a free tier, Storelink, also starts with a contact form. |
| 7 | Logins on the iPhone | An app cannot pull logins from the iPhone's password manager in bulk. It can receive one saved login per tap and Face ID. | The iOS design assumes one tap per site. |

**Decided on 12 December (Phoenix).** Decision 2: the user signs in once, during the welcome, and as much as possible is collected then; dreaming asks the user for nothing. He wanted text-message access for login codes: an iPhone app cannot read text messages, so a code sent by SMS can only be entered while the user is present at the welcome. Decision 3: by stealth he means that the agent does not bother the user. He is not asking for the agent to be hidden from sites. Rule 3 stays as written: Kernel's solver, proxy and stealth mode stay off, and a block stops the site. Kernel's built-in settings with no off switch stay a known limit. The same day: iPhone only for now. Android is out of every design until he says otherwise.

**Decided on 12 December, evening (Phoenix).** Decision 1: Persona never asks a user for an export. What it knows about a user comes from what the agent reads inside the user's own account after the one sign-in at the welcome. Step 4 below is out of the product: no export parser is built, and his own Amazon orders export, when it arrives, is only an answer key for grading what the agent read on his account. This makes the signed-in browser read the only way in, and it has been proven on the practice store alone. Step O (pull request 33, merged on 13 December) makes the persona from the purchases the reader stores. Its database change and step N's were applied on 13 December. Step P (pull request 34, a draft stacked on 32, reviewed twice by Claude Code, second verdict "merge") is the iPhone app's shell: sign-in by emailed code, the sites, the dream, delete everything. It was merged on 13 December with the model test ground (pull request 35). The three models were compared on our own jobs on 12 December: `deepseek-v4-1-flash` stays in the mapper, the extractor and the labels, and the main slot stays on its rule. It runs in Expo Go, which needs no Mac and no paid Apple account; the $99 program comes in with TestFlight or Sign in with Apple.

## Order of work

**Status, 12 December.** Step 2, the fixes from the review, is done: built, run live and merged as step J (pull requests 25 and 24, main at `8b77091`). Step 1, the Supabase keys, is done: the three functions use the new secret key only, pull request 26 is merged (main at `7ab05bc`), and the two legacy keys were turned off in the dashboard on 12 December. One key for each function was dropped from the step: every function is handed every key, so it would protect nothing. The dashboard says a disabled key stays valid as a JWT, so rotating the JWT secret belongs with step 7. Step 6 has a first part done: sittings, merged as step K (pull request 27, main at `8db0841`), applied and published. The rest of step 6 is not started. Step 3 has its first half built as step L (pull request 29, merged on 12 December, main at `93ec2e8`): connections, the welcome sign-in and kept sessions in Kernel profiles, run live on the practice store; Kernel's own sign-in service is not started and waits on a founders' call, see Not confirmed. Step 4 has its eBay part built as step M (pull request 30, merged on 12 December) and never run against eBay: Phoenix parked eBay the same day, because eBay keeps a new production keyset disabled until the app either takes its account-deletion notices or claims it keeps no eBay data, and the second is not true of an app that stores orders. The fixes from Claude Code's review of step L are pull request 31, merged on 12 December (main `e3f2eea`). Step N, the app's door, is pull request 32 (draft), reviewed twice by Claude Code: the first item of step 7 and what step 8 needs first. Its database change is not applied yet. Steps 5, 7 and 8 are not started.

1. **Supabase keys, before 31 December.** Supabase documents its old API keys as working until the end of 2026; another of its pages says early 2027. Check which keys the three functions use and move each to its own named key. Free.
2. **Fix what the review found.** None of this needs a product decision.
   - No second try after a rejected sign-in, a missing login or a lost guard, and a stop that is remembered per site across runs.
   - If the write guard drops, stop the read at once and store nothing from that job.
   - Refuse a model reply that covers too few searches; publish counted and labelled traits together or not at all; label in parallel chunks with a cache and no silent cut at 400.
   - The check page says only what is true about sensitive searches, and shows no "$" without a currency.
   - Same-name lines on one order stay separate; the importer keeps a valid row that follows a bad one; line endings are pinned; the three suites run automatically on every pull request.
   - A check in code that stealth, challenge handling and proxies are never switched on, under all three names Kernel has used.
3. **Sign-in on Kernel, in place of a home-built login store.** Kept sessions through Kernel profiles; Kernel's sign-in service with the solver off and a direct connection; proof on the practice store, then up to three sites on the free plan. Every job carries a per-user connection id, which is the review's first item. Phoenix stores the test login in Kernel himself.
4. **Data through official doors.** Amazon's order export, Uber's and DoorDash's exports, and eBay's buyer-orders API (90 days back). Needs the Amazon "Your Orders" request and the eBay keys and token.
5. **Off the laptop.** Modal's free tier as the runner, with a heartbeat and error alerts. One real run from Modal to a Kernel browser comes first.
6. **A better persona.** Try Tinfoil's decisions endpoint in place of the big labelling call; give traits validity dates; group repeated searches into one shopping session; name the price number honestly; add a second private model provider.
7. **Before any outsider's data.** User sign-in and row-level rules in Supabase; encryption; a restore drill; a lawyer on consent and on each site's terms; the independent privacy assessment the review recommends.
8. **Later.** The iOS app: Apple Developer Program at $99 a year, Expo needs no Mac, and a Live Activity lasts 8 hours at most, so the day-long dreaming view is an in-app screen. Acting: Stripe's Link agent wallet and Shopify's Shop MCP are open to a small team today; Amazon is not.

## What to pay for

| Item | Cost | When |
|---|---|---|
| Kernel Hobbyist | $30 a month | At the fourth sign-in connection or vault |
| Apple Developer Program | $99 a year | When iOS work starts |
| AWS KMS | About $1 a month | When encryption starts |
| Knot | Not known | Not bought: sold only through its sales team |

Not now: Temporal Cloud, Datadog, a hosted tracing tier, a commercial data vault, a second browser cloud. Browser Use stays on 0.13.14, because version 1.0 is a rewrite that defaults to its own model gateway and a stealth browser.

## Not confirmed

- **Kernel:** which model drives its login pages and whether it sees what the user types; whether the baseline anti-detection can be disabled. Read from Kernel's kit on 12 December and not yet run: a sign-in connection turns the solver and proxy off with `browser.captcha_solver.enabled = false` and `browser.proxy.mode = direct`; its browser settings have no host list, so rule 11 cannot hold for the browser Kernel signs in with, which is the founders' call; and Kernel keeps the login the user typed unless `save_credentials` is false.
- **Amazon:** every report comes from trade press or a vendor blog.
- **Supabase:** its two pages give different cutoff dates.
- **Knot:** out of the plan, so its open questions no longer matter.
- **Everything in the research:** read from documentation, not run.
