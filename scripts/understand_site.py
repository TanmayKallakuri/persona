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
from datetime import date

from persona import ingest
from persona.config import ConfigError, load_config
from persona.guards import host_of
from persona.models import ModelsError, load_models
from persona.runner import run_worker
from persona.site_record import stamp_site_record, validate_site_record
from persona.spend import SpendCapReached, SpendFileError, SpendGuard

SITES = {
    "lambdatest-playground": "https://ecommerce-playground.lambdatest.io/",
    "practicesoftwaretesting": "https://practicesoftwaretesting.com/",
    "automationexercise": "https://www.automationexercise.com/",
}

ROLE = "site_mapper"

TRACE_FIELDS = (
    "step", "tool", "args_redacted", "url", "allowed", "reason_code", "latency_ms", "tokens_in",
    "tokens_out",
)  # fmt: skip


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--site", required=True, choices=sorted(SITES))
    site = parser.parse_args().site
    start_url = SITES[site]
    host = host_of(start_url)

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
    today = date.today()  # taken once: the record is stamped and checked with this date
    print(f"Role: {ROLE}, model: {model.id}")
    print(f"Site: {site} ({start_url})")
    print(f"Run id: {run_id}")
    print("Starting the browser, the model gateway and the worker...")
    try:
        run = run_worker(config, guard, models, ROLE, site, start_url)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1

    result = run.result
    if result is None:
        print("The worker wrote no result. End of its output:", file=sys.stderr)
        print(run.log_tail, file=sys.stderr)
        result = {"status": "failed", "reason": "the worker wrote no result"}

    status = result.get("status", "failed")
    counts = result.get("counts") or {}
    print(f"Status: {status}" + (f" ({result['reason']})" if result.get("reason") else ""))
    for error in result.get("errors") or []:
        print(f"  agent error: {error}")
    print(
        f"Steps: {counts.get('steps', 0)}, page loads: {counts.get('page_loads', 0)}, "
        f"clicks allowed: {counts.get('clicks_allowed', 0)}, "
        f"clicks refused: {counts.get('clicks_refused', 0)}"
    )
    refused = Counter(
        str(row.get("reason_code"))
        for row in result.get("trace_steps") or []
        if not row.get("allowed")
    )
    by_code = ", ".join(f"{code} {count}" for code, count in refused.most_common())
    print(f"Refused steps: {sum(refused.values())}" + (f" ({by_code})" if by_code else ""))
    print(
        f"Model calls: {run.model_calls}, timed out: {run.model_timeouts}, "
        f"tokens: {run.tokens_in} in, {run.tokens_out} out"
    )
    print(f"Cost of this run: ${run.cost_usd:.6f}")
    print(f"Spend today: ${guard.total_today():.6f} of ${guard.cap_usd:.2f} cap")

    exit_code = 0 if status == "ok" else 1
    body: dict = {"site": site, "run_id": run_id}
    trace = [
        {**{name: row.get(name) for name in TRACE_FIELDS}, "model": model.id}
        for row in result.get("trace_steps") or []
    ]
    if trace:
        body["trace_steps"] = trace
    danger = [
        {"kind": row.get("kind"), "detail": row.get("detail") or {}}
        for row in result.get("danger") or []
    ]
    if danger:
        body["danger"] = danger
        for row in danger:
            print(f"Blocked: {row['kind']} {json.dumps(row['detail'])}")

    if status == "ok":
        record = result.get("site_record")
        if isinstance(record, dict):
            # The date and the collector order come from code, not from the model.
            record = stamp_site_record(record, today)
        problems = validate_site_record(record, host, today)
        if problems:
            print("The site record failed validation and was not sent:", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            print(json.dumps(record, indent=2), file=sys.stderr)
            exit_code = 1
        else:
            body["site_record"] = record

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
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
