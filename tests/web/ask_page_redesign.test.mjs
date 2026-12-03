import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';

import {waitWords} from '../../web/page.mjs';

const web = path => new URL('../../web/' + path, import.meta.url);
const limits = {max_tickers: 12, max_question_chars: 40, max_period_chars: 40};
const forms = ['10-K', '10-Q'];
const examples = [
  {title: 'Revenue', question: 'How did revenue change?'},
  {title: 'Risk', question: 'What risks did the bank report?', tickers: ['KEY'], forms: ['10-K'], period: '2025'},
];

// The element tree and markup reader are adapted from page_s8.test.mjs.
class Element extends EventTarget {
  constructor(tag, attrs = {}) {
    super();
    Object.assign(this, attrs);
    this.attributes = new Map(Object.entries(attrs));
    this.dataset = {};
    this.tag = tag;
    this.dataset = {};
    this.hidden = 'hidden' in attrs;
    this.disabled = 'disabled' in attrs;
    this.value = attrs.value ?? '';
    this.nodes = [];
  }
  get children() { return this.nodes.filter(node => node instanceof Element); }
  get elements() { return this.querySelectorAll('input,textarea,select,button'); }
  get form() { return this.closest('form'); }
  get textContent() { return this.nodes.map(node => node.textContent).join(''); }
  set textContent(value) { this.nodes = [{textContent: String(value)}]; }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  removeAttribute(name) { this.attributes.delete(name); }
  toggleAttribute(name, force = !this.attributes.has(name)) {
    if (force) this.setAttribute(name, '');
    else this.removeAttribute(name);
    return force;
  }
  setAttribute(name, value) { this[name] = String(value); }
  removeAttribute(name) { delete this[name]; }
  toggleAttribute(name, force) {
    if (force) this.setAttribute(name, '');
    else this.removeAttribute(name);
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node instanceof Element) node.parentElement = this;
      this.nodes.push(typeof node === 'string' ? {textContent: node} : node);
    }
  }
  after(node) {
    const parent = this.parentElement;
    parent.nodes.splice(parent.nodes.indexOf(this) + 1, 0, node);
    node.parentElement = parent;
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
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  fire(type, init = {}) {
    return this.dispatchEvent(Object.assign(new Event(type, {cancelable: true}), init));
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
    if (!voidTags.has(node.tag) && !tag.endsWith('/')) stack.push(node);
  }
  const tree = stack[0];
  for (const select of tree.querySelectorAll('select')) {
    const options = select.querySelectorAll('option');
    const selected = options.find(option => option.getAttribute('selected') !== null) ?? options[0];
    select.value = selected?.value ?? '';
  }
  return tree;
}

function byId(tree, id) {
  const found = tree.querySelectorAll('#' + id);
  assert.equal(found.length, 1, 'exactly one #' + id);
  return found[0];
}

test('the masthead contains the inline logo and demo title above the ask form', () => {
  const tree = pageTree();
  const header = tree.querySelector('header');
  assert.ok(header?.querySelector('svg'), 'inline logo in the masthead');
  assert.equal(header.textContent.trim(), 'Internal Filing Brief (DEMO)');
  assert.equal(tree.querySelector('h1').textContent.trim(), 'Ask the Filings');

  for (const id of ['question', 'question-count', 'rounds', 'examples', 'ask', 'model-line',
    'status', 'rounds-hint', 'ask-label', 'ask-spinner']) {
    byId(tree, id);
  }
  assert.equal(byId(tree, 'status').role, 'status');
});

test('the form labels its controls and offers rounds 1–5 with 3 selected', () => {
  const tree = pageTree();
  const form = byId(tree, 'ask').form;
  const labels = tree.querySelectorAll('label');
  for (const control of form.elements) {
    if (control.tag === 'button') {
      assert.ok(control.textContent.trim(), 'button text');
    } else {
      assert.ok(labels.some(label => label.for === control.id && label.textContent.trim()),
        'label for #' + control.id);
    }
  }
  const rounds = byId(form, 'rounds');
  assert.deepEqual(rounds.querySelectorAll('option').map(option => [option.value, option.textContent.trim()]),
    ['1', '2', '3', '4', '5'].map(value => [value, value]));
  assert.equal(rounds.value, '3');
  assert.ok(rounds['aria-describedby'].split(/\s+/).includes('rounds-hint'));
  assert.ok(byId(form, 'question')['aria-describedby'].split(/\s+/).includes('question-count'));
  const ask = byId(form, 'ask');
  assert.equal(ask.disabled, true);
  assert.equal(byId(ask, 'ask-label').textContent, 'Ask');
  assert.equal(byId(ask, 'ask-spinner').hidden, true);
});

