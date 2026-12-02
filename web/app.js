import { filterCompanies, validateForm, buildAskBody, nextState, statusWords } from './page.mjs';
import { renderBody, renderDocument, lineageCsv } from './report/render.mjs';

const byId = (id) => document.getElementById(id);
const records = byId('records');
const report = byId('report');
const status = byId('status');
const ask = byId('ask');
const askForm = ask.form;
const search = byId('company-search');
const matches = byId('company-matches');
const chips = byId('company-chips');
const narrow = byId('narrow');
const resolved = byId('resolved');
const resolvedChips = byId('resolved-chips');
const question = byId('question');
const period = byId('period');
const examples = byId('examples');
const print = byId('print');
const downloadHtml = byId('download-html');
const downloadCsv = byId('download-csv');
const downloadGraph = byId('download-graph');

let state = 'loading';
let options;
let companies = [];
let formInputs = [];
let tickers = new Set();
let forms = new Set();
let submitting = false;
let currentRecord;
let latestRequest = 0;

function transition(event, poll) {
  state = nextState(state, event);
  status.textContent = statusWords(state, poll);
}

async function fetchJson(url, init) {
  const response = await fetch(url, init);
  const body = await response.json();
  if (!response.ok) {
    throw { ...body, status: response.status };
  }
  return body;
}

async function loadTheme() {
  try {
    return await fetchJson('/report/themes/eliza.json');
  } catch {
    try {
      return await fetchJson('/report/theme.json');
    } catch {
      return undefined;
    }
  }
}

const theme = loadTheme();
theme.then((value) => {
  const css = renderDocument(null, value).match(/<style>([\s\S]*?)<\/style>/)?.[1];
  if (css) {
    const style = document.createElement('style');
    style.textContent = css;
    document.head.prepend(style);
  }
});

function readForm() {
  return { tickers: [...tickers], forms: [...forms], period: period.value, question: question.value };
}

const fieldErrors = Object.fromEntries([
  ['tickers', chips], ['forms', byId('form-10-K').closest('fieldset')],
  ['period', byId('period-hint')], ['question', byId('question-count')],
].map(([field, anchor]) => {
  const message = document.createElement('div');
  anchor.after(message);
  return [field, message];
}));

function updateForm(errors = validateForm(readForm(), options.limits)) {
  for (const [field, message] of Object.entries(fieldErrors)) {
    message.textContent = errors[field] ?? '';
  }
  byId('question-count').textContent =
    `${[...question.value.trim()].length} / ${options.limits.max_question_chars}`;
  ask.textContent = state === 'done_failed' ? 'Ask again' : 'Ask';
  ask.disabled = submitting || Object.keys(errors).length > 0;
}

function formChanged() {
  const errors = validateForm(readForm(), options.limits);
  transition({ type: 'form_changed', valid: Object.keys(errors).length === 0 });
  updateForm(errors);
}

function showCompanies() {
  const { shown, note } = filterCompanies(companies, search.value);
  byId('company-count').textContent = note;
  matches.replaceChildren(...shown.map(({ ticker, name }) => {
    const label = document.createElement('label');
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.value = ticker;
    checkbox.checked = tickers.has(ticker);
    checkbox.disabled = !checkbox.checked && tickers.size >= options.limits.max_tickers;
    checkbox.addEventListener('change', () => {
      if (checkbox.checked) tickers.add(ticker);
      else tickers.delete(ticker);
      updateCompanySelection();
    });
    label.append(checkbox, name === ticker ? ` ${ticker}` : ` ${ticker} — ${name}`);
    return label;
  }));
}

function updateCompanySelection() {
  chips.replaceChildren(...[...tickers].map((ticker) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.textContent = `${ticker} ×`;
    chip.setAttribute('aria-label', `Remove ${ticker}`);
    chip.addEventListener('click', () => {
      tickers.delete(ticker);
      updateCompanySelection();
      search.focus();
    });
    return chip;
  }));
  for (const checkbox of matches.querySelectorAll('input')) {
    checkbox.checked = tickers.has(checkbox.value);
    checkbox.disabled = !checkbox.checked && tickers.size >= options.limits.max_tickers;
  }
  formChanged();
}

