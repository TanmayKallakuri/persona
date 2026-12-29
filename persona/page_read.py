"""The scripts that read a page for the signed-in reader, and how fast pages may be opened.

READ_PAGE_JS is read-only. It returns an object with three parts:

- text: three blocks joined by newlines and cut to 30,000 characters. First one line for
  each read-only or disabled field that is shown and holds a value, as "label: value".
  Then one line for each table row that is shown, its cells joined by tabs. Then
  document.body.innerText.
- fields and rows: how many lines the first two blocks hold.

An editable field, a password field and a hidden field are never read.

PROBE_JS is read-only too: whether the page that loaded is a block. This module imports
nothing from Browser Use, so the worker, the main process and tests_browser use the same text.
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

MAX_PAGE_LOADS = 15
MIN_SECONDS_BETWEEN_LOADS = 7.0

# Read-only look at the page that just loaded: its HTTP status and block markers.
PROBE_JS = r"""(() => {
  const nav = performance.getEntriesByType('navigation')[0];
  const title = document.title || '';
  return {
    status: (nav && nav.responseStatus) || 0,
    ready: document.readyState,
    title: title.slice(0, 120),
    captcha_visible: [...document.querySelectorAll(
      'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"]'
    )].some((frame) => {
      const box = frame.getBoundingClientRect();
      const style = getComputedStyle(frame);
      return box.width > 1 && box.height > 1 && style.display !== 'none'
        && style.visibility !== 'hidden' && (!frame.checkVisibility || frame.checkVisibility());
    }),
    // Visible text of the page itself; text inside a CAPTCHA frame is not part of it.
    text_chars: ((document.body && document.body.innerText) || '').replace(/\s+/g, ' ').trim().length,
    challenge: /just a moment|attention required|verify you are human|checking your browser/i.test(title)
      || !!document.querySelector('#challenge-form, #challenge-running, #cf-challenge-running'),
  };
})()"""
