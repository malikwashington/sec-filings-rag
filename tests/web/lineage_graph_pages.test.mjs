import assert from 'node:assert/strict';
import {resolveObjectURL} from 'node:buffer';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {lineageCsv} from '../../web/report/render.mjs';

const web = path => new URL('../../web/' + path, import.meta.url);
const id = 'Q/7 & A';
const search = '?view=full&id=Q%2F7+%26+A';
const recordPath = '/api/record/Q%2F7%20%26%20A';
const themePath = '/report/themes/eliza.json';
const fallbackPath = '/report/theme.json';
const graphPath = '/api/lineage-graph';
const record = {
  record_version: 1, status: 'ok', question_id: id, question: 'Compare <Q> & "A"?',
  scope: {tickers: ['ACME'], forms: ['10-K']}, ledger: [], rejected: [], not_found: [],
  sections: [{kind: 'summary', blocks: [{parts: [
    {text: 'Sales < costs & fees '},
    {ref: 'T-1', rendered: {kind: 'text', quote: 'A "small" <decrease>', accession: 'filing-1'}},
  ]}]}],
};

// Keep the original markup when the lineage page serializes the themed shell.
class Element {
  constructor(tag, opening = '<' + tag + '>') {
    this.tag = tag;
    this.opening = opening;
    this.children = [];
    this.style = {};
    this.id = opening.match(/\sid="([^"]+)"/)?.[1];
    this.classes = opening.match(/\sclass="([^"]+)"/)?.[1].split(/\s+/) ?? [];
  }
  append(child) { this.children.push(child); }
  replaceChildren(...children) { this.children = children; }
  after(node) { this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, node); }
  set textContent(value) {
    this.children = [value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')];
  }
  get outerHTML() {
    return this.opening + this.children.map(node => typeof node === 'string' ? node : node.outerHTML).join('')
      + '</' + this.tag + '>';
  }
  querySelector(selector) {
    for (const node of this.children) {
      if (typeof node === 'string') continue;
      if (selector === node.tag || selector === '#' + node.id ||
          (selector.startsWith('.') && node.classes.includes(selector.slice(1)))) return node;
      const match = node.querySelector(selector);
      if (match) return match;
    }
    return null;
  }
}

class DOMParser {
  parseFromString(html) {
    const root = new Element('document');
    const stack = [root];
    const tokens = /<style\b[^>]*>[\s\S]*?<\/style>|<![^>]*>|<\/?[\w-]+\b[^>]*>|[^<]+/gi;
    for (const [token] of html.matchAll(tokens)) {
      const parent = stack.at(-1);
      if (token.startsWith('<!')) continue;
      if (token.startsWith('</')) {
        stack.pop();
      } else if (token.startsWith('<')) {
        const tag = token.match(/^<([\w-]+)/)[1];
        const node = new Element(tag, token.slice(0, token.indexOf('>') + 1));
        node.parent = parent;
        parent.append(node);
        if (tag === 'style') node.append(token.slice(node.opening.length, -'</style>'.length));
        else if (!['meta', 'img', 'link', 'br', 'hr', 'input'].includes(tag) && !token.endsWith('/>')) stack.push(node);
      } else {
        parent.append(token);
      }
    }
    return root;
  }
}

async function openPage(t, page, query, responses = []) {
  const parser = new DOMParser();
  let root = parser.parseFromString(readFileSync(web(page + '.html'), 'utf8'));
  let written = '';
  const writes = [];
  const requests = [];
  const document = {
    get body() { return root.querySelector('body') ?? root; },
    createElement: tag => new Element(tag),
    getElementById: id => root.querySelector('#' + id),
    querySelector: selector => root.querySelector(selector),
    open() { writes.push('open'); written = ''; },
    write(html) { writes.push('write'); written += html; },
    close() { writes.push('close'); root = parser.parseFromString(written); },
  };
  async function fetch(url, options = {}) {
    const response = responses[requests.length];
    requests.push({url, options});
    if (response instanceof Error) throw response;
    assert.ok(response, 'Unexpected fetch of ' + url);
    return response;
  }
  const status = document.getElementById(page + '-status');
  assert.ok(status);
  const location = {search: query};
  for (const [name, value] of Object.entries({document, location, DOMParser, fetch})) {
    const saved = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable: true, writable: true});
    t.after(() => saved ? Object.defineProperty(globalThis, name, saved) : delete globalThis[name]);
  }
  const script = web(page + '-page.js');
  script.searchParams.set('case', t.name);
  await import(script.href);
  return {document, status, writes, written, requests, paths: requests.map(call => call.url)};
}

async function checkDownload(t, link, label, name, type, contents) {
  assert.equal(link?.tag, 'a');
  t.after(() => URL.revokeObjectURL(link.href));
  assert.deepEqual(link.children, [label]);
  assert.equal(link.download, name);
  const blob = resolveObjectURL(link.href);
  assert.equal(blob.type, type);
  assert.equal(await blob.text(), contents);
}

const theme = {colors: {primary: '#123abc'}, brand: {logoSvg: '<svg><title>Example Co</title></svg>'}};

