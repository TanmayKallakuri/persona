"""The model test ground: the same made-up work for each candidate model.

    python scripts/compare_models.py
    python scripts/compare_models.py --models kimi-k3-1-pro,glm-5-3 --jobs extractor,labeller
    python scripts/compare_models.py --jobs mapper --sites lambdatest-playground
    python scripts/compare_models.py --jobs screen --screen-sites practicesoftwaretesting,bestbuy

With no --models it takes every model models.toml lists. Each candidate does up to four
jobs: the extractor on made-up order pages, the trait maker's labels on made-up searches
and purchases, the main slot's pick of the next job in made-up dreams, and the site mapper,
signed out, on a practice store. The first two are marked against written answers. In the
made-up dreams there is always work left, so a job picked is right and a stop is not. The
mapper's run is counted, not marked.

A fifth job is run only when it is named: screen (persona/screen.py). Each candidate does
one small job on a shop's public pages twice, once from a picture of the page and once
from its text, signed out and read-only. A shop that blocks is not gone back to.

Every model call goes through the spend guard. Nothing is stored: no event, no trace, no
site record, no label. It reads no user's data. It prints counts, never a page's text or
an item's words.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone

from persona import compare
from persona.config import ConfigError, load_config
from persona.dream import ask_main_slot, build_candidates
from persona.extract import ROLE as EXTRACTOR
from persona.extract import extract_page
from persona.gateway import caller_for
from persona.mapping import ROLE as MAPPER
from persona.mapping import SITES, run_mapping
from persona.models import ModelsError, load_models
from persona.screen import PRACTICE_SITES, WAYS, kernel_screen_on_headless, run_screen
from persona.screen import SITES as SCREEN_SITES
from persona.spend import SpendCapReached, SpendFileError, SpendGuard
from persona.traits import ROLE as LABELLER
from persona.traits import label_items

JOBS = ("extractor", "labeller", "orchestrator", "mapper")
# Run only when named: it opens a browser for every candidate, site and way.
NAMED_JOBS = ("screen",)
MAIN = "main"
# The practice stores the mapper is sent to when none is named.
DEFAULT_SITES = ("lambdatest-playground", "automationexercise")


def names(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def table(title: str, header: tuple, rows: list[tuple]) -> None:
    print()
    print(title)
    cells = [tuple(str(cell) for cell in row) for row in (header, *rows)]
    widths = [max(len(row[column]) for row in cells) for column in range(len(header))]
    for row in cells:
        print("  " + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def run_extractor(guard, model, caller, today, repeat: int) -> tuple:
    right = failed = tokens_in = tokens_out = 0
    cost = seconds = 0.0
    calls = 0
    for page in compare.PAGES:
        text = page.text()
        for _ in range(repeat):
            call = extract_page(guard, model, caller, page.address, text, today)
            calls += 1
            if call.cap_reached:
                guard.check()  # raises: the cap was reached, so the rest is not run
            right += compare.page_right(call, page)
            failed += call.code is not None
            tokens_in, tokens_out = tokens_in + call.tokens_in, tokens_out + call.tokens_out
            cost, seconds = cost + call.cost_usd, seconds + call.latency_ms / 1000
    return (
        model.id, f"{right}/{calls}", failed, f"{tokens_in}/{tokens_out}", f"${cost:.4f}",
        f"{seconds:.0f}",
    )  # fmt: skip


def run_labeller(guard, model, caller, gold: list[dict], repeat: int) -> tuple:
    items = [{"words": item["words"], "kind": item["kind"]} for item in gold]
    total = compare.LabelScore()
    failed = tokens_in = tokens_out = 0
    cost = seconds = 0.0
    for _ in range(repeat):
        started = time.monotonic()
        call = label_items(guard, model, caller, items)
        seconds += time.monotonic() - started
        tokens_in, tokens_out = tokens_in + call.tokens_in, tokens_out + call.tokens_out
        cost += call.cost_usd
        if call.code is not None:
            failed += 1
            continue
        score = compare.score_labels(call.labels, gold)
        for name in vars(total):
            setattr(total, name, getattr(total, name) + getattr(score, name))
    return (
        model.id, f"{repeat - failed}/{repeat}", f"{total.labelled}/{total.items}",
        f"{total.sensitive_right}/{total.items}", f"{total.brands_right}/{total.brands}",
        f"{total.pairs_together}/{total.pairs}", total.mixed, f"{tokens_in}/{tokens_out}",
        f"${cost:.4f}", f"{seconds:.0f}",
    )  # fmt: skip


def run_orchestrator(guard, model, caller, repeat: int) -> tuple:
    chose = stopped = fell_back = first = calls = 0
    seconds = 0.0
    spent = guard.total_today()
    for dream in compare.DREAMS:
        candidates = build_candidates(dream)
        for _ in range(repeat):
            started = time.monotonic()
            candidate, fallback = ask_main_slot(guard, model, caller, candidates, dream)
            seconds += time.monotonic() - started
            calls += 1
            if fallback:
                fell_back += 1  # the reply was not a pick, or the call failed
            elif candidate is None:
                stopped += 1
            else:
                chose += 1
                first += candidate is candidates[0]
    return (
        model.id, f"{chose}/{calls}", stopped, fell_back, first,
        f"${guard.total_today() - spent:.4f}", f"{seconds:.0f}",
    )  # fmt: skip


def run_mapper(config, guard, models, site: str) -> tuple:
    started = time.monotonic()
    job = run_mapping(config, guard, models, site)
    seconds = time.monotonic() - started
    counts = job.counts
    state = job.state if job.reason_code is None else f"{job.state} ({job.reason_code})"
    return (
        models.model_for(MAPPER).id, site, state, "yes" if job.site_record else "no",
        counts["steps"], counts["refused_steps"], counts["model_calls"], counts["model_timeouts"],
        f"{counts['tokens_in']}/{counts['tokens_out']}", f"${counts['cost_usd']:.4f}",
        f"{seconds:.0f}",
    )  # fmt: skip


def run_screen_job(config, guard, by_model: dict, sites: list[str], ways: list[str]) -> list[tuple]:
    """Every candidate on every site in every way. A site that blocked once is left alone
    for the rest of the run."""
    rows, blocked = [], set()
    for site in sites:
        for model_id, models in by_model.items():
            model = models.model_for(MAPPER)
            caller = caller_for(models.provider_for(MAPPER), config)
            for way in ways:
                if site in blocked:
                    rows.append((model_id, site, way, "not run: the site blocked", *("-",) * 8))
                    continue
                run = run_screen(config.kernel_api_key, guard, model, caller, site, way)
                if run.blocked:
                    blocked.add(site)
                rows.append((
                    model_id, site, way, run.end, run.steps, run.clicks, run.refused, run.bad_replies,
                    run.model_calls, f"{run.tokens_in}/{run.tokens_out}", f"${run.cost_usd:.4f}",
                    f"{run.seconds:.0f}",
                ))  # fmt: skip
                print(f"Done with the screen test: {model_id} on {site}, by {way}: {run.end}", flush=True)
    return rows


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--models", default="", help="model ids from models.toml, with commas")
    parser.add_argument("--jobs", default=",".join(JOBS), help=f"of {', '.join(JOBS)}")
    parser.add_argument("--sites", default=",".join(DEFAULT_SITES), help="practice stores for the mapper")
    parser.add_argument("--repeat", type=int, default=2, help="calls for each page, the label set and each dream")
    parser.add_argument(
        "--screen-sites", default=",".join(PRACTICE_SITES), help=f"shops for the screen test, of {', '.join(SCREEN_SITES)}"
    )
    parser.add_argument("--ways", default=",".join(WAYS), help=f"how the screen test is done, of {', '.join(WAYS)}")
    args = parser.parse_args(argv)
    jobs, sites = names(args.jobs), names(args.sites)
    screen_sites, ways = names(args.screen_sites), names(args.ways)
    if not jobs or set(jobs) - set(JOBS) - set(NAMED_JOBS):
        parser.error(f"--jobs takes {', '.join(JOBS + NAMED_JOBS)}")
    if "screen" in jobs and (not screen_sites or set(screen_sites) - set(SCREEN_SITES)):
        parser.error(f"--screen-sites takes {', '.join(SCREEN_SITES)}")
    if "screen" in jobs and (not ways or set(ways) - set(WAYS)):
        parser.error(f"--ways takes {', '.join(WAYS)}")
    if "mapper" in jobs and (not sites or set(sites) - set(SITES)):
        parser.error(f"--sites takes {', '.join(sorted(SITES))}")
    if not 1 <= args.repeat <= 5:
        parser.error("--repeat takes 1 to 5")

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        chosen = names(args.models) or compare.candidates(load_models())
        by_model = {model_id: compare.models_for(model_id) for model_id in chosen}
        # Read only when it is used: where the tests' files are not (the Modal image), the
        # jobs that need none of them still run.
        gold = compare.load_label_set() if "labeller" in jobs else []
    except (ModelsError, ValueError) as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1

    guard = SpendGuard(cap_usd=config.daily_cap_usd)
    print(f"Models: {', '.join(by_model)}. Nothing is stored.")
    today = datetime.now(timezone.utc).date()
    extractor_rows, labeller_rows, orchestrator_rows, mapper_rows, screen_rows = [], [], [], [], []
    stopped = None
    try:
        for model_id, models in by_model.items():
            if "extractor" in jobs:
                guard.check()
                caller = caller_for(models.provider_for(EXTRACTOR), config)
                extractor_rows.append(
                    run_extractor(guard, models.model_for(EXTRACTOR), caller, today, args.repeat)
                )
            if "labeller" in jobs:
                guard.check()
                caller = caller_for(models.provider_for(LABELLER), config)
                labeller_rows.append(
                    run_labeller(guard, models.model_for(LABELLER), caller, gold, args.repeat)
                )
            if "orchestrator" in jobs:
                guard.check()
                caller = caller_for(models.provider_for(MAIN), config)
                orchestrator_rows.append(
                    run_orchestrator(guard, models.model_for(MAIN), caller, args.repeat)
                )
            if set(jobs) - {"mapper", "screen"}:
                print(f"Done with the made-up work: {model_id}", flush=True)
        if "mapper" in jobs:
            for site in sites:
                for model_id, models in by_model.items():
                    guard.check()  # no browser is started when model calls would be refused
                    mapper_rows.append(run_mapper(config, guard, models, site))
                    print(f"Done with the mapper: {model_id} on {site}", flush=True)
        if "screen" in jobs:
            guard.check()
            print(f"Kernel's own screen controls on a headless browser: {kernel_screen_on_headless(config.kernel_api_key)}")
            screen_rows = run_screen_job(config, guard, by_model, screen_sites, ways)
    except (SpendCapReached, SpendFileError) as error:
        stopped = str(error)
    except ModelsError as error:
        stopped = f"Models error: {error}"

    if extractor_rows:
        table(
            f"Extractor: {len(compare.PAGES)} made-up pages, {args.repeat} calls each",
            ("model", "pages right", "calls failed", "tokens in/out", "cost", "seconds"),
            extractor_rows,
        )
    if labeller_rows:
        table(
            f"Labels: {len(gold)} made-up items, {args.repeat} calls",
            (
                "model", "calls worked", "labelled", "sensitive right", "brand right",
                "same kind together", "kinds mixed", "tokens in/out", "cost", "seconds",
            ),
            labeller_rows,
        )  # fmt: skip
    if orchestrator_rows:
        table(
            f"Main slot: {len(compare.DREAMS)} made-up dreams with work left, {args.repeat} calls each",
            ("model", "picked a job", "stopped", "not a pick", "picked the first", "cost", "seconds"),
            orchestrator_rows,
        )
    if mapper_rows:
        table(
            "Site mapper: signed out, one run for each store. Counted, not marked.",
            (
                "model", "store", "end", "record valid", "steps", "refused", "model calls",
                "timed out", "tokens in/out", "cost", "seconds",
            ),
            mapper_rows,
        )  # fmt: skip
    if screen_rows:
        table(
            "Screen test: one product's page opened and its name and price reported. Signed out, read-only.",
            (
                "model", "shop", "way", "end", "steps", "clicks", "refused", "bad replies", "model calls",
                "tokens in/out", "cost", "seconds",
            ),
            screen_rows,
        )  # fmt: skip
    print()
    try:
        print(f"Spend today: ${guard.total_today():.4f} of ${guard.cap_usd:.2f} cap")
    except SpendFileError as error:
        print(error, file=sys.stderr)
    if stopped:
        print(f"Stopped before the end: {stopped}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
