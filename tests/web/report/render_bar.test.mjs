import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { lineageCsv, lineageRows, renderDocument, sectionLinkLabel } from '../../../web/report/render.mjs';

const readJson = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const record = readJson('../../fixtures/s1/record.json');
const eliza = readJson('../../../web/report/themes/eliza.json');

function navContent(html) {
  const nav = html.match(/<nav class="report-nav">([\s\S]*?)<\/nav>/);
  assert.ok(nav, 'expected a report nav in the document');
  return nav[1];
}

function documentStyles(html) {
  const style = html.match(/<style>([\s\S]*?)<\/style>/);
  assert.ok(style, 'expected a document stylesheet');
  return style[1];
}

test('sectionLinkLabel uses short report labels, preserves tickers and bounds the title-case fallback', () => {
  for (const [heading, label] of [
    ['Summary', 'Summary'],
    ['Berkshire Hathaway (BRK.B)', 'BRK.B'],
    ['NVDA', 'NVDA'],
    ['Across companies', 'Comparison'],
    ['Figures cited', 'Figures'],
    ['Key figures', 'Key Figures'],
    ['Not available, and why', 'Not Available'],
    ['Not found', 'Not Found'],
    ['Filings cited', 'Sources'],
    ['Data lineage', 'Lineage'],
    ['What was looked up', 'Lookup'],
    ['Cost', 'Cost'],
    ['Metrics', 'Metrics'],
    ['Other findings · detail · more', 'Other Findings'],
    ['abcdefghijklmnopqrstuvwxYZ · detail', 'Abcdefghijklmnopqrstuvwx'],
  ]) {
    assert.equal(sectionLinkLabel(heading), label, heading);
  }
});

test('bar links land on the start of the report and on each labelled heading', () => {
  const html = renderDocument({
    ...record,
    workflow: { v: 1, scope: { how: 'given', tickers: ['NVDA'] }, rounds: [] },
    resolution: { companies: [{ ticker: 'NVDA', name: 'A & B' }] },
  }, eliza);
  const nav = navContent(html);
  assert.match(html, /<main>\s*<[^>]+\sid="top"[^>]*>/);
  const headings = [...html.matchAll(/<h2 id="([^"]+)">([^<]*)<\/h2>/g)];
  const links = [...nav.matchAll(/<a href="#([^"]+)">([^<]*)<\/a>/g)];
  const labels = headings.map(([, , heading]) => sectionLinkLabel(heading));
  assert.ok(labels.includes('NVDA') && labels.includes('Metrics'));
  assert.deepEqual(links.map(([, id, label]) => [id, label]),
    headings.map(([, id], index) => [id, labels[index]]));
  assert.equal(new Set(links.map(link => link[1])).size, links.length);
});

function metrics(fields) {
  const html = renderDocument({ ...record, ...fields }, eliza);
  const afterHeader = html.slice(html.indexOf('</header>') + '</header>'.length);
  const section = afterHeader.match(/^\s*<section id="metrics"><h2\b[^>]*>Metrics<\/h2>([\s\S]*?)<\/section>/);
  assert.ok(section, 'expected Metrics immediately after the first header');
  return [...section[1].matchAll(/<dt>([^<]*)<\/dt>\s*<dd>([^<]*)<\/dd>/g)]
    .map(([, label, value]) => [label, value]).sort();
}

test('Metrics follows the header with workflow time, both costs, calls and token counts', () => {
  assert.deepEqual(metrics({
    seconds: 9,
    workflow: { seconds: 41, cost_usd: '0.1200' },
    tokens: { cost_usd: '0.0083', input_tokens: 312, output_tokens: 76 },
    provider_calls: [{}, {}],
  }), [
    ['Answer cost', '$0.0083'], ['Model calls', '2'], ['Time taken', '41 s'],
    ['Tokens in', '312'], ['Tokens out', '76'], ['Workflow cost', '$0.1200'],
  ]);
});

test('Metrics uses record seconds and numeric calls, omits missing values and labels unknown cost', () => {
  assert.deepEqual(metrics({ seconds: 41, provider_calls: 3, tokens: { cost_usd: null } }), [
    ['Answer cost', 'unknown'], ['Model calls', '3'], ['Time taken', '41 s'],
  ]);
});

test('lineage shows short positions and formatted evidence in six columns and retains every CSV field', () => {
  const html = renderDocument(record, eliza);
  const section = html.match(/<section id="lineage">([\s\S]*?)<\/section>/);
  assert.ok(section);
  assert.deepEqual([...section[1].matchAll(/<th>([^<]+)<\/th>/g)].map(m => m[1]),
    ['#', 'Claim', 'Company', 'Filing', 'Position', 'Value or Quotation']);

  const rows = lineageRows(record);
  const positions = ['Block 41 · row 3 · col 2', 'Block 12 · chars 36899–37199'];
  const evidence = ['$215.9B', rows[1].quote.slice(0, 160)];
  const filingLinks = [
    [[rows[0].sec_url, 'SEC filing']],
    [[rows[1].sec_url, 'SEC filing'],
      [rows[1].sec_url + '#:~:text=and%20may%20continue%20to%20affect%20our', 'open at this passage']],
  ];
  const dataRows = [...section[1].matchAll(/<tr\b[^>]*>(<td\b[\s\S]*?)<\/tr>/g)];
  assert.equal(dataRows.length, 2);
  for (const [index, match] of dataRows.entries()) {
    const row = rows[index];
    const cells = [...match[1].matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/g)].map(m => m[1]);
    assert.equal(cells.length, 6);
    const visible = cells.map(cell => cell.replace(/<[^>]*>/g, ''));
    assert.deepEqual(visible.slice(0, 3), [String(row.n), row.claim, row.company]);
    const links = [...cells[3].matchAll(/<a href="(https:\/\/www\.sec\.gov\/[^"]+)">([^<]+)<\/a>/g)];
    assert.deepEqual(links.map(([, href, label]) => [href, label]), filingLinks[index]);
    assert.equal(cells[3].trim(), links.map(m => m[0]).join(' '));
    assert.equal(visible[4], positions[index]);
    assert.equal(visible[5], evidence[index]);
  }

  const [csvHeader] = lineageCsv(record).split('\r\n');
  const columns = csvHeader.slice(1, -1).split('","');
  assert.deepEqual(columns.sort(), Object.keys(rows[0]).sort());
});

test('screen lineage scrolls with whole words, single-line headers and four nowrap columns', () => {
  const screen = documentStyles(renderDocument(record, eliza)).split('@media print')[0];
  const rules = [...screen.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .flatMap(([, selectors, css]) => selectors.split(',').map(selector => [selector.trim(), css]));
  const declarations = selector => rules.filter(([target]) => target === selector)
    .map(([, css]) => css).join(';');
  const lineage = declarations('#lineage');
  for (const [property, value] of [
    ['overflow-x', 'auto'], ['overflow-wrap', 'normal'], ['word-break', 'normal'], ['hyphens', 'none'],
  ]) {
    assert.match(lineage, new RegExp(`(?:^|;)\\s*${property}\\s*:\\s*${value}\\s*(?:;|$)`));
  }
  for (const [selector, css] of rules) {
    if (selector.includes('#lineage')) assert.doesNotMatch(css, /overflow-wrap\s*:\s*anywhere/);
  }
  for (const selector of ['th', 'td:first-child', 'td:nth-child(3)', 'td:nth-child(4)', 'td:nth-child(5)']) {
    assert.match(declarations('#lineage ' + selector), /(?:^|;)\s*white-space\s*:\s*nowrap\s*(?:;|$)/, selector);
  }
});
