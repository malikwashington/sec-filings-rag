// Exercise the live controls against the tree parsed from the report page's own write.
import assert from 'node:assert/strict';
import {resolveObjectURL} from 'node:buffer';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {renderDocument} from '../../web/report/render.mjs';

const web = path => new URL('../../web/' + path, import.meta.url);
const shell = readFileSync(web('report.html'), 'utf8');
const record = JSON.parse(readFileSync(new URL('../fixtures/s1/record.json', import.meta.url), 'utf8'));
const theme = JSON.parse(readFileSync(web('report/themes/eliza.json'), 'utf8'));
const graph = '<!doctype html><title>Flow fixture graph</title>';

// Element and markup tokenizer adapted from page_s8.test.mjs.
class Element {
  constructor(tag) {
    this.tag = tag;
    this.nodes = [];
    this.style = {};
  }
  get textContent() { return this.nodes.map(n => typeof n === 'string' ? n : n.textContent).join(''); }
  set textContent(value) { this.nodes = [String(value)]; }
  setAttribute(name, value) {
    if (name === 'style') this.style.cssText = value;
    else this[name === 'class' ? 'className' : name] = value;
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node instanceof Element) {
        const old = node.parentElement;
        if (old) old.nodes.splice(old.nodes.indexOf(node), 1);
        node.parentElement = this;
      }
      this.nodes.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.nodes) {
      if (child instanceof Element) child.parentElement = null;
    }
    this.nodes = [];
    this.append(...nodes);
  }
  after(node) {
    const parent = this.parentElement;
    parent.nodes.splice(parent.nodes.indexOf(this) + 1, 0, node);
    node.parentElement = parent;
  }
  *descendants() {
    for (const child of this.nodes) {
      if (child instanceof Element) {
        yield child;
        yield* child.descendants();
      }
    }
  }
  matches(selector) {
    if (selector.startsWith('#')) return this.id === selector.slice(1);
    const [tag, cls] = selector.split('.');
    return (!tag || tag === this.tag) && (!cls || this.className?.split(/\s+/).includes(cls));
  }
  querySelector(selector) {
    const [parent, child] = selector.split(/\s*>\s*/);
    return [...this.descendants()].find(node => child
      ? node.matches(child) && node.parentElement.matches(parent)
      : node.matches(parent)) ?? null;
  }
}

