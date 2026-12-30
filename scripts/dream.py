"""Step D: run a dreaming phase, or pick one up again.

    python scripts/dream.py --user <uuid> --sites lambdatest-playground,practicesoftwaretesting
    python scripts/dream.py --user <uuid> --dream <dream id>

Code builds the jobs that may run next, the main slot picks one, the job runs, and its
results and end state are stored. It prints the dream id, one line per job, and the
dream's status and jobs. When a site has a stop for the user, one more line names the
stopped sites. When an approved site has no signed-in connection for the user, one more
line names the sites that wait for a sign-in. It never prints a site record's text, a key
or a token.

A dream never signs in. The user's sign-in is the welcome: scripts/welcome.py.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from functools import partial

from persona.cloud_browser import for_reading
from persona.config import ConfigError, load_config
from persona.dream import job_runner, run_dream
from persona.dream_store import DreamStore, dream_url
from persona.gateway import caller_for
from persona.mapping import SITES, run_mapping
from persona.models import ModelsError, load_models
from persona.profile_read import read_kept_session
from persona.reading import run_reading
from persona.spend import SpendGuard

MAIN_ROLE = "main"


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def site_list(value: str) -> list[str]:
    sites = [name.strip() for name in value.split(",") if name.strip()]
    unknown = [name for name in sites if name not in SITES]
    if not sites or unknown:
        raise argparse.ArgumentTypeError(f"each site must be one of {', '.join(sorted(SITES))}")
    return sites


def positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("must be a whole number, 1 or more")
    return number


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the dream")
    parser.add_argument("--sites", type=site_list, help="for a new dream: site keys, comma-separated")
    parser.add_argument("--max-jobs", type=positive, help="default: twice the number of sites")
    parser.add_argument("--dream", type=uuid_text, help="pick an existing dream up again")
    parser.add_argument("--stop-after", type=positive, help="end after N jobs, dream left open")
    args = parser.parse_args(argv)

    if args.dream:
        dream_id, sites, max_jobs = args.dream, None, None
        if args.sites or args.max_jobs:
            parser.error("--sites and --max-jobs are for a new dream, not with --dream")
    else:
        if not args.sites:
            parser.error("--sites is required for a new dream")
        dream_id, sites = str(uuid.uuid4()), args.sites
        max_jobs = args.max_jobs or 2 * len(sites)

    try:
        config = load_config()
        browser_for = for_reading(config)
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        models = load_models()
        main_model = models.model_for(MAIN_ROLE)
        main_caller = caller_for(models.provider_for(MAIN_ROLE), config)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1

    guard = SpendGuard(cap_usd=config.daily_cap_usd)
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)

    def read(site, addresses, hosts, profile_name):
        browser = browser_for(site)
        return run_reading(
            config, guard, models, site, addresses, hosts, profile_name,
            browser=browser, read_order=partial(read_kept_session, browser=browser),
        )  # fmt: skip

    print(f"Dream id: {dream_id}")
    return run_dream(
        store,
        job_runner(
            lambda site: run_mapping(config, guard, models, site),
            read,
        ),
        guard,
        main_model,
        main_caller,
        dream_id,
        args.user,
        sites,
        max_jobs,
        args.stop_after,
    )


if __name__ == "__main__":
    sys.exit(main())
