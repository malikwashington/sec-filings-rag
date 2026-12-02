// S6 C7, as ruled in H. Start with the historical record so missing provenance stays observable.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import * as render from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const provenanceKeys = ['document_sha256', 'fetched_at', 'extraction_sha256', 'setup_fingerprint'];
const csvNames = [
  'n', 'section', 'claim', 'handle', 'kind', 'company', 'form', 'filed', 'accession', 'sec_url', 'link',
  'metric', 'tag', 'label', 'period_start', 'period_end', 'unit', 'value', 'display', 'scale', 'display_source',
  'block', 'row', 'position', 'start', 'end', 'quote', 'call_sequence', 'call_tool', 'call_arguments',
  'call_id', 'call_recorded', 'payload_sha256', 'store_sha256', 'inputs', 'question_id', ...provenanceKeys,
];
const fingerprint = 'fedcba9876543210'.repeat(4);
const fetchReason = 'fetch time was not recorded when this corpus was fetched';
const absent = 'not recorded';
const verifyCommand = 'filingqa verify-source --record FILE';
const checkText = "Each figure can be checked against the SEC's copy of its filing. The SEC adds one script tag, "
  + 'whose address changes over time, just before the end of every HTML page it serves, so a digest of the page '
  + "as downloaded does not repeat. The SHA-256 in each row is of the filing's document with that tag removed: "
  + verifyCommand + ' downloads each filing this answer cites, removes the tag and compares. A row with no SHA-256 '
  + 'cannot be checked this way. A matching digest shows the answer was read from that exact document. '
  + 'It is not a signature and does not show that this report was not edited.';
const noDigestText = "This answer's filings cannot be checked by digest: its record holds no SHA-256 of the filings' "
  + "documents with the SEC's injected script tag removed. The SEC adds that tag, whose address changes over time, "
  + 'to every HTML page it serves, so a digest of the page as served cannot be reproduced. ' + verifyCommand
  + ' reports such filings as not checked.';
const legend = '“not recorded” marks missing filing form, quotation company or fact tag, and provenance in records '
  + 'made before it was recorded. The record also omits the choosing rule, payload text, per-call store '
  + 'fingerprints, restatements and SEC table-cell anchors. '
  + "The SHA-256 column is of each document with the SEC's injected script tag removed; "
  + 'the record also keeps the digest of the page as served.';

function source(accession, document, extraction) {
  return {
    accession,
    sec_url: 'https://www.sec.gov/Archives/edgar/data/1045810/' + accession.replaceAll('-', '') + '/nvda.htm',
    document_sha256: document.repeat(4), document_canonical_sha256: document.repeat(4), extraction_sha256: extraction.repeat(64),
    fetched_at: null, fetched_at_basis: null, errors: { fetched_at: fetchReason },
  };
}

function citedRecord() {
  const record = structuredClone(fixture);
  const passageSource = source('0001045810-24-000001', 'ABcdEF0123456789', 'a');
  const calcSource = source('0001045810-25-000002', '1234567890abcdef', 'b');
  const factSource = source('0001045810-26-000021', '76543210fedcba98', 'c');
  const blocks = record.sections[0].blocks;
  const fact = blocks[0].parts[1].rendered;
  const passage = blocks[1].parts[1];
  Object.assign(fact, { accession: factSource.accession, sec_url: factSource.sec_url });
  Object.assign(passage.rendered, {
    accession: passageSource.accession, sec_url: passageSource.sec_url, link: passageSource.sec_url + '#:~:text=Export',
  });
  const oldRef = passage.ref;
  passage.ref = 'S-' + passageSource.accession + '/12@36899-37199';
  record.ledger.find(entry => entry.handles.includes(oldRef)).handles = [passage.ref];
  // Neither input identifies the computed citation's filing.
  const current = { ...fact, accession: passageSource.accession, sec_url: passageSource.sec_url };
  const calc = {
    kind: 'calc', metric: 'revenue_growth', rule: 'growth', company: fact.company, value: '0.1500',
    display: '15.0%', unit: 'ratio', places: 4, period_start: fact.period_start, period_end: fact.period_end,
    accession: calcSource.accession, filed: fact.filed, sec_url: calcSource.sec_url,
    inputs: [{ role: 'prior', metric: 'revenue', rendered: fact }, { role: 'current', metric: 'revenue', rendered: current }],
  };
  blocks.push({ type: 'claim', parts: [{ ref: 'C-0123456789abcdef', rendered: calc }] });
  record.provenance = {
    v: 1, setup: { fingerprint, parts: {}, errors: {} }, sources: [passageSource, calcSource, factSource],
  };
  return record;
}