function pageTree(markup) {
  const html = markup.replace(/<!--[\s\S]*?-->/g, '')
    .replace(/(<(style|script)\b[^>]*>)[\s\S]*?(<\/\2>)/gi, '$1$3');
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
    const node = new Element(name.toLowerCase());
    for (const [, key, double, single, bare] of rest.matchAll(/([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
      node.setAttribute(key.toLowerCase(), double ?? single ?? bare ?? '');
    }
    stack.at(-1).append(node);
    if (!voidTags.has(node.tag)) stack.push(node);
  }
  return stack[0];
}

async function openPage(t, search) {
  let tree = pageTree(shell);
  const calls = [];
  const written = [];
  const document = {
    get body() { return tree.querySelector('body') ?? tree; },
    createElement: tag => new Element(tag),
    getElementById: id => tree.querySelector('#' + id),
    querySelector: selector => tree.querySelector(selector),
    open() { calls.push('open'); tree = new Element('document'); },
    write(html) { calls.push('write'); written.push(html); },
    close() { calls.push('close'); tree = pageTree(written.join('')); },
  };
  async function fetch(path) {
    if (path === '/api/record/' + record.question_id) return Response.json(record);
    if (path === '/report/themes/eliza.json') return Response.json(theme);
    if (path === '/api/lineage-graph') return new Response(graph);
    return new Response(null, {status: 404});
  }
  for (const [name, value] of Object.entries({document, location: {search}, fetch})) {
    const saved = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, {value, configurable: true, writable: true});
    t.after(() => saved ? Object.defineProperty(globalThis, name, saved) : delete globalThis[name]);
  }
  const script = web('report-page.js');
  script.searchParams.set('case', search);
  await import(script.href);
  return {document, calls, written};
}

test('report.html has a title, one status element and a single report-page module script', () => {
  const tree = pageTree(shell);
  assert.ok(tree.querySelector('title')?.textContent.trim());
  const nodes = [...tree.descendants()];
  assert.equal(nodes.filter(node => node.id === 'report-status').length, 1);
  assert.deepEqual(nodes.filter(node => node.tag === 'script').map(node => [node.type, node.src]),
    [['module', './report-page.js']]);
});

test('the live report adds download and ask links while the saved HTML keeps its lineage downloads', async t => {
  const {document, calls, written} = await openPage(t, '?id=' + record.question_id);
  assert.deepEqual(calls, ['open', 'write', 'close']);
  assert.equal(written[0], renderDocument(record, theme, graph));

  const nav = document.querySelector('nav.report-nav');
  const sectionLinks = [...nav.querySelector('.report-nav-links').descendants()].filter(node => node.tag === 'a');
  for (const [label, heading] of [['Metrics', 'Metrics'], ['Sources', 'Filings cited'], ['Lookup', 'What was looked up']]) {
    const link = sectionLinks.find(node => node.textContent === label);
    assert.ok(link?.href.startsWith('#'), label);
    assert.equal(document.querySelector(link.href)?.textContent, heading);
  }
  const row = nav.querySelector('.report-nav-top > .report-nav-download');
  assert.ok(row, 'download row in the top bar');
  const download = row.querySelector('#download-report');
  assert.equal(download?.tag, 'a');
  assert.equal(download.textContent, 'Download Report (HTML)');
  assert.equal(download.download, `filing-report-${record.question_id}.html`);
  assert.deepEqual([...document.body.descendants()].filter(node => node.id === 'download-report'), [download]);
  t.after(() => URL.revokeObjectURL(download.href));
  const saved = await resolveObjectURL(download.href).text();
  assert.doesNotMatch(saved, /\bid\s*=\s*["']download-report["']|Download Report \(HTML\)|Ask a New Question/);
  assert.equal(saved, written[0]);

  const lineageLinks = root => [...root.querySelector('.csv-download').descendants()].filter(node => node.tag === 'a');
  assert.deepEqual(lineageLinks(pageTree(saved)).map(node => [node.textContent, node.download]), [
    ['Download lineage (CSV)', `lineage-${record.question_id}.csv`],
    ['Download lineage graph (HTML)', `lineage-graph-${record.question_id}.html`],
  ]);
  assert.deepEqual(lineageLinks(document).map(node => [node.textContent, node.href]), [
    ['Open data lineage', `lineage.html?id=${record.question_id}`],
    ['Open lineage graph', `graph.html?id=${record.question_id}`],
  ]);

  const links = [...document.body.descendants()].filter(node => node.tag === 'a' && node.textContent === 'Ask a New Question');
  assert.equal(links.length, 2);
  assert.deepEqual(links.map(node => node.href), ['./', './']);
  assert.ok([...row.descendants()].includes(links[0]), 'first ask link shares the download row');
  const bottom = document.body.nodes.filter(node => node instanceof Element).at(-1);
  assert.ok(bottom === links[1] || [...bottom.descendants()].includes(links[1]), 'second ask link ends the body');
  assert.ok(![...nav.descendants()].includes(links[1]));
});

for (const [label, search] of [['empty id', '?id='], ['unknown id', '?id=unknown']]) {
  test(label + ' leaves the exact status message and a separate link home without writing a report', async t => {
    const {document, calls} = await openPage(t, search);
    assert.deepEqual(calls, []);
    assert.equal(document.getElementById('report-status')?.textContent, 'No such report.');
    const links = [...document.body.descendants()].filter(node => node.tag === 'a');
    assert.deepEqual(links.map(node => [node.textContent, node.href]), [['Ask another question', './']]);
  });
}
