import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {setImmediate as nextTurn} from 'node:timers/promises';

const web = path => new URL('../../web/' + path, import.meta.url);
const limits = {max_tickers: 12, max_question_chars: 40, max_period_chars: 40};
const forms = ['10-Q'];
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
    if (!voidTags.has(node.tag)) stack.push(node);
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

test('markup contains the question form, model and status lines, with unique ids', () => {
  const tree = pageTree();
  const ids = tree.querySelectorAll('*').map(node => node.id).filter(id => id !== undefined);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(tree.querySelector('h1')?.textContent.trim(), 'page heading');
  const [form] = tree.querySelectorAll('form');
  assert.equal(tree.querySelectorAll('form').length, 1);
  assert.equal(byId(form, 'question').tag, 'textarea');
  assert.equal(byId(form, 'examples').tag, 'select');
  const ask = byId(form, 'ask');
  assert.equal(ask.tag, 'button');
  assert.equal(ask.textContent.trim(), 'Ask');
  byId(form, 'question-count');
  byId(form, 'model-line');
  assert.equal(byId(tree, 'status').role, 'status');
});

test('the ask form offers only its labeled question, example, rounds and submit controls', () => {
  const tree = pageTree();
  const form = tree.querySelector('form');
  assert.deepEqual(form.elements.map(control => control.id).sort(), ['ask', 'examples', 'question', 'rounds']);
  const labels = form.querySelectorAll('label').filter(label => label.textContent.trim());
  for (const id of ['question', 'examples', 'rounds']) {
    assert.ok(labels.some(label => label.getAttribute('for') === id), 'label for #' + id);
  }
  for (const [id, hint] of [['question', 'question-count'], ['rounds', 'rounds-hint']]) {
    byId(form, hint);
    assert.ok(byId(form, id).getAttribute('aria-describedby')?.split(/\s+/).includes(hint));
  }
  const ask = byId(form, 'ask');
  assert.equal(byId(ask, 'ask-spinner').hidden, true);
  assert.equal(byId(ask, 'ask-spinner').getAttribute('aria-hidden'), 'true');
  assert.equal(byId(ask, 'ask-label').textContent, 'Ask');
  for (const node of tree.querySelectorAll('*')) {
    assert.doesNotMatch(node.id ?? '', /^(?:company-.*|narrow|resolved(?:-.*)?|records|report(?:-actions)?|print|download-.*)$/);
    assert.equal(Object.hasOwn(node, 'download'), false, 'no download links');
  }
  assert.doesNotMatch(tree.querySelector('body').textContent,
    /companies in this answer|earlier reports|narrow to companies|\b(?:print|download)\b/i);
});

