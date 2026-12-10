(() => {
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