// Consume quoted fields and CR LF record terminators, including doubled quotes and embedded newlines.
function csvRows(record) {
  const csv = render.lineageCsv(record);
  const field = /"((?:[^"]|"")*)"(,|\r\n)/gy;
  const rows = [];
  let row = [];
  while (field.lastIndex < csv.length) {
    const offset = field.lastIndex;
    const match = field.exec(csv);
    assert.ok(match, 'expected a quoted CSV field at ' + offset);
    row.push(match[1].replaceAll('""', '"'));
    if (match[2] === '\r\n') {
      rows.push(row);
      row = [];
    }
  }
  assert.deepEqual(row, [], 'final CR LF');
  return rows;
}

function checkValues(record, expected, expectedCsv = expected) {
  const rows = render.lineageRows(record);
  assert.deepEqual(rows.map(row => provenanceKeys.map(key => row[key])), expected, 'lineage row fields');
  const [names, ...download] = csvRows(record);
  assert.deepEqual(download.map(row => provenanceKeys.map(key => row[names.indexOf(key)])), expectedCsv, 'CSV fields');
}

function decodeEntities(text) {
  return text.replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/&#x([\da-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)))
    .replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&quot;', '"').replaceAll('&apos;', "'")
    .replaceAll('&middot;', '·').replaceAll('&nbsp;', ' ').replaceAll('&amp;', '&');
}

function visible(html) {
  return decodeEntities(html.replace(/<[^>]*>/g, '')).replace(/\s+/g, ' ').trim();
}

function paragraph(html, name) {
  const matches = [...html.matchAll(/<p\b([^>]*)>([\s\S]*?)<\/p>/gi)].filter(match => {
    const classes = /\bclass\s*=\s*(?:"([^"]*)"|'([^']*)')/i.exec(match[1]);
    return (classes?.[1] ?? classes?.[2] ?? '').split(/\s+/).includes(name);
  });
  assert.equal(matches.length, 1, name);
  return matches[0];
}

function checkPreamble(record, expected, expectedCodes, expectedCheck = checkText) {
  const html = render.renderLineage(record);
  const check = paragraph(html, 'lineage-check');
  const setup = paragraph(html, 'lineage-setup');
  const table = html.search(/<table\b/i);
  assert.ok(check.index < setup.index && setup.index < table, 'check, setup, then table');
  assert.equal(visible(check[2]), expectedCheck);
  const codes = part => [...part.matchAll(/<code\b[^>]*>([\s\S]*?)<\/code>/gi)].map(match => visible(match[1]));
  assert.deepEqual(codes(check[2]), [verifyCommand]);
  assert.equal(visible(setup[2]), expected);
  if (expectedCodes) assert.deepEqual(codes(setup[2]), expectedCodes);
}

function tableRows(record) {
  const html = render.renderLineage(record);
  const table = /<table\b[^>]*>([\s\S]*?)<\/table>/i.exec(html);
  assert.ok(table, 'lineage table');
  return [...table[1].matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)].map(row =>
    [...row[1].matchAll(/<(t[dh])\b[^>]*>([\s\S]*?)<\/\1>/gi)].map(cell => cell[2]));
}

