import { validateForm, buildAskBody, nextState, statusWords, reportAddress } from './page.mjs';

const byId = (id) => document.getElementById(id);
const status = byId('status');
const ask = byId('ask');
const askForm = ask.form;
const question = byId('question');
const questionCount = byId('question-count');
const questionError = document.createElement('div');
questionCount.after(questionError);
const examples = byId('examples');

let state = 'loading';
let options;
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
  return { question: question.value, tickers: [], forms: options.forms, period: '' };
}

function updateForm(errors = validateForm(readForm(), options.limits)) {
  questionError.textContent = errors.question ?? '';
  questionCount.textContent =
    `${[...question.value.trim()].length} / ${options.limits.max_question_chars}`;
  ask.textContent = state === 'done_failed' ? 'Ask again' : 'Ask';
  ask.disabled = submitting || Object.keys(errors).length > 0;
}

function formChanged() {
  const errors = validateForm(readForm(), options.limits);
  transition({ type: 'form_changed', valid: Object.keys(errors).length === 0 });
  updateForm(errors);
}

function setSubmitting(value) {
  submitting = value;
  for (const control of askForm.elements) {
    control.disabled = value;
  }
  updateForm();
}

async function submit(event) {
  event.preventDefault();
  if (submitting || !options?.asking || ask.disabled) return;
  if (state === 'done_failed') transition({ type: 'ask_again' });
  formChanged();
  if (state !== 'ready') return;

  const tab = window.open('', '_blank');
  setSubmitting(true);
  try {
    if (tab) {
      tab.document.write('<!doctype html><title>Filing QA report</title><p>Working on your question…</p>');
      tab.document.close();
    }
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

    if (poll.status === 'done' && poll.question_id) {
      const address = new URL(reportAddress(poll.question_id), location.href).href;
      if (tab && !tab.closed) {
        tab.location.href = address;
      } else {
        location.assign(reportAddress(poll.question_id));
      }
      state = 'ready';
      status.textContent = statusWords(state);
      return;
    }
    if (tab && !tab.closed) tab.close();
    transition({ ...poll, type: 'poll' }, poll);
  } catch (error) {
    if (tab && !tab.closed) tab.close();
    transition({ type: 'request_failed' }, error);
  } finally {
    setSubmitting(false);
  }
}

askForm.addEventListener('submit', submit);

status.textContent = 'Loading…';
try {
  options = await fetchJson('/api/options');
  if (options.asking) {
    examples.append(...options.examples.map(({ title }, index) => new Option(title, String(index))));
    byId('model-line').textContent = `Model: ${options.model}. `
      + 'One request per question. Figures and quotations are printed from the filings, not written by the model.';
    question.addEventListener('input', formChanged);
    examples.addEventListener('change', () => {
      if (examples.value === '') return;
      question.value = options.examples[Number(examples.value)].question;
      formChanged();
      examples.value = '';
    });
  }
  const errors = options.asking ? validateForm(readForm(), options.limits) : {};
  transition({ type: 'loaded', asking: options.asking, valid: Object.keys(errors).length === 0 });
  askForm.hidden = !options.asking;
  if (options.asking) updateForm(errors);
} catch (error) {
  transition({ type: 'load_failed' }, error);
}