let sequence = 0;
async function openPage(t, {asking = true, polls = [], postError} = {}) {
  t.mock.timers.enable({apis: ['setTimeout']});
  const document = pageTree();
  const get = id => document.querySelector('#' + id);
  Object.assign(document, {getElementById: get, createElement: tag => new Element(tag)});
  const requests = [];
  const assigned = [];
  const location = {search: '', assign: url => assigned.push(url)};
  const replies = [...polls];
  const unexpected = [];
  const fetch = async (url, init = {}) => {
    requests.push({url, ...init});
    if (url === '/api/options') return Response.json({asking, forms, limits, examples, model: 'stand-in'});
    if (url === '/api/ask' && init.method === 'POST') {
      if (postError) {
        const {status, ...body} = postError;
        postError = undefined;
        return Response.json(body, {status});
      }
      return Response.json({submission_id: JSON.parse(init.body).submission_id, status: 'pending'}, {status: 202});
    }
    if (url === '/api/ask/submission-123' && replies.length) return Response.json(replies.shift());
    unexpected.push(url);
    throw new Error('Unexpected request ' + url);
  };
  const globals = {window: {document, location, fetch}, document, location, fetch,
    crypto: {randomUUID: () => 'submission-123'},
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
  app.searchParams.set('ask-test', ++sequence);
  await import(app.href);
  return {get, requests, assigned};
}

function typeQuestion(page, words) {
  const question = page.get('question');
  question.value = words;
  question.fire('input');
}

test('choosing an example keeps the selected rounds and posts the configured scope on Ctrl+Enter', async t => {
  const page = await openPage(t);
  assert.equal(page.get('rounds-hint').textContent, 'Usually 10 to 60 seconds.');
  page.get('rounds').value = '4';
  page.get('rounds').fire('change');
  assert.equal(page.get('rounds-hint').textContent, 'Usually 15 to 75 seconds.');
  const select = page.get('examples');
  const example = examples[1];
  const option = select.children.find(node => node.textContent === example.title);
  assert.ok(option, 'the example is offered');
  select.value = option.value;
  select.fire('change');
  const question = page.get('question');
  assert.equal(question.value, example.question);
  assert.equal(page.get('question-count').textContent, `${example.question.length} / ${limits.max_question_chars}`);
  assert.equal(select.value, '');
  assert.equal(question.fire('keydown', {key: 'Enter'}), true);
  assert.equal(page.requests.length, 1, 'choosing an example waits for an explicit Ask');
  assert.equal(question.fire('keydown', {key: 'Enter', ctrlKey: true}), false);
  await nextTurn();
  const posts = page.requests.filter(request => request.url === '/api/ask' && request.method === 'POST');
  assert.equal(posts.length, 1);
  assert.deepEqual(JSON.parse(posts[0].body), {
    question: example.question, tickers: [], forms, period: '', rounds: 4, submission_id: 'submission-123',
  });
});

async function startAsk(t, polls) {
  const page = await openPage(t, {polls});
  typeQuestion(page, 'What changed?');
  page.get('ask').click();
  await nextTurn();
  return page;
}

async function nextPoll(t) {
  t.mock.timers.tick(1500);
  await nextTurn();
}

test('a done poll with a question id navigates to its encoded report address', async t => {
  const page = await startAsk(t, [{status: 'pending', seconds: 2},
    {status: 'done', record_status: 'ok', question_id: 'q /?&#'}]);
  await nextPoll(t);
  assert.deepEqual(page.assigned, []);
  assert.match(page.get('status').textContent, /2 seconds so far/);
  await nextPoll(t);
  assert.deepEqual(page.assigned, ['report.html?id=q%20%2F%3F%26%23']);
});

test('a done poll without a question id shows the outcome and stays on the form', async t => {
  const page = await startAsk(t, [{status: 'done', record_status: 'ok', outcome: 'not_found'}]);
  const form = page.get('ask').form;
  assert.equal(form.getAttribute('aria-busy'), 'true');
  assert.ok(form.elements.every(control => control.disabled));
  assert.equal(page.get('ask-spinner').hidden, false);
  assert.equal(page.get('ask-label').textContent, 'Asking…');
  assert.equal(page.get('status').dataset.tone, 'busy');
  await nextPoll(t);
  assert.equal(page.get('status').textContent, 'Nothing in the chosen filings answered this.');
  assert.equal(page.get('status').dataset.tone, '');
  assert.deepEqual(page.assigned, []);
  assert.equal(form.hidden, false);
  assert.equal(form.getAttribute('aria-busy'), null);
  assert.ok(form.elements.every(control => !control.disabled));
  assert.equal(page.get('ask-spinner').hidden, true);
  assert.equal(page.get('ask-label').textContent, 'Ask');
});

test('a rejected submission shows the error and allows an edited retry with Cmd+Enter', async t => {
  const message = 'Choose from 1 to 5 rounds.';
  const page = await openPage(t, {postError: {status: 400, error: 'bad_rounds', message}});
  const question = page.get('question');
  const shortcut = {key: 'Enter', metaKey: true};
  assert.equal(question.fire('keydown', shortcut), false);
  assert.equal(page.requests.length, 1, 'the empty question cannot be submitted');
  typeQuestion(page, 'What changed?');
  page.get('ask').click();
  await nextTurn();
  assert.equal(page.get('status').textContent, message);
  assert.equal(page.get('status').dataset.tone, 'error');
  assert.equal(question.disabled, false);
  typeQuestion(page, 'How did revenue change?');
  assert.equal(page.get('status').dataset.tone, '');
  assert.equal(question.fire('keydown', shortcut), false);
  await nextTurn();
  const posts = page.requests.filter(request => request.method === 'POST');
  assert.deepEqual(posts.map(post => JSON.parse(post.body).question), ['What changed?', 'How did revenue change?']);
  assert.equal(page.get('status').dataset.tone, 'busy');
});

test('switching asking off hides the form and explains why', async t => {
  const page = await openPage(t, {asking: false});
  assert.equal(page.get('ask').form.hidden, true);
  assert.equal(page.get('status').textContent, 'Asking is switched off on this server.');
});

test('Ask is disabled for empty and over-long questions and enabled at the limit', async t => {
  const page = await openPage(t);
  const ask = page.get('ask');
  const count = page.get('question-count');
  assert.equal(ask.form.hidden, false);
  assert.equal(ask.disabled, true);
  for (const [question, disabled] of [['x'.repeat(limits.max_question_chars), false],
    ['x'.repeat(limits.max_question_chars + 1), true], ['OK?', false], ['', true], ['   ', true]]) {
    typeQuestion(page, question);
    assert.equal(ask.disabled, disabled, JSON.stringify(question));
    const length = question.trim().length;
    assert.equal(count.textContent, `${length} / ${limits.max_question_chars}`);
    assert.equal(count.getAttribute('data-near-limit') !== null, length >= limits.max_question_chars * 0.9);
  }
});
