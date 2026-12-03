import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {renderDocument, renderReport} from '../../../web/report/render.mjs';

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

test('a Summary text citation leads to its passage and position in the six-column lineage', () => {
  const html = renderDocument(fixture);
  const summary = html.match(/<h2\b[^>]*>Summary<\/h2>(.*?)<\/section>/s)?.[1];
  assert.ok(summary);
  assert.match(summary, /The company describes its exposure: <sup><a href="#L2">\[2\]<\/a><\/sup>/);
  assert.doesNotMatch(summary, /<blockquote|<details|Export control restrictions/);

  const row = html.match(/<tr id="L2"[^>]*>(.*?)<\/tr>/s)?.[1];
  assert.ok(row);
  const cells = [...row.matchAll(/<td\b[^>]*>(.*?)<\/td>/gs)].map(match => match[1]);
  const {quote, sec_url} = fixture.sections[0].blocks[1].parts[1].rendered;
  const passage = sec_url + '#:~:text=and%20may%20continue%20to%20affect%20our';
  assert.deepEqual(cells.map(cell => cell.replace(/<[^>]*>/g, '')), [
    '2', 'The company describes its exposure: [2]', 'NVDA', 'SEC filing open at this passage',
    'Block 12 · chars 36899–37199', quote.slice(0, 160),
  ]);
  assert.ok(cells[3].includes(`href="${sec_url}"`));
  assert.ok(cells[3].includes(`href="${passage}"`));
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
  const tool = html.indexOf('get_facts', first);
  assert.ok(tool >= 0 && tool < second);
  assert.ok(html.includes('search_text', second));
  for (const argument of ['export control restrictions', '2026-01-25', 'NVDA', 'revenue',
                          'F-ae489bc72e80a651', 'S-0001045810-26-000021/12@36899-37199']) {
    assert.ok(html.includes(argument), argument);
  }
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

// ---- Added after the suite review: assertions tied to the element they are about. ----

const HOSTILE = '"><script>alert(1)</script><img src=x onerror=alert(2)>';

// A record that holds one claim citing one fact and nothing else that could show the same words.
function onlyTheFact(change = () => {}) {
  const record = copy();
  record.question = 'Q';
  record.ledger = [];
  record.rejected = [];
  record.not_found = [];
  const claim = record.sections[0].blocks[0];
  record.sections = [{kind: 'figures', blocks: [claim]}];
  claim.parts[0].text = 'Before ';
  claim.parts[2].text = ' after';
  Object.assign(claim.parts[1].rendered, {
    display: '7,654', scale: 'thousands', unit: 'XTS', company: 'ZZCO', metric: 'net_widgets',
    period_start: '1999-02-03', period_end: '1999-12-30', value: '7654000',
    sec_url: 'https://www.sec.gov/Archives/edgar/data/1/only-the-fact.htm',
    location: {block: 941, row: 773, position: 652},
  });
  change(claim.parts[1].rendered, record);
  return record;
}

function onlyTheText(change = () => {}) {
  const record = copy();
  record.question = 'Q';
  record.ledger = [];
  record.rejected = [];
  record.not_found = [];
  const claim = record.sections[0].blocks[1];
  record.sections = [{kind: 'discussion', blocks: [claim]}];
  claim.parts[0].text = 'Before ';
  Object.assign(claim.parts[1].rendered, {
    quote: 'QUOTED WORDS ALONE', context: 'A passage that surrounds without repeating.',
    accession: '0009999999-99-999999', filed: '1999-04-05', block: 8123,
    sec_url: 'https://www.sec.gov/Archives/edgar/data/1/only-the-text.htm',
    link: 'https://www.sec.gov/Archives/edgar/data/1/only-the-text.htm#:~:text=QUOTED,ALONE',
  });
  change(claim.parts[1].rendered, record);
  return record;
}

test('a figure carries its own display, scale, unit, company, metric, period, link and location', () => {
  const html = renderReport(onlyTheFact());
  for (const value of ['7,654', 'thousands', 'XTS', 'ZZCO', 'net_widgets', '1999-02-03', '1999-12-30',
                       '941', '773', '652']) {
    assert.ok(html.includes(value), value);
  }
  assert.ok(html.includes('href="https://www.sec.gov/Archives/edgar/data/1/only-the-fact.htm"'));
  // Each label follows the record: change one and only that one changes.
  for (const [key, shown] of [['company', 'QQCO'], ['metric', 'gross_gadgets'], ['unit', 'XAU'],
                              ['period_end', '1998-11-29'], ['period_start', '1997-01-02'],
                              ['display', '1,234'], ['scale', 'billions']]) {
    const changed = renderReport(onlyTheFact((fact) => { fact[key] = shown; }));
    assert.ok(changed.includes(shown), key);
    assert.notEqual(changed, html, key);
  }
});

test('a figure with no location shows none, and one with a location shows all three numbers', () => {
  const without = renderReport(onlyTheFact((fact) => { fact.location = null; }));
  for (const value of ['941', '773', '652']) {
    assert.equal(without.includes(value), false, value);
  }
  assert.ok(without.includes('7,654'));
  const moved = renderReport(onlyTheFact((fact) => { fact.location = {block: 5551, row: 6662, position: 7773}; }));
  for (const value of ['5551', '6662', '7773']) {
    assert.ok(moved.includes(value), value);
  }
});

test('a company claim previews the quote and shows the full passage without repeating it in the disclosure', () => {
  const quote = 'QUOTED WORDS ALONE';
  for (const context of ['A passage that surrounds without repeating.', `Lead in. ${quote}. Lead out.`]) {
    const record = onlyTheText(text => { text.context = context; });
    record.workflow = {scope: {tickers: ['NVDA'], how: 'given'}, rounds: []};
    const html = renderDocument(record);
    const company = html.match(/<h2\b[^>]*>NVDA<\/h2>(.*?)<\/section>/s)?.[1];
    assert.ok(company);
    const claim = company.match(/<div class="claim">(.*?)<\/div>/s)?.[1];
    assert.ok(claim);
    const paragraphs = context.includes(quote) ? [context] : [quote, context];
    assert.ok(claim.includes('<p>Before <sup><a href="#L1">[1]</a></sup></p>'));
    assert.ok(claim.includes(`<blockquote class="quote-preview">${quote}</blockquote>`));
    assert.ok(claim.includes('<details><summary>Show full passage</summary>'
      + paragraphs.map(text => `<p>${text}</p>`).join('') + '</details>'));
    assert.ok(claim.includes('<p class="claim-source">10-K · filed 1999-04-05 · '
      + '<a href="https://www.sec.gov/Archives/edgar/data/1/only-the-text.htm">Open in SEC filing ↗</a></p>'));
  }
});

test('references are rendered in place, in the order of the claim parts and of the claims', () => {
  const record = copy();
  record.ledger = [];
  const [first, second] = record.sections[0].blocks;
  first.parts[0].text = 'ALPHA-BEFORE ';
  first.parts[2].text = ' OMEGA-AFTER';
  first.parts[1].rendered.display = '9,876';
  second.parts[0].text = 'SECOND-CLAIM ';
  second.parts[1].rendered.quote = 'QUOTED IN SECOND';
  second.parts[1].rendered.context = 'Passage of the second claim.';
  record.sections = [{kind: 'summary', blocks: [first]}, {kind: 'discussion', blocks: [second]}];
  const html = renderReport(record);
  const positions = ['ALPHA-BEFORE', '9,876', 'OMEGA-AFTER', 'SECOND-CLAIM', 'QUOTED IN SECOND']
    .map((value) => html.indexOf(value));
  assert.ok(positions.every((position) => position >= 0), String(positions));
  assert.deepEqual([...positions].sort((a, b) => a - b), positions);

  record.sections.reverse();
  const reversed = renderReport(record);
  assert.ok(reversed.indexOf('SECOND-CLAIM') < reversed.indexOf('ALPHA-BEFORE'));
});

test('the rejected count is the number of rejected claims', () => {
  const base = onlyTheFact();
  const withCount = (count) => {
    const record = structuredClone(base);
    record.rejected = Array.from({length: count}, (_, block) => (
      {section: 0, block, reason: 'no_reference', parts: [{text: 'REJECTED-TEXT'}]}));
    return renderReport(record);
  };
  for (const value of ['37', '58']) {
    assert.equal(withCount(0).includes(value), false, value);
  }
  assert.ok(withCount(37).includes('37'));
  assert.equal(withCount(37).includes('58'), false);
  assert.ok(withCount(58).includes('58'));
  assert.equal(withCount(58).includes('37'), false);
  assert.equal(withCount(58).includes('REJECTED-TEXT'), false);
});

test('tool calls are shown in sequence order whatever their order in the record', () => {
  const record = copy();
  record.ledger.reverse();
  const html = renderReport(record);
  const first = html.indexOf('call-001');
  const second = html.indexOf('call-002');
  assert.ok(first >= 0 && second > first);
  const facts = html.indexOf('get_facts', first);
  assert.ok(facts >= 0 && facts < second);
  assert.ok(html.indexOf('search_text', second) > second);
});

test('every string of the record is escaped, the audit trail included', () => {
  const record = copy();
  const fact = record.sections[0].blocks[0].parts[1].rendered;
  const text = record.sections[0].blocks[1].parts[1].rendered;
  Object.assign(fact, {display: HOSTILE, scale: HOSTILE, unit: HOSTILE, company: HOSTILE, metric: HOSTILE,
                       period_start: HOSTILE, period_end: HOSTILE,
                       location: {block: HOSTILE, row: HOSTILE, position: HOSTILE}});
  Object.assign(text, {quote: HOSTILE, context: HOSTILE, accession: HOSTILE, filed: HOSTILE, block: HOSTILE,
                       link: `https://www.sec.gov/x.htm#:~:text=${HOSTILE}`});
  record.question = HOSTILE;
  record.outcome = HOSTILE;
  record.not_found = [{reason: HOSTILE, subject: HOSTILE, wording: HOSTILE},
                      {reason: 'period not covered', subject: HOSTILE, wording: HOSTILE}];
  record.ledger[0] = {...record.ledger[0], call_id: HOSTILE, tool: HOSTILE, disposition: HOSTILE,
                      handles: [HOSTILE], arguments: {tickers: [HOSTILE], [HOSTILE]: HOSTILE}};
  record.ledger[1].arguments.query = HOSTILE;
  const failed = Object.assign(copy(), {status: 'failed', failure: HOSTILE, outcome: null, question: HOSTILE,
                                        sections: [], rejected: [], not_found: []});
  failed.ledger[1].arguments.query = HOSTILE;
  for (const html of [renderReport(record), renderReport(failed),
                      renderReport({...copy(), record_version: HOSTILE})]) {
    assert.equal(/<script/i.test(html), false);
    assert.equal(/<img/i.test(html), false);
    // No tag gained an attribute: outside quoted attribute values no tag mentions onerror.
    for (const [tag] of html.matchAll(/<[^>]*>/g)) {
      assert.equal(/onerror/i.test(tag.replace(/"[^"]*"|'[^']*'/g, '""')), false, tag.slice(0, 80));
    }
  }
  assert.ok(renderReport(record).includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
});

test('a section is titled by its kind, never by words from the record', () => {
  const titled = (kind) => {
    const record = onlyTheFact();
    record.sections[0].kind = kind;
    return renderReport(record);
  };
  const pages = ['summary', 'figures', 'discussion', 'comparison'].map(titled);
  assert.equal(new Set(pages).size, 4);
  for (const page of pages) {
    assert.ok(page.includes('7,654'));
  }
});
