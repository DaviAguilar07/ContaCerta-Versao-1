// Teste opcional (Node.js, sem navegador): executa o app.js com um DOM falso e dados HOSTIS,
// provando que nada é interpretado como HTML. Uso: node tests/frontend_dom_check.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const created = [];
class FakeNode {
  constructor(tag) { this.tagName = tag; this.children = []; this.attributes = {}; this._text = ''; this.className = ''; this.value = ''; this.style = { setProperty() {} }; this.dataset = {}; this.offsetParent = {}; this._classes = new Set(); }
  get classList() { const s = this._classes; return { add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c), toggle: (c, on) => { (on === undefined ? !s.has(c) : on) ? s.add(c) : s.delete(c); } }; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this._text = String(v); this.children = []; }
  get innerHTML() { throw new Error('innerHTML lido'); }
  set innerHTML(_) { throw new Error('innerHTML usado!'); }
  appendChild(n) { this.children.push(n); return n; }
  replaceChildren(...nodes) { this._text = ''; this.children = nodes; }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  removeAttribute(k) { delete this.attributes[k]; }
  addEventListener() {} remove() {} focus() {} closest() { return null; }
}
class FakeText extends FakeNode { constructor(t) { super('#text'); this._text = String(t); } }

const cache = {};
const document = {
  body: new FakeNode('body'),
  createElement: tag => { created.push(tag); return new FakeNode(tag); },
  createTextNode: t => new FakeText(t),
  getElementById: id => (cache[id] ||= new FakeNode('div')),
  querySelector: sel => (sel.startsWith('#') ? (cache[sel.slice(1)] ||= new FakeNode('div')) : null),
  querySelectorAll: () => [],
  addEventListener() {}
};
const context = vm.createContext({
  document, Node: FakeNode, URL, URLSearchParams, AbortController, Blob, console,
  window: { setTimeout: () => 0, clearTimeout() {}, scrollTo() {}, addEventListener() {} },
  fetch: () => Promise.reject(new Error('sem rede')), FileReader: class {}
});
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8'), context);

const XSS = '<img src=x onerror=alert(1)>';
const XSS2 = '"><script>alert(document.cookie)</script>';
vm.runInContext(`
  const hostile = (id, status) => ({ id, name: ${JSON.stringify(XSS)}, amount: 10.5, category: 'Outros', due_date: '2026-10-20',
    recurrence: 'monthly', recurrence_day: 20, status: 'pending', effective_status: status, paid_at: null,
    notes: ${JSON.stringify(XSS2)}, days_until_due: 5, created_at: 't', updated_at: 't' });
  populateStaticSelects();
  state.loaded = true;
  state.accounts = [hostile('a1', 'pending'), hostile('a2', 'overdue'), hostile('a3', 'paid')];
  state.summary = {
    month: state.month, totals: { total: 31.5, open: 21, overdue: 10.5, paid: 10.5 },
    counts: { total: 3, pending: 1, overdue: 1, paid: 1, open: 2 },
    metrics: { average_amount: 10.5, paid_rate: 33.3, recurring_count: 3 },
    categories: [{ category: 'Outros', count: 3, total: 31.5, percent: 100 }],
    monthly: [0,1,2,3,4,5].map(i => ({ month: '2026-0' + (i + 1), total: i * 10 })),
    upcoming: state.accounts, months: ['2026-10'],
    global_counts: { total: 3, pending: 1, overdue: 1, paid: 1, open: 2, due_soon: 1 }
  };
  renderAll(); renderReports(); showToast(${JSON.stringify(XSS)}, ${JSON.stringify(XSS2)}, 'error');
`, context);

const allowed = new Set(['div', 'span', 'strong', 'tr', 'td', 'button', 'option', 'p', 'small', 'i']);
const unexpected = [...new Set(created)].filter(t => !allowed.has(t));
assert.deepStrictEqual(unexpected, [], 'tags inesperadas criadas: ' + unexpected);
const rows = cache['accounts-tbody'].children;
assert.strictEqual(rows.length, 3, 'deveria renderizar 3 linhas');
assert.ok(rows[0].textContent.includes(XSS), 'o texto hostil deve aparecer como TEXTO literal');
assert.ok(cache['toast-region'].textContent.includes(XSS2), 'toast deve exibir texto literal');
console.log('OK: dados hostis renderizados somente como texto; tags criadas:', [...new Set(created)].sort().join(', '));
