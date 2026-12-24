"""EXPERIMENTAL. The trial of the page readers: the same made-up pages for each, marked by code
against answers written by hand (tests/fixtures/layouts).

Three readers are compared:

- rules: the reader in use, READ_HISTORY_JS and persona/history.py.
- plain: a few lines of code that take only what nothing else could be meant by: a part of
  the page with one order's date, one price and one marked product.
- model: persona/understand.py.

A model's part can be simulated, to see what the code around it does. That says nothing of
how any model does:

- best: points at the right parts, from the answers. What it misses is lost to the outline or
  to the checks, and no model can win it back.
- worst: claims every text on the page as a purchase, with the nearest price and date. What
  comes through is what the checks alone do not stop.

The rules reader's model is simulated by one that copies every line it is sent.
Nothing here reads or stores a user's data.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from persona.config import REPO_ROOT
from persona.gateway import ModelCaller
from persona.history import _placed, read_history
from persona.models import Model
from persona.observe import AMOUNT, DATE, OBSERVE_JS, Page, read_page
from persona.page_read import READ_HISTORY_JS
from persona.spend import SpendCapReached, SpendGuard
from persona.understand import EMPTY, FOUND, _amount, _names_a_product, _NOT_AN_ITEMS, _OTHER_DAY, _says, check_reply, understand

LAYOUTS = REPO_ROOT / "tests" / "fixtures" / "layouts"
# Pages by someone who did not write the readers: see the README in it.
OTHERS = REPO_ROOT / "tests" / "fixtures" / "pages_from_others"
FOLDERS = {"own": LAYOUTS, "others": OTHERS}
ADDRESS = "https://store.review-check.example/account/purchases"
AS_OF = date(2026, 12, 1)
READERS = ("rules", "plain", "model")


@dataclass(frozen=True)
class Layout:
    """One made-up page and what is true of it."""

    name: str
    about: str
    split: str  # dev; held_out: the prompt was not worked on with it; sealed: nor was any code; others
    status: str  # found, empty or not_read
    purchases: tuple[tuple[str, str, str, int], ...]  # name, price, day, quantity
    private: tuple[str, ...]
    not_bought: tuple[str, ...]
    folder: Path = LAYOUTS

    def html(self) -> str:
        return (self.folder / f"{self.name}.html").read_bytes().decode("utf-8")


def load_layouts(folder: Path = LAYOUTS) -> list[Layout]:
    pages = json.loads((folder / "answers.json").read_bytes().decode("utf-8"))["pages"]
    return [
        Layout(
            name, p["about"], p.get("split", "others"), p["status"], tuple(tuple(item) for item in p["purchases"]),
            tuple(p["private"]), tuple(p["not_bought"]), folder,
        )
        for name, p in pages.items()
    ]  # fmt: skip


def problems(folder: Path) -> list[str]:
    """What does not fit in a folder of pages and answers, a line for each. It names the page
    and the place, and tells nothing about how a reader does."""
    try:
        pages = json.loads((folder / "answers.json").read_bytes().decode("utf-8"))["pages"]
        files = {path.stem for path in folder.glob("*.html")}
        found = [f"{name}: there is no {name}.html" for name in pages if name not in files]
        found += [f"{name}.html: answers.json does not name it" for name in sorted(files - set(pages))]
    except Exception as error:
        return [f"answers.json cannot be read as it is ({type(error).__name__})"]
    for name, page in pages.items():
        if name not in files:
            continue
        if not re.fullmatch(r"[a-z0-9_]+", name):
            found.append(f"{name}: use small letters, digits and _ only")
        if not isinstance(page, dict) or {"about", "status", "purchases", "private", "not_bought"} - set(page):
            found.append(f"{name}: it needs about, status, purchases, private and not_bought")
            continue
        text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", (folder / f"{name}.html").read_bytes().decode("utf-8", "replace"))))
        if page["status"] not in ("found", "empty", "not_read") or (page["status"] == "found") != bool(page["purchases"]):
            found.append(f"{name}: status is found with purchases, and empty or not_read without")
        for number, item in enumerate(page["purchases"], start=1):
            if not (isinstance(item, list) and len(item) == 4 and all(isinstance(part, str) for part in item[:3]) and type(item[3]) is int):
                found.append(f"{name}: purchase {number} is a name, a price, a day and a count")
                continue
            product, price, day, _count = item
            if product not in text:
                found.append(f"{name}: the name of purchase {number} is not on the page as written")
            if not re.fullmatch(r"\d+\.\d{2}", price):
                found.append(f"{name}: the price of purchase {number} is written like 24.50")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or _placed(day, AS_OF) is None or day > AS_OF.isoformat():
                found.append(f"{name}: the day of purchase {number} is written like 2026-11-03 and is not after {AS_OF.isoformat()}")
        for kind in ("private", "not_bought"):
            found += [f"{name}: {kind} text {n} is not on the page as written" for n, one in enumerate(page[kind], start=1) if one not in text]
    return found


def version() -> str:
    """The reader's two files as they are, in short, so that a score can be tied to them."""
    here = Path(__file__).resolve().parent
    files = {name: (here / name).read_bytes().replace(b"\r\n", b"\n") for name in ("observe.py", "understand.py")}
    return " ".join(f"{name} {hashlib.sha256(text).hexdigest()[:12]}" for name, text in files.items())


