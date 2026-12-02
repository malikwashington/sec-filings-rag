// RN48. Mixed reasons get one "Left out" sentence per group. Adjacent paragraphs
// are a simple join. Only their visible sentences and counts matter here.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderBody } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));
const number = (matched) => matched === undefined
  ? { reason: 'literal_number' } : { reason: 'literal_number', matched };

function body(...entries) {
  const record = structuredClone(fixture);
  record.rejected = entries.map((entry, block) => ({
    section: 0, block, parts: [{ text: 'Private rejected text.' }], ...entry,
  }));
  return renderBody(record);
}

function wording(html) {
  return html.replaceAll(/&quot;|&#34;|&#x22;/gi, '"');
}

describe('Omitted statements', () => {
  test('one matched word', () => {
    const html = wording(body(number(['three'])));
    assert.ok(html.includes('Left out: 1 statement because it typed a number ("three") instead of citing it.'));
    assert.ok(!html.includes('the evidence did not support'));
    assert.ok(!html.includes('Private rejected text.'));
  });

  test('old number rejection without matched words', () => {
    assert.ok(body(number()).includes('Left out: 1 statement because it typed a number instead of citing it.'));
  });

  test('one whole currency figure', () => {
    const html = wording(body(number(['$21.5 billion'])));
    assert.ok(html.includes('Left out: 1 statement because it typed a number ("$21.5 billion") instead of citing it.'));
  });

  test('several matches in one statement', () => {
    const html = wording(body(number(['three', '$21.5 billion', '15%'])));
    assert.ok(html.includes('Left out: 1 statement because it typed a number ("three", "$21.5 billion", "15%") instead of citing it.'));
  });

  test('mixed reasons count statements in each group', () => {
    const html = wording(body(number(['four']), { reason: 'unknown_reference' },
      number(['two']), { reason: 'literal_quote', quote: '“' }, { reason: 'no_reference' }));
    assert.match(html, /Left out: 2 statements because (?:it|they) typed a number \("four", "two"\) instead of citing it\./);
    assert.ok(html.includes('Left out: 3 statements the evidence did not support.'));
    assert.equal(html.match(/Left out:/g)?.length, 2);
  });

  // DELIBERATE PIN. The reference failure keeps the original evidence wording.
  test('unknown reference', () => {
    const html = body({ reason: 'unknown_reference' });
    assert.ok(html.includes('Left out: 1 statement the evidence did not support.'));
    assert.ok(!html.includes('typed a number'));
  });

  test('matched markup is escaped', () => {
    const html = wording(body(number(['<script>'])));
    assert.ok(html.includes('Left out: 1 statement because it typed a number ("&lt;script&gt;") instead of citing it.'));
    assert.ok(!html.includes('<script>'));
  });
});
