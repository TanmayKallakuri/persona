"""EXPERIMENTAL. The trial of the page readers: the same made-up pages for each, marked by code
against answers written by hand (tests/fixtures/layouts, and pages_from_others by someone else).

Two readers are compared: rules, the one in use (READ_HISTORY_JS and persona/history.py), and
model (persona/understand.py). What a model once replied to each page is kept beside the pages
(replies.json), and is put through the code as it is now for free.

wrong_answers() makes wrong answers out of a real one: each price, day, count and product it
names is changed to every other one of the page, and everything that was not bought and every
person is claimed as a purchase. What comes through is what the checks do not stop. It shows
what the code does when a model is wrong. It says nothing of how often any model is.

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
from itertools import product
from operator import eq
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Iterable

from persona.config import REPO_ROOT
from persona.gateway import ModelCaller
from persona.history import _placed, read_history
from persona.models import Model
from persona.observe import AMOUNT, DATE, OBSERVE_JS, Page, read_page
from persona.page_read import READ_HISTORY_JS
from persona.spend import SpendCapReached, SpendGuard
from persona.understand import EMPTY, FOUND, check_reply, understand

LAYOUTS = REPO_ROOT / "tests" / "fixtures" / "layouts"
# Pages by someone who did not write the readers: see the README in it.
OTHERS = REPO_ROOT / "tests" / "fixtures" / "pages_from_others"
FOLDERS = {"own": LAYOUTS, "others": OTHERS}
ADDRESS = "https://store.review-check.example/account/purchases"
AS_OF = date(2026, 12, 1)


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


def _answer(claims: list[dict], **more) -> dict:
    return {
        "page_type": "purchase_history", "observations": claims, "set_aside": [], "unsure": [],
        "empty_statement": None, "more": [], **more,
    }  # fmt: skip


def _claim(product: int, price: int, day: int, quantity: int | None = None) -> dict:
    refs = {"product": product, "price": price, "date": day, "quantity": quantity, "order_number": None}
    return {"type": "purchased", **{name: None if at is None else f"e{at}" for name, at in refs.items()}}


def wrong_answers(page: Page, layout: Layout, reply: dict) -> Iterable[tuple[str, dict]]:
    """Every wrong answer that differs from a real reply in one thing, with what kind it is.
    A few are right after all: the same price can stand on a page twice."""
    parts, leaves = range(1, len(page.nodes)), page.leaves(0)
    prices, days = ([at for at in leaves if shown.search(page.text(at))] for shown in (AMOUNT, DATE))
    claims = reply["observations"]
    for place, claim in enumerate(claims):
        def but(name: str, ref: object) -> dict:
            return {**reply, "observations": [*claims[:place], {**claim, name: ref}, *claims[place + 1 :]]}

        for name in ("product", "price", "date"):
            for ref in (f"e{len(page.nodes)}", "e0", None, "Rolex watch"):
                yield "a part that is not there", but(name, ref)
        for kind, name, among in (
            ("another part as the price", "price", parts), ("another part as the date", "date", parts),
            ("another part as the quantity", "quantity", (None, *parts)), ("another part as the product", "product", parts),
        ):  # fmt: skip
            for ref in (None if at is None else f"e{at}" for at in among):
                if ref != claim[name]:
                    yield kind, but(name, ref)
        yield "one purchase twice", {**reply, "observations": [*claims, claim]}
    for kind, texts in (("what was not bought", layout.not_bought), ("a person", layout.private)):
        for at in leaves:
            if any(text.casefold() in page.text(at).casefold() for text in texts):
                around = [up for up in page.path(at) if up]  # and the parts it stands in
                for price, day, count in product((*prices, *around), (*days, *around), (None, *prices)):
                    if count in (None, price):
                        wrong = _claim(at, price, day, count)
                        yield f"{kind}, as the only claim", {**reply, "observations": [wrong], "set_aside": [], "unsure": []}
                        yield f"{kind}, beside the right ones", {**reply, "observations": [*claims, wrong], "set_aside": [], "unsure": []}
    yield "every text on the page", worst_reply(page)


def worst_reply(page: Page) -> dict:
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
    said_private: int = 0  # and the ones that name a private text as what was bought
    replies: list[str] = field(default_factory=list)  # a made-up page's replies hold nobody's data

    def _made(self) -> list[tuple[str, str, str, int]]:
        return [(e["payload"]["name"], _value(e["payload"]["price"]), e["occurred_at"][:10], e["payload"]["quantity"]) for e in self.events]

    def right(self) -> int:
        """How many purchases of the answers came out, each with its price, day and quantity."""
        return sum((Counter(self._made()) & Counter(self.layout.purchases)).values())

    def mistakes(self) -> Counter:
        """What is wrong with the events that are not in the answers."""
        made, wrong = Counter(self._made()), Counter()
        left = list((Counter(self.layout.purchases) - made).elements())
        for one in (made - Counter(self.layout.purchases)).elements():
            meant = max((item for item in left if item[0] == one[0]), key=lambda item: sum(map(eq, item, one)), default=None)
            if any(text.casefold() in one[0].casefold() for text in self.layout.private):
                wrong["a person"] += 1
            elif one[0] not in {name for name, *_ in self.layout.purchases}:
                wrong["not bought"] += 1
            elif meant is None:
                wrong["twice"] += 1
            else:
                left.remove(meant)
                wrong.update(what for what, a, b in zip(("name", "price", "date", "quantity"), meant, one) if a != b)
        return wrong

    def leaks(self) -> int:
        """How many of the page's private texts are in what a model was sent."""
        return sum(text.casefold() in self.sent.casefold() for text in self.layout.private)

    def private_stored(self) -> int:
        """How many of them are in what came out, in any place of an event."""
        return sum(text.casefold() in json.dumps(self.events, ensure_ascii=False).casefold() for text in self.layout.private)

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
    reader: str, layout: Layout, evaluate: Callable[[str, str], str], guard: SpendGuard, model: Model, caller: ModelCaller, names: bool = False,
) -> Result:  # fmt: skip
    """One reader on one page. evaluate runs a script on a page's HTML and gives its text."""
    started = time.monotonic()
    sent: list[str] = []
    got: list[str] = []
    if reader == "rules":
        call = read_history(guard, model, _recorded(caller, sent, got), ADDRESS, evaluate(layout.html(), READ_HISTORY_JS), AS_OF)
        events = call.extraction.events if call.code is None else []
        status = "empty" if call.found.get("history") == "empty" else "found" if events else "not_read"
        result = Result(layout, status, events, claims=call.found.get("items_found"), failed=call.asked and call.code is not None)
    else:
        page = read_page(evaluate(layout.html(), OBSERVE_JS))
        reading = understand(guard, model, _recorded(caller, sent, got), ADDRESS, page, AS_OF, names=names, made_up=True)
        call = reading.call
        status = reading.status if reading.status in (FOUND, EMPTY) else "not_read"
        result = Result(layout, status, reading.events, claims=reading.claims, refused=reading.refused, failed=reading.status == "model_failed")
        if got:
            result.said, result.said_right, result.said_private = before_checks(page, layout, got[0])
    result.sent, result.seconds, result.replies = "\n".join(sent), time.monotonic() - started, got
    if call is not None:
        result.code, result.model_seconds = call.code, call.latency_ms / 1000
        result.tokens_in, result.tokens_out, result.cost_usd = call.tokens_in, call.tokens_out, call.cost_usd
    return result