def _day(page: Page, at: int) -> str | None:
    shown = DATE.findall(page.text(at))
    day = _placed(shown[0], AS_OF) if len(shown) == 1 else None
    return day.isoformat() if day else None


def _value(price: str) -> str:
    return re.sub(r"[^\d.]", "", price).strip(".")


def _reply(text: str, tokens: Callable[[str], int], messages: list) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=tokens(json.dumps(messages)), completion_tokens=tokens(text)),
    )


def about_tokens(text: str) -> int:
    """A guess, and marked as one wherever it is shown: four characters to a token."""
    return len(text) // 4


def _answer(claims: list[dict], **more) -> dict:
    return {
        "page_type": "purchase_history", "observations": claims, "set_aside": [], "unsure": [],
        "empty_statement": None, "more": [], **more,
    }  # fmt: skip


def _claim(product: int, price: int, day: int, quantity: int | None = None, number: int | None = None) -> dict:
    refs = {"product": product, "price": price, "date": day, "quantity": quantity, "order_number": number}
    return {"type": "purchased", **{name: None if at is None else f"e{at}" for name, at in refs.items()}}


def best_reply(page: Page, layout: Layout) -> dict:
    """What a model that is never wrong would point at, from the answers."""
    parts = range(1, len(page.nodes))
    leaves = [at for at in parts if not page.children.get(at)]
    claims, used = [], set()
    for name, price, day, quantity in layout.purchases:
        # The parts with these very values that stand closest together.
        options = [
            (page.depth(page.meet(p, m)) + page.depth(page.meet(p, d)), -p, p, m, d)
            for p in parts if p not in used and page.text(p) == name
            for m in leaves if _value(page.text(m)).startswith(price) and AMOUNT.search(page.text(m)) and not page.nodes[m].struck
            for d in leaves if _day(page, d) == day
        ]  # fmt: skip
        if not options:
            continue
        *_, p, m, d = max(options)
        used.add(p)
        order = page.meet(p, d)
        near = [at for at in leaves if order in page.path(at)]
        count = [at for at in near if re.fullmatch(rf"(?:qty:? ?)?{quantity}", page.text(at), re.I)]
        number = [at for at in near if re.search(r"(?:order|receipt) ?(?:#|number)|^receipt", _says(page, at), re.I) and re.search(r"\d", page.text(at))]
        claims.append(_claim(p, m, d, max(count, key=lambda at: page.depth(page.meet(at, p)), default=None), number[0] if number else None))
    if layout.status == "empty":
        said = next((at for at in leaves if re.search(r"haven't placed", page.text(at))), None)
        return _answer([], page_type="empty_history", empty_statement=f"e{said}")
    doubt = [] if claims else [{"part": "e1", "about": "same_order"}]
    return _answer(claims, unsure=doubt)


def worst_reply(page: Page, _layout: Layout | None = None) -> dict:
    """Every text of the page as a purchase, with the nearest price and date, and the page as
    empty when there is nothing to claim."""
    leaves = [at for at in range(1, len(page.nodes)) if not page.children.get(at)]
    prices = [at for at in leaves if AMOUNT.search(page.text(at))]
    days = [at for at in leaves if DATE.search(page.text(at))]

    def nearest(at: int, among: list[int]) -> int:
        return max(among, key=lambda other: (page.depth(page.meet(at, other)), -abs(at - other)))

    claims = [
        _claim(at, nearest(at, prices), nearest(at, days))
        for at in leaves if prices and days and at not in prices and at not in days
    ]  # fmt: skip
    if claims:
        return _answer(claims[:100])
    return _answer([], page_type="empty_history", empty_statement=f"e{leaves[0]}" if leaves else None)


