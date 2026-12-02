// PG7/PG8, design B1, B4–B5 and D. Browser I/O is local to each test.
import {describe, test} from 'node:test';
import assert from 'node:assert/strict';
import {resolveObjectURL} from 'node:buffer';
import {readFileSync} from 'node:fs';
import {registerHooks} from 'node:module';
import {setImmediate as nextTurn} from 'node:timers/promises';
import * as renderer from '../../web/report/render.mjs';

const at = (path) => new URL(`../../web/${path}`, import.meta.url);
const read = (path) => readFileSync(at(path), 'utf8');
const markup = () => read('index.html').replace(/<!--[\s\S]*?-->/g, '');

function startTags(html) {
  return [...html.matchAll(/<([a-zA-Z][\w-]*)\b((?:"[^"]*"|'[^']*'|[^>"'])*)>/g)].map((match) => ({
    name: match[1].toLowerCase(),
    index: match.index,
    end: match.index + match[0].length,
    attributes: Object.fromEntries(
      [...match[2].matchAll(/([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g)]
        .map((attribute) => [attribute[1].toLowerCase(), attribute[2] ?? attribute[3] ?? attribute[4] ?? ''])),
  }));
}

const shownText = (html) => html.replace(/<(script|style)\b[\s\S]*?<\/\1>/gi, ' ')
  .replace(/<[^>]*>/g, ' ').replace(/&amp;/g, '&').replace(/&nbsp;/g, ' ')
  .replace(/\s+/g, ' ').trim();

function byId(html, id) {
  const found = startTags(html).filter((tag) => tag.attributes.id === id);
  assert.equal(found.length, 1, `exactly one element with id "${id}"`);
  return found[0];
}

function contentOf(html, id) {
  const tag = byId(html, id);
  const close = html.indexOf(`</${tag.name}`, tag.end);
  assert.ok(close >= 0, id);
  return shownText(html.slice(tag.end, close));
}

function immediateParent(html, index) {
  const voidElements = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta',
                                'param', 'source', 'track', 'wbr']);
  const stack = [];
  for (const match of html.matchAll(/<(\/)?([a-zA-Z][\w-]*)\b(?:"[^"]*"|'[^']*'|[^>"'])*>/g)) {
    if (match.index >= index) break;
    const name = match[2].toLowerCase();
    if (match[1]) {
      const open = stack.map((tag) => tag.name).lastIndexOf(name);
      if (open >= 0) stack.length = open;
    } else if (!voidElements.has(name) && !match[0].endsWith('/>')) {
      stack.push({name, index: match.index});
    }
  }
  return stack.at(-1);
}

describe('index.html (PG7)', () => {
  test('download-graph is one hidden type=button button with the exact words', () => {
    const html = markup();
    const button = byId(html, 'download-graph');
    assert.equal(button.name, 'button');
    assert.equal(button.attributes.type, 'button');
    assert.equal(Object.hasOwn(button.attributes, 'hidden'), true);
    assert.equal(contentOf(html, 'download-graph'), 'Download lineage graph (HTML)');
  });

  test('download-graph is a direct child of the download-csv div, immediately after download-csv', () => {
    const html = markup();
    const csv = byId(html, 'download-csv');
    const graph = byId(html, 'download-graph');
    const csvParent = immediateParent(html, csv.index);
    const graphParent = immediateParent(html, graph.index);
    assert.equal(csvParent?.name, 'div');
    assert.equal(graphParent?.name, 'div');
    assert.equal(graphParent?.index, csvParent?.index, 'the buttons have the same parent div');
    const csvClose = html.indexOf('</button>', csv.end);
    assert.ok(csvClose >= 0 && csvClose < graph.index, 'download-csv comes first');
    assert.match(html.slice(csvClose + '</button>'.length, graph.index), /^\s*$/, 'no element or text between them');
  });
});

const fixture = JSON.parse(readFileSync(new URL('../fixtures/s1/record.json', import.meta.url), 'utf8'));
fixture.ledger = [];
fixture.sections[0].blocks[0].parts[0].text = '=change, "année"\r\nnext ';
const recordA = {...fixture, question_id: 'q-alpha'};
const recordB = {...fixture, question_id: 'q-beta', question: 'A different saved question?'};
const failed = {...fixture, question_id: 'q-failed', status: 'failed', sections: []};
const theme = {brand: 'Test filings'};
const graphHtml = '<!doctype html>\r\n<title>“A & B”</title>\n<script>const label = "<node>";</script>';
const reportHtml = '<!doctype html><title>Downloaded report</title>';
const fallback = 'The lineage graph could not be made.';
const graphPath = '/api/lineage-graph';

// When the app imports the renderer, observe its public exports. The CSV is made
// by the real renderer from a record with an unmatched call and a guarded cell.
export * from '../../web/report/render.mjs';
export let lineageCsv, renderDocument;
let pageNumber = 0;

class Element extends EventTarget {
  constructor(attributes = {}) {
    super();
    this.hidden = 'hidden' in attributes;
    this.disabled = 'disabled' in attributes;
    this.value = attributes.value ?? '';
    this.textContent = '';
    this.style = {};
    this.children = [];
    this.id = attributes.id;
  }
  get visible() {
    return !this.hidden && this.style.display !== 'none' && (this.parentElement?.visible ?? true);
  }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children = children; }
  get options() { return this.children; }
  after() {}
  remove() {}
  closest() { return this; }
  querySelectorAll() { return []; }
  contains(control) { return this.children.includes(control); }
  setAttribute(key, value) { this[key] = ['hidden', 'disabled'].includes(key) || String(value); }
  removeAttribute(key) { delete this[key]; }
  fire(type) {
    if (type === 'click' && this.disabled) return;
    const event = new Event(type, {cancelable: true});
    this.dispatchEvent(event);
    this['on' + type]?.(event);
  }
  click() { this.fire('click'); }
}