test('the question placeholder starts with e.g. and uses the muted colour', () => {
  const question = byId(pageTree(), 'question');
  assert.match(question.placeholder, /^e\.g\.\s+\S/);
  const html = readFileSync(web('index.html'), 'utf8');
  const rule = html.match(/textarea::placeholder\s*\{([^}]*)\}/);
  assert.ok(rule, 'textarea placeholder rule');
  assert.match(rule[1], /(?:^|;)\s*color\s*:\s*var\(\s*--color-muted\s*\)\s*(?:;|$)/);
});

test('the markup and app contain no external hosts', () => {
  const html = readFileSync(web('index.html'), 'utf8');
  const withoutNamespace = html.replace(/<svg\b[^>]*>/gi, tag =>
    tag.replace(/\sxmlns\s*=\s*(["'])http:\/\/www\.w3\.org\/2000\/svg\1/g, ''));
  assert.doesNotMatch(withoutNamespace, /https?:\/\//i, 'index.html');
  assert.doesNotMatch(readFileSync(web('app.js'), 'utf8'), /https?:\/\//i, 'app.js');
});

const submissionId = 'submission-123';
let sequence = 0;
async function openPage(t, {postStatus = 202, polls = []} = {}) {
  t.mock.timers.enable({apis: ['setTimeout']});
  const document = pageTree();
  const get = id => byId(document, id);
  Object.assign(document, {getElementById: id => document.querySelector('#' + id),
    createElement: tag => new Element(tag)});
  const requests = [];
  const replies = [...polls];
  const unexpected = [];
  const fetch = async (url, init = {}) => {
    requests.push({url, ...init});
    if (url === '/api/options') return Response.json({asking: true, forms, limits, examples, model: 'test'});
    if (url === '/api/ask' && init.method === 'POST') {
      const reply = postStatus === 202 ? {submission_id: submissionId, status: 'pending'} : {message: 'Try another question.'};
      return Response.json(reply, {status: postStatus});
    }
    if (url === '/api/ask/' + submissionId && replies.length) return Response.json(replies.shift());
    unexpected.push(url);
    throw new Error('Unexpected request ' + url);
  };
  const globals = {document, fetch, crypto: {randomUUID: () => submissionId},
    Option: class extends Element {
      constructor(words, value) { super('option', {value}); this.textContent = words; }
    },
  };
  for (const [key, value] of Object.entries(globals)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, key);
    t.after(() => {
      if (old) Object.defineProperty(globalThis, key, old);
      else delete globalThis[key];
    });
    Object.defineProperty(globalThis, key, {value, configurable: true, writable: true});
  }
  t.after(() => assert.deepEqual(unexpected, []));
  const app = web('app.js');
  app.searchParams.set('redesign-test', ++sequence);
  await import(app.href);
  return {get, requests};
}

function change(control, value, type = 'change') {
  control.value = value;
  control.fire(type);
}

test('the wait hint reflects the default and each new round selection', async t => {
  const {get} = await openPage(t);
  const hint = get('rounds-hint');
  assert.equal(hint.textContent, waitWords(3));
  for (const rounds of [1, 2, 3, 4, 5]) {
    change(get('rounds'), String(rounds));
    assert.equal(hint.textContent, waitWords(rounds));
  }
  change(get('rounds'), '1');
  assert.equal(hint.textContent, 'Usually 10 to 20 seconds.');
});

test('choosing an example only fills the question and preserves the scope sent by Ask', async t => {
  const {get, requests} = await openPage(t);
  change(get('rounds'), '4');
  const select = get('examples');
  const example = examples[1];
  const option = select.children.find(node => node.textContent === example.title);
  assert.ok(option, 'example offered');
  change(select, option.value);
  assert.equal(get('question').value, example.question);
  assert.equal(get('rounds').value, '4');
  assert.equal(select.value, '');
  assert.deepEqual(requests.map(request => request.url), ['/api/options']);
  get('ask').click();
  await nextTurn();
  assert.equal(requests.length, 2);
  const post = requests[1];
  assert.equal(post.url, '/api/ask');
  assert.equal(post.method, 'POST');
  assert.deepEqual(JSON.parse(post.body), {
    question: example.question, tickers: [], forms, period: '', rounds: 4, submission_id: submissionId,
  });
});

test('Ask tracks validity and the counter as the question changes', async t => {
  const {get} = await openPage(t);
  assert.equal(get('ask').form.hidden, false);
  assert.equal(get('ask').disabled, true);
  const limit = limits.max_question_chars;
  for (const [value, count, disabled] of [
    ['   ', 0, true], ['x'.repeat(limit), limit, false], ['x'.repeat(limit + 1), limit + 1, true],
    [' OK? ', 3, false], ['', 0, true],
  ]) {
    change(get('question'), value, 'input');
    assert.equal(get('ask').disabled, disabled);
    assert.equal(get('question-count').textContent, count + ' / ' + limit);
  }
});

const emptyQuestionError = /Type a question\./;

test('the empty question error first appears on input and clears for a valid question', async t => {
  const {get} = await openPage(t);
  const question = get('question');
  const form = question.form;
  assert.equal(question.value, '');
  assert.doesNotMatch(form.textContent, emptyQuestionError);
  change(question, ' ', 'input');
  assert.match(form.textContent, emptyQuestionError);
  change(question, 'What changed?', 'input');
  assert.doesNotMatch(form.textContent, emptyQuestionError);
  change(question, '', 'input');
  assert.match(form.textContent, emptyQuestionError);
});

function keydown(question, key, modifiers = {}) {
  const event = Object.assign(new Event('keydown', {cancelable: true}), {key, ...modifiers});
  question.dispatchEvent(event);
  return event;
}

for (const modifier of ['ctrlKey', 'metaKey']) {
  test(modifier + '+Enter shows the empty question error and submits only when Ask is enabled', async t => {
    const {get, requests} = await openPage(t, {postStatus: 400});
    const question = get('question');
    const ask = get('ask');
    const submit = t.mock.fn();
    ask.form.addEventListener('submit', submit);
    const shortcut = () => keydown(question, 'Enter', {[modifier]: true});
    assert.equal(ask.disabled, true);
    assert.doesNotMatch(ask.form.textContent, emptyQuestionError);
    assert.equal(shortcut().defaultPrevented, true);
    assert.match(ask.form.textContent, emptyQuestionError);
    assert.equal(submit.mock.callCount(), 0);
    change(question, 'What changed?', 'input');
    assert.equal(keydown(question, 'Enter').defaultPrevented, false);
    assert.equal(keydown(question, 'a', {[modifier]: true}).defaultPrevented, false);
    assert.equal(submit.mock.callCount(), 0);
    assert.equal(shortcut().defaultPrevented, true);
    await nextTurn();
    assert.equal(submit.mock.callCount(), 1);
    assert.deepEqual(requests.map(request => request.url), ['/api/options', '/api/ask']);
  });
}

function assertLocked(get, locked) {
  const form = get('ask').form;
  for (const control of form.elements) assert.equal(control.disabled, locked, control.id);
  assert.equal(form['aria-busy'], locked ? 'true' : undefined);
  assert.equal(get('ask-spinner').hidden, !locked);
}

test('the form stays locked through pending polls and unlocks on a failed result', async t => {
  const {get} = await openPage(t, {polls: [
    {status: 'pending', seconds: 2}, {status: 'done', record_status: 'failed'},
  ]});
  change(get('question'), 'What changed?', 'input');
  get('ask').click();
  assertLocked(get, true);
  assert.equal(get('ask-label').textContent, 'Asking…');
  await nextTurn();
  const poll = async () => {
    t.mock.timers.tick(1500);
    await nextTurn();
  };
  assert.equal(get('status').dataset.tone, 'busy');
  await poll();
  assert.match(get('status').textContent, /2 seconds so far/);
  assertLocked(get, true);
  assert.equal(get('status').dataset.tone, 'busy');
  assert.equal(get('ask-label').textContent, 'Asking…');
  await poll();
  assertLocked(get, false);
  assert.equal(get('status').dataset.tone, 'error');
  assert.equal(get('ask-label').textContent, 'Ask again');
  assert.equal(get('question').value, 'What changed?');
});

test('a rejected submission leaves the error visible and the question editable for retry', async t => {
  const {get} = await openPage(t, {postStatus: 400});
  const question = get('question');
  change(question, 'What changed?', 'input');
  get('ask').click();
  await nextTurn();
  assertLocked(get, false);
  assert.equal(get('status').dataset.tone, 'error');
  assert.equal(get('status').textContent, 'Try another question.');
  assert.equal(get('ask-label').textContent, 'Ask');
  assert.equal(question.value, 'What changed?');
  change(question, '', 'input');
  assert.equal(get('ask').disabled, true);
  change(question, 'Which risks changed?', 'input');
  assert.equal(get('status').dataset.tone, '');
  assert.equal(get('ask').disabled, false);
});