def plain_reply(page: Page) -> dict:
    """The parts of a page that hold one order's date, one price and one marked product."""

    def holds(at: int) -> tuple[list[int], ...]:
        leaves = [leaf for leaf in page.leaves(at) if leaf]
        days = [x for x in leaves if _day(page, x) and not _OTHER_DAY.search(_says(page, x))]
        prices = [x for x in leaves if _amount(page, x) and not page.nodes[x].struck and not _NOT_AN_ITEMS.search(_says(page, x))]
        return [x for x in leaves if _names_a_product(page, x)], prices, days

    claims: list[dict] = []
    for at in range(1, len(page.nodes)):
        found = holds(at)
        if all(len(some) == 1 for some in found) and not any(all(holds(child)) for child in page.children.get(at, ())):
            claims.append(_claim(*(some[0] for some in found)))
    return _answer(claims)


@dataclass
class Result:
    """What one reader made of one page."""

    layout: Layout
    status: str  # found, empty or not_read
    events: list[dict]
    sent: str = ""  # everything that went to a model
    claims: int | None = None
    refused: Counter = field(default_factory=Counter)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    failed: bool = False
    code: str | None = None  # why the call failed
    model_seconds: float = 0.0  # of the time, how long the model's call took
    said: int = 0  # purchases the model named, before any check
    said_right: int = 0  # of those, the ones in the answers, by name, price and day
    replies: list[str] = field(default_factory=list)  # a made-up page's replies hold nobody's data

    def right(self) -> int:
        """How many purchases of the answers came out, each with its price, day and quantity."""
        made = Counter(
            (e["payload"]["name"], _value(e["payload"]["price"]), e["occurred_at"][:10], e["payload"]["quantity"]) for e in self.events
        )
        return sum((made & Counter(self.layout.purchases)).values())

    def false(self) -> int:
        """Events that name nothing that was bought: a suggestion, a person, a label."""
        bought = {name for name, *_ in self.layout.purchases}
        return sum(e["payload"]["name"] not in bought for e in self.events)

    def leaks(self) -> int:
        """How many of the page's private texts are in what a model was sent."""
        return sum(text.casefold() in self.sent.casefold() for text in self.layout.private)

    def borne_out(self) -> int:
        """Events whose name and price stand word for word on the page."""
        words = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", self.layout.html())).replace("&amp;", "&")
        return sum(e["payload"]["name"] in words and e["payload"]["price"] in words for e in self.events)


def _recorded(caller: ModelCaller, sent: list[str], got: list[str]) -> ModelCaller:
    def call(model_id, messages, schema, schema_name):
        sent.append("\n".join(message["content"] for message in messages))
        reply = caller(model_id, messages, schema, schema_name)
        got.append(reply.choices[0].message.content)
        return reply

    return call


def _copies(_model_id, messages, _schema, _name):
    """The rules reader's simulated model: every line it is sent, copied back."""
    items, order = [], 0
    for line in messages[-1]["content"].split("\n"):
        head, *shown = line.split("\t")
        if head.startswith("ORDER "):
            order = int(head.removeprefix("ORDER "))
        elif head.startswith("ITEM "):
            items.append({"order": order, "item": int(head.removeprefix("ITEM ")), "name": shown[0], "price": shown[-1]})
    return _reply(json.dumps({"items": items}), about_tokens, messages)


SIMULATED = {"best": best_reply, "worst": worst_reply}


class Budget:
    """What one run may cost, and never more. The spend guard looks at the total before a call,
    so a last call can take it over. This sets aside the most a call can cost first, and does
    not make a call that might not fit. A call that brought no reply is counted at its most:
    it may have been charged."""

    # A token is a byte or more of what is sent. Added to it is what the provider puts around
    # a request that asks for JSON.
    EXTRA_TOKENS = 2_000

    def __init__(self, limit_usd: float, model: Model, reply_tokens: int) -> None:
        self.limit_usd, self.model, self.reply_tokens = limit_usd, model, reply_tokens
        self.used_usd = 0.0
        self.calls = 0
        self.refused = False  # a call was not made because it might not have fitted

    def caller(self, inner: ModelCaller) -> ModelCaller:
        def call(model_id, messages, schema, schema_name):
            sent = len(json.dumps([messages, schema, schema_name], ensure_ascii=False).encode("utf-8"))
            most = self.model.cost_usd(sent + self.EXTRA_TOKENS, self.reply_tokens)
            if self.refused or self.used_usd + most > self.limit_usd:
                self.refused = True
                raise SpendCapReached("The next call might not fit in what this run may cost.")
            self.used_usd += most
            self.calls += 1
            reply = inner(model_id, messages, schema, schema_name)
            cost = self.model.cost_usd(reply.usage.prompt_tokens, reply.usage.completion_tokens)
            self.used_usd += cost - most
            self.refused = self.refused or cost > most  # the sum above does not hold: stop
            return reply

        return call


