'use strict';

/* ContaCerta — frontend (JavaScript puro).
 * Toda a persistência acontece na API Python (SQLite). Nenhuma chave, token ou dado financeiro
 * é guardado no navegador, na URL ou no console. A interface só muda DEPOIS que o servidor
 * confirma a operação. */

const CATEGORIES = ['Moradia', 'Serviços', 'Transporte', 'Alimentação', 'Saúde', 'Educação', 'Assinaturas', 'Outros'];
const RECURRENCES = ['once', 'weekly', 'monthly', 'yearly'];
const CATEGORY_COLORS = {
  'Moradia': '#85a5df', 'Serviços': '#a69cde', 'Transporte': '#e7b16d', 'Alimentação': '#83b66c',
  'Saúde': '#e48d83', 'Educação': '#78b5ca', 'Assinaturas': '#c79bd0', 'Outros': '#aab5ac'
};
const CATEGORY_ICONS = {
  'Moradia': '⌂', 'Serviços': 'ϟ', 'Transporte': '↗', 'Alimentação': '♧',
  'Saúde': '+', 'Educação': '▤', 'Assinaturas': '◉', 'Outros': '◇'
};
const MONTH_NAMES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro'];
const MONTH_SHORT = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];
const BRL = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
const MAX_IMPORT_BYTES = 3_000_000;
const SEARCH_DEBOUNCE_MS = 300;

const state = {
  accounts: [],
  summary: null,
  loaded: false,
  loadError: false,
  activeView: 'dashboard',
  filter: 'all',
  search: '',
  category: 'all',
  month: monthKey(new Date()),
  busy: new Set(),
  saving: false
};
let confirmCallback = null;
let lastFocused = null;
let loadingCount = 0;
let summarySeq = 0;
let listSeq = 0;
let searchTimer = null;

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

