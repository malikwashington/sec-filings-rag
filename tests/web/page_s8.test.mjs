// S8 C4, PG9–PG11. The page runs with local records and an in-memory fetch.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {describe, test} from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';
import {buildAskBody, validateForm} from '../../web/page.mjs';

const web = path => new URL('../../web/' + path, import.meta.url);
const limits = {max_tickers: 12, max_question_chars: 500, max_period_chars: 40};
const form = {question: '  How did revenue change? ', period: ' FY 2025 ',
              tickers: [], forms: ['10-Q', '10-K']};

describe('PG9 page.mjs', () => {
  test('empty company scope is valid and still reports unrelated field errors', () => {
    assert.deepEqual(validateForm(form, limits), {});
    assert.deepEqual(validateForm({...form, question: ' ', forms: [], period: '!'}, limits), {
      question: 'Type a question.', forms: 'Choose at least one kind of filing.',
      period: 'Use letters, numbers and spaces in the period.',
    });
  });

  test('DELIBERATE PIN — company cap includes the limit and names the configured maximum', () => {
    for (const max of [12, 3]) {
      const configured = {...limits, max_tickers: max};
      const tickers = Array.from({length: max}, (_, i) => 'T' + i);
      for (const chosen of [tickers.slice(0, 1), tickers]) {
        assert.deepEqual(validateForm({...form, tickers: chosen}, configured), {});
      }
      assert.deepEqual(validateForm({...form, tickers: [...tickers, 'EXTRA']}, configured),
        {tickers: `Choose at most ${max} companies.`});
    }
  });

  test('DELIBERATE PIN — ask body preserves the five wire fields for open and narrowed questions', () => {
    for (const tickers of [[], ['RF', 'KEY']]) {
      const body = buildAskBody({...form, tickers, mode: 'workflow'}, 'submission-123');
      assert.deepEqual(body, {question: 'How did revenue change?', tickers, forms: ['10-Q', '10-K'],
                              period: 'FY 2025', submission_id: 'submission-123'});
    }
  });
});

