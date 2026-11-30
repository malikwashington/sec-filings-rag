import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {renderReport} from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const copy = () => structuredClone(fixture);

test('record versions other than 1 render an error instead of the report', () => {
  for (const version of [0, 2, '1', null]) {
    const record = copy();
    record.record_version = version;
    const html = renderReport(record);
    assert.match(html, /error/i);
    assert.doesNotMatch(html, /215,938/);
  }
});

test('record strings, script markup, and attribute-breaking strings are escaped', () => {
  const record = copy();
  record.question = '"><img src=x onerror="question">';
  record.sections[0].blocks[0].parts[0].text = 'Revenue <script>alert("text")</script> ';
  const text = record.sections[0].blocks[1].parts[1].rendered;
  text.quote = 'Export <script>alert("quote")</script>';
  text.context = 'Context <img src=x onerror="context">';
  const fact = record.sections[0].blocks[0].parts[1].rendered;
  fact.company = 'NVDA"><img src=x onerror="company">';
  fact.sec_url = 'https://www.sec.gov/filing.htm?x="><script>alert("href")</script>';
  const html = renderReport(record);
  assert.equal(html.includes('<script>'), false);
  assert.equal(html.includes('<img src=x'), false);
  assert.match(html, /&lt;script&gt;alert\(&quot;text&quot;\)&lt;\/script&gt;/);
  assert.match(html, /&lt;script&gt;alert\(&quot;quote&quot;\)&lt;\/script&gt;/);
  assert.match(html, /&quot;&gt;&lt;img src=x onerror=&quot;question&quot;&gt;/);
  assert.match(html, /NVDA&quot;&gt;&lt;img src=x onerror=&quot;company&quot;&gt;/);
  assert.match(html, /href="https:\/\/www\.sec\.gov\/filing\.htm\?x=&quot;&gt;&lt;script&gt;alert\(&quot;href&quot;\)&lt;\/script&gt;"/);
});

test('a fact shows its display scale unit generated labels period link and cell location', () => {
  const html = renderReport(fixture);
  for (const value of ['215,938', 'millions', 'USD', 'NVDA', 'revenue', '2025-01-27', '2026-01-25',
                       '0001045810-26-000021', '2026-02-25']) {
    assert.ok(html.includes(value), value);
  }
  assert.ok(html.includes('href="https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm"'));
  assert.match(html, /block[\s\S]{0,80}\b41\b/i);
  assert.match(html, /row[\s\S]{0,80}\b3\b/i);
  assert.match(html, /position[\s\S]{0,80}\b2\b/i);
});

test('a text reference shows quote context filing block ordinal and text-fragment link', () => {
  const html = renderReport(fixture);
  const rendered = fixture.sections[0].blocks[1].parts[1].rendered;
  for (const value of [rendered.quote, rendered.context, rendered.accession, rendered.filed]) {
    assert.ok(html.includes(value), value.slice(0, 60));
  }
  assert.match(html, /block[\s\S]{0,80}\b12\b/i);
  assert.ok(html.includes(`href="${rendered.link}"`));
});

test('the question, outcome, and ok status are shown', () => {
  const html = renderReport(fixture);
  assert.ok(html.includes(fixture.question));
  assert.match(html, /\bpartial\b/);
  assert.match(html, /\bok\b/);
});

test('every not_found reason uses its exact fixed wording', () => {
  const wordings = {
    'no evidence served': 'No evidence was found for this.',
    'company not in corpus': 'That company is not in the filings available.',
    'period not covered': 'The filings in scope do not cover that period.',
    'metric not available': 'That measure is not available from these filings.',
  };
  for (const [reason, wording] of Object.entries(wordings)) {
    const record = copy();
    record.not_found = [{reason, subject: 'NVDA', wording: 'untrusted wording'}];
    const html = renderReport(record);
    assert.ok(html.includes(wording), reason);
    assert.equal(html.includes('untrusted wording'), false);
  }
});

test('not_found uses fixed wording and rejected claims are counted exactly', () => {
  const html = renderReport(fixture);
  assert.ok(html.includes('The filings in scope do not cover that period.'));
  assert.match(html, /rejected[^\n]*\b1\b/i);
  assert.equal(html.includes('Revenue was 215.9 billion'), false);
});

test('tool calls render in ledger order with their arguments', () => {
  const html = renderReport(fixture);
  const first = html.indexOf('call-001');
  const second = html.indexOf('call-002');
  assert.ok(first >= 0 && second > first);
  assert.ok(html.indexOf('get_facts', first) < second);
  assert.ok(html.includes('search_text', second));
  for (const argument of ['export control restrictions', '2026-01-25', 'NVDA', 'revenue',
                          'F-ae489bc72e80a651', 'S-0001045810-26-000021/12@36899-37199']) {
    assert.ok(html.includes(argument), argument);
  }
});

test('the renderer source uses no network, Node-only module, or browser global', () => {
  const source = readFileSync(new URL('../../../web/report/render.mjs', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /\b(?:import|require|fetch|XMLHttpRequest|WebSocket|process|window|document|globalThis|console)\b/);
  assert.doesNotMatch(source, /node:/);
});

test('a failed record shows its status and failure and no ok-report content', () => {
  const record = copy();
  Object.assign(record, {status: 'failed', failure: 'provider_error', outcome: null,
                         sections: [], rejected: [], not_found: []});
  const html = renderReport(record);
  assert.match(html, /failed/);
  assert.match(html, /provider_error/);
  assert.equal(html.includes('215,938'), false);
  assert.equal(html.includes('The filings in scope do not cover that period.'), false);
});