/* ------------------------------------------------------------------ utilidades de data/valor */
function localISODate(date) {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}
// Datas AAAA-MM-DD são tratadas como datas locais (meio-dia evita virada por fuso/horário de verão).
function fromISODate(value) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return new Date(NaN);
  const [y, m, d] = value.split('-').map(Number);
  return new Date(y, m - 1, d, 12, 0, 0, 0);
}
function todayISO() { return localISODate(new Date()); }
function monthKey(date) { return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`; }
function monthLabel(key, withYear = true) {
  const [y, m] = key.split('-').map(Number);
  const name = MONTH_NAMES[m - 1] || '';
  return `${name.charAt(0).toUpperCase()}${name.slice(1)}${withYear ? ` de ${y}` : ''}`;
}
function formatMoney(value) { return BRL.format(Number(value) || 0); }
function formatDate(value, options = { day: '2-digit', month: 'short', year: 'numeric' }) {
  const date = fromISODate(value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('pt-BR', options).format(date);
}
// Cria elementos DOM com segurança: todo texto entra por textContent/createTextNode, NUNCA como HTML.
// Nomes de atributos são sempre fixos no código; só os valores vêm de dados.
function h(tag, options = {}, children = []) {
  const el = document.createElement(tag);
  if (options.className) el.className = options.className;
  if (options.text !== undefined && options.text !== null) el.textContent = String(options.text);
  if (options.attrs) {
    Object.entries(options.attrs).forEach(([name, value]) => {
      if (value === undefined || value === null || value === false) return;
      el.setAttribute(name, value === true ? '' : String(value));
    });
  }
  if (options.style) Object.entries(options.style).forEach(([name, value]) => el.style.setProperty(name, String(value)));
  (Array.isArray(children) ? children : [children]).forEach(child => {
    if (child === undefined || child === null || child === false) return;
    el.appendChild(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
  });
  return el;
}
function option(value, label) { return h('option', { attrs: { value }, text: label }); }
function safeStatus(status) { return ['pending', 'overdue', 'paid'].includes(status) ? status : 'pending'; }
function clampPercent(value) { return Math.max(0, Math.min(100, Number(value) || 0)); }
function colorOf(category) { return CATEGORY_COLORS[category] || CATEGORY_COLORS['Outros']; }
function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }
function statusLabel(status) { return ({ pending: 'A vencer', overdue: 'Vencida', paid: 'Paga' })[status] || 'A vencer'; }
function recurrenceLabel(value) { return ({ once: 'Única', weekly: 'Semanal', monthly: 'Mensal', yearly: 'Anual' })[value] || 'Única'; }
function dueRelative(account) {
  if (account.effective_status === 'paid') {
    return account.paid_at ? `Paga em ${formatDate(account.paid_at, { day: '2-digit', month: 'short' })}` : 'Marcada como paga';
  }
  const diff = Number(account.days_until_due);
  if (diff < 0) return `Atrasada há ${plural(Math.abs(diff), 'dia', 'dias')}`;
  if (diff === 0) return 'Vence hoje';
  if (diff === 1) return 'Vence amanhã';
  if (diff <= 7) return `Em ${diff} dias`;
  return 'Dentro do prazo';
}

/* --------------------------------------------------------------------------- camada de API */
class ApiError extends Error {
  constructor(message, { status = 0, code = 'error', details = [] } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

function filenameFromResponse(response, fallback) {
  const header = response.headers.get('Content-Disposition') || '';
  const match = /filename="?([A-Za-z0-9._-]+)"?/.exec(header);
  return match ? match[1] : fallback;
}

async function buildApiError(response) {
  let data = null;
  try { data = await response.json(); } catch (_) { /* resposta sem JSON */ }
  const info = data && data.error ? data.error : {};
  let message = typeof info.message === 'string' ? info.message : '';
  if (!message) {
    if (response.status === 429) {
      const wait = response.headers.get('Retry-After');
      message = `Muitas requisições. Aguarde ${wait || 'alguns'} segundos e tente novamente.`;
    } else if (response.status >= 500) message = 'O servidor encontrou um problema. Tente novamente em instantes.';
    else message = 'Não foi possível concluir a operação.';
  }
  return new ApiError(message, { status: response.status, code: info.code || 'error', details: Array.isArray(info.details) ? info.details : [] });
}

async function apiRequest(path, { method = 'GET', body, timeoutMs = 15000, blob = false } = {}) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  const headers = { Accept: blob ? '*/*' : 'application/json' };
  const options = { method, headers, credentials: 'same-origin', cache: 'no-store', signal: controller.signal };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    window.clearTimeout(timer);
    if (error && error.name === 'AbortError') throw new ApiError('O servidor demorou demais para responder. Tente novamente.', { code: 'timeout' });
    throw new ApiError('Não foi possível conectar ao servidor. Verifique se a aplicação está em execução.', { code: 'network' });
  }
  window.clearTimeout(timer);
  if (!response.ok) throw await buildApiError(response);
  if (blob) return { blob: await response.blob(), filename: filenameFromResponse(response, 'arquivo') };
  try {
    return await response.json();
  } catch (_) {
    throw new ApiError('Resposta inesperada do servidor.', { status: response.status, code: 'bad_response' });
  }
}

function qs(params) {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => { if (value !== undefined && value !== null && value !== '') search.set(key, value); });
  const text = search.toString();
  return text ? `?${text}` : '';
}
const accountPath = id => `/api/contas/${encodeURIComponent(id)}`;

const api = {
  summary: month => apiRequest(`/api/dashboard/resumo${qs({ mes: month })}`),
  list: params => apiRequest(`/api/contas${qs({ ...params, limit: 1000 })}`),
  create: payload => apiRequest('/api/contas', { method: 'POST', body: payload }),
  update: (id, payload) => apiRequest(accountPath(id), { method: 'PUT', body: payload }),
  remove: id => apiRequest(accountPath(id), { method: 'DELETE' }),
  pay: id => apiRequest(`${accountPath(id)}/pagar`, { method: 'POST' }),
  csv: month => apiRequest(`/api/relatorios/csv${qs({ mes: month })}`, { blob: true, timeoutMs: 30000 }),
  backup: () => apiRequest('/api/backup', { blob: true, timeoutMs: 30000 }),
  importBackup: payload => apiRequest('/api/backup', { method: 'POST', body: payload, timeoutMs: 60000 })
};

/* ------------------------------------------------------------------- carregamento de dados */
function setLoading(on) {
  loadingCount = Math.max(0, loadingCount + (on ? 1 : -1));
  $('#loading-bar').classList.toggle('hidden', loadingCount === 0);
  $('#main-content').setAttribute('aria-busy', loadingCount > 0 ? 'true' : 'false');
}
function showBanner(error) {
  $('#api-banner-text').textContent = error && error.message ? error.message : 'Não foi possível carregar os dados.';
  $('#api-banner').classList.remove('hidden');
}
function hideBanner() { $('#api-banner').classList.add('hidden'); }

function currentListQuery() {
  return {
    status: state.filter === 'all' ? '' : state.filter,
    categoria: state.category === 'all' ? '' : state.category,
    q: state.search.trim()
  };
}
async function loadSummary() {
  const seq = ++summarySeq;
  const data = await api.summary(state.month);
  if (seq === summarySeq) state.summary = data;
}
async function loadList() {
  const seq = ++listSeq;
  const data = await api.list(currentListQuery());
  if (seq === listSeq) state.accounts = Array.isArray(data.items) ? data.items : [];
}
async function guarded(task) {
  setLoading(true);
  try {
    await task();
    state.loaded = true;
    state.loadError = false;
    hideBanner();
  } catch (error) {
    if (!state.loaded) state.loadError = true;
    showBanner(error);
  } finally {
    setLoading(false);
    renderAll();
  }
}
const refreshAll = () => guarded(() => Promise.all([loadSummary(), loadList()]));
const refreshSummary = () => guarded(loadSummary);
const refreshList = () => guarded(loadList);

/* ----------------------------------------------------------------------------- renderização */
function populateStaticSelects() {
  $('#account-category').replaceChildren(...CATEGORIES.map(c => option(c, c)));
  ['#category-filter', '#category-filter-page'].forEach(sel => {
    $(sel).replaceChildren(option('all', 'Categorias'), ...CATEGORIES.map(c => option(c, c)));
  });
}
function monthOptions() {
  const keys = new Set();
  const now = new Date();
  for (let offset = -5; offset <= 6; offset++) keys.add(monthKey(new Date(now.getFullYear(), now.getMonth() + offset, 1)));
  (state.summary?.months || []).forEach(key => keys.add(key));
  keys.add(state.month);
  const sorted = [...keys].sort().reverse();
  ['#month-select', '#report-month-select'].forEach(sel => {
    const el = $(sel);
    el.replaceChildren(...sorted.map(key => option(key, monthLabel(key))));
    el.value = state.month;
  });
  $('#month-title').textContent = `Resumo de ${monthLabel(state.month, false)}`;
}
function setMetrics() {
  const s = state.summary;
  const dash = '—';
  if (!s) {
    ['#metric-total', '#metric-pending', '#metric-overdue', '#metric-paid', '#chart-current-total'].forEach(sel => { $(sel).textContent = dash; });
    ['#metric-total-note', '#metric-pending-note', '#metric-overdue-note', '#metric-paid-note'].forEach(sel => { $(sel).textContent = ''; });
    $('#sidebar-count').textContent = '0';
    $('#notification-dot').style.display = 'none';
    return;
  }
  $('#metric-total').textContent = formatMoney(s.totals.total);
  $('#metric-pending').textContent = formatMoney(s.totals.open);
  $('#metric-overdue').textContent = formatMoney(s.totals.overdue);
  $('#metric-paid').textContent = formatMoney(s.totals.paid);
  $('#metric-total-note').textContent = plural(s.counts.total, 'conta cadastrada', 'contas cadastradas');
  $('#metric-pending-note').textContent = `${plural(s.counts.open, 'conta em aberto', 'contas em aberto')} (inclui vencidas)`;
  $('#metric-overdue-note').textContent = s.counts.overdue ? plural(s.counts.overdue, 'conta atrasada', 'contas atrasadas') : 'Nenhuma conta vencida';
  $('#metric-paid-note').textContent = plural(s.counts.paid, 'conta paga neste mês', 'contas pagas neste mês');
  $('#chart-current-total').textContent = formatMoney(s.totals.total);
  $('#chart-current-caption').textContent = `em ${monthLabel(state.month, false).toLowerCase()}`;
  const g = s.global_counts;
  $('#sidebar-count').textContent = g.open;
  $('#notification-dot').style.display = g.overdue + g.due_soon > 0 ? 'block' : 'none';
}
function renderChart(targetId) {
  const el = document.getElementById(targetId);
  if (!el) return;
  const data = state.summary ? state.summary.monthly : [];
  if (!data.length) { el.replaceChildren(); return; }
  const max = Math.max(...data.map(d => Number(d.total)), 1);
  el.replaceChildren(...data.map(item => {
    const value = Number(item.total) || 0;
    const pct = value === 0 ? 2.5 : Math.max(5, (value / max) * 100);
    const current = item.month === state.month;
    const monthIndex = Number(String(item.month).slice(5)) - 1;
    return h('div', { className: `bar-col${current ? ' current' : ''}`, attrs: { title: `${monthLabel(item.month)}: ${formatMoney(value)}` } }, [
      h('div', { className: 'bar-track' }, [h('div', { className: 'bar-fill', style: { height: `${pct.toFixed(1)}%` } })]),
      h('span', { className: 'bar-month', text: MONTH_SHORT[monthIndex] || '' })
    ]);
  }));
  if (targetId === 'spending-chart') {
    const peak = data.reduce((best, item) => (Number(item.total) > Number(best.total) ? item : best), data[0]);
    $('#chart-peak-label').textContent = Number(peak.total) > 0
      ? `Maior valor: ${MONTH_SHORT[Number(String(peak.month).slice(5)) - 1]} · ${formatMoney(peak.total)}`
      : 'Adicione contas para acompanhar os valores';
  }
}
function renderUpcoming() {
  const el = $('#upcoming-list');
  const list = state.summary ? state.summary.upcoming : [];
  if (!state.summary) { el.replaceChildren(); $('#upcoming-bottom-text').textContent = ''; return; }
  if (!list.length) {
    el.replaceChildren(h('div', { className: 'table-empty' }, [
      h('div', { className: 'empty-illustration', text: '✓', attrs: { 'aria-hidden': 'true' } }),
      h('strong', { text: 'Tudo em dia!' }),
      h('p', { text: 'Não há contas em aberto cadastradas.' })
    ]));
    $('#upcoming-bottom-text').textContent = 'Você está com seus compromissos em dia.';
    return;
  }
  el.replaceChildren(...list.map(account => {
    const late = account.effective_status === 'overdue';
    const date = fromISODate(account.due_date);
    return h('div', { className: 'upcoming-item' }, [
      h('div', { className: `date-tile${late ? ' late' : ''}` }, [
        h('span', { className: 'date-day', text: String(date.getDate()).padStart(2, '0') }),
        h('span', { className: 'date-month', text: MONTH_SHORT[date.getMonth()] || '' })
      ]),
      h('div', { className: 'upcoming-info' }, [
        h('strong', { attrs: { title: account.name }, text: account.name }),
        h('span', { text: dueRelative(account) })
      ]),
      h('div', { className: 'upcoming-amount', text: formatMoney(account.amount) })
    ]);
  }));
  const overdue = list.filter(a => a.effective_status === 'overdue').length;
  $('#upcoming-bottom-text').textContent = overdue
    ? `${overdue} ${overdue === 1 ? 'conta precisa' : 'contas precisam'} da sua atenção.`
    : 'Nenhuma conta atrasada entre os próximos vencimentos.';
}
function renderCategories() {
  const el = $('#category-content');
  const cats = state.summary ? state.summary.categories : [];
  if (!cats.length) {
    el.replaceChildren(h('div', { className: 'empty-report' }, [
      h('p', { text: 'Nenhuma conta neste mês. Cadastre uma conta para visualizar a distribuição.' })
    ]));
    return;
  }
  el.replaceChildren(...cats.map(item => {
    const percent = clampPercent(item.percent);
    const color = colorOf(item.category);
    return h('div', { className: 'category-item' }, [
      h('div', { className: 'category-item-top' }, [
        h('div', { className: 'category-label' }, [
          h('i', { className: 'category-swatch', style: { background: color } }),
          h('span', { text: item.category })
        ]),
        h('strong', { className: 'category-value', text: formatMoney(item.total) })
      ]),
      h('div', { className: 'progress-track' }, [h('div', { className: 'progress-fill', style: { width: `${percent}%`, background: color } })]),
      h('div', { className: 'category-item-foot' }, [
        h('span', { text: plural(Number(item.count), 'conta', 'contas') }),
        h('span', { text: `${percent.toFixed(0)}%` })
      ])
    ]);
  }));
}
function rowButton(action, account, label, glyph, extraClass, disabled) {
  return h('button', {
    className: `row-action${extraClass ? ` ${extraClass}` : ''}`,
    text: glyph,
    attrs: { type: 'button', 'data-action': action, 'data-id': account.id, 'aria-label': `${label} ${account.name}`, title: label, disabled }
  });
}
function accountRow(account) {
  const status = safeStatus(account.effective_status);
  const busy = state.busy.has(account.id);
  const note = account.notes || account.name;
  const actions = [];
  if (status !== 'paid') actions.push(rowButton('pay', account, 'Marcar como paga', '✓', 'pay-action', busy));
  actions.push(rowButton('edit', account, 'Editar', '✎', '', busy));
  actions.push(rowButton('delete', account, 'Excluir', '×', 'delete-action', busy));
  return h('tr', { attrs: { 'data-id': account.id } }, [
    h('td', {}, [h('div', { className: 'account-name-cell' }, [
      h('span', { className: 'account-category-icon', text: CATEGORY_ICONS[account.category] || '◇', attrs: { 'data-category': account.category, 'aria-hidden': 'true' } }),
      h('div', { className: 'account-name-wrap' }, [
        h('strong', { attrs: { title: account.name }, text: account.name }),
        h('span', { attrs: { title: note }, text: note })
      ])
    ])]),
    h('td', {}, [h('span', { className: 'category-cell' }, [
      h('i', { className: 'category-dot', style: { background: colorOf(account.category) } }),
      account.category
    ])]),
    h('td', {}, [h('div', { className: 'due-cell' }, [
      h('strong', { text: formatDate(account.due_date) }),
      h('span', { className: status === 'overdue' ? 'late-text' : '', text: dueRelative(account) })
    ])]),
    h('td', { text: recurrenceLabel(account.recurrence) }),
    h('td', { className: 'amount-cell', text: formatMoney(account.amount) }),
    h('td', {}, [h('span', { className: `status-badge status-${status}`, text: statusLabel(status) })]),
    h('td', {}, [h('div', { className: 'row-actions' }, actions)])
  ]);
}
function messageRow(columns, text) {
  return h('tr', {}, [h('td', { className: 'table-message', attrs: { colspan: String(columns) }, text })]);
}
function renderTableRows(bodyId, emptyId, countId) {
  const body = document.getElementById(bodyId);
  if (!body) return;
  const empty = document.getElementById(emptyId);
  const count = document.getElementById(countId);
  if (!state.loaded) {
    body.replaceChildren(messageRow(7, state.loadError ? 'Não foi possível carregar as contas.' : 'Carregando contas…'));
    if (empty) empty.classList.add('hidden');
    if (count) count.textContent = '';
    return;
  }
  const list = state.accounts;
  body.replaceChildren(...list.map(accountRow));
  if (empty) empty.classList.toggle('hidden', list.length > 0);
  if (count) count.textContent = `Mostrando ${plural(list.length, 'conta', 'contas')}`;
}
function renderTables() {
  renderTableRows('accounts-tbody', 'table-empty', 'table-showing');
  renderTableRows('accounts-page-tbody', 'page-table-empty', 'page-table-showing');
}
function updateFilterCounts() {
  const g = state.summary ? state.summary.global_counts : { total: 0, pending: 0, overdue: 0, paid: 0 };
  const pairs = [
    ['filter-all-count', g.total], ['filter-pending-count', g.pending], ['filter-overdue-count', g.overdue], ['filter-paid-count', g.paid],
    ['page-filter-all-count', g.total], ['page-filter-pending-count', g.pending], ['page-filter-overdue-count', g.overdue], ['page-filter-paid-count', g.paid],
    ['accounts-page-total', g.total], ['accounts-page-pending', g.pending], ['accounts-page-paid', g.paid], ['accounts-page-overdue', g.overdue]
  ];
  pairs.forEach(([id, value]) => { const el = document.getElementById(id); if (el) el.textContent = value; });
  $$('.filter-tab').forEach(button => button.classList.toggle('active', button.dataset.filter === state.filter));
}
function renderReports() {
  const s = state.summary;
  if (!s) return;
  $('#report-total').textContent = formatMoney(s.totals.total);
  $('#report-average').textContent = formatMoney(s.metrics.average_amount);
  $('#report-recurring').textContent = s.metrics.recurring_count;
  $('#report-rate').textContent = `${Number(s.metrics.paid_rate).toFixed(1).replace('.', ',')}%`;
  renderChart('report-chart');
  const cats = s.categories;
  const list = $('#report-category-list');
  if (!cats.length) {
    list.replaceChildren(h('p', { className: 'empty-hint', text: 'Nenhuma despesa cadastrada neste mês.' }));
  } else {
    list.replaceChildren(...cats.map(item => {
      const percent = clampPercent(item.percent);
      const color = colorOf(item.category);
      return h('div', { className: 'report-category-row' }, [
        h('div', { className: 'category-item-top' }, [
          h('div', { className: 'category-label' }, [
            h('i', { className: 'category-swatch', style: { background: color } }),
            h('span', {}, [item.category, ' ', h('small', { className: 'count-muted', text: `(${Number(item.count)})` })])
          ]),
          h('strong', { className: 'category-value', text: formatMoney(item.total) })
        ]),
        h('div', { className: 'progress-track' }, [h('div', { className: 'progress-fill', style: { width: `${percent}%`, background: color } })])
      ]);
    }));
  }
  const body = $('#report-table-body');
  if (!cats.length) {
    body.replaceChildren(messageRow(4, 'Sem dados para o mês selecionado.'));
    return;
  }
  body.replaceChildren(...cats.map(item => {
    const percent = clampPercent(item.percent);
    return h('tr', {}, [
      h('td', {}, [h('span', { className: 'category-cell' }, [h('i', { className: 'category-dot', style: { background: colorOf(item.category) } }), item.category])]),
      h('td', { text: String(Number(item.count)) }),
      h('td', { className: 'amount-cell', text: formatMoney(item.total) }),
      h('td', {}, [h('div', { className: 'share-cell' }, [
        h('div', { className: 'share-mini' }, [h('span', { style: { width: `${percent}%` } })]),
        h('strong', { text: `${percent.toFixed(1).replace('.', ',')}%` })
      ])])
    ]);
  }));
}
function syncFilterControls() {
  $('#account-search').value = state.search;
  $('#account-search-page').value = state.search;
  $('#category-filter').value = state.category;
  $('#category-filter-page').value = state.category;
}
function renderAll() {
  monthOptions();
  setMetrics();
  renderChart('spending-chart');
  renderUpcoming();
  renderCategories();
  updateFilterCounts();
  renderTables();
  if (state.activeView === 'reports') renderReports();
}

/* ------------------------------------------------------------------------------- navegação */
function setActiveView(view) {
  if (!document.getElementById(`view-${view}`)) view = 'dashboard';
  state.activeView = view;
  $$('.page-view').forEach(el => el.classList.toggle('hidden', el.id !== `view-${view}`));
  $$('.nav-item[data-view]').forEach(button => {
    const active = button.dataset.view === view;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
  });
  const labels = { dashboard: 'Visão geral', accounts: 'Minhas contas', reports: 'Relatórios', settings: 'Configurações' };
  $('#breadcrumb-current').textContent = labels[view] || 'Visão geral';
  closeSidebar();
  if (view === 'reports') renderReports();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}
function openSidebar() { $('#sidebar').classList.add('open'); $('#sidebar-scrim').classList.remove('hidden'); }
function closeSidebar() { $('#sidebar').classList.remove('open'); $('#sidebar-scrim').classList.add('hidden'); }

/* ---------------------------------------------------------------------------------- avisos */
function showToast(title, message, type = 'success') {
  const isError = type === 'error';
  const close = h('button', { className: 'toast-close', text: '×', attrs: { type: 'button', 'aria-label': 'Dispensar aviso' } });
  const toast = h('div', { className: `toast${isError ? ' error' : ''}`, attrs: { role: isError ? 'alert' : false } }, [
    h('span', { className: 'toast-symbol', text: isError ? '!' : '✓', attrs: { 'aria-hidden': 'true' } }),
    h('div', {}, [h('strong', { text: title }), h('span', { text: message })]),
    close
  ]);
  $('#toast-region').appendChild(toast);
  const remove = () => toast.remove();
  close.addEventListener('click', remove);
  window.setTimeout(remove, isError ? 8000 : 4500);
}
function reportError(title, error) {
  showToast(title, error instanceof ApiError ? error.message : 'Ocorreu um erro inesperado.', 'error');
}

/* ------------------------------------------------------------------------------ diálogos */
function focusableIn(container) {
  return $$('button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), [href]', container)
    .filter(el => el.offsetParent !== null);
}
function trapFocus(event) {
  if (event.key !== 'Tab') return;
  const dialog = !$('#confirm-modal').classList.contains('hidden') ? $('#confirm-modal')
    : (!$('#account-modal').classList.contains('hidden') ? $('#account-modal') : null);
  if (!dialog) return;
  const items = focusableIn(dialog);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
}
function openAccountModal(account = null) {
  lastFocused = document.activeElement;
  $('#account-form').reset();
  $('#account-id').value = account?.id || '';
  $('#modal-title').textContent = account ? 'Editar conta' : 'Adicionar nova conta';
  $('#modal-description').textContent = account ? 'Atualize os dados deste compromisso financeiro.' : 'Preencha os dados para organizar seu próximo vencimento.';
  $('#save-account').textContent = account ? 'Salvar alterações' : 'Salvar conta';
  $('#account-name').value = account?.name || '';
  $('#account-amount').value = account ? Number(account.amount).toFixed(2) : '';
  $('#account-category').value = account?.category || 'Moradia';
  $('#account-due-date').value = account?.due_date || todayISO();
  $('#account-recurrence').value = account?.recurrence || 'monthly';
  $('#account-notes').value = account?.notes || '';
  $('#form-error').classList.add('hidden');
  $('#account-modal').classList.remove('hidden');
  document.body.style.overflow = 'hidden';
  window.setTimeout(() => $('#account-name').focus(), 30);
}
function closeAccountModal() {
  if (state.saving) return;
  $('#account-modal').classList.add('hidden');
  document.body.style.overflow = '';
  if (lastFocused && typeof lastFocused.focus === 'function') lastFocused.focus();
}
function setFormError(message) {
  const box = $('#form-error');
  box.textContent = message;
  box.classList.remove('hidden');
}
function readAccountForm() {
  const name = $('#account-name').value.trim();
  const amount = Number($('#account-amount').value);
  const category = $('#account-category').value;
  const dueDate = $('#account-due-date').value;
  const recurrence = $('#account-recurrence').value;
  const notes = $('#account-notes').value.trim();
  let error = '';
  if (!name) error = 'Informe o nome da conta.';
  else if ($('#account-amount').value === '' || !Number.isFinite(amount) || amount <= 0) error = 'Informe um valor maior que zero.';
  else if (Math.abs(amount * 100 - Math.round(amount * 100)) > 1e-6) error = 'Use no máximo duas casas decimais no valor.';
  else if (amount > 9999999.99) error = 'O valor máximo é R$ 9.999.999,99.';
  else if (!dueDate || Number.isNaN(fromISODate(dueDate).getTime())) error = 'Informe uma data de vencimento válida.';
  else if (!CATEGORIES.includes(category)) error = 'Selecione uma categoria válida.';
  else if (!RECURRENCES.includes(recurrence)) error = 'Selecione uma recorrência válida.';
  if (error) return { error };
  return { payload: { name, amount: Math.round(amount * 100) / 100, category, due_date: dueDate, recurrence, notes: notes || null } };
}
async function submitAccountForm(event) {
  event.preventDefault();
  if (state.saving) return;
  const { payload, error } = readAccountForm();
  if (error) { setFormError(error); return; }
  const id = $('#account-id').value;
  const button = $('#save-account');
  const previousLabel = button.textContent;
  state.saving = true;
  button.disabled = true;
  button.textContent = 'Salvando…';
  $('#form-error').classList.add('hidden');
  try {
    if (id) await api.update(id, payload); else await api.create(payload);
  } catch (apiError) {
    state.saving = false;
    button.disabled = false;
    button.textContent = previousLabel;
    setFormError(apiError instanceof ApiError ? apiError.message : 'Não foi possível salvar a conta.');
    return;
  }
  state.saving = false;
  button.disabled = false;
  button.textContent = previousLabel;
  closeAccountModal();
  await refreshAll();
  showToast(id ? 'Conta atualizada' : 'Conta cadastrada', id ? 'As alterações foram salvas.' : 'Sua nova conta já está na lista de compromissos.');
}
function openConfirm(title, message, acceptText, callback, danger = false) {
  lastFocused = document.activeElement;
  $('#confirm-title').textContent = title;
  $('#confirm-message').textContent = message;
  $('#confirm-accept').textContent = acceptText || 'Confirmar';
  $('#confirm-accept').className = `button ${danger ? 'button-danger' : 'button-primary'}`;
  confirmCallback = callback;
  $('#confirm-modal').classList.remove('hidden');
  document.body.style.overflow = 'hidden';
  window.setTimeout(() => $('#confirm-cancel').focus(), 30);
}
function closeConfirm() {
  $('#confirm-modal').classList.add('hidden');
  confirmCallback = null;
  document.body.style.overflow = $('#account-modal').classList.contains('hidden') ? '' : 'hidden';
  if ($('#account-modal').classList.contains('hidden') && lastFocused && typeof lastFocused.focus === 'function') lastFocused.focus();
}

/* ------------------------------------------------------------------------------ operações */
async function markPaid(id) {
  const account = state.accounts.find(a => a.id === id);
  if (!account || state.busy.has(id)) return;
  state.busy.add(id);
  renderTables();
  try {
    const result = await api.pay(id);
    await refreshAll();
    showToast('Pagamento registrado no aplicativo',
      result.next ? `A próxima ocorrência foi criada para ${formatDate(result.next.due_date)}.` : `${account.name} foi marcada como paga.`);
  } catch (error) {
    reportError('Não foi possível registrar o pagamento', error);
    await refreshAll();
  } finally {
    state.busy.delete(id);
    renderTables();
  }
}
function deleteAccount(id) {
  const account = state.accounts.find(a => a.id === id);
  if (!account) return;
  openConfirm('Excluir esta conta?', `A conta “${account.name}” será removida do banco de dados. Esta ação não pode ser desfeita.`, 'Excluir conta', async () => {
    state.busy.add(id);
    renderTables();
    try {
      await api.remove(id);
      await refreshAll();
      showToast('Conta excluída', 'O registro foi removido do seu controle financeiro.');
    } catch (error) {
      reportError('Não foi possível excluir a conta', error);
      await refreshAll();
    } finally {
      state.busy.delete(id);
      renderTables();
    }
  }, true);
}
function downloadBlob(blob, fileName) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function exportCSV() {
  const button = $('#export-csv');
  button.disabled = true;
  try {
    const { blob, filename } = await api.csv(state.month);
    downloadBlob(blob, filename.endsWith('.csv') ? filename : `contacerta-contas-${state.month}.csv`);
    showToast('Relatório exportado', `CSV de ${monthLabel(state.month, false).toLowerCase()} pronto para abrir em planilhas.`);
  } catch (error) {
    reportError('Não foi possível exportar o CSV', error);
  } finally { button.disabled = false; }
}
async function exportJSON() {
  const button = $('#backup-json');
  button.disabled = true;
  try {
    const { blob, filename } = await api.backup();
    downloadBlob(blob, filename.endsWith('.json') ? filename : `contacerta-backup-${todayISO()}.json`);
    $('#settings-note').textContent = 'Backup exportado. Guarde o arquivo em um local seguro.';
    showToast('Backup criado', 'Seus registros foram exportados em formato JSON.');
  } catch (error) {
    reportError('Não foi possível exportar o backup', error);
  } finally { button.disabled = false; }
}
function importJSON(file) {
  const input = $('#import-json');
  if (!file) return;
  if (file.size > MAX_IMPORT_BYTES) { showToast('Arquivo grande demais', 'O backup deve ter no máximo 3 MB.', 'error'); input.value = ''; return; }
  const reader = new FileReader();
  reader.onload = () => {
    let parsed;
    try { parsed = JSON.parse(String(reader.result)); } catch (_) { parsed = null; }
    const accounts = parsed && !Array.isArray(parsed) ? parsed.accounts : null;
    if (!parsed || !Array.isArray(accounts)) {
      showToast('Não foi possível importar', 'O arquivo não é um backup válido do ContaCerta.', 'error');
      input.value = '';
      return;
    }
    openConfirm('Importar backup?',
      `O backup contém ${plural(accounts.length, 'conta', 'contas')}. Todos os dados atuais serão substituídos. Recomendamos exportar um backup antes.`,
      'Importar dados', async () => {
        setLoading(true);
        try {
          const result = await api.importBackup({ app: parsed.app, version: parsed.version, exported_at: parsed.exported_at, accounts, confirm_replace: true });
          state.filter = 'all'; state.search = ''; state.category = 'all'; syncFilterControls();
          await refreshAll();
          $('#settings-note').textContent = 'Backup importado com sucesso.';
          showToast('Backup importado', `${plural(result.imported, 'conta carregada', 'contas carregadas')}.`);
        } catch (error) {
          reportError('Não foi possível importar o backup', error);
        } finally { setLoading(false); }
      }, true);
    input.value = '';
  };
  reader.onerror = () => { showToast('Erro de leitura', 'O arquivo selecionado não pôde ser lido.', 'error'); input.value = ''; };
  reader.readAsText(file);
}
function createSeedAccounts() {
  const shift = offset => { const d = new Date(); d.setHours(12, 0, 0, 0); d.setDate(d.getDate() + offset); return localISODate(d); };
  return [
    { name: 'Aluguel', category: 'Moradia', amount: 1250, due_date: shift(-4), recurrence: 'monthly', status: 'paid', paid_at: shift(-4), notes: 'Apartamento' },
    { name: 'Internet residencial', category: 'Serviços', amount: 109.9, due_date: shift(2), recurrence: 'monthly', status: 'pending', notes: 'Plano de internet' },
    { name: 'Energia elétrica', category: 'Serviços', amount: 146.75, due_date: shift(-2), recurrence: 'monthly', status: 'pending' },
    { name: 'Streaming', category: 'Assinaturas', amount: 39.9, due_date: shift(5), recurrence: 'monthly', status: 'pending', notes: 'Plano mensal' },
    { name: 'Celular', category: 'Serviços', amount: 59.99, due_date: shift(10), recurrence: 'monthly', status: 'pending' },
    { name: 'Transporte', category: 'Transporte', amount: 180, due_date: shift(18), recurrence: 'monthly', status: 'pending', notes: 'Recarga e deslocamentos' },
    { name: 'Academia', category: 'Saúde', amount: 89.9, due_date: shift(36), recurrence: 'monthly', status: 'pending' },
    { name: 'Curso online', category: 'Educação', amount: 79.9, due_date: shift(39), recurrence: 'monthly', status: 'pending' },
    { name: 'Mercado', category: 'Alimentação', amount: 230.4, due_date: shift(-1), recurrence: 'once', status: 'paid', paid_at: shift(-1), notes: 'Compra do mês' }
  ];
}
function loadDemoData() {
  openConfirm('Carregar dados de exemplo?', 'Todas as contas atuais serão substituídas por contas fictícias de demonstração.', 'Carregar exemplos', async () => {
    setLoading(true);
    try {
      await api.importBackup({ app: 'ContaCerta', version: 1, accounts: createSeedAccounts(), confirm_replace: true });
      state.month = monthKey(new Date());
      state.filter = 'all'; state.search = ''; state.category = 'all'; syncFilterControls();
      await refreshAll();
      $('#settings-note').textContent = 'Os dados de exemplo foram carregados.';
      showToast('Exemplos carregados', 'Foram criadas contas fictícias para demonstração.');
    } catch (error) {
      reportError('Não foi possível carregar os exemplos', error);
    } finally { setLoading(false); }
  }, true);
}

/* ------------------------------------------------------------------------------ filtros */
function setFilter(value) { state.filter = value; updateFilterCounts(); refreshList(); }
function onSearchInput(value) {
  state.search = value.slice(0, 100);
  syncFilterControls();
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(refreshList, SEARCH_DEBOUNCE_MS);
}
function onCategoryChange(value) {
  state.category = value === 'all' || CATEGORIES.includes(value) ? value : 'all';
  syncFilterControls();
  refreshList();
}
function onMonthChange(value) {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(value)) return;
  state.month = value;
  refreshSummary();
}

/* ------------------------------------------------------------------------------- início */
function init() {
  const today = new Date();
  $('#today-label').textContent = new Intl.DateTimeFormat('pt-BR', { weekday: 'short', day: '2-digit', month: 'short' }).format(today).replace('.', '');
  $('#footer-year').textContent = today.getFullYear();
  const hour = today.getHours();
  $('#greeting').textContent = hour < 12 ? 'BOM DIA, VAMOS NOS ORGANIZAR?' : hour < 18 ? 'BOA TARDE, VAMOS NOS ORGANIZAR?' : 'BOA NOITE, VAMOS NOS ORGANIZAR?';
  populateStaticSelects();

  $$('.nav-item[data-view]').forEach(button => button.addEventListener('click', () => setActiveView(button.dataset.view)));
  ['add-account-main', 'add-account-table', 'add-account-page', 'empty-add'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('click', () => openAccountModal());
  });
  ['month-select', 'report-month-select'].forEach(id => document.getElementById(id).addEventListener('change', event => onMonthChange(event.target.value)));
  $('#account-form').addEventListener('submit', submitAccountForm);
  $('#modal-close').addEventListener('click', closeAccountModal);
  $('#modal-cancel').addEventListener('click', closeAccountModal);
  $('#account-modal').addEventListener('click', event => { if (event.target === $('#account-modal')) closeAccountModal(); });
  $('#confirm-cancel').addEventListener('click', closeConfirm);
  $('#confirm-accept').addEventListener('click', () => { const callback = confirmCallback; closeConfirm(); if (callback) callback(); });
  $('#confirm-modal').addEventListener('click', event => { if (event.target === $('#confirm-modal')) closeConfirm(); });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (!$('#confirm-modal').classList.contains('hidden')) closeConfirm();
      else closeAccountModal();
      closeSidebar();
    }
    trapFocus(event);
  });

  $$('.filter-tab').forEach(button => button.addEventListener('click', () => setFilter(button.dataset.filter)));
  $('#account-search').addEventListener('input', event => onSearchInput(event.target.value));
  $('#account-search-page').addEventListener('input', event => onSearchInput(event.target.value));
  $('#category-filter').addEventListener('change', event => onCategoryChange(event.target.value));
  $('#category-filter-page').addEventListener('change', event => onCategoryChange(event.target.value));

  document.addEventListener('click', event => {
    const actionButton = event.target.closest('[data-action]');
    if (actionButton) {
      const id = actionButton.dataset.id;
      const item = state.accounts.find(a => a.id === id);
      if (!item) return;
      if (actionButton.dataset.action === 'pay') markPaid(id);
      if (actionButton.dataset.action === 'edit') openAccountModal(item);
      if (actionButton.dataset.action === 'delete') deleteAccount(id);
    }
    if (event.target.closest('[data-open-accounts]')) setActiveView('accounts');
    if (event.target.closest('[data-open-reports]')) setActiveView('reports');
  });
  $('#review-subscriptions').addEventListener('click', () => {
    state.search = ''; state.category = 'Assinaturas'; state.filter = 'all';
    syncFilterControls();
    setActiveView('accounts');
    updateFilterCounts();
    refreshList();
  });
  $('#notification-button').addEventListener('click', () => {
    state.filter = 'overdue'; state.search = ''; state.category = 'all';
    syncFilterControls();
    setActiveView('accounts');
    updateFilterCounts();
    refreshList();
  });
  $('#export-csv').addEventListener('click', exportCSV);
  $('#backup-json').addEventListener('click', exportJSON);
  $('#import-json').addEventListener('change', event => importJSON(event.target.files && event.target.files[0]));
  $('#reset-demo').addEventListener('click', loadDemoData);
  $('#api-retry').addEventListener('click', refreshAll);
  $('#mobile-menu').addEventListener('click', openSidebar);
  $('#sidebar-scrim').addEventListener('click', closeSidebar);

  renderAll();
  refreshAll();
}

document.addEventListener('DOMContentLoaded', init);
