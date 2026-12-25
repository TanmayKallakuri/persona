"""EXPERIMENTAL. A page as an outline a model can read, and what of it a model may be sent.

OBSERVE_JS turns any page into a small tree: what each part is (a list, a row, a heading, a
link), its label and its text, in the order a person sees them. It knows no shop and looks
for nothing. It returns the shape READ_PAGE_JS returns ({text, fields, rows}), so it runs
wherever that script runs: in local Chrome, and over CDP on a Kernel browser.

view() is the only text of a page that is ever sent. The model answers with the numbers of
the parts it means, and code reads the values from the tree here, so a name does not have to
be sent to be stored. There are two ways to look at a page:

- names hidden (the default): a word is sent only when it is a common word of a shop's
  pages (WORDS). Every other word is counted and not sent. A person's name cannot be sent,
  known or not, marked or not. Neither can a product's.
- names shown: for a private provider only (names_may_be_shown). What the page or the caller
  marks as personal is left out, and so are mail addresses, telephone numbers and long
  numbers. A name that nothing marks is sent: no code can tell it from a product's.

Nothing here calls a model, and nothing of a page is printed or logged.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from persona.models import Provider

OBSERVE_JS = r"""(() => {
  const SKIP = 'script, style, noscript, template, input, textarea, iframe, object, embed, svg, canvas, video, audio, nav, [role=navigation], [role=contentinfo], [aria-hidden=true], body > header, body > footer';
  const ROLES = {A: 'link', BUTTON: 'button', UL: 'list', OL: 'list', LI: 'item', TABLE: 'table', THEAD: 'rows', TBODY: 'rows', TR: 'row', TH: 'header', TD: 'cell', ARTICLE: 'article', SECTION: 'section', ASIDE: 'aside', MAIN: 'main', H1: 'heading', H2: 'heading', H3: 'heading', H4: 'heading', H5: 'heading', H6: 'heading'};
  const NAMED = {listitem: 'item', region: 'section', rowgroup: 'rows', columnheader: 'header', rowheader: 'header', gridcell: 'cell', complementary: 'aside'};
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const shown = (el) => typeof el.checkVisibility !== 'function' || getComputedStyle(el).display === 'contents' || el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  const struck = (el) => /^(?:S|DEL|STRIKE)$/.test(el.tagName) || getComputedStyle(el).textDecorationLine.includes('line-through');
  const inline = (el) => getComputedStyle(el).display.startsWith('inline') && !/^(?:A|BUTTON|SELECT|BR)$/.test(el.tagName) && !struck(el) && !el.matches(SKIP) && Array.from(el.children).every(inline);
  // Two numbers that touch across elements, as 24 and a raised 50, are kept apart.
  const join = (parts) => clean(parts.reduce((all, part) => all + (/\d$/.test(all) && /^\d/.test(part) ? ' ' : '') + part, ''));
  const labelOf = (el) => {
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).map((id) => id && document.getElementById(id)).filter(Boolean).map((n) => n.textContent).join(' ');
    let label = clean(by) || clean(el.getAttribute('aria-label')) || clean(el.getAttribute('data-label'));
    if (!label && el.tagName === 'DD') { let up = el.previousElementSibling; while (up && up.tagName !== 'DT') up = up.previousElementSibling; label = up ? clean(up.textContent) : ''; }
    if (!label && el.tagName === 'TD') {
      const table = el.closest('table'), head = table && Array.from(table.rows).find((r) => r.cells.length > 1 && Array.from(r.cells).every((c) => c.tagName === 'TH'));
      if (head && head.cells.length === el.parentElement.cells.length) label = clean(head.cells[el.cellIndex].textContent);
    }
    return label.slice(0, 120);
  };
  const build = (el) => {
    if (el.matches(SKIP) || !shown(el)) return null;
    if (el.tagName === 'SELECT') return {role: 'choice', text: clean(Array.from(el.selectedOptions, (o) => o.text).join(' '))};
    const own = Array.from(el.childNodes).some((n) => n.nodeType === 3 && clean(n.data));
    const pieces = [];
    let run = [];
    const flush = () => { const text = join(run); if (text) pieces.push({role: 'text', text}); run = []; };
    for (const node of el.childNodes) {
      if (node.nodeType === 3) run.push(node.data);
      else if (node.nodeType !== 1) continue;
      else if (own && node.tagName !== 'BR' && shown(node) && inline(node)) run.push(node.textContent);
      else { flush(); const child = node.tagName === 'BR' ? null : build(node); if (child) pieces.push(child); }
    }
    flush();
    if (!pieces.length) return null;
    const role = NAMED[el.getAttribute('role')] || clean(el.getAttribute('role')) || ROLES[el.tagName] || '';
    const label = labelOf(el), href = el.tagName === 'A' ? el.getAttribute('href') || '' : '', cut = struck(el);
    const extra = {...(label && {label}), ...(href && {href}), ...(cut && {struck: true})};
    const [first] = pieces, plain = pieces.length === 1 && first.role === 'text' && !first.label && !first.struck;
    if (plain) return {role: role || 'text', text: first.text, ...extra};
    if (!role && !label && !cut && pieces.length === 1) return first;
    return {role: role || 'group', ...extra, children: pieces};
  };
  const nodes = [];
  let size = 200, cut = false;
  const lay = (part, parent) => {
    const {children, ...node} = part;
    size += JSON.stringify(node).length + 12;
    if (size > 30000) { cut = true; return; }
    const at = nodes.push({...node, parent}) - 1;
    for (const child of children || []) lay(child, at);
  };
  const body = document.body && build(document.body);
  // The page itself is the first part, and is never taken for an article or a list in it.
  if (body) lay(/^(?:group|main)$/.test(body.role) ? {...body, role: 'page'} : {role: 'page', children: [body]}, -1);
  const any = (selector) => Array.from(document.querySelectorAll(selector)).some(shown);
  const text = JSON.stringify({nodes, cut, sign_in: any('input[type=password]'), busy: any('[aria-busy=true], [role=progressbar]')});
  return {text, fields: 0, rows: Math.min(nodes.length, 300)};
})()
"""


@dataclass(frozen=True)
class Node:
    parent: int
    role: str
    text: str = ""
    label: str = ""
    href: str = ""
    struck: bool = False


@dataclass
class Page:
    """One observed page. A part is known by its place in nodes, and to a model as e<place>."""

    nodes: list[Node]
    sign_in: bool = False
    busy: bool = False
    cut: bool = False  # the page was longer than what is read of it
    children: dict[int, list[int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for at, node in enumerate(self.nodes):
            self.children.setdefault(node.parent, []).append(at)

    def path(self, at: int) -> list[int]:
        """The part and every part around it, the nearest first."""
        found = []
        while at >= 0:
            found.append(at)
            at = self.nodes[at].parent
        return found

    def depth(self, at: int) -> int:
        return len(self.path(at))

    def meet(self, one: int, other: int) -> int:
        """The smallest part that holds both."""
        around = set(self.path(other))
        return next(at for at in self.path(one) if at in around)

    def leaves(self, at: int) -> list[int]:
        below = self.children.get(at, [])
        return [leaf for child in below for leaf in self.leaves(child)] if below else [at]

    def text(self, at: int) -> str:
        return " ".join(filter(None, (self.nodes[leaf].text for leaf in self.leaves(at))))


def read_page(text: object) -> Page | None:
    """What OBSERVE_JS gave, or None when it is anything else. The page is untrusted: a wrong
    type is None, and never raised."""
    try:
        data = json.loads(text)
        nodes = []
        for at, value in enumerate(data["nodes"]):
            parent = value["parent"]
            if type(parent) is not int or not (parent == -1 if at == 0 else 0 <= parent < at):
                return None
            texts = [value.get(name, "") for name in ("role", "text", "label", "href")]
            if not all(isinstance(part, str) for part in texts):
                return None
            nodes.append(Node(parent, *texts, struck=value.get("struck") is True))
        return Page(nodes, data["sign_in"] is True, data["busy"] is True, data["cut"] is True) if nodes else None
    except Exception:  # not JSON, not the shape, or nested too deep
        return None


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATE = re.compile(
    rf"\b(?:{_MONTH} \d{{1,2}}(?:st|nd|rd|th)?,? \d{{4}}|\d{{1,2}}(?:st|nd|rd|th)? {_MONTH},? \d{{4}}|\d{{4}}-\d{{2}}-\d{{2}})\b", re.I
)
AMOUNT = re.compile(r"(?:[$€£¥₹] ?|\b(?:USD|EUR|GBP) ?)\d[\d.,]*\d|(?:[$€£¥₹] ?)\d\b|\b\d[\d.,]*\d ?(?:€|£|kr\b|USD\b|EUR\b|GBP\b)", re.I)

# The common words of a shop's account pages. None is a usual name: May, Mark, Will, Bill,
# Rose and the like are left out on purpose, and are hidden with the rest.
WORDS = frozenset(
    """a about account add address again all also amount an and any are arrived arriving as at back basket before
    billing bought box browsing buy by call cancel canceled cancelled card cart charged colour color complete completed contact
    credit customer customers date day days deals delivered delivery details discount download each eligible email empty ending
    estimated exchange explore filter find for free from get gift gifts have haven't you've help here hidden hide history ideas
    if in includes inspired invoice is it item items last like list load looking manage message method model month months more
    most need new next no not nothing now number of off on online open options or order ordered orders original our out package
    paid past payment pending per phone picked pickup placed plan points popular previous price print processing product
    products protection purchase purchased purchases qty quantity rate ready receipt receipts recent recently recipient
    recommended refund refunded related reorder return returned returns review reviews right sale save saved search see seller
    sent service shipment shipped shipping ship shop shopping show signed similar size sku sold sorry sponsored status store
    style subtotal suggested support tax thank thanks that the these this to today top total track trending unit units view
    viewed visit was way we were what when who window wish with year years yet you your past favorites favourites wishlist
    been any order's customers' haven’t you’ve""".split()
)
_WORD = re.compile(r"\S*\d\S*|[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)
# Words that say the text beside them is about a person or how they pay.
_ABOUT = (
    r"recipient|ship(?:ped|ping)? to|deliver(?:ed)? to|sent to|sold to|bill(?:ed|ing)?(?: to)?|(?:\w+ )?address|customer|buyer"
    r"|payment(?: method)?|paid with|card|e-?mail|phone|signed in(?: as)?|account holder|gift (?:for|to|from|message)|attn|name"
)
_PERSONAL_LABEL = re.compile(rf"(?:{_ABOUT}) ?:?", re.I)
_PERSONAL_START = re.compile(rf"(?:(?:{_ABOUT}) ?:|ship(?:ped)? to|deliver(?:ed)? to|sent to|sold to|billed to|paid with|signed in|gift (?:for|message))\b", re.I)
_PERSONAL_PATH = re.compile(r"/(?:u|users?|people|person|profiles?|members?|customers?|recipients?|address(?:es)?|contacts?)(?:/|$)", re.I)
_CONTACT = re.compile(r"\S+@\S+|\+?\d[\d ().-]{7,}\d")


def names_may_be_shown(provider: Provider) -> bool:
    """Whether a provider may be sent the names on a page: only a private one."""
    return provider.private


def personal(page: Page, at: int) -> bool:
    """Whether the page marks a part as being about a person: by its own label or address, by
    the words right before it, or by the first words of a part around it that has no price."""
    node = page.nodes[at]
    if _PERSONAL_LABEL.fullmatch(node.text):
        return False  # the label itself says nothing of anyone
    if _PERSONAL_LABEL.match(node.label) or _PERSONAL_PATH.search(node.href) or _PERSONAL_START.match(node.text):
        return True
    if _CONTACT.search(DATE.sub("", node.text)):
        return True
    for inner, outer in zip(page.path(at), page.path(at)[1:]):
        beside = page.children[outer]
        before = beside[: beside.index(inner)]
        if before and _PERSONAL_LABEL.fullmatch(page.text(before[-1])):
            return True
        around = page.text(outer)
        if outer == 0 or AMOUNT.search(around) or DATE.search(around):
            return False
        first = page.nodes[page.leaves(outer)[0]].text
        if _PERSONAL_LABEL.match(page.nodes[outer].label) or _PERSONAL_LABEL.fullmatch(first) or _PERSONAL_START.match(first):
            return True
    return False


class _Hider:
    """Writes the texts of one page as they may be sent."""

    def __init__(self, names: bool, known: tuple[str, ...]) -> None:
        self.names, self.numbers = names, {}
        self.known = re.compile("|".join(re.escape(k) for k in known if k.strip()) or r"(?!)", re.I)

    def number(self, text: str) -> str:
        """A long number as #1, #2 and so on: the same number is the same mark."""
        return f"#{self.numbers.setdefault(text.casefold(), len(self.numbers) + 1)}"

    def words(self, text: str) -> str:
        """A text without dates or amounts: a long number as its mark, and with names hidden
        every word that is not a common one as a count of words."""

        def one(match: re.Match) -> str:
            word = match.group()
            if any(c.isdigit() for c in word):
                return word if len(word) <= 2 and word.isdigit() else self.number(word)
            return word if self.names or word.casefold() in WORDS else "\0"

        text = self.known.sub("[personal]", _CONTACT.sub("[personal]", text)) if self.names else text
        def count(run: re.Match) -> str:
            hidden = run.group().count("\0")
            return f"[{hidden} word{'s' * (hidden > 1)}]"

        return re.sub(r"\0(?:[^\w#\0]*\0)*", count, _WORD.sub(one, text))

    def text(self, text: str) -> str:
        """A text with its dates and amounts as they are, and the rest hidden as it has to be."""
        text = text.replace("\0", "").replace("[", "(").replace("]", ")")
        found, at = [], 0
        for match in sorted([*DATE.finditer(text), *AMOUNT.finditer(text)], key=lambda m: m.start()):
            if match.start() >= at:
                found += [self.words(text[at : match.start()]), match.group()]
                at = match.end()
        return "".join((*found, self.words(text[at:]))).replace("<", "‹").replace(">", "›")

    def path(self, href: str) -> str:
        """The shape of a link's address: its common words, and nothing else of it."""
        path = re.sub(r"^https?://[^/]*|[?#].*$", "", href)
        parts = [p if p.casefold() in WORDS else "#" if any(c.isdigit() for c in p) else "_" for p in path.split("/") if p]
        return "/" + "/".join(parts[:4])


def view(page: Page, names: bool = False, known: tuple[str, ...] = ()) -> str:
    """The page as a model may see it: one line for each part, set in under the part it is in.
    known are texts the caller knows to be personal, such as the account's own name."""
    hider, lines = _Hider(names, known), []
    for at, node in enumerate(page.nodes):
        parts = [f"{'  ' * (page.depth(at) - 1)}e{at} {node.role if node.role.isalpha() else 'group'}"]
        if node.label:
            parts.append(f"({hider.text(node.label)})")
        if node.href:
            parts.append(hider.path(node.href))
        if node.struck:
            parts.append("crossed-out")
        if node.text:
            parts.append(": " + ("[personal]" if personal(page, at) else hider.text(node.text)))
        lines.append(" ".join(parts).replace(" : ", ": "))
    return "\n".join(lines)
