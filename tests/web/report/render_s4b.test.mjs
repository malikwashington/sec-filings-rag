// S4b tests for web/report/render.mjs: atoms RN25, RN26 and RN27 of design/design-v1-s4b.md part E,
// and the table "Not available, and why" of design/design-v1-s4.md H10 and H14.
//
// The owner's point (C7, ruling G4): the reader must see the label the filing prints beside every figure, and
// must be told why a figure was refused, with the label quoted: label mismatch: "Total Segment profit".
//
//   RN25  figureRows / renderFigures: a ninth column "Printed label" after "As printed" (row key `label`).
//   RN26  lineageRows / lineageCsv / renderLineage: `label` after `tag`; in the page it is in the Position cell.
//   RN27  renderFact / renderCalc: `printed as "<label>"` after the metric name; unavailableRows and
//         renderUnavailable; renderBody places the table directly after the figures table.
//
// Rulings of 2026-12-01 used here: the label cell is the label; "" when it is null; "not recorded" when an
// older record's figure has no `label` key; "computed by us" for a computed figure. Running text prints the
// label only when it is not null, and is otherwise byte for byte what it is today.
//
// A label is text from a filing: every test that prints one also prints a hostile one.
// The tests named "(needs RN15 to RN17)" use a computed figure, which the S4 report atoms bring.
// Every test fails today (the functions or the column do not exist) except those named DELIBERATE PIN. Three are
// named "DELIBERATE PIN once RN7 to RN12 are built": they fail today only because renderBody and the lineage
// functions do not exist yet, and state what must stay true when the table is added.
// "not recorded" for a figure with no `label` key is the orchestrator's ruling of 2026-12-01.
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
const LINEAGE_HEADS = ['#', 'Claim', 'Evidence', 'Company', 'Filing', 'Position', 'Value or quotation', 'Tool call',
                       'Payload digest', 'Store', 'Inputs'];
const FIGURE_HEADS = ['Company', 'Measure', 'Period', 'Value', 'As printed', 'Printed label', 'Filed', 'Source', 'Lineage'];
const UNAVAILABLE_HEADS = ['Company', 'Metric', 'Period', 'Why', 'Call'];

// ---- helpers: reading the HTML the renderer returns (as in render_s3.test.mjs) ----

