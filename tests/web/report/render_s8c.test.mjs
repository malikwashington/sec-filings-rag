// S8c report contracts. All inputs are saved-record data. No provider or DOM is needed.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import vm from 'node:vm';
import { lineageCsv, lineageRows, renderBody, renderDocument, renderLineage, renderReport } from '../../../web/report/render.mjs';

const sourceUrl = new URL('../../../web/report/render.mjs', import.meta.url);
const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));
const partial = 'Part of the question was not answered for this company from the filings searched.';

function market(tickers) {
  const record = structuredClone(fixture);
  record.scope.tickers = [];
  record.settings.ask_mode = 'workflow';
  Object.assign(record, {
    workflow: { v: 1, scope: { tickers, how: 'resolved', candidates: [] }, rounds: [], selected: [], unmet: [] },
    sections: [], ledger: [], not_found: [], rejected: [], unavailable: [],
  });
  return record;
}

// Decode one layer only. A raw delimiter or a twice-escaped value fails the hostile-text cases.
function decoded(text) {
  const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", middot: '·' };
  return text.replace(/&(amp|lt|gt|quot|apos|middot|#\d+|#x[\da-f]+);/gi, (_, code) => {
    if (code.startsWith('#x')) return String.fromCodePoint(parseInt(code.slice(2), 16));
    if (code.startsWith('#')) return String.fromCodePoint(Number(code.slice(1)));
    return named[code];
  });
}

