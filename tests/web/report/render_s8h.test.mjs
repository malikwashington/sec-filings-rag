// RNH places the recorded helper decision beside the workflow stop notices.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));
const daily = 'helper steps ran in code: the daily limit of $7.5 was reached';

function report(workflow, status = 'ok') {
  const record = structuredClone(fixture);
  record.settings.ask_mode = 'workflow';
  Object.assign(record, { status, failure: status === 'failed' ? 'provider_error' : null, workflow: {
    scope: { how: 'given', tickers: record.scope.tickers }, rounds: [], stop: null, stopped: 'enough',
    ...workflow,
  } });
  const html = renderBody(record);
  assert.ok(html.startsWith('<article class="report">'));
  return html;
}

function withNote(workflow, note) {
  return { ...workflow, settings: { helpers: { note } } };
}

describe('workflow helper notices', () => {
  test('daily limit immediately precedes the early-stop paragraph', () => {
    const workflow = { stop: { step: 'judge', detail: 'Time limit reached.', answer_sent: false } };
    for (const status of ['ok', 'failed']) {
      const before = report(workflow, status);
      const stop = '<p class="workflow-stop">';
      assert.ok(before.includes(stop));
      assert.equal(report(withNote(workflow, daily), status),
        before.replace(stop, '<p class="workflow-helpers">' + daily + '</p>' + stop));
    }
  });

  test('note immediately precedes the stopped reason following the rounds', () => {
    const workflow = { stopped: 'bounds', rounds: [{ n: 1, actions: [], judged: [], enough: { verdict: 'gather_more', needs: [] } }] };
    const before = report(workflow);
    const stopped = '<p class="workflow-stopped">';
    assert.ok(before.includes(stopped));
    assert.equal(report(withNote(workflow, daily)),
      before.replace(stopped, '<p class="workflow-helpers">' + daily + '</p>' + stopped));
  });

  test('a note without a stop preserves whitespace and escapes record text once', () => {
    const note = '  <img src=x onerror="x"> & \'hi\'\n';
    const paragraph = '<p class="workflow-helpers">  &lt;img src=x onerror=&quot;x&quot;&gt; &amp; &#39;hi&#39;\n</p>';
    for (const rounds of [[], [{ n: 1, actions: [], judged: [], enough: { verdict: 'enough' } }]]) {
      const baseline = report({ rounds });
      const actual = report(withNote({ rounds }, note));
      assert.ok(actual.includes(paragraph));
      assert.equal(actual.replace(paragraph, ''), baseline);
      assert.ok(actual.includes('</header>' + paragraph) || actual.includes('</section>' + paragraph));
      if (!rounds.length) assert.ok(actual.includes('</header>' + paragraph));
    }
  });

  // DELIBERATE PIN. A legacy report and every non-displayable note produce identical HTML.
  test('absent, empty, null and non-string notes preserve the report byte for byte', () => {
    for (const workflow of [{}, { stop: { step: 'answer', detail: 'Stopped.' } }]) {
      const before = report(workflow);
      assert.ok(!before.includes('workflow-helpers'));
      for (const settings of [{}, { helpers: {} }, ...[null, '', 0, 1, true, ['text'], { note: 'text' }]
        .map(note => ({ helpers: { note } }))]) {
        assert.equal(report({ ...workflow, settings }), before);
      }
    }
  });
});
