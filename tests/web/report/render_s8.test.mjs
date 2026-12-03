// C2, C4, D3, W8 and W10. Exercise the private answer/header builders through renderBody.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import vm from 'node:vm';
import { renderBody, renderUnavailable, unavailableRows } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));
const sourceUrl = new URL('../../../web/report/render.mjs', import.meta.url);
const names = { NVDA: 'Nvidia <North> & "Co"', AMD: 'Advanced Micro Devices', RF: 'Regions Financial',
  MRVL: 'Marvell Technology', MCHP: 'Microchip Technology', MU: 'Micron Technology',
  INTC: 'Intel', FSLR: 'First Solar', MPWR: 'Monolithic Power Systems' };
const emptyFinding = 'Nothing in the filings searched answered this.';
const missed = 'No evidence was found for this.';
const unscored = "judged: no (the judge's reply could not be read)"; // Legacy non-workflow exclusion.
const unjudged = '3 passages gathered, relevance not judged';

function market(tickers, how = 'resolved') {
  const record = structuredClone(fixture);
  Object.assign(record, {
    scope: { tickers: how === 'given' ? [...tickers] : [], forms: ['10-K'] },
    sections: [], not_found: [], rejected: [], unavailable: [], ledger: [],
    resolution: {
      v: 1, companies: [], sectors: [], not_in_corpus: [], table_sha256: 'a'.repeat(64),
    },
    workflow: how === null ? null : {
      v: 1, scope: { tickers: [...tickers], how, candidates: [] }, rounds: [], selected: [], unmet: [],
    },
  });
  record.settings.ask_mode = how === null ? 'loop' : 'workflow';
  if (how === null || how === 'resolved' || how === 'given') {
    record.resolution.companies = tickers.map(ticker => ({
      ticker, name: names[ticker], how: 'ticker', text: ticker,
    }));
  }
  return record;
}

function cite(company, kind = 'text') {
  const block = fixture.sections[0].blocks[kind === 'text' ? 1 : 0];
  const rendered = { ...block.parts[1].rendered, company };
  if (kind === 'calc') {
    const current = { ...rendered }, prior = { ...current, period_end: '2025-01-26' };
    Object.assign(rendered, { kind, metric: 'revenue_growth', rule: 'growth', display: '5.20%', value: '0.052', unit: 'ratio',
      inputs: [{ role: 'prior', metric: 'revenue', rendered: prior }, { role: 'current', metric: 'revenue', rendered: current }] });
  }
  const accession = company === 'NVDA' ? '0001045810-26-000021' : '0000002488-26-000001';
  Object.assign(rendered, { accession, sec_url: 'https://www.sec.gov/Archives/' + accession });
  if (kind === 'text') {
    rendered.link = rendered.sec_url;
    return { ref: 'S-' + accession + '/12@36899-37199', start: rendered.start, end: rendered.end, rendered };
  }
  return { ref: (kind === 'calc' ? 'C-' : 'F-') + (company === 'AMD' ? 'a' : 'b').repeat(16), rendered };
}

function claim(text, ...refs) {
  return { type: 'claim', parts: [{ text }, ...refs] };
}

function recordCalls(record) {
  // Like a saved record, every displayed citation has a matched ledger entry.
  const refs = record.sections.flatMap(section => section.blocks.flatMap(block => block.parts)).filter(part => part.ref);
  for (const { ref, rendered } of refs) {
    if (record.ledger.some(entry => entry.matched && entry.handles.includes(ref))) continue;
    const sequence = record.ledger.length + 1;
    const passage = rendered.kind === 'text';
    const tool = passage ? (record.workflow ? 'select_evidence' : 'search_text') : 'get_facts';
    const args = tool === 'select_evidence' ? { handles: [ref] } : {
      tickers: [rendered.company], ...(passage ? { query: 'credit exposure' } : { metric: rendered.metric, span: 'year' }),
    };
    record.ledger.push({ ...fixture.ledger[0], sequence, call_id: 'call-' + sequence, tool, arguments: args, handles: [ref] });
    if (tool === 'select_evidence') record.workflow.selected.push({ ticker: rendered.company, sequence, handles: [ref] });
  }
  return record;
}

