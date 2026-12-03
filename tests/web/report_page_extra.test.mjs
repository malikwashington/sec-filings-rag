import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

const record = JSON.parse(readFileSync(new URL('../fixtures/s1/record.json', import.meta.url), 'utf8'));
// The URL id and the record's question_id deliberately differ.
const id = 'run+é&part=#2';
const encodedId = 'run%2B%C3%A9%26part%3D%232';
const recordPath = '/api/record/' + encodedId;
const elizaPath = '/report/themes/eliza.json';
const fallbackPath = '/report/theme.json';
const graphPath = '/api/lineage-graph';

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.style = {};
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(name, value) {
    if (name === 'style') this.style.cssText = value;
    else this[name] = value;
  }
}

function reportShell(omit) {
  const body = new Element('body');
  const status = new Element('p');
  body.append(status);
  status.after = link => body.append(link);
  const slots = new Map();
  const document = {
    body,
    createElement: tag => new Element(tag),
    getElementById: id => id === 'report-status' && body.children.includes(status) ? status : null,
    querySelector: selector => slots.get(selector) ?? null,
    open() { body.replaceChildren(); },
    write(html) { this.html = html; },
    close() {
      // Model only the slots where the live page attaches controls.
      const slot = (parent, tag, cls, selector) => {
        if (!parent || omit.includes(cls) || !this.html.includes('class="' + cls + '"')) return;
        const element = new Element(tag);
        parent.append(element);
        slots.set(selector, element);
        return element;
      };
      const nav = slot(body, 'nav', 'report-nav', 'nav.report-nav');
      const top = slot(nav, 'div', 'report-nav-top', 'nav.report-nav > .report-nav-top');
      if (top) {
        slot(top, 'a', 'logo', '.logo');
        slot(top, 'span', 'report-nav-title', '.report-nav-title');
        top.querySelector = document.querySelector;
      }
      slot(body, 'p', 'csv-download', '.csv-download');
    },
  };
  return document;
}

const unreadableJson = () => new Response('{');
const unavailable = () => Promise.reject(new TypeError('Connection lost'));

async function openPage(t, overrides = {}, omit = []) {
  const document = reportShell(omit);
  const requests = [];
  const routes = {
    [recordPath]: () => Response.json(record),
    [elizaPath]: () => Response.json({brand: {reportLabel: 'Primary theme', logoSvg: '<svg></svg>'}}),
    [graphPath]: () => new Response('<title>Lineage graph</title>'),
    ...overrides,
  };
  t.mock.method(globalThis, 'fetch', async path => {
    requests.push(path);
    return routes[path]();
  });
  const createURL = t.mock.method(URL, 'createObjectURL', () => 'blob:local-report');
  const location = {search: '?id=' + encodedId};
  for (const [name, value] of Object.entries({document, location})) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable: true});
    t.after(() => previous ? Object.defineProperty(globalThis, name, previous) : delete globalThis[name]);
  }
  const script = new URL('../../web/report-page.js', import.meta.url);
  script.searchParams.set('case', t.name);
  await import(script.href);
  assert.deepEqual(requests.filter(path => !Object.hasOwn(routes, path)), []);
  return {document, requests, createURL};
}

for (const [problem, response] of [
  ['rejected request', unavailable],
  ['invalid JSON', unreadableJson],
  ['null JSON', () => Response.json(null)],
]) {
  test('a record with ' + problem + ' leaves the shell and stops further requests', async t => {
    const {document, requests, createURL} = await openPage(t, {[recordPath]: response});
    assert.deepEqual(requests, [recordPath]);
    assert.equal(document.html, undefined);
    assert.equal(createURL.mock.callCount(), 0);
    const [status, home] = document.body.children;
    assert.equal(status, document.getElementById('report-status'));
    assert.equal(status.textContent, 'No such report.');
    assert.deepEqual([home.tag, home.href, home.textContent], ['a', './', 'Ask another question']);
  });
}

for (const [problem, response] of [
  ['cannot be fetched', unavailable],
  ['has invalid JSON', unreadableJson],
  ['is null', () => Response.json(null)],
]) {
  test('the fallback theme styles the report when the primary theme ' + problem, async t => {
    const {document, requests} = await openPage(t, {
      [elizaPath]: response,
      [fallbackPath]: () => Response.json({brand: {reportLabel: 'Fallback filing brief'}}),
    });
    assert.deepEqual(requests.filter(path => path.startsWith('/report/')), [elizaPath, fallbackPath]);
    assert.match(document.html, /class="report-nav-title">Fallback filing brief<\/span>/);
  });
}

