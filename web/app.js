import { validateForm, buildAskBody, nextState, statusWords, waitWords, reportAddress } from './page.mjs';

const byId = (id) => document.getElementById(id);
const status = byId('status');
const ask = byId('ask');
const askLabel = byId('ask-label');
const askSpinner = byId('ask-spinner');
const askForm = ask.form;
const question = byId('question');
const rounds = byId('rounds');
const roundsHint = byId('rounds-hint');
const questionCount = byId('question-count');
const questionError = document.createElement('div');
questionCount.after(questionError);
const examples = byId('examples');

let state = 'loading';
let options;
let submitting = false;
let questionTouched = false;

function transition(event, poll) {
  state = nextState(state, event);
  status.textContent = statusWords(state, poll);
  if (state === 'asking') status.dataset.tone = 'busy';
  else if (state === 'error' || state === 'done_failed') status.dataset.tone = 'error';
  else status.dataset.tone = '';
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
  questionError.textContent = questionTouched ? (errors.question ?? '') : '';
  const count = [...question.value.trim()].length;
  const limit = options.limits.max_question_chars;
  questionCount.textContent = `${count} / ${limit}`;
  questionCount.toggleAttribute('data-near-limit', count >= limit * 0.9);
  if (submitting) askLabel.textContent = 'Asking…';
  else askLabel.textContent = state === 'done_failed' ? 'Ask again' : 'Ask';
  ask.disabled = submitting || Object.keys(errors).length > 0;
}

function formChanged() {
  const errors = validateForm(readForm(), options.limits);
  transition({ type: 'form_changed', valid: Object.keys(errors).length === 0 });
  updateForm(errors);
}

function setSubmitting(value) {
  submitting = value;
  if (value) askForm.setAttribute('aria-busy', 'true');
  else askForm.removeAttribute('aria-busy');
  askSpinner.hidden = !value;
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

  setSubmitting(true);
  try {
    const body = buildAskBody(readForm(), crypto.randomUUID());
    body.rounds = Number(rounds.value);
    const accepted = await fetchJson('/api/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body, Object.keys(body).sort()),
    });
    transition({ type: 'accepted' }, { rounds: body.rounds });

    let poll;
    do {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      poll = await fetchJson(`/api/ask/${encodeURIComponent(accepted.submission_id)}`);
      if (poll.status === 'pending') {
        transition({ ...poll, type: 'poll' }, { ...poll, rounds: body.rounds });
      }
    } while (poll.status === 'pending');

    if (poll.status === 'done' && poll.question_id) {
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

function updateRoundsHint() {
  roundsHint.textContent = waitWords(Number(rounds.value));
}

updateRoundsHint();
rounds.addEventListener('change', updateRoundsHint);

status.dataset.tone = '';
status.textContent = 'Loading…';
try {
  options = await fetchJson('/api/options');
  if (options.asking) {
    examples.append(...options.examples.map(({ title }, index) => new Option(title, String(index))));
    byId('model-line').textContent = `Model: ${options.model}. `
      + 'One request per question. Figures and quotations are printed from the filings, not written by the model.';
    question.addEventListener('input', () => {
      questionTouched = true;
      formChanged();
    });
    question.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        const errors = validateForm(readForm(), options.limits);
        if (errors.question) {
          questionTouched = true;
          updateForm(errors);
          return;
        }
        ask.click();
      }
    });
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
