import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderCost, renderDocument } from '../../../web/report/render.mjs';

const record = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const answer = { provider: 'OpenAI', model: 'gpt-6.2-sol', calls: 1, cost_usd: '0.0420' };
const helpers = { provider: 'Anthropic', models: ['judge', 'planner'], calls: 7, cost_usd: '0.3810' };
const embeddings = { provider: 'voyage', model: 'voyage-finance-2', calls: 3, tokens: 512, cost_usd: null };

function costRows(cost) {
  const body = renderCost({ cost }).match(/<tbody>([\s\S]*?)<\/tbody>/);
  assert.ok(body, 'expected a Cost table body');
  return Array.from(body[1].matchAll(/<tr>([\s\S]*?)<\/tr>/g), ([, row]) =>
    Array.from(row.matchAll(/<td>([\s\S]*?)<\/td>/g), ([, cell]) =>
      cell.replace(/<br\s*\/?>/g, ' ').replace(/<[^>]+>/g, '')));
}

test('Cost lists answer, helpers and Voyage query embeddings with separate call counts in Total', () => {
  assert.deepEqual(costRows({ answer, helpers, embeddings, total_usd: '0.4230', total_excludes: ['embeddings'] }), [
    ['The answer', 'OpenAI gpt-6.2-sol', '1', '$0.0420'],
    ['Helper calls before it', 'Anthropic judge, planner', '7', '$0.3810'],
    ['Query embeddings', 'Voyage voyage-finance-2', '3', 'price not set (not in total) 512 tokens'],
    ['Total', '', '8 model + 3 embedding', '$0.4230 excludes query embeddings'],
  ]);
});

test('priced query embeddings show their recorded cost and an inclusive total', () => {
  const rows = costRows({ answer, embeddings: { ...embeddings, cost_usd: '0.0015' }, total_usd: '0.0435' });
  assert.deepEqual(rows.slice(1), [
    ['Query embeddings', 'Voyage voyage-finance-2', '3', '$0.0015 512 tokens'],
    ['Total', '', '1 model + 3 embedding', '$0.0435'],
  ]);
});

test('null answer and helper costs each display unknown', () => {
  const rows = costRows({
    answer: { ...answer, cost_usd: null },
    helpers: { ...helpers, cost_usd: null },
    total_usd: '0.0100',
  });
  assert.deepEqual(rows.map(([label, , , price]) => [label, price]), [
    ['The answer', 'unknown'], ['Helper calls before it', 'unknown'], ['Total', '$0.0100'],
  ]);
});

test('Total stays unknown when omitted or null even if every component is priced', () => {
  const cost = { answer, helpers, embeddings: { ...embeddings, cost_usd: '0.0015' } };
  for (const input of [cost, { ...cost, total_usd: null }]) {
    assert.deepEqual(costRows(input).at(-1), ['Total', '', '8 model + 3 embedding', 'unknown']);
  }
});

test('a mismatch reports the workflow and step figures below the table and preserves the recorded total', () => {
  const cost = { answer, helpers, total_usd: '0.5000' };
  const mismatch = { workflow_cost_usd: '0.5000', steps_sum_usd: '0.4230' };
  const html = renderCost({ cost: { ...cost, mismatch } });
  assert.match(html, /<\/table>\s*<p>The workflow reported \$0\.5000\. The individual steps sum to \$0\.4230\.<\/p>/);
  assert.deepEqual(costRows({ ...cost, mismatch }).at(-1), ['Total', '', '8', '$0.5000']);
  assert.doesNotMatch(renderCost({ cost: { ...cost, mismatch: null } }), /The workflow reported/);
});

test('absent and zero-call helpers leave only the answer and Total', () => {
  for (const helpers of [null, { models: [], calls: 0, cost_usd: '0', by_step: {} }]) {
    assert.deepEqual(costRows({ answer, helpers, total_usd: '0.0420' }), [
      ['The answer', 'OpenAI gpt-6.2-sol', '1', '$0.0420'],
      ['Total', '', '1', '$0.0420'],
    ]);
  }
});

test('Cost escapes record values in table cells and the mismatch note', () => {
  const html = renderCost({ cost: {
    answer: { provider: 'A&B', model: '<answer>', calls: '"one"', cost_usd: '<price>' },
    helpers: { provider: 'H&Co', models: ["J's", '<helper>'], calls: 2, cost_usd: '<fee>' },
    embeddings: { provider: 'v&q', model: '<embed>', calls: '<three>', cost_usd: '<rate>' },
    total_usd: '<total>',
    mismatch: { workflow_cost_usd: '<workflow>', steps_sum_usd: '<steps>' },
  } });
  assert.match(html, /<td>A&amp;B &lt;answer&gt;<\/td><td>&quot;one&quot;<\/td><td>\$&lt;price&gt;<\/td>/);
  assert.match(html, /<td>H&amp;Co J&#39;s, &lt;helper&gt;<\/td><td>2<\/td><td>\$&lt;fee&gt;<\/td>/);
  assert.match(html, /<td>V&amp;q &lt;embed&gt;<\/td><td>&lt;three&gt;<\/td><td>\$&lt;rate&gt;<\/td>/);
  assert.match(html, /<td>\$&lt;total&gt;<\/td>/);
  assert.match(html, /reported \$&lt;workflow&gt;\. The individual steps sum to \$&lt;steps&gt;\./);
});

test('the Cost navigation link targets the Cost section in the report', () => {
  const html = renderDocument({ ...record, cost: { answer, total_usd: '0.0420' } });
  const nav = html.match(/<nav\b[^>]*>([\s\S]*?)<\/nav>/);
  const link = nav?.[1].match(/<a href="#([^"]+)">Cost<\/a>/);
  assert.ok(link, 'expected a Cost link in the report nav');
  assert.ok(html.includes(`<section><h2 id="${link[1]}">Cost</h2><table>`));
});

test('a record without cost has no Cost section or Cost navigation link', () => {
  assert.equal(renderCost(record), '');
  const html = renderDocument(record);
  assert.doesNotMatch(html, /<h2\b[^>]*>Cost<\/h2>/);
  assert.doesNotMatch(html, /<a\b[^>]*>Cost<\/a>/);
});