function groupRecord() {
  // Neither ticker sort order nor the resolution order is the order of first citation.
  const record = market(['AMD', 'RF', 'NVDA'], null);
  const nv = cite('NVDA'), amd = cite('AMD', 'fact'), calc = cite('NVDA', 'calc');
  record.sections = [
    { kind: 'discussion', blocks: [
      claim('Compare first', nv, amd), claim('West first', amd), claim('North first <finding> & "terms"', nv),
    ] },
    { kind: 'summary', blocks: [claim('Overview only', nv)] },
    { kind: 'figures', blocks: [claim('West second', amd), claim('North second', calc, nv), claim('Compare second', nv, amd)] },
  ];
  return recordCalls(record);
}

function visible(html) {
  return html.replace(/<[^>]+>/g, '').replace(/&(#x[\da-f]+|#\d+|amp|lt|gt|quot|apos|middot|nbsp);/gi,
    (_, code) => {
      if (code.startsWith('#x')) return String.fromCodePoint(parseInt(code.slice(2), 16));
      if (code.startsWith('#')) return String.fromCodePoint(Number(code.slice(1)));
      return { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", middot: '·', nbsp: ' ' }[code];
    }).replace(/\s+/g, ' ').trim();
}

function headings(html) {
  return [...html.matchAll(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi)].map(match => ({
    title: visible(match[2]), html: match[2], start: match.index, end: match.index + match[0].length,
  }));
}

function companyHeading(html, ticker) {
  const title = names[ticker] + ' (' + ticker + ')';
  const found = headings(html).filter(h => h.title === title || h.title.startsWith(title + ' · '));
  assert.equal(found.length, 1, 'one heading for ' + title);
  return found[0];
}

// Each caller cites a figure. Its report-wide table is the first section after the answer.
function answerHtml(html) {
  const headerEnd = html.match(/<\/header>/i);
  const figures = headings(html).find(h => h.title === 'Figures cited');
  assert.ok(headerEnd && figures, 'report header and figures table bound the answer');
  return html.slice(headerEnd.index + headerEnd[0].length, html.lastIndexOf('<section', figures.start));
}

function headerHtml(record) {
  const header = renderBody(record).match(/<header\b[^>]*>([\s\S]*?)<\/header>/i);
  assert.ok(header, 'report header');
  return header[1];
}

function companies(record) {
  const table = headerHtml(record).match(/<table\b[^>]*class="details"[^>]*>([\s\S]*?)<\/table>/);
  assert.ok(table, 'report details table');
  const cells = [...table[1].matchAll(/<tr><th scope="row">Companies<\/th><td>([\s\S]*?)<\/td><\/tr>/g)];
  assert.equal(cells.length, 1, 'one Companies row');
  return visible(cells[0][1]);
}

function assertEscaped(html, value) {
  // Demand escaping even for quotes in text. Allow equivalent named/decimal/hex entities.
  const text = html.replace(/<[^>]*>/g, '');
  const residue = text.replace(/&(?:#x[\da-f]+|#\d+|[a-z]+);/gi, '');
  assert.doesNotMatch(residue, /[<>&"]/, 'unescaped record value in text');
  assert.ok(visible(html).includes(value), value);
}

function emptyCompany() {
  const record = market(['NVDA', 'RF', 'AMD']);
  record.sections = [{ kind: 'discussion', blocks: [claim('North finding', cite('NVDA', 'fact'))] }];
  record.not_found = [['RF', 'office loan exposure'], ['AMD', 'export licences'], ['NVDA', 'customer mix']]
    .map(([subject, need]) => ({ reason: 'no evidence served', subject, wording: missed, need }));
  record.unavailable = [['RF', 'assets'], ['AMD', 'net_income']].map(([ticker, metric]) => ({
    ticker, metric, span: 'year', period_end: null, status: 'not found in the filings searched', sequence: null,
  }));
  return recordCalls(record);
}

describe('RN35 company groups', () => {
  test('one cited company with an absent or null workflow gets the same report without workflow features', () => {
    const record = structuredClone(fixture);
    record.scope.tickers = ['NVDA', 'AMD'];
    record.sections[0].blocks.pop();
    record.sections.push({ kind: 'figures', blocks: [structuredClone(record.sections[0].blocks[0])] });
    delete record.workflow;
    const html = renderBody(record);
    assert.equal(renderBody({ ...record, workflow: null }), html);

    const titles = headings(answerHtml(html)).map(h => h.title);
    assert.deepEqual(titles, ['Summary', 'Figures']);
    const report = visible(html);
    for (const marker of ['passages gathered', 'judged relevant', unscored]) {
      assert.ok(!report.includes(marker), marker);
    }
    assert.equal(companies(record), 'NVDA, AMD');
    assert.doesNotMatch(visible(headerHtml(record)), /more (?:company in this sector was|companies in this sector were) not searched/);
  });

  test('summary then company groups in citation order then comparisons, with the original citation links', () => {
    const record = groupRecord();
    const html = renderBody(record);
    const groupTitles = ['Summary', names.NVDA + ' (NVDA)', names.AMD + ' (AMD)', 'Across companies'];
    const answer = answerHtml(html);
    const titles = headings(answer);
    assert.deepEqual(titles.map(h => h.title), groupTitles, 'only cited companies get loop groups');
    assert.ok(!visible(answer).includes(emptyFinding));
    const passage = record.sections[0].blocks[0].parts[1].rendered;
    const fact = record.sections[0].blocks[0].parts[2].rendered;
    const expected = [
      [['Overview only[5]', [5]]],
      [['North first <finding> & "terms"[4]', [4]], ['North second5.2%[7][8]', [7, 8]]],
      [['West first$215.9B[3]', [3]], ['West second$215.9B[6]', [6]]],
      [['Compare first[1]$215.9B[2]', [1, 2]], ['Compare second[9]$215.9B[10]', [9, 10]]],
    ];
    for (const [i, heading] of titles.entries()) {
      const group = answer.slice(heading.end, titles[i + 1]?.start ?? answer.length);
      const claims = [...group.matchAll(/<div class="claim"><p>([\s\S]*?)<\/p>([\s\S]*?)<\/div>/g)];
      assert.deepEqual(claims.map(m => visible(m[1])), expected[i].map(([text]) => text), heading.title);
      for (const [j, [, paragraph, evidence]] of claims.entries()) {
        const links = [...paragraph.matchAll(/<a href="#L(\d+)">\[(\d+)\]<\/a>/g)];
        const numbers = expected[i][j][1];
        assert.deepEqual(links.map(m => [+m[1], +m[2]]), numbers.map(n => [n, n]));
        for (const n of numbers) assert.ok(html.includes('<tr id="L' + n + '"'), 'lineage row ' + n);
        if (visible(paragraph).includes('$215.9B')) {
          assert.ok(paragraph.includes('<a href="' + fact.sec_url + '">$215.9B</a>'));
        }
        if (i === 0) {
          assert.equal(evidence, '', 'summary has only its claim paragraph');
        } else if (heading.title === groupTitles[2]) {
          assert.equal(visible(evidence), '10-K · Open in SEC filing ↗');
          assert.ok(evidence.includes('<a href="' + fact.sec_url + '">Open in SEC filing ↗</a>'));
        } else {
          const preview = evidence.match(/<blockquote\b[^>]*>([\s\S]*?)<\/blockquote>/);
          const details = evidence.match(/<details><summary>Show full passage<\/summary>([\s\S]*?)<\/details>/);
          const source = evidence.match(/<p class="claim-source">([\s\S]*?)<\/p>/);
          assert.ok(preview && details && source && preview.index < details.index && details.index < source.index);
          assert.equal(visible(preview[1]), passage.quote);
          assert.equal(visible(details[1]), passage.context);
          assert.equal(visible(source[1]), '10-K · filed ' + passage.filed + ' · Open in SEC filing ↗');
          assert.ok(source[1].includes('href="' + passage.sec_url + '#:~:text='));
        }
      }
      if (i === 1) assertEscaped(claims[0][1], 'North first <finding> & "terms"');
    }
    assertEscaped(companyHeading(html, 'NVDA').html, names.NVDA);
  });

  test('a two-company record predating resolution and workflow still groups its cited figures', () => {
    const record = structuredClone(fixture);
    record.scope.tickers = ['AMD', 'NVDA'];
    record.ledger = [];
    const nv = cite('NVDA', 'fact'), amd = cite('AMD', 'fact');
    record.sections = [{ kind: 'figures', blocks: [
      claim('North figure', nv), claim('Both figures', nv, amd), claim('West figure', amd),
    ] }];
    const html = renderBody(recordCalls(record));
    const hs = headings(html);
    const stop = hs.find(h => h.title === 'Figures cited');
    assert.ok(stop);
    const groups = hs.filter(h => h.start < stop.start && h.title !== record.question);
    const north = groups.find(h => /\bNVDA\b/.test(h.title));
    const west = groups.find(h => /\bAMD\b/.test(h.title));
    const across = groups.find(h => h.title === 'Across companies');
    assert.ok(north && west && across, 'company groups and the comparison heading');
    assert.ok(visible(html.slice(north.end, west.start)).includes('North figure'));
    assert.ok(visible(html.slice(west.end, across.start)).includes('West figure'));
    assert.ok(visible(html.slice(across.end, stop.start)).includes('Both figures'));
  });

  test('one cited company in a one-company workflow gets its own heading and claim', () => {
    const record = market(['NVDA']);
    record.sections = [{ kind: 'discussion', blocks: [claim('Only company finding', cite('NVDA', 'fact'))] }];
    const answer = answerHtml(renderBody(recordCalls(record)));
    const head = companyHeading(answer, 'NVDA');
    assert.deepEqual(headings(answer).map(h => h.title), [head.title]);
    assert.ok(visible(answer.slice(head.end)).includes('Only company finding'));
    assert.equal(visible(answer).split('Only company finding').length - 1, 1);
    assertEscaped(head.html, names.NVDA);
  });

  test('a loop resolving two companies keeps a single cited company in Discussion', () => {
    const record = market(['NVDA', 'RF'], null);
    record.sections = [{ kind: 'discussion', blocks: [claim('North finding', cite('NVDA', 'fact'))] }];
    recordCalls(record);
    const answer = answerHtml(renderBody(record));
    assert.deepEqual(headings(answer).map(h => h.title), ['Discussion']);
    const paragraphs = [...answer.matchAll(/<p\b[^>]*>([\s\S]*?)<\/p>/g)].map(m => visible(m[1]));
    assert.deepEqual(paragraphs, ['North finding$215.9B[1]', '10-K · Open in SEC filing ↗']);
  });

  test('a company without a claim has the fixed line and its own unmet items', () => {
    const answer = answerHtml(renderBody(emptyCompany()));
    const groups = ['RF', 'AMD', 'NVDA'].map(ticker => ({ ticker, ...companyHeading(answer, ticker) }))
      .sort((a, b) => a.start - b.start);
    for (const [i, group] of groups.entries()) {
      const local = visible(answer.slice(group.end, groups[i + 1]?.start ?? answer.length));
      if (group.ticker === 'NVDA') {
        assert.ok(local.includes('North finding'));
        assert.ok(!local.includes(emptyFinding), 'an unmet need does not erase a finding');
        continue;
      }
      const rf = group.ticker === 'RF';
      for (const words of [emptyFinding, missed, 'not found in the filings searched',
        rf ? 'office loan exposure' : 'export licences', rf ? 'assets' : 'net_income']) {
        assert.ok(local.includes(words), group.ticker + ' should show ' + words);
      }
      for (const words of ['North finding', 'customer mix', rf ? 'export licences' : 'office loan exposure',
        rf ? 'net_income' : 'assets']) {
        assert.ok(!local.includes(words), group.ticker + ' should omit ' + words);
      }
    }
  });
});

// W10 actions point to ledger sequence numbers. W6 assigns a grade even to omitted passages.
function roundsRecord() {
  const record = market(['NVDA', 'AMD'], 'candidate_search');
  const members = ['NVDA', 'AMD', 'ADI', 'MU', 'INTC', 'MCHP', 'MRVL', 'TXN', 'AVGO'];
  record.resolution.sectors = [{ label: 'Semiconductors', text: 'semiconductors', tickers: members }];
  record.workflow.scope.candidates = members.map((ticker, i) => ({
    ticker, hits: i < 2 ? 1 : 0, best_rank: i < 2 ? i + 1 : null,
  }));
  // W5 candidate discovery is in the ledger, outside the per-company judge rounds.
  record.ledger.push({ ...fixture.ledger[1], sequence: 1, call_id: 'discovery', matched: false,
    arguments: { tickers: members, query: 'export controls', k: 40, chars: 300 },
    handles: ['S-0001045810-26-000021/3@0-300', 'S-0000002488-26-000001/4@0-300'] });
  record.sections = [{ kind: 'discussion', blocks: [claim('North', cite('NVDA')), claim('West', cite('AMD'))] }];
  record.workflow.rounds = [1, 2].map(n => ({ n, actions: [], judged: [] }));
  function action(n, ticker, tool, grades, status = 'scored') {
    const round = record.workflow.rounds[n - 1], sequence = record.ledger.length + 1;
    const args = { tickers: [ticker], ...(tool === 'search_text' ? { query: 'credit exposure', k: 20, chars: 1200 }
      : { metric: 'assets', span: 'year' }) };
    const accession = cite(ticker).rendered.accession;
    const handles = grades.map((_, i) => tool === 'search_text'
      ? `S-${accession}/${sequence * 20 + i}@36899-37199` : 'F-' + 'd'.repeat(16));
    record.ledger.push({ ...fixture.ledger[0], sequence, call_id: 'call-' + sequence, tool, arguments: args,
      matched: tool === 'get_facts', handles });
    round.actions.push({ need: 'n' + n, tool, arguments: args, sequence });
    if (tool === 'search_text') round.judged.push({ ticker, sequence, batch: 1, model: 'stand-in', rubric: 'judge-1',
      status, none_answer: !grades.includes('answers') && !grades.includes('part'),
      grades: grades.map((grade, i) => ({ handle: handles[i], grade })), usage: {} });
  }
  action(1, 'NVDA', 'search_text', ['answers', 'part', 'related', 'related', 'related', 'related',
    'related', 'part', 'answers', 'not relevant']);
  action(1, 'AMD', 'search_text', ['part', 'not relevant']);
  action(1, 'NVDA', 'get_facts', ['asset value']);
  action(2, 'NVDA', 'search_text', ['unscored', 'unscored'], 'unscored');
  action(2, 'AMD', 'search_text', ['related']);
  for (const { parts } of record.sections[0].blocks) {
    const part = parts[1];
    part.ref = record.workflow.rounds[0].judged.find(batch => batch.ticker === part.rendered.company).grades[0].handle;
    part.rendered.block = Number(part.ref.split('/')[1].split('@')[0]);
  }
  recordCalls(record);
  // A forwarded passage can also go uncited. Only the first selection per company is quoted here.
  for (const selection of record.workflow.selected) {
    const grades = record.workflow.rounds.flatMap(round => round.judged)
      .filter(batch => batch.ticker === selection.ticker).flatMap(batch => batch.grades);
    const forwarded = ['answers', 'part', 'related'].flatMap(grade =>
      grades.filter(item => item.grade === grade).map(item => item.handle)).slice(0, 6);
    selection.handles = forwarded;
    const call = record.ledger.find(entry => entry.sequence === selection.sequence);
    call.arguments.handles = forwarded;
    call.handles = forwarded;
  }
  return record;
}

describe('RN36 workflow passage counts', () => {
  function passageCount(html, ticker) {
    const title = names[ticker] ? names[ticker] + ' (' + ticker + ')' : ticker;
    const heading = headings(html).find(h => h.title === ticker || h.title === title);
    assert.ok(heading, 'company heading for ' + ticker);
    const count = html.slice(heading.end).match(/^\s*<p class="passage-count">([\s\S]*?)<\/p>/);
    assert.ok(count, 'passage count below ' + heading.title);
    return visible(count[1]);
  }

  test('each company’s count totals search items and the three relevant grades across rounds', () => {
    const html = renderBody(roundsRecord());
    assert.equal(passageCount(html, 'NVDA'), '12 passages gathered, 9 judged relevant');
    assert.equal(passageCount(html, 'AMD'), '3 passages gathered, 2 judged relevant');
  });

  // DELIBERATE PIN on builds with RN37. The later batch distinguishes "any" from "every".
  test('all-unscored counts give the reason for that company', () => {
    for (const [secondModel, secondReason, wording] of [
      ['none', 'bounds', "the judge's cost or time bound was reached"],
      ['none', null, 'no judge was configured'],
      ['stand-in', 'invalid judge ranking', "the judge's reply could not be read"],
    ]) {
      const record = roundsRecord();
      for (const round of record.workflow.rounds) for (const batch of round.judged) {
        if (batch.ticker === 'AMD') {
          batch.status = 'unscored';
          batch.model = round.n === 1 ? 'none' : secondModel;
          batch.reason = round.n === 1 ? null : secondReason;
          for (const item of batch.grades) item.grade = 'unscored';
        }
      }
      const html = renderBody(record);
      assert.equal(passageCount(html, 'AMD'), unjudged + ' (' + wording + ')');
      assert.equal(passageCount(html, 'NVDA'), '12 passages gathered, 9 judged relevant');
    }
  });

  test('a fact-only workflow with no judge batch reports zero passages and zero relevant', () => {
    const record = market(['NVDA']);
    record.sections = [{ kind: 'figures', blocks: [claim('Balance sheet', cite('NVDA', 'fact'))] }];
    recordCalls(record);
    const call = record.ledger[0];
    record.workflow.rounds = [{ n: 1, actions: [{ need: 'n1', tool: call.tool,
      arguments: call.arguments, sequence: call.sequence }], judged: [] }];
    assert.equal(passageCount(renderBody(record), 'NVDA'), '0 passages gathered, 0 judged relevant');
  });

  test('DELIBERATE PIN citation lineage lists the cited selections and omits unused gather handles', () => {
    const record = roundsRecord();
    const html = renderBody(record);
    const hs = headings(html);
    const start = hs.find(h => h.title === 'Data lineage');
    const stop = hs.find(h => h.title === 'What was looked up');
    assert.ok(start && stop && start.end < stop.start);
    const lineage = html.slice(start.end, stop.start);
    const shown = visible(lineage);
    const cited = record.sections[0].blocks.map(block => block.parts[1].ref);
    const rows = [...lineage.matchAll(/<tbody\b[^>]*>([\s\S]*?)<\/tbody>/gi)]
      .flatMap(body => [...body[1].matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)]);
    const evidence = rows.map(row => [...row[1].matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/gi)][2]?.[1]);
    assert.deepEqual(evidence.map(cell => visible(cell).match(/S-[\w/@-]+/)?.[0]), cited);
    // The Tool call column legitimately repeats the complete select_evidence arguments.
    const forwarded = record.workflow.selected.flatMap(selection => selection.handles);
    for (const call of record.ledger.filter(c => c.tool === 'search_text')) {
      for (const handle of call.handles.filter(h => !forwarded.includes(h))) {
        assert.ok(!shown.includes(handle), 'unused passage in lineage: ' + handle);
      }
    }
  });
});

describe('RN33 Companies row in report details', () => {
  test('DELIBERATE PIN given tickers keep their spelling, order and punctuation', () => {
    const record = market(['NVDA', 'AMD'], 'given');
    record.resolution.companies = [{ ticker: 'RF', name: names.RF, how: 'ticker', text: 'RF' }];
    assert.equal(companies(record), 'NVDA, AMD');
    record.workflow = null;
    assert.equal(companies(record), 'NVDA, AMD');
  });

  test('resolved scope identifies the tickers named in the question', () => {
    const chosen = ['NVDA', 'MRVL', 'AMD', 'MCHP', 'MU', 'INTC', 'FSLR', 'MPWR'];
    const record = market(chosen);
    record.resolution.companies.push({ ticker: 'TXN', name: 'Texas Instruments', how: 'ticker', text: 'TXN' });
    const header = companies(record);
    for (const text of [...chosen, 'named in the question']) assert.ok(header.includes(text), text);
    assert.doesNotMatch(header, /\bTXN\b/);
    assert.ok(!headings(renderBody(record)).some(h => /\bTXN\b/.test(h.title)),
      'a resolved company outside the workflow scope has no group');
  });

  test('proposed scope identifies the chosen companies and distinguishes how they were chosen', () => {
    const record = market(['NVDA', 'AMD'], 'proposed');
    record.workflow.needs = { status: 'scored', items: [], dropped: [], proposed: { companies: ['NVDA', 'AMD'] }, usage: {} };
    const header = companies(record);
    for (const ticker of record.workflow.scope.tickers) assert.ok(header.includes(ticker), ticker);
    // C4 gives the meaning, but no fixed wording, for a proposal from the needs step.
    assert.match(header, /propos|suggest|recommend|nominat|infer|needs step|needs model/i);
    assert.notEqual(header, companies(market(['NVDA', 'AMD'], 'given')));
    assert.notEqual(header, companies(market(['NVDA', 'AMD'], 'resolved')));
  });

  test('sector scope identifies its label and members', () => {
    const record = market(['KEY', 'RF'], 'sector');
    record.resolution.sectors = [{ label: 'Regional Banks', text: 'regional banks', tickers: ['KEY', 'RF'] }];
    const header = companies(record);
    for (const text of ['sector Regional Banks', 'KEY', 'RF']) assert.ok(header.includes(text), text);
    const label = 'Banks <North> & "Co"';
    record.resolution.sectors[0].label = label;
    assertEscaped(headerHtml(record), label);
  });

  test('candidate search identifies the selected sector members and names the unsearched companies', () => {
    const members = ['NVDA', 'MRVL', 'AMD', 'MCHP', 'MU', 'INTC', 'FSLR', 'MPWR',
      'SWKS', 'NXPI', 'AVGO', 'ON', 'ADI', 'QCOM', 'TXN'];
    for (const size of [8, 3]) {
      const chosen = members.slice(0, size), rest = members.slice(size);
      const record = market(chosen, 'candidate_search');
      record.workflow.settings = { bounds: { companies: 8 } };
      record.resolution.sectors = [{ label: 'Semiconductors', text: 'semiconductor companies', tickers: members }];
      record.workflow.scope.candidates = members.map((ticker, i) => ({
        ticker, hits: size === 8 || i < size ? 1 : 0, best_rank: size === 8 || i < size ? i + 1 : null,
      }));
      assert.equal(companies(record),
        chosen.join(', ') + ' (the ' + size + ' companies with most matches of 15 in Semiconductors)');
      const paragraphs = [...headerHtml(record).matchAll(/<p>([\s\S]*?)<\/p>/g)].map(m => visible(m[1]));
      assert.ok(paragraphs.includes(rest.length + ' more companies in this sector were not searched: '
        + rest.join(', ') + '.'));
      const companyTitles = headings(renderBody(record)).map(h => h.title).filter(title => members.includes(title));
      assert.deepEqual(companyTitles, chosen);
    }
  });

  test('a whole-corpus candidate search reports its choice even without a sector', () => {
    const record = market(['MRVL', 'NVDA'], 'candidate_search');
    record.workflow.scope.candidates = [
      { ticker: 'MRVL', hits: 4, best_rank: 2 }, { ticker: 'NVDA', hits: 2, best_rank: 1 },
    ];
    const header = companies(record);
    for (const ticker of record.workflow.scope.tickers) assert.ok(header.includes(ticker), ticker);
    // C4 specifies the choice and its basis, but gives exact words only for the sector example.
    assert.match(header, /match|rank|search|\bhits?\b|retriev/i, 'the search basis for the selection');
    assert.notEqual(header, companies(market(['MRVL', 'NVDA'], 'resolved')));
  });

  test('loop with no names shows the corpus-wide scope', () => {
    const record = market([], null);
    assert.equal(companies(record), 'every company in the corpus');
    record.resolution = null;
    assert.equal(companies(record), 'every company in the corpus');
  });

  test('loop with names identifies the named companies in the header', () => {
    assert.equal(companies(market(['NVDA', 'AMD'], null)), 'NVDA, AMD, named in the question');
  });
});

describe('RN34 missing data', () => {
  test('DELIBERATE PIN unavailable rows keep their six keys and null fields occupy empty cells', () => {
    const record = emptyCompany();
    record.unavailable = [{ ticker: 'XYZ', metric: null, span: null, period_end: null,
      status: 'company not in the corpus: ' + names.NVDA, sequence: null },
      { ticker: 'RF', metric: 'office_loans', span: 'year', period_end: null,
        status: 'unknown metric: office_loans; available: assets, revenue', sequence: 4 }];
    const rows = unavailableRows(record);
    assert.equal(rows.length, 2);
    assert.deepEqual(Object.keys(rows[0]).sort(), ['call', 'company', 'metric', 'n', 'period', 'why']);
    const html = renderUnavailable(record);
    const cells = [...html.matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/gi)].map(m => m[1]);
    assert.deepEqual(cells.map(visible), ['XYZ', '', '', record.unavailable[0].status, '',
      'RF', 'office_loans', '', record.unavailable[1].status, '4']);
    assertEscaped(cells[3], names.NVDA);
  });

  test('the Not found list shows the escaped need after the fixed wording on its own item', () => {
    const record = emptyCompany();
    const topic = 'risk <office> & "loans"';
    record.not_found = [...fixture.not_found, { reason: 'no evidence served', subject: 'RF', wording: missed, need: topic }];
    const html = renderBody(record);
    const found = headings(html).filter(h => h.title === 'Not found').at(-1);
    assert.ok(found);
    const list = html.slice(found.end).match(/<ul\b[^>]*>([\s\S]*?)<\/ul>/i);
    assert.ok(list);
    const items = [...list[1].matchAll(/<li\b[^>]*>([\s\S]*?)<\/li>/gi)].map(m => m[1]);
    assert.equal(items.length, 2);
    assert.equal(visible(items[0]), 'NVDA: The filings in scope do not cover that period.');
    const words = visible(items[1]);
    assert.ok(words.includes('RF') && words.includes(missed) && words.indexOf(topic) > words.indexOf(missed), words);
    assertEscaped(items[1], topic);
  });
});

describe('renderer runtime', () => {
  test('S8 records render in a bare realm with the figure and passage-link built-ins', () => {
    const source = readFileSync(sourceUrl, 'utf8');
    assert.doesNotMatch(source, /^\s*import\b|\bimport\s*\(|\brequire\s*\(/m);
    const local = source.replace(/^export\s+(?=(?:async\s+)?function|const|let|class)/gm, '')
      .replace(/^export\s*\{[^}]*\};?\s*$/gm, '');
    const records = [groupRecord(), emptyCompany(), roundsRecord(), market(['NVDA'], null)];
    const here = records.map(renderBody);
    for (const result of here) assert.ok(result.startsWith('<article'), 'valid record rendered');
    const expression = '(() => { "use strict";\n' + local + '\nreturn (' + JSON.stringify(records) + ').map(renderBody); })()';
    const context = vm.createContext({});
    const keys = vm.runInContext('() => Reflect.ownKeys(globalThis)', context);
    const before = Array.from(keys());
    assert.deepEqual(Array.from(vm.runInContext(expression, context)), here);
    assert.deepEqual(Array.from(keys()), before);
    vm.runInContext(`{
      const realm = globalThis;
      const allowed = ['String', 'Array', 'Object', 'JSON', 'Intl', 'Math', 'Number', 'encodeURIComponent'];
      for (const key of Object.getOwnPropertyNames(realm)) {
        if (!allowed.includes(key) && Object.getOwnPropertyDescriptor(realm, key).configurable) delete realm[key];
      }
    }`, context);
    assert.deepEqual(Array.from(vm.runInContext(expression, context)), here);
  });
});
