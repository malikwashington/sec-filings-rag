// S6b F, CN9 and CN10. The graph consumes this CSV header verbatim.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { lineageCsv, lineageRows, renderDocument, renderLineage } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const columns = [
  'n', 'section', 'claim', 'handle', 'kind', 'company', 'form', 'filed', 'accession', 'sec_url', 'link',
  'metric', 'tag', 'label', 'period_start', 'period_end', 'unit', 'value', 'display', 'scale', 'display_source',
  'block', 'row', 'position', 'start', 'end', 'quote', 'call_sequence', 'call_tool', 'call_arguments',
  'call_id', 'call_recorded', 'payload_sha256', 'store_sha256', 'inputs', 'question_id', 'document_sha256',
  'fetched_at', 'extraction_sha256', 'setup_fingerprint',
];
const headings = ['#', 'Claim', 'Evidence', 'Company', 'Filing', 'Position', 'Value or quotation',
  'Tool call', 'Payload digest', 'Store', 'Inputs'];
const factDigest = '039ae158c74dfb62'.repeat(4);
const passageDigest = 'bc8f17e2945da036'.repeat(4);
const fingerprint = '6a4e018d9c75f3b2'.repeat(4);
const verifyCommand = 'filingqa verify-source --record FILE';
const checkable = "Each figure can be checked against the SEC's copy of its filing. The SEC adds one script tag, "
  + 'whose address changes over time, just before the end of every HTML page it serves, so a digest of the page '
  + "as downloaded does not repeat. The SHA-256 in each row is of the filing's document with that tag removed: "
  + verifyCommand + ' downloads each filing this answer cites, removes the tag and compares. A row with no '
  + 'SHA-256 cannot be checked this way. A matching digest shows the answer was read from that exact document. '
  + 'It is not a signature and does not show that this report was not edited.';
const uncheckable = "This answer's filings cannot be checked by digest: its record holds no SHA-256 of the "
  + "filings' documents with the SEC's injected script tag removed. The SEC adds that tag, whose address "
  + 'changes over time, to every HTML page it serves, so a digest of the page as served cannot be reproduced. '
  + verifyCommand + ' reports such filings as not checked.';
const legend = '“not recorded” marks missing filing form, quotation company or fact tag, and provenance '
  + 'in records made before it was recorded. The record also omits the choosing rule, payload text, per-call '
  + 'store fingerprints, restatements and SEC table-cell anchors. The SHA-256 column is of each document '
  + "with the SEC's injected script tag removed; the record also keeps the digest of the page as served.";

function recordWithDigests(factCanonical, passageCanonical) {
  const record = structuredClone(fixture);
  const [factBlock, passageBlock] = record.sections[0].blocks;
  const fact = factBlock.parts[1].rendered;
  const passage = passageBlock.parts[1].rendered;
  fact.accession = '0001045810-25-000002';
  fact.sec_url = 'https://www.sec.gov/Archives/edgar/data/1045810/000104581025000002/nvda.htm';

  function source(citation, served, canonical) {
    const entry = {
      accession: citation.accession, sec_url: citation.sec_url, document_sha256: served.repeat(64),
      fetched_at: null, fetched_at_basis: null, extraction_sha256: '8'.repeat(64), errors: {},
    };
    if (canonical !== undefined) entry.document_canonical_sha256 = canonical;
    return entry;
  }

  // The source array is in the opposite order from the citations.
  record.provenance = {
    v: 1, setup: { fingerprint, parts: {}, errors: {} },
    sources: [source(passage, 'e', passageCanonical), source(fact, '9', factCanonical)],
  };
  return record;
}

function csvRecords(csv) {
  const field = /"((?:[^"]|"")*)"(,|\r\n)/gy;
  const records = [];
  let row = [];
  while (field.lastIndex < csv.length) {
    const offset = field.lastIndex;
    const match = field.exec(csv);
    assert.ok(match, 'expected a quoted CSV field at offset ' + offset);
    row.push(match[1].replaceAll('""', '"'));
    if (match[2] === '\r\n') {
      records.push(row);
      row = [];
    }
  }
  assert.deepEqual(row, [], 'CSV must end with CRLF');
  return records;
}

function assertDigests(record, expected, expectedCsv = expected) {
  assert.deepEqual(lineageRows(record).map(row => row.document_sha256), expected, 'row digests');
  const [header, ...rows] = csvRecords(lineageCsv(record));
  assert.deepEqual(rows.map(row => row[header.indexOf('document_sha256')]), expectedCsv, 'CSV digests');
}

