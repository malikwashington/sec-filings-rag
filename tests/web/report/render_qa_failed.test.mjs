// RN49 uses the page's join for these two failures: "This question failed. "
// followed by the exact PG12 sentence. Other codes keep the report's colon.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));

function failedReport(failure) {
  return renderBody({ ...fixture, status: 'failed', failure, outcome: null, sections: [], rejected: [] });
}

function assertFailureLine(html, expected) {
  const lines = html.replace(/<\/(?:p|div|h[1-6]|section|header|article)>/g, '\n')
    .replace(/<[^>]+>/g, '').split('\n').map(line => line.trim());
  assert.deepEqual(lines.filter(line => line.startsWith('This question failed')), [expected]);
}

test('ledger_mismatch explains how to restart with the same ledger', () => {
  assertFailureLine(failedReport('ledger_mismatch'),
    'This question failed. The page and the tool server are using different ledger files. Restart both with the same --ledger.');
});

test('tools_refused tells the reader to notify the operator', () => {
  assertFailureLine(failedReport('tools_refused'),
    'This question failed. The tool server refused this question (wrong token or expired key). Tell the operator.');
});

// DELIBERATE PIN
test('provider_error keeps the raw report wording', () => {
  assertFailureLine(failedReport('provider_error'), 'This question failed: provider_error.');
});

// DELIBERATE PIN
test('an unknown failure keeps its raw code and punctuation', () => {
  assertFailureLine(failedReport('constructor'), 'This question failed: constructor.');
});

// DELIBERATE PIN
test('markup in an unknown failure is escaped', () => {
  const html = failedReport('<em>future & unknown</em>');
  assertFailureLine(html, 'This question failed: &lt;em&gt;future &amp; unknown&lt;/em&gt;.');
  assert.ok(!html.includes('<em>future & unknown</em>'));
});
