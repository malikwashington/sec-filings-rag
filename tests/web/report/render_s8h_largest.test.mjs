// RN47 renders the missing-revenue disclosure from a saved sector selection.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));

function header(largest, labels = ['Pharmaceuticals', 'Biotechnology']) {
  const record = structuredClone(fixture);
  record.scope.tickers = [];
  record.settings.ask_mode = 'workflow';
  record.resolution = { companies: [], sectors: labels.map(label => ({ label })) };
  record.workflow = { scope: { how: 'sector_largest', tickers: largest.kept.map(r => r.ticker), largest },
    rounds: [], selected: [], unmet: [] };
  const reportHeader = renderBody(record).match(/<header\b[^>]*>([\s\S]*?)<\/header>/);
  assert.ok(reportHeader, 'report header');
  const details = reportHeader[1].match(/<table class="details">([\s\S]*?)<\/table>/);
  assert.ok(details, 'report details table');
  const row = details[1].match(/<tr><th scope="row">Companies<\/th><td>([\s\S]*?)<\/td><\/tr>/);
  assert.ok(row, 'Companies row');
  const notices = Array.from(reportHeader[1].matchAll(/<p>(Not included:[^<]*)<\/p>/g), match => match[1]);
  return { companies: row[1], notices };
}

const measured = ticker => ({ ticker, revenue: '100', period_end: '2025-12-31' });
const unmeasured = ticker => ({ ticker, revenue: null, period_end: null });
const selection = { measure: 'revenue', of: 4, kept: [measured('PFE'), unmeasured('AAA')],
  dropped: [unmeasured('BBB'), unmeasured('CCC')] };

describe('RN47 sector revenue coverage', () => {
  test('lists missing kept and dropped tickers and retains the dropped notice', () => {
    const missing = [{ ticker: 'AAA', why: 'no_value' }, { ticker: 'BBB', why: 'truncated' },
      { ticker: 'CCC', why: 'stale' }];
    const { companies, notices } = header({ ...selection, missing });
    assert.equal(companies, 'PFE, AAA (the 2 largest of 4 companies in Pharmaceuticals, Biotechnology, '
      + 'ranked by latest annual revenue; no revenue found for: AAA, BBB, CCC)');
    assert.deepEqual(notices, ['Not included: BBB, CCC.']);
  });

  test('escapes a missing ticker and label even when nobody was dropped', () => {
    const ticker = 'X<&"';
    const { companies, notices } = header({ measure: 'revenue', of: 1, kept: [unmeasured(ticker)], dropped: [],
      missing: [{ ticker, why: 'tool_error' }] }, ['R&D']);
    assert.equal(companies, 'X&lt;&amp;&quot; (the 1 largest of 1 companies in R&amp;D, '
      + 'ranked by latest annual revenue; no revenue found for: X&lt;&amp;&quot;)');
    assert.deepEqual(notices, []);
  });

  test('a measured runner-up appears only in the dropped notice', () => {
    const { companies, notices } = header({
      measure: 'revenue', of: 3, kept: [measured('NVDA')], dropped: [measured('QCOM'), unmeasured('AMD')],
      missing: [{ ticker: 'AMD', why: 'stale' }],
    }, ['Semiconductors']);
    assert.equal(companies, 'NVDA (the 1 largest of 3 companies in Semiconductors, '
      + 'ranked by latest annual revenue; no revenue found for: AMD)');
    assert.deepEqual(notices, ['Not included: QCOM, AMD.']);
  });

  for (const [name, fields] of [['empty', { missing: [] }], ['absent', {}]]) {
    test(name + ' missing list shows the ranking without a missing-revenue disclosure', () => {
      const { companies, notices } = header({ ...selection, ...fields });
      assert.equal(companies, 'PFE, AAA (the 2 largest of 4 companies in Pharmaceuticals, Biotechnology by latest annual revenue)');
      assert.deepEqual(notices, ['Not included: BBB, CCC.']);
    });
  }
});
