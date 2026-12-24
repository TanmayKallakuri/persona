"""The script that reads a page's text, for the signed-in reader.

READ_PAGE_JS is read-only. It returns an object with three parts:

- text: three blocks joined by newlines and cut to 30,000 characters. First one line for
  each read-only or disabled field that is shown and holds a value, as "label: value".
  Then one line for each table row that is shown, its cells joined by tabs. Then
  document.body.innerText.
- fields and rows: how many lines the first two blocks hold.

An editable field, a password field and a hidden field are never read.

READ_HISTORY_JS is read-only too. It reads one page that lists orders, whatever the shop's
layout: it looks for the smallest parts of the page that hold one order date, a price and a
name, and knows no shop. What it cannot tell from the page's structure it leaves unread:

- A name is a product's only when the page says so of that very text: its column, its label,
  a link to a product's address, or microdata. A link, a heading, a quantity or a price
  beside a text says nothing about whose text it is. A label that says anything else, a
  person's page or a person's microdata comes before all of these.
- A date and an item are one order's when they share a table row, or an entry, article,
  section, named or repeated part that holds them both. That is not enough when the date
  stands in a section of its own, or the item under a title or label that is not an order's:
  such parts only stand side by side. Rows of one table are joined by a heading of their
  group of rows, by the order's number in each, or by a table that is named the order.
- A price is the one labelled as the price of one, or the only one the item shows. Two
  prices nothing explains, and one price for several units, are a doubt too.

It returns an object of the same shape:

- text: JSON, cut to whole orders within 30,000 characters. kind is orders, empty or
  unread. orders holds each order's date, number and items, and each item's names, prices
  and quantity, as the page shows them. unread counts the parts that look like a purchase
  and could not be read for sure.
- fields is 0 and rows is the number of orders.

kind is empty only when the page itself says there are no orders and shows no date and no
price. A page it cannot make out is unread, never empty. Nothing outside an order's items
is in the text except the order's own date and number.

This module imports nothing from Browser Use, so the worker and tests_browser use the same
text.
"""

from __future__ import annotations

MAX_PAGE_CHARS = 30_000
MAX_FIELDS = 100
MAX_ROWS = 300

READ_PAGE_JS = r"""(() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  if (!document.body) return {text: '', fields: 0, rows: 0};
  const skip = /card|cvv|cvc|iban|account.?num|routing|passw|secret|token|code/i;
  const fields = [];
  for (const f of document.querySelectorAll('input, textarea')) {
    if (fields.length >= 100) break;
    const type = (f.getAttribute('type') || 'text').toLowerCase();
    if (f.tagName === 'INPUT' && !['text', 'date', 'datetime-local', 'number'].includes(type)) continue;
    if (!(f.readOnly || f.disabled) || !shown(f)) continue;
    const value = clean(f.value).slice(0, 300);
    if (!value) continue;
    const label = clean((f.labels && f.labels[0] && f.labels[0].innerText) || f.getAttribute('aria-label')).slice(0, 100);
    if (skip.test([label, f.id, f.name, f.getAttribute('autocomplete') || ''].join(' '))) continue;
    fields.push(label ? label + ': ' + value : value);
  }
  const rows = [];
  for (const tr of document.querySelectorAll('tr')) {
    if (rows.length >= 300) break;
    if (!shown(tr)) continue;
    const cells = Array.from(tr.cells, (c) => clean(c.innerText)).filter(Boolean);
    if (cells.length) rows.push(cells.join('\t'));
  }
  const text = [...fields, ...rows, document.body.innerText || ''].join('\n').slice(0, 30000);
  return {text, fields: fields.length, rows: rows.length};
})()
"""

