// RN32 of plan-s7.md. B4 adds one download to the existing CSV paragraph.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { describe, test } from 'node:test';
import vm from 'node:vm';
import * as render from '../../../web/report/render.mjs';

const fixture = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));
const theme = JSON.parse(readFileSync(new URL('../../../web/report/theme.json', import.meta.url), 'utf8'));
const graph = `<!doctype html><script>const quote = "'";</script>\n𝒜 -!*() & #frag \uD800`;
const csvPrefix = 'data:text/csv;charset=utf-8,';
const graphPrefix = 'data:text/html;charset=utf-8,';
const digest = html => createHash('sha256').update(html, 'utf8').digest('hex');

// Two-argument UTF-8 error document from build/s1b 1894389 with record.json and theme.json.
const originalError = '49207444c7d893b3222f432fcc4bfd3b29a7ba0b7ab3fa30f52bc50c432c3f9a';

function dataLinks(html) {
  const links = [];
  const markup = html.replace(/<style\b[\s\S]*?<\/style>/gi, '');
  for (const [whole, attributes] of markup.matchAll(/<a\b((?:"[^"]*"|'[^']*'|[^>"'])*)>[\s\S]*?<\/a>/gi)) {
    const attrs = new Map();
    for (const [, name, dbl, single, unquoted] of attributes.matchAll(
      /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g)) {
      attrs.set(name.toLowerCase(), dbl ?? single ?? unquoted ?? '');
    }
    const href = attrs.get('href');
    if (href?.startsWith('data:')) links.push({ whole, href, download: attrs.get('download') });
  }
  return links;
}

// Decode one layer so an equivalent character reference still names the same file.
function filename(raw) {
  assert.equal(typeof raw, 'string', 'graph anchor has a download attribute');
  const named = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
  const reference = /&(amp|lt|gt|quot|apos|#\d+|#x[0-9a-f]+);/gi;
  assert.doesNotMatch(raw.replace(reference, ''), /[&<>"']/);
  return raw.replace(reference, (_, name) => {
    if (name.startsWith('#')) {
      const hex = name[1].toLowerCase() === 'x';
      return String.fromCodePoint(parseInt(name.slice(hex ? 2 : 1), hex ? 16 : 10));
    }
    return named[name.toLowerCase()];
  });
}

function checkDownload(record, suppliedGraph) {
  const before = render.renderDocument(record, theme);
  const originalLinks = dataLinks(before);
  assert.equal(originalLinks.length, 1, 'the two-argument render has one data link');
  const [csv] = originalLinks;
  assert.ok(csv.href.startsWith(csvPrefix), 'fixture already has the CSV download');
  const paragraph = `<p class="csv-download">${csv.whole}</p>`;
  assert.equal(before.split(paragraph).length, 2, 'one original CSV paragraph');

  const html = render.renderDocument(record, theme, suppliedGraph);
  const links = dataLinks(html);
  assert.equal(links.length, 2, 'expected the CSV link and the supplied graph link');
  const [first, second] = links;
  assert.equal(first.whole, csv.whole);
  assert.ok(second.href.startsWith(graphPrefix), 'graph data URI has the HTML media type and charset');
  const payload = second.href.slice(graphPrefix.length);
  assert.doesNotMatch(payload, /[\s"'<>#]/);
  assert.equal(decodeURIComponent(payload), suppliedGraph.toWellFormed());
  assert.equal(filename(second.download), `lineage-graph-${record.question_id.toWellFormed()}.html`);

  const anchor = `<a download="${second.download}" href="${graphPrefix}${payload}">Download lineage graph (HTML)</a>`;
  const expected = before.replace(paragraph, () => `<p class="csv-download">${csv.whole} · ${anchor}</p>`);
  assert.ok(html === expected, 'only the prescribed separator and exact download anchor are added');
  assert.doesNotMatch(html, /<script/i);
  return { csvPayload: csv.href.slice(csvPrefix.length), graphPayload: payload };
}

function moduleScript() {
  const source = readFileSync(new URL('../../../web/report/render.mjs', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /^\s*import\s[^;]*\bfrom\b|^\s*import\s*['"]|\bimport\s*\(|\brequire\s*\(/m);
  // Keep module-level declarations local in the VM, including when checking for global writes.
  const script = source.replace(/^export\s+(?=(?:async\s+)?function|const|let|class)/gm, '')
    .replace(/^export\s*\{[^}]*\};?\s*$/gm, '');
  return `(() => { 'use strict';\n${script}\nreturn renderDocument; })()`;
}

describe('RN32 graph download', () => {
  test('successive reports download their own graph with exactly one change to the document', () => {
    checkDownload(fixture, graph);
    checkDownload({ ...fixture, question_id: 'q-next' }, '<html>second answer</html>');
  });

  test('identical CSV and graph text produces byte-identical encoded payloads', () => {
    const record = structuredClone(fixture);
    record.sections[0].blocks[1].parts[1].rendered.quote = graph;
    const csv = render.lineageCsv(record);
    assert.ok(csv.includes('𝒜 -!*() & #frag'), 'the CSV exercises the same punctuation and Unicode');
    const { csvPayload, graphPayload } = checkDownload(record, csv);
    assert.equal(graphPayload, csvPayload);
  });

  test('a non-empty whitespace-only graph downloads verbatim', () => {
    checkDownload(fixture, '   ');
  });

  test('an ok report with zero citations still offers both downloads', () => {
    const record = { ...fixture, sections: [], outcome: 'not_found', rejected: [] };
    assert.match(render.lineageCsv(record), /^"n",[^\r\n]+\r\n$/);
    checkDownload(record, '<html>Answer (no cited figure or quotation)</html>');
  });

  test('a failed report that has a CSV link accepts an explicitly supplied graph', () => {
    const record = { ...fixture, status: 'failed', failure: 'provider_error', outcome: null,
      sections: [], rejected: [], not_found: [] };
    checkDownload(record, '<html>Answer (no cited figure or quotation)</html>');
  });

  test('the escaped filename keeps the question id inside one download attribute', () => {
    const record = { ...fixture, question_id: `q/dir\\id\t&" title="'<>\uD800` };
    checkDownload(record, graph);
  });

  test('DELIBERATE PIN: omitted, non-string and empty graphs preserve the two-argument document', () => {
    const before = render.renderDocument(fixture, theme);
    for (const args of [[], [undefined], [null], [7], [{}], [new String('graph')], ['']]) {
      assert.equal(render.renderDocument(fixture, theme, ...args), before);
    }
  });

  test('DELIBERATE PIN: an error paragraph preserves the pre-S7 document even with a graph', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const record = { ...fixture, record_version: 2 };
    assert.ok(render.renderBody(record).startsWith('<p class="error">'));
    const before = render.renderDocument(record, theme);
    assert.equal(digest(before), originalError);
    assert.equal(render.renderDocument(record, theme, graph), before);
    assert.deepEqual(dataLinks(before), []);
  });

  test('DELIBERATE PIN: the renderer needs no import and runs in the bare realm', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const context = vm.createContext({});
    vm.runInContext(`
      const realm = globalThis;
      const keep = new Set(["String", "Array", "Object", "JSON"]);
      for (const name of Object.getOwnPropertyNames(realm)) {
        if (!keep.has(name) && Object.getOwnPropertyDescriptor(realm, name).configurable) delete realm[name];
      }`, context);
    const bare = vm.runInContext(`const render = ${moduleScript()};\n
      const record = ${JSON.stringify(fixture)}, theme = ${JSON.stringify(theme)};
      JSON.stringify([render(record, theme), render(record, theme, ${JSON.stringify(graph)}),
        render(record, theme, null)]);`, context);
    assert.equal(bare, JSON.stringify([render.renderDocument(fixture, theme),
      render.renderDocument(fixture, theme, graph), render.renderDocument(fixture, theme, null)]));
  });

  test('DELIBERATE PIN: loading the renderer and rendering a graph add no global property', () => {
    const context = vm.createContext({});
    const keys = () => Array.from(vm.runInContext('Reflect.ownKeys(globalThis)', context));
    const before = keys();
    const inRealm = vm.runInContext(moduleScript(), context);
    assert.deepEqual(keys(), before);
    inRealm(structuredClone(fixture), structuredClone(theme), graph);
    assert.deepEqual(keys(), before);
  });
});
