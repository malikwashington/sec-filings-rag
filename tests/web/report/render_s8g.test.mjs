// RN42 displays the filing restrictions recorded by each search round.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));

function round(n = 1, tickers = ['GOOGL']) {
  return {
    n, actions: [{ need: 'n1', tool: 'search_text', arguments: { query: 'antitrust risk', tickers } }],
    judged: [], enough: { status: 'scored', verdict: 'enough', needs: [], reason: null },
  };
}

function recordWith(...rounds) {
  const record = structuredClone(fixture);
  record.settings.ask_mode = 'workflow';
  return Object.assign(record, {
    question: 'What does Google say about antitrust risk in its latest annual report?',
    scope: { tickers: [], forms: ['10-K', '10-Q'] },
    sections: [], ledger: [], not_found: [], rejected: [], unavailable: [],
    workflow: {
      v: 1, scope: { how: 'resolved', tickers: ['GOOGL'], candidates: [] },
      needs: { items: [{ id: 'n1', company: 'GOOGL', topic: 'antitrust risk', metric: null }] },
      rounds, selected: [], unmet: [], stopped: 'enough', stop: null,
    },
  });
}

function latest(overrides = {}) {
  return {
    need: 'n1', ticker: 'GOOGL', form: '10-K', which: 'latest', period: null,
    accessions: ['0001652044-26-000007'], filed: '2026-02-04',
    kept: 3, left_out: 7, refetched: false, ...overrides,
  };
}

function covering(period, overrides = {}) {
  return latest({ which: null, form: null, filed: null, period, ...overrides });
}

function section(record) {
  const html = renderBody(record);
  const sections = [...html.matchAll(/<section class="workflow-rounds">([\s\S]*?)<\/section>/g)];
  assert.equal(sections.length, 1, 'expected the workflow rounds section');
  return sections[0][1];
}

function restrictionSpans(record) {
  return [...section(record).matchAll(/<span class="workflow-restricted">([\s\S]*?)<\/span>/g)]
    .map(match => match[1]);
}

function spans(rows) {
  const current = round(1, rows.map(row => row.ticker));
  current.restricted = rows;
  return restrictionSpans(recordWith(current));
}

