import assert from 'node:assert/strict';
import {resolveObjectURL} from 'node:buffer';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';
import {lineageCsv, renderDocument} from '../../web/report/render.mjs';

const readJson = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const recordA = {
  ...readJson('../fixtures/s1/record.json'),
  question_id: 'q-alpha',
  question: 'What about <b>record-question</b>?',
  resolution: {companies: [{ticker: 'NVDA', name: '<b>record-company</b>'}]},
};
const failed = {...recordA, question_id: 'q-failed', status: 'failed', failure: '<b>record-failure</b>', sections: []};
const eliza = readJson('../../web/report/themes/eliza.json');
// Distinguish using the fallback response from silently using renderer defaults.
const fallbackTheme = {...readJson('../../web/report/theme.json'), brand: {reportLabel: 'Fallback filings'}};
const elizaPath = '/report/themes/eliza.json';
const fallbackPath = '/report/theme.json';
const graphPath = '/api/lineage-graph';
const graph = '<!doctype html>\r\n<title>“A & B” lineage</title>';
let pageNumber = 0;

class Element {
  constructor(tag, markupWrites) {
    this.tag = tag;
    this.markupWrites = markupWrites;
    this.children = [];
  }
  set innerHTML(value) { this.markupWrites.push(String(value)); }
  set textContent(value) { this.replaceChildren(String(value)); }
  get textContent() {
    return this.children.map(child => typeof child === 'string' ? child : child.textContent).join('');
  }
  setAttribute(name, value) { this[name] = String(value); }
  querySelector(selector) {
    return [...this.descendants()].find(el => '.' + el.className === selector) ?? null;
  }
  append(...children) {
    for (const child of children) {
      if (child instanceof Element) child.parentNode = child.parentElement = this;
      this.children.push(child);
    }
  }
  appendChild(child) { this.append(child); return child; }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  after(...children) {
    const siblings = this.parentNode.children;
    siblings.splice(siblings.indexOf(this) + 1, 0, ...children);
  }
  *descendants() {
    for (const child of this.children) {
      if (child instanceof Element) {
        yield child;
        yield* child.descendants();
      }
    }
  }
}

function shell() {
  const calls = [];
  const markupWrites = [];
  const createElement = tag => new Element(tag, markupWrites);
  const root = createElement('html');
  const body = root.appendChild(createElement('body'));
  const status = body.appendChild(createElement('p'));
  status.id = 'report-status';
  status.textContent = 'Loading the report…';
  const getElementById = id => [...root.descendants()].find(el => el.id === id) ?? null;
  const document = {
    documentElement: root, body, createElement, getElementById,
    createTextNode: value => String(value),
    querySelector(selector) {
      if (selector.startsWith('#')) return getElementById(selector.slice(1));
      if (selector === 'nav.report-nav') return this.nav ?? null;
      if (selector === 'nav.report-nav > .report-nav-top') return this.nav?.querySelector('.report-nav-top') ?? null;
      return body.querySelector(selector);
    },
    open() {
      calls.push('open');
      body.replaceChildren();
      this.nav = null;
      return this;
    },
    write(html) { calls.push('write'); this.written = html; },
    close() {
      calls.push('close');
      // Model the parts of the written report that receive live controls.
      if (this.written.includes('<nav class="report-nav">')) {
        this.nav = body.appendChild(createElement('nav'));
        this.nav.className = 'report-nav';
        if (this.written.includes('class="report-nav-top"')) {
          this.nav.appendChild(createElement('div')).className = 'report-nav-top';
        }
      }
      if (this.written.includes('class="csv-download"')) {
        body.appendChild(createElement('p')).className = 'csv-download';
      }
    },
  };
  return {document, calls, markupWrites};
}

async function openPage(t, search, {
  record = recordA, themeStatus = 200, graphResponse = () => new Response(graph),
} = {}) {
  const page = shell();
  const requests = [];
  const unexpected = [];
  const routes = new Map([
    [elizaPath, () => Response.json(eliza, {status: themeStatus})],
    [fallbackPath, () => Response.json(fallbackTheme)],
    [graphPath, graphResponse],
    [record ? '/api/record/' + encodeURIComponent(record.question_id) : '/api/record/missing',
      () => record ? Response.json(record) : new Response(null, {status: 404})],
  ]);
  async function fetch(path, init = {}) {
    requests.push({path, init});
    if (routes.has(path)) return routes.get(path)();
    unexpected.push(path);
    throw new Error('Unexpected request ' + path);
  }
  const {document} = page;
  const location = new URL('http://report.test/report.html' + search);
  document.location = location;
  const window = {document, location, fetch, URL, Blob};
  for (const [name, value] of Object.entries({document, location, window, fetch})) {
    const saved = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable: true, writable: true});
    t.after(() => saved ? Object.defineProperty(globalThis, name, saved) : delete globalThis[name]);
  }
  const createURL = URL.createObjectURL.bind(URL);
  t.mock.method(URL, 'createObjectURL', blob => {
    const url = createURL(blob);
    t.after(() => URL.revokeObjectURL(url));
    return url;
  });
  const script = new URL('../../web/report-page.js', import.meta.url);
  script.searchParams.set('test', ++pageNumber);
  await import(script.href);
  await nextTurn();
  assert.deepEqual(unexpected, []);
  for (const html of page.markupWrites) {
    assert.doesNotMatch(html, /record-(?:question|company|failure)/, 'record text assigned to innerHTML');
  }
  return {...page, requests};
}

