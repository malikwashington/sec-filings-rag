import assert from 'node:assert/strict';
import {test} from 'node:test';
import {statusWords} from '../../web/page.mjs';

test('ledger_mismatch tells the operator how to restart both servers', () => {
  assert.equal(statusWords('done_failed', {failure: 'ledger_mismatch'}),
    'This question failed. The page and the tool server are using different ledger files. Restart both with the same --ledger.');
});

test('tools_refused explains the token or key problem', () => {
  assert.equal(statusWords('done_failed', {failure: 'tools_refused', detail: 'http_401'}),
    'This question failed. The tool server refused this question (wrong token or expired key). Tell the operator.');
});

// DELIBERATE PIN
test('provider_error keeps the provider wording', () => {
  assert.equal(statusWords('done_failed', {failure: 'provider_error'}),
    'This question failed. The model provider returned an error.');
});
