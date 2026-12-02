// RN41 workflow rounds and stop reasons. Inputs are saved-record data; no provider or DOM is needed.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));

// Decode one layer only. A raw delimiter or a twice-escaped value fails the hostile-text case.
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

function market(tickers = ['KEY']) {
  const record = structuredClone(fixture);
  Object.assign(record, {
    scope: { tickers: [], forms: ['10-K'] },
    sections: [], ledger: [], not_found: [], rejected: [], unavailable: [], tokens: null,
    resolution: {
      v: 1, companies: tickers.map(ticker => ({ ticker, name: ticker, how: 'ticker', text: ticker })),
      sectors: [], not_in_corpus: [], table_sha256: 'a'.repeat(64),
    },
    workflow: {
      v: 1,
      settings: { bounds: { rounds: 2 } },
      needs: { items: [] },
      scope: { tickers: [...tickers], how: 'resolved', candidates: [] },
      rounds: [], selected: [], unmet: [], stop: null, stopped: 'enough',
    },
  });
  record.settings.ask_mode = 'workflow';
  return record;
}

function roundRecord() {
  const record = market();
  record.workflow.rounds = [{
    n: 1, actions: [], judged: [],
    enough: { status: 'scored', verdict: 'enough', reason: null, needs: [] },
  }];
  return record;
}

function searchAction(tickers, need = 'n1') {
  return { need, tool: 'search_text', arguments: { query: 'exposure', tickers } };
}

function roundsSection(html) {
  const matches = [...html.matchAll(/<section class="workflow-rounds">[\s\S]*?<\/section>/g)];
  assert.equal(matches.length, 1, 'one workflow-rounds section');
  return matches[0][0];
}

function stoppedParagraph(html) {
  const matches = [...html.matchAll(/<p class="workflow-stopped">[\s\S]*?<\/p>/g)];
  assert.equal(matches.length, 1, 'one workflow-stopped paragraph');
  return matches[0][0];
}

function afterHeader(html) {
  const end = html.indexOf('</header>');
  assert.ok(end >= 0, 'report header');
  return html.slice(end + '</header>'.length);
}

const realRun4 = {
  record_version: 1,
  question_id: 'q-413dab817cfa',
  question: 'What does Google say about antitrust risk in its latest annual report?',
  created: '2026-12-02T10:30:39.587180Z',
  status: 'ok', failure: null, outcome: 'not_found',
  scope: { forms: ['10-K', '10-Q'], tickers: [] },
  instructions_version: 's8-1w', model: 'gpt-6.2-sol',
  settings: { ask_mode: 'workflow', max_result_chars: 288000, max_tool_calls: 9 },
  tokens: null, sections: [], ledger: [], rejected: [], not_found: [], unavailable: [],
  resolution: {
    v: 1,
    companies: [{ how: 'alias', name: 'Alphabet Inc.', text: 'Google', ticker: 'GOOGL' }],
    not_in_corpus: [], sectors: [], table_sha256: 'a'.repeat(64),
  },
  workflow: {
    v: 1,
    settings: { bounds: { rounds: 2 } },
    needs: {
      status: 'scored',
      items: [{
        company: 'GOOGL', id: 'n1', kind: 'passage', metric: null, period: null,
        topic: 'antitrust risk, competition investigations and litigation',
      }],
    },
    scope: { candidates: [], forms: ['10-K', '10-Q'], how: 'resolved', tickers: ['GOOGL'] },
    rounds: [{
      n: 1,
      actions: [{
        arguments: {
          chars: 1200, k: 20,
          query: 'antitrust risk, competition investigations and litigation', tickers: ['GOOGL'],
        },
        need: 'n1', sequence: 1, tool: 'search_text',
      }],
      judged: [],
      enough: { status: 'failed', verdict: null, needs: [], reason: 'HTTP 400' },
    }],
    selected: [], unmet: [], stop: null, stopped: 'nothing_new',
  },
};

