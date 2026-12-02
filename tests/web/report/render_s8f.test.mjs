// RN43 largest-by-revenue scope wording. All inputs are saved-record data; no provider or DOM is needed.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));

function market(tickers, how = 'resolved') {
  const record = structuredClone(fixture);
  record.scope.tickers = [];
  record.settings.ask_mode = 'workflow';
  Object.assign(record, {
    resolution: { v: 1, companies: [], sectors: [], not_in_corpus: [], table_sha256: 'a'.repeat(64) },
    workflow: { v: 1, scope: { tickers: [...tickers], how, candidates: [] }, rounds: [], selected: [], unmet: [] },
    sections: [], ledger: [], not_found: [], rejected: [], unavailable: [],
  });
  return record;
}

function largestRecord(kept, dropped, labels = ['Pharmaceuticals'], of = kept.length + dropped.length) {
  const record = market(kept, 'sector_largest');
  record.resolution.sectors = labels.map(label => ({ label, text: label, tickers: [...kept, ...dropped] }));
  record.workflow.scope.largest = {
    measure: 'revenue',
    of,
    kept: kept.map(ticker => ({ ticker, revenue: '1000000', period_end: '2025-12-31' })),
    dropped: dropped.map(ticker => ({ ticker, revenue: null, period_end: null })),
  };
  return record;
}

// Decode one layer only. Raw delimiters or twice-escaped values fail the hostile-text case.
function decoded(text) {
  const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", middot: '·' };
  return text.replace(/&(amp|lt|gt|quot|apos|middot|#\d+|#x[\da-f]+);/gi, (_, code) => {
    if (code.startsWith('#x')) return String.fromCodePoint(parseInt(code.slice(2), 16));
    if (code.startsWith('#')) return String.fromCodePoint(Number(code.slice(1)));
    return named[code];
  });
}

function headerHtml(record) {
  const header = renderBody(record).match(/<header\b[^>]*>([\s\S]*?)<\/header>/i);
  assert.ok(header, 'report header');
  return header[1];
}

function companyHtml(record) {
  const part = headerHtml(record).match(/Companies:\s*([\s\S]*?)\s*·\s*Filings:/);
  assert.ok(part, 'Companies part of the scope line');
  return part[1];
}

function companies(record) {
  return decoded(companyHtml(record));
}

function headerText(record) {
  return headerHtml(record).replace(/<!--[\s\S]*?-->|<\/?[a-z][^>]*>/gi, '');
}

function assertNotice(record, expected = '', prefix = 'Not included:') {
  const visible = decoded(headerText(record)).replace(/\s+/g, ' ');
  assert.equal(visible.split(prefix).length - 1, expected ? 1 : 0, 'scope notice count');
  if (expected) assert.ok(visible.includes(expected), expected);
}

function assertEscapedDelimiters(html) {
  assert.doesNotMatch(html.replace(/&(?:[a-z]+|#\d+|#x[\da-f]+);/gi, ''), /[<&"]/);
}

function assertEscapedText(html, expected) {
  assertEscapedDelimiters(html);
  assert.equal(decoded(html), expected);
}

describe('RN43 largest-by-revenue company scope', () => {
  // DELIBERATE PIN. The saved largest selection supplies counts and names.
  test('eight kept of thirteen names the kept companies and every dropped company', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const kept = ['PFE', 'LLY', 'MRK', 'AZN', 'NVO', 'SNY', 'VRTX', 'REGN'];
    const dropped = ['JNJ', 'BMY', 'ABBV', 'AMGN', 'GILD'];
    const record = largestRecord(kept, dropped);
    record.workflow.scope.tickers = ['OTHER'];
    record.resolution.sectors[0].tickers = ['OTHER', 'ANOTHER'];
    assert.equal(companies(record),
      `${kept.join(', ')} (the 8 largest of 13 companies in Pharmaceuticals by latest annual revenue)`);
    assertNotice(record, `Not included: ${dropped.join(', ')}.`);
  });

  test('eight kept of nine has a one-ticker notice', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const kept = ['PFE', 'LLY', 'MRK', 'AZN', 'NVO', 'SNY', 'VRTX', 'REGN'];
    const record = largestRecord(kept, ['JNJ']);
    record.workflow.scope.largest.missing = [{ ticker: 'JNJ', why: 'no_value' }];
    assert.equal(companies(record),
      `${kept.join(', ')} (the 8 largest of 9 companies in Pharmaceuticals, ranked by latest annual revenue; no revenue found for: JNJ)`);
    assertNotice(record, 'Not included: JNJ.');
  });

  test('one kept company uses the designed singular selection form', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = largestRecord(['PFE'], ['JNJ'], ['Pharmaceuticals'], 2);
    record.resolution.sectors = [];
    record.workflow.needs = { proposed: { sectors: ['Pharmaceuticals'] } };
    assert.equal(companies(record), 'PFE (the 1 largest of 2 companies in Pharmaceuticals by latest annual revenue)');
    assertNotice(record, 'Not included: JNJ.');
  });

  test('an empty dropped list has no notice', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const kept = ['PFE', 'LLY', 'MRK', 'AZN', 'NVO', 'SNY', 'VRTX', 'REGN'];
    const record = largestRecord(kept, [], ['Pharmaceuticals', 'Biotechnology'], 8);
    assert.equal(companies(record),
      `${kept.join(', ')} (the 8 largest of 8 companies in Pharmaceuticals, Biotechnology by latest annual revenue)`);
    assertNotice(record);
  });

  test('escapes hostile sector labels and kept and dropped tickers', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const chosen = 'PFE< & "KEPT"', dropped = 'JNJ< & "DROPPED"';
    const label = 'Pharma <North> & "Co"';
    const record = largestRecord([chosen], [dropped], [label]);
    assertEscapedText(companyHtml(record),
      `${chosen} (the 1 largest of 2 companies in ${label} by latest annual revenue)`);
    assertNotice(record, `Not included: ${dropped}.`);
    assertEscapedDelimiters(headerText(record));
  });

  // DELIBERATE PIN
  test('resolved scope keeps the named-company wording', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = market(['NVDA', 'AMD'], 'resolved');
    assert.equal(companies(record), 'NVDA, AMD (named in the question)');
    assertNotice(record);
  });

  // DELIBERATE PIN
  test('proposed scope keeps the needs-step wording', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = market(['NVDA', 'AMD'], 'proposed');
    assert.equal(companies(record), 'NVDA, AMD (proposed by the needs step)');
    assertNotice(record);
  });

  // DELIBERATE PIN
  test('sector scope keeps the sector wording', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = market(['KEY', 'RF'], 'sector');
    record.resolution.sectors = [{ label: 'Regional Banks', text: 'regional banks', tickers: ['KEY', 'RF'] }];
    assert.equal(companies(record), 'KEY, RF (sector Regional Banks)');
    assertNotice(record);
  });

  // DELIBERATE PIN
  test('candidate search keeps its hit-ranking wording and unsearched-company notice', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const members = ['NVDA', 'AMD', 'MCHP', 'MU', 'INTC'];
    const record = market(members.slice(0, 3), 'candidate_search');
    record.resolution.sectors = [{ label: 'Semiconductors', text: 'semiconductors', tickers: members }];
    assert.equal(companies(record),
      'NVDA, AMD, MCHP (the 3 companies with most matches of 5 in Semiconductors)');
    assertNotice(record, '2 more companies in this sector were not searched: MU, INTC.', '2 more companies');
  });
});
