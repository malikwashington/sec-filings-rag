import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderDocument, renderText } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const filing = 'https://www.sec.gov/Archives/filing.htm';

for (const [name, quote, fragment] of [
  ['uses exactly six whole words starting with word two',
    'Margins improved across all major product categories worldwide', '#:~:text=improved%20across%20all%20major%20product%20categories'],
  ['restarts after words containing digits',
    'Sales grew in Q4 across 2025 as demand for our products rose further', '#:~:text=as%20demand%20for%20our%20products%20rose'],
  ['percent-encodes hyphens inside words',
    'Our year-over-year sales rose across major markets', '#:~:text=year%2Dover%2Dyear%20sales%20rose%20across%20major%20markets'],
  ['falls back to the filing when digits interrupt every three-word run',
    'Sales rose in 2025 across Q4 markets', ''],
]) {
  test(`passage link ${name}`, () => {
    const html = renderText({ quote, link: filing + '#old-fragment' });
    const link = html.match(/<a href="([^"]+)">open at this passage<\/a>/);
    assert.equal(link?.[1], filing + fragment);
  });
}

for (const [name, element] of [
  ['href', '<use href="#mark"/>'],
  ['src', '<image src="mark.png"/>'],
  ['url()', '<path fill="url(#paint)"/>'],
  ['@import', '<style>@import "brand.css"</style>'],
  ['script', '<script>void 0</script>'],
  ['an event handler', '<g onload="void 0"/>'],
]) {
  test(`omits the entire SVG logo when it contains ${name}`, () => {
    const html = renderDocument(fixture, { brand: { logoSvg: `<svg>${element}</svg>` } });
    assert.doesNotMatch(html, /<svg\b|class="logo"/i);
    assert.ok(!html.includes(element));
  });
}

test('keeps a plain SVG logo inside the link to the top of the report', () => {
  const svg = '<svg viewBox="0 0 8 8"><circle cx="4" cy="4" r="3"/></svg>';
  const html = renderDocument(fixture, { brand: { logoSvg: svg } });
  const logo = html.match(/<a\b[^>]*href="#top"[^>]*>([\s\S]*?)<\/a>/);
  assert.equal(logo?.[1], svg);
});

const hostile = `<img src=x onerror=1>&"'`;
const escaped = '&lt;img src=x onerror=1&gt;&amp;&quot;&#39;';

function hostileRecord() {
  const record = structuredClone(fixture);
  const section = record.sections[0];
  section.kind = 'discussion';
  const fact = section.blocks[0].parts[1].rendered;
  section.blocks[0].findings = [{ kind: 'name_spelling', word: 'misspelt', expected: 'correct', ticker: fact.company }];
  section.blocks.push({ parts: [{ ref: 'C-calculated', rendered: {
    ...fact, kind: 'calc', inputs: [{ role: 'numerator', metric: fact.metric, rendered: fact }],
  } }] });
  record.rejected[0].matched = ['rejected number'];
  record.not_found[0].need = 'missing evidence';
  record.not_found[0].cited = true;
  Object.assign(record, {
    scope_note: 'scope note',
    resolution: { companies: [{ ticker: fact.company, name: 'Company name' }] },
    workflow: { rounds: [], settings: { helpers: { note: 'helper note' } } },
    provenance: { setup: { fingerprint: 'setup digest' }, sources: [{ accession: fact.accession,
      document_canonical_sha256: 'document digest', extraction_sha256: 'extraction digest', fetched_at: 'fetch time' }] },
    unavailable: [{ ticker: fact.company, metric: 'unavailable measure', period_end: 'period', status: 'gap', sequence: 1 }],
    key_figures: [{ ticker: fact.company, metric: 'key measure', values: [fact], missing: 'prior value missing' }],
    tokens: { input_tokens: 'input count', output_tokens: 'output count' },
    cost: {
      answer: { provider: 'provider', model: 'answer model', calls: 1, cost_usd: 'answer cost' },
      helpers: { provider: 'provider', models: ['helper model'], calls: 1, cost_usd: 'helper cost' },
      embeddings: { provider: 'provider', model: 'embedding model', calls: 1, cost_usd: 'embedding cost' },
      total_usd: 'total cost', mismatch: { workflow_cost_usd: 'workflow cost', steps_sum_usd: 'step sum' },
    },
  });

  // Keep dispatch values and the SEC origin so the normal render paths run.
  return JSON.parse(JSON.stringify(record), (key, value) => {
    if (typeof value !== 'string' || key === 'kind' || key === 'type'
      || (key === 'status' && value === 'ok') || (key === 'reason' && value === 'literal_number')) return value;
    if (value.startsWith('https://www.sec.gov/')) return value.replace('www.sec.gov/', 'www.sec.gov/' + hostile);
    return hostile + value;
  });
}

function assertSafeDocument(html) {
  assert.doesNotMatch(html, /<img\b/i);
  // Detect partial escaping too, including inside link attributes and titles.
  assert.doesNotMatch(html.replaceAll(escaped, ''), /img src=x onerror=1(?:>|&gt;)/);
}

test('escapes record strings throughout the finished report document', () => {
  const html = renderDocument(hostileRecord());
  assertSafeDocument(html);
  for (const value of [
    '<title>Filing report: ' + escaped, '<h1>' + escaped, 'download="lineage-' + escaped,
    'href="https://www.sec.gov/' + escaped, '<footer>Generated from record ' + escaped,
    ...['scope note', 'Company name', 'helper note', 'Revenue for the fiscal year was ',
      'Export control restrictions', 'Risk factors.', 'misspelt', 'correct', 'numerator',
      'rejected number', 'missing evidence', 'unavailable measure', 'key measure', 'prior value missing',
      'setup digest', 'export control restrictions', 'input count', 'step sum'].map(text => escaped + text),
  ]) {
    assert.ok(html.includes(value), `missing escaped output: ${value}`);
  }
  for (const id of ['L1', 'L2', 'L3']) assert.ok(html.includes(`<tr id="${id}"`), id);
});

test('escapes the failure reason in a failed report document', () => {
  const html = renderDocument({ ...hostileRecord(), status: 'failed', failure: hostile + 'failure reason' });
  assertSafeDocument(html);
  assert.ok(html.includes('This question failed: ' + escaped + 'failure reason'));
});
