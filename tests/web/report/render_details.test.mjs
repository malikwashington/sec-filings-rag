import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderDocument, sectionLinkLabel } from '../../../web/report/render.mjs';

const record = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const workflow = {
  settings: { bounds: { rounds: 2 } },
  rounds: [1, 2].map(n => ({ n, actions: [], judged: [] })),
};

test('the scope note appears as escaped text between the header and Metrics', () => {
  const html = renderDocument({ ...record, seconds: 9, scope_note: 'Only <annual> filings & amendments.' });
  assert.match(html, /<\/header>\s*<p class="scope-note">Only &lt;annual&gt; filings &amp; amendments\.<\/p>\s*<section id="metrics">/);
});

test('absent and non-string scope notes leave no notice paragraph', () => {
  for (const scope_note of [undefined, null, 42]) {
    const html = renderDocument({ ...record, seconds: 9, scope_note });
    assert.match(html, /<\/header>\s*<section id="metrics">/);
    assert.doesNotMatch(html, /<p class="scope-note">/);
  }
});

test('the header details table lists report metadata and the exhausted search limit', () => {
  const html = renderDocument({
    ...record,
    scope: { tickers: ['NVDA', 'AMD'], forms: ['10-K', '10-Q'] },
    workflow: { ...workflow, stopped: 'bounds' },
  });
  const header = html.match(/<header\b[^>]*>([\s\S]*?)<\/header>/);
  assert.ok(header, 'report header');
  const table = header[1].match(/<table class="details">([\s\S]*?)<\/table>/);
  assert.ok(table, 'details table in the header');
  const rows = table[1].matchAll(/<tr>\s*<th scope="row">([^<]*)<\/th>\s*<td>([^<]*)<\/td>\s*<\/tr>/g);
  assert.deepEqual(Array.from(rows, ([, label, value]) => [label, value]), [
    ['Companies', 'NVDA, AMD'],
    ['Filings', '10-K, 10-Q'],
    ['Asked', '30 Nov 2026, 19:00 UTC'],
    ['Model', 'stand-in'],
    ['Instructions', 's1-1'],
    ['Search rounds', '2 of 2 (limit reached)'],
  ]);
});

test('the Metrics rounds tile distinguishes exhaustion from finishing on the last allowed round', () => {
  for (const [fields, expected] of [
    [{ stopped: 'bounds' }, '2 of 2 (limit reached)'],
    [{ stop: { cause: 'rounds', step: 'search', detail: 'Round limit reached.' } }, '2 of 2 (limit reached)'],
    [{ stopped: 'enough' }, '2 of 2'],
    [{ rounds: [] }, '0 of 2'],
  ]) {
    const html = renderDocument({ ...record, workflow: { ...workflow, ...fields } });
    const metrics = html.match(/<section id="metrics">([\s\S]*?)<\/section>/);
    assert.ok(metrics, 'Metrics section');
    const tile = metrics[1].match(/<dt>Search rounds<\/dt>\s*<dd>([^<]*)<\/dd>/);
    assert.equal(tile?.[1], expected);
  }
});

test('a company heading with passage counts still links by ticker alone', () => {
  assert.equal(sectionLinkLabel('Berkshire Hathaway (BRK.B) · 8 passages gathered, 3 judged relevant'), 'BRK.B');
});