function configureForms() {
  const fieldset = byId('form-10-K').closest('fieldset');
  formInputs = options.forms.map((form) => {
    let input = byId(`form-${form}`);
    if (!input) {
      const label = document.createElement('label');
      input = document.createElement('input');
      input.type = 'checkbox';
      input.value = form;
      label.append(input, ` ${form}`);
      fieldset.append(label);
    }
    input.addEventListener('change', () => {
      if (input.checked) forms.add(form);
      else forms.delete(form);
      formChanged();
    });
    return input;
  });
  for (const input of fieldset.querySelectorAll('input')) {
    input.closest('label').hidden = !formInputs.includes(input);
    input.checked = forms.has(input.value);
  }
}

function setSubmitting(value) {
  submitting = value;
  resolved.hidden = value || resolvedChips.children.length === 0;
  records.disabled = value;
  for (const control of askForm.elements) {
    // Company checkboxes also have a selection limit when the form is idle.
    if (!matches.contains(control)) control.disabled = value;
    else control.disabled = value || (!control.checked && tickers.size >= options.limits.max_tickers);
  }
  updateForm();
}

function showResolvedCompanies(record) {
  const resolution = record?.resolution;
  const namedCompanies = resolution?.companies ?? [];
  const covered = new Set(record?.workflow?.scope?.tickers ?? [
    ...namedCompanies.map(({ ticker }) => ticker),
    ...(resolution?.sectors ?? []).flatMap(({ tickers }) => tickers),
  ]);
  const names = new Map(companies.map(({ ticker, name }) => [ticker, name]));
  for (const { ticker, name } of namedCompanies) names.set(ticker, name);

  const companyChips = [...covered].map((ticker) => {
    const chip = document.createElement('span');
    const label = document.createElement('span');
    const name = names.get(ticker);
    label.textContent = name ? `${name} (${ticker}) ` : `${ticker} `;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = `Remove ${ticker}`;
    remove.disabled = !options?.asking;
    remove.addEventListener('click', () => {
      if (submitting || !options?.asking) return;
      covered.delete(ticker);
      chip.remove();
      resolved.hidden = covered.size === 0;
      tickers = new Set(covered);
      narrow.hidden = false;
      narrow.open = true;
      updateCompanySelection();
    });
    chip.append(label, remove);
    return chip;
  });
  resolvedChips.replaceChildren(...companyChips);
  resolved.hidden = submitting || covered.size === 0;
}

function displayRecord(record) {
  if (record) report.innerHTML = renderBody(record);
  else report.innerHTML = '';
  currentRecord = record;
  showResolvedCompanies(record);
  for (const button of [print, downloadHtml, downloadCsv, downloadGraph]) {
    button.hidden = record?.status !== 'ok';
  }
}

function recordAddress(id) {
  return `/?id=${encodeURIComponent(id)}`;
}

async function showRecord(id, updateAddress = false) {
  const request = ++latestRequest;
  displayRecord(null);
  if (!id) return;
  try {
    const record = await fetchJson(`/api/record/${encodeURIComponent(id)}`);
    if (request !== latestRequest) return;
    displayRecord(record);
    if (updateAddress) history.pushState(null, '', recordAddress(id));
    if (state !== 'loading' && state !== 'view_only') {
      status.textContent = statusWords(record.status === 'ok' ? 'done_ok' : 'done_failed', record);
    }
  } catch (error) {
    if (request === latestRequest) status.textContent = statusWords('error', error);
  }
}

function recordOption({ id, question, created, outcome, status }) {
  return new Option([question, created, outcome ?? status].filter(Boolean).join(' · '), id);
}

function selectedId() {
  return new URLSearchParams(location.search).get('id');
}

async function loadRecords() {
  const id = selectedId();
  try {
    const entries = await fetchJson('/api/records');
    if (submitting || latestRequest) return;
    records.replaceChildren(...entries.map(recordOption));
  } catch (error) {
    if (submitting || latestRequest) return;
    if (!id) {
      status.textContent = statusWords('error', error);
      return;
    }
  }
  records.value = id ?? records.value;
  await showRecord(id ?? records.value);
}