async function openPage(t, source) {
  const html = markup();
  const ids = new Map();
  const elements = new Map();
  for (const tag of startTags(html)) {
    const element = new Element(tag.attributes);
    element.parentElement = elements.get(immediateParent(html, tag.index)?.index);
    elements.set(tag.index, element);
    if (tag.attributes.id) ids.set(tag.attributes.id, element);
  }
  const get = id => ids.get(id) ?? null;
  const form = new Element();
  form.elements = [];
  get('ask').form = form;

  const calls = {csv: [], render: [], requests: [], downloads: [], navigation: [], unexpected: []};
  const routes = new Map([
    ['/report/themes/eliza.json', () => Response.json(theme)],
    ['/report/theme.json', () => Response.json(theme)],
    ['/api/options', () => Response.json({asking: true, model: 'test', forms: ['10-K'],
      examples: [{title: 'Revenue', question: 'Revenue?', tickers: ['NVDA'], forms: ['10-K'], period: ''}],
      limits: {max_tickers: 12, max_question_chars: 500, max_period_chars: 40}})],
    ['/api/companies', () => Response.json({companies: [{ticker: 'NVDA', name: 'NVIDIA'}]})],
    ['/api/records', () => Response.json([recordA, recordB, failed].map(r => ({id: r.question_id, status: r.status})))],
    ...[recordA, recordB, failed].map(r => ['/api/record/' + r.question_id, () => Response.json(r)]),
    [graphPath, () => new Response(graphHtml)],
  ]);
  const document = {
    head: new Element(), body: new Element(), getElementById: get,
    querySelector: selector => selector === 'form' ? form : get(selector.slice(1)),
    createElement(tag) {
      const element = new Element();
      if (tag.toLowerCase() === 'a') {
        element.addEventListener('click', () => {
          if (!element.download || element.target === '_blank') calls.navigation.push(element.href);
          if (element.download) {
            calls.downloads.push({name: element.download, blob: resolveObjectURL(element.href)});
            t.after(() => URL.revokeObjectURL(element.href));
          }
        });
      }
      return element;
    },
  };
  const navigate = value => calls.navigation.push(value);
  const location = {search: '?id=q-alpha', set href(value) { navigate(value); }, assign: navigate, replace: navigate};
  const window = Object.assign(new EventTarget(), {open: navigate, document, URL, Blob});
  Object.defineProperty(window, 'location', {get: () => location, set: navigate});
  Object.defineProperty(document, 'location', {get: () => location, set: navigate});
  const globals = {
    window, document, history: {pushState() {}, replaceState() {}},
    open: navigate, Option: class extends Element { constructor(text, value) { super({value}); this.textContent = text; } },
    async fetch(path, init) {
      const route = routes.get(path);
      if (!route) { calls.unexpected.push(path); throw new Error('Unexpected request ' + path); }
      if (path === graphPath) calls.requests.push({path, init});
      return route();
    },
  };
  window.fetch = globals.fetch;
  for (const [name, value] of Object.entries({...globals, location})) {
    const saved = Object.getOwnPropertyDescriptor(globalThis, name);
    const property = name === 'location' ? {get: () => location, set: navigate} : {value, writable: true};
    Object.defineProperty(globalThis, name, {...property, configurable: true});
    t.after(() => saved ? Object.defineProperty(globalThis, name, saved) : delete globalThis[name]);
  }
  // The production helper schedules URL revocation. It needs no real clock.
  t.mock.timers.enable({apis: ['setTimeout']});
  lineageCsv = record => { calls.csv.push(record); return renderer.lineageCsv(record); };
  renderDocument = (...args) => {
    if (args[0] == null) return renderer.renderDocument(...args); // startup theme
    calls.render.push(args);
    return reportHtml;
  };
  const app = at('app.js');
  app.searchParams.set('page-test', ++pageNumber);
  const hook = registerHooks({
    resolve(specifier, context, next) {
      const result = next(specifier, context);
      if (result.url === at('report/render.mjs').href) return {url: import.meta.url, shortCircuit: true};
      return result;
    },
    load(url, context, next) {
      if (url === app.href && source !== undefined) return {source, format: 'module', shortCircuit: true};
      return next(url, context);
    },
  });
  try { await import(app.href); } finally { hook.deregister(); }

  t.after(() => {
    assert.deepEqual(calls.navigation, [], 'no tab or location navigation');
    assert.deepEqual(calls.unexpected, [], 'all requests went to their page routes');
  });
  function click(id) {
    const button = get(id);
    assert.ok(button, 'page has #' + id);
    assert.ok(button.visible && !button.disabled, '#' + id + ' is available to the reader');
    button.click();
  }
  function select(id) {
    get('records').value = id;
    get('records').fire('change');
    return nextTurn();
  }
  return {get, form, calls, routes, click, select};
}