function decodeEntities(text) {
  const named = { apos: "'", quot: '"', lt: '<', gt: '>', amp: '&', middot: '·', nbsp: ' ' };
  return text.replace(/&(?:#(\d+)|#x([\da-f]+)|(apos|quot|lt|gt|amp|middot|nbsp));/gi,
    (_, decimal, hex, name) => name ? named[name.toLowerCase()]
      : String.fromCodePoint(decimal ? Number(decimal) : parseInt(hex, 16)));
}

function visible(html) {
  return decodeEntities(html.replace(/<[^>]*>/g, '')).replace(/\s+/g, ' ').trim();
}

function paragraph(html, name) {
  const paragraphs = [...html.matchAll(/<p\b([^>]*)>([\s\S]*?)<\/p>/gi)];
  const matches = paragraphs.filter(([, attrs]) => {
    const classes = /\bclass\s*=\s*(["'])(.*?)\1/i.exec(attrs);
    return classes?.[2].split(/\s+/).includes(name);
  });
  assert.equal(matches.length, 1, name);
  return matches[0];
}

function assertCheck(html, expected) {
  const check = paragraph(html, 'lineage-check')[2];
  assert.equal(visible(check), expected);
  const codes = [...check.matchAll(/<code\b[^>]*>([\s\S]*?)<\/code>/gi)];
  assert.deepEqual(codes.map(match => visible(match[1])), [verifyCommand]);
}

function filingCells(record) {
  const rows = [...renderLineage(record).matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)].slice(1);
  return rows.map(([, row]) => [...row.matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/gi)][4][1]);
}

function assertFilingDigest(cell, digest, linkLabel) {
  assert.ok(visible(cell).endsWith(linkLabel + ' · SHA-256 ' + digest.slice(0, 12)));
  const code = /<code\b([^>]*)>([^<]*)<\/code>\s*$/i.exec(cell);
  assert.ok(code, 'digest prefix in a final code span');
  assert.equal(visible(code[2]), digest.slice(0, 12));
  assert.equal(/\btitle\s*=\s*(["'])(.*?)\1/i.exec(code[1])?.[2], digest);
}

describe('CN9 canonical digest in lineage rows, CSV and HTML', () => {
  test('DELIBERATE PIN: the 40 row keys and CSV columns stay in order', () => {
    const record = recordWithDigests(factDigest, passageDigest);
    const rows = lineageRows(record);
    assert.deepEqual(rows.map(Object.keys), [columns, columns]);
    const [header, ...download] = csvRecords(lineageCsv(record));
    assert.deepEqual(header, columns);
    assert.deepEqual(download.map(row => row.length), [40, 40]);
  });

  test('each citation keeps its accession and canonical digest in exports and links to its filing in the report', () => {
    const record = recordWithDigests(factDigest, passageDigest);
    const citations = record.sections[0].blocks.map(block => block.parts[1].rendered);
    const digests = [factDigest, passageDigest];
    const fields = ['accession', 'sec_url', 'link', 'document_sha256'];
    const expected = citations.map((c, i) => [c.accession, c.sec_url, c.link ?? '', digests[i]]);
    assert.deepEqual(lineageRows(record).map(row => fields.map(name => row[name])), expected);
    const [header, ...csv] = csvRecords(lineageCsv(record));
    assert.deepEqual(csv.map(row => fields.map(name => row[header.indexOf(name)])), expected);
    const lineage = renderDocument(record).match(/<section id="lineage">([\s\S]*?)<\/section>/);
    assert.ok(lineage, 'expected the report lineage section');
    const rows = [...lineage[1].matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)].slice(1);
    assert.equal(rows.length, citations.length);
    for (const [i, citation] of citations.entries()) {
      const cells = [...rows[i][1].matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/gi)];
      assert.equal(cells.length, 6);
      const cell = cells[3][1];
      const anchors = [...cell.matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi)];
      const links = anchors.map(([, attrs, label]) => {
        const href = /\bhref\s*=\s*(["'])(.*?)\1/i.exec(attrs);
        assert.ok(href);
        return [visible(label), decodeEntities(href[2])];
      });
      const expectedLinks = [['SEC filing', citation.sec_url]];
      if (citation.kind === 'text') {
        expectedLinks.push(['open at this passage', citation.sec_url + '#:~:text=and%20may%20continue%20to%20affect%20our']);
      }
      assert.deepEqual(links, expectedLinks);
      assert.equal(visible(cell), expectedLinks.map(([label]) => label).join(' '));
    }
  });

  test('a later citation with no source cannot inherit the previous digest', () => {
    const record = recordWithDigests(factDigest, passageDigest);
    record.provenance.sources.shift(); // Only the first citation's source remains.
    assertDigests(record, [factDigest, 'not recorded']);
    const [fact, passage] = filingCells(record);
    assertFilingDigest(fact, factDigest, 'SEC filing');
    assert.ok(visible(passage).endsWith('open at this passage · SHA-256 not recorded'));
  });

  test('two citations to one filing reuse its canonical digest', () => {
    const record = recordWithDigests(factDigest, passageDigest);
    const blocks = record.sections[0].blocks;
    blocks.push(structuredClone(blocks[0]));
    assertDigests(record, [factDigest, passageDigest, factDigest]);
    assertFilingDigest(filingCells(record)[2], factDigest, 'SEC filing');
  });

  test('a computed figure uses its own accession even when its inputs cite other filings', () => {
    const record = recordWithDigests(null, null);
    const blocks = record.sections[0].blocks;
    const fact = blocks[0].parts[1].rendered;
    const [passageSource, factSource] = record.provenance.sources;
    const calc = {
      kind: 'calc', metric: 'revenue_growth', rule: 'growth', company: fact.company, unit: 'ratio',
      display: '15.0%', value: '0.1500', places: 4, period_start: fact.period_start, period_end: fact.period_end,
      accession: '0001045810-24-000003', filed: '2024-02-25',
      sec_url: 'https://www.sec.gov/Archives/edgar/data/1045810/000104581024000003/nvda.htm',
      inputs: [{ role: 'prior', metric: 'revenue', rendered: fact }, { role: 'current', metric: 'revenue',
        rendered: { ...fact, accession: passageSource.accession, sec_url: passageSource.sec_url } }],
    };
    blocks.push({ type: 'claim', parts: [{ ref: 'C-0123456789abcdef', rendered: calc }] });
    const source = { ...factSource, accession: calc.accession, sec_url: calc.sec_url,
      document_sha256: '7'.repeat(64), document_canonical_sha256: factDigest };
    record.provenance.sources.push(source);
    assertDigests(record, ['', '', factDigest]);
    assertFilingDigest(filingCells(record)[2], factDigest, 'SEC filing');
    assertCheck(renderLineage(record), checkable);
    source.document_canonical_sha256 = null;
    assertDigests(record, ['', '', '']);
    assert.doesNotMatch(filingCells(record)[2], /SHA-256/i);
    assertCheck(renderLineage(record), uncheckable);
  });

  test('null and absent canonical keys yield empty cells even with a served digest', () => {
    assertDigests(recordWithDigests(null, undefined), ['', '']);
  });

  test('DELIBERATE PIN: missing provenance, null provenance and unmatched accessions say not recorded', () => {
    const record = recordWithDigests(factDigest, passageDigest);
    for (const source of record.provenance.sources) source.accession += '-unmatched';
    for (const missing of [fixture, { ...fixture, provenance: null }, record]) {
      assertDigests(missing, ['not recorded', 'not recorded']);
      const suffixes = ['SEC filing', 'open at this passage'];
      const cells = filingCells(missing);
      assert.equal(cells.length, suffixes.length);
      for (const [i, cell] of cells.entries()) {
        assert.ok(visible(cell).endsWith(suffixes[i] + ' · SHA-256 not recorded'));
        assert.doesNotMatch(cell, /SHA-256\s*<code\b/i);
      }
    }
  });

  test('CSV guards a formula in the canonical field while the lineage row preserves it', () => {
    const record = recordWithDigests('=1+1', passageDigest);
    assertDigests(record, ['=1+1', passageDigest], ["'=1+1", passageDigest]);
  });

  test('served digests are absent throughout the CSV and the complete HTML report', () => {
    for (const record of [recordWithDigests(factDigest, passageDigest), recordWithDigests(null, undefined)]) {
      const csv = lineageCsv(record);
      const html = renderDocument(record);
      assert.ok(html.includes('lineage-check'));
      for (const { document_sha256: served } of record.provenance.sources) {
        for (const output of [csv, html]) {
          assert.ok(!output.includes(served.slice(0, 12)), 'served digest or its display prefix leaked');
        }
      }
    }
  });

  test('Filing ends with the canonical code and full title or omits the suffix for an empty cell', () => {
    const labels = ['SEC filing', 'open at this passage'];
    for (const digests of [[factDigest, null], [undefined, passageDigest.toUpperCase()]]) {
      const cells = filingCells(recordWithDigests(...digests));
      assert.equal(cells.length, digests.length);
      for (const [i, cell] of cells.entries()) {
        const digest = digests[i];
        if (digest == null) {
          assert.ok(visible(cell).endsWith(labels[i]));
          assert.doesNotMatch(cell, /SHA-256/i);
          continue;
        }
        assertFilingDigest(cell, digest, labels[i]);
      }
    }
  });
});

describe('CN10 lineage explanation and table', () => {
  test('exact checkable paragraph for all-valid and mixed rows in either order', () => {
    for (const [fact, passage] of [[factDigest, passageDigest], [factDigest, null], [null, passageDigest.toUpperCase()]]) {
      assertCheck(renderLineage(recordWithDigests(fact, passage)), checkable);
    }
  });

  test('exact no-digest paragraph for pre-S6b, null-digest and missing-provenance records', () => {
    for (const record of [recordWithDigests(undefined, undefined), recordWithDigests(null, null),
      fixture, { ...fixture, provenance: null }]) {
      assertCheck(renderLineage(record), uncheckable);
    }
  });

  test('malformed digests survive in rows and CSV but cannot add a Filing suffix or select the paragraph', () => {
    for (const invalid of [factDigest.slice(1), factDigest + '0', factDigest.slice(1) + 'g']) {
      const record = recordWithDigests(invalid, null);
      record.provenance.sources.push({ ...record.provenance.sources[0], accession: 'uncited',
        document_canonical_sha256: passageDigest });
      assertDigests(record, [invalid, '']);
      assert.doesNotMatch(filingCells(record)[0], /SHA-256/i);
      assertCheck(renderLineage(record), uncheckable);
    }
  });

  test('the complete HTML gives the exact applicable instructions and omits the obsolete wording', () => {
    for (const [record, expected] of [[recordWithDigests(factDigest, null), checkable], [fixture, uncheckable]]) {
      const html = renderDocument(record);
      assertCheck(html, expected);
      for (const text of [decodeEntities(html), visible(html)]) {
        assert.doesNotMatch(text, /\bcurl\b|SEC's own copy/i);
      }
    }
  });

  test('the legend ends with the distinction between the canonical and served digests', () => {
    for (const record of [recordWithDigests(factDigest, passageDigest), recordWithDigests(null, null), fixture]) {
      const html = renderLineage(record);
      // Inspect whole element texts so extra words after the sentence are observable.
      const elements = html.matchAll(/(?=<([a-z][\w-]*)\b[^>]*>([\s\S]*?)<\/\1\s*>)/gi);
      assert.ok([...elements].some(([, , content]) => visible(content) === legend), 'exact legend text');
    }
  });

  test('DELIBERATE PIN: a valid record with no citations has no lineage-check paragraph', () => {
    const record = { ...fixture, sections: [], outcome: 'not_found', rejected: [] };
    assert.deepEqual(lineageRows(record), []);
    const html = renderLineage(record);
    assert.doesNotMatch(html, /lineage-check|Malformed report record/);
  });

  test('DELIBERATE PIN: setup stays between the check and eleven table headings', () => {
    for (const record of [recordWithDigests(factDigest, null), fixture]) {
      const html = renderLineage(record);
      const setup = paragraph(html, 'lineage-setup');
      assert.ok(paragraph(html, 'lineage-check').index < setup.index && setup.index < html.search(/<table\b/i));
      assert.equal(visible(setup[2]), 'Setup fingerprint: ' + (record.provenance ? fingerprint : 'not recorded'));
      const codes = [...setup[2].matchAll(/<code\b[^>]*>([\s\S]*?)<\/code>/gi)];
      assert.deepEqual(codes.map(match => visible(match[1])), record.provenance ? [fingerprint] : []);
      assert.deepEqual([...html.matchAll(/<th\b[^>]*>([\s\S]*?)<\/th>/gi)].map(match => visible(match[1])), headings);
    }
  });

  test('DELIBERATE PIN: record values remain escaped in the table and setup errors', () => {
    const marker = '<em title="sample">A &lt; B</em>';
    const record = recordWithDigests(marker, passageDigest);
    record.sections[0].blocks[0].parts[0].text = marker;
    record.provenance.setup = { fingerprint: null, parts: { [marker]: null }, errors: { [marker]: marker } };
    const html = renderLineage(record);
    assert.doesNotMatch(html, /<em\b/i);
    assert.ok(visible(html.slice(html.indexOf('<table'))).includes(marker));
    assert.equal(visible(paragraph(html, 'lineage-setup')[2]), 'Setup fingerprint: not computed (' + marker + ': ' + marker + ')');
  });
});