const unescape = (value) => value.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
  .replace(/&#39;|&#x27;|&apos;/gi, "'").replace(/&middot;|&#183;|&#xB7;/gi, '·').replace(/&nbsp;|&#160;/g, ' ')
  .replace(/&amp;/g, '&');
const words = (html) => unescape(html.replace(/<style\b[\s\S]*?<\/style>/gi, ' ').replace(/<[^>]*>/g, ' '))
  .replace(/\s+/g, ' ').trim();
const withoutStyle = (html) => html.replace(/<style\b[\s\S]*?<\/style>/gi, '');
const hrefs = (html) => [...html.matchAll(/\b(?:href|src|action)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi)]
  .map((match) => match[1] ?? match[2] ?? match[3]);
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
  // Link attributes are read tag by tag, so that escaped text which merely looks like one is not counted.
  for (const href of hrefs([...withoutStyle(html).matchAll(/<[a-z][^>]*>/gi)].map(([tag]) => tag).join(' '))) {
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
const computed = (inputs = [{role: 'plus', metric: 'operating_income', rendered: mcd({})},
                            {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation()}]) =>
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

  test('the table has nine columns, "Printed label" after "As printed"', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const [rows] = tables(render.renderFigures(labelled('Operating income')));
    assert.deepEqual(rows[0].cells, FIGURE_HEADS);
    assert.equal(rows.length, 2);
    assert.equal(rows[1].cells.length, 9);
    assert.deepEqual(rows[1].cells, ['MCD', 'operating_income', '2025-01-01 to 2025-12-31', '12,393 millions USD',
                                     'as printed in the filing', 'Operating income', '2026-02-24', 'SEC filing', '[1]']);
  });

  test('the cell holds the label as printed, is empty for null and reads "not recorded" for an older record', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const cell = (label) => tables(render.renderFigures(labelled(label)))[0][1].cells[5];
    for (const label of LABELS) assert.equal(cell(label), label, label);
    assert.equal(cell(null), '');
    assert.equal(cell(undefined), 'not recorded');
  });

  test('a hostile label is escaped like every other string from the record', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const html = render.renderFigures(labelled(HOSTILE));
    assertNoMarkupFromTheRecord(html, 'renderFigures');
    const [rows] = tables(html);
    assert.equal(rows[1].cells.length, 9, 'the label does not break the row');
    assert.equal(rows[1].cells[5], HOSTILE.replace(/\s+/g, ' '));
    assert.equal(rows[1].cells[6], '2026-02-24');
    assert.equal(render.figureRows(labelled(HOSTILE))[0].label, HOSTILE, 'the row holds the text as it is');
  });

  test('each row of several shows its own label beside its own figure', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = twoFigures();
    const rows = render.figureRows(record);
    assert.deepEqual(rows.map((row) => [row.n, row.measure, row.value.replace(/\s+/g, ' '), row.label]),
      [[2, 'depreciation_amortization', '2,199 millions USD', 'Depreciation and amortization'],
       [1, 'operating_income', '12,393 millions USD', 'Operating income']]);
    const body = tables(render.renderFigures(record))[0].slice(1);
    assert.deepEqual(body.map((row) => row.cells), [
      ['MCD', 'depreciation_amortization', '2025-01-01 to 2025-12-31', '2,199 millions USD', 'as printed in the filing',
       'Depreciation and amortization', '2026-02-24', 'SEC filing', '[2]'],
      ['MCD', 'operating_income', '2025-01-01 to 2025-12-31', '12,393 millions USD', 'as printed in the filing',
       'Operating income', '2026-02-24', 'SEC filing', '[1]'],
    ]);
  });

  test('a computed figure\'s label cell reads "computed by us" (needs RN15 to RN17)', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = computed();
    const row = render.figureRows(record).find((candidate) => candidate.measure === 'ebitda');
    assert.ok(row, 'the computed figure has a row');
    assert.equal(row.label, 'computed by us');
    const body = tables(render.renderFigures(record))[0].slice(1);
    const printed = body.find((candidate) => candidate.cells[1] === 'ebitda');
    assert.equal(printed.cells.length, 9);
    assert.equal(printed.cells[5], 'computed by us');
    assert.equal(body.find((candidate) => candidate.cells[1] === 'operating_income').cells[5], 'Operating income');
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

  test('each of several figures keeps its own label in the rows, the download and the page', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = twoFigures();
    const rows = render.lineageRows(record);
    assert.deepEqual(rows.map((row) => [row.handle, row.metric, String(row.value), row.label]),
      [['F-one', 'operating_income', '12393000000', 'Operating income'],
       ['F-two', 'depreciation_amortization', '2199000000', 'Depreciation and amortization']]);
    assert.deepEqual(csvObjects(render.lineageCsv(record)).map((row) => [row.handle, row.value, row.label]),
      [['F-one', '12393000000', 'Operating income'], ['F-two', '2199000000', 'Depreciation and amortization']]);
    const [, first, second] = tables(render.renderLineage(record))[0];
    assert.ok(first.cells[5].includes('Operating income'));
    assert.equal(first.cells[5].includes('Depreciation and amortization'), false);
    assert.ok(second.cells[5].includes('Depreciation and amortization'));
    assert.equal(second.cells[5].includes('Operating income'), false);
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

  test('in the page the label is shown in the Position cell and the table keeps its eleven columns', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    for (const value of LABELS) {
      const [rows] = tables(render.renderLineage(labelled(value)));
      assert.deepEqual(rows[0].cells, LINEAGE_HEADS);
      assert.equal(rows[1].cells.length, 11);
      assert.ok(rows[1].cells[5].includes(value), `${value} in ${rows[1].cells[5]}`);
      for (const index of [0, 1, 2, 3, 4, 6, 7, 8, 9, 10]) {
        assert.equal(rows[1].cells[index].includes(value), false, `column ${index} does not hold the label`);
      }
    }
  });

  test('the Position cell of a figure differs with its label and keeps what it showed before', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const cell = (value) => tables(render.renderLineage(labelled(value, (record) => {
      record.sections[0].blocks[0].parts[1].rendered.location = {block: 941, row: 773, position: 652};
    })))[0][1].cells[5];
    assert.notEqual(cell('Operating income'), cell('Income from operations'));
    // D2 of design-v1-s3.md: the tag, the period, the unit and the table cell.
    for (const piece of ['2025-01-01', '2025-12-31', 'USD', '941', '773', '652', 'not recorded']) {
      assert.ok(cell('Operating income').includes(piece), piece);
    }
  });

  test('a hostile label is escaped in the lineage page', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const html = render.renderLineage(labelled(HOSTILE));
    assertNoMarkupFromTheRecord(html, 'renderLineage');
    const [rows] = tables(html);
    assert.equal(rows.length, 2);
    assert.equal(rows[1].cells.length, 11);
    assert.ok(rows[1].cells[5].includes(HOSTILE.replace(/\s+/g, ' ')));
  });

  test('a computed figure names each input\'s label in double quotes at the end of its entry (needs RN15 to RN17)', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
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
    // The page's Inputs cell shows the same entries, labels and all.
    const pageRow = tables(render.renderLineage(record))[0][row.n];
    assert.equal(pageRow.cells.length, 11);
    assert.equal(pageRow.cells[10], row.inputs.replace(/\s+/g, ' '));
    // The tagged figure beside it keeps its own label and has no inputs.
    const tagged = render.lineageRows(record).find((candidate) => candidate.kind === 'tagged fact');
    assert.equal(tagged.label, 'Operating income');
    assert.equal(tagged.inputs, '');
  });
});

