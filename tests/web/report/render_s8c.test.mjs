// S8c report contracts. All inputs are saved-record data. No provider or DOM is needed.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import vm from 'node:vm';
import { lineageRows, renderBody, renderLineage, renderReport } from '../../../web/report/render.mjs';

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
  const record = market(['KEY', 'RF', 'AMD', 'MU']);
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
    // One more served passage than grades (e.g. the judge candidate cap).
    const accession = { KEY: '0000091576', RF: '0001281761', AMD: '0000002488', MU: '0000723125' }[ticker];
    const handles = Array.from({ length: grades.length + 1 }, (_, i) => `S-${accession}-26-000001/${n * 10 + i}@0-300`);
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
  return record;
}

function companyHeading(record, ticker) {
  const titles = [...renderBody(record).matchAll(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi)]
    .map(match => decoded(match[2].replace(/<[^>]+>/g, '')));
  const matches = titles.filter(title => title.startsWith(ticker + ' · '));
  assert.equal(matches.length, 1, 'one passage heading for ' + ticker);
  return matches[0];
}

describe('RN37 passage headings', () => {
  for (const [name, ticker, suffix] of [
    ['bounds in the second round wins even over all models none', 'KEY',
      "5 passages gathered, relevance not judged (the judge's cost or time bound was reached)"],
    ['all models none for this company', 'RF', '4 passages gathered, relevance not judged (no judge was configured)'],
    ['mixed models and no bounds for this company', 'AMD',
      "5 passages gathered, relevance not judged (the judge's reply could not be read)"],
    ['DELIBERATE PIN one scored batch keeps both RN36 counts', 'MU', '7 passages gathered, 3 judged relevant'],
  ]) {
    test(name, () => assert.equal(companyHeading(passageRecord(), ticker), ticker + ' · ' + suffix));
  }

  test('a configured judge hitting a bound takes precedence over an unreadable reply', () => {
    const record = passageRecord();
    const first = record.workflow.rounds[0].judged.find(batch => batch.ticker === 'AMD');
    Object.assign(first, { model: 'stand-in', reason: 'bounds' });
    assert.equal(companyHeading(record, 'AMD'),
      "AMD · 5 passages gathered, relevance not judged (the judge's cost or time bound was reached)");
  });
});

function stopAt(step, cause, detail, answer_sent) {
  const tool = { candidates: 'search_text', gather: 'search_text', judge: null, select: 'select_evidence' }[step];
  return { step, cause, detail, answer_sent, tool,
    sequence: 7, calls: 12, chars: 171204, limits: { max_tool_calls: 13, max_result_chars: 250000 } };
}

const usedEvidence = 'The answer uses what was gathered before the stop.';
const noAnswer = 'No answering request was made.';

function stopText(record) {
  const html = renderBody(record);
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
    test(`${cause} at ${step}, answer_sent ${sent}`, () => {
      const record = market(sent ? ['KEY'] : []);
      record.workflow.stop = stopAt(step, cause, detail, sent);
      assert.equal(decoded(stopText(record)), `The workflow stopped early, at ${step}: ${detail} ${sent ? usedEvidence : noAnswer}`);
    });
  }

  test('escapes both the recorded step and detail', () => {
    const record = market(['KEY']);
    const step = 'gather< & "step"', detail = 'search_text failed: < & "detail".';
    record.workflow.stop = { ...stopAt('gather', 'tool_error', detail, true), step };
    assertEscapedText(stopText(record), `The workflow stopped early, at ${step}: ${detail} ${usedEvidence}`);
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

function quoteRecord() {
  const record = market(['KEY']);
  const quote = structuredClone(fixture.sections[0].blocks[1]);
  quote.parts[1].rendered.company = 'KEY';
  record.sections = [{ kind: 'discussion', blocks: [quote] }];
  const ref = quote.parts[1].ref;
  record.ledger = [{ ...fixture.ledger[1], tool: 'select_evidence', arguments: { handles: [ref] }, handles: [ref] }];
  record.workflow.selected = [{ ticker: 'KEY', sequence: record.ledger[0].sequence, handles: [ref] }];
  return record;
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
}

describe('RN39 quotation company', () => {
  test('empty request scope shows the rendered ticker in rows and table', () => {
    assertCompanies(quoteRecord(), ['KEY']);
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
});

function notFoundItems(html) {
  const list = html.match(/<h[1-6]\b[^>]*>Not found<\/h[1-6]>\s*<ul\b[^>]*>(.*?)<\/ul>/s);
  assert.ok(list, 'Not found list');
  return [...list[1].matchAll(/<li\b[^>]*>(.*?)<\/li>/gs)].map(match => match[1]);
}

describe('RN40 cited not-found wording', () => {
  test('keeps the reworded partial item beside the cited company', () => {
    const record = quoteRecord();
    record.not_found = [
      { reason: 'no evidence served', subject: 'KEY', wording: partial, cited: true },
      { reason: 'no evidence served', subject: 'RF', wording: 'Unused wording.' },
    ];
    for (const render of [renderBody, renderReport]) {
      assert.deepEqual(notFoundItems(render(record)).map(decoded), ['KEY: ' + partial, 'RF: No evidence was found for this.']);
    }
  });

  test('escapes the cited item’s own wording and subject', () => {
    const record = market([]);
    const subject = 'RF< & "A"', wording = 'The <gap> & "details" are missing.';
    record.not_found = [{ reason: 'no evidence served', subject, wording, cited: true }];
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
  test('DELIBERATE PIN S8c report paths need no import and run in the bare realm', () => {
    const source = readFileSync(sourceUrl, 'utf8');
    assert.doesNotMatch(source, /^\s*import\b|\bimport\s*\(|\brequire\s*\(/m);
    const local = source.replace(/^export\s+(?=(?:async\s+)?function|const|let|class)/gm, '')
      .replace(/^export\s*\{[^}]*\};?\s*$/gm, '');
    const quote = quoteRecord();
    quote.workflow.stop = stopAt('judge', 'seconds', 'The 90-second bound was reached.', true);
    quote.not_found = [{ subject: 'KEY', reason: 'no evidence served', wording: partial, cited: true }];
    const records = [passageRecord(), quote];
    const expected = records.map(renderBody);
    for (const html of expected) assert.match(html, /^<article/);

    const context = vm.createContext({});
    vm.runInContext(`{
      const realm = globalThis;
      for (const key of Object.getOwnPropertyNames(realm)) {
        if (!['String','Array','Object','JSON'].includes(key)
            && Object.getOwnPropertyDescriptor(realm, key).configurable) delete realm[key];
      }
    }`, context);
    const expression = '(() => { "use strict";\n' + local + '\nreturn ' + JSON.stringify(records) + '.map(renderBody); })()';
    assert.deepEqual(Array.from(vm.runInContext(expression, context)), expected);
  });
});