async function checkReport(page, record, theme, graphHtml) {
  const {document, calls} = page;
  assert.deepEqual(calls, ['open', 'write', 'close']);
  assert.equal(document.written, renderDocument(record, theme, graphHtml));
  assert.doesNotMatch(document.written, /id=["']download-report["']|Ask a New Question/);
  const top = document.querySelector('nav.report-nav > .report-nav-top');
  const row = top.querySelector('.report-nav-download');
  assert.ok(row, 'download row in the live top bar');
  const [link, ask] = [...row.descendants()].filter(el => el.tag === 'a');
  assert.deepEqual([...document.body.descendants()].filter(el => el.id === 'download-report'), [link]);
  assert.equal(link.download, 'filing-report-' + record.question_id + '.html');
  assert.equal(link.textContent, 'Download Report (HTML)');
  assert.equal(ask.textContent, 'Ask a New Question');
  assert.equal(ask.href, './');
  const blob = resolveObjectURL(link.href);
  assert.ok(blob instanceof Blob, 'the live link points to a readable Blob URL');
  assert.equal(await blob.text(), document.written);
}

function checkGraphRequest(requests, record) {
  const posts = requests.filter(request => request.path === graphPath);
  assert.equal(posts.length, 1);
  const {init} = posts[0];
  assert.equal(init.method, 'POST');
  assert.equal(new Headers(init.headers).get('Content-Type'), 'text/csv;charset=utf-8');
  assert.equal(init.body, lineageCsv(record));
}

test('q-alpha writes the Eliza report and adds its download to the live top bar', async t => {
  const page = await openPage(t, '?id=q-alpha');
  assert.deepEqual(page.requests.map(r => r.path).sort(), ['/api/record/q-alpha', elizaPath, graphPath].sort());
  checkGraphRequest(page.requests, recordA);
  await checkReport(page, recordA, eliza, graph);
  const nav = page.document.written.match(/<nav\b[^>]*>(.*?)<\/nav>/s)[1];
  for (const label of ['Metrics', 'Summary', 'Figures', 'Sources', 'Lineage', 'Lookup']) {
    assert.ok(nav.includes('>' + label + '</a>'), label + ' link in the report bar');
  }
});

test('a graph error leaves the CSV download in the saved report and the graph page link live', async t => {
  const page = await openPage(t, '?id=q-alpha', {
    graphResponse: () => Response.json({message: 'Graph unavailable'}, {status: 503}),
  });
  checkGraphRequest(page.requests, recordA);
  await checkReport(page, recordA, eliza, undefined);
  assert.match(page.document.written, />Download lineage \(CSV\)<\/a>/);
  assert.doesNotMatch(page.document.written, /Download lineage graph \(HTML\)/);
  const links = [...page.document.querySelector('.csv-download').descendants()].filter(el => el.tag === 'a');
  assert.deepEqual(links.map(el => [el.textContent, el.href]), [
    ['Open data lineage', 'lineage.html?id=q-alpha'],
    ['Open lineage graph', 'graph.html?id=q-alpha'],
  ]);
});

test('an Eliza theme 404 uses the fallback theme', async t => {
  const page = await openPage(t, '?id=q-alpha', {themeStatus: 404});
  assert.deepEqual(page.requests.map(r => r.path).filter(path => path.startsWith('/report/')), [elizaPath, fallbackPath]);
  await checkReport(page, recordA, fallbackTheme, graph);
  assert.match(page.document.written, /class="report-nav-title">Fallback filings<\/span>/);
});

for (const [label, search] of [['no id', ''], ['record 404', '?id=missing']]) {
  test(label + ' keeps the shell with a message and a link to ask another question', async t => {
    const {document, calls, requests} = await openPage(t, search, {record: null});
    assert.deepEqual(requests.map(r => r.path).filter(path => path.startsWith('/api/record/')),
      search ? ['/api/record/missing'] : []);
    assert.deepEqual(calls, []);
    const status = document.getElementById('report-status');
    const links = [...document.body.descendants()].filter(el => el.tag === 'a' && el.textContent === 'Ask another question');
    assert.equal(links.length, 1);
    assert.equal(links[0].href, './');
    // The link can be inside the status paragraph or beside it.
    assert.equal(status.textContent.replace('Ask another question', '').trim(), 'No such report.');
  });
}

test('the record request and live lineage links encode spaces and slashes in the id', async t => {
  const record = {...recordA, question_id: 'q a/b'};
  const page = await openPage(t, '?id=q%20a%2Fb', {record});
  assert.ok(page.requests.some(r => r.path === '/api/record/q%20a%2Fb'));
  await checkReport(page, record, eliza, graph);
  const links = [...page.document.querySelector('.csv-download').descendants()].filter(el => el.tag === 'a');
  assert.deepEqual(links.map(el => el.href), ['lineage.html?id=q%20a%2Fb', 'graph.html?id=q%20a%2Fb']);
});

test('a failed record still has a rendered report and a download', async t => {
  const page = await openPage(t, '?id=q-failed', {
    record: failed, graphResponse: () => new Response(null, {status: 422}),
  });
  await checkReport(page, failed, eliza, undefined);
  assert.match(page.document.written, /This question failed: &lt;b&gt;record-failure&lt;\/b&gt;\./);
});