test('the built-in report theme and graph download survive two unavailable themes', async t => {
  const {document, requests} = await openPage(t, {
    [elizaPath]: unavailable,
    [fallbackPath]: unreadableJson,
  });
  assert.deepEqual(requests.filter(path => path.startsWith('/report/')), [elizaPath, fallbackPath]);
  assert.match(document.html, /class="report-nav-title">RCA Report<\/span>/);
  assert.match(document.html, />Download lineage graph \(HTML\)<\/a>/);
});

for (const [problem, response] of [
  ['request rejects', unavailable],
  ['response body rejects', () => ({ok: true, text: unavailable})],
  ['response body is empty', () => new Response('')],
]) {
  test('the report keeps CSV and live graph access when the graph ' + problem, async t => {
    const {document, requests} = await openPage(t, {[graphPath]: response});
    assert.ok(requests.includes(graphPath));
    assert.match(document.html, />Download lineage \(CSV\)<\/a>/);
    assert.doesNotMatch(document.html, />Download lineage graph \(HTML\)<\/a>/);
    const links = document.querySelector('.csv-download').children.filter(node => node.tag === 'a');
    assert.ok(links.some(link => link.href === 'graph.html?id=' + encodedId));
  });
}

test('both new-tab links and the HTML filename use the requested id', async t => {
  const {document, createURL} = await openPage(t);
  const links = document.querySelector('.csv-download').children.filter(node => node.tag === 'a');
  assert.deepEqual(links.map(link => [link.href, link.target, link.rel]), [
    ['lineage.html?id=' + encodedId, '_blank', 'noopener'],
    ['graph.html?id=' + encodedId, '_blank', 'noopener'],
  ]);
  const top = document.querySelector('nav.report-nav > .report-nav-top');
  assert.equal(top.querySelector('.logo').style.gridRow, '1 / span 2');
  assert.equal(top.querySelector('.report-nav-title').style.gridRow, '1');
  const download = top.children.at(-1).children.find(node => node.id === 'download-report');
  assert.equal(download.download, 'filing-report-' + id + '.html');
  assert.equal(download.href, 'blob:local-report');
  assert.equal(createURL.mock.calls[0].arguments[0].type, 'text/html;charset=utf-8');
});

test('an unsupported record version still offers the error report for download', async t => {
  const {document} = await openPage(t, {
    [recordPath]: () => Response.json({...record, record_version: 'unsupported'}),
  });
  assert.match(document.html, /Unsupported record_version: unsupported/);
  assert.equal(document.querySelector('.csv-download'), null);
  const top = document.querySelector('nav.report-nav > .report-nav-top');
  assert.ok(top.children.at(-1).children.some(node => node.id === 'download-report'));
});

test('a bar without its top row receives the report download and ask link directly', async t => {
  const {document} = await openPage(t, {}, ['report-nav-top']);
  const row = document.querySelector('nav.report-nav').children.at(-1);
  assert.deepEqual(row.children.filter(node => node.tag === 'a').map(node => node.textContent),
    ['Download Report (HTML)', 'Ask a New Question']);
});

test('a top row without a logo or title still receives the download controls', async t => {
  const {document} = await openPage(t, {}, ['logo', 'report-nav-title']);
  const top = document.querySelector('nav.report-nav > .report-nav-top');
  const row = top.children.find(node => node.className === 'report-nav-download');
  assert.ok(row?.children.some(node => node.id === 'download-report'));
  assert.ok(row.children.some(node => node.href === './' && node.textContent === 'Ask a New Question'));
});

test('without a navigation bar the bottom ask link and lineage links still work', async t => {
  const {document, createURL} = await openPage(t, {}, ['report-nav']);
  assert.equal(createURL.mock.callCount(), 0);
  const [ask] = document.body.children.at(-1).children;
  assert.deepEqual([ask.href, ask.textContent], ['./', 'Ask a New Question']);
  const links = document.querySelector('.csv-download').children.filter(node => node.tag === 'a');
  assert.deepEqual(links.map(link => link.href), ['lineage.html?id=' + encodedId, 'graph.html?id=' + encodedId]);
});
