// RNH displays a finding beside the claim that owns it.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import { renderReport, renderBody, renderDocument } from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url)));
const typo = { kind: 'name_spelling', word: 'Banccshares', expected: 'bancshares', ticker: 'HBAN' };
const other = { kind: 'name_spelling', word: 'Huntingdon', expected: 'huntington', ticker: 'HBAN' };

function recordWith(findings) {
  const record = structuredClone(fixture);
  const [first, next] = record.sections[0].blocks;
  first.parts[0].text = 'Banccshares and Huntingdon reported ';
  next.parts[0].text = 'A separate claim says ';
  if (findings !== undefined) first.findings = findings;
  record.sections = [{ kind: 'discussion', blocks: [first, next] }];
  return record;
}

const notes = /<p class="claim-note">([\s\S]*?)<\/p>/g;
// Literal and HTML-encoded quotation marks have the same visible punctuation.
function sentences(html) {
  return Array.from(html.matchAll(notes), match => match[1].replaceAll('&quot;', '"'));
}

describe('Claim spelling notes', () => {
  test('each finding follows its own claim in display order', () => {
    for (const render of [renderBody, renderReport]) {
      const record = recordWith([typo, null, { ...typo, kind: 'other' }, other]);
      const baseline = render(recordWith());
      const html = render(record);
      assert.deepEqual(sentences(html), [
        'Spelling: "Banccshares" should read "bancshares".',
        'Spelling: "Huntingdon" should read "huntington".',
      ], render.name);
      const originalClaim = baseline.match(/<p>Banccshares and Huntingdon reported [\s\S]*?<\/p>/)?.[0];
      assert.ok(originalClaim, render.name);
      const section = html.match(/<section><h2>Discussion<\/h2>([\s\S]*?)<\/section>/)?.[1];
      assert.ok(section, render.name);
      const [before, after] = section.split('<p class="claim-note">', 2);
      assert.ok(before.includes(originalClaim), 'the text and rendered reference survive intact');
      assert.match(before, /<\/p>(?:<\/div>)?\s*$/);
      assert.ok(after.startsWith('Spelling:'));
      assert.ok(section.lastIndexOf('class="claim-note"') < section.indexOf('A separate claim says '));
    }
  });

  test('company grouping moves the note with its cited claim', () => {
    const record = recordWith([typo]);
    record.sections[0].blocks[1].parts[1].rendered.company = 'GS';
    const html = renderBody(record);
    const section = [...html.matchAll(/<section><h2>([^<]*)<\/h2>([\s\S]*?)<\/section>/g)]
      .find(([, title]) => title === 'NVDA');
    assert.ok(section);
    assert.deepEqual(sentences(section[2]), ['Spelling: "Banccshares" should read "bancshares".']);
    assert.equal(sentences(html).length, 1);
  });

  test('both words use the report text escaping', () => {
    const record = recordWith([{ ...typo, word: 'B<&"\'>', expected: 'X>"\'&<' }]);
    for (const render of [renderBody, renderReport]) {
      const html = render(record);
      const note = [...html.matchAll(notes)][0]?.[1] ?? '';
      assert.ok(note.includes('B&lt;&amp;&quot;&#39;&gt;'), render.name);
      assert.ok(note.includes('X&gt;&quot;&#39;&amp;&lt;'), render.name);
    }
  });

  test('missing, empty, unknown and malformed findings add no markup', () => {
    const invalid = [null, false, 7, 'name_spelling', [], {}, { ...typo, kind: 'unknown' }];
    for (const key of ['word', 'expected', 'ticker']) {
      const partial = { ...typo };
      delete partial[key];
      invalid.push(partial, { ...typo, [key]: 42 });
    }
    const record = recordWith();
    record.workflow = {};
    const company = renderDocument(record).match(/<h2\b[^>]*>NVDA<\/h2>([\s\S]*?)<\/section>/)?.[1];
    assert.ok(company, 'the report includes the NVDA claims');
    assert.ok(company.includes('<p>Banccshares and Huntingdon reported '));
    assert.ok(company.includes('>$215.9B</a>'));
    assert.match(company, /<blockquote class="quote-preview">Export control restrictions/);
    assert.match(company, /<p class="claim-source">[^<]*<a [^>]+>Open in SEC filing ↗<\/a>/);

    for (const render of [renderReport, renderBody, renderDocument]) {
      const baseline = render(record);
      assert.ok(baseline.includes('Banccshares and Huntingdon reported '));
      assert.deepEqual(sentences(baseline), []);
      for (const value of [null, {}, 'name_spelling', [], invalid]) {
        const variant = structuredClone(record);
        variant.sections[0].blocks[0].findings = value;
        assert.equal(render(variant), baseline, render.name);
      }
    }
  });
});
