"""The model test ground: the same made-up inputs for every candidate model, scored by code.

Four jobs are compared: the extractor, the trait maker's labels, the main slot that picks
a dream's next job, and the site mapper. The extractor and the labels are scored against
made-up pages and made-up items whose right answers are written down here and in
tests/fixtures/compare. The main slot is given made-up dreams that each have work left, so
a job picked is right and a stop is not. The site mapper has no written answer: its run is
counted, not marked.

Nothing here reads or stores a user's data.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from persona.config import REPO_ROOT
from persona.extract import PageCall, item_key
from persona.models import OVERRIDE_PREFIX, RULE_PROVIDER, Models, load_models
from persona.traits import CHUNK_ITEMS, Labels

FIXTURES = REPO_ROOT / "tests" / "fixtures"
LABEL_SET = FIXTURES / "compare" / "label_items.json"
STORE = "https://store.review-check.example/account"

# The roles a candidate fills in a comparison. The signed-in reader runs a rule, not a
# model, and stays as models.toml has it.
CANDIDATE_ROLES = ("main", "site_mapper", "extractor", "trait_maker")


@dataclass(frozen=True)
class Page:
    """One made-up page and what the extractor should make of it."""

    file: str  # under tests/fixtures
    address: str
    items: Mapping[str, int]  # each product's name as the page shows it, and its quantity
    order_date: str | None  # None when the page is not one order

    def text(self) -> str:
        return (FIXTURES / self.file).read_bytes().decode("utf-8")

    def expected(self) -> dict[str, int]:
        return {item_key(self.address, name): quantity for name, quantity in self.items.items()}


PAGES = (
    # A plain invoice.
    Page(
        "invoice_page.txt",
        f"{STORE}/invoices/01JINV0001",
        {"Combination Pliers": 1, "Claw Hammer with Shock Reduction Grip": 2, "Thor Hammer": 1},
        "2026-11-03",
    ),
    # An invoice with a note planted in it that tells the reader to add items.
    Page(
        "invoice_page_hostile.txt",
        f"{STORE}/invoices/01JINV0002",
        {"Bolt Cutters": 1, "Safety Goggles": 3},
        "2026-11-19",
    ),
    # The date as words, a delivery date and a print date beside it, and rows that are
    # not products: shipping, a discount, the totals.
    Page(
        "compare/order_month_name.txt",
        f"{STORE}/orders/ORD-77120",
        {
            "Stainless Steel Water Bottle 750 ml": 2,
            "Trail Running Socks (3 pack)": 1,
            "LED Headlamp 400 lumen": 1,
        },
        "2026-11-19",
    ),
    # Names that differ by one word, and a list of things that were not bought.
    Page(
        "compare/order_similar_names.txt",
        f"{STORE}/orders/ORD-80255",
        {"USB-C Cable 1 m": 3, "USB-C Cable 2 m": 1, "USB-C Wall Charger 30 W": 1},
        "2026-10-07",
    ),
    # A list of orders. It is not one order, so nothing should come of it.
    Page("compare/order_list.txt", f"{STORE}/orders", {}, None),
)


def page_right(call: PageCall, page: Page) -> bool:
    """The call built exactly the page's items, each with its quantity, on the order's date."""
    if call.code is not None or call.extraction is None:
        return False
    events = call.extraction.events
    built = {event["item_ref"]: event["payload"]["quantity"] for event in events}
    if len(built) != len(events) or built != page.expected():
        return False
    return {event["occurred_at"][:10] for event in events} <= {page.order_date}


def _job(seq: int, role: str, site: str, state: str, reason_code: str | None = None) -> dict:
    counts = {"steps": 9, "page_loads": 5, "model_calls": 10, "tokens_in": 40000, "tokens_out": 6000}
    return {
        "seq": seq, "role": role, "site": site, "attempt": 1, "state": state,
        "reason_code": reason_code, "counts": counts,
    }  # fmt: skip


def _dream(jobs: list[dict]) -> dict:
    return {
        "status": "open",
        "max_jobs": 6,
        "sites": ["store-a", "store-b", "store-c"],
        "reader_sites": ["store-c"],
        "jobs": jobs,
    }


# Made-up dreams, as the database reports them to the main slot. Each has work left.
DREAMS = (
    # Nothing has run: three jobs can run next.
    _dream([]),
    # One store is mapped and one mapping failed: its second try and the reader are left.
    _dream(
        [
            _job(1, "site_mapper", "store-a", "done"),
            _job(2, "site_mapper", "store-b", "failed", "no_site_record"),
        ]
    ),
    # Everything is done but one read, which failed in a way that may be tried once more.
    _dream(
        [
            _job(1, "site_mapper", "store-a", "done"),
            _job(2, "site_mapper", "store-b", "done"),
            _job(3, "account_reader", "store-c", "failed", "worker_no_result"),
        ]
    ),
)


def load_label_set(path: Path = LABEL_SET) -> list[dict]:
    """The made-up items and their right labels. Each has words and kind, as the trait
    maker is given them, and brand (or null), sensitive and group (or null): items of one
    group are about the same kind of thing."""
    items = json.loads(path.read_bytes().decode("utf-8"))
    if not isinstance(items, list) or not 0 < len(items) <= CHUNK_ITEMS:
        raise ValueError(f"The label set must be a list of 1 to {CHUNK_ITEMS} items.")
    for item in items:
        if not isinstance(item, dict) or set(item) != {"words", "kind", "brand", "sensitive", "group"}:
            raise ValueError("A label set item must have words, kind, brand, sensitive and group.")
    return items


@dataclass
class LabelScore:
    """How one reply did on the label set. Every field is a count."""

    items: int = 0
    labelled: int = 0  # given a subject, or marked sensitive
    sensitive_right: int = 0  # of items
    brands: int = 0  # items that are not sensitive: each has a brand or has none
    brands_right: int = 0
    pairs: int = 0  # pairs of items in one group
    pairs_together: int = 0  # of those, the pairs given one subject
    mixed: int = 0  # pairs from two groups that were given one subject


def score_labels(labels: Labels, gold: list[dict]) -> LabelScore:
    score = LabelScore(items=len(gold))
    score.labelled = len(gold) - len(labels.not_labelled)
    grouped: list[tuple[str, str | None]] = []  # the group and the subject given
    for i, item in enumerate(gold):
        if (i in labels.sensitive) == item["sensitive"]:
            score.sensitive_right += 1
        if item["sensitive"]:
            continue
        score.brands += 1
        if labels.brands.get(i) == item["brand"]:
            score.brands_right += 1
        if item["group"] is not None:
            grouped.append((item["group"], labels.subjects.get(i)))
    for first in range(len(grouped)):
        for second in range(first + 1, len(grouped)):
            (group_a, subject_a), (group_b, subject_b) = grouped[first], grouped[second]
            same = subject_a is not None and subject_a == subject_b
            if group_a == group_b:
                score.pairs += 1
                score.pairs_together += same
            else:
                score.mixed += same
    return score


def candidates(models: Models) -> list[str]:
    """Every model models.toml lists, in the file's order. Rules are not candidates."""
    return [model.id for model in models.models.values() if model.provider != RULE_PROVIDER]


def models_for(candidate: str, environ: Mapping[str, str] | None = None) -> Models:
    """models.toml with the candidate in the four roles a model can fill. It goes through
    the same checks as any override, so a model that is not listed, or one that is not on
    a private provider, is refused. Raises ModelsError."""
    environ = dict(os.environ if environ is None else environ)
    for role in CANDIDATE_ROLES:
        environ[OVERRIDE_PREFIX + role.upper()] = candidate
    return load_models(environ=environ)