READ_HISTORY_JS = r"""(() => {
  const MAX_CHARS = 30000;
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const give = (kind, orders, unread) => ({text: JSON.stringify({kind, orders, unread}), fields: 0, rows: orders.length});
  if (!document.body) return give('unread', [], 0);

  // What a cell's text can be.
  const MONTH = '(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\\.?';
  const DATE = new RegExp('\\b(?:' + MONTH + ' \\d{1,2}(?:st|nd|rd|th)?,? \\d{4}|\\d{1,2}(?:st|nd|rd|th)? ' + MONTH + ',? \\d{4}|\\d{4}-\\d{2}-\\d{2})(?!\\d)', 'gi');
  const NUMERIC_DATE = /\b\d{1,2}[\/.-]\d{1,2}[\/.-]\d{2,4}\b/;
  const CURRENCY = /[$\u20ac\u00a3\u00a5\u20b9]|\b(?:USD|EUR|GBP|CAD|AUD|NZD|INR|JPY|CHF|SEK|NOK|DKK|PLN|kr)\b/i;
  const PRICE = /^[^0-9]{0,4}[0-9](?:[0-9.,']*[0-9])?[^0-9]{0,4}$/;
  const PLACED = /\b(?:order(?:ed)?|purchased?|placed|bought)\b/i;
  const OTHER_DATE = /deliver|arriv|ship|return|refund|expect|estimat|\bdue\b|cancel|expir|renew|pick(?:ed)?[ -]?up|releas|warrant|protect|review|member|print|updat|since|until|before|\bby\b/i;
  const TOTAL = /total|tax|shipping|delivery|discount|saving|\bsaved?\b|refund|credit|fee\b|balance|points|reward|was\b|list price|regular|deposit|\btip\b|coupon|promo/i;
  // The price of one unit, and words that may as well mean the price of all of them.
  const UNIT_LABEL = /^(?:(?:(?:unit|item|product|your|sale|our) )?price(?: each| per (?:item|unit))?(?: \([a-z]{3}\))?|(?:price )?each|per (?:item|unit)) ?:?$/i;
  const LOOSE_LABEL = /^(?:cost|(?:you )?paid|amount|charged?) ?:?$/i;
  const EACH = /^(.*\d) ?(?:each|ea\.?|\/ ?(?:each|ea\.?|unit|item)|per (?:item|unit))$/i;
  // A column, or the label of one text, that says the text is what was bought. Name and the
  // like do not: the text may be the person's, and needs evidence of its own.
  const PRODUCT_COLUMN = /^(?:(?:product|item|article)s?(?: (?:name|title|description|details?|purchased|ordered))?|description)$/i;
  const PRODUCT_FIELD = /^(?:product|item|article)(?: (?:name|title|description|purchased|ordered))? ?:?$/i;
  const OPEN_COLUMN = /^(?:name|title|details?|purchase|\?)$/i;
  // The address of one product. A second part has to share a word with the text: the pages
  // about a product, such as its reviews, stand there too.
  const PRODUCT_PATH = /(?:^|\/)(?:products?|items?)\/([^\/]+)(?:\/([^\/]+))?\/?$/i;
  const PRODUCT_PROP = /^(?:name|url|item|itemoffered|ordereditem|product|title)$/i;
  // What is about a person, a seller or an address, whatever stands beside it.
  const PERSON_PATH = /^(?:mailto|tel):|(?:^|\/)(?:u|users?|people|person|profiles?|members?|customers?|recipients?|buyers?|contacts?|address(?:es)?|sellers?)(?:\/|$)/i;
  const PERSON_TYPE = /\/(?:Person|Organization|PostalAddress|ContactPoint)$/i;
  const PERSON_WORD = /recipient|customer|buyer|purchaser|seller|sender|person|people|member|profile|contact|address/i;
  // A part of the page that says it is one order. order-1 and order-last only set a place.
  const ORDER_WORD = /^(?:order|purchase)(?:[-_]{0,2}(?:card|group|box|row|entry|tile|block|panel|record|item|details?|summary))?$/i;
  // The titles a part of an order can have. Under any other title a part is its own.
  const ORDER_TITLE = /^(?:your )?(?:order|purchase)(?: (?:number|no\.?|id|placed|date|details?|summary|contents|items?|from|of|on))*[ :#]*(?:[a-z-]*\d[\w-]*)?$/i;
  const ITEMS_TITLE = /^(?:the |your )?(?:(?:ordered |purchased )?(?:items?|products?|articles?)(?: details?)?(?: ?#?\d+(?: of \d+)?)?(?: (?:you )?(?:ordered|purchased|bought))?|(?:order|purchase) (?:items?|products?))(?: (?:in|from|of) (?:this|your|the) (?:order|purchase|shipment))? ?:?$/i;
  const ORDER_ITEMS_TITLE = /\b(?:this|your|the) (?:order|purchase)\b|\b(?:order|purchase)(?:ed|d)? (?:items?|products?)\b/i;
  const SHIPMENT_TITLE = /^(?:shipment|package|parcel|delivery|box)(?: ?#?\d+)?(?: of \d+)? ?:?$/i;
  const STATUS_TITLE = /^(?:order )?(?:delivered|shipped|arriving|arrived|processing|preparing|picked up|ready for pick-?up|completed?|returned|refunded|in transit|out for delivery|on (?:its|the) way)(?: (?:on|by|to|at|in|from|between|today|tomorrow|yesterday|soon)\b.*)?$/i;
  const NUMBER_LABEL = /^(?:order|purchase|transaction|confirmation)(?: ?(?:number|no\.?|id|#))? ?[:#]?$/i;
  const NUMBER = /^#? ?([a-z0-9][a-z0-9-]{3,39})$/i;
  const NUMBER_IN = /^(?:order|purchase|transaction|confirmation) ?(?:number|no\.?|id|#)? ?[:#]? ?#?([a-z0-9][a-z0-9-]{3,39})$/i;
  const NUMBER_ALONE = /^# ?([a-z0-9-]{3,39})$/i;
  const QUANTITY_LABEL = /^(?:qty\.?|quantity) ?:?$/i;
  const QUANTITY = /^(?:(?:qty\.?|quantity) ?:? ?|x ?)(\d{1,3})$|^(\d{1,3}) ?x$/i;
  // The cell after one of these is about the person or the payment.
  const PERSON_LABEL = /^(?:ship(?:ped|ping)?(?: to)?|deliver(?:ed|y)? to|(?:shipping|delivery|billing) address|address|recipient|sold (?:to|by)|seller|bill(?:ed|ing)?(?: to)?|payment(?: method)?|paid (?:with|by)|card|e-?mail|phone|account(?: holder)?|customer|name|by|brand) ?:?$/i;
  const PERSON = /^(?:name|recipient|customer|attn\.?|to|for|from) ?:|^gift (?:for|to|from)\b|^[a-z' ]{0,24}\b(?:to|for|from|by) ?:|@|\b\d{3}[-. )]{1,2}\d{3}[-. ]\d{4}\b|\b[A-Z]{2} \d{5}(?:-\d{4})?\b|\bending in\b|\b(?:visa|mastercard|amex|paypal)\b|^(?:ship(?:ped|ping)?|deliver(?:ed|y)?|sold|bill(?:ed|ing)?|paid|pay)(?: address| method)? ?(?:to|by|with|:)|^\d+ [\w .]+ (?:st|street|ave|avenue|rd|road|blvd|boulevard|lane|ln|dr|drive|way|ct|court)\b\.?/i;
  const VERB = '(?:view|see|show|hide|track|buy|order|reorder|write|leave|get|print|download|cancel|contact|return|replace|add|manage|share|edit|start|request|rate|review|report|archive|read|open|go|learn|need|shop)';
  const ACTION = new RegExp('^' + VERB + '(?: (?:it|this|these|your|my|the|a|an|all|more|less|again|orders?|items?|products?|packages?|details?|invoices?|receipts?|reviews?|similar|to|cart|basket|lists?|or|and|&|support|seller|help|with|shipment|delivery|status|purchases?|returns?|refunds?|feedback|replace|replacement|exchange|now|for|on|in|store|pick|up|protection|plan|gift|options?|eligible|problem|a))*[ .:!>\u203a\u00bb]*$', 'i');
  const NOISE = /^(?:(?:order|purchase|item|items|product|description|name|title|date|price|cost|amount|qty|quantity|total|subtotal|tax|status|details?|actions?|invoice|receipt|number|no|id|#)(?: (?:date|placed|number|no\.?|id|#|total|details?|status|history|name))* ?[:#]?|(?:order )?(?:delivered|shipped|arriving|arrived|processing|preparing|picked up|ready for pick-?up|completed?|returned|refunded|cancell?ed|in transit|out for delivery|on (?:its|the) way|pending|open|closed|paid)\b.{0,40}|(?:in[- ]store|online|store|web) (?:purchase|order|pick-?up)|\d+ (?:items?|products?|orders?|units?)|(?:colou?r|size|style|model|sku|upc|item|format|platform|condition|variant|qty|quantity|brand|warranty|return|returns?(?: window)?|eligible|rating) ?(?:number|no\.?|#)? ?[:#].*|(?:eligible for|return (?:window|by|or)|non-returnable).*|(?:just now|today|yesterday|free|new|sale|new arrival|in stock|out of stock|sold out))$/i;
  const CANCELLED = /^(?:order |item )?(?:was )?cancell?ed\b/i;
  // What the shop shows beside the orders: suggestions and advertisements.
  const SUGGESTED = /recommend|suggest|sponsored|advertis|inspired by|customers (?:who|also)|people also|you (?:may|might|could)(?: also)? (?:like|need|want)|also (?:like|bought|viewed)|frequently bought|similar (?:items|products)|related (?:items|products)|more (?:items|to|like|from)|top picks|picks for you|for you\b|best[- ]?sellers?|trending|popular|recently viewed|keep shopping|(?:buy|order|shop) (?:it |them )?again|deals\b|explore/i;
  const SUGGESTED_TEXT = /^(?:recommended|suggested|sponsored|advertisement|inspired by|customers (?:who|also)|people also|you (?:may|might|could)(?: also)? (?:like|need|want)|frequently bought|similar (?:items|products)|related (?:items|products)|top picks|recently viewed)\b/i;
  const NO_ORDERS = /^(?:(?:hmm|sorry|oops)[,.! ]+)?(?:(?:it )?looks like )?(?:you (?:currently |still )?(?:have no|haven['\u2019]t (?:made|placed) any|have not (?:made|placed) any|don['\u2019]t have any|do not have any)|there are no|no) (?:past |previous )?(?:orders|purchases|purchase history|order history)(?: (?:yet|to show|to display|(?:on|in) (?:your|this) account|with us))*[.!]?$/i;
  const SCOPED = /(?:last|past) (?:\d+|few|six|three|twelve|year|month|week)|\b(?:19|20)\d\d\b|\bfilter|\bsearch results/i;

  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'NAV', 'ASIDE', 'DIALOG', 'IFRAME', 'OBJECT', 'EMBED', 'SVG', 'CANVAS', 'VIDEO', 'AUDIO', 'PICTURE', 'IMG', 'S', 'DEL', 'STRIKE']);
  const SKIP_ROLE = /^(?:navigation|complementary|contentinfo|banner|dialog|alertdialog|button|search|menu|menubar|tablist|progressbar)$/i;
  const seen = (el) => {
    if (typeof el.checkVisibility === 'function' && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return getComputedStyle(el).display === 'contents';
    return getComputedStyle(el).visibility !== 'hidden';
  };
  const skipped = (el) => {
    const tag = el.tagName.toUpperCase();
    if (SKIP.has(tag) || SKIP_ROLE.test(el.getAttribute('role') || '')) return true;
    if ((tag === 'HEADER' || tag === 'FOOTER') && !el.closest('main, article, section, [role=main]') ) {
      // The page's own banner and footer. One inside a part of the page belongs to it.
      if (el.parentElement === document.body || el.parentElement.parentElement === document.body) return true;
    }
    if (el.getAttribute('aria-hidden') === 'true' || !seen(el)) return true;
    return getComputedStyle(el).textDecorationLine.includes('line-through');
  };
  const heading = (el) => /^H[1-6]$/.test(el.tagName) || el.getAttribute('role') === 'heading';
  const inline = (el) => getComputedStyle(el).display.startsWith('inline') && el.tagName !== 'A' && !heading(el);

  // The title of a list of orders. The part under it is the list and not one order.
  const LIST_TITLE = /^(?:(?:your|my|recent|past|previous|all|online) )*(?:orders|purchases|(?:order|purchase|shopping) history)\b/i;

  // The page as cells: each is one run of text as a person sees it, with its element.
  const dates = (text) => text.match(DATE) || [];
  const squeeze = (text) => text.replace(/\s+/g, '');
  const priced = (text) => PRICE.test(squeeze(text)) && squeeze(text).length <= 20 && !/^[-\u2212\u2013(]/.test(text) && CURRENCY.test(text);
  const value = (text) => priced(text) || (dates(text).length === 1 && text.length <= 25);
  const texts = (node, out) => {
    if (node.nodeType === 3) out.push(node.data);
    else if (node.nodeType === 1 && node.tagName === 'BR') out.push(' ');
    else if (node.nodeType === 1 && !skipped(node)) for (const child of node.childNodes) texts(child, out);
    return out;
  };
  // A number that runs over from one element into the next, as in 24 and a raised 50, is
  // not the number a person sees. Such a cell is used for nothing.
  const joined = (parts) => parts.some((part, i) => i > 0 && /\d$/.test(parts[i - 1]) && /^[.,]?\d/.test(part));
  const flat = (el) => Array.from(el.children).every((c) => c.tagName === 'BR' || skipped(c) || ((inline(c) || c.tagName === 'A') && flat(c)));
  const holdsValue = (el) => Array.from(el.querySelectorAll('*')).some((c) => value(clean(texts(c, []).join(''))));
  const cells = [];
  const put = (el, nodes) => {
    const parts = nodes.flatMap((node) => texts(node, [])).filter((part) => part !== '');
    const text = clean(parts.join(''));
    if (text) cells.push({el, text, broken: joined(parts)});
  };
  const walk = (el) => {
    const own = Array.from(el.childNodes).some((node) => node.nodeType === 3 && clean(node.data));
    // A heading or a link is one text, unless it is made of several parts and nothing else:
    // those may say different things.
    const several = !own && Array.from(el.children).filter((c) => clean(texts(c, []).join(''))).length > 1;
    if ((heading(el) || el.tagName === 'A') && flat(el) && !several && !holdsValue(el)) return put(el, Array.from(el.childNodes));
    let run = [];
    const flush = () => { if (run.length) put(el, run); run = []; };
    for (const node of el.childNodes) {
      if (node.nodeType === 3) run.push(node);
      else if (node.nodeType !== 1) continue;
      else if (node.tagName === 'BR') flush();
      else if (skipped(node)) continue;
      else if (own && inline(node) && flat(node) && !node.querySelector('a') && !value(clean(texts(node, []).join('')))) run.push(node);
      else { flush(); walk(node); }
    }
    flush();
  };
  walk(document.body);
  for (let i = 0; i + 1 < cells.length; i += 1) {
    const [a, b] = [cells[i], cells[i + 1]];
    if (a.el.parentElement === b.el.parentElement && !/^T[DH]$/.test(a.el.tagName) && priced(a.text) && !/[.,]\d{2}\D*$/.test(a.text) && /^[.,]?\d{2}$/.test(b.text)) a.broken = b.broken = true;
  }

  // A table cell takes its meaning from the heading of its column.
  const heads = new Map();
  const headOf = (el) => {
    const cell = el.closest('td, th'), row = cell && cell.closest('tr'), table = row && row.closest('table');
    if (!table) return '';
    if (!heads.has(table)) {
      const first = Array.from(table.rows).find((r) => r.cells.length > 1 && Array.from(r.cells).every((c) => c.tagName === 'TH'));
      const names = [];
      if (first) for (const c of first.cells) for (let n = 0; n < Math.min(c.colSpan, 20); n += 1) names.push(clean(c.textContent));
      heads.set(table, {first, names});
    }
    const {first, names} = heads.get(table);
    // A row that is shorter or longer than the headings (a cell above reaches into it) has
    // cells that stand under other headings than their own: which one is not known.
    const width = Array.from(row.cells).reduce((sum, c) => sum + c.colSpan, 0);
    if (!first || row === first) return '';
    if (width !== names.length) return '?';
    let column = 0;
    for (const c of row.cells) { if (c === cell) break; column += c.colSpan; }
    return names[column] || '';
  };

  // Take out what is suggested or advertised, before anything is read as an order.
  const pathOf = (el) => { const path = []; for (let e = el; e; e = e.parentElement) path.push(e); return path; };
  const orderDate = (cell) => dates(cell.text).length === 1 && !OTHER_DATE.test(cell.text);
  const out = new Set();
  const dropAll = (el) => { for (const c of cells) if (el.contains(c.el)) out.add(c); };
  const dated = (el) => cells.some((c) => el.contains(c.el) && orderDate(c));
  for (const el of document.querySelectorAll('[aria-label]')) {
    if (!/^(?:A|BUTTON|INPUT)$/.test(el.tagName) && SUGGESTED.test(el.getAttribute('aria-label')) && !dated(el)) dropAll(el);
  }
  for (const cell of cells) {
    const title = cell.el.closest('h1, h2, h3, h4, h5, h6, [role=heading]');
    const suggests = title ? SUGGESTED.test(cell.text) && !cell.el.closest('a') && !title.querySelector('a') : SUGGESTED_TEXT.test(cell.text) && !cell.el.closest('a');
    if (!suggests || cell.text.length > 80) continue;
    // The part it stands at the top of, and what follows it up to the next dated part.
    let part = title || cell.el;
    const leads = (el) => { const first = cells.find((c) => el.contains(c.el)); return first === cell; };
    while (part.parentElement && part.parentElement !== document.body && leads(part.parentElement) && !dated(part.parentElement)) part = part.parentElement;
    dropAll(part);
    for (let next = part.nextElementSibling; next && !dated(next); next = next.nextElementSibling) dropAll(next);
  }

  const kept = cells.filter((cell) => !out.has(cell));
  // Each cell's part in an order.
  const meet = (a, b) => pathOf(a).find((el) => el.contains(b));
  const labelBefore = (i) => {
    const label = i > 0 ? kept[i - 1] : null, cell = kept[i];
    if (!label || label.broken || label.text.length > 40) return '';
    // The last words of one part do not label the first cell of the next: the end of one
    // order is not about the order below it.
    const both = meet(cell.el, label.el);
    const part = pathOf(cell.el).find((el) => el.parentElement === both);
    return part && part !== cell.el && kept.filter((c) => part.contains(c.el)).length > 2 ? '' : label.text;
  };
  const inner = new Map();
  for (const cell of kept) for (const el of pathOf(cell.el)) inner.has(el) ? inner.get(el).push(cell) : inner.set(el, [cell]);
  const inside = (el) => inner.get(el) || [];
  // What an element is called: its own label, or the text of the elements it names for it.
  const called = (el) => clean((el.getAttribute('aria-labelledby') || '').split(/\s+/).map((id) => {
    const named = id && document.getElementById(id);
    return named ? named.textContent : '';
  }).join(' ')) || clean(el.getAttribute('aria-label'));
  // Whether a label says that a text is a product's ('product'), something else ('other'),
  // or only the text again ('').
  const judge = (label, text) => {
    const [l, t] = [label.toLowerCase(), text.toLowerCase()];
    if (!l || l === t || (t.startsWith(l) && l.length * 2 >= t.length)) return '';
    const at = l.indexOf(t), first = clean(at < 0 ? label : label.slice(0, at)), last = at < 0 ? '' : label.slice(at + text.length);
    if (PRODUCT_FIELD.test(first)) return 'product';
    return (first && !ACTION.test(first)) || PERSON_WORD.test(last) ? 'other' : '';
  };
  // All that the page says of one text and of nothing else.
  const said = (cell, i, before) => {
    const found = [];
    for (let el = cell.el; el && el !== document.body && inside(el).length === 1; el = el.parentElement) {
      for (const label of [called(el), ...['data-label', 'data-th', 'data-title', 'title'].map((name) => clean(el.getAttribute(name)))]) found.push(judge(label, cell.text));
      const props = clean(el.getAttribute('itemprop')).split(' ').filter(Boolean);
      if (props.some((prop) => !PRODUCT_PROP.test(prop))) found.push('other');
    }
    const scope = cell.el.closest('[itemscope]'), type = scope ? scope.getAttribute('itemtype') || '' : '';
    if (PERSON_TYPE.test(type)) found.push('other');
    if (/\/Product$/i.test(type) && cell.el.closest('[itemprop~=name]')) found.push('product');
    if (before) {
      // The line before is this text's label when it is a term, heads its row, ends in a
      // colon, or the two stand together alone.
      const line = kept[i - 1].el, th = line.closest('th');
      const term = Boolean(line.closest('dt, label') || (th && th.parentElement.contains(cell.el))) || /:$/.test(before);
      const pair = inside(meet(cell.el, line)).length === 2;
      if ((term || pair) && PRODUCT_FIELD.test(before)) found.push('product');
      else if (term && !ITEMS_TITLE.test(before) && !NOISE.test(before)) found.push('other');
    }
    return found;
  };
  // Whether an address is one product's.
  const productLink = (path, text) => {
    const parts = PRODUCT_PATH.exec(path);
    if (!parts || !parts[2]) return Boolean(parts);
    const words = new Set(`${parts[1]}-${parts[2]}`.toLowerCase().split(/[^\p{L}\p{N}]+/u));
    return text.toLowerCase().split(/[^\p{L}\p{N}]+/u).some((word) => word.length > 2 && words.has(word));
  };
  kept.forEach((cell, i) => {
    const text = cell.text, head = headOf(cell.el), before = head ? '' : labelBefore(i);
    const found = dates(text);
    cell.kind = '';
    if (cell.broken) { cell.kind = 'broken'; return; }
    if (cell.el.closest('th') && !cell.el.closest('th[scope=row], th[scope=rowgroup]')) return;
    if (PERSON.test(text) || PERSON_LABEL.test(text) || PERSON_LABEL.test(before) || (PERSON_LABEL.test(head) && !OPEN_COLUMN.test(head))) { cell.kind = 'aside'; return; }
    if (found.length) {
      const own = text.replace(found[0], ' ');
      // A label stands before its date. A name that happens to hold such a word does not.
      const label = [own, head, /[:]$/.test(before) || before.split(' ').length <= 3 ? before : ''].join(' ');
      if (found.length > 1 || own.length > 40 || OTHER_DATE.test(label)) return;
      cell.kind = 'date';
      cell.date = found[0];
      cell.placed = PLACED.test(label);
      return;
    }
    const split = /^([a-z][a-z ]{0,30}?) ?:? ?((?:[A-Z]{3} ?)?[^a-z\s]{0,3} ?[0-9].*)$/i.exec(text);
    const each = EACH.exec(text), bare = each ? each[1] : text;
    const label = split && !priced(bare) ? split[1] : '', rest = label ? split[2] : bare;
    const amount = label && EACH.test(rest) ? EACH.exec(rest)[1] : rest;
    if (priced(amount) || (/price|cost|each|amount/i.test(head) && PRICE.test(squeeze(text)) && /[.,]\d{2}$/.test(text))) {
      const says = label || head || (/^[a-z -]+:?$/i.test(before) && before.split(' ').length <= 4 ? before : '');
      if (TOTAL.test(says)) { cell.kind = /total/i.test(says) ? 'total' : ''; return; }
      const unit = UNIT_LABEL.test(says) || EACH.test(text);
      if (label && !unit && !LOOSE_LABEL.test(label)) return;
      cell.kind = 'price';
      cell.price = clean(amount);
      cell.unit = unit;
      return;
    }
    const number = NUMBER_IN.exec(text) || NUMBER_ALONE.exec(text) || (NUMBER_LABEL.test(before) || NUMBER_LABEL.test(head) ? NUMBER.exec(text) : null);
    if (number && /\d/.test(number[1])) { cell.kind = 'number'; cell.number = number[1]; return; }
    const quantity = QUANTITY.exec(text) || (QUANTITY_LABEL.test(before) || QUANTITY_LABEL.test(head) ? /^(\d{1,3})$/.exec(text) : null);
    if (quantity) { cell.kind = 'quantity'; cell.quantity = quantity[1] || quantity[2]; return; }
    if (CANCELLED.test(text)) { cell.kind = 'cancelled'; return; }
    if (!/\p{L}{2}/u.test(text) || ACTION.test(text) || NOISE.test(text) || CURRENCY.test(text)) return;
    if (UNIT_LABEL.test(text) || LOOSE_LABEL.test(text)) return;
    const title = cell.el.closest('h1, h2, h3, h4, h5, h6, [role=heading]');
    const next = kept[i + 1] ? kept[i + 1].text : '';
    // A few plain words right before a date or an amount that say what it is.
    if (!title && !cell.el.closest('a') && text.split(' ').length <= 4
      && ((dates(next).length && OTHER_DATE.test(text)) || (priced(next) && TOTAL.test(text)))) return;
    const link = cell.el.closest('a') || Array.from(cell.el.querySelectorAll('a')).find((a) => clean(a.textContent) === text);
    const address = (link ? link.getAttribute('href') || '' : '').replace(/^https?:\/\/[^\/]*|[?#].*$/gi, '');
    const labels = said(cell, i, before);
    // Under any other column than a product's or an open one, a text is what the column says.
    if (labels.includes('other') || PERSON_PATH.test(address) || (head && !PRODUCT_COLUMN.test(head) && !OPEN_COLUMN.test(head))) { cell.kind = 'aside'; return; }
    cell.kind = 'name';
    // 2 when the page says it of this text, 1 when only its column does, 0 when nothing does.
    cell.product = labels.includes('product') || productLink(address, text) ? 2 : PRODUCT_COLUMN.test(head) ? 1 : 0;
    cell.rank = cell.product ? 4 : title ? 3 : link ? 2 : 1;
  });
  // Where the page labels its order dates, a date with no label is some other date.
  if (kept.some((cell) => cell.placed)) for (const cell of kept) if (cell.kind === 'date' && !cell.placed) cell.kind = '';

  // The smallest parts of the page that hold a date, a price and a name.
  const held = new Map();
  for (const cell of kept) if (cell.kind) for (const el of pathOf(cell.el)) {
    if (!held.has(el)) held.set(el, []);
    held.get(el).push(cell);
  }
  const of = (el, kind) => (held.get(el) || []).filter((cell) => cell.kind === kind);
  const amount = (el) => of(el, 'price').length + of(el, 'broken').length > 0;
  // A part that holds an order date, a price and a product's name, and one that has a price
  // and any text at all: an item, or something that looks like one.
  const whole = (el) => of(el, 'date').length > 0 && amount(el) && of(el, 'name').some((cell) => cell.product);
  const entry = (el) => amount(el) && of(el, 'name').length + of(el, 'aside').length > 0;
  // What looks like an order and is not whole: each smallest such part is one not read.
  const looks = (el) => of(el, 'date').length > 0 && (amount(el) || of(el, 'total').length > 0 || of(el, 'number').length > 0 || of(el, 'name').some((cell) => cell.rank > 1));
  const lost = (el) => Array.from(el.children).filter(looks).reduce((sum, child) => sum + lost(child), 0) || 1;
  let unread = 0;
  const blocks = (el) => {
    if (!whole(el)) return [];
    const children = Array.from(el.children), parts = children.filter(whole);
    if (!parts.length) return [el];
    for (const child of children) if (!whole(child)) unread += looks(child) ? lost(child) : amount(child) ? 1 : 0;
    return parts.flatMap(blocks);
  };
  const itemParts = (el) => {
    const parts = Array.from(el.children).filter(entry);
    return parts.length ? parts.flatMap(itemParts) : [el];
  };
  const distinct = (values) => [...new Map(values.map((v) => [v.toLowerCase(), v])).values()];
  const branchOf = (el, block) => pathOf(el).find((e) => e.parentElement === block) || block;
  // What has to be weighed for one item: everything in its order that is not the order's
  // own line, or, among several items, everything up to where the next item begins.
  const around = (part, block, parts) => {
    const date = of(block, 'date')[0].el, line = branchOf(date, block);
    if (part === block) {
      // A price that stands with the date and apart from the name is the order's.
      const name = of(block, 'name').find((cell) => cell.product).el;
      return held.get(block).filter((cell) => {
        const near = meet(cell.el, date);
        return cell.kind !== 'price' || near === block || near.contains(name);
      });
    }
    if (parts.length === 1) return held.get(block).filter((cell) => (line === block ? cell.el !== block : !line.contains(cell.el)));
    let region = part;
    for (let up = part.parentElement; up !== block && parts.every((o) => o === part || !up.contains(o)); up = up.parentElement) region = up;
    return held.get(region);
  };
  const itemOf = (cells) => {
    const all = (kind) => cells.filter((cell) => cell.kind === kind);
    if (all('broken').length) return null;
    const quantities = distinct(all('quantity').map((cell) => cell.quantity));
    // The one text the page says is the product's. With none, or two, nothing is given:
    // a guess would hand on another's.
    const best = Math.max(0, ...all('name').map((cell) => cell.product));
    const names = best ? all('name').filter((cell) => cell.product === best) : [];
    if (distinct(names.map((cell) => cell.text)).length !== 1 || names[0].text.length > 200) return null;
    const units = all('price').filter((cell) => cell.unit), prices = units.length ? units : all('price');
    if (distinct(prices.map((cell) => cell.price)).length !== 1) return null;
    // A price with no label beside more than one unit may be the price of them all.
    if (!units.length && quantities.some((quantity) => Number(quantity) !== 1)) return null;
    return {
      names: [names[0].text], prices: [prices[0].price], quantity: quantities.length === 1 ? quantities[0] : '',
      name: names[0], price: prices[0],
    };
  };
  // What joins a date and the items under one element. That they stand in it does not.
  const ROOT = 'html, body, main, [role=main]', ROWS = 'table, thead, tbody, tfoot, [role=table], [role=grid], [role=rowgroup]';
  const OWN = 'article, section, li, details, fieldset, [role=article], [role=listitem], [role=group], [role=region]';
  const HEADING = 'h1, h2, h3, h4, h5, h6, [role=heading], legend, caption, summary';
  // The cells of an element that is a title and nothing more: a heading, or a wide row.
  const titleOf = (el) => {
    const own = inside(el);
    if (!own.length || own.some((cell) => cell.kind === 'price' || cell.kind === 'date')) return [];
    const wide = el.tagName === 'TR' && el.cells.length === 1 && (el.cells[0].tagName === 'TH' || el.cells[0].colSpan > 1);
    return wide || own.every((cell) => cell.el.closest(HEADING)) ? own : [];
  };
  const ofOrder = (words) => {
    const rest = clean(words.replace(DATE, ''));
    return !rest || [ORDER_TITLE, ITEMS_TITLE, SHIPMENT_TITLE, STATUS_TITLE, /^(?:date|placed(?: on)?|on)$/i].some((title) => title.test(rest));
  };
  // The titles and labels a cell stands under and the other cell does not, up to the
  // element: of each level the nearest.
  const titlesOver = (cell, block, other) => {
    const found = [];
    for (let el = cell.el; el && el !== block; el = el.parentElement) {
      if ((inside(el).length > 1 || cell.kind === 'date') && called(el)) found.push(called(el));
      for (let up = el.previousElementSibling; up; up = up.previousElementSibling) {
        const own = titleOf(up);
        if (!own.length) continue;
        const both = el.parentElement.contains(other.el) && (up.compareDocumentPosition(other.el) & Node.DOCUMENT_POSITION_FOLLOWING);
        if (!both) found.push(own.map((c) => c.text).join(' '));
        break;
      }
    }
    return found;
  };
  // Whether the item is in a part of the page that is this order's.
  const belongs = (item, block) => {
    const date = of(block, 'date')[0], line = branchOf(date.el, block), branch = branchOf(item.name.el, block);
    const name = item.name.text.toLowerCase();
    const titles = [item.name, item.price].flatMap((cell) => titlesOver(cell, block, date));
    // A label may start with the product itself, or say it after words that are an order's.
    const own = (words) => {
      const at = words.toLowerCase().indexOf(name), first = clean(words.slice(0, Math.max(at, 0)));
      return at === 0 || (at > 0 && (ofOrder(first) || ACTION.test(first)));
    };
    if (!titles.every((words) => own(words) || ofOrder(words))) return false;
    const number = line !== branch && of(line, 'number').some((a) => of(branch, 'number').some((b) => b.number.toLowerCase() === a.number.toLowerCase()));
    if (number || titles.some((words) => ITEMS_TITLE.test(words) && ORDER_ITEMS_TITLE.test(words))) return true;
    // A date in a section of its own, or under a title that is not an order's, is that part's.
    if (!titlesOver(date, block, item.name).every(ofOrder)) return false;
    for (let el = date.el; el !== block; el = el.parentElement) if (el.matches(OWN)) return false;
    if (!block.matches(ROWS)) return true;
    const table = block.closest('table'), title = table && table.caption;
    if (title && ORDER_TITLE.test(clean(title.textContent.replace(DATE, '')))) return true;
    const group = date.el.closest('th[scope=rowgroup]');
    return Boolean(group && group.closest('tbody') === item.name.el.closest('tbody')) || named(block) || repeated(block);
  };
  // The element, and those around it that hold nothing more of an order.
  const weight = (el) => (held.get(el) || []).filter((cell) => cell.kind !== 'aside').length;
  const alike = (block) => {
    const same = [];
    for (let el = block; el && !el.matches(ROOT) && weight(el) === weight(block); el = el.parentElement) same.push(el);
    return same;
  };
  const named = (block) => alike(block).some((el) => ORDER_TITLE.test(clean(called(el).replace(DATE, '')))
    || [...el.classList, el.id, el.getAttribute('data-testid') || ''].some((word) => ORDER_WORD.test(word)));
  const repeated = (block) => alike(block).some((el) => Array.from(el.parentElement.children).some((other) => other !== el && other.tagName === el.tagName && whole(other)));
  // Whether the element is one order's at all, and not the page or its list of orders.
  const oneOrder = (block, parts) => {
    const lists = (el) => LIST_TITLE.test(called(el)) || inside(el).some((cell) => LIST_TITLE.test(cell.text));
    if (block.matches(`tr, [role=row], ${ROWS}`) || named(block) || repeated(block)) return true;
    if (alike(block).some((el) => el.matches('li, [role=listitem]') || (el.matches(OWN) && !lists(el)))) return true;
    // A line that says when the order was placed, right above the one item, when the item's
    // part or the line right after it holds the order's own total or number.
    const date = of(block, 'date')[0], line = branchOf(date.el, block);
    const row = Array.from(block.children).filter((child) => held.has(child)), at = row.indexOf(line), next = row[at + 1];
    const only = (el, kinds) => el && held.get(el).every((cell) => kinds.includes(cell.kind));
    return date.placed && parts.length === 1 && parts[0] !== block && only(line, ['date', 'number']) && next === branchOf(parts[0], block)
      && (of(next, 'total').length > 0 || of(next, 'number').length > 0 || Boolean(only(row[at + 2], ['total'])));
  };
  const orders = [];
  let size = 100;
  for (const block of blocks(document.body)) {
    const placed = distinct(of(block, 'date').map((cell) => cell.date));
    const numbers = distinct(of(block, 'number').map((cell) => cell.number));
    if (placed.length !== 1 || numbers.length > 1) { unread += 1; continue; }
    const line = branchOf(of(block, 'date')[0].el, block);
    // The order's own line is not an item of it.
    const found = itemParts(block).filter((part) => line === block || !line.contains(part)), parts = found.length ? found : [block];
    if (!oneOrder(block, parts)) { unread += 1; continue; }
    const inParts = (cell) => parts.some((part) => part.contains(cell.el));
    // Cancelled for the whole order, or for one item of it: not a purchase.
    if (of(block, 'cancelled').some((cell) => parts.includes(block) || !inParts(cell))) { unread += 1; continue; }
    const items = [];
    let missed = 0;
    for (const part of parts) {
      const item = of(part, 'cancelled').length ? null : itemOf(around(part, block, parts));
      if (item && belongs(item, block)) items.push(item); else missed += 1;
    }
    // A product outside every item part is one the page gave no price for. When it stands
    // with the date, the date may be that product's and not these items'.
    const taken = items.map((item) => item.name.text.toLowerCase());
    const stray = of(block, 'name').filter((cell) => cell.product && !inParts(cell) && !taken.includes(cell.text.toLowerCase()));
    if (!items.length || stray.some((cell) => branchOf(cell.el, block) === line)) { unread += 1; continue; }
    unread += missed + stray.length;
    const order = {date: placed[0], number: numbers[0] || '', items: items.map(({names, prices, quantity}) => ({names, prices, quantity}))};
    size += JSON.stringify(order).length + 1;
    if (size > MAX_CHARS) { unread += 1; continue; }
    orders.push(order);
  }
  if (orders.length) return give('orders', orders, unread);
  if (!unread && looks(document.body)) unread = lost(document.body);

  // No order was read. That is an empty history only when the page says so itself.
  const signIn = Array.from(document.querySelectorAll('input[type=password]')).some(seen);
  const busy = Array.from(document.querySelectorAll('[aria-busy=true], [role=progressbar]')).some(seen);
  const period = Array.from(document.querySelectorAll('select')).some((el) => seen(el) && Array.from(el.selectedOptions).some((o) => SCOPED.test(o.text) || /day|month|year/i.test(o.text)));
  const says = kept.some((cell) => NO_ORDERS.test(cell.text));
  const shows = kept.some((cell) => ['broken', 'number', 'total'].includes(cell.kind) || priced(cell.text) || dates(cell.text).length || NUMERIC_DATE.test(cell.text) || SCOPED.test(cell.text));
  return give(says && !shows && !unread && !signIn && !busy && !period ? 'empty' : 'unread', [], unread);
})()
"""