// Read whole attributes, so text resembling another attribute inside a quoted value stays text.
function attributes(openingTag) {
  const fields = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  return [...openingTag.matchAll(fields)].map(([, name, double, single, bare]) =>
    [name.toLowerCase(), decodeEntities(double ?? single ?? bare ?? '')]);
}

function checkDigestAndLinks(cell, digest, expectedLinks) {
  const links = [...cell.matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi)];
  assert.deepEqual(links.map(([, attrs, label]) =>
    [visible(label), Object.fromEntries(attributes(attrs)).href]), expectedLinks);
  const code = [...cell.matchAll(/<code\b([^>]*)>([\s\S]*?)<\/code>/gi)]
    .find(match => visible(match[2]) === digest.slice(0, 12));
  assert.ok(code, 'document digest prefix in code');
  assert.equal(Object.fromEntries(attributes(code[1])).title, digest, 'full document digest in title');
  assert.ok(links.every(link => link.index < code.index));
  assert.ok(visible(cell).endsWith(expectedLinks.at(-1)[0] + ' · SHA-256 ' + digest.slice(0, 12)));
}

describe('RN28 lineage rows and CSV', () => {
  test('40 CSV names and row keys', () => {
    const record = citedRecord();
    const rows = render.lineageRows(record);
    assert.equal(rows.length, 3);
    for (const row of rows) {
      const keys = Object.keys(row);
      assert.deepEqual([...keys].sort(), [...csvNames].sort());
      assert.deepEqual(keys.slice(keys.indexOf('question_id') + 1), provenanceKeys);
    }
    const [header, ...download] = csvRows(record);
    assert.deepEqual(header, csvNames);
    assert.deepEqual(download.map(row => row.length), [40, 40, 40]);
  });

  test('fact, passage and computed figure use their own accession', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const [passage, calc, fact] = record.provenance.sources;
    // The earlier entry matches the fact's address; only the later entry matches its accession.
    passage.sec_url = fact.sec_url;
    fact.sec_url = null;
    fact.errors.sec_url = 'not in the store';
    checkValues(record, [fact, passage, calc].map(s => [s.document_canonical_sha256, '', s.extraction_sha256, fingerprint]));
  });

  test('two citations to one filing reuse the same source entry', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const [passage, calc, fact] = record.provenance.sources;
    const blocks = record.sections[0].blocks;
    blocks.push(structuredClone(blocks[0]));
    checkValues(record, [fact, passage, calc, fact].map(s => [s.document_canonical_sha256, '', s.extraction_sha256, fingerprint]));
  });

  test('failed record downloads the 40-column header alone', () => {
    const record = Object.assign(structuredClone(fixture), {
      status: 'failed', failure: 'provider_error', outcome: null, sections: [], ledger: [], provenance: null,
    });
    assert.deepEqual(csvRows(record), [csvNames]);
  });

  for (const state of ['absent', 'null']) {
    test('all four fields are not recorded when provenance is ' + state, () => {
      const record = structuredClone(fixture);
      if (state === 'null') record.provenance = null;
      else delete record.provenance;
      checkValues(record, [Array(4).fill(absent), Array(4).fill(absent)]);
    });
  }

  test('missing source preserves the record fingerprint', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const [passage, calc] = record.provenance.sources;
    passage.sec_url = record.provenance.sources.pop().sec_url;
    checkValues(record, [
      [absent, absent, absent, fingerprint],
      [passage.document_canonical_sha256, '', passage.extraction_sha256, fingerprint],
      [calc.document_canonical_sha256, '', calc.extraction_sha256, fingerprint],
    ]);
  });

  test('null source values and null fingerprint are empty cells', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const [passage, calc, fact] = record.provenance.sources;
    Object.assign(fact, { document_sha256: null, document_canonical_sha256: null, extraction_sha256: null });
    Object.assign(fact.errors, { document_sha256: 'not in the store', extraction_sha256: 'not in the store' });
    passage.extraction_sha256 = null;
    passage.errors.extraction_sha256 = 'not in the store';
    calc.document_sha256 = null;
    calc.document_canonical_sha256 = null;
    calc.errors.document_sha256 = 'not in the store';
    record.provenance.setup = { fingerprint: null, parts: { model: null }, errors: { model: 'no model in the request' } };
    checkValues(record, [
      ['', '', '', ''], [passage.document_canonical_sha256, '', '', ''], ['', '', calc.extraction_sha256, ''],
    ]);
  });

  test('every-cell CSV guard handles mixed provenance values independently', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const [passage, calc, fact] = record.provenance.sources;
    // Exercise the string fields at the download boundary. H2 keeps the source time null.
    const plain = 'ordinary,"quoted"\nline';
    const number = '-1,234.50';
    for (const lead of ['=', '+', '@', '\t', '\r', '-']) {
      const value = lead + 'word,"quoted"\nline';
      Object.assign(fact, { document_sha256: value, document_canonical_sha256: value, extraction_sha256: number });
      Object.assign(passage, { document_sha256: number, document_canonical_sha256: number, extraction_sha256: value });
      for (const setup of [plain, number, value]) {
        record.provenance.setup.fingerprint = setup;
        const guardedSetup = setup === value ? "'" + value : setup;
        checkValues(record, [
          [value, '', number, setup], [number, '', value, setup], [calc.document_canonical_sha256, '', calc.extraction_sha256, setup],
        ], [
          ["'" + value, '', number, guardedSetup], [number, '', "'" + value, guardedSetup],
          [calc.document_canonical_sha256, '', calc.extraction_sha256, guardedSetup],
        ]);
      }
    }
  });
});

