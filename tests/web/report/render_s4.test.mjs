// Computed figures in report claims, figures tables and lineage exports.
import {describe, test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import * as render from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const defaultTheme = JSON.parse(readFileSync(new URL('../../../web/report/theme.json', import.meta.url), 'utf8'));
const copy = () => structuredClone(fixture);

const SEC = 'https://www.sec.gov/';
const HOSTILE = '"><script>alert(1)</script><img src=x onerror=alert(2)> & \'x\' <b>y</b>';
const NOTE = 'Computed figures are our arithmetic on the filing\'s tagged figures. '
  + 'They are not the company\'s own adjusted measures.';
const CALC_HANDLE = 'C-0123456789abcdef';

// ---- helpers: reading the HTML the renderer returns (as in render_s3.test.mjs and render_s4b.test.mjs) ----

const unescape = (value) => value.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
  .replace(/&#39;|&#x27;|&apos;/gi, "'").replace(/&middot;|&#183;|&#xB7;/gi, '·').replace(/&nbsp;|&#160;/g, ' ')
  .replace(/&amp;/g, '&');
const words = (html) => unescape(html.replace(/<style\b[\s\S]*?<\/style>/gi, ' ').replace(/<[^>]*>/g, ' '))
  .replace(/\s+/g, ' ').trim();
const withoutStyle = (html) => html.replace(/<style\b[\s\S]*?<\/style>/gi, '');
function hrefs(html) {
  const links = [];
  for (const [tag] of html.matchAll(/<[a-z][^>]*>/gi)) {
    for (const [, name, quoted, single, bare] of tag.matchAll(/\s([^\s=/>]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g)) {
      if (['href', 'src', 'action'].includes(name.toLowerCase())) links.push(quoted ?? single ?? bare);
    }
  }
  return links;
}
const tables = (html) => [...html.matchAll(/<table\b[^>]*>([\s\S]*?)<\/table>/gi)].map((table) => (
  [...table[1].matchAll(/<tr\b([^>]*)>([\s\S]*?)<\/tr>/gi)].map((row) => ({
    html: row[2],
    cells: [...row[2].matchAll(/<(t[dh])\b[^>]*>([\s\S]*?)<\/\1>/gi)].map((cell) => words(cell[2])),
    raw: [...row[2].matchAll(/<(t[dh])\b[^>]*>([\s\S]*?)<\/\1>/gi)].map((cell) => cell[2]),
  }))));
// A table's body rows as objects keyed by its own column heads, so that a later column does not move a test.
function byHead(rows) {
  assert.ok(rows?.length, 'expected a table for the record containing a computed figure');
  return rows.slice(1).map((row) => Object.fromEntries(rows[0].cells.map((head, at) =>
    [head, {text: row.cells[at], html: row.raw[at]}])));
}
const count = (text, piece) => text.split(piece).length - 1;
const inOrder = (text, pieces) => {
  let from = 0;
  for (const piece of pieces) {
    const at = text.indexOf(piece, from);
    assert.ok(at >= 0, `missing or out of order: ${piece}`);
    from = at + piece.length;
  }
};
function assertNoMarkupFromTheRecord(html, label) {
  assert.equal(/<script/i.test(html), false, `${label}: script`);
  assert.equal(/<img/i.test(html), false, `${label}: img`);
  assert.equal(/<b>y<\/b>/i.test(html), false, `${label}: b`);
  for (const [tag] of withoutStyle(html).matchAll(/<[^>]*>/g)) {
    assert.equal(/\bon\w+\s*=/i.test(tag.replace(/"[^"]*"|'[^']*'/g, '""')), false, `${label}: ${tag.slice(0, 80)}`);
  }
  for (const href of hrefs(withoutStyle(html))) {
    assert.ok(href.startsWith(SEC) || /^#(?:L\d+|s-\d+|top)$/.test(href) || href.startsWith('data:text/csv'), `${label}: ${href}`);
  }
}
// RFC 4180, every field quoted; the header row names the columns, whatever their number.
function parseCsv(csv) {
  const rows = [];
  let row = [];
  let at = 0;
  while (at < csv.length) {
    assert.equal(csv[at], '"', `a field starts with a double quote at ${at}`);
    let field = '';
    at += 1;
    for (;;) {
      assert.ok(at < csv.length, 'a quoted field is closed');
      if (csv[at] === '"' && csv[at + 1] === '"') { field += '"'; at += 2; continue; }
      if (csv[at] === '"') { at += 1; break; }
      field += csv[at];
      at += 1;
    }
    row.push(field);
    if (csv[at] === ',') { at += 1; continue; }
    assert.equal(csv.slice(at, at + 2), '\r\n', `a row ends with CR LF at ${at}`);
    at += 2;
    rows.push(row);
    row = [];
  }
  return rows;
}
const csvObjects = (csv) => {
  const [header, ...rows] = parseCsv(csv);
  return rows.map((row) => Object.fromEntries(header.map((name, index) => [name, row[index]])));
};

// ---- helpers: records made from the shared fixture, never by editing it ----

const baseFact = fixture.sections[0].blocks[0].parts[1].rendered;
const baseText = fixture.sections[0].blocks[1].parts[1].rendered;
const A1 = '0000000001-99-000001';
const A2 = '0000000002-99-000002';
const url = (accession) => `${SEC}Archives/edgar/data/1/${accession}.htm`;
const fact = (over) => ({...structuredClone(baseFact), ...over});
const entry = (sequence, handles, over = {}) => ({
  call_id: `call-${sequence}`, sequence, tool: 'get_facts', arguments: {marker: `args-${sequence}`},
  disposition: 'served', payload_sha256: String(sequence).repeat(64).slice(0, 64), handles, matched: true,
  admitted: `2026-11-30T19:0${sequence}:00Z`, recorded: `2026-11-30T19:0${sequence}:30Z`, ...over,
});
// MCD's 2025 inputs (design-v1-s4.md C2). Labels are null unless a test gives one, so that renderFact prints
// them as the built renderer does, before and after RN27.
const mcdFact = (over) => fact({company: 'MCD', metric: 'operating_income', period_start: '2025-01-01',
                                period_end: '2025-12-31', display: '12,393', scale: 'millions', unit: 'USD',
                                value: '12393000000', display_source: 'cell', accession: A1, filed: '2026-02-24',
                                sec_url: url(A1), location: {block: 69, row: 12, position: 2}, label: null, ...over});
const operatingIncome = (over) => mcdFact(over);
const depreciation = (over) => mcdFact({metric: 'depreciation_amortization', display: '2,199', value: '2199000000',
                                        location: {block: 70, row: 3, position: 2}, ...over});
const revenue = (over) => mcdFact({metric: 'revenue', display: '26,873', value: '26873000000',
                                   location: {block: 69, row: 3, position: 2}, ...over});
const calc = (over) => ({
  kind: 'calc', value: '14592000000', unit: 'USD', display: '14,592,000,000', company: 'MCD', metric: 'ebitda',
  rule: 'sum', places: null, period_start: '2025-01-01', period_end: '2025-12-31', accession: A1,
  filed: '2026-02-24', sec_url: url(A1),
  inputs: [{role: 'plus', metric: 'operating_income', rendered: operatingIncome()},
           {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation()}],
  ...over,
});
const margin = (over) => calc({
  metric: 'ebitda_margin', unit: 'ratio', value: '0.5430', display: '54.3%', rule: 'ratio', places: 4,
  inputs: [{role: 'plus', metric: 'operating_income', rendered: operatingIncome()},
           {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation()},
           {role: 'over', metric: 'revenue', rendered: revenue()}],
  ...over,
});
const operatingMargin = () => margin({
  metric: 'operating_margin', value: '0.4612', display: '46.1%',
  inputs: [{role: 'plus', metric: 'operating_income', rendered: operatingIncome()},
           {role: 'over', metric: 'revenue', rendered: revenue()}],
});
const freeCashFlow = () => calc({
  metric: 'free_cash_flow', value: '-3100000000', display: '-3,100,000,000', rule: 'sum',
  inputs: [{role: 'plus', metric: 'operating_cash_flow',
            rendered: mcdFact({metric: 'operating_cash_flow', display: '9,447', value: '9447000000',
                               location: {block: 80, row: 20, position: 2}})},
           {role: 'minus', metric: 'capex',
            rendered: mcdFact({metric: 'capex', display: '12,547', value: '12547000000',
                               location: {block: 80, row: 31, position: 2}})}],
});
// NVIDIA's growth of F1, question 3: both years from the same filing.
const nvdaRevenue = (over) => fact({label: null, ...over});
const growth = (over) => ({
  kind: 'calc', value: '0.6547', unit: 'ratio', display: '65.5%', company: 'NVDA', metric: 'revenue_growth',
  rule: 'growth', places: 4, period_start: '2025-01-27', period_end: '2026-01-25', accession: baseFact.accession,
  filed: baseFact.filed, sec_url: baseFact.sec_url,
  inputs: [{role: 'current', metric: 'revenue', rendered: nvdaRevenue()},
           {role: 'prior', metric: 'revenue',
            rendered: nvdaRevenue({period_start: '2024-01-29', period_end: '2025-01-26', display: '130,497',
                                   value: '130497000000', location: {block: 41, row: 3, position: 4}})}],
  ...over,
});
// A record citing, in this order: a tagged figure, a computed figure, a quotation; the computed figure served
// by its own get_facts call.
function computedRecord(rendered = calc(), change = () => {}) {
  const record = copy();
  Object.assign(record, {
    question: 'COMPUTED QUESTION', question_id: 'q-calc', outcome: 'answered', rejected: [], not_found: [],
    scope: {tickers: ['MCD'], forms: ['10-K']},
    sections: [
      {kind: 'summary', blocks: [
        {type: 'claim', parts: [{text: 'Operating income was '}, {ref: 'F-one', rendered: operatingIncome()},
                                {text: ' and EBITDA, computed by us, was '}, {ref: CALC_HANDLE, rendered},
                                {text: '.'}]},
      ]},
      {kind: 'discussion', blocks: [
        {type: 'claim', parts: [{text: 'The company says: '},
                                {ref: 'S-0001045810-26-000021/12@36899-37199', rendered: structuredClone(baseText)}]},
      ]},
    ],
    ledger: [entry(1, ['F-one']), entry(2, [CALC_HANDLE]),
             entry(3, ['S-0001045810-26-000021/12@36899-37199'], {tool: 'search_text'})],
    unavailable: [],
  });
  change(record);
  return record;
}
// The standalone fact has the same company, metric and period as an input, but was
// served from a different filing. All operands of the calculation still share A1.
function otherFilingRecord() {
  return computedRecord(calc(), (r) => {
    r.sections[0].blocks[0].parts[1].rendered = operatingIncome({accession: A2, sec_url: url(A2),
      filed: '2026-03-02', display: '12,500', value: '12500000000', location: {block: 4, row: 5, position: 1}});
  });
}

const PRIOR_HANDLE = 'C-3333333333333333';
function twoYearsOfEbitda() {
  const filing = {period_start: '2024-01-01', period_end: '2024-12-31', accession: A2,
                  sec_url: url(A2), filed: '2025-02-25'};
  const prior = calc({...filing, display: '13,000,000,000', value: '13000000000', inputs: [
    {role: 'plus', metric: 'operating_income', rendered: operatingIncome({...filing, display: '11,000', value: '11000000000'})},
    {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation({...filing, display: '2,000', value: '2000000000'})},
  ]});
  return computedRecord(calc(), (record) => {
    record.sections[0].blocks.push({type: 'claim', parts: [{text: 'Prior year EBITDA was '}, {ref: PRIOR_HANDLE, rendered: prior}]});
    record.ledger.push(entry(4, [PRIOR_HANDLE]));
  });
}

const failedWithCalc = () => computedRecord(calc(), (record) => {
  Object.assign(record, {status: 'failed', failure: 'provider_error', outcome: null});
});
function calcRow(record) {
  const row = render.lineageRows(record).find((r) => r.kind === 'computed figure');
  assert.ok(row, 'expected a computed figure in lineageRows');
  return row;
}
const calcFigure = (record) => byHead(tables(render.renderFigures(record))[0]).find((row) => row.Measure.text !== 'operating_income');

function section(html, heading) {
  const match = [...html.matchAll(/<section\b[^>]*><h2\b[^>]*>([^<]+)<\/h2>([\s\S]*?)<\/section>/g)]
    .find(([, title]) => title === heading);
  assert.ok(match, `expected the ${heading} section`);
  return match[2];
}

const documentFor = (record) => render.renderDocument(record, defaultTheme);
const lineageTable = (record) => tables(section(documentFor(record), 'Data lineage'))[0];

function summaryCalc(record) {
  const summary = section(documentFor(record), 'Summary');
  const matches = [...summary.matchAll(/<span class="calc" title="([^"]*)">([^<]*)<\/span>/g)];
  assert.equal(matches.length, 1);
  return {value: words(matches[0][2]), title: unescape(matches[0][1])};
}

describe('RN15: computed figures in report claims', () => {
  test('EBITDA shows the sum with its two operands in the tooltip', () => {
    const {value, title} = summaryCalc(computedRecord());
    assert.equal(value, '$14.6B');
    inOrder(title, ['computed by us', '14,592,000,000 USD', 'MCD', 'ebitda', '2025-01-01 to 2025-12-31',
                    'plus $12.4B', 'operating_income', 'plus $2.2B', 'depreciation_amortization']);
  });

  test('free cash flow keeps its negative sign and the plus and minus roles', () => {
    const {value, title} = summaryCalc(computedRecord(freeCashFlow()));
    assert.equal(value, '-$3.1B');
    inOrder(title, ['free_cash_flow', 'plus $9.4B', 'operating_cash_flow', 'minus $12.5B', 'capex']);
  });

  test('margin tooltips distinguish the numerator inputs from the denominator', () => {
    const ebitda = summaryCalc(computedRecord(margin()));
    assert.equal(ebitda.value, '54.3%');
    inOrder(ebitda.title, ['ebitda_margin', 'plus $12.4B', 'operating_income', 'plus $2.2B',
                           'depreciation_amortization', 'over $26.9B', 'revenue']);
    const operating = summaryCalc(computedRecord(operatingMargin()));
    assert.equal(operating.value, '46.1%');
    inOrder(operating.title, ['operating_margin', 'plus $12.4B', 'operating_income', 'over $26.9B', 'revenue']);
    assert.doesNotMatch(operating.title, /depreciation_amortization/);
  });

  test('growth shows current and prior revenue with their respective periods and roles', () => {
    const {value, title} = summaryCalc(computedRecord(growth()));
    assert.equal(value, '65.5%');
    inOrder(title, ['revenue_growth', 'current $215.9B', 'revenue', '2025-01-27 to 2026-01-25',
                    'prior $130.5B', 'revenue', '2024-01-29 to 2025-01-26']);
  });

  test('each operand retains its printed value, scale, label and location in the tooltip', () => {
    const rendered = calc();
    rendered.inputs[0].rendered = operatingIncome({label: 'Operating income'});
    rendered.inputs[1].rendered = depreciation({scale: 'thousands', display: '2,199,000'});
    const {title} = summaryCalc(computedRecord(rendered));
    inOrder(title, ['plus $12.4B', '12,393 millions USD', 'printed as "Operating income"',
                    'block 69, row 12, position 2', 'plus $2.2B', '2,199,000 thousands USD',
                    'block 70, row 3, position 2']);
    assert.deepEqual(hrefs(render.renderCalc(rendered)), [url(A1), url(A1)]);
  });

  test('missing operands are identified by role without hiding the recorded result', () => {
    const some = calc();
    some.inputs[0].rendered = null;
    const partial = summaryCalc(computedRecord(some));
    assert.equal(partial.value, '$14.6B');
    inOrder(partial.title, ['plus input not recorded', 'plus $2.2B']);
    const none = margin({inputs: margin().inputs.map(input => ({...input, rendered: null}))});
    const missing = summaryCalc(computedRecord(none));
    assert.equal(missing.value, '54.3%');
    assert.deepEqual(missing.title.split('; ').slice(1),
      ['plus input not recorded', 'plus input not recorded', 'over input not recorded']);
  });

  test('the recorded value and unit determine the result even when display and inputs disagree', () => {
    const dollars = summaryCalc(computedRecord(calc({display: '2,000', value: '1000'})));
    assert.equal(dollars.value, '$1,000');
    assert.ok(dollars.title.includes('2,000 USD'));
    const ratio = summaryCalc(computedRecord(margin({display: '12.3%', value: '0.9999'})));
    assert.equal(ratio.value, '100.0%');
    assert.ok(ratio.title.includes('12.3%'));
  });

  test('computed figures and operand descriptions escape record text', () => {
    const input = operatingIncome({display: HOSTILE, label: HOSTILE, sec_url: `${SEC}x" onmouseover="alert(3)`});
    const rendered = calc({display: HOSTILE, company: HOSTILE, metric: HOSTILE, period_start: HOSTILE,
                           inputs: [{role: HOSTILE, metric: input.metric, rendered: input}]});
    const html = render.renderCalc(rendered);
    assertNoMarkupFromTheRecord(html, 'renderCalc');
    assert.deepEqual(hrefs(html).map(unescape), [input.sec_url]);
    const {value, title} = summaryCalc(computedRecord(rendered));
    assert.equal(value, '$14.6B');
    inOrder(title, [HOSTILE + ' USD', HOSTILE, HOSTILE, HOSTILE, HOSTILE + ' $12.4B', HOSTILE, `printed as "${HOSTILE}"`]);
  });

  test('renderReport prints a computed figure through renderCalc, in its place in the claim', () => {
    const record = computedRecord();
    const rendered = record.sections[0].blocks[0].parts[3].rendered;
    const html = render.renderReport(record);
    assert.ok(html.includes(render.renderCalc(rendered)));
    assert.ok(html.includes(` and EBITDA, computed by us, was ${render.renderCalc(rendered)}.`));
    assert.equal(html.includes('<blockquote>14,592,000,000'), false, 'not as a quotation');
    inOrder(html, [render.renderFact(operatingIncome()), render.renderCalc(rendered), render.renderText(baseText)]);
  });

  test('the Summary shows formatted figures with citations and keeps provenance out of the prose', () => {
    const record = computedRecord();
    for (const html of [render.renderBody(record), documentFor(record)]) {
      const summary = section(html, 'Summary');
      assert.equal(words(summary), 'Operating income was $12.4B [1] and EBITDA, computed by us, was $14.6B [2] .');
      assert.deepEqual(hrefs(summary), [url(A1), '#L1', '#L2']);
      assert.match(section(html, 'Data lineage'), /<tr id="L2"/);
    }
  });

  test('a separately cited operating income from another filing cannot replace the formula input', () => {
    const record = otherFilingRecord();
    const summary = section(documentFor(record), 'Summary');
    assert.deepEqual(hrefs(summary), [url(A2), '#L1', '#L2']);
    assert.ok(words(summary).includes('Operating income was $12.5B [1]'));
    const {title} = summaryCalc(record);
    inOrder(title, ['plus $12.4B', 'operating_income', 'filed 2026-02-24', 'block 69, row 12, position 2']);
    assert.doesNotMatch(title, /12,500|2026-03-02/);
    assert.deepEqual(hrefs(render.renderCalc(record.sections[0].blocks[0].parts[3].rendered)), [url(A1), url(A1)]);
  });

  test('a sum, a margin and growth appear in claim order with distinct citations', () => {
    const record = computedRecord(calc(), (changed) => {
      changed.sections[0].blocks.push({type: 'claim', parts: [{text: 'Margin '}, {ref: 'C-1111111111111111', rendered: margin()},
                                                              {text: ' growth '}, {ref: 'C-2222222222222222', rendered: growth()}]});
      changed.ledger.push(entry(4, ['C-1111111111111111', 'C-2222222222222222']));
    });
    const summary = section(documentFor(record), 'Summary');
    inOrder(words(summary), ['$14.6B [2]', 'Margin 54.3% [3]', 'growth 65.5% [4]']);
    assert.deepEqual(hrefs(summary), [url(A1), '#L1', '#L2', '#L3', '#L4']);
  });
});

describe('RN16: a computed figure in the figures table', () => {
  test('a row for the computed figure, "computed by us" in as_printed, each key from `rendered`', () => {
    const rows = render.figureRows(computedRecord());
    assert.equal(rows.length, 2);
    const row = rows.find((candidate) => candidate.measure === 'ebitda');
    assert.ok(row, 'the computed figure has a row');
    assert.deepEqual(row, {
      n: 2, company: 'MCD', measure: 'ebitda', period: '2025-01-01 to 2025-12-31', value: '$14.6B',
      as_printed: 'computed by us', label: 'computed by us', filed: '2026-02-24', sec_url: url(A1)});
  });

  test('margin and growth rows show percentages and retain the recorded period', () => {
    const record = computedRecord(margin());
    assert.equal(render.figureRows(record).find((row) => row.measure === 'ebitda_margin')?.value, '54.3%', 'computed margin row');
    assert.equal(calcFigure(computedRecord(operatingMargin())).Value.text, '46.1%');
    const grown = render.figureRows(computedRecord(growth())).find((row) => row.measure === 'revenue_growth');
    assert.deepEqual([grown.company, grown.period, grown.value, grown.as_printed, grown.filed, grown.sec_url],
      ['NVDA', '2025-01-27 to 2026-01-25', '65.5%', 'computed by us', baseFact.filed, baseFact.sec_url]);
  });

  test('the table row, cell by cell, with the source filing\'s link and the lineage link', () => {
    const row = calcFigure(computedRecord());
    assert.equal(row.Company.text, 'MCD');
    assert.equal(row.Measure.text, 'ebitda');
    assert.equal(row.Period.text, '2025-01-01 to 2025-12-31');
    assert.equal(row.Value.text, '$14.6B');
    assert.equal(row['Value source'].text, 'computed by us');
    assert.deepEqual(Object.keys(row), ['Company', 'Measure', 'Period', 'Value', 'Value source', 'Source', 'Lineage']);
    assert.equal(row.Source.text, 'SEC filing');
    assert.deepEqual(hrefs(row.Source.html), [url(A1)]);
    assert.equal(row.Lineage.text, '[2]');
    assert.deepEqual(hrefs(row.Lineage.html), ['#L2']);
  });

  test('the value shown is the record\'s, never recomputed', () => {
    const record = computedRecord(calc({display: '9,999', value: '1000'}));
    assert.equal(render.figureRows(record).find((row) => row.measure === 'ebitda')?.value, '$1,000', 'computed EBITDA row');
    const html = render.renderFigures(record);
    assert.equal(calcFigure(record).Value.text, '$1,000');
    assert.doesNotMatch(words(html), /9,999|14,592/);
    assert.equal(calcFigure(computedRecord(freeCashFlow())).Value.text, '-$3.1B');
  });

  test('a source address that is not on sec.gov is not linked', () => {
    for (const address of ['javascript:alert(1)', 'https://example.com/x.htm', null]) {
      const row = calcFigure(computedRecord(calc({sec_url: address})));
      assert.equal(row.Source.text, '');
      assert.deepEqual(hrefs(row.Source.html), []);
    }
  });

  test('the fixed line stands once, under the table, when a row is computed', () => {
    const html = render.renderFigures(computedRecord());
    assert.equal(count(words(html), NOTE), 1);
    assert.ok(html.indexOf('</table>') >= 0);
    assert.ok(words(html.slice(html.lastIndexOf('</table>'))).includes(NOTE), 'after the table');
    assert.equal(words(html.slice(0, html.indexOf('</table>'))).includes('our arithmetic'), false, 'not in the table');
    // Three computed figures: still once.
    const three = computedRecord(calc(), (changed) => {
      changed.sections[0].blocks.push({type: 'claim', parts: [{ref: 'C-1111111111111111', rendered: margin()},
                                                              {ref: 'C-2222222222222222', rendered: growth()}]});
      changed.ledger.push(entry(4, ['C-1111111111111111', 'C-2222222222222222']));
    });
    assert.equal(count(words(render.renderFigures(three)), NOTE), 1);
    assert.equal(count(words(render.renderBody(three)), NOTE), 1);
    assert.equal(count(words(render.renderDocument(three, defaultTheme)), NOTE), 1);
  });

  test('DELIBERATE PIN once RN7 to RN12 are built: no fixed line with no computed figure', () => {
    const factsOnly = computedRecord(calc(), (record) => { record.sections[0].blocks[0].parts.splice(2, 3); });
    for (const record of [fixture, factsOnly]) {
      for (const name of ['renderFigures', 'renderBody', 'renderLineage']) {
        assert.equal(words(render[name](record)).includes('our arithmetic'), false, name);
      }
      assert.equal(words(render.renderDocument(record, defaultTheme)).includes('our arithmetic'), false);
      assert.equal(render.figureRows(record).some((row) => row.as_printed === 'computed by us'), false);
    }
    // A computed figure seen only in a quotation's words is not a computed row.
    const said = computedRecord(calc(), (record) => {
      record.sections[0].blocks[0].parts.splice(2, 3);
      record.sections[1].blocks[0].parts[1].rendered.quote = 'computed by us';
    });
    assert.equal(words(render.renderFigures(said)).includes('our arithmetic'), false);
  });

  test('figures and computed figures are sorted together by company, measure and period', () => {
    const record = computedRecord(calc(), (changed) => {
      changed.sections[0].blocks.push({type: 'claim', parts: [{ref: 'C-2222222222222222', rendered: growth()},
                                                              {ref: 'C-1111111111111111', rendered: margin()}]});
      changed.ledger.push(entry(4, ['C-1111111111111111', 'C-2222222222222222']));
    });
    assert.deepEqual(render.figureRows(record).map((row) => [row.n, row.company, row.measure, row.as_printed]), [
      [2, 'MCD', 'ebitda', 'computed by us'],
      [4, 'MCD', 'ebitda_margin', 'computed by us'],
      [1, 'MCD', 'operating_income', 'as printed in the filing'],
      [3, 'NVDA', 'revenue_growth', 'computed by us'],
    ]);
    assert.deepEqual(byHead(tables(render.renderFigures(record))[0]).map((row) => row.Lineage.text),
      ['[2]', '[4]', '[1]', '[3]']);
  });

  test('two years of MCD EBITDA retain their values, filing links and citation numbers in period order', () => {
    const record = twoYearsOfEbitda();
    const rows = render.figureRows(record).filter((row) => row.measure === 'ebitda');
    const expected = [
      [3, 'MCD', '2024-01-01 to 2024-12-31', '$13.0B', url(A2)],
      [2, 'MCD', '2025-01-01 to 2025-12-31', '$14.6B', url(A1)],
    ];
    assert.deepEqual(rows.map((r) => [r.n, r.company, r.period, r.value, r.sec_url]), expected);
    const shown = byHead(tables(render.renderFigures(record))[0]).filter((r) => r.Measure.text === 'ebitda');
    assert.deepEqual(shown.map((r) => [hrefs(r.Lineage.html), r.Company.text, r.Period.text, r.Value.text, hrefs(r.Source.html)]),
      expected.map(([n, company, period, value, link]) => [[`#L${n}`], company, period, value, [link]]));
  });

  test('every string of a computed row is escaped', () => {
    const record = computedRecord(calc({company: HOSTILE, metric: HOSTILE, display: HOSTILE, unit: HOSTILE,
                                        period_start: HOSTILE, period_end: HOSTILE, filed: HOSTILE}));
    const html = render.renderFigures(record);
    assertNoMarkupFromTheRecord(html, 'renderFigures');
    const row = byHead(tables(html)[0]).find((candidate) => candidate.Company.text !== 'MCD');
    const shown = HOSTILE.replace(/\s+/g, ' ');
    assert.equal(row.Company.text, shown);
    assert.equal(row.Measure.text, shown);
    assert.equal(row.Value.text, `14,592,000,000 ${shown}`);
    assert.equal(row.Period.text, `${shown} to ${shown}`);
    assert.ok(html.includes('filed ' + render.escape(HOSTILE)));
    assert.equal(row['Value source'].text, 'computed by us');
  });
});

describe('RN17: a computed figure in the lineage rows, download and page', () => {
  test('the row: kind "computed figure", the handle cited, the cells from `rendered`, tag and location empty', () => {
    const row = calcRow(computedRecord());
    const want = {n: '2', section: 'summary', claim: 'Operating income was [1] and EBITDA, computed by us, was [2].',
                  handle: CALC_HANDLE, kind: 'computed figure', company: 'MCD', metric: 'ebitda', value: '14592000000',
                  unit: 'USD', display: '14,592,000,000', period_start: '2025-01-01', period_end: '2025-12-31',
                  accession: A1, filed: '2026-02-24', sec_url: url(A1), link: '', tag: '', scale: '', display_source: '',
                  block: '', row: '', position: '', start: '', end: '', quote: '', form: '10-K (from the scope)',
                  store_sha256: fixture.store_sha256, question_id: 'q-calc'};
    for (const [name, value] of Object.entries(want)) assert.equal(String(row[name]), value, name);
  });

  test('the serving call is found as for a fact; with none, "no matching call"', () => {
    const record = computedRecord(calc(), (r) => {
      const [factCall, calcCall, quoteCall] = r.ledger;
      r.ledger = [entry(5, [CALC_HANDLE]), factCall, calcCall, quoteCall, entry(6, [CALC_HANDLE])];
    });
    const expected = ['2', 'get_facts', '{"marker":"args-2"}', 'call-2', '2026-11-30T19:02:30Z', '2'.repeat(64)];
    for (const row of [calcRow(record), csvObjects(render.lineageCsv(record))[1]]) {
      assert.deepEqual([String(row.call_sequence), row.call_tool, row.call_arguments, row.call_id, row.call_recorded,
                        row.payload_sha256], expected);
    }
    const page = byHead(tables(render.renderLineage(record))[0])[1];
    inOrder(page['Tool call'].text, ['2', 'get_facts', expected[2]]);
    assert.equal(page['Payload digest'].text, '2'.repeat(12));
    for (const call of record.ledger) {
      if (call.handles.includes(CALC_HANDLE)) call.matched = false;
    }
    const unmatched = calcRow(record);
    for (const name of ['call_sequence', 'call_tool', 'call_arguments', 'call_id', 'call_recorded', 'payload_sha256']) {
      assert.equal(unmatched[name], 'no matching call', name);
    }
  });

  test('`inputs` lists each input as role, metric, handle and value, joined by "; ", in the record\'s order', () => {
    // The middle of an entry (the handle) is not tested: the record's input holds none (G8 (e)). An entry may
    // end with the input's label in double quotes once RN26 is built.
    const entryOf = (role, metric, value) => new RegExp(`^${role} ${metric} (?:[^;]*? )?${value}(?: "[^"]*")?$`);
    const cases = [
      [calc(), [['plus', 'operating_income', '12393000000'], ['plus', 'depreciation_amortization', '2199000000']]],
      [margin(), [['plus', 'operating_income', '12393000000'], ['plus', 'depreciation_amortization', '2199000000'],
                  ['over', 'revenue', '26873000000']]],
      [operatingMargin(), [['plus', 'operating_income', '12393000000'], ['over', 'revenue', '26873000000']]],
      [freeCashFlow(), [['plus', 'operating_cash_flow', '9447000000'], ['minus', 'capex', '12547000000']]],
      [growth(), [['current', 'revenue', '215938000000'], ['prior', 'revenue', '130497000000']]],
    ];
    for (const [rendered, wanted] of cases) {
      const entries = calcRow(computedRecord(rendered)).inputs.split('; ');
      assert.equal(entries.length, wanted.length, rendered.metric);
      entries.forEach((text, at) => assert.match(text, entryOf(...wanted[at]), `${rendered.metric} ${at}`));
    }
  });

  test('an input with null `rendered` keeps its entry, by role and metric', () => {
    const rendered = margin({inputs: [{role: 'plus', metric: 'operating_income', rendered: null},
                                      ...margin().inputs.slice(1)]});
    const record = computedRecord(rendered);
    for (const row of [calcRow(record), csvObjects(render.lineageCsv(record))[1]]) {
      const entries = row.inputs.split('; ');
      assert.equal(entries.length, 3);
      assert.match(entries[0], /^plus operating_income\s/);
      // The value slot names the gap. G8(e) leaves the text between metric and value free.
      assert.match(entries[0].trimEnd(), /\b(?:not recorded|missing|unavailable|not available)$/i);
      assert.match(entries[2], /^over revenue .*26873000000/);
    }
  });

  test('the value is the record\'s, never recomputed', () => {
    const row = calcRow(computedRecord(calc({display: '1,000', value: '1000'})));
    assert.equal(String(row.value), '1000');
    assert.equal(String(row.display), '1,000');
  });

  test('facts, a computed figure and a quotation, in citation order; only the computed figure has inputs', () => {
    const rows = render.lineageRows(computedRecord());
    assert.deepEqual(rows.map((row) => [String(row.n), row.kind, row.handle]), [
      ['1', 'tagged fact', 'F-one'], ['2', 'computed figure', CALC_HANDLE],
      ['3', 'text', 'S-0001045810-26-000021/12@36899-37199']]);
    assert.equal(rows[0].inputs, '');
    assert.equal(rows[2].inputs, '');
    assert.notEqual(rows[1].inputs, '');
    assert.equal(rows[0].tag, 'not recorded', 'a fact keeps its tag cell');
    assert.equal(String(rows[0].block), '69');
  });

  test('each calculation keeps its own operands even when another filing supplies a cited fact for the same metric', () => {
    const record = otherFilingRecord();
    for (const rows of [render.lineageRows(record), csvObjects(render.lineageCsv(record))]) {
      assert.equal(rows.length, 3, 'one lineage row per citation');
      assert.deepEqual([rows[0].value, rows[0].sec_url], ['12500000000', url(A2)]);
      assert.equal(rows[1].sec_url, url(A1));
      const [input] = rows[1].inputs.split('; ');
      assert.match(input, /^plus operating_income .*12393000000(?: "[^"]*")?$/);
      assert.doesNotMatch(input, /12500000000/);
    }
  });

  test('two years of MCD EBITDA retain both cited handles, periods, values and filings in citation order', () => {
    const record = twoYearsOfEbitda();
    const expected = [
      ['2', CALC_HANDLE, '2025-12-31', '14592000000', url(A1)],
      ['3', PRIOR_HANDLE, '2024-12-31', '13000000000', url(A2)],
    ];
    for (const rows of [render.lineageRows(record), csvObjects(render.lineageCsv(record))]) {
      const ebitda = rows.filter((row) => row.kind === 'computed figure' && row.company === 'MCD' && row.metric === 'ebitda');
      assert.deepEqual(ebitda.map((r) => [String(r.n), r.handle, r.period_end, r.value, r.sec_url]), expected);
    }
    const page = byHead(lineageTable(record)).slice(1, 3);
    assert.deepEqual(page.map(r => [r['#'].text, r.Claim.text, r['Value or Quotation'].text, hrefs(r.Filing.html)]), [
      ['2', 'Operating income was [1] and EBITDA, computed by us, was [2].', '$14.6B', [url(A1)]],
      ['3', 'Prior year EBITDA was [3]', '$13.0B', [url(A2)]],
    ]);
  });

  test('raw ratios retain four decimal places and their recorded percentage display in both rows and CSV', () => {
    for (const [rendered, raw, display] of [[margin(), '0.5430', '54.3%'], [growth(), '0.6547', '65.5%'],
                                           [operatingMargin(), '0.4612', '46.1%']]) {
      const record = computedRecord(rendered);
      for (const row of [calcRow(record), csvObjects(render.lineageCsv(record))[1]]) {
        assert.deepEqual([row.metric, row.value, row.unit, row.display], [rendered.metric, raw, 'ratio', display]);
      }
    }
  });

  test('the CSV row of a computed figure holds what lineageRows holds, the inputs cell included', () => {
    const record = computedRecord(margin());
    const rows = render.lineageRows(record);
    const csv = csvObjects(render.lineageCsv(record));
    assert.equal(csv.length, 3);
    assert.equal(csv[1].kind, 'computed figure');
    for (const [name, value] of Object.entries(csv[1])) assert.equal(value, String(rows[1][name]), name);
    assert.equal(csv[1].inputs, rows[1].inputs);
    assert.equal(csv[1].inputs.split('; ').length, 3);
    for (const name of ['tag', 'block', 'row', 'position']) assert.equal(csv[1][name], '', name);
  });

  test('the every-cell guard holds for a computed figure: its inputs cell and its own cells', () => {
    const record = computedRecord(calc({metric: '=HYPERLINK("http://example.com")', display: '-12.3%', value: '-0.1230',
      inputs: [{role: '+cmd', metric: 'operating_income', rendered: operatingIncome()}]}));
    const [, row] = csvObjects(render.lineageCsv(record));
    assert.ok(row, 'expected a computed figure in the CSV');
    assert.ok(row.inputs.startsWith("'+cmd operating_income "), row.inputs);
    assert.equal(row.metric, '\'=HYPERLINK("http://example.com")');
    assert.equal(row.display, "'-12.3%", 'a minus before more than a number is guarded');
    assert.equal(row.value, '-0.1230', 'a negative number is left alone');
    const plain = computedRecord(calc({inputs: [{role: '@x', metric: 'm', rendered: null}]}));
    assert.ok(csvObjects(render.lineageCsv(plain))[1].inputs.startsWith("'@x m"));
    assert.equal(calcRow(record).inputs.startsWith('+cmd'), true, 'the row itself is not guarded');
  });

  test('computed lineage has six cells and keeps its filing even when every operand is missing', () => {
    for (const inputs of [margin().inputs, margin().inputs.map(input => ({...input, rendered: null}))]) {
      const rows = lineageTable(computedRecord(margin({inputs})));
      assert.equal(rows.length, 4);
      assert.deepEqual(rows[0].cells, ['#', 'Claim', 'Company', 'Filing', 'Position', 'Value or Quotation']);
      assert.deepEqual(rows[2].cells,
        ['2', 'Operating income was [1] and EBITDA, computed by us, was [2].', 'MCD', 'SEC filing', '', '54.3%']);
      assert.deepEqual(hrefs(rows[2].raw[3]), [url(A1)]);
      assert.equal(rows[1].cells[4], 'Block 69 · row 12 · col 2');
    }
  });

  test('every string of a computed figure is escaped in the page and written as it is in the CSV', () => {
    const handle = `C-${HOSTILE}`;
    const address = `${SEC}filing.htm?x=${HOSTILE}`;
    const record = computedRecord(calc({metric: HOSTILE, company: HOSTILE, display: HOSTILE, unit: HOSTILE,
      value: HOSTILE, period_start: HOSTILE, period_end: HOSTILE, accession: HOSTILE, filed: HOSTILE, sec_url: address,
      inputs: [{role: HOSTILE, metric: HOSTILE, rendered: operatingIncome({value: HOSTILE})}]}), (changed) => {
      changed.sections[0].blocks[0].parts[3].ref = handle;
      changed.ledger[1].handles = [handle];
    });
    const html = documentFor(record);
    assertNoMarkupFromTheRecord(html, 'renderDocument');
    const [rows] = tables(section(html, 'Data lineage'));
    assert.equal(rows.length, 4);
    const [, , computed] = rows;
    assert.equal(computed.cells.length, 6);
    assert.equal(computed.cells[2], HOSTILE);
    assert.equal(computed.cells[3], 'SEC filing');
    assert.deepEqual(hrefs(computed.raw[3]).map(unescape), [address]);
    assert.equal(computed.cells[4], '');
    assert.ok(computed.cells[5].includes(HOSTILE));
    const [, row] = csvObjects(render.lineageCsv(record));
    for (const name of ['handle', 'company', 'metric', 'value', 'display', 'unit', 'period_start', 'period_end',
                        'accession', 'filed', 'sec_url']) assert.equal(row[name], name === 'handle' ? handle : name === 'sec_url' ? address : HOSTILE, name);
    assert.ok(row.inputs.startsWith(`${HOSTILE} ${HOSTILE} `));
    assertNoMarkupFromTheRecord(render.renderBody(record), 'renderBody');
    assertNoMarkupFromTheRecord(render.renderLineage(record), 'renderLineage');
  });
});

describe('RN15 to RN17: a failed record, the old records, the bare realm', () => {
  test('DELIBERATE PIN once RN7 to RN12 are built: a failed record shows no computed figure, no row and no fixed line', () => {
    const record = failedWithCalc();
    assert.equal(render.renderBody(record).includes('computed by us'), false);
    assert.equal(words(render.renderBody(record)).includes('our arithmetic'), false);
    assert.deepEqual(render.figureRows(record), []);
    assert.deepEqual(render.lineageRows(record), []);
    assert.equal(render.renderFigures(record), '');
    assert.equal(parseCsv(render.lineageCsv(record)).length, 1, 'the header alone');
    assert.ok(render.renderBody(record).includes('This question failed: provider_error.'));
  });

  test('records without calculations show their cited fact and quotation with absent or null labels', () => {
    const unlabelled = copy();
    delete unlabelled.sections[0].blocks[0].parts[1].rendered.label;
    const html = documentFor(unlabelled);
    const summary = section(html, 'Summary');
    assert.equal(words(summary), 'Revenue for the fiscal year was $215.9B [1] . The company describes its exposure: [2]');
    assert.deepEqual(hrefs(summary), [baseFact.sec_url, '#L1', '#L2']);
    assert.doesNotMatch(summary, /printed as/);
    const details = tables(html)[0];
    assert.deepEqual(details.slice(0, 2).map(row => row.cells), [['Companies', 'NVDA'], ['Filings', '10-K']]);
    const lookup = section(html, 'What was looked up');
    assert.deepEqual([...lookup.matchAll(/<li>(.*?)<\/li>/g)].map(([, line]) => words(line)), [
      'Looked up figures — revenue, year — NVDA — 1 figure',
      'Searched filing text — “export control restrictions” — NVDA — 1 passage',
    ]);

    const nulled = computedRecord(calc(), record => { record.sections[0].blocks[0].parts.splice(2, 3); });
    const page = documentFor(nulled);
    assert.equal(words(section(page, 'Summary')), 'Operating income was $12.4B [1]');
    const claim = section(page, 'NVDA');
    inOrder(claim, ['The company says:', 'href="#L2"', '<blockquote', baseText.quote, 'Show full passage',
                    baseText.context, '10-K', baseText.filed, 'Open in SEC filing']);
  });

  test('older records without calculations retain their source links and raw lineage download', () => {
    const record = copy();
    delete record.sections[0].blocks[1].parts[1].rendered.company;
    const html = documentFor(record);
    const [sources] = tables(section(html, 'Filings cited'));
    const [filing] = byHead(sources);
    assert.equal(sources.length, 2);
    assert.equal(filing.Accession.text, baseFact.accession);
    assert.deepEqual(hrefs(filing.Source.html), [baseFact.sec_url]);
    assert.deepEqual(hrefs(filing.Lineage.html), ['#L1', '#L2']);
    const csv = hrefs(html).find(href => href.startsWith('data:text/csv;charset=utf-8,'));
    assert.ok(csv, 'lineage CSV download');
    const rows = csvObjects(decodeURIComponent(csv.slice(csv.indexOf(',') + 1)));
    assert.deepEqual(rows.map(r => [r.n, r.kind, r.company, r.inputs]), [
      ['1', 'tagged fact', 'NVDA', ''], ['2', 'text', 'NVDA', ''],
    ]);
    assert.equal(rows[0].value, '215938000000');
    assert.equal(rows[1].quote, baseText.quote);
    for (const row of rows) {
      for (const key of ['document_sha256', 'fetched_at', 'extraction_sha256', 'setup_fingerprint']) {
        assert.equal(row[key], 'not recorded', key);
      }
    }
  });

  test('a record that cites a computed figure is not refused: every function answers it', () => {
    const record = computedRecord();
    assert.deepEqual(render.citations(record).map((citation) => [citation.n, citation.ref, citation.rendered.kind]),
      [[1, 'F-one', 'fact'], [2, CALC_HANDLE, 'calc'], [3, 'S-0001045810-26-000021/12@36899-37199', 'text']]);
    for (const name of ['renderFigures', 'renderLineage', 'renderBody', 'renderSources']) {
      assert.equal(render[name](record).startsWith('<p class="error">'), false, name);
    }
    assert.equal(render.renderDocument(record, defaultTheme).includes('Malformed'), false);
    // Another kind is still refused as today.
    const other = computedRecord(calc({kind: 'other'}));
    assert.deepEqual(render.citations(other), []);
  });

  test('the record is not changed and the answer is the same twice', () => {
    const record = computedRecord(margin());
    const before = structuredClone(record);
    const names = ['renderReport', 'renderBody', 'figureRows', 'renderFigures', 'lineageRows', 'lineageCsv', 'renderLineage'];
    const first = names.map((name) => JSON.stringify(render[name](record)));
    assert.deepEqual(names.map((name) => JSON.stringify(render[name](record))), first);
    assert.equal(render.renderCalc(record.sections[0].blocks[0].parts[3].rendered),
                 render.renderCalc(structuredClone(before.sections[0].blocks[0].parts[3].rendered)));
    assert.deepEqual(record, before);
  });

  test('computed figures and tables render in an isolated JavaScript realm', () => {
    const source = readFileSync(new URL('../../../web/report/render.mjs', import.meta.url), 'utf8');
    assert.doesNotMatch(source, /^\s*import\s[^;]*\bfrom\b|^\s*import\s*['"]|\bimport\s*\(|\brequire\s*\(/m);
    const script = source.replace(/^export\s+(?=(?:async\s+)?function|const|let|class)/gm, '')
      .replace(/^export\s*\{[^}]*\};?\s*$/gm, '');
    const context = vm.createContext({});
    const nulls = calc({inputs: [{role: 'plus', metric: 'operating_income', rendered: null}]});
    const calcs = [calc(), margin(), freeCashFlow(), growth(), nulls];
    const records = [...calcs.map((rendered) => computedRecord(rendered)), failedWithCalc()];
    const bare = vm.runInContext(
      `${script}\n;JSON.stringify([(${JSON.stringify(calcs)}).map((rendered) => renderCalc(rendered)),
        (${JSON.stringify(records)}).map((record) => [renderReport(record), figureRows(record), renderFigures(record),
        lineageRows(record), lineageCsv(record), renderLineage(record), renderBody(record)])]);`, context);
    const here = JSON.stringify([calcs.map((rendered) => render.renderCalc(rendered)),
      records.map((record) => [render.renderReport(record), render.figureRows(record), render.renderFigures(record),
        render.lineageRows(record), render.lineageCsv(record), render.renderLineage(record), render.renderBody(record)])]);
    assert.equal(bare, here);
  });
});