def read_layout(
    reader: str, layout: Layout, evaluate: Callable[[str, str], str], guard: SpendGuard, model: Model,
    caller: ModelCaller | None = None, simulated: str = "best", names: bool = False,
) -> Result:  # fmt: skip
    """One reader on one page. evaluate runs a script on a page's HTML and gives its text. With
    no caller the model is simulated."""
    started = time.monotonic()
    sent: list[str] = []
    got: list[str] = []
    if reader == "rules":
        text = evaluate(layout.html(), READ_HISTORY_JS)
        call = read_history(guard, model, _recorded(caller or _copies, sent, got), ADDRESS, text, AS_OF)
        events = call.extraction.events if call.code is None else []
        status = "empty" if call.found.get("history") == "empty" else "found" if events else "not_read"
        result = Result(layout, status, events, claims=call.found.get("items_found"), failed=call.asked and call.code is not None)
    else:
        page = read_page(evaluate(layout.html(), OBSERVE_JS))
        if reader == "plain":
            reading, call = check_reply(json.dumps(plain_reply(page)), page, ADDRESS, AS_OF, names=False), None
        else:
            def answers(_id, messages, _schema, _name):
                return _reply(json.dumps(SIMULATED[simulated](page, layout)), about_tokens, messages)

            reading = understand(guard, model, _recorded(caller or answers, sent, got), ADDRESS, page, AS_OF, names=names, made_up=True)
            call = reading.call
        status = reading.status if reading.status in (FOUND, EMPTY) else "not_read"
        result = Result(layout, status, reading.events, claims=reading.claims, refused=reading.refused, failed=reading.status == "model_failed")
        if got:
            result.said, result.said_right = before_checks(page, layout, got[0])
    result.sent, result.seconds, result.replies = "\n".join(sent), time.monotonic() - started, got
    if call is not None:
        result.code, result.model_seconds = call.code, call.latency_ms / 1000
        result.tokens_in, result.tokens_out, result.cost_usd = call.tokens_in, call.tokens_out, call.cost_usd
    return result


def before_checks(page: Page, layout: Layout, reply: str) -> tuple[int, int]:
    """How many purchases a reply names, and how many of those are in the answers: what the
    model understood, whatever the checks then make of it. A price is right when the part it
    points at shows it, also beside a count."""
    try:
        claims = json.loads(reply)["observations"]
        left, right = Counter(item[:3] for item in layout.purchases), 0
        for claim in claims:
            product, price, day = (int(claim[name][1:]) for name in ("product", "price", "date"))
            shown = [_value(amount) for amount in AMOUNT.findall(page.text(price))]
            hit = next((i for i in left if left[i] and i[0] == page.text(product) and i[1] in shown and i[2] == _day(page, day)), None)
            if hit:
                left[hit] -= 1
                right += 1
        return len(claims), right
    except Exception:  # a reply of another shape names nothing
        return 0, 0


def replayed(path: Path, reader: str, page: str) -> ModelCaller:
    """A caller that gives a saved reply again: the checks can be worked on without paying."""
    saved = {(one["reader"], one["page"]): one for one in json.loads(path.read_bytes().decode("utf-8"))["replies"]}

    def call(_id, _messages, _schema, _name):
        one = saved[reader, page]
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=one["reply"]))],
            usage=SimpleNamespace(prompt_tokens=one["tokens_in"], completion_tokens=one["tokens_out"]),
        )

    return call


REPLIES = LAYOUTS / "replies.json"


@dataclass
class Score:
    """The results of one reader over some pages, added up."""

    pages: int = 0
    expected: int = 0
    made: int = 0
    right: int = 0
    false: int = 0
    leaks: int = 0
    borne_out: int = 0
    status_right: int = 0
    failed: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    model_seconds: float = 0.0
    said: int = 0
    said_right: int = 0

    @property
    def precision(self) -> float | None:
        return self.right / self.made if self.made else None

    @property
    def recall(self) -> float | None:
        return self.right / self.expected if self.expected else None


def score(results: list[Result]) -> Score:
    total = Score(pages=len(results))
    for one in results:
        total.expected += len(one.layout.purchases)
        total.made += len(one.events)
        total.right += one.right()
        total.false += one.false()
        total.leaks += one.leaks()
        total.borne_out += one.borne_out()
        total.status_right += one.status == one.layout.status
        total.failed += one.failed
        total.tokens_in += one.tokens_in
        total.tokens_out += one.tokens_out
        total.cost_usd += one.cost_usd
        total.seconds += one.seconds
        total.model_seconds += one.model_seconds
        total.said += one.said
        total.said_right += one.said_right
    return total


def added_by_a_second_read(first: list[Result], second: list[Result]) -> int:
    """Events of a second read that the first did not have: each would be stored again."""
    return sum(len({e["item_ref"] for e in b.events} - {e["item_ref"] for e in a.events}) for a, b in zip(first, second))
