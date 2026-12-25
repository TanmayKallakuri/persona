"""Read the receipts in a user's connected Gmail, with the extractor model.

    python scripts/read_mail.py --user <uuid> [--limit 150]

Gmail marks which mails are purchases. This opens the newest of them, shows each to the
extractor (the private model set in models.toml) and stores what was bought as events.
It prints counts and what the run cost. It never prints a mail, a token or a key.

A mail is shown to the extractor once (step BN). The backend keeps the ids of the mails
this model and this reader have dealt with, and a run opens only the others. When that
list cannot be had, every mail is opened, as before the step.

    python scripts/read_mail.py --user <uuid> --dry-run

reads every listed mail and stores nothing: no event, and no mail marked as read. It
prints the same counts, so a change to the reader can be looked at on real mail first.
The model calls are made and cost what they cost.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.gateway import caller_for
from persona.google_read import google_url
from persona.mail import DEFAULT_LIMIT, READER, MailError, MailRun, mail_maker, read_purchases
from persona.models import ModelsError, load_models
from persona.spend import SpendGuard

ROLE = "extractor"
EVERY = 25


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def limit_number(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not 1 <= number <= 2000:
        raise argparse.ArgumentTypeError("must be between 1 and 2000")
    return number


def nothing_stored(url: str, token: str, body: dict) -> tuple[int, str]:
    """A dry run's stand-in for the backend: nothing is sent, and the answer is the one
    the backend gives when it had every event already."""
    events = body.get("events")
    count = len(events) if isinstance(events, list) else 0
    return 200, json.dumps({"received": count, "inserted": 0, "duplicates": count})


def main(argv: list[str] | None = None, read=read_purchases, out=print, config=None, wiring=None, store=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose mail is read")
    parser.add_argument("--limit", type=limit_number, default=DEFAULT_LIMIT, help="the most mails to open")
    parser.add_argument("--dry-run", action="store_true", help="read every listed mail and store nothing")
    args = parser.parse_args(argv)
    try:
        config = config or load_config()
        if wiring is None:
            models = load_models()
            provider = models.provider_for(ROLE)
            if not provider.private:
                print("Config error: the extractor has to be on a private provider to read mail.", file=sys.stderr)
                return 1
            wiring = (SpendGuard(cap_usd=config.daily_cap_usd), models.model_for(ROLE), caller_for(provider, config))
    except (ConfigError, ModelsError) as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    guard, model, caller = wiring

    def progress(run: MailRun) -> None:
        if run.opened and run.opened % EVERY == 0:
            out(f"... {run.opened} mails read, {run.items_kept} items so far")

    maker = mail_maker(model.id)
    known: set[str] = set()
    more: dict = {}
    if args.dry_run:
        # Every listed mail is opened, none is marked, and nothing goes to the backend.
        more = {"mark": None, "send": nothing_stored}
    else:
        store = store or DreamStore(dream_url(config.ingest_url), config.ingest_token)
        try:
            known = store.mail_known(args.user, maker)
        except DreamStoreError as error:
            out(f"The mails read before could not be asked for (the dream endpoint replied {error.status}): every mail is opened.")
        more = {"mark": lambda ids: store.mail_read(args.user, maker, ids)}

    try:
        run = read(
            google_url(config.ingest_url), config.ingest_url, config.ingest_token, args.user,
            guard, model, caller, limit=args.limit, progress=progress, known=known, **more,
        )  # fmt: skip
    except MailError as error:
        out(f"The mail was not read: {error.reason} ({error.status}).")
        return 1
    out(f"Mail read with {model.id}, reader {READER}: {run.listed} purchase mails listed, {run.known} read before and not opened, {run.opened} read.")
    out(f"Not shown to the model: {run.sign_in} about signing in, {run.unreadable} that could not be read.")
    out(f"{run.with_items} mails name something bought or given back: {run.items_kept} items kept, {run.items_dropped} dropped because the mail does not show them word for word.")
    out(f"Of the mails kept, {run.totals} show the amount paid, {run.numbered} an order number, {run.updates} say an order was sent or delivered, {run.refunds} are refunds, returns or cancellations, and {run.order_only} show an amount and name no thing.")
    if args.dry_run:
        out(f"A dry run: nothing was stored and no mail was marked as read. Model calls that failed: {run.failed_calls}.")
    else:
        out(f"{run.events_new} new events stored. Model calls that failed: {run.failed_calls}. Mails not stored: {run.not_stored}.")
    out(f"Cost of this run: ${run.cost_usd:.2f}.")
    if run.cap_reached:
        out("The day's spend cap was reached: the run stopped there.")
    if run.token_ended:
        out("Google stopped taking the access token after its hour: run it again for the rest.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
