"""EXPERIMENTAL. The page readers side by side on made-up account pages.

    python scripts/compare_readers.py [--folder own|others] [--pages]
    python scripts/compare_readers.py [--folder own|others] --wrong
    python scripts/compare_readers.py [--folder own|others] --check
    python scripts/compare_readers.py --model <id from models.toml> --spend 1.00 --pages --save out/reader-run.json
    python scripts/compare_readers.py [--folder own|others] --model deepseek-v4-1-flash --spend 0.50 --pages

The first three call no model, need no key and cost nothing. The first puts the replies a model
once gave to these pages (replies.json beside them) through the code as it is now. --wrong
changes each of those replies in every way the page allows, claims what was not bought and
every person as a purchase, and counts what the checks let through (persona/reader_trial.py).
--check only says what does not fit in a folder of pages.

With --model real calls are made, on the made-up pages only, through the day's spend guard.
It needs --spend, the most dollars this run may cost. A person decides on that, each time.
The pages are shown with their names hidden and with their names shown, whatever provider the
model is on: nothing on them is anyone's.

--folder others takes the pages someone else wrote (tests/fixtures/pages_from_others). No page
is let onto the network.

A real run needs the key of that model's provider and no other setting, from .env or the
environment. When the first call fails the run stops there. --save keeps the model's replies
to the made-up pages in a file, so that they can be looked at again without paying again.

DeepSeek is no model of models.toml. It can be asked here only, once for each folder and for no
more than TRIAL_MOST_USD says. Its replies go to out/, and the file there keeps a folder from
being read a second time, also when the run was cut short.

A local headless Chrome sets the pages. No event is stored and no user's data is read. It
prints counts, never a page's text or a reply.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

from persona import reader_trial as trial
from persona.config import DEFAULT_DAILY_CAP_USD, ENV_PATH, Config, ConfigError, read_env_file
from persona.extract import ROLE
from persona import gateway
from persona.gateway import caller_for
from persona.models import Model, ModelsError, load_models
from persona.observe import OBSERVE_JS, read_page
from persona.spend import SpendFileError, SpendGuard


def line(name: str, score: trial.Score) -> tuple:
    def share(value: float | None) -> str:
        return "-" if value is None else f"{value:.0%}"

    return (
        name, f"{score.said_right}/{score.said}" if score.said else "-",
        share(score.precision), f"{share(score.recall)} ({score.right}/{score.expected})", listed(score.mistakes),
        f"{score.private}/{score.leaks}/{score.said_private}/{score.private_stored}", f"{score.borne_out}/{score.made}", f"{score.status_right}/{score.pages}",
        f"{score.tokens_in // score.pages}+{score.tokens_out // score.pages}", f"${score.cost_usd / score.pages:.4f}",
        f"{score.model_seconds / score.pages:.1f} s", score.failed,
    )  # fmt: skip


HEAD = (
    "reader", "right before checks", "precision", "recall", "stored wrong", "private on page/sent/claimed/stored", "borne out", "status right",
    "tokens a page", "cost a page", "model's time a page", "failed calls",
)  # fmt: skip


def listed(counts) -> str:
    return ", ".join(f"{what} {n}" for what, n in sorted(counts.items())) or "0"


def table(title: str, rows: list[tuple]) -> None:
    cells = [tuple(map(str, row)) for row in rows]
    widths = [max(len(row[column]) for row in cells) for column in range(len(cells[0]))]
    print(f"\n{title}")
    for row in cells:
        print("  " + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def trial_config() -> Config:
    """The providers' keys and the day's cap. The trial opens no cloud browser and no backend,
    so it asks for the settings of neither."""
    held = {**read_env_file(ENV_PATH), **{name: value.strip() for name, value in os.environ.items() if value.strip()}}
    try:
        cap = float(held.get("DAILY_CAP_USD") or DEFAULT_DAILY_CAP_USD)
    except ValueError:
        cap = -1.0
    if not math.isfinite(cap) or cap < 0:
        raise ConfigError("DAILY_CAP_USD must be a number of dollars, zero or more.")
    return Config(held.get("TINFOIL_API_KEY", ""), "", "", "", cap, held.get("ANTHROPIC_API_KEY", ""))


# The most a reply may be long in a real run, thinking included. The pipeline's own limit is
# four times this, and one such reply would have to be set aside for every call.
REPLY_TOKENS = 4_000
# The providers whose caller holds a reply to a length. Without one a run has no sure limit.
HELD_TO_A_LENGTH = ("anthropic",)
# For this trial alone, on a founder's word of 25 December 2026 (an exception to rule 21): no
# role can name it. The prices are those of tinfoil.sh/pricing on that day. main() asks for
# replies of REPLY_TOKENS at most, thinking included, and the budget ends the run at a longer one.
TRIAL_MODEL = Model("deepseek-v4-1-flash", "tinfoil", 0.60, 1.45)
TRIAL_MOST_USD = {"own": 0.50, "others": 0.20}


def real_run(config: Config, spend: float, model, path: Path | None = None) -> tuple[SpendGuard, trial.Budget]:
    """The day's own guard and total, and a budget that neither this run's limit nor the day's
    cap can be passed with."""
    if model.provider not in HELD_TO_A_LENGTH and model != TRIAL_MODEL:
        raise ModelsError(f"The provider {model.provider!r} holds no reply to a length, so a run on it has no sure limit.")
    day = SpendGuard(cap_usd=config.daily_cap_usd, path=path)
    left = max(0.0, config.daily_cap_usd - day.total_today())
    return day, trial.Budget(min(spend, left), model, REPLY_TOKENS)


def once(caller, path: Path):
    """The caller, leaving a file at path before a call goes out: a run that was cut short may
    have been charged, so it counts as the one run."""

    def call(*asked):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return caller(*asked)

    return call


def save(path: Path | None, model_id: str, replies: list[dict]) -> int:
    """Keep the replies, with the reader they were scored by."""
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": model_id, "reader": trial.version(), "replies": replies}, indent=1), encoding="utf-8")
        print(f"The replies are in {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--pages", action="store_true", help="one line for each page and reader too")
    parser.add_argument("--model", help="make real calls to this model of models.toml")
    parser.add_argument("--spend", type=float, help="with --model: the most dollars this run may cost")
    parser.add_argument("--repeat", type=int, default=1, help="with --model: how often each page is read")
    parser.add_argument("--wrong", action="store_true", help="what the checks let through of every wrong answer")
    parser.add_argument("--folder", choices=sorted(trial.FOLDERS), default="own", help="whose pages")
    parser.add_argument("--check", action="store_true", help="only say what does not fit in the folder")
    parser.add_argument("--save", type=Path, help="with --model: a file for the model's replies")
    args = parser.parse_args(argv)
    if (args.model is None) != (args.spend is None):
        parser.error("--model and --spend go together: real calls cost money")
    if args.wrong and args.model:
        parser.error("--wrong calls no model")
    on_trial = args.model == TRIAL_MODEL.id
    if on_trial:
        args.save = trial.REPO_ROOT / "out" / f"{TRIAL_MODEL.id}-{args.folder}.json"
        if args.repeat != 1 or not 0 < args.spend <= TRIAL_MOST_USD[args.folder]:
            parser.error(f"{TRIAL_MODEL.id} reads this folder once, for ${TRIAL_MOST_USD[args.folder]:.2f} at most")
        if args.save.exists():
            parser.error(f"{TRIAL_MODEL.id} has read this folder: {args.save}. Nothing was sent.")
    folder = trial.FOLDERS[args.folder]
    wrong = trial.problems(folder)
    for one in wrong:
        print(one)
    if args.check or wrong:
        print(f"{len(wrong)} things do not fit." if wrong else f"{len(trial.load_layouts(folder))} pages, and all fits.")
        return 1 if wrong else 0
    if not trial.load_layouts(folder):
        print(f"There is no page in {folder.relative_to(trial.REPO_ROOT)} yet. Its README.md says how to add one.")
        return 1
    if args.model is None and not (folder / "replies.json").exists():
        print("No model has read these pages yet, so there is nothing to put through the code.")
        return 1
    print(f"The reader: {trial.version()}")

    environ = {} if args.model is None or on_trial else {"PERSONA_MODEL_EXTRACTOR": args.model}
    try:
        models = load_models(environ=environ)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1
    model, caller, guard, budget = TRIAL_MODEL if on_trial else models.model_for(ROLE), None, None, None
    if args.model is not None:
        try:
            config = trial_config()
            if on_trial and not config.tinfoil_api_key:
                raise ConfigError("TINFOIL_API_KEY is not set.")
            caller = caller_for(models.providers[model.provider], config)
            guard, budget = real_run(config, args.spend, model)
            # The day's total holds no call that brought no reply, so there has to be room for both folders.
            if on_trial and config.daily_cap_usd - guard.total_today() < sum(TRIAL_MOST_USD.values()):
                raise ConfigError("The day's cap leaves less than this trial may cost. Nothing was sent.")
            gateway.ANTHROPIC_MAX_TOKENS = REPLY_TOKENS  # in this process only
            if on_trial:  # as Claude was asked: the same length and effort. In this process only
                gateway.TINFOIL_LIMITS = {"max_tokens": REPLY_TOKENS, "reasoning_effort": gateway.ANTHROPIC_EFFORT}
                caller = once(caller, args.save)
            caller = budget.caller(caller)
            print(f"Spent today before this run: ${guard.total_today():.4f} of ${config.daily_cap_usd:.2f}. This run may cost ${budget.limit_usd:.2f}.")
        except (ConfigError, ModelsError, SpendFileError) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1

    from playwright.sync_api import sync_playwright

    replies: list[dict] = []
    layouts = trial.load_layouts(folder)
    with tempfile.TemporaryDirectory() as scratch, sync_playwright() as playwright:
        # A replayed call costs nothing and never touches the day's total.
        guard = guard or SpendGuard(cap_usd=1_000.0, path=Path(scratch) / "spend.json")
        # The Chrome of this machine, or on a host without one the browser Playwright brings.
        browser = playwright.chromium.launch(headless=True, channel=os.environ.get("PERSONA_TRIAL_BROWSER", "chrome") or None)

        def evaluate(html: str, script: str) -> str:
            context = browser.new_context()
            context.route("**/*", lambda route: route.abort())  # a page someone wrote may ask for things
            try:
                page = context.new_page()
                page.set_content(html)
                return page.evaluate(script)["text"]
            finally:
                context.close()

        if args.wrong:
            wrong_answers(folder, layouts, evaluate)
            browser.close()
            return 0
        rows, each = [HEAD], []
        for reader, name, names in (("rules", "rules", False), ("model", "model, names hidden", False), ("model", "model, names shown", True)):
            results = []
            for one in [one for _ in range(max(1, args.repeat) if caller else 1) for one in layouts]:
                result = trial.read_layout(reader, one, evaluate, guard, model, caller or trial.replayed(folder, name, one.name), names)
                results.append(result)
                if caller is None:
                    continue
                replies.append({
                    "page": one.name, "reader": name, "status": result.status, "code": result.code, "replies": result.replies,
                    "tokens_in": result.tokens_in, "tokens_out": result.tokens_out, "cost_usd": round(result.cost_usd, 6),
                    "model_seconds": round(result.model_seconds, 2), "expected": len(one.purchases), "made": len(result.events),
                    "right": result.right(), "stored_wrong": dict(result.mistakes()), "private_sent": result.leaks(), "refused": dict(result.refused),
                })  # fmt: skip
                if budget.calls == 1 and not budget.refused and result.code == "extract_call_failed":
                    print("The first call failed, so the run stopped there. Nothing more was sent.", file=sys.stderr)
                    return 1
                if budget.refused:
                    print(f"The next call might not fit in the limit. Stopped at {name}, {one.name}: ${budget.used_usd:.4f} at most in {budget.calls} calls.")
                    return save(args.save, model.id, replies) or 1
            rows.append(line(name, trial.score(results)))
            each += [
                (r.layout.name, name, r.status, f"{r.right()}/{len(r.layout.purchases)}", listed(r.mistakes()),
                 f"{len(r.layout.private)}/{r.leaks()}/{r.said_private}/{r.private_stored()}", ", ".join(filter(None, [r.code, listed(r.refused).strip("0")])))
                for r in results
            ]  # fmt: skip
        browser.close()
    table(f"All {len(layouts)} made-up pages, {'read now by ' + model.id if caller else 'with the replies a model once gave. No model was called now'}", rows)
    if args.pages:
        table("Each page", [("page", "reader", "status", "right", "stored wrong", "private on page/sent/claimed/stored", "claims refused"), *sorted(each)])
    if caller is not None:
        print(f"\nSpent: ${budget.used_usd:.4f} in {budget.calls} calls, {sum(len(one['replies']) for one in replies)} of them answered")
        print(f"Spent today with this run: ${guard.total_today():.4f}")
        return save(args.save, model.id, replies)
    return 0


def wrong_answers(folder: Path, layouts: list[trial.Layout], evaluate) -> None:
    pages = {one.name: read_page(evaluate(one.html(), OBSERVE_JS)) for one in layouts}
    for names in (False, True):
        added: dict[str, tuple] = {}
        for one in layouts:
            reply = json.loads(trial.replayed(folder, f"model, names {'shown' if names else 'hidden'}", one.name)().choices[0].message.content)
            for kind, found in trial.fooled(pages[one.name], one, reply, names).items():
                added[kind] = tuple(a + b for a, b in zip(added.get(kind, (0, 0, Counter())), found))
        title = f"Wrong answers made by code, names {'shown' if names else 'hidden'}. They are no model's"
        table(title, [("what is wrong", "tried", "got something wrong stored", "what"), *((kind, tried, stored, listed(what)) for kind, (tried, stored, what) in added.items())])


if __name__ == "__main__":
    sys.exit(main())