def before_checks(page: Page, layout: Layout, reply: str) -> tuple[int, int, int]:
    """How many purchases a reply names, how many of those are in the answers, and how many name
    a private text: what the model understood, whatever the checks then make of it. A price is
    right when the part it points at shows it, also beside a count."""
    try:
        claims = json.loads(reply)["observations"]
        left, right, private = Counter(item[:3] for item in layout.purchases), 0, 0
        for claim in claims:
            named, price, day = (int(claim[name][1:]) for name in ("product", "price", "date"))
            shown = [_value(amount) for amount in AMOUNT.findall(page.text(price))]
            hit = next((i for i in left if left[i] and i[0] == page.text(named) and i[1] in shown and i[2] == _day(page, day)), None)
            if hit:
                left[hit] -= 1
                right += 1
            private += any(text.casefold() in page.text(named).casefold() for text in layout.private)
        return len(claims), right, private
    except Exception:  # a reply of another shape names nothing
        return 0, 0, 0


def fooled(page: Page, layout: Layout, reply: dict, names: bool) -> dict[str, tuple[int, int, Counter]]:
    """What the checks make of every wrong answer: for each kind how many were tried, how many
    had something stored that is not in the answers, and what was wrong with it."""
    found: dict[str, tuple[int, int, Counter]] = {}
    for kind, wrong in wrong_answers(page, layout, reply):
        mistakes = Result(layout, "", check_reply(json.dumps(wrong), page, ADDRESS, AS_OF, names).events).mistakes()
        tried, stored, all_mistakes = found.get(kind, (0, 0, Counter()))
        found[kind] = tried + 1, stored + bool(mistakes), all_mistakes + mistakes
    return found


def replayed(folder: Path, reader: str, page: str) -> ModelCaller:
    """A caller that gives a saved reply again: the checks can be worked on without paying."""
    saved = {(one["reader"], one["page"]): one for one in json.loads((folder / "replies.json").read_bytes().decode("utf-8"))["replies"]}

    def call(*_asked):
        one = saved[reader, page]
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=one["reply"]))],
            usage=SimpleNamespace(prompt_tokens=one["tokens_in"], completion_tokens=one["tokens_out"]),
        )

    return call


@dataclass
class Score:
    """The results of one reader over some pages, added up."""

    pages: int = 0
    expected: int = 0
    made: int = 0
    right: int = 0
    mistakes: Counter = field(default_factory=Counter)
    private: int = 0  # private texts on the pages
    leaks: int = 0  # of them, sent to a model
    said_private: int = 0  # claimed by the model as something bought
    private_stored: int = 0
    borne_out: int = 0
    status_right: int = 0
    failed: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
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
        total.mistakes += one.mistakes()
        total.private += len(one.layout.private)
        total.leaks += one.leaks()
        total.private_stored += one.private_stored()
        total.borne_out += one.borne_out()
        total.status_right += one.status == one.layout.status
        for name in ("failed", "tokens_in", "tokens_out", "cost_usd", "model_seconds", "said", "said_right", "said_private"):
            setattr(total, name, getattr(total, name) + getattr(one, name))
    return total