// Small element tree shared by the markup checks and the app fixture. Keep the
// origin of each text node so append(string) cannot masquerade as textContent.
class Element extends EventTarget {
  constructor(tag, attrs = {}) {
    super();
    Object.assign(this, attrs);
    this.tag = tag;
    this.hidden = 'hidden' in attrs;
    this.disabled = 'disabled' in attrs;
    this.open = 'open' in attrs;
    this.value = attrs.value ?? '';
    this.style = {};
    this.dataset = {};
    this.nodes = [];
  }
  get children() { return this.nodes.filter(node => node instanceof Element); }
  get elements() { return this.querySelectorAll('input,textarea,select,button'); }
  get form() { return this.closest('form'); }
  get options() { return this.children; }
  get textContent() { return this.nodes.map(node => node.textContent).join(''); }
  set textContent(value) { this.nodes = [{textContent: String(value), fromTextContent: true}]; }
  // Keep markup writes observable even if the app overwrites them with text later.
  set innerHTML(value) {
    this.nodes = [];
    if (value) this.wroteMarkup = true;
  }
  set outerHTML(value) { if (value) this.wroteMarkup = true; }
  insertAdjacentHTML(position, value) { if (value) this.wroteMarkup = true; }
  get visible() {
    return !this.hidden && this.style.display !== 'none' && (this.parentElement?.visible ?? true);
  }
  setAttribute(name, value) {
    this[name] = ['hidden', 'open', 'disabled'].includes(name) || String(value);
  }
  removeAttribute(name) { delete this[name]; }
  toggleAttribute(name, force = !this[name]) {
    if (force) this.setAttribute(name, '');
    else this.removeAttribute(name);
    return force;
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node instanceof Element) node.parentElement = this;
      this.nodes.push(typeof node === 'string' ? {textContent: node} : node);
    }
  }
  appendChild(node) { this.append(node); return node; }
  prepend(...nodes) {
    const previous = this.nodes;
    this.nodes = [];
    this.append(...nodes);
    this.nodes.push(...previous);
  }
  replaceChildren(...nodes) { this.nodes = []; this.append(...nodes); }
  after(node) {
    const parent = this.parentElement;
    parent.nodes.splice(parent.nodes.indexOf(this) + 1, 0, node);
    node.parentElement = parent;
  }
  remove() {
    if (!this.parentElement) return;
    this.parentElement.nodes = this.parentElement.nodes.filter(node => node !== this);
    this.parentElement = null;
  }
  matches(selector) {
    return selector === '*' || selector === this.tag || (this.id && selector === '#' + this.id);
  }
  querySelectorAll(selector) {
    const selectors = selector.split(',').map(part => part.trim());
    return this.children.flatMap(child =>
      [...(selectors.some(part => child.matches(part)) ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  contains(node) { return node === this || this.children.some(child => child.contains(node)); }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  focus() {}
  fire(type) {
    const event = new Event(type, {cancelable: true, bubbles: true});
    Object.defineProperty(event, 'target', {value: this});
    for (let element = this; element; element = element.parentElement) {
      element.dispatchEvent(event);
      element['on' + type]?.(event);
      if (event.cancelBubble) break;
    }
    return !event.defaultPrevented;
  }
  click() {
    if (!this.disabled && this.fire('click') && this.tag === 'button' && this.type !== 'button') {
      this.form?.fire('submit');
    }
  }
}

function pageTree() {
  const html = readFileSync(web('index.html'), 'utf8')
    .replace(/<!--[\s\S]*?-->/g, '').replace(/(<(style|script)\b[^>]*>)[\s\S]*?(<\/\2>)/gi, '$1$3');
  const stack = [new Element('document')];
  const voidTags = new Set('area base br col embed hr img input link meta param source track wbr'.split(' '));
  const tokens = /<(!doctype\b[^>]*|\/?[\w-]+\b(?:"[^"]*"|'[^']*'|[^>"'])*)>|([^<]+)/gi;
  for (const [, tag, words] of html.matchAll(tokens)) {
    if (words !== undefined) { stack.at(-1).append(words); continue; }
    if (tag.startsWith('!')) continue;
    if (tag.startsWith('/')) {
      const index = stack.map(node => node.tag).lastIndexOf(tag.slice(1).trim().toLowerCase());
      if (index > 0) stack.length = index;
      continue;
    }
    const [, name, rest] = tag.match(/^([\w-]+)([\s\S]*)$/);
    const attrs = {};
    for (const [, key, double, single, bare] of rest.matchAll(/([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
      attrs[key.toLowerCase()] = double ?? single ?? bare ?? '';
    }
    const node = new Element(name.toLowerCase(), attrs);
    stack.at(-1).append(node);
    if (!voidTags.has(node.tag)) stack.push(node);
  }
  return stack[0];
}

function byId(tree, id) {
  const found = tree.querySelectorAll('#' + id);
  assert.equal(found.length, 1, 'exactly one #' + id);
  return found[0];
}

const picker = ['company-search', 'company-matches', 'company-count', 'company-chips'];
describe('PG10 index.html', () => {
  test('DELIBERATE PIN — the existing ids occur once, with one question box and the local app module', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const tree = pageTree();
    // Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
    for (const id of [...picker, 'form-10-K', 'form-10-Q', 'period', 'period-hint', 'question',
      'question-count', 'examples', 'ask', 'model-line', 'status']) byId(tree, id);
    const ids = tree.querySelectorAll('*').map(node => node.id).filter(Boolean);
    assert.equal(new Set(ids).size, ids.length);
    assert.deepEqual(tree.querySelectorAll('textarea'), [byId(tree, 'question')]);
    const base = new URL('https://page.invalid/index.html');
    const scripts = tree.querySelectorAll('script').filter(script =>
      script.src && new URL(script.src, base).href === new URL('app.js', base).href);
    assert.deepEqual(scripts.map(script => script.type), ['module']);
  });

  test('hidden closed picker has its summary and encloses the existing company controls', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
    const tree = pageTree();
    const narrow = byId(tree, 'narrow');
    assert.equal(narrow.tag, 'details');
    assert.equal(narrow.hidden, true);
    assert.equal(narrow.open, false);
    const summaries = narrow.children.filter(node => node.tag === 'summary');
    assert.deepEqual(summaries.map(node => node.textContent.trim()), ['Narrow to companies']);
    // PG10 moves the existing PG3/PG7 fieldset, label and controls unchanged.
    for (const id of picker) {
      const element = byId(tree, id);
      assert.ok(narrow.contains(element), id);
      assert.equal(element.tag, id === 'company-search' ? 'input' : 'div', id);
    }
    const group = byId(tree, 'company-search').closest('fieldset');
    assert.ok(group && narrow.contains(group), 'the company fieldset moves with the picker');
    assert.ok(group.children.some(node => node.tag === 'legend' && node.textContent.trim() === 'Companies'));
    assert.ok(narrow.querySelectorAll('label').some(label => label.for === 'company-search'
      && label.textContent.trim() === 'Search by name or ticker'));
    for (const id of ['form-10-K', 'form-10-Q', 'question', 'period', 'examples', 'ask']) {
      assert.ok(!narrow.contains(byId(tree, id)), '#' + id + ' stays outside the hidden picker');
    }
  });

  // Revised 2026-12-02: ask/report split (docs/superpowers/specs/2026-12-02-ask-report-split-design.md)
  test('the ask page has no resolved companies, report actions, report, or earlier records', () => {
    const tree = pageTree();
    const removedIds = ['resolved', 'resolved-chips', 'print', 'download-html', 'download-csv',
      'download-graph', 'report', 'records'];
    assert.deepEqual(removedIds.filter(id => tree.querySelector('#' + id)), []);
  });
});

const companies = [
  {ticker: 'KEY', name: 'Key <Group> & Co.'}, {ticker: 'RF', name: 'Regions Financial'},
  {ticker: 'HBAN', name: 'Huntington Bancshares'}, {ticker: 'NVDA', name: 'NVIDIA'},
];
const fixture = JSON.parse(readFileSync(new URL('../fixtures/s1/record.json', import.meta.url), 'utf8'));
const named = {v: 1, companies: [{...companies[2], how: 'ticker', text: 'HBAN'}], sectors: [],
               not_in_corpus: [], table_sha256: 'a'.repeat(64)};
const sector = {...named, companies: [], sectors: [
  {label: 'Regional Banks', text: 'regional banks', tickers: ['KEY', 'RF']},
  {label: 'Semiconductors', text: 'semiconductors', tickers: ['NVDA']},
]};
function record(id, extra, tickers = []) {
  return {...fixture, question_id: id, scope: {...fixture.scope, tickers}, ...extra};
}

let sequence = 0;
async function openPage(t, entries, {freshAsk = false, asking = true} = {}) {
  t.mock.timers.enable({apis: ['setTimeout', 'setInterval']});
  const tree = pageTree();
  const get = id => tree.querySelector('#' + id);
  // Supply the three PG10 hooks independently when testing PG11 on an older page.
  if (!get('narrow')) tree.querySelector('form').append(new Element('details', {id: 'narrow', hidden: ''}));
  if (!get('resolved')) get('status').after(new Element('section', {id: 'resolved', hidden: ''}));
  if (!get('resolved-chips')) get('resolved').append(new Element('div', {id: 'resolved-chips'}));
  const document = Object.assign(tree, {
    head: tree.querySelector('head'), body: tree.querySelector('body'), getElementById: get,
    createElement: tag => new Element(tag),
    createTextNode: text => ({textContent: text}),
    createDocumentFragment: () => new Element('fragment'),
  });
  const location = {search: freshAsk ? '' : '?id=' + entries[0].question_id};
  const requests = [];
  const jobs = new Map();
  const unexpected = [];
  const fetch = async (url, init) => {
    if (url === '/api/options') return Response.json({asking, mode: asking ? 'workflow' : null,
      model: asking ? 'stand-in' : null, limits, forms: ['10-K', '10-Q'], metrics: [], examples: []});
    if (url === '/api/companies') return Response.json({named: true, companies: companies.map(company => ({
      ...company, forms: {'10-K': 1}, first_filed: '2025-01-01', last_filed: '2025-01-01',
    }))});
    if (url === '/api/records') return Response.json(freshAsk ? [] : entries.map(r => ({id: r.question_id, status: r.status})));
    if (url === '/report/themes/eliza.json' || url === '/report/theme.json') return Response.json({});
    if (url === '/api/ask') {
      requests.push(init);
      const {submission_id} = JSON.parse(init?.body ?? '{}');
      return new Promise(resolve => jobs.set(submission_id, {
        accept: () => resolve(Response.json({submission_id, status: 'pending'}, {status: 202})),
        cancel: () => resolve(Response.json({error: 'busy', message: 'Another question is running.'}, {status: 429})),
        polls: 0, result: null,
      }));
    }
    if (url.startsWith('/api/ask/')) {
      const submission_id = decodeURIComponent(url.slice('/api/ask/'.length));
      const job = jobs.get(submission_id);
      if (job) {
        job.polls++;
        const result = job.result;
        return Response.json(result ? {submission_id, status: 'done', record_status: result.status,
          question_id: result.question_id, outcome: result.outcome, failure: null, detail: null, seconds: 3}
          : {submission_id, status: 'pending', seconds: 1.5});
      }
    }
    const item = entries.find(r => url === '/api/record/' + r.question_id);
    if (item) return Response.json(item);
    unexpected.push(url);
    throw new Error('Unexpected request ' + url);
  };
  const window = Object.assign(new EventTarget(), {document, location, fetch,
    setTimeout, clearTimeout, setInterval, clearInterval});
  const originals = new Map();
  for (const [key, value] of Object.entries({window, document, location, history: {pushState() {}}, fetch,
    Option: class extends Element {
      constructor(words, value) { super('option', {value}); this.textContent = words; }
    },
  })) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, {value, configurable: true, writable: true});
  }
  t.after(async () => {
    for (const job of jobs.values()) job.cancel();
    await nextTurn();
    for (const [key, old] of originals) {
      if (old) Object.defineProperty(globalThis, key, old);
      else delete globalThis[key];
    }
    assert.deepEqual(unexpected, []);
  });
  const app = web('app.js');
  app.searchParams.set('s8-test', ++sequence);
  await import(app.href);
  await nextTurn();
  return {get, requests, jobs, async select(id) {
    get('records').value = id;
    get('records').fire('change');
    await nextTurn();
  }};
}

function checkChips(get, tickers) {
  const chips = get('resolved-chips');
  assert.ok(chips.visible && get('resolved').visible, 'resolved companies visible');
  const buttons = chips.querySelectorAll('button').filter(button => button.visible);
  assert.deepEqual(buttons.map(button => button.textContent.trim()).sort(),
    tickers.map(ticker => 'Remove ' + ticker).sort());
  // Check text actually attached to the chip tree, including detached-then-appended labels.
  function chipWords(node) {
    if (node instanceof Element) {
      assert.ok(!node.wroteMarkup, 'chip words must not pass through a markup sink');
      return node.visible ? node.nodes.map(chipWords).join('') : '';
    }
    if (node.textContent.trim()) assert.ok(node.fromTextContent, 'chip words written with textContent');
    return node.textContent;
  }
  const words = chipWords(chips);
  for (const {ticker, name} of companies) {
    assert.equal(words.split(name + ' (' + ticker + ')').length - 1, tickers.includes(ticker) ? 1 : 0,
      'one label per covered company: ' + ticker);
  }
  for (const ticker of tickers) {
    const label = companies.find(company => company.ticker === ticker).name + ' (' + ticker + ')';
    let chip = buttons.find(button => button.textContent.trim() === 'Remove ' + ticker);
    while (chip !== chips && !chipWords(chip).includes(label)) chip = chip.parentElement;
    assert.equal(chip.querySelectorAll('button').filter(button => button.visible).length, 1,
      'the chip for ' + ticker + ' contains its own Remove button');
    assert.ok(chipWords(chip).includes(label));
  }
}

function removeChip(get, ticker) {
  const button = get('resolved-chips').querySelectorAll('button')
    .find(node => node.visible && node.textContent.trim() === 'Remove ' + ticker);
  assert.ok(button, 'can remove ' + ticker + ' from the displayed answer');
  button.click();
}

function checkPicker(get, remaining) {
  assert.ok(get('narrow').visible, 'picker is revealed');
  const checked = get('narrow').querySelectorAll('input').filter(input => input.checked).map(input => input.value);
  const shown = get('company-chips').textContent;
  for (const {ticker} of companies) {
    assert.equal(checked.includes(ticker) || shown.includes(ticker), remaining.includes(ticker),
      'picker selection for ' + ticker);
  }
}

async function ask(page, expectedRequestCount, tickers) {
  page.get('question').value = 'Compare revenue.';
  page.get('question').fire('input');
  assert.equal(page.get('ask').disabled, false, 'the reader can submit with this scope');
  page.get('ask').click();
  await nextTurn();
  assert.equal(page.requests.length, expectedRequestCount, 'one POST per explicit Ask');
  const request = page.requests.at(-1);
  assert.equal(request.method, 'POST');
  const body = JSON.parse(request.body);
  assert.deepEqual(body.tickers.sort(), [...tickers].sort());
  return page.jobs.get(body.submission_id);
}

async function nextPoll(t, job) {
  const previous = job.polls;
  t.mock.timers.tick(1500);
  await nextTurn();
  assert.ok(job.polls > previous, 'the app polled the accepted submission');
}

describe('PG11 app.js', () => {
  test('workflow tickers take precedence and chip labels and buttons use literal text', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
    const {get} = await openPage(t, [record('workflow', {
      workflow: {scope: {tickers: ['KEY', 'RF'], how: 'candidate_search',
        candidates: [{ticker: 'NVDA', hits: 1, best_rank: 12}]}}, resolution: named,
    })]);
    checkChips(get, ['KEY', 'RF']);
  });

  test('saved workflow companies are visible with asking switched off', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
    const {get} = await openPage(t, [record('saved', {
      workflow: {scope: {tickers: ['RF', 'KEY']}}, resolution: null,
    })], {asking: false});
    checkChips(get, ['RF', 'KEY']);
  });

  test('resolution supplies named companies and sector members on successive saved records', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
    const {get, select} = await openPage(t, [record('named', {workflow: null, resolution: named}),
      record('sector', {workflow: null, resolution: sector})]);
    checkChips(get, ['HBAN']);
    await select('sector');
    checkChips(get, ['KEY', 'RF', 'NVDA']);
  });

  test('empty workflow scope, null resolution, and older records hide previously visible chips', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
    const {get, select} = await openPage(t, [record('has-chips', {resolution: named, workflow: null}),
      record('empty-scope', {workflow: {scope: {tickers: []}}, resolution: named}),
      record('unavailable', {workflow: null, resolution: {...named, companies: [],
        not_in_corpus: [{ticker: 'ABC', name: 'Absent', text: 'ABC'}]}}),
      record('null', {workflow: null, resolution: null}), {...fixture, question_id: 'old'}]);
    for (const id of ['empty-scope', 'unavailable', 'null', 'old']) {
      await select('has-chips');
      checkChips(get, ['HBAN']);
      await select(id);
      assert.equal(get('resolved').visible, false, id);
    }
  });

  test('viewing covered companies leaves the next Ask unscoped until the reader narrows it', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
    const page = await openPage(t, [record('sector', {workflow: null, resolution: sector})]);
    checkChips(page.get, ['KEY', 'RF', 'NVDA']);
    assert.equal(page.get('narrow').visible, false);
    await ask(page, 1, []);
    assert.equal(page.get('resolved').visible, false);
  });

  test('Remove narrows only the next explicit Ask and hides resolved companies while asking', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
    const banks = record('banks', {workflow: {scope: {tickers: ['KEY', 'RF', 'HBAN']}}, resolution: null});
    const narrowed = record('follow-up', {workflow: {scope: {tickers: ['HBAN']}}, resolution: null}, ['HBAN']);
    const page = await openPage(t, [banks, narrowed], {freshAsk: true});
    const {get, requests} = page;
    assert.equal(get('narrow').visible, false, 'picker hidden on startup');
    const first = await ask(page, 1, []);
    first.result = banks;
    first.accept();
    await nextTurn();
    if (!first.polls) await nextPoll(t, first);
    checkChips(get, ['KEY', 'RF', 'HBAN']);
    assert.equal(get('narrow').visible, false, 'displaying an answer keeps the picker hidden');

    for (const [removed, remaining] of [['RF', ['KEY', 'HBAN']], ['KEY', ['HBAN']]]) {
      removeChip(get, removed);
      await nextTurn();
      t.mock.timers.tick(1500);
      await nextTurn();
      assert.equal(requests.length, 1, 'removal does not ask');
      checkPicker(get, remaining);
    }
    const followUp = await ask(page, 2, ['HBAN']);
    assert.equal(get('resolved').visible, false, 'while waiting for the POST response');
    followUp.accept();
    await nextTurn();
    assert.equal(get('resolved').visible, false, 'after acceptance');
    if (!followUp.polls) await nextPoll(t, followUp);
    assert.equal(get('resolved').visible, false, 'after a pending poll');
    followUp.result = narrowed;
    await nextPoll(t, followUp);
    checkChips(get, ['HBAN']);
  });

  for (const [id, resolution, covered, removed, remaining] of [
    ['sector', sector, ['KEY', 'RF', 'NVDA'], 'KEY', ['NVDA', 'RF']],
    ['named', named, ['HBAN'], 'HBAN', []],
  ]) {
    test('removing a ' + id + ' resolution chip sends the remaining scope on the next Ask', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, async t => {
      const page = await openPage(t, [record(id, {workflow: null, resolution})]);
      checkChips(page.get, covered);
      assert.equal(page.get('narrow').visible, false);
      removeChip(page.get, removed);
      await nextTurn();
      assert.equal(page.requests.length, 0, 'removal does not ask');
      checkPicker(page.get, remaining);
      await ask(page, 1, remaining);
    });
  }
});