async function submit(event) {
  event.preventDefault();
  if (submitting || !options?.asking || ask.disabled) return;
  if (state === 'done_failed') transition({ type: 'ask_again' });
  formChanged();
  if (state !== 'ready') return;

  setSubmitting(true);
  latestRequest++;
  displayRecord(null);
  try {
    const body = buildAskBody(readForm(), crypto.randomUUID());
    const accepted = await fetchJson('/api/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body, Object.keys(body).sort()),
    });
    transition({ type: 'accepted' });

    let poll;
    do {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      poll = await fetchJson(`/api/ask/${encodeURIComponent(accepted.submission_id)}`);
      if (poll.status === 'pending') transition({ ...poll, type: 'poll' }, poll);
    } while (poll.status === 'pending');

    if (poll.question_id) {
      const id = poll.question_id;
      const record = await fetchJson(`/api/record/${encodeURIComponent(id)}`);
      displayRecord(record);
      const previous = [...records.options].find((option) => option.value === id);
      previous?.remove();
      records.prepend(recordOption({ ...record, id }));
      records.value = id;
      history.pushState(null, '', recordAddress(id));
    }
    transition({ ...poll, type: 'poll' }, poll);
  } catch (error) {
    transition({ type: 'request_failed' }, error);
  } finally {
    setSubmitting(false);
  }
}

function download(content, type, name) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function fetchLineageGraph(record) {
  const response = await fetch('/api/lineage-graph', {
    method: 'POST',
    headers: { 'Content-Type': 'text/csv;charset=utf-8' },
    body: lineageCsv(record),
  });
  if (!response.ok) {
    let body;
    try {
      body = await response.json();
    } catch {
      // An unreadable HTTP error body has no server message to display.
    }
    throw new Error(typeof body?.message === 'string' ? body.message : '');
  }
  return response.text();
}

print.addEventListener('click', () => window.print());
downloadHtml.addEventListener('click', async () => {
  const record = currentRecord;
  if (!record) return;
  const graph = await fetchLineageGraph(record).catch(() => undefined);
  download(renderDocument(record, await theme, graph), 'text/html;charset=utf-8', `filing-report-${record.question_id}.html`);
});
downloadGraph.addEventListener('click', async () => {
  const record = currentRecord;
  if (!record) return;
  let graph;
  try {
    graph = await fetchLineageGraph(record);
  } catch (error) {
    const message = typeof error?.message === 'string' ? error.message : '';
    status.textContent = message || 'The lineage graph could not be made.';
    return;
  }
  download(graph, 'text/html;charset=utf-8', `lineage-graph-${record.question_id}.html`);
});
downloadCsv.addEventListener('click', () => {
  const record = currentRecord;
  if (!record) return;
  download(lineageCsv(record), 'text/csv;charset=utf-8', `lineage-${record.question_id}.csv`);
});
records.addEventListener('change', () => showRecord(records.value, true));
window.addEventListener('popstate', () => {
  if (submitting) return;
  const id = selectedId() ?? records.options[0]?.value ?? '';
  records.value = id;
  showRecord(id);
});
askForm.addEventListener('submit', submit);

status.textContent = statusWords(state);
const companyList = fetchJson('/api/companies').catch((error) => error);
try {
  const loaded = await fetchJson('/api/options');
  if (loaded.asking) {
    const result = await companyList;
    if (!Array.isArray(result.companies)) throw result;
    companies = result.companies;
    options = loaded;
    forms = new Set(options.forms.includes('10-K') ? ['10-K'] : []);
    configureForms();
    examples.append(...options.examples.map(({ title }, index) => new Option(title, String(index))));
    byId('model-line').textContent = `Model: ${options.model}. `
      + 'One request per question. Figures and quotations are printed from the filings, not written by the model.';
    search.addEventListener('input', showCompanies);
    question.addEventListener('input', formChanged);
    period.addEventListener('input', formChanged);
    examples.addEventListener('change', () => {
      if (examples.value === '') return;
      const example = options.examples[Number(examples.value)];
      const available = new Set(companies.map(({ ticker }) => ticker));
      tickers = new Set(example.tickers.filter((ticker) => available.has(ticker)).slice(0, options.limits.max_tickers));
      forms = new Set(example.forms.filter((form) => options.forms.includes(form)));
      for (const input of formInputs) input.checked = forms.has(input.value);
      question.value = example.question;
      period.value = example.period;
      updateCompanySelection();
      examples.value = '';
    });
    showCompanies();
  } else {
    const result = await companyList;
    if (Array.isArray(result?.companies)) companies = result.companies;
  }
  const errors = loaded.asking ? validateForm(readForm(), options.limits) : {};
  transition({ type: 'loaded', asking: loaded.asking, valid: Object.keys(errors).length === 0 });
  askForm.hidden = !loaded.asking;
  if (loaded.asking) updateForm(errors);
} catch (error) {
  transition({ type: 'load_failed' }, error);
}
await loadRecords();
