"""Step 3: one site-understanding run on one site, start to finish.

The agent visits the site signed out, works out what it is, where sign-in is and which
account pages exist. The result is stored as a proposed site record plus a trace of
every step.

    python scripts/understand_site.py --site lambdatest-playground
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import Counter

from persona import ingest
from persona.config import ConfigError, load_config
from persona.mapping import ROLE, SITES, run_mapping
from persona.models import ModelsError, load_models
from persona.spend import SpendCapReached, SpendFileError, SpendGuard


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--site", required=True, choices=sorted(SITES))
    site = parser.parse_args(argv).site
    start_url = SITES[site]

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    try:
        models = load_models()
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1
    model = models.model_for(ROLE)

    guard = SpendGuard(cap_usd=config.daily_cap_usd)
    try:
        guard.check()  # do not start a browser when model calls would be refused
    except (SpendCapReached, SpendFileError) as error:
        print(error, file=sys.stderr)
        return 1

    run_id = str(uuid.uuid4())
    print(f"Role: {ROLE}, model: {model.id}")
    print(f"Site: {site} ({start_url})")
    print(f"Run id: {run_id}")
    print("Starting the browser, the model gateway and the worker...")
    try:
        job = run_mapping(config, guard, models, site)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1

    if job.log_tail:
        print("The worker wrote no result. End of its output:", file=sys.stderr)
        print(job.log_tail, file=sys.stderr)

    counts = job.counts
    print(f"Status: {job.status}" + (f" ({job.reason})" if job.reason else ""))
    for error in job.errors:
        print(f"  agent error: {error}")
    print(
        f"Steps: {counts['steps']}, page loads: {counts['page_loads']}, "
        f"clicks allowed: {job.clicks_allowed}, "
        f"clicks refused: {job.clicks_refused}"
    )
    refused = Counter(
        str(row.get("reason_code")) for row in job.trace_steps if not row.get("allowed")
    )
    by_code = ", ".join(f"{code} {count}" for code, count in refused.most_common())
    print(f"Refused steps: {sum(refused.values())}" + (f" ({by_code})" if by_code else ""))
    print(
        f"Model calls: {counts['model_calls']}, timed out: {counts['model_timeouts']}, "
        f"tokens: {counts['tokens_in']} in, {counts['tokens_out']} out"
    )
    print(f"Cost of this run: ${counts['cost_usd']:.6f}")
    print(f"Spend today: ${guard.total_today():.6f} of ${guard.cap_usd:.2f} cap")

    # A part with nothing in it is left out.
    body: dict = {"site": site, "run_id": run_id}
    if job.trace_steps:
        body["trace_steps"] = job.trace_steps
    if job.danger:
        body["danger"] = job.danger
        for row in job.danger:
            print(f"Blocked: {row['kind']} {json.dumps(row['detail'])}")
    if job.problems:
        print("The site record failed validation and was not sent:", file=sys.stderr)
        for problem in job.problems:
            print(f"  - {problem}", file=sys.stderr)
        print(json.dumps(job.rejected_record, indent=2), file=sys.stderr)
    if job.site_record:
        body["site_record"] = job.site_record

    if len(body) == 2:
        print("Nothing to store.", file=sys.stderr)
        return 1

    status_code, text = ingest.send(config.ingest_url, config.ingest_token, body)
    print(f"Ingest replied {status_code}: {text}")
    if status_code != 200:
        return 1
    if "site_record" in body:
        print("Stored site record:")
        print(json.dumps(body["site_record"], indent=2))
    return 0 if job.state == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