describe('RN41 workflow rounds', () => {
  // DELIBERATE PIN. Tickers from all tools appear in first-seen order.
  test('two rounds keep their order, distinct tickers, unmet rows, and no stopped paragraph for enough', () => {
    const record = market(['KEY', 'RF', 'AMD']);
    record.workflow.needs.items = [
      { id: 'n1', company: 'KEY', topic: 'office exposure', metric: null },
      { id: 'n2', company: 'RF', topic: 'credit allowances', metric: null },
      { id: 'n3', company: 'KEY', topic: 'covered elsewhere', metric: null },
      { id: 'n4', company: 'AMD', topic: null, metric: 'cash' },
    ];
    record.workflow.rounds = [
      {
        n: 1,
        actions: [searchAction(['KEY', 'RF']), searchAction(['KEY'], 'n2'),
          { need: 'n4', tool: 'get_facts', arguments: { tickers: ['AMD'], metric: 'cash', span: 'year' } }],
        judged: [],
        enough: {
          status: 'scored', verdict: 'gather_more', reason: null,
          needs: [
            { id: 'n1', state: 'partly', next: { action: 'search', value: 'office exposure' } },
            { id: 'n2', state: 'not_met', next: { action: 'search', value: 'credit allowances' } },
            { id: 'n3', state: 'met', next: null },
          ],
        },
      },
      {
        n: 2, actions: [searchAction(['KEY'])], judged: [],
        enough: { status: 'code', verdict: 'enough', reason: null, needs: [] },
      },
    ];
    const html = renderBody(record);
    const expected = '<section class="workflow-rounds"><ul>'
      + '<li>Round 1: more evidence needed. Searched: KEY, RF, AMD.<ul>'
      + '<li>KEY office exposure: partly covered; asked to search again for &quot;office exposure&quot;.</li>'
      + '<li>RF credit allowances: not covered; asked to search again for &quot;credit allowances&quot;.</li>'
      + '</ul></li><li>Round 2: enough evidence. Searched: KEY.</li></ul></section>';
    assert.equal(roundsSection(html), expected);
    assert.ok(afterHeader(html).startsWith(expected), 'rounds immediately follow the empty workflowStop position');
    assert.doesNotMatch(html, /workflow-stopped|covered elsewhere/);
  });

  test('cannot_answer uses its exact verdict words', () => {
    const record = roundRecord();
    record.workflow.rounds[0].n = 7;
    record.workflow.rounds[0].enough.status = 'code';
    record.workflow.rounds[0].enough.verdict = 'cannot_answer';
    assert.equal(roundsSection(renderBody(record)),
      '<section class="workflow-rounds"><ul><li>Round 7: the question cannot be answered from these filings. '
      + 'Searched: nothing.</li></ul></section>');
  });

  test('a null verdict and null reason omit the colon and reason', () => {
    const record = roundRecord();
    record.workflow.rounds[0].n = 3;
    record.workflow.rounds[0].enough = { status: 'unscored', verdict: null, reason: null, needs: [] };
    assert.equal(roundsSection(renderBody(record)),
      '<section class="workflow-rounds"><ul><li>Round 3: no verdict (the sufficiency step unscored). '
      + 'Searched: nothing.</li></ul></section>');
  });

  test('no actions and actions without tickers both say Searched: nothing', () => {
    for (const actions of [[], [{ need: null, tool: 'search_text', arguments: {} }],
      [{ need: null, tool: 'search_text', arguments: { tickers: [] } }]]) {
      const record = roundRecord();
      record.workflow.rounds[0].actions = actions;
      assert.equal(roundsSection(renderBody(record)),
        '<section class="workflow-rounds"><ul><li>Round 1: enough evidence. Searched: nothing.</li></ul></section>');
    }
  });

  test('need labels, all remaining states, and every next-action wording are exact', () => {
    const record = roundRecord();
    record.workflow.needs.items = [
      { id: 'n1', company: 'KEY', topic: 'credit losses', metric: null },
      { id: 'n2', company: 'RF', topic: null, metric: 'revenue' },
      { id: 'n3', company: 'AMD', topic: 'exports', metric: null },
      { id: 'n4', company: 'MU', topic: 'margin', metric: null },
      { id: 'n5', company: 'INTC', topic: 'capacity', metric: null },
    ];
    record.workflow.rounds[0].enough = {
      status: 'scored', verdict: 'gather_more', reason: null,
      needs: [
        { id: 'n1', state: 'partly', next: { action: 'other_period', value: 'FY 2025' } },
        { id: 'n2', state: 'not_met', next: { action: 'other_form', value: '10-Q' } },
        { id: 'n3', state: 'not_judged', next: null },
        { id: 'missing', state: 'not_met', next: { action: 'give_up', value: 'not disclosed' } },
        { id: 'n4', state: 'not_met', next: { action: 'give_up', value: null } },
        { id: 'n5', state: 'partly', next: { action: 'give_up', value: '' } },
      ],
    };
    assert.equal(roundsSection(renderBody(record)),
      '<section class="workflow-rounds"><ul><li>Round 1: more evidence needed. Searched: nothing.<ul>'
      + '<li>KEY credit losses: partly covered; asked to try the period FY 2025.</li>'
      + '<li>RF revenue: not covered; asked to try the form 10-Q.</li>'
      + '<li>AMD exports: not judged; no further action asked for.</li>'
      + '<li>missing: not covered; asked to give up (not disclosed).</li>'
      + '<li>MU margin: not covered; asked to give up.</li>'
      + '<li>INTC capacity: partly covered; asked to give up.</li>'
      + '</ul></li></ul></section>');
  });

  test('hostile topic, ticker, search value, and sufficiency reason are HTML-escaped once', () => {
    const record = roundRecord();
    record.workflow.needs.items = [{ id: 'n1', company: 'ACME', topic: '<risk & "topic" \'label\'>', metric: null }];
    record.workflow.rounds[0].actions = [searchAction(['K< & "ticker" \'T\''])];
    record.workflow.rounds[0].enough = {
      status: 'failed', verdict: null, reason: 'HTTP <400> & "bad" \'reason\'',
      needs: [{ id: 'n1', state: 'partly', next: { action: 'search', value: 'find <this> & "that" \'now\'' } }],
    };
    const html = renderBody(record);
    const expected = '<section class="workflow-rounds"><ul><li>Round 1: no verdict (the sufficiency step failed: '
      + 'HTTP &lt;400&gt; &amp; &quot;bad&quot; &#39;reason&#39;). '
      + 'Searched: K&lt; &amp; &quot;ticker&quot; &#39;T&#39;.<ul>'
      + '<li>ACME &lt;risk &amp; &quot;topic&quot; &#39;label&#39;&gt;: partly covered; '
      + 'asked to search again for &quot;find &lt;this&gt; &amp; &quot;that&quot; &#39;now&#39;&quot;.</li>'
      + '</ul></li></ul></section>';
    const section = roundsSection(html);
    assert.equal(section, expected);
    const roundText = section.match(/<li>([\s\S]*?)<ul>/)[1];
    assertEscapedText(roundText,
      'Round 1: no verdict (the sufficiency step failed: HTTP <400> & "bad" \'reason\'). '
      + 'Searched: K< & "ticker" \'T\'.');
    const needText = section.match(/<li>(ACME[\s\S]*?)<\/li>/)[1];
    assertEscapedText(needText,
      'ACME <risk & "topic" \'label\'>: partly covered; asked to search again for "find <this> & "that" \'now\'".');
  });

  test('the trimmed real run-4 record shows the failed sufficiency reply and nothing_new stop', () => {
    const html = renderBody(realRun4);
    const rounds = '<section class="workflow-rounds"><ul><li>Round 1: no verdict '
      + '(the sufficiency step failed: HTTP 400). Searched: GOOGL.</li></ul></section>';
    const stopped = '<p class="workflow-stopped">The workflow stopped because another search found nothing new.</p>';
    assert.equal(roundsSection(html), rounds);
    assert.ok(afterHeader(html).startsWith(rounds + stopped));
  });

  test('a failed record renders rounds and the stopped reason before its failure', () => {
    const record = roundRecord();
    Object.assign(record, { status: 'failed', failure: 'provider_error', outcome: null });
    record.workflow.stopped = 'nothing_new';
    record.workflow.rounds[0].enough = { status: 'failed', verdict: null, reason: 'HTTP 400', needs: [] };
    const rounds = '<section class="workflow-rounds"><ul><li>Round 1: no verdict '
      + '(the sufficiency step failed: HTTP 400). Searched: nothing.</li></ul></section>';
    const stopped = '<p class="workflow-stopped">The workflow stopped because another search found nothing new.</p>';
    const html = renderBody(record);
    assert.ok(afterHeader(html).startsWith(rounds + stopped + '<p>This question failed: provider_error.</p>'));
  });

  test('a stop object keeps its existing paragraph first, adds rounds, and adds no stopped paragraph', () => {
    const record = roundRecord();
    record.workflow.stopped = 'bounds';
    record.workflow.stop = {
      step: 'gather', cause: 'tool_error', detail: 'search_text failed: refused.', answer_sent: true,
    };
    record.workflow.rounds[0].enough.verdict = 'gather_more';
    const stop = '<p class="workflow-stop">The workflow stopped early, at gather: search_text failed: refused. '
      + 'The answer uses what was gathered before the stop.</p>';
    const rounds = '<section class="workflow-rounds"><ul><li>Round 1: more evidence needed. '
      + 'Searched: nothing.</li></ul></section>';
    const html = renderBody(record);
    assert.ok(afterHeader(html).startsWith(stop + rounds));
    assert.doesNotMatch(html, /workflow-stopped/);
  });
});

