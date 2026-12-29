"""Read the receipts in a user's connected Gmail, with the extractor model.

    python scripts/read_mail.py --user <uuid> [--limit 150]

Gmail marks which mails are purchases. This opens the newest of the last year's that were
not read before, up to the limit, shows each to the extractor (the private model set in
models.toml) and stores what was bought as events. The next run goes on with the older ones.
It prints counts and what the run cost. It never prints a mail, a token or a key.

A mail is shown to the extractor once (step BN). The backend keeps the ids of the mails
dealt with, whichever model read them, and a run opens only the others. When that list
cannot be had, no mail is opened. When the ids of this run cannot be saved, it ends as failed.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.gateway import caller_for
from persona.google_read import google_url
from persona.mail import DEFAULT_LIMIT, KINDS, MailError, MailRun, read_purchases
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


def main(argv: list[str] | None = None, read=read_purchases, out=print, config=None, wiring=None, store=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose mail is read")
    parser.add_argument("--limit", type=limit_number, default=DEFAULT_LIMIT, help="the most mails to open")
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

    store = store or DreamStore(dream_url(config.ingest_url), config.ingest_token)
    try:
        known = store.mail_known(args.user, model.id)
    except DreamStoreError as error:
        out(f"The list of the mails read before could not be had (the dream endpoint replied {error.status}). No mail was opened.")
        return 1

    try:
        run = read(
            google_url(config.ingest_url), config.ingest_url, config.ingest_token, args.user,
            guard, model, caller, limit=args.limit, progress=progress,
            known=known, mark=lambda ids: store.mail_read(args.user, model.id, ids),
        )  # fmt: skip
    except MailError as error:
        out(f"The mail was not read: {error.reason} ({error.status}).")
        return 1
    out(f"Mail read with {model.id}: {run.listed} purchase mails listed, {run.known} read before and not opened, {run.opened} read.")
    if run.jobs_listed:
        out(f"Job mails of LinkedIn and Indeed: {run.jobs_listed} listed, {run.job_mails} read, of which applications {run.jobs.get('applied', 0)} and job alerts {run.jobs.get('alert', 0)}.")
    if run.waiting:
        out(f"{run.waiting} older mails are left for the next runs.")
    out(f"Not shown to the model: {run.sign_in} about signing in, {run.unreadable} that could not be read.")
    out(f"{run.with_items} mails held something bought: {run.items_kept} items kept, {run.items_dropped} dropped because the mail does not show them word for word.")
    if run.kinds:
        out("Of those mails: " + ", ".join(f"{kind} {run.kinds.get(kind, 0)}" for kind in KINDS) + ".")
    out(f"{run.events_new} new events stored. Model calls that failed: {run.failed_calls}. Mails not stored: {run.not_stored}.")
    out(f"Cost of this run: ${run.cost_usd:.2f}.")
    if run.cap_reached:
        out("The day's spend cap was reached: the run stopped there.")
    if run.token_ended:
        out("Google stopped taking the access token after its hour: run it again for the rest.")
    if run.not_marked:
        out(f"The mail read failed: the ids of {run.not_marked} mails it dealt with could not be saved, so the next run would open them again.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
