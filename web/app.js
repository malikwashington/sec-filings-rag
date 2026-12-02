import { filterCompanies, validateForm, buildAskBody, nextState, statusWords, reportAddress } from './page.mjs';

const byId = (id) => document.getElementById(id);
const status = byId('status');
const ask = byId('ask');
const askForm = ask.form;
const search = byId('company-search');
const matches = byId('company-matches');
const chips = byId('company-chips');
const question = byId('question');
const period = byId('period');
const examples = byId('examples');

let state = 'loading';
let options;
let companies = [];
let formInputs = [];
let tickers = new Set();
let forms = new Set();
let submitting = false;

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
  for (const control of askForm.elements) {
    // Company checkboxes also have a selection limit when the form is idle.
    if (!matches.contains(control)) control.disabled = value;
    else control.disabled = value || (!control.checked && tickers.size >= options.limits.max_tickers);
  }
  updateForm();
}

async function submit(event) {
  event.preventDefault();
  if (submitting || !options?.asking || ask.disabled) return;
  if (state === 'done_failed') transition({ type: 'ask_again' });
  formChanged();
  if (state !== 'ready') return;

  setSubmitting(true);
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
      location.assign(reportAddress(poll.question_id));
      return;
    }
    transition({ ...poll, type: 'poll' }, poll);
  } catch (error) {
    transition({ type: 'request_failed' }, error);
  } finally {
    setSubmitting(false);
  }
}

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
