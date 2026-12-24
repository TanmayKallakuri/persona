"""EXPERIMENTAL. The page readers side by side on made-up account pages.

    python scripts/compare_readers.py
    python scripts/compare_readers.py --pages
    python scripts/compare_readers.py --model <id from models.toml> --spend 1.00 --repeat 2

The first two call no model, need no key and cost nothing: the model's part is simulated
(persona/reader_trial.py), and every line says so. They show what the code around a model
does. They say nothing about any model.

With --model real calls are made, on the made-up pages only, through the day's spend guard.
It needs --spend, the most dollars this run may cost. A person decides on that, each time.
The pages are shown with their names hidden and with their names shown, whatever provider the
model is on: nothing on them is anyone's.

A local headless Chrome sets the pages. Nothing is stored and no user's data is read. It
prints counts, never a page's text or a reply.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from persona import reader_trial as trial
from persona.extract import ROLE
from persona.models import ModelsError, load_models
from persona.spend import SpendCapReached, SpendFileError, SpendGuard


def line(name: str, score: trial.Score, again: int, simulated: bool) -> tuple:
    def share(value: float | None) -> str:
        return "-" if value is None else f"{value:.0%}"

    about = "~" if simulated else ""
    return (
        name, share(score.precision), f"{share(score.recall)} ({score.right}/{score.expected})", score.false, score.leaks,
        f"{score.borne_out}/{score.made}", again, f"{score.status_right}/{score.pages}",
        f"{about}{score.tokens_in // score.pages}+{score.tokens_out // score.pages}" if score.tokens_in else "0",
        f"{about}${score.cost_usd / score.pages:.4f}", f"{score.seconds / score.pages * 1000:.0f} ms", score.failed,
    )  # fmt: skip


HEAD = (
    "reader", "precision", "recall", "false", "private sent", "borne out", "added by 2nd read", "status right",
    "tokens a page", "cost a page", "time a page", "failed calls",
)  # fmt: skip


def table(title: str, rows: list[tuple]) -> None:
    cells = [tuple(map(str, row)) for row in rows]
    widths = [max(len(row[column]) for row in cells) for column in range(len(cells[0]))]
    print(f"\n{title}")
    for row in cells:
        print("  " + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def real_guard(daily_cap_usd: float, spend: float, path: Path | None = None) -> SpendGuard:
    """The day's own guard and total, stopped when this run has cost what it may."""
    day = SpendGuard(cap_usd=daily_cap_usd, path=path)
    return SpendGuard(cap_usd=min(daily_cap_usd, day.total_today() + spend), path=day.path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--pages", action="store_true", help="one line for each page and reader too")
    parser.add_argument("--model", help="make real calls to this model of models.toml")
    parser.add_argument("--spend", type=float, help="with --model: the most dollars this run may cost")
    parser.add_argument("--repeat", type=int, default=1, help="with --model: how often each page is read")
    args = parser.parse_args(argv)
    if (args.model is None) != (args.spend is None):
        parser.error("--model and --spend go together: real calls cost money")

    environ = {} if args.model is None else {"PERSONA_MODEL_EXTRACTOR": args.model}
    try:
        models = load_models(environ=environ)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1
    model, caller, guard = models.model_for(ROLE), None, None
    if args.model is not None:
        from persona.config import ConfigError, load_config
        from persona.gateway import caller_for

        try:
            config = load_config()
            caller, guard = caller_for(models.provider_for(ROLE), config), real_guard(config.daily_cap_usd, args.spend)
            before = guard.total_today()
        except (ConfigError, ModelsError, SpendFileError) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1

    from playwright.sync_api import sync_playwright

    layouts = trial.load_layouts()
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as playwright:
        # A simulated call costs nothing and never touches the day's total.
        guard = guard or SpendGuard(cap_usd=1_000.0, path=Path(folder) / "spend.json")
        browser = playwright.chromium.launch(headless=True, channel="chrome")

        def evaluate(html: str, script: str) -> str:
            context = browser.new_context()
            try:
                page = context.new_page()
                page.set_content(html)
                return page.evaluate(script)["text"]
            finally:
                context.close()

        runs = [("rules", "best", False), ("plain", "best", False)]
        if caller is None:
            runs += [("model", kind, names) for kind in trial.SIMULATED for names in (False, True)]
        else:
            runs += [("model", "", False), ("model", "", True)]
        splits = {"held_out": "held out from work on the prompt", "sealed": "written after the code was frozen, and scored as it was"}
        rows, parts, each = [HEAD], {split: [HEAD] for split in splits}, []
        for reader, kind, names in runs:
            name = reader if reader != "model" else f"model, names {'shown' if names else 'hidden'}"
            real = caller is not None and reader != "plain"
            if reader != "plain":
                name += f" [{'REAL ' + model.id if real else 'simulated ' + (kind if reader == 'model' else 'copy')}]"
            try:
                reads = [
                    [trial.read_layout(reader, one, evaluate, guard, model, caller, kind or "best", names) for one in layouts]
                    for _ in range(max(2, args.repeat))
                ]
            except SpendCapReached as error:
                print(error)
                return 1
            all_reads = [result for read in reads[: args.repeat] for result in read]
            rows.append(line(name, trial.score(all_reads), trial.added_by_a_second_read(*reads[:2]), not real))
            for split, part in parts.items():
                if some := [r for r in all_reads if r.layout.split == split]:
                    part.append(line(name, trial.score(some), 0, not real))
            each += [
                (r.layout.name, name, r.status, f"{r.right()}/{len(r.layout.purchases)}", r.false(), r.leaks(),
                 ", ".join(f"{why} {n}" for why, n in sorted(r.refused.items())))
                for r in reads[0]
            ]  # fmt: skip
        browser.close()
    table(f"All {len(layouts)} made-up pages", rows)
    for split, what in splits.items():
        if len(parts[split]) > 1:
            table(f"The {sum(one.split == split for one in layouts)} {what}", [row[:6] + row[7:8] for row in parts[split]])
    if args.pages:
        table("Each page", [("page", "reader", "status", "right", "false", "private sent", "claims refused"), *sorted(each)])
    if caller is None:
        print("\nSimulated: no model was called. ~ is a guess of four characters to a token at the listed prices, without thinking.")
    else:
        print(f"\nSpent: ${guard.total_today() - before:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
