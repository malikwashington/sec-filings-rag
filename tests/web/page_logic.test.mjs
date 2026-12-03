import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
  buildAskBody, nextState, reportAddress, reportIdFrom, statusWords, validateForm,
} from '../../web/page.mjs';

const form = {question: '  Compare revenue. ', tickers: [], forms: ['10-K', '10-Q'], period: ''};

test('buildAskBody copies the open scope and leaves the selected rounds to the caller', () => {
  for (const rounds of [1, 2, 3, 4, 5]) {
    const body = buildAskBody({...form, rounds}, 'submission-1');
    assert.deepEqual(body, {
      question: 'Compare revenue.', tickers: [], forms: ['10-K', '10-Q'],
      period: '', submission_id: 'submission-1',
    }, `rounds=${rounds}`);
    assert.notEqual(body.forms, form.forms);
    assert.notEqual(body.tickers, form.tickers);
  }
});

test('buildAskBody omits out-of-range and non-integer rounds', () => {
  for (const rounds of [-1, 0, 6, 1.5, '3', NaN, Infinity]) {
    const body = buildAskBody({...form, rounds}, 'submission-1');
    assert.equal(Object.hasOwn(body, 'rounds'), false, `rounds=${rounds}`);
  }
});

test('the round estimate keeps its 10-second floor and its range even after a long wait', () => {
  for (const [rounds, range] of [[1, '10 to 20'], [2, '10 to 40'], [3, '10 to 60'],
    [4, '15 to 75'], [5, '15 to 95']]) {
    const words = statusWords('asking', {rounds, seconds: 120});
    const unit = rounds === 1 ? 'round' : 'rounds';
    assert.ok(words.endsWith(`With ${rounds} ${unit} this usually takes ${range} seconds.`), words);
  }
});

test('a selected round count alone cannot supply an elapsed time', () => {
  for (const seconds of [undefined, null, '0', NaN, Infinity]) {
    assert.equal(statusWords('asking', {rounds: 5, seconds}), 'Asking…');
  }
});

test('a rejected round count shows the server message and allows another edit', () => {
  const state = nextState('ready', {type: 'request_failed'});
  assert.equal(state, 'error');
  const message = 'Choose from 1 to 5 rounds.';
  assert.equal(statusWords(state, {status: 400, error: 'bad_rounds', message}), message);
  assert.equal(nextState(state, {type: 'form_changed', valid: true}), 'ready');
});

test('validateForm measures the trimmed period and rejects an embedded tab', () => {
  const limits = {max_tickers: 12, max_question_chars: 50, max_period_chars: 7};
  assert.deepEqual(validateForm({...form, period: '\tFY 2025\n'}, limits), {});
  assert.deepEqual(validateForm({...form, period: 'FY\t2025'}, limits), {
    period: 'Use letters, numbers and spaces in the period.',
  });
});

test('a report id with a literal plus and percent escape survives a link round trip', () => {
  const id = 'q+a%2Fb';
  const address = reportAddress(id);
  assert.equal(address, 'report.html?id=q%2Ba%252Fb');
  assert.equal(reportIdFrom(new URL(address, import.meta.url).search), id);
});
