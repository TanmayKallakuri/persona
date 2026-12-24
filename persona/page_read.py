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
name, and never for a shop's own class names. It returns an object of the same shape:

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
  const MAX_CHARS = 30000, MAX_NAMES = 5, MAX_PRICES = 3;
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
  const PRICE_LABEL = /^(?:(?:unit|item|your|sale|our) )?(?:price|cost|each|paid|amount)$/i;
  const NUMBER_LABEL = /^(?:order|purchase|transaction|confirmation)(?: ?(?:number|no\.?|id|#))? ?[:#]?$/i;
  const NUMBER = /^#? ?([a-z0-9][a-z0-9-]{3,39})$/i;
  const NUMBER_IN = /^(?:order|purchase|transaction|confirmation) ?(?:number|no\.?|id|#)? ?[:#]? ?#?([a-z0-9][a-z0-9-]{3,39})$/i;
  const NUMBER_ALONE = /^# ?([a-z0-9-]{3,39})$/i;
  const QUANTITY_LABEL = /^(?:qty\.?|quantity) ?:?$/i;
  const QUANTITY = /^(?:(?:qty\.?|quantity) ?:? ?|x ?)(\d{1,3})$|^(\d{1,3}) ?x$/i;
  // The cell after one of these is about the person or the payment.
  const PERSON_LABEL = /^(?:ship(?:ped|ping)?(?: to)?|deliver(?:ed|y)? to|(?:shipping|delivery|billing) address|address|recipient|sold (?:to|by)|seller|bill(?:ed|ing)?(?: to)?|payment(?: method)?|paid (?:with|by)|card|e-?mail|phone|account(?: holder)?|customer|name|by|brand) ?:?$/i;
  const PERSON = /@|\b\d{3}[-. )]{1,2}\d{3}[-. ]\d{4}\b|\b[A-Z]{2} \d{5}(?:-\d{4})?\b|\bending in\b|\b(?:visa|mastercard|amex|paypal)\b|^(?:ship(?:ped|ping)?|deliver(?:ed|y)?|sold|bill(?:ed|ing)?|paid|pay)(?: address| method)? ?(?:to|by|with|:)|^\d+ [\w .]+ (?:st|street|ave|avenue|rd|road|blvd|boulevard|lane|ln|dr|drive|way|ct|court)\b\.?/i;
  const VERB = '(?:view|see|show|hide|track|buy|order|reorder|write|leave|get|print|download|cancel|contact|return|replace|add|manage|share|edit|start|request|rate|review|report|archive|read|open|go|learn|need|shop)';
  const ACTION = new RegExp('^' + VERB + '(?: (?:it|this|these|your|my|the|a|an|all|more|less|again|orders?|items?|products?|packages?|details?|invoices?|receipts?|reviews?|similar|to|cart|basket|lists?|or|and|support|seller|help|with|shipment|delivery|status|purchases?|returns?|refunds?|feedback|replace|replacement|exchange|now|for|on|in|store|pick|up|protection|plan|gift|options?|eligible|problem|a))*[ .:!>\u203a\u00bb]*$', 'i');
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
    if ((heading(el) || el.tagName === 'A') && flat(el) && !holdsValue(el)) return put(el, Array.from(el.childNodes));
    const own = Array.from(el.childNodes).some((node) => node.nodeType === 3 && clean(node.data));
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
    // cells that stand under other headings than their own.
    const width = Array.from(row.cells).reduce((sum, c) => sum + c.colSpan, 0);
    if (!first || row === first || width !== names.length) return '';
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
  kept.forEach((cell, i) => {
    const text = cell.text, head = headOf(cell.el), before = head ? '' : labelBefore(i);
    const found = dates(text);
    cell.kind = '';
    if (cell.broken) { cell.kind = 'broken'; return; }
    if (cell.el.closest('th') && !cell.el.closest('th[scope=row]')) return;
    if (PERSON.test(text) || PERSON_LABEL.test(before) || PERSON_LABEL.test(head)) return;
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
    const label = split && !priced(text) ? split[1] : '', amount = label ? split[2] : text;
    if (priced(amount) || (/price|cost|each|amount/i.test(head) && PRICE.test(squeeze(text)) && /[.,]\d{2}$/.test(text))) {
      if (label && !PRICE_LABEL.test(label)) return;
      if (TOTAL.test(head) || (!label && /^[a-z -]+:?$/i.test(before) && TOTAL.test(before) && before.split(' ').length <= 4)) return;
      cell.kind = 'price';
      cell.price = clean(amount);
      return;
    }
    const number = NUMBER_IN.exec(text) || NUMBER_ALONE.exec(text) || (NUMBER_LABEL.test(before) || NUMBER_LABEL.test(head) ? NUMBER.exec(text) : null);
    if (number && /\d/.test(number[1])) { cell.kind = 'number'; cell.number = number[1]; return; }
    const quantity = QUANTITY.exec(text) || (QUANTITY_LABEL.test(before) || QUANTITY_LABEL.test(head) ? /^(\d{1,3})$/.exec(text) : null);
    if (quantity) { cell.kind = 'quantity'; cell.quantity = quantity[1] || quantity[2]; return; }
    if (CANCELLED.test(text)) { cell.kind = 'cancelled'; return; }
    if (!/\p{L}{2}/u.test(text) || ACTION.test(text) || NOISE.test(text) || CURRENCY.test(text)) return;
    if (/^(?:date|status|order|total|action|deliver|ship|seller|store)/i.test(head)) return;
    cell.kind = 'name';
    cell.rank = /item|product|description|title|name/i.test(head) ? 4 : cell.el.closest('h1, h2, h3, h4, h5, h6, [role=heading]') ? 3 : cell.el.closest('a') ? 2 : 1;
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
  const sold = (el) => (of(el, 'price').length || of(el, 'broken').length) && of(el, 'name').length;
  const whole = (el) => of(el, 'date').length && sold(el);
  let unread = 0;
  const blocks = (el) => {
    if (!whole(el)) return [];
    const children = Array.from(el.children), parts = children.filter(whole);
    if (!parts.length) return [el];
    const undated = children.filter((child) => !whole(child) && sold(child));
    // An order with a number or a product and no price of its own is one that was not read.
    const unpriced = children.filter((child) => of(child, 'date').length && !sold(child)
      && (of(child, 'number').length || of(child, 'name').some((cell) => cell.rank > 1)));
    unread += undated.length + unpriced.length;
    // A date, an amount and a few plain words above parts with items of their own are the
    // heading of an order, not a purchase.
    const headed = (part) => undated.length && part.tagName !== 'TR' && !of(part, 'name').some((cell) => cell.rank > 1);
    unread += parts.filter(headed).length;
    return parts.filter((part) => !headed(part)).flatMap(blocks);
  };
  const itemParts = (el) => {
    const parts = Array.from(el.children).filter(sold);
    return parts.length ? parts.flatMap(itemParts) : [el];
  };
  const distinct = (values) => [...new Map(values.map((v) => [v.toLowerCase(), v])).values()];
  const itemOf = (el, block) => {
    let names = of(el, 'name');
    const rank = Math.max(...names.map((cell) => cell.rank));
    names = names.filter((cell) => cell.rank === rank);
    const shownNames = distinct(names.map((cell) => cell.text));
    let prices = of(el, 'price');
    if (of(el, 'broken').length) return null;
    if (el === block) {
      // A price that stands with the date and apart from the name is the order's, not the item's.
      const date = of(el, 'date')[0].el;
      prices = prices.filter((cell) => { const near = meet(cell.el, date); return near === el || near.contains(names[0].el); });
    }
    const shownPrices = distinct(prices.map((cell) => cell.price));
    if (!shownPrices.length || shownPrices.length > MAX_PRICES || shownNames.length > MAX_NAMES) return null;
    if (shownNames.some((name) => name.length > 200)) return null;
    // More than one name in one part: which one the price belongs to is a guess. Only a
    // table row keeps its cells together.
    if (shownNames.length > 1 && !(el.tagName === 'TR' && rank === 1 && shownPrices.length === 1)) return null;
    const quantities = distinct(of(el, 'quantity').map((cell) => cell.quantity));
    return {names: shownNames, prices: shownPrices, quantity: quantities.length === 1 ? quantities[0] : '', rank};
  };
  const orders = [];
  let size = 100;
  for (const block of blocks(document.body)) {
    const placed = distinct(of(block, 'date').map((cell) => cell.date));
    const numbers = distinct(of(block, 'number').map((cell) => cell.number));
    if (placed.length !== 1 || numbers.length > 1) { unread += 1; continue; }
    const parts = itemParts(block);
    const inParts = (cell) => parts.some((part) => part.contains(cell.el));
    // Cancelled for the whole order, or for one item of it: not a purchase.
    if (of(block, 'cancelled').some((cell) => parts.includes(block) || !inParts(cell))) { unread += 1; continue; }
    const items = [];
    let missed = 0;
    for (const part of parts) {
      const item = of(part, 'cancelled').length ? null : itemOf(part, block);
      if (item) items.push(item); else missed += 1;
    }
    // A name outside every item part is a second purchase the page gave no price for. When
    // it stands with the date, the date may be that purchase's and not these items'.
    const rank = Math.max(0, ...items.map((item) => item.rank));
    const stray = of(block, 'name').filter((cell) => !inParts(cell) && cell.rank >= Math.max(2, rank));
    const date = of(block, 'date')[0].el;
    const branch = (el) => pathOf(el).find((e) => e.parentElement === block) || block;
    if (!items.length || stray.some((cell) => branch(cell.el) === branch(date))) { unread += 1; continue; }
    unread += missed + stray.length;
    const order = {date: placed[0], number: numbers[0] || '', items: items.map(({names, prices, quantity}) => ({names, prices, quantity}))};
    size += JSON.stringify(order).length + 1;
    if (size > MAX_CHARS) { unread += 1; continue; }
    orders.push(order);
  }
  if (orders.length) return give('orders', orders, unread);

  // No order was read. That is an empty history only when the page says so itself.
  const signIn = Array.from(document.querySelectorAll('input[type=password]')).some(seen);
  const busy = Array.from(document.querySelectorAll('[aria-busy=true], [role=progressbar]')).some(seen);
  const period = Array.from(document.querySelectorAll('select')).some((el) => seen(el) && Array.from(el.selectedOptions).some((o) => SCOPED.test(o.text) || /day|month|year/i.test(o.text)));
  const says = kept.some((cell) => NO_ORDERS.test(cell.text));
  const shows = kept.some((cell) => cell.kind === 'broken' || cell.kind === 'number' || priced(cell.text) || dates(cell.text).length || NUMERIC_DATE.test(cell.text) || SCOPED.test(cell.text));
  return give(says && !shows && !unread && !signIn && !busy && !period ? 'empty' : 'unread', [], unread);
})()
"""