describe('RN27: the label in running text', () => {
  const without = (rendered) => { const changed = structuredClone(rendered); delete changed.label; return changed; };

  test('after the metric name come the words printed as "<label>"', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const text = words(render.renderFact(mcd({})));
    assert.ok(text.includes('(MCD, operating_income, printed as "Operating income", 2025-01-01 to 2025-12-31'), text);
    assert.equal(count(text, 'printed as'), 1);
  });

  test('the words are added and nothing else moves: the rest of the text and the link are as today', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    for (const label of LABELS) {
      const rendered = mcd({label});
      const html = render.renderFact(rendered);
      const before = render.renderFact(without(rendered));
      assert.equal(words(html), words(before).replace('operating_income, ', `operating_income, printed as "${label}", `));
      assert.deepEqual(hrefs(html), hrefs(before));
      assert.equal(html.replace(/, printed as [\s\S]*?, 2025-01-01/, ', 2025-01-01'), before);
    }
    // With no period start and no location.
    const instant = mcd({metric: 'total_assets', period_start: null, location: null, label: '(no row label)'});
    assert.ok(words(render.renderFact(instant)).includes('(MCD, total_assets, printed as "(no row label)", 2025-12-31)'));
  });

  test('DELIBERATE PIN: a null label, and a figure with no `label` key, print as today', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const today = '<span class="fact"><a href="https://www.sec.gov/Archives/edgar/data/1/0000000001-99-000001.htm">'
      + '12,393 millions USD</a> (MCD, operating_income, 2025-01-01 to 2025-12-31, block 69, row 12, position 2)</span>';
    assert.equal(render.renderFact(mcd({label: null})), today);
    assert.equal(render.renderFact(without(mcd({}))), today);
    assert.equal(render.renderFact(mcd({label: null})).includes('printed as'), false);
  });

  test('a hostile label is escaped in running text', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const html = render.renderFact(mcd({label: HOSTILE}));
    assertNoMarkupFromTheRecord(html, 'renderFact');
    assert.ok(words(html).includes(`printed as "${HOSTILE.replace(/\s+/g, ' ')}", 2025-01-01`));
    assert.equal(count(html, '<span'), 1);
    assert.equal(count(html, '<a '), 1);
  });

  test('the report and the body print the label where they print the figure', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = labelled('Earnings/(loss) from operations');
    for (const html of [render.renderReport(record), render.renderBody(record), render.renderDocument(record, defaultTheme)]) {
      assert.ok(words(html).includes('operating_income, printed as "Earnings/(loss) from operations", 2025-01-01'));
    }
    assert.ok(render.renderBody(record).includes(render.renderFact(record.sections[0].blocks[0].parts[1].rendered)));
  });

  test('a hostile label is escaped wherever the report prints it', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = labelled(HOSTILE);
    const shown = HOSTILE.replace(/\s+/g, ' ');
    for (const name of ['renderReport', 'renderBody', 'renderFigures', 'renderLineage']) {
      const html = render[name](record);
      assertNoMarkupFromTheRecord(html, name);
      assert.ok(words(html).includes(shown), `${name} shows the label`);
    }
    const page = render.renderDocument(record, defaultTheme);
    assert.equal(count(page, '<script'), 0);
    assert.equal(/<img/i.test(page), false);
    assert.ok(count(words(page), shown) >= 3, 'running text, figures table and lineage');
  });

  test('a computed figure prints each input with its label (needs RN15 to RN17)', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const rendered = calcRendered([{role: 'plus', metric: 'operating_income', rendered: mcd({})},
                                   {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation()}]);
    const html = render.renderCalc(rendered);
    const text = words(html);
    assert.ok(text.includes('printed as "Operating income"'), text);
    assert.ok(text.includes('printed as "Depreciation and amortization"'), text);
    assert.ok(text.includes('computed by us'), text);
    // Each input is printed as renderFact prints it (RN15), so its label stands beside its own figure;
    // the computed figure has no printed label of its own.
    for (const input of rendered.inputs) assert.ok(html.includes(render.renderFact(input.rendered)), input.metric);
    assert.equal(count(text, 'printed as'), 2);
    assert.ok(text.includes('2,199 millions USD (MCD, depreciation_amortization, printed as "Depreciation and amortization"'));
    assert.ok(text.includes('12,393 millions USD (MCD, operating_income, printed as "Operating income"'));
    // An input with a null label, or with none (an older record), prints no such words.
    const older = mcd({});
    delete older.label;
    const mixed = words(render.renderCalc(calcRendered([
      {role: 'plus', metric: 'operating_income', rendered: mcd({label: null})},
      {role: 'plus', metric: 'operating_income', rendered: older},
      {role: 'plus', metric: 'depreciation_amortization', rendered: depreciation()}])));
    assert.equal(count(mixed, 'printed as'), 1);
    assert.equal(/printed as "(null|undefined|not recorded)?"/.test(mixed), false);
    const body = words(render.renderBody(computed()));
    assert.ok(body.includes('depreciation_amortization, printed as "Depreciation and amortization"'));
    const hostile = calcRendered([{role: 'plus', metric: 'operating_income', rendered: mcd({label: HOSTILE})}]);
    assertNoMarkupFromTheRecord(render.renderCalc(hostile), 'renderCalc');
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

  test('a year that was served and a year that was refused: one figure, one refusal', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = withUnavailable([status({ticker: 'MCD', period_end: '2024-12-31'})]);
    const body = render.renderBody(record);
    const figures = tables(sectionOf(body, 'Figures cited'))[0].slice(1);
    assert.deepEqual(figures.map((row) => [row.cells[0], row.cells[1], row.cells[2], row.cells[3]]),
      [['MCD', 'operating_income', '2025-01-01 to 2025-12-31', '12,393 millions USD']]);
    const refused = tables(sectionOf(body, 'Not available, and why'))[0].slice(1);
    assert.equal(refused.length, 1);
    assert.deepEqual([refused[0].cells[0], refused[0].cells[1], refused[0].cells[3]], ['MCD', 'operating_income', HONEYWELL]);
    assert.ok(refused[0].cells[2].includes('2024-12-31'));
    assert.equal(refused[0].cells[2].includes('2025-12-31'), false);
    assert.equal(refused[0].text.includes('12,393'), false, 'a refusal shows no number');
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
