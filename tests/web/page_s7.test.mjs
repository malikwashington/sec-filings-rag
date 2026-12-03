// PG7/PG8, design B1, B4–B5 and D. Browser I/O is local to each test.
// Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
import {describe, test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {setImmediate as nextTurn} from 'node:timers/promises';

const at = (path) => new URL(`../../web/${path}`, import.meta.url);
const read = (path) => readFileSync(at(path), 'utf8');
const markup = () => read('index.html').replace(/<!--[\s\S]*?-->/g, '');

// Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
function startTags(html) {
  return [...html.matchAll(/<([a-zA-Z][\w-]*)\b((?:"[^"]*"|'[^']*'|[^>"'])*)>/g)].map((match) => ({
    attributes: Object.fromEntries(
      [...match[2].matchAll(/([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g)]
        .map((attribute) => [attribute[1].toLowerCase(), attribute[2] ?? attribute[3] ?? attribute[4] ?? ''])),
  }));
}

// Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
describe('index.html (PG7)', () => {
  test('the ask page has no download-graph, report or records element', () => {
    const reportIds = ['download-graph', 'report', 'records'];
    const ids = startTags(markup()).map(tag => tag.attributes.id);
    assert.deepEqual(ids.filter(id => reportIds.includes(id)), []);
  });
});

// Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
const record = JSON.parse(readFileSync(new URL('../fixtures/s1/record.json', import.meta.url), 'utf8'));
let pageNumber = 0;

// Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
class Element extends EventTarget {
  constructor(attributes = {}) {
    super();
    this.dataset = {};
    this.hidden = 'hidden' in attributes;
    this.disabled = 'disabled' in attributes;
    this.value = attributes.value ?? '';
    this.textContent = '';
    this.children = [];
    this.id = attributes.id;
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
  toggleAttribute(key, force = !Object.hasOwn(this, key)) {
    if (force) this.setAttribute(key, '');
    else this.removeAttribute(key);
    return force;
  }
  fire(type) {
    const event = new Event(type, {cancelable: true});
    this.dispatchEvent(event);
    this['on' + type]?.(event);
  }
}

// Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
async function openPage(t) {
  const ids = new Map(startTags(markup()).filter(tag => tag.attributes.id)
    .map(({attributes}) => [attributes.id, new Element(attributes)]));
  const get = id => ids.get(id) ?? null;
  const form = new Element();
  form.elements = [];
  get('ask').form = form;

  const navigation = [];
  const unexpected = [];
  let poll;
  let pollsReceived = 0;
  const routes = new Map([
    ['/report/themes/eliza.json', () => Response.json({})],
    ['/api/options', () => Response.json({asking: true, model: 'test', forms: ['10-K'],
      examples: [{title: 'Revenue', question: 'Revenue?', tickers: ['NVDA'], forms: ['10-K'], period: ''}],
      limits: {max_tickers: 12, max_question_chars: 500, max_period_chars: 40}})],
    ['/api/companies', () => Response.json({companies: [{ticker: 'NVDA', name: 'NVIDIA'}]})],
    ['/api/records', () => Response.json([])],
    ['/api/ask', () => Response.json({submission_id: 'submission-1'})],
    ['/api/ask/submission-1', () => {
      pollsReceived++;
      return Response.json(poll);
    }],
    ['/api/record/q-alpha', () => Response.json({...record, question_id: 'q-alpha', status: poll.record_status})],
  ]);
  const document = {
    head: new Element(), body: new Element(), getElementById: get,
    querySelector: selector => selector === 'form' ? form : get(selector.slice(1)),
    createElement: () => new Element(),
  };
  const track = method => url => navigation.push([method, url]);
  const location = {search: '', assign: track('assign'), replace: track('replace'), set href(url) { track('href')(url); }};
  const history = {
    pushState: (_state, _title, url) => track('pushState')(url),
    replaceState: (_state, _title, url) => track('replaceState')(url),
  };
  const window = Object.assign(new EventTarget(), {open: track('open'), document, history});
  const locationProperty = {get: () => location, set: track('location')};
  Object.defineProperty(window, 'location', locationProperty);
  Object.defineProperty(document, 'location', locationProperty);
  const globals = {
    window, document, history, open: window.open,
    Option: class extends Element { constructor(text, value) { super({value}); this.textContent = text; } },
    async fetch(path) {
      const route = routes.get(path);
      if (!route) { unexpected.push(path); throw new Error('Unexpected request ' + path); }
      return route();
    },
  };
  window.fetch = globals.fetch;
  for (const [name, value] of Object.entries({...globals, location})) {
    const saved = Object.getOwnPropertyDescriptor(globalThis, name);
    const property = name === 'location' ? locationProperty : {value, writable: true};
    Object.defineProperty(globalThis, name, {...property, configurable: true});
    t.after(() => saved ? Object.defineProperty(globalThis, name, saved) : delete globalThis[name]);
  }
  t.mock.timers.enable({apis: ['setTimeout']});
  const app = at('app.js');
  app.searchParams.set('page-test', ++pageNumber);
  await import(app.href);
  t.after(() => assert.deepEqual(unexpected, [], 'all requests went to their page routes'));

  get('question').value = 'What was the revenue?';
  get('question').fire('input');
  async function submit(donePoll) {
    poll = donePoll;
    const before = pollsReceived;
    form.fire('submit');
    await nextTurn();
    t.mock.timers.runAll();
    await nextTurn();
    assert.equal(pollsReceived, before + 1, 'the submitted question reached its done poll');
  }
  return {get, navigation, submit};
}

describe('app.js (PG8)', () => {
  // Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
  test('a successful done poll assigns the report URL for its question_id', async t => {
    const {navigation, submit} = await openPage(t);
    await submit({status: 'done', record_status: 'ok', question_id: 'q-alpha'});
    assert.deepEqual(navigation, [['assign', 'report.html?id=q-alpha']]);
  });

  // Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
  test('a failed done poll shows the failure words without a question_id and navigates with one', async t => {
    const {get, navigation, submit} = await openPage(t);
    const failure = {status: 'done', record_status: 'failed', failure: 'internal_error'};
    await submit(failure);
    assert.deepEqual(navigation, []);
    assert.equal(get('status').textContent, 'This question failed. Something went wrong on this server. Tell the operator.');

    await submit({...failure, question_id: 'q-alpha'});
    assert.deepEqual(navigation, [['assign', 'report.html?id=q-alpha']]);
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