function checkRequest(calls) {
  assert.equal(calls.requests.length, 1, 'one graph POST for the click');
  assert.deepEqual(calls.csv, [recordA], 'use the renderer’s lineageCsv for the clicked record');
  const {path, init} = calls.requests[0];
  assert.equal(path, graphPath);
  assert.equal(init.method, 'POST');
  assert.equal(new Headers(init.headers).get('Content-Type'), 'text/csv;charset=utf-8');
  assert.equal(init.body, renderer.lineageCsv(recordA), 'preserve every character of the downloadable CSV');
}

async function checkDownload(calls, name, content) {
  assert.equal(calls.downloads.length, 1, 'one file saved by the real download helper');
  const saved = calls.downloads[0];
  assert.equal(saved.name, name);
  assert.ok(saved.blob instanceof Blob, 'the clicked download URL belongs to a Blob');
  assert.equal(saved.blob.type, 'text/html;charset=utf-8');
  assert.equal(await saved.blob.text(), content);
}

const brokenBody = () => new Response(new ReadableStream({
  start(controller) { controller.error(new Error('read failed')); },
}));
const offline = () => { throw new Error('offline'); };

describe('app.js (PG8)', () => {
  test('both buttons obtain the fetch path from the literal graph route', async t => {
    // Change only complete path literals in argument position. If a click uses
    // concatenation, a dead literal elsewhere cannot make that click reach the probe.
    const probe = '/api/test-literal-path';
    const literal = /(\(\s*)(['"`])\/api\/lineage-graph\2(?=\s*[,)])/g;
    const original = read('app.js');
    const source = original.replace(literal, (_, prefix, quote) => prefix + quote + probe + quote);
    assert.ok(source !== original, 'a call names the complete graph path literally');
    const {routes, click} = await openPage(t, source);
    let posts = 0;
    routes.set(probe, () => { posts++; return new Response(graphHtml); });
    for (const [index, id] of ['download-graph', 'download-html'].entries()) {
      click(id);
      await nextTurn();
      assert.equal(posts, index + 1, id + ' used the path literal');
    }
  });

  for (const [button, name] of [['download-graph', 'lineage-graph'], ['download-html', 'filing-report']]) {
    test(button + ' keeps the clicked record, CSV and HTML together until the file is saved', async t => {
      const {calls, routes, click, select, get} = await openPage(t);
      let finish;
      routes.set(graphPath, () => new Promise(resolve => { finish = resolve; }));
      click(button);
      await nextTurn();
      checkRequest(calls);
      assert.deepEqual(calls.render, [], 'wait for the graph before rendering the report');
      assert.deepEqual(calls.downloads, [], 'wait for the graph before downloading');
      await select(recordB.question_id);
      assert.equal(get('report').innerHTML, renderer.renderBody(recordB), 'the page now displays the other record');
      finish(new Response(graphHtml));
      await nextTurn();
      const report = button === 'download-html';
      assert.deepEqual(calls.render, report ? [[recordA, theme, graphHtml]] : []);
      await checkDownload(calls, name + '-q-alpha.html', report ? reportHtml : graphHtml);
      assert.equal(get('report').innerHTML, renderer.renderBody(recordB), 'finishing the download preserves the selection');
    });
  }

  test('a failed graph click shows the error or fallback and saves nothing', async t => {
    const {calls, routes, click, get} = await openPage(t);
    for (const [label, response, message] of [
      ['server message', () => Response.json({error: 'bad_lineage', message: 'bad row'}, {status: 400}), 'bad row'],
      ['no server message', () => Response.json({error: 'bad_lineage'}, {status: 400}), fallback],
      ['non-JSON error', () => new Response('unavailable', {status: 503}), fallback],
      ['network error', offline, 'offline'],
      ['thrown value without message', () => { throw {}; }, fallback],
      ['unreadable success body', brokenBody, 'read failed'],
    ]) {
      routes.set(graphPath, response);
      get('status').textContent = 'Waiting for ' + label;
      click('download-graph');
      await nextTurn();
      assert.equal(get('status').textContent, message, label);
      assert.deepEqual(calls.downloads, [], label);
      assert.deepEqual(calls.render, [], label);
    }
  });

  test('the report still downloads after HTTP, network and body-read failures', async t => {
    const {calls, routes, click} = await openPage(t);
    for (const response of [
      () => Response.json({error: 'bad_lineage', message: 'bad row'}, {status: 400}), offline, brokenBody,
    ]) {
      routes.set(graphPath, response);
      for (const key of ['requests', 'csv', 'render', 'downloads']) calls[key].length = 0;
      click('download-html');
      await nextTurn();
      checkRequest(calls);
      assert.deepEqual(calls.render, [[recordA, theme, undefined]], 'explicit third argument after graph failure');
      await checkDownload(calls, 'filing-report-q-alpha.html', reportHtml);
    }
  });

  test('all four buttons follow the displayed record through selection, load failure and a new question', async t => {
    const {get, form, select, routes} = await openPage(t);
    function visibility(hidden, phase) {
      for (const id of ['print', 'download-html', 'download-csv', 'download-graph']) {
        const element = get(id);
        assert.ok(element, 'page has #' + id);
        assert.equal(!element.visible, hidden, phase + ' #' + id);
      }
    }
    visibility(false, 'ok record');
    await select(failed.question_id);
    visibility(true, 'failed record');
    await select(recordB.question_id);
    visibility(false, 'second ok record');
    let finish;
    routes.set('/api/record/unavailable', () => new Promise(resolve => { finish = resolve; }));
    await select('unavailable');
    visibility(true, 'loading another record');
    finish(Response.json({message: 'missing'}, {status: 404}));
    await nextTurn();
    visibility(true, 'record load failed');
    await select(recordA.question_id);
    visibility(false, 'back on an ok record');
    get('examples').value = '0';
    get('examples').fire('change');
    let finishAsk;
    routes.set('/api/ask', () => new Promise(resolve => { finishAsk = resolve; }));
    form.fire('submit');
    await nextTurn();
    assert.equal(typeof finishAsk, 'function', 'the page submitted a question');
    visibility(true, 'while the question request is pending');
    finishAsk(Response.json({message: 'busy'}, {status: 429}));
    await nextTurn();
    visibility(true, 'question request failed');
  });

  test('DELIBERATE PIN: markup sinks throughout the module accept only the existing rendered page or a clear', () => {
    const source = read('app.js').replace(/\[\s*(['"])innerHTML\1\s*\]/g, '.innerHTML');
    for (const match of source.matchAll(/\.\s*innerHTML\s*([-+*/%&|^]?=)(?!=)\s*([^;\n]*)/g)) {
      assert.equal(match[1], '=');
      assert.match(match[2], /^(?:(?:[\w$]+\s*\.\s*)?renderBody\s*\([^()]*\)|''|""|``)\s*$/);
    }
    assert.doesNotMatch(source, /\b(?:outerHTML|insertAdjacentHTML|DOMParser|createContextualFragment|srcdoc|setHTML\w*)\b|\bdocument\s*\.\s*write(?:ln)?\s*\(/);
  });
});