describe('RN41 stopped reasons', () => {
  const cases = [
    ['bounds with the configured round limit', 'bounds', 4,
      'The workflow stopped because the limit of 4 rounds was reached.'],
    ['bounds without the configured round limit', 'bounds', null,
      'The workflow stopped because the round limit was reached.'],
    ['nothing_new', 'nothing_new', 2, 'The workflow stopped because another search found nothing new.'],
    ['enough_unscored', 'enough_unscored', 2,
      'The workflow stopped because the sufficiency step gave no usable reply.'],
    ['cannot_answer', 'cannot_answer', 2,
      'The workflow stopped because the sufficiency step judged that the question cannot be answered from these filings.'],
    ['no_companies', 'no_companies', 2, 'The workflow stopped because no companies were found to search.'],
    ['an unknown reason is escaped', 'odd < & "reason"', 2, 'The workflow stopped (odd &lt; &amp; &quot;reason&quot;).'],
  ];
  for (const [name, reason, bound, wording] of cases) {
    test(name, () => {
      const record = roundRecord();
      record.workflow.stopped = reason;
      if (bound === null) delete record.workflow.settings.bounds.rounds;
      else record.workflow.settings.bounds.rounds = bound;
      const html = renderBody(record);
      const expected = `<p class="workflow-stopped">${wording}</p>`;
      assert.equal(stoppedParagraph(html), expected);
      assert.ok(afterHeader(html).startsWith(roundsSection(html) + expected));
    });
  }
});