describe('RN42 restriction sentences', () => {
  test('latest annual report names the filing date and counts omitted passages', () => {
    assert.deepEqual(spans([latest()]), [
      'Restricted to the latest annual report of GOOGL (filed 2026-02-04); 7 passages from other filings were left out.',
    ]);
  });

  test('latest quarterly report uses the singular and reports the second search', () => {
    assert.deepEqual(spans([latest({ form: '10-Q', left_out: 1, refetched: true })]), [
      'Restricted to the latest quarterly report of GOOGL (filed 2026-02-04); one passage from another filing was left out. A second search was made.',
    ]);
  });

  test('missing latest filing names the gap even when no passage was left out', () => {
    assert.deepEqual(spans([latest({ filed: null, accessions: [], kept: 0, left_out: 0, refetched: true })]), [
      'Restricted to the latest annual report of GOOGL (not found in the filings searched). A second search was made.',
    ]);
  });

  test('period restrictions use the period and ticker with zero, one, or several omissions', () => {
    for (const [left_out, suffix] of [
      [0, '.'],
      [1, '; one passage from another filing was left out.'],
      [2, '; 2 passages from other filings were left out.'],
    ]) {
      assert.deepEqual(spans([covering('FY 2024', { left_out, refetched: true })]), [
        'Restricted to filings covering FY 2024 for GOOGL' + suffix + ' A second search was made.',
      ]);
    }
  });

  test('each round owns its spans in trace order between Searched and the need list', () => {
    const first = round(1, ['GOOGL', 'AMD']);
    first.enough = { status: 'scored', verdict: 'gather_more', reason: null,
      needs: [{ id: 'n1', state: 'partly', next: null }] };
    first.restricted = [
      latest({ ticker: 'GOOGL', left_out: 0 }),
      latest({ ticker: 'AMD', form: '10-Q', filed: null, accessions: [], kept: 0, left_out: 2 }),
    ];
    const second = round(2);
    second.restricted = [covering('FY 2023', { left_out: 0 })];
    const record = recordWith(first, second, round(3));
    record.workflow.scope.tickers.push('AMD');
    // Only the separator between adjacent spans has prescribed whitespace.
    const markup = section(record)
      .replace(/\.\s*(?=<span class="workflow-restricted">)/g, '. ')
      .replace(/<\/span>\s*(?=<ul>|<\/li>)/g, '</span>');
    assert.equal(markup,
      '<ul><li>Round 1: more evidence needed. Searched: GOOGL, AMD. '
      + '<span class="workflow-restricted">Restricted to the latest annual report of GOOGL (filed 2026-02-04).</span> '
      + '<span class="workflow-restricted">Restricted to the latest quarterly report of AMD (not found in the filings searched); 2 passages from other filings were left out.</span>'
      + '<ul><li>GOOGL antitrust risk: partly covered; no further action asked for.</li></ul></li>'
      + '<li>Round 2: enough evidence. Searched: GOOGL. '
      + '<span class="workflow-restricted">Restricted to filings covering FY 2023 for GOOGL.</span></li>'
      + '<li>Round 3: enough evidence. Searched: GOOGL.</li></ul>');
  });

  // DELIBERATE PIN. Each recorded restriction appears once on failed reports.
  test('a failed report retains both restrictions for two needs about the same ticker', () => {
    const current = round();
    current.actions.push({ need: 'n2', tool: 'search_text', arguments: { query: 'competition', tickers: ['GOOGL'] } });
    current.restricted = [latest({ left_out: 0 }), covering('FY 2023', { need: 'n2', left_out: 0 })];
    const record = recordWith(current);
    record.workflow.needs.items.push({ id: 'n2', company: 'GOOGL', topic: 'competition', metric: null });
    Object.assign(record, { status: 'failed', outcome: null, failure: 'provider_error' });
    assert.deepEqual(restrictionSpans(record), [
      'Restricted to the latest annual report of GOOGL (filed 2026-02-04).',
      'Restricted to filings covering FY 2023 for GOOGL.',
    ]);
  });

  test('ticker, filed, and period are escaped exactly once inside their spans', () => {
    const ticker = `G<&>"'`;
    assert.deepEqual(spans([latest({ ticker, filed: `D<&>"'`, left_out: 0 })]), [
      'Restricted to the latest annual report of G&lt;&amp;&gt;&quot;&#39; (filed D&lt;&amp;&gt;&quot;&#39;).',
    ]);
    assert.deepEqual(spans([covering(`P<&>"'`, { ticker, left_out: 0 })]), [
      'Restricted to filings covering P&lt;&amp;&gt;&quot;&#39; for G&lt;&amp;&gt;&quot;&#39;.',
    ]);
  });
});

describe('RN42 saved-record compatibility', () => {
  // Captured from renderBody on the RN41-only throwaway.
  const oldBody = '<article class="report"><header><h1>What does Google say about antitrust risk in its latest annual report?</h1>'
    + '<span class="badge amber">Partly answered</span><p>Companies: GOOGL (named in the question) · Filings: 10-K, 10-Q'
    + ' · Asked: 2026-11-30T19:00:00Z · Model: stand-in · Instructions: s1-1</p></header>'
    + '<section class="workflow-rounds"><ul><li>Round 1: enough evidence. Searched: GOOGL.</li></ul></section>'
    + '<section><h2>GOOGL · 0 passages gathered, 0 judged relevant</h2><p>Nothing in the filings searched answered this.</p></section>'
    + '<section id="lineage"><h2>Data lineage</h2></section><section><h2>What was looked up</h2><ol></ol></section></article>';

  test('DELIBERATE PIN an absent restriction trace preserves the complete RN41 body byte for byte', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    assert.equal(renderBody(recordWith(round())), oldBody);
  });

  test('DELIBERATE PIN empty and non-array traces render the ordinary report', () => {
    const ordinary = renderBody(recordWith(round()));
    assert.match(ordinary, /^<article class="report">/);
    for (const restricted of [[], null, false, 'latest', latest(), { 0: latest(), length: 1 }]) {
      assert.equal(renderBody(recordWith({ ...round(), restricted })), ordinary);
    }
  });

  test('DELIBERATE PIN incomplete rows add no text and leave the report readable', () => {
    const ordinary = renderBody(recordWith(round()));
    assert.match(ordinary, /^<article class="report">/);
    for (const row of [latest(), covering('FY 2024')]) {
      for (const key of Object.keys(row)) {
        const incomplete = { ...row };
        delete incomplete[key];
        assert.equal(renderBody(recordWith({ ...round(), restricted: [incomplete] })), ordinary,
          'missing ' + key);
      }
    }
    assert.equal(renderBody(recordWith({ ...round(), restricted: [null, {}] })), ordinary);
  });
});