function assertEscapedText(html, expected) {
  assert.doesNotMatch(html.replace(/&(?:[a-z]+|#\d+|#x[\da-f]+);/gi, ''), /[<&"]/);
  assert.equal(decoded(html), expected);
}

function passageRecord() {
  const record = market(['KEY', 'RF', 'AMD', 'MU', 'INTC', 'FSLR', 'MPWR']);
  record.resolution = { companies: [{ ticker: 'RF', name: 'Regions Financial' }] };
  const rounds = [1, 2].map(n => ({ n, actions: [], judged: [] }));
  record.workflow.rounds = rounds;
  function action(n, ticker, need, tool, handles) {
    const sequence = record.ledger.length + 1;
    const args = tool === 'get_facts' ? { tickers: [ticker], metric: 'revenue', span: 'year' }
      : { tickers: [ticker], query: 'exposure', k: 20, chars: 300 };
    record.ledger.push({ ...fixture.ledger[1], sequence, call_id: 'call-' + sequence,
      tool, arguments: args, handles, matched: false });
    rounds[n - 1].actions.push({ sequence, tool, need, arguments: args });
    return sequence;
  }
  function search(n, ticker, model, reason, grades) {
    const accession = { KEY: '0000091576', RF: '0001281761', AMD: '0000002488', MU: '0000723125',
      INTC: '0000050863', FSLR: '0001274494', MPWR: '0001280452' }[ticker];
    const handles = grades.map((_, i) => `S-${accession}-26-000001/${n * 10 + i}@0-300`);
    if (ticker === 'RF' && n === 1) handles[0] = fixture.sections[0].blocks[1].parts[1].ref;
    const sequence = action(n, ticker, 'n1', 'search_text', handles);
    rounds[n - 1].judged.push({ ticker, sequence, batch: 1, model, rubric: 'judge-1',
      status: grades[0] === 'unscored' ? 'unscored' : 'scored', reason,
      grades: grades.map((grade, i) => ({ handle: handles[i], grade })) });
  }
  // Candidate discovery has no need. Neither discovery nor a fact is a gathered passage for KEY.
  action(1, 'KEY', null, 'search_text', ['S-0000091576-26-000001/1@0-300']);
  action(1, 'KEY', 'n2', 'get_facts', ['F-ae489bc72e80a651']);
  search(1, 'KEY', 'none', null, ['unscored', 'unscored']);
  search(2, 'KEY', 'none', 'bounds', ['unscored']);
  search(1, 'RF', 'none', null, ['unscored']);
  search(2, 'RF', 'none', null, ['unscored']);
  search(1, 'AMD', 'none', null, ['unscored']);
  search(2, 'AMD', 'stand-in', 'invalid judge ranking', ['unscored', 'unscored']);
  search(1, 'MU', 'stand-in', null, ['answers', 'part', 'related', 'not relevant']);
  search(2, 'MU', 'stand-in', 'bounds', ['unscored']);
  search(1, 'INTC', 'stand-in', null, ['not relevant', 'not relevant']);
  search(1, 'FSLR', 'stand-in', 'invalid judge ranking', ['unscored']);
  search(2, 'FSLR', 'none', null, ['unscored']);
  search(1, 'MPWR', 'stand-in', 'invalid judge ranking', ['unscored']);
  search(2, 'MPWR', 'stand-in', null, ['part', 'related']);
  const cited = quoteRecord('RF');
  record.sections = cited.sections;
  const selection = cited.ledger[0];
  const sequence = record.ledger.length + 1;
  record.ledger.push({ ...selection, sequence, call_id: 'call-' + sequence });
  record.workflow.selected = [{ ticker: 'RF', sequence, handles: selection.handles }];
  return record;
}

function sectionContents(html, heading) {
  const sections = [...html.matchAll(/<section\b[^>]*>\s*<h2\b[^>]*>(.*?)<\/h2>(.*?)<\/section>/gs)];
  const matches = sections.filter(match => decoded(match[1]) === heading);
  assert.equal(matches.length, 1, 'one section headed ' + heading);
  return matches[0][2];
}

function passageCount(section) {
  const count = section.match(/^\s*<p class="passage-count">([^<]*)<\/p>/);
  assert.ok(count, 'passage count directly below the company heading');
  return decoded(count[1]);
}

describe('RN37 company passage counts', () => {
  for (const [name, ticker, expected] of [
    ['bounds in the second round wins even over all models none', 'KEY',
      "3 passages gathered, relevance not judged (the judge's cost or time bound was reached)"],
    ['mixed models and no bounds for this company', 'AMD',
      "3 passages gathered, relevance not judged (the judge's reply could not be read)"],
    ['one scored batch keeps both RN36 counts', 'MU', '5 passages gathered, 3 judged relevant'],
    ['a scored batch with only irrelevant passages', 'INTC', '2 passages gathered, 0 judged relevant'],
    ['a configured judge first and no judge last', 'FSLR',
      "2 passages gathered, relevance not judged (the judge's reply could not be read)"],
    ['only the refetch is scored', 'MPWR', '3 passages gathered, 2 judged relevant'],
  ]) {
    test(name, () => {
      const section = sectionContents(renderDocument(passageRecord()), ticker);
      assert.equal(passageCount(section), expected);
    });
  }

  test('the no-judge count appears above the cited company claim', () => {
    const record = passageRecord();
    const section = sectionContents(renderDocument(record), 'Regions Financial (RF)');
    assert.equal(passageCount(section), '2 passages gathered, relevance not judged (no judge was configured)');
    const { quote, context } = record.sections[0].blocks[0].parts[1].rendered;
    assert.match(section, /<p>The company describes its exposure: <sup><a href="#L1">\[1\]<\/a><\/sup><\/p>/);
    assert.equal(decoded(section.match(/<blockquote\b[^>]*>(.*?)<\/blockquote>/s)[1]), quote);
    assert.equal(decoded(section.match(/<details><summary>Show full passage<\/summary><p>(.*?)<\/p><\/details>/s)[1]), context);
    assert.match(section, /<p class="claim-source">10-K · filed 2026-02-25 · <a href="https:\/\/www\.sec\.gov\/[^"]+">Open in SEC filing ↗<\/a>/);
  });

  test('a configured judge hitting a bound takes precedence over an unreadable reply', () => {
    const record = passageRecord();
    const first = record.workflow.rounds[0].judged.find(batch => batch.ticker === 'AMD');
    Object.assign(first, { model: 'stand-in', reason: 'bounds' });
    const section = sectionContents(renderDocument(record), 'AMD');
    assert.equal(passageCount(section), "3 passages gathered, relevance not judged (the judge's cost or time bound was reached)");
  });
});

function stopAt(step, cause, detail, answer_sent) {
  const tool = { candidates: 'search_text', gather: 'search_text', judge: null, select: 'select_evidence' }[step];
  return { step, cause, detail, answer_sent, tool,
    sequence: 7, calls: 12, chars: 171204, limits: { max_tool_calls: 13, max_result_chars: 250000 } };
}

const usedEvidence = 'The answer uses what was gathered before the stop.';
const noAnswer = 'No answering request was made.';

function stopText(html) {
  const paragraph = /<p class="workflow-stop">([\s\S]*?)<\/p>/g;
  const matches = [...html.matchAll(paragraph)];
  assert.equal(matches.length, 1, 'one workflow-stop paragraph');
  assert.match(html.slice(0, matches[0].index), /<\/header>\s*$/i, 'immediately follows the report header');
  return matches[0][1];
}

describe('RN38 workflow stop', () => {
  for (const [step, cause, detail, sent] of [
    ['gather', 'max_tool_calls', 'The tool-call budget (13) leaves no slot for this call and one selection per company.', true],
    ['gather', 'max_result_chars', 'The character budget (250000) leaves no room for this call and one selection per company.', true],
    ['gather', 'server_stop', 'The tool server stopped serving this question.', true],
    ['select', 'tool_error', 'select_evidence failed: refused.', true],
    ['candidates', 'tool_error', 'The candidate search failed: bad_arguments.', true],
    ['candidates', 'tool_error', 'The candidate search failed: bad_arguments.', false],
    ['candidates', 'no_companies', 'No company matched the question.', false],
    ['judge', 'cost_usd', "The judge's cost bound ($1.25) was reached.", true],
    ['judge', 'seconds', 'The 90-second bound was reached.', true],
  ]) {
    test(`DELIBERATE PIN ${cause} at ${step}, answer_sent ${sent}`, () => {
      const record = cause === 'no_companies' ? market([]) : market(['KEY']);
      if (cause === 'no_companies') {
        record.workflow.scope.how = 'candidate_search';
        record.workflow.stopped = 'no_companies';
        record.outcome = 'not_found';
      }
      record.workflow.stop = stopAt(step, cause, detail, sent);
      assert.equal(decoded(stopText(renderBody(record))), `The workflow stopped early, at ${step}: ${detail} ${sent ? usedEvidence : noAnswer}`);
    });
  }

  test('DELIBERATE PIN empty scope still uses the recorded answer_sent flag', () => {
    const record = market([]);
    record.workflow.stop = stopAt('candidates', 'tool_error', 'The candidate search failed: bad_arguments.', true);
    assert.ok(decoded(stopText(renderBody(record))).endsWith(' ' + usedEvidence));
  });

  test('DELIBERATE PIN the stopped report keeps the saved answer and its citation after the notice', () => {
    const record = quoteRecord();
    record.workflow.stop = stopAt('judge', 'seconds', 'The 90-second bound was reached.', true);
    const html = renderBody(record);
    const notice = stopText(html);
    const after = html.slice(html.indexOf(notice) + notice.length);
    const answerSection = savedQuoteSection(after, record);
    assert.match(answerSection, /href=["']#L1["'][^>]*>\[1\]<\/a>/);
  });

  test('DELIBERATE PIN escapes both the recorded step and detail', () => {
    const record = market(['KEY']);
    const step = 'gather< & "step"', detail = 'search_text failed: < & "detail".';
    record.workflow.stop = { ...stopAt('gather', 'tool_error', detail, true), step };
    assertEscapedText(stopText(renderBody(record)), `The workflow stopped early, at ${step}: ${detail} ${usedEvidence}`);
  });

  test('DELIBERATE PIN null and absent stop omit the paragraph', () => {
    const record = market(['KEY']);
    for (const input of [fixture, record, { ...record, workflow: { ...record.workflow, stop: null } },
      { ...record, workflow: null }]) {
      const html = renderBody(input);
      assert.match(html, /<\/header>/);
      assert.doesNotMatch(html, /workflow-stop|The workflow stopped early/);
    }
  });
});

function quoteRecord(ticker = 'KEY') {
  const record = market([ticker]);
  const quote = structuredClone(fixture.sections[0].blocks[1]);
  quote.parts[1].rendered.company = ticker;
  record.sections = [{ kind: 'discussion', blocks: [quote] }];
  const ref = quote.parts[1].ref;
  record.ledger = [{ ...fixture.ledger[1], tool: 'select_evidence', arguments: { handles: [ref] }, handles: [ref] }];
  record.workflow.selected = [{ ticker, sequence: record.ledger[0].sequence, handles: [ref] }];
  return record;
}

function savedQuoteSection(html, record) {
  const quotes = [...html.matchAll(/<blockquote\b[^>]*>([\s\S]*?)<\/blockquote>/gi)];
  const quote = quotes.find(match => decoded(match[1].replace(/<[^>]+>/g, ''))
    === record.sections[0].blocks[0].parts[1].rendered.quote);
  assert.ok(quote, 'saved quotation is visible in the answer');
  return html.slice(html.lastIndexOf('<section', quote.index), html.indexOf('</section>', quote.index));
}

function assertCompanies(record, expected) {
  assert.deepEqual(lineageRows(record).map(row => row.company), expected, 'lineageRows');
  const table = renderLineage(record);
  const headings = [...table.matchAll(/<th\b[^>]*>(.*?)<\/th>/gs)].map(match => match[1]);
  const column = headings.indexOf('Company');
  assert.ok(column >= 0, 'lineage table has a Company column');
  const rows = table.match(/<tbody\b[^>]*>(.*?)<\/tbody>/s)[1];
  const companies = [...rows.matchAll(/<tr\b[^>]*>(.*?)<\/tr>/gs)].map(row =>
    [...row[1].matchAll(/<td\b[^>]*>(.*?)<\/td>/gs)][column][1]);
  assert.deepEqual(companies.map(cell => decoded(cell.replace(/<[^>]+>/g, ''))), expected, 'lineage table');
  // These fixtures have no embedded line breaks. Commas and doubled quotes occur inside CSV cells.
  const [header, ...rowsCsv] = lineageCsv(record).trimEnd().split('\r\n').map(line =>
    [...line.matchAll(/(?:^|,)"((?:[^"]|"")*)"/g)].map(match => match[1].replaceAll('""', '"')));
  const csvColumn = header.indexOf('company');
  assert.ok(csvColumn >= 0, 'lineage CSV has a company column');
  assert.deepEqual(rowsCsv.map(row => row[csvColumn]), expected, 'lineage CSV');
}

describe('RN39 quotation company', () => {
  test('empty request scope shows the rendered ticker in rows, table and CSV', () => {
    assertCompanies(quoteRecord(), ['KEY']);
  });

  for (const mode of ['workflow', 'loop']) {
    test(`quotation company takes precedence over a single request ticker in ${mode} mode`, () => {
      const record = quoteRecord('RF');
      record.scope.tickers = ['KEY'];
      record.settings.ask_mode = mode;
      if (mode === 'loop') {
        record.workflow = null;
        record.ledger = [structuredClone(fixture.ledger[1])];
      } else {
        record.workflow.scope = { how: 'given', tickers: ['KEY'], candidates: [] };
      }
      assertCompanies(record, ['RF']);
    });
  }

  test('a quotation cannot supply the fallback company for another quotation from the same filing', () => {
    const record = quoteRecord();
    const second = structuredClone(record.sections[0].blocks[0]);
    const part = second.parts[1];
    delete part.rendered.company;
    part.rendered.block += 1;
    part.ref = part.ref.replace('/12@', '/' + part.rendered.block + '@');
    record.sections[0].blocks.push(second);
    record.ledger[0].handles.push(part.ref);
    record.ledger[0].arguments.handles.push(part.ref);
    record.workflow.selected[0].handles.push(part.ref);
    assertCompanies(record, ['KEY', 'not recorded']);
  });

  test('a quotation and fact from the same filing keep their own tickers in workflow lineage', () => {
    const record = quoteRecord();
    record.workflow.scope.tickers = ['GOOG', 'GOOGL'];
    record.workflow.selected[0].ticker = 'GOOG';
    record.sections[0].blocks[0].parts[1].rendered.company = 'GOOG';
    const fact = structuredClone(fixture.sections[0].blocks[0]);
    fact.parts[1].rendered.company = 'GOOGL';
    record.sections[0].blocks.push(fact);
    record.ledger.push({ ...fixture.ledger[0], arguments: { tickers: ['GOOGL'], metric: 'revenue', span: 'year' } });
    assertCompanies(record, ['GOOG', 'GOOGL']);
  });

  test('DELIBERATE PIN missing or unusable quotation company keeps the legacy fallbacks and fact company', () => {
    const record = quoteRecord();
    const quote = record.sections[0].blocks[0].parts[1].rendered;
    delete quote.company;
    assertCompanies(record, ['not recorded']);
    record.scope.tickers = ['KEY'];
    quote.company = '';
    assertCompanies(record, ['KEY (from the scope)']);
    quote.company = 7;
    record.sections[0].blocks.push(structuredClone(fixture.sections[0].blocks[0]));
    record.ledger.push(structuredClone(fixture.ledger[0]));
    assertCompanies(record, ['NVDA', 'NVDA']);
  });

  test('DELIBERATE PIN a fact from another filing cannot supply a quotation company', () => {
    const record = quoteRecord();
    delete record.sections[0].blocks[0].parts[1].rendered.company;
    const fact = structuredClone(fixture.sections[0].blocks[0]);
    fact.parts[1].rendered.accession = '0001045810-25-000001';
    record.sections[0].blocks.push(fact);
    record.ledger.push(structuredClone(fixture.ledger[0]));
    assertCompanies(record, ['not recorded', 'NVDA']);
    record.scope.tickers = ['KEY'];
    assertCompanies(record, ['KEY (from the scope)', 'NVDA']);
  });
});

function notFoundItems(html) {
  const list = html.match(/<h[1-6]\b[^>]*>Not found<\/h[1-6]>\s*<ul\b[^>]*>(.*?)<\/ul>/s);
  assert.ok(list, 'Not found list');
  return [...list[1].matchAll(/<li\b[^>]*>(.*?)<\/li>/gs)].map(match => match[1]);
}

describe('RN40 cited not-found wording', () => {
  test('lists the cited company’s partial wording and shows the unmet topic under the uncited company', () => {
    const record = quoteRecord();
    record.workflow.scope.tickers.push('RF');
    const need = 'credit losses';
    record.not_found = [
      { reason: 'no evidence served', subject: 'KEY', wording: partial, cited: true },
      { reason: 'no evidence served', subject: 'RF', wording: 'Unused wording.', need },
    ];
    record.workflow.unmet = [{ need: 'n2', ticker: 'RF', topic: need, metric: null }];
    const html = renderDocument(record);
    const gap = 'No evidence was found for this. ' + need;
    const expected = ['KEY: ' + partial, 'RF: ' + gap];
    assert.deepEqual(notFoundItems(html).map(decoded), expected);
    assert.deepEqual(notFoundItems(renderReport(record)).map(decoded), expected);
    const key = sectionContents(html, 'KEY');
    const rf = sectionContents(html, 'RF');
    const preview = key.match(/<blockquote\b[^>]*>(.*?)<\/blockquote>/s);
    assert.ok(preview, 'KEY retains its cited quotation');
    assert.equal(decoded(preview[1]), record.sections[0].blocks[0].parts[1].rendered.quote);
    assert.ok(!key.includes(need), 'the unmet RF topic stays out of the KEY section');
    assert.ok(rf.includes('<li>' + gap + '</li>'));
  });

  test('escapes the cited item’s own wording and subject', () => {
    const record = market([]);
    const subject = 'RF< & "A"', wording = 'The <gap> & "details" are missing.';
    record.not_found = [{ reason: 'period not covered', subject, wording, cited: true }];
    for (const render of [renderBody, renderReport]) {
      const items = notFoundItems(render(record));
      assert.equal(items.length, 1);
      assertEscapedText(items[0], subject + ': ' + wording);
    }
  });

  test('DELIBERATE PIN absent and false cited flags keep the fixed wording', () => {
    const record = market(['KEY']);
    record.not_found = [
      { subject: 'KEY', reason: 'no evidence served', wording: partial },
      { subject: 'RF', reason: 'period not covered', wording: 'Different wording.', cited: false },
    ];
    for (const render of [renderBody, renderReport]) {
      assert.deepEqual(notFoundItems(render(record)).map(decoded), [
        'KEY: No evidence was found for this.', 'RF: The filings in scope do not cover that period.',
      ]);
    }
  });
});

describe('renderer runtime', () => {
  test('renders the full report with standard JavaScript built-ins and no imports', () => {
    const source = readFileSync(sourceUrl, 'utf8');
    assert.doesNotMatch(source, /^\s*import\b|\bimport\s*\(|\brequire\s*\(/m);
    const local = source.replace(/^export\s+(?=(?:async\s+)?function|const|let|class)/gm, '')
      .replace(/^export\s*\{[^}]*\};?\s*$/gm, '');
    const quote = quoteRecord();
    quote.workflow.stop = stopAt('judge', 'seconds', 'The 90-second bound was reached.', true);
    quote.not_found = [{ subject: 'KEY', reason: 'no evidence served', wording: partial, cited: true }];
    const records = [passageRecord(), quote, fixture];
    const expected = records.map(record => renderDocument(record));
    const expression = '(() => { "use strict";\n' + local + '\nreturn ' + JSON.stringify(records)
      + '.map(record => renderDocument(record)); })()';
    const reports = Array.from(vm.runInNewContext(expression));
    assert.deepEqual(reports, expected);
    for (const html of reports) assert.match(html, /<article\b[^>]*>\s*<header>/);
    assert.match(sectionContents(reports[2], 'Summary'), />\$215\.9B<\/a>/);
  });
});