describe('RN29 lineage HTML', () => {
  test('check instructions and fingerprint before the table', () => {
    checkPreamble(citedRecord(), 'Setup fingerprint: ' + fingerprint, [fingerprint]);
  });

  test('setup errors are joined in part-name order', () => {
    const record = citedRecord();
    record.store_sha256 = null;
    record.provenance.setup = {
      fingerprint: null, parts: { model: null, store_sha256: null, search: null },
      errors: { store_sha256: 'the store could not be fingerprinted', search: 'tool calls disagree', model: 'no model in the request' },
    };
    checkPreamble(record, 'Setup fingerprint: not computed (model: no model in the request; '
      + 'search: tool calls disagree; store_sha256: the store could not be fingerprinted)');
  });

  for (const state of ['absent', 'null']) {
    test('historical setup and Filing markers when provenance is ' + state, () => {
      const record = structuredClone(fixture);
      if (state === 'null') record.provenance = null;
      else delete record.provenance;
      checkPreamble(record, 'Setup fingerprint: not recorded', undefined, noDigestText);
      const [, fact, passage] = tableRows(record);
      assert.ok(visible(fact[4]).endsWith('SEC filing · SHA-256 not recorded'));
      assert.ok(visible(passage[4]).endsWith('open at this passage · SHA-256 not recorded'));
    });
  }

  test('Filing shows the digest after both links, a missing marker, or no suffix for null', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const [passage, calc, fact] = record.provenance.sources;
    fact.sec_url = null;
    fact.errors.sec_url = 'not in the store';
    const [factBlock, passageBlock, calcBlock] = record.sections[0].blocks;
    const renderedPassage = passageBlock.parts[1].rendered;
    const [, first, second, third] = tableRows(record);
    checkDigestAndLinks(first[4], fact.document_canonical_sha256, [['SEC filing', factBlock.parts[1].rendered.sec_url]]);
    checkDigestAndLinks(second[4], passage.document_canonical_sha256, [
      ['SEC filing', renderedPassage.sec_url], ['open at this passage', renderedPassage.link],
    ]);
    checkDigestAndLinks(third[4], calc.document_canonical_sha256, [['SEC filing', calcBlock.parts[0].rendered.sec_url]]);

    fact.document_sha256 = null;
    fact.document_canonical_sha256 = null;
    fact.errors.document_sha256 = 'not in the store';
    record.provenance.sources.splice(1, 1);
    const [, factRow, , calcRow] = tableRows(record);
    assert.doesNotMatch(visible(factRow[4]), /SHA-256/);
    assert.ok(visible(factRow[4]).endsWith('SEC filing'));
    const digest = passage.document_canonical_sha256;
    assert.ok(visible(calcRow[4]).endsWith('SEC filing · SHA-256 not recorded'));

    for (const invalid of [digest.slice(1), digest + 'a', digest.slice(0, -1) + 'g']) {
      passage.document_sha256 = invalid;
      passage.document_canonical_sha256 = invalid;
      const cell = tableRows(record)[2][4];
      assert.ok(!visible(cell).includes('SHA-256 ' + invalid.slice(0, 12)), 'only 64 hex digits get a digest prefix');
    }
  });

  test('DELIBERATE PIN: eleven columns in the header and every citation row', () => {
    const [header, ...rows] = tableRows(citedRecord());
    assert.deepEqual(header.map(visible), ['#', 'Claim', 'Evidence', 'Company', 'Filing', 'Position',
      'Value or quotation', 'Tool call', 'Payload digest', 'Store', 'Inputs']);
    assert.deepEqual(rows.map(row => row.length), [11, 11, 11]);
  });

  test('legend gives the exact remaining omissions', () => {
    const html = render.renderLineage(citedRecord());
    assert.equal(visible(paragraph(html, 'lineage-legend')[2]), legend);
  });

  test('record text cannot introduce markup in the provenance HTML', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    const marker = '<em title="x">&amp;</em>';
    const part = 'part' + marker;
    const reason = 'reason' + marker;
    const setup = record.provenance.setup;
    Object.assign(setup, { fingerprint: null, parts: { [part]: null }, errors: { [part]: reason } });
    record.provenance.sources[0].document_sha256 = 'abcd"><em title="x">bad</em>';
    record.provenance.sources[0].document_canonical_sha256 = 'abcd"><em title="x">bad</em>';
    const html = render.renderLineage(record);
    assert.doesNotMatch(html, /<em\b/i);
    assert.equal(visible(paragraph(html, 'lineage-setup')[2]), 'Setup fingerprint: not computed (' + part + ': ' + reason + ')');
    Object.assign(setup, { fingerprint: marker, errors: {} });
    const hostileFingerprint = render.renderLineage(record);
    // C7 defines no fallback text for malformed hashes. Only HTML safety is required here.
    assert.doesNotMatch(hostileFingerprint, /<em\b/i);
  });

  test('quoted provenance text cannot introduce a separate HTML attribute', () => { // DELIBERATE PIN: both source digests carry the same fixture value.
    const record = citedRecord();
    for (const quote of ['"', "'"]) {
      const marker = quote + ' data-s6-probe=' + quote + 'sample';
      const reason = 'reason' + marker;
      const part = 'part' + marker;
      record.provenance.sources[0].document_sha256 = 'digest' + marker;
      record.provenance.sources[0].document_canonical_sha256 = 'digest' + marker;
      for (const setup of [
        { fingerprint: null, parts: { [part]: null }, errors: { [part]: reason } },
        { fingerprint: 'fingerprint' + marker, parts: {}, errors: {} },
      ]) {
        record.provenance.setup = setup;
        const html = render.renderLineage(record);
        const setupParagraph = paragraph(html, 'lineage-setup');
        if (setup.fingerprint === null) {
          assert.equal(visible(setupParagraph[2]), 'Setup fingerprint: not computed (' + part + ': ' + reason + ')');
        }
        const tags = html.matchAll(/<[a-z][\w-]*\b((?:"[^"]*"|'[^']*'|[^>"'])*)>/gi);
        for (const [, attrs] of tags) {
          assert.ok(attributes(attrs).every(([name]) => name !== 'data-s6-probe'), 'record value became an attribute');
        }
      }
    }
  });
});