test('lineage renders the full table and themed navigation, escapes record text and downloads its CSV', async t => {
  const {document, paths, writes, written} = await openPage(t, 'lineage', search,
    [Response.json(record), Response.json(theme)]);
  assert.deepEqual(paths, [recordPath, themePath]);
  assert.deepEqual(writes, ['open', 'write', 'close']);
  assert.match(written, /<title>Data lineage — Compare &lt;Q&gt; &amp; &quot;A&quot;\?<\/title>/);
  assert.match(document.querySelector('.report-nav-title').outerHTML, /Data lineage — Compare &lt;Q&gt; &amp; "A"\?/);
  assert.ok(document.querySelector('.logo').outerHTML.includes(theme.brand.logoSvg));
  assert.match(document.querySelector('style').outerHTML, /#123abc/);
  assert.match(document.querySelector('#lineage-heading').outerHTML, />Data lineage<\/h1>/);
  assert.match(written, /<th>Tool call<\/th>/);
  const row = document.querySelector('#L1').outerHTML;
  assert.match(row, /Sales &lt; costs &amp; fees \[1\]/);
  assert.match(row, /A &quot;small&quot; &lt;decrease&gt;/);

  const links = document.querySelector('.report-nav-links');
  assert.equal(links.children.length, 1);
  await checkDownload(t, links.querySelector('#download-lineage'), 'Download lineage (CSV)',
    'lineage-' + id + '.csv', 'text/csv;charset=utf-8', lineageCsv(record));
});

for (const fallback of ['available', 'unavailable']) {
  test('lineage still renders when the primary theme fails and the fallback is ' + fallback, async t => {
    const backup = fallback === 'available' ? Response.json(theme) : new Response(null, {status: 404});
    const {paths, document} = await openPage(t, 'lineage', search,
      [Response.json(record), new Response('invalid JSON'), backup]);
    assert.deepEqual(paths, [recordPath, themePath, fallbackPath]);
    assert.ok(document.querySelector('#L1'));
    assert.equal(document.querySelector('style').outerHTML.includes('#123abc'), fallback === 'available');
    const link = document.querySelector('#download-lineage');
    t.after(() => URL.revokeObjectURL(link.href));
  });
}

test('graph posts the record CSV and displays and downloads the exact returned HTML', async t => {
  const graph = '<!doctype html><html><body><h1>Graph for Q7</h1></body></html>';
  const {document, requests, paths, writes, written} = await openPage(t, 'graph', search,
    [Response.json(record), new Response(graph)]);
  assert.deepEqual(paths, [recordPath, graphPath]);
  const {method, headers, body} = requests[1].options;
  assert.equal(method, 'POST');
  assert.equal(new Headers(headers).get('Content-Type'), 'text/csv');
  assert.equal(body, lineageCsv(record));
  assert.match(body, /"A ""small"" <decrease>"/);
  assert.deepEqual(writes, ['open', 'write', 'close']);
  assert.equal(written, graph);
  await checkDownload(t, document.body.querySelector('#download-graph'), 'Download lineage graph (HTML)',
    'lineage-graph-' + id + '.html', 'text/html;charset=utf-8', graph);
});

function checkMissing(result, paths) {
  assert.deepEqual(result.paths, paths);
  assert.deepEqual(result.writes, []);
  const {status} = result;
  assert.deepEqual(status.children, ['No such report.']);
  const link = status.parent.children[status.parent.children.indexOf(status) + 1];
  assert.equal(link.tag, 'a');
  assert.deepEqual(link.children, ['Ask another question']);
  assert.equal(link.href, './');
}

for (const page of ['lineage', 'graph']) {
  for (const query of ['?view=full', '?id=']) {
    test(page + ' shows the missing-report link without fetching for ' + query, async t => {
      checkMissing(await openPage(t, page, query), []);
    });
  }
  test(page + ' shows the missing-report link for an unknown id', async t => {
    checkMissing(await openPage(t, page, search, [new Response(null, {status: 404})]), [recordPath]);
  });
}

for (const [name, response] of [
  ['HTTP error', new Response(null, {status: 500})],
  ['invalid record JSON', new Response('{')],
  ['rejected fetch', new Error('offline')],
]) {
  test('lineage shows the missing-report link after ' + name, async t => {
    checkMissing(await openPage(t, 'lineage', search, [response]), [recordPath]);
  });
}

const generic = 'The lineage graph could not be made.';
const message = 'Could not read <reference> & "label".';
for (const [name, stage, response, expected] of [
  ['record server message', 'record', Response.json({message}, {status: 503}), message],
  ['record fetch rejection', 'record', new Error('offline'), generic],
  ['unreadable record JSON', 'record', new Response('{'), generic],
  ['graph server message', 'graph', Response.json({message}, {status: 404}), message],
  ['blank graph error message', 'graph', Response.json({message: '  '}, {status: 500}), generic],
  ['unreadable graph error body', 'graph', new Response('unavailable', {status: 502}), generic],
  ['graph fetch rejection', 'graph', new Error('offline'), generic],
]) {
  test('graph displays status text for ' + name, async t => {
    const responses = stage === 'record' ? [response] : [Response.json(record), response];
    const {status, document, paths, writes} = await openPage(t, 'graph', search, responses);
    assert.deepEqual(paths, stage === 'record' ? [recordPath] : [recordPath, graphPath]);
    assert.deepEqual(writes, []);
    assert.deepEqual(status.children, [expected === message ? 'Could not read &lt;reference&gt; &amp; "label".' : generic]);
    assert.equal(document.querySelector('a'), null);
  });
}
