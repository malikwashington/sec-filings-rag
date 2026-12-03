// Printed figure labels in the report and lineage CSV, and reasons for unavailable figures.
import {describe, test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as render from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const defaultTheme = JSON.parse(readFileSync(new URL('../../../web/report/theme.json', import.meta.url), 'utf8'));
const copy = () => structuredClone(fixture);

const SEC = 'https://www.sec.gov/';
const HOSTILE = '"><script>alert(1)</script><img src=x onerror=alert(2)> & \'Total\' <b>revenues</b>';
const HONEYWELL = 'label mismatch: "Total Segment profit"';
const HONEYWELL_EBITDA = 'inputs missing: operating_income (label mismatch: "Total Segment profit")';
const DEERE = 'not in statement: "Total operating profit*"';
const CSV_NAMES = ['n', 'section', 'claim', 'handle', 'kind', 'company', 'form', 'filed', 'accession', 'sec_url', 'link',
                   'metric', 'tag', 'label', 'period_start', 'period_end', 'unit', 'value', 'display', 'scale',
                   'display_source', 'block', 'row', 'position', 'start', 'end', 'quote', 'call_sequence', 'call_tool',
                   'call_arguments', 'call_id', 'call_recorded', 'payload_sha256', 'store_sha256', 'inputs', 'question_id',
                   'document_sha256', 'fetched_at', 'extraction_sha256', 'setup_fingerprint'];
const LINEAGE_HEADS = ['#', 'Claim', 'Company', 'Filing', 'Position', 'Value or Quotation'];
const FIGURE_HEADS = ['Company', 'Measure', 'Period', 'Value', 'Value source', 'Source', 'Lineage'];
const UNAVAILABLE_HEADS = ['Company', 'Metric', 'Period', 'Why', 'Call'];

// ---- helpers: reading the HTML the renderer returns (as in render_s3.test.mjs) ----

const unescape = (value) => value.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
  .replace(/&#39;|&#x27;|&apos;/gi, "'").replace(/&middot;|&#183;|&#xB7;/gi, '·').replace(/&nbsp;|&#160;/g, ' ')
  .replace(/&amp;/g, '&');
const words = (html) => unescape(html.replace(/<style\b[\s\S]*?<\/style>/gi, ' ').replace(/<[^>]*>/g, ' '))
  .replace(/\s+/g, ' ').trim();
const withoutStyle = (html) => html.replace(/<style\b[\s\S]*?<\/style>/gi, '');
function attributes(html, names) {
  const values = [];
  for (const [tag] of html.matchAll(/<[a-z][^>]*>/gi)) {
    for (const [, name, double, single, bare] of tag.matchAll(/\s+([^\s=/>]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g)) {
      if (names.includes(name.toLowerCase())) values.push(unescape(double ?? single ?? bare));
    }
  }
  return values;
}
const hrefs = html => attributes(html, ['href', 'src', 'action']);
const tables = (html) => [...html.matchAll(/<table\b[^>]*>([\s\S]*?)<\/table>/gi)].map((table) => (
  [...table[1].matchAll(/<tr\b([^>]*)>([\s\S]*?)<\/tr>/gi)].map((row) => ({
    attributes: row[1],
    html: row[2],
    text: words(row[2]),
    cells: [...row[2].matchAll(/<(t[dh])\b[^>]*>([\s\S]*?)<\/\1>/gi)].map((cell) => words(cell[2])),
  }))));
// The section of the page that stands under a heading, and its table.
const sectionOf = (html, heading) => {
  const found = [...html.matchAll(/<section\b[^>]*>([\s\S]*?)<\/section>/gi)]
    .filter((section) => words(section[1]).startsWith(heading));
  assert.equal(found.length, 1, `exactly one section headed ${heading}`);
  return found[0][0];
};
const reportSection = (record, heading) => sectionOf(render.renderDocument(record, defaultTheme), heading);
const dataCell = (row, index) => [...row.html.matchAll(/<td\b[^>]*>[\s\S]*?<\/td>/gi)][index][0];
const titleOf = (html) => {
  const titles = attributes(html, ['title']);
  assert.equal(titles.length, 1, 'expected one tooltip');
  return titles[0];
};
const count = (text, piece) => text.split(piece).length - 1;
const inOrder = (html, pieces) => {
  const positions = pieces.map((piece) => html.indexOf(piece));
  assert.ok(positions.every((position) => position >= 0), `${JSON.stringify(pieces)} -> ${positions}`);
  assert.deepEqual([...positions].sort((a, b) => a - b), positions, JSON.stringify(pieces));
};
function assertNoMarkupFromTheRecord(html, label) {
  assert.equal(/<script/i.test(html), false, `${label}: script`);
  assert.equal(/<img/i.test(html), false, `${label}: img`);
  assert.equal(/<b>/i.test(html), false, `${label}: b`);
  for (const [tag] of withoutStyle(html).matchAll(/<[^>]*>/g)) {
    assert.equal(/\bon\w+\s*=/i.test(tag.replace(/"[^"]*"|'[^']*'/g, '""')), false, `${label}: ${tag.slice(0, 80)}`);
  }
  for (const href of hrefs(withoutStyle(html))) {
    assert.ok(href.startsWith(SEC) || /^#L\d+$/.test(href) || href.startsWith('data:text/csv'), `${label}: ${href}`);
  }
}
// RFC 4180, every field quoted.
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
  assert.deepEqual(header, CSV_NAMES);
  return rows.map((row) => Object.fromEntries(CSV_NAMES.map((name, index) => [name, row[index]])));
};
const asStrings = (row) => Object.fromEntries(Object.entries(row).map(([key, value]) => [key, String(value)]));

// ---- helpers: records made from the shared fixture, never by editing it ----

const baseFact = fixture.sections[0].blocks[0].parts[1].rendered;
const A1 = '0000000001-99-000001';
const url = (accession) => `${SEC}Archives/edgar/data/1/${accession}.htm`;
const fact = (over) => ({...structuredClone(baseFact), ...over});
const entry = (sequence, handles, over = {}) => ({
  call_id: `call-${sequence}`, sequence, tool: 'get_facts', arguments: {marker: `args-${sequence}`},
  disposition: 'served', payload_sha256: String(sequence).repeat(64).slice(0, 64), handles, matched: true,
  admitted: `2026-11-30T19:0${sequence}:00Z`, recorded: `2026-11-30T19:0${sequence}:30Z`, ...over,
});
const mcd = (over) => fact({company: 'MCD', metric: 'operating_income', period_start: '2025-01-01',
                            period_end: '2025-12-31', display: '12,393', scale: 'millions', unit: 'USD',
                            value: '12393000000', display_source: 'cell', accession: A1, filed: '2026-02-24',
                            sec_url: url(A1), location: {block: 69, row: 12, position: 2}, label: 'Operating income',
                            ...over});
// One figure, cited once, with the label given: a string, null, or `undefined` for an older record with no key.
function labelled(label, change = () => {}) {
  const record = copy();
  const rendered = mcd({label});
  if (label === undefined) delete rendered.label;
  Object.assign(record, {
    question: 'LABEL QUESTION', question_id: 'q-label', outcome: 'answered', rejected: [], not_found: [],
    scope: {tickers: ['MCD'], forms: ['10-K']},
    sections: [{kind: 'summary', blocks: [
      {type: 'claim', parts: [{text: 'The figure was '}, {ref: 'F-one', rendered}, {text: '.'}]},
    ]}],
    ledger: [entry(1, ['F-one'])],
    unavailable: [],
  });
  change(record);
  return record;
}
// Two figures of one company and year, each with its own value, cell and label.
const twoFigures = () => labelled('Operating income', (changed) => {
  changed.sections[0].blocks.push({type: 'claim', parts: [{text: 'D&A was '}, {ref: 'F-two', rendered: depreciation()}]});
  changed.ledger = [entry(1, ['F-one', 'F-two'])];
});
const depreciation = () => mcd({metric: 'depreciation_amortization', display: '2,199', value: '2199000000',
                                location: {block: 70, row: 3, position: 2}, label: 'Depreciation and amortization'});
// A computed figure in the shape of RD7 (design-v1-s4.md, plan-s4.md): each input's `rendered` is a fact `rendered`.
const calcRendered = (inputs) => ({
  kind: 'calc', value: '14592000000', unit: 'USD', display: '14,592,000,000', company: 'MCD', metric: 'ebitda',
  rule: 'sum', places: null, period_start: '2025-01-01', period_end: '2025-12-31', accession: A1,
  filed: '2026-02-24', sec_url: url(A1), inputs,
});
const calcInputs = () => [
  {role: 'plus', metric: 'operating_income', rendered: mcd({})},
  {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation()},
];
const computed = (inputs = calcInputs()) =>
  labelled('Operating income', (record) => {
    record.sections[0].blocks.push({type: 'claim', parts: [
      {text: 'EBITDA, computed by us, was '}, {ref: 'C-0123456789abcdef', rendered: calcRendered(inputs)}]});
    record.ledger = [entry(1, ['F-one', 'C-0123456789abcdef'])];
  });
const status = (over = {}) => ({ticker: 'HON', metric: 'operating_income', span: 'year', period_end: '2025-12-31',
                                status: HONEYWELL, sequence: 2, ...over});
const withUnavailable = (items, change = () => {}) => labelled('Operating income', (record) => {
  record.unavailable = items;
  change(record);
});
const withoutKey = (record) => { const changed = structuredClone(record); delete changed.unavailable; return changed; };
const LABELS = ['Operating income', 'Total revenues (1)', 'Depreciation and Amortization*: Total', '(no row label)',
                'Earnings/(loss) from operations', 'Total stockholders’ equity'];

// ---------------------------------------------------------------------------------------------

describe('RN25: the figures table shows the printed label', () => {
  test('a figure row has the nine keys, and `label` is the rendered fact\'s label', () => {
    const rows = render.figureRows(fixture);
    assert.equal(rows.length, 1);
    assert.deepEqual(Object.keys(rows[0]).sort(),
      ['as_printed', 'company', 'filed', 'label', 'measure', 'n', 'period', 'sec_url', 'value']);
    assert.equal(rows[0].label, 'Revenue');
    for (const label of LABELS) {
      assert.equal(render.figureRows(labelled(label))[0].label, label, label);
    }
  });

  test('a null label is the empty string, and a figure of an older record with no `label` key reads "not recorded"', () => {
    assert.equal(render.figureRows(labelled(null))[0].label, '');
    assert.equal(render.figureRows(labelled(undefined))[0].label, 'not recorded');
    assert.equal(render.figureRows(labelled(''))[0].label, '');
  });

  test('only the label column follows the label: the other eight keys are the same whatever it is', () => {
    const {label: first, ...base} = render.figureRows(labelled('Operating income'))[0];
    assert.equal(first, 'Operating income');
    for (const label of [null, undefined, HOSTILE, 'Other']) {
      const {label: ignored, ...rest} = render.figureRows(labelled(label))[0];
      assert.deepEqual(rest, base);
    }
  });

  test('Figures cited shows a formatted value, its source and its lineage link', () => {
    const [rows] = tables(reportSection(labelled('Operating income'), 'Figures cited'));
    assert.deepEqual(rows.map(row => row.cells), [
      FIGURE_HEADS,
      ['MCD', 'operating_income', '2025-01-01 to 2025-12-31', '$12.4B', 'as printed in the filing', 'SEC filing', '[1]'],
    ]);
    assert.deepEqual(hrefs(rows[1].html), [url(A1), '#L1']);
  });

  test('the Value tooltip quotes a printed label when the record provides one', () => {
    const tooltip = label => titleOf(dataCell(tables(render.renderFigures(labelled(label)))[0][1], 3));
    for (const label of LABELS) assert.ok(tooltip(label).includes(`printed as "${label}"`));
    for (const label of [null, undefined, '']) assert.doesNotMatch(tooltip(label), /printed as|not recorded/);
  });

  test('a hostile printed label stays inside the Value tooltip', () => {
    const html = render.renderFigures(labelled(HOSTILE));
    assertNoMarkupFromTheRecord(html, 'Figures cited');
    const [, row] = tables(html)[0];
    assert.equal(row.cells.length, FIGURE_HEADS.length);
    assert.equal(row.cells[3], '$12.4B');
    assert.ok(titleOf(dataCell(row, 3)).includes(`printed as "${HOSTILE}"`));
  });

  test('sorted figures keep their own printed labels and citation numbers', () => {
    const record = twoFigures();
    const rows = render.figureRows(record);
    assert.deepEqual(rows.map(row => [row.n, row.measure, row.value, row.label]), [
      [2, 'depreciation_amortization', '$2.2B', 'Depreciation and amortization'],
      [1, 'operating_income', '$12.4B', 'Operating income'],
    ]);
    const body = tables(reportSection(record, 'Figures cited'))[0].slice(1);
    assert.equal(body.length, rows.length);
    body.forEach((row, index) => {
      const {measure, value, label, n} = rows[index];
      assert.deepEqual([row.cells[1], row.cells[3], row.cells[6]], [measure, value, `[${n}]`]);
      assert.ok(titleOf(dataCell(row, 3)).includes(`printed as "${label}"`));
      assert.deepEqual(hrefs(dataCell(row, 6)), [`#L${n}`]);
    });
  });

  test('Value source distinguishes a computed figure from a filing value', () => {
    const record = computed();
    const row = render.figureRows(record).find(candidate => candidate.measure === 'ebitda');
    assert.equal(row.label, 'computed by us');
    const section = reportSection(record, 'Figures cited');
    assert.deepEqual(tables(section)[0].slice(1).map(({cells}) => [cells[1], cells[3], cells[4]]), [
      ['ebitda', '$14.6B', 'computed by us'],
      ['operating_income', '$12.4B', 'as printed in the filing'],
    ]);
    assert.match(words(section), /Computed figures are our arithmetic/);
  });
});

describe('RN26: the lineage rows, download and page carry the label', () => {
  test('the CSV names are those of D2 with `label` after `tag`: forty, in this order', () => {
    const csv = render.lineageCsv(labelled('Operating income'));
    assert.equal(csv.split('\r\n')[0], CSV_NAMES.map((name) => `"${name}"`).join(','));
    assert.equal(CSV_NAMES.indexOf('label'), CSV_NAMES.indexOf('tag') + 1);
    assert.equal(CSV_NAMES.length, 40);
    for (const row of render.lineageRows(labelled('Operating income'))) {
      assert.deepEqual(Object.keys(row).sort(), [...CSV_NAMES].sort());
    }
  });

  test('a figure\'s row carries its label; null is empty; an older record reads "not recorded"', () => {
    const label = (value) => String(render.lineageRows(labelled(value))[0].label);
    for (const value of LABELS) assert.equal(label(value), value, value);
    assert.equal(label(null), '');
    assert.equal(label(undefined), 'not recorded');
    assert.equal(String(render.lineageRows(fixture)[0].label), 'Revenue');
  });

  test('each of several figures keeps its own label in the rows, the download and the page', () => {
    const record = twoFigures();
    const rows = render.lineageRows(record);
    assert.deepEqual(rows.map((row) => [row.handle, row.metric, String(row.value), row.label]),
      [['F-one', 'operating_income', '12393000000', 'Operating income'],
       ['F-two', 'depreciation_amortization', '2199000000', 'Depreciation and amortization']]);
    assert.deepEqual(csvObjects(render.lineageCsv(record)).map((row) => [row.handle, row.value, row.label]),
      [['F-one', '12393000000', 'Operating income'], ['F-two', '2199000000', 'Depreciation and amortization']]);
    const displayed = tables(reportSection(record, 'Data lineage'))[0].slice(1);
    assert.deepEqual(displayed.map(row => [row.cells[0], row.cells[4], row.cells[5]]), [
      ['1', 'Block 69 · row 12 · col 2', '$12.4B'],
      ['2', 'Block 70 · row 3 · col 2', '$2.2B'],
    ]);
    displayed.forEach((row, index) => {
      assert.ok(titleOf(dataCell(row, 5)).includes(`printed as "${rows[index].label}"`));
    });
  });

  test('a quotation\'s row has an empty label', () => {
    const rows = render.lineageRows(fixture);
    assert.equal(rows[1].kind, 'text');
    assert.equal(rows[1].label, '');
  });

  test('only the label column follows the label', () => {
    const {label: first, ...base} = asStrings(render.lineageRows(labelled('Operating income'))[0]);
    assert.equal(first, 'Operating income');
    for (const value of [null, undefined, HOSTILE]) {
      const {label: ignored, ...rest} = asStrings(render.lineageRows(labelled(value))[0]);
      assert.deepEqual(rest, base);
    }
    assert.equal(base.tag, 'not recorded');
  });

  test('the download holds the label in its own column, as the rows have it', () => {
    for (const value of [...LABELS, null, undefined]) {
      const record = labelled(value);
      const [row] = csvObjects(render.lineageCsv(record));
      assert.equal(row.label, String(render.lineageRows(record)[0].label));
      assert.equal(row.tag, 'not recorded');
      assert.equal(row.metric, 'operating_income');
      assert.equal(row.period_start, '2025-01-01');
    }
    const [row] = csvObjects(render.lineageCsv(labelled('Total revenues (1)')));
    assert.equal(row.label, 'Total revenues (1)');
  });

  test('the label is written as it is in the CSV: a quote doubled, a comma and a line break inside the field', () => {
    for (const value of ['Revenue from "related" parties', 'Sales, net', 'Total\nrevenues', HOSTILE, '<b>Sales</b> &amp;']) {
      const csv = render.lineageCsv(labelled(value));
      const [row] = csvObjects(csv);
      assert.equal(row.label, value);
      assert.equal(parseCsv(csv).length, 2, 'the header and one row');
    }
    assert.ok(render.lineageCsv(labelled('Revenue from "related" parties')).includes('"Revenue from ""related"" parties"'));
  });

  test('the label is guarded by the every-cell rule: a filing\'s text is never run as a formula', () => {
    for (const value of ['=HYPERLINK("http://example.com","Revenue")', '+Revenue', '@Revenue', '\tRevenue', '\rRevenue',
                         '-Revenue', '- net revenues', '=1+1']) {
      const [row] = csvObjects(render.lineageCsv(labelled(value)));
      assert.equal(row.label, `'${value}`, JSON.stringify(value));
      assert.equal(String(render.lineageRows(labelled(value))[0].label), value, 'the row itself is not guarded');
    }
    for (const value of ['Revenue = sales', 'Net sales (-)', '(Loss) income from operations', '\'Total\'']) {
      const [row] = csvObjects(render.lineageCsv(labelled(value)));
      assert.equal(row.label, value, JSON.stringify(value));
    }
  });

  test('the six-column report lineage puts the printed label on the value', () => {
    for (const label of LABELS) {
      const [head, row] = tables(reportSection(labelled(label), 'Data lineage'))[0];
      assert.deepEqual(head.cells, LINEAGE_HEADS);
      assert.deepEqual(row.cells, ['1', 'The figure was [1].', 'MCD', 'SEC filing', 'Block 69 · row 12 · col 2', '$12.4B']);
      assert.deepEqual(hrefs(dataCell(row, 3)), [url(A1)]);
      assert.ok(titleOf(dataCell(row, 5)).includes(`printed as "${label}"`));
    }
  });

  test('Position follows the filing coordinates even when the printed label changes', () => {
    for (const [label, location, expected] of [
      ['Operating income', {block: 941, row: 773, position: 652}, 'Block 941 · row 773 · col 652'],
      ['Income from operations', {block: 941, row: 773, position: 652}, 'Block 941 · row 773 · col 652'],
      ['Income from operations', null, ''],
    ]) {
      const record = labelled(label, record => { record.sections[0].blocks[0].parts[1].rendered.location = location; });
      const [, row] = tables(reportSection(record, 'Data lineage'))[0];
      assert.equal(row.cells[4], expected);
    }
  });

  test('a hostile label is escaped in the detailed lineage view', () => {
    const html = render.renderLineage(labelled(HOSTILE));
    assertNoMarkupFromTheRecord(html, 'lineage page');
    const [head, row] = tables(html)[0];
    const value = head.cells.indexOf('Value or quotation');
    assert.ok(value >= 0);
    assert.equal(row.cells[value], '$12.4B');
    assert.ok(titleOf(dataCell(row, value)).includes(`printed as "${HOSTILE}"`));
  });

  test('computed inputs retain raw labelled values in CSV and show formatted values in lineage', () => {
    const record = computed();
    const row = render.lineageRows(record).find((candidate) => candidate.kind === 'computed figure');
    assert.ok(row, 'the computed figure has a lineage row');
    const entries = row.inputs.split('; ');
    assert.equal(entries.length, 2);
    assert.ok(entries[0].startsWith('plus operating_income '), entries[0]);
    assert.ok(entries[0].endsWith(' 12393000000 "Operating income"'), entries[0]);
    assert.ok(entries[1].startsWith('plus depreciation_amortization '), entries[1]);
    assert.ok(entries[1].endsWith(' 2199000000 "Depreciation and amortization"'), entries[1]);
    const [, , csvRow] = parseCsv(render.lineageCsv(record));
    assert.equal(csvRow[CSV_NAMES.indexOf('inputs')], row.inputs);
    const [head, , calc] = tables(render.renderLineage(record))[0];
    assert.equal(calc.cells[head.cells.indexOf('Inputs')], 'plus operating_income $12.4B; plus depreciation_amortization $2.2B');
    const reportRow = tables(reportSection(record, 'Data lineage'))[0][row.n];
    assert.equal(reportRow.cells.length, 6);
    assert.equal(reportRow.cells[5], '$14.6B');
    const tooltip = titleOf(dataCell(reportRow, 5));
    assert.ok(tooltip.includes('printed as "Operating income"'));
    assert.ok(tooltip.includes('printed as "Depreciation and amortization"'));
    const tagged = render.lineageRows(record).find((candidate) => candidate.kind === 'tagged fact');
    assert.equal(tagged.label, 'Operating income');
    assert.equal(tagged.inputs, '');
  });
});

describe('RN27: figure labels in the Summary', () => {
  const summary = label => reportSection(labelled(label), 'Summary');

  test('a Summary figure has its printed wording and provenance in the tooltip', () => {
    const html = summary('Operating income');
    assert.equal(titleOf(html), '12,393 millions USD, MCD, operating_income, printed as "Operating income", '
      + '2025-01-01 to 2025-12-31, filed 2026-02-24, block 69, row 12, position 2');
    assert.doesNotMatch(words(html), /printed as|operating_income|2026-02-24/);
  });

  test('changing the printed label preserves the Summary figure and its links', () => {
    for (const label of LABELS) {
      const html = summary(label);
      assert.equal(words(html), 'Summary The figure was $12.4B [1] .');
      assert.deepEqual(hrefs(html), [url(A1), '#L1']);
      assert.ok(titleOf(html).includes(`printed as "${label}"`));
    }
    const instant = labelled('(no row label)', record => {
      Object.assign(record.sections[0].blocks[0].parts[1].rendered, {metric: 'total_assets', period_start: null, location: null});
    });
    assert.equal(titleOf(reportSection(instant, 'Summary')),
      '12,393 millions USD, MCD, total_assets, printed as "(no row label)", 2025-12-31, filed 2026-02-24');
  });

  test('null and missing printed labels leave the Summary figure and its other metadata available', () => {
    for (const label of [null, undefined]) {
      const html = summary(label);
      assert.equal(words(html), 'Summary The figure was $12.4B [1] .');
      assert.equal(titleOf(html), '12,393 millions USD, MCD, operating_income, 2025-01-01 to 2025-12-31, '
        + 'filed 2026-02-24, block 69, row 12, position 2');
    }
  });

  test('a hostile label stays in the Summary tooltip and preserves the filing and lineage links', () => {
    const html = summary(HOSTILE);
    assertNoMarkupFromTheRecord(html, 'Summary');
    assert.ok(titleOf(html).includes(`printed as "${HOSTILE}"`));
    assert.deepEqual(hrefs(html), [url(A1), '#L1']);
  });

  test('the Summary citation leads to a lineage row with the same value and printed label', () => {
    const label = 'Earnings/(loss) from operations';
    const page = render.renderDocument(labelled(label), defaultTheme);
    const claim = sectionOf(page, 'Summary');
    const [, row] = tables(sectionOf(page, 'Data lineage'))[0];
    assert.match(row.attributes, /\bid="L1"/);
    assert.ok(hrefs(claim).includes('#L1'));
    assert.equal(row.cells[5], '$12.4B');
    assert.ok(words(claim).includes(row.cells[5]));
    assert.ok(titleOf(claim).includes(`printed as "${label}"`));
    assert.equal(titleOf(dataCell(row, 5)), titleOf(claim));
  });

  test('hostile filing text stays in the figure tooltips throughout the report', () => {
    const page = render.renderDocument(labelled(HOSTILE), defaultTheme);
    for (const heading of ['Summary', 'Figures cited', 'Data lineage']) {
      const section = sectionOf(page, heading);
      assertNoMarkupFromTheRecord(section, heading);
      const tooltips = attributes(section, ['title']);
      assert.ok(tooltips.some(title => title.includes(`printed as "${HOSTILE}"`)), heading);
      assert.equal(words(section).includes(HOSTILE), false);
    }
  });

  test('a computed Summary figure describes each input beside its formatted value', () => {
    const inputs = calcInputs();
    const calcClaim = inputs => {
      const html = reportSection(computed(inputs), 'Summary');
      const claims = [...html.matchAll(/<p>([\s\S]*?)<\/p>/g)];
      assert.equal(claims.length, 2);
      assert.equal(words(claims[1][1]), 'EBITDA, computed by us, was $14.6B [2]');
      return claims[1][1];
    };
    const tooltip = titleOf(calcClaim(inputs));
    assert.ok(tooltip.startsWith('computed by us:'));
    assert.ok(tooltip.includes('plus $12.4B (12,393 millions USD, MCD, operating_income, printed as "Operating income"'));
    assert.ok(tooltip.includes('plus $2.2B (2,199 millions USD, MCD, depreciation_amortization, printed as "Depreciation and amortization"'));
    for (const label of [null, undefined, HOSTILE]) {
      const input = labelled(label).sections[0].blocks[0].parts[1].rendered;
      const claim = calcClaim([{...inputs[0], rendered: input}, inputs[1]]);
      assertNoMarkupFromTheRecord(claim, 'computed figure');
      const title = titleOf(claim);
      assert.equal(count(title, 'printed as'), label === HOSTILE ? 2 : 1);
      assert.ok(title.includes('printed as "Depreciation and amortization"'));
      if (label === HOSTILE) assert.ok(title.includes(`printed as "${HOSTILE}"`));
    }
  });
});

describe('H14: unavailableRows', () => {
  test('one row per entry of record.unavailable, in its order, with the six keys', () => {
    const items = [status(), status({ticker: 'DE', status: DEERE, period_end: '2024-10-27', sequence: 5}),
                   status({ticker: 'HON', metric: 'ebitda', status: HONEYWELL_EBITDA, sequence: 7})];
    // Two companies refused by one call: both rows, in payload order, with the same call.
    const together = render.unavailableRows(withUnavailable([
      status({ticker: 'ZZZ', sequence: 4}), status({ticker: 'AAA', status: 'conflict', sequence: 4})]));
    assert.deepEqual(together.map((row) => [row.n, row.company, row.why, String(row.call)]),
      [[1, 'ZZZ', HONEYWELL, '4'], [2, 'AAA', 'conflict', '4']]);
    const rows = render.unavailableRows(withUnavailable(items));
    assert.equal(rows.length, 3);
    for (const row of rows) {
      assert.deepEqual(Object.keys(row).sort(), ['call', 'company', 'metric', 'n', 'period', 'why']);
    }
    assert.deepEqual(rows.map((row) => row.n), [1, 2, 3]);
    assert.deepEqual(rows.map((row) => row.company), ['HON', 'DE', 'HON']);
    assert.deepEqual(rows.map((row) => row.metric), ['operating_income', 'operating_income', 'ebitda']);
    assert.deepEqual(rows.map((row) => String(row.call)), ['2', '5', '7']);
    assert.ok(String(rows[0].period).includes('2025-12-31'));
    assert.ok(String(rows[1].period).includes('2024-10-27'));
  });

  test('`why` is the status string as served, with the quoted label', () => {
    const causes = [HONEYWELL, DEERE, 'no printed label', 'conflict', 'wrong sign', 'wrong unit', 'no tag found',
                    HONEYWELL_EBITDA, 'inputs missing: operating_income (not in statement: "Total operating profit"), '
                    + 'depreciation_amortization', 'zero denominator', 'not available by quarter',
                    'inputs not in one filing: operating_income, depreciation_amortization',
                    'inputs not in one filing: revenue',
                    `label mismatch: "${HOSTILE.replace(/"/g, "'")}"`];
    const rows = render.unavailableRows(withUnavailable(causes.map((cause, index) => status({status: cause, sequence: index + 1}))));
    assert.deepEqual(rows.map((row) => row.why), causes);
  });

  test('no row for an empty list, a record with no `unavailable` key, a failed record or a malformed one', () => {
    assert.deepEqual(render.unavailableRows(withUnavailable([])), []);
    assert.deepEqual(render.unavailableRows(withoutKey(withUnavailable([status()]))), []);
    assert.deepEqual(render.unavailableRows(fixture), []);
    const failed = Object.assign(copy(), {status: 'failed', failure: 'provider_error', outcome: null, sections: [],
                                          rejected: [], not_found: [], unavailable: []});
    assert.deepEqual(render.unavailableRows(failed), []);
    for (const record of [null, undefined, 7, 'record', [], {}, {...copy(), record_version: 2}, {...copy(), sections: null}]) {
      assert.deepEqual(render.unavailableRows(record), []);
    }
  });

  test('the record is not changed and the answer is the same twice', () => {
    const record = withUnavailable([status(), status({status: DEERE})]);
    const before = structuredClone(record);
    const first = render.unavailableRows(record);
    assert.deepEqual(render.unavailableRows(record), first);
    render.renderUnavailable(record);
    assert.deepEqual(record, before);
  });
});

describe('H14: renderUnavailable, the table "Not available, and why"', () => {
  test('a section headed "Not available, and why" with the five columns and one row per entry', () => {
    const record = withUnavailable([status(), status({ticker: 'DE', status: DEERE, period_end: '2024-10-27', sequence: 5})]);
    const html = render.renderUnavailable(record);
    assert.equal(count(words(html), 'Not available, and why'), 1);
    inOrder(html, ['Not available, and why', '<table']);
    assert.equal(tables(html).length, 1);
    const [rows] = tables(html);
    assert.deepEqual(rows[0].cells, UNAVAILABLE_HEADS);
    assert.equal(rows.length, 3);
    const wanted = render.unavailableRows(record);
    rows.slice(1).forEach((row, index) => {
      assert.equal(row.cells.length, 5);
      assert.equal(row.cells[0], wanted[index].company);
      assert.equal(row.cells[1], wanted[index].metric);
      assert.equal(row.cells[2], String(wanted[index].period));
      assert.equal(row.cells[3], wanted[index].why);
      assert.equal(row.cells[4], String(wanted[index].call));
    });
  });

  test('Honeywell: the refused figure appears with its cause and the quoted label', () => {
    const html = render.renderUnavailable(withUnavailable([status()]));
    const [, row] = tables(html)[0];
    assert.deepEqual([row.cells[0], row.cells[1], row.cells[3], row.cells[4]],
      ['HON', 'operating_income', 'label mismatch: "Total Segment profit"', '2']);
    assert.ok(row.cells[2].includes('2025-12-31'));
  });

  test('a computed figure\'s row shows each missing input with its cause', () => {
    const html = render.renderUnavailable(withUnavailable([status({metric: 'ebitda', status: HONEYWELL_EBITDA})]));
    const [, row] = tables(html)[0];
    assert.equal(row.cells[1], 'ebitda');
    assert.equal(row.cells[3], 'inputs missing: operating_income (label mismatch: "Total Segment profit")');
  });

  test('every cause is printed as served', () => {
    for (const cause of [DEERE, 'no printed label', 'conflict', 'wrong sign', 'wrong unit', 'no tag found',
                         'inputs missing: operating_income (not in statement: "Total operating profit"), depreciation_amortization',
                         'inputs not in one filing: operating_income, depreciation_amortization',
                         'inputs not in one filing: revenue',
                         'label mismatch: "Depreciation and amortization, excluding amortization of intangible assets"',
                         'label mismatch: "INTEREST EXPENSE—NET"', 'label mismatch: "Total stockholders’ equity"']) {
      const [, row] = tables(render.renderUnavailable(withUnavailable([status({status: cause})])))[0];
      assert.equal(row.cells[3], cause);
    }
  });

  test('revenue names its cause like any other metric', () => {
    const html = render.renderUnavailable(withUnavailable([
      status({ticker: 'NVDA', metric: 'revenue', status: 'conflict', sequence: 1}),
      status({ticker: 'NVDA', metric: 'revenue', period_end: '2024-01-28', status: 'wrong unit', sequence: 1})]));
    const [, first, second] = tables(html)[0];
    assert.deepEqual([first.cells[0], first.cells[1], first.cells[3], first.cells[4]], ['NVDA', 'revenue', 'conflict', '1']);
    assert.deepEqual([second.cells[0], second.cells[1], second.cells[3], second.cells[4]], ['NVDA', 'revenue', 'wrong unit', '1']);
    assert.ok(second.cells[2].includes('2024-01-28'));
  });

  test('every cell is escaped: a label, a ticker, a metric and a period are text', () => {
    const hostileStatus = `label mismatch: "${HOSTILE.replace(/"/g, "'")}"`;
    const record = withUnavailable([
      status({status: hostileStatus}),
      status({ticker: HOSTILE, metric: HOSTILE, period_end: HOSTILE, status: HOSTILE, sequence: HOSTILE}),
    ]);
    const html = render.renderUnavailable(record);
    assertNoMarkupFromTheRecord(html, 'renderUnavailable');
    assert.equal(/<a\b/i.test(html), false, 'the table holds no link');
    const [rows] = tables(html);
    assert.equal(rows.length, 3);
    assert.equal(rows[1].cells.length, 5);
    assert.equal(rows[2].cells.length, 5);
    assert.equal(rows[1].cells[3], hostileStatus.replace(/\s+/g, ' '));
    assert.equal(rows[2].cells[0], HOSTILE.replace(/\s+/g, ' '));
    assert.equal(rows[2].cells[3], HOSTILE.replace(/\s+/g, ' '));
    assertNoMarkupFromTheRecord(render.renderBody(record), 'renderBody');
    assert.equal(count(render.renderDocument(record, defaultTheme), '<script'), 0);
  });

  test('the empty string when there is no row or the record has no `unavailable` key', () => {
    assert.equal(render.renderUnavailable(withUnavailable([])), '');
    assert.equal(render.renderUnavailable(withoutKey(withUnavailable([status()]))), '');
    assert.equal(render.renderUnavailable(fixture), '');
    const failed = Object.assign(copy(), {status: 'failed', failure: 'provider_error', outcome: null, sections: [],
                                          rejected: [], not_found: [], unavailable: []});
    assert.equal(render.renderUnavailable(failed), '');
  });
});

describe('H14: where the table stands, and what it leaves alone', () => {
  test('renderBody places it directly after the figures table', () => {
    const record = withUnavailable([status()], (changed) => {
      changed.not_found = [{reason: 'metric not available', subject: 'HON',
                            wording: 'That measure is not available from these filings.'}];
    });
    const body = render.renderBody(record);
    const figures = render.renderFigures(record);
    const unavailable = render.renderUnavailable(record);
    assert.notEqual(figures, '');
    assert.notEqual(unavailable, '');
    const start = body.indexOf(figures);
    const next = body.indexOf(unavailable);
    assert.ok(start >= 0 && next >= start + figures.length, 'both are in the body, figures first');
    assert.equal(body.slice(start + figures.length, next).trim(), '', 'nothing stands between the two tables');
    assert.equal(count(body, 'Not available, and why'), 1);
    inOrder(words(body), ['Figures cited', 'Not available, and why', 'Not found', 'Filings cited', 'Data lineage',
                          'What was looked up']);
  });

  test('a year that was served and a year that was refused: one figure, one refusal', () => {
    const record = withUnavailable([status({ticker: 'MCD', period_end: '2024-12-31'})]);
    const page = render.renderDocument(record, defaultTheme);
    const figures = tables(sectionOf(page, 'Figures cited'))[0].slice(1);
    assert.deepEqual(figures.map((row) => [row.cells[0], row.cells[1], row.cells[2], row.cells[3]]),
      [['MCD', 'operating_income', '2025-01-01 to 2025-12-31', '$12.4B']]);
    const refused = tables(sectionOf(page, 'Not available, and why'))[0].slice(1);
    assert.equal(refused.length, 1);
    assert.deepEqual([refused[0].cells[0], refused[0].cells[1], refused[0].cells[3]], ['MCD', 'operating_income', HONEYWELL]);
    assert.ok(refused[0].cells[2].includes('2024-12-31'));
    assert.equal(refused[0].cells[2].includes('2025-12-31'), false);
    assert.equal(refused[0].text.includes('$12.4B'), false, 'a refusal shows no number');
  });

  test('with no cited figure it still stands, before "Not found"', () => {
    const record = withUnavailable([status()], (changed) => {
      changed.sections = [];
      changed.outcome = 'partial';
      changed.not_found = [{reason: 'metric not available', subject: 'HON',
                            wording: 'That measure is not available from these filings.'}];
    });
    const body = render.renderBody(record);
    assert.equal(render.renderFigures(record), '');
    assert.ok(body.includes(render.renderUnavailable(record)));
    inOrder(words(body), ['Not available, and why', 'label mismatch: "Total Segment profit"', 'Not found',
                          'What was looked up']);
  });

  test('the downloaded document holds the table', () => {
    const page = render.renderDocument(withUnavailable([status({metric: 'ebitda', status: HONEYWELL_EBITDA})]), defaultTheme);
    assert.ok(words(page).includes('Not available, and why'));
    assert.ok(words(page).includes('inputs missing: operating_income (label mismatch: "Total Segment profit")'));
  });

  test('DELIBERATE PIN once RN7 to RN12 are built: an empty list, and an older record with no key, give the same body with no such section', () => {
    const empty = withUnavailable([]);
    const body = render.renderBody(empty);
    assert.equal(body.includes('Not available, and why'), false);
    assert.equal(render.renderBody(withoutKey(empty)), body);
    assert.equal(render.renderBody(fixture).includes('Not available, and why'), false);
  });

  test('DELIBERATE PIN once RN7 to RN12 are built: the lineage rows and download are not changed by the table', () => {
    const record = withUnavailable([status(), status({status: DEERE})]);
    const none = withUnavailable([]);
    assert.deepEqual(render.lineageRows(record), render.lineageRows(none));
    assert.equal(render.lineageCsv(record), render.lineageCsv(none));
    assert.equal(render.renderLineage(record), render.renderLineage(none));
    assert.deepEqual(render.figureRows(record), render.figureRows(none));
    assert.equal(render.renderSources(record), render.renderSources(none));
    assert.equal(render.lineageCsv(record).includes('Total Segment profit'), false);
  });

  test('DELIBERATE PIN: the sources list does not depend on the label', () => {
    assert.equal(render.renderSources(labelled('Operating income')), render.renderSources(labelled(null)));
    assert.equal(render.renderSources(labelled('Operating income')), render.renderSources(labelled(undefined)));
  });

  test('DELIBERATE PIN once RN7 to RN12 are built: a failed record shows no such table', () => {
    const failed = Object.assign(copy(), {status: 'failed', failure: 'provider_error', outcome: null, sections: [],
                                          rejected: [], not_found: [], unavailable: [status()]});
    assert.equal(render.renderBody(failed).includes('Not available, and why'), false);
  });
});