function legacyRecord() {
  const record = market();
  record.scope.tickers = ['KEY'];
  record.resolution.companies = [];
  return record;
}

const withoutWorkflowToday = "<article class=\"report\"><header><h1>What was NVIDIA&#39;s revenue in its latest fiscal year, and what does NVIDIA say about export controls?</h1><span class=\"badge amber\">Partly answered</span><p>Companies: KEY · Filings: 10-K · Asked: 2026-11-30T19:00:00Z · Model: stand-in · Instructions: s1-1</p></header><section id=\"lineage\"><h2>Data lineage</h2></section><section><h2>What was looked up</h2><ol></ol></section></article>";
const withEmptyWorkflowToday = "<article class=\"report\"><header><h1>What was NVIDIA&#39;s revenue in its latest fiscal year, and what does NVIDIA say about export controls?</h1><span class=\"badge amber\">Partly answered</span><p>Companies: KEY · Filings: 10-K · Asked: 2026-11-30T19:00:00Z · Model: stand-in · Instructions: s1-1</p></header><section><h2>KEY · 0 passages gathered, 0 judged relevant</h2><p>Nothing in the filings searched answered this.</p></section><section id=\"lineage\"><h2>Data lineage</h2></section><section><h2>What was looked up</h2><ol></ol></section></article>";

describe('RN41 legacy compatibility', () => {
  test('DELIBERATE PIN absent, null, empty-rounds, and pre-enough records remain byte-identical to today', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const absent = legacyRecord();
    delete absent.workflow;
    const nullWorkflow = legacyRecord();
    nullWorkflow.workflow = null;
    assert.equal(renderBody(absent), withoutWorkflowToday);
    assert.equal(renderBody(nullWorkflow), withoutWorkflowToday);

    const empty = legacyRecord();
    empty.workflow.stopped = 'nothing_new';
    const old = legacyRecord();
    old.workflow.stopped = 'nothing_new';
    old.workflow.rounds = [{ n: 1, actions: [], judged: [] }];
    assert.equal(renderBody(empty), withEmptyWorkflowToday);
    assert.equal(renderBody(old), withEmptyWorkflowToday);
  });
});
