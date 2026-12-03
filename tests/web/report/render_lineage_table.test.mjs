import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderDocument } from '../../../web/report/render.mjs';

const record = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));

function content(html, pattern, label) {
  const match = html.match(pattern);
  assert.ok(match, `expected ${label}`);
  return match[1];
}

function lineage(html) {
  return content(html, /<section id="lineage">([\s\S]*?)<\/section>/, 'the lineage section');
}

function text(html) {
  return html.replace(/<[^>]+>/g, '').replaceAll('&quot;', '"').trim();
}

test('a quotation with only a passage link keeps that link alone in the Filing column', () => {
  const link = 'https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm';
  const parts = [
    { text: 'Demand increased ' },
    { ref: 'S-demand', rendered: {
      kind: 'text', company: 'NVDA', accession: '0001045810-26-000021', filed: '2026-02-25',
      link, block: 7, start: 0, end: 12, quote: 'Demand rose.',
    } },
  ];
  const section = lineage(renderDocument({
    ...record, settings: { ask_mode: 'workflow' }, sections: [{ kind: 'summary', blocks: [{ parts }] }],
  }));
  const headings = Array.from(section.matchAll(/<th>([^<]+)<\/th>/g), match => match[1]);
  const row = content(section, /<tr\b[^>]*\bid="L1"[^>]*>([\s\S]*?)<\/tr>/, 'the cited row');
  const cells = Array.from(row.matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/g), match => match[1]);
  assert.deepEqual(headings, ['#', 'Claim', 'Company', 'Filing', 'Position', 'Value or Quotation']);
  assert.deepEqual(cells.map(text), [
    '1', 'Demand increased [1]', 'NVDA', 'open at this passage', 'Block 7 · chars 0–12', 'Demand rose.',
  ]);
  assert.equal(cells[3].trim(), `<a href="${link}">open at this passage</a>`);
});

test('the lineage legend explains each column and how to read a filing position', () => {
  const section = lineage(renderDocument(record));
  const legend = text(content(section, /<p class="lineage-legend">([\s\S]*?)<\/p>/, 'the lineage legend'));
  assert.deepEqual(legend.split('; '), [
    '# the citation number used in the text',
    'Claim the sentence that cites it',
    'Company the ticker',
    'Filing link to the SEC copy of the filing',
    'Position where in the filing: Block is the numbered paragraph or table in the filing’s text as extracted, '
      + 'row/col the cell of a table, chars the start and end of the quotation within the block',
    'Value or Quotation the figure as printed, or the quoted words.',
  ]);
});

test('What was looked up lists action, request, tickers and result in call sequence', () => {
  const calls = [
    { tool: 'search_text', arguments: { query: 'chip demand', tickers: ['NVDA'] }, handles: ['S-1', 'S-2'] },
    { tool: 'get_facts', arguments: { metric: 'operating_income', span: 'year', tickers: ['AMD'] }, handles: ['F-1'] },
    { tool: 'select_evidence', arguments: { handles: ['S-1', 'S-2', 'F-1'] }, handles: ['S-2', 'F-1'] },
    { tool: 'search_text', arguments: { query: 'backlog', tickers: ['AMD'] }, handles: [] },
    { tool: 'get_facts', arguments: { metric: 'revenue', tickers: ['NVDA'] }, handles: [], disposition: 'refused' },
  ];
  const ledger = calls.map((call, i) => ({ sequence: i + 1, disposition: 'served', ...call })).reverse();
  const html = renderDocument({ ...record, ledger });
  const list = content(html, /<h2\b[^>]*>What was looked up<\/h2>\s*<ol>([\s\S]*?)<\/ol>/, 'the lookup list');
  assert.deepEqual(Array.from(list.matchAll(/<li>([\s\S]*?)<\/li>/g), match => text(match[1])), [
    'Searched filing text — “chip demand” — NVDA — 2 passages',
    'Looked up figures — operating income, year — AMD — 1 figure',
    'Selected evidence —  — NVDA, AMD — 1 passage, 1 figure',
    'Searched filing text — “backlog” — AMD — 0 passages',
    'Looked up figures — revenue — NVDA — refused',
  ]);
});

test('only the final round at the limit shows the unmade query and tickers from would_search', () => {
  const rounds = ['initial demand', 'regional demand'].map((query, i) => ({
    n: i + 1, actions: [], judged: [],
    enough: { verdict: 'gather_more', needs: [{
      id: 'demand', state: 'partly', next: { action: 'search', value: 'broader demand' },
      would_search: { action: 'search', query, tickers: ['AMD', 'NVDA'] },
    }] },
  }));
  const workflow = {
    rounds, stopped: 'bounds', settings: { bounds: { rounds: 2 } },
    needs: { items: [{ id: 'demand', topic: 'Demand outlook' }] },
  };
  const html = renderDocument({ ...record, workflow });
  const section = text(content(html, /<section class="workflow-rounds">([\s\S]*?)<\/section>/, 'workflow rounds'));
  const [first, last] = section.split('Round 2:');
  assert.ok(last, 'expected a second round');
  assert.match(first, /asked to search again for "broader demand"/);
  assert.doesNotMatch(first, /Next search, not made/);
  assert.match(last, /Demand outlook \(partly\) — Next search, not made \(round limit reached\): "regional demand" for AMD, NVDA/);
});
