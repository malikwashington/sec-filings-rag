import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderBody, renderDocument } from '../../../web/report/render.mjs';

const readJson = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const record = { ...readJson('../../fixtures/s1/record.json'), question_id: 'q-alpha' };
const eliza = readJson('../../../web/report/themes/eliza.json');
const defaultTheme = readJson('../../../web/report/theme.json');

function navContent(html) {
  const nav = html.match(/<nav class="report-nav">([\s\S]*?)<\/nav>/);
  assert.ok(nav, 'expected a report nav in the document');
  return nav[1];
}

function navRows(nav) {
  const rows = [];
  let start = 0;
  let end = 0;
  let depth = 0;
  for (const tag of nav.matchAll(/<div\b[^>]*>|<\/div>/g)) {
    if (tag[0] === '</div>') {
      assert.ok(depth > 0, 'unexpected closing div in nav');
      depth -= 1;
      if (depth === 0) {
        rows.at(-1).content = nav.slice(start, tag.index);
        end = tag.index + tag[0].length;
      }
    } else {
      if (depth === 0) {
        assert.equal(nav.slice(end, tag.index).trim(), '', 'expected content inside the nav rows');
        rows.push({ tag: tag[0] });
        start = tag.index + tag[0].length;
      }
      depth += 1;
    }
  }
  assert.equal(depth, 0, 'expected closed nav rows');
  assert.equal(nav.slice(end).trim(), '', 'unexpected content after the nav rows');
  assert.deepEqual(rows.map(row => row.tag), ['<div class="report-nav-top">', '<div class="report-nav-links">']);
  assert.doesNotMatch(rows[0].content, /href="#s-/);
  return { top: rows[0].content, links: rows[1].content };
}

function reportContent(html) {
  const targets = html.match(/<[\w:-]+\b[^>]*\sid="top"(?=[\s/>])[^>]*>/g) ?? [];
  assert.equal(targets.length, 1, 'expected exactly one element with id="top"');
  const main = html.match(/(<main\b[^>]*>)([\s\S]*?)<\/main>/);
  assert.ok(main, 'expected a main element around the report');
  const first = main[2].match(/^\s*(<[^>]+>)/);
  assert.ok(main[1] === targets[0] || first?.[1] === targets[0],
    'expected the top target on main or its first report element');
  return main[2].replace(/^(\s*<[^>]*?)\s+id="top"/, '$1')
    .replace(/<p class="csv-download">[\s\S]*?<\/p>$/, '');
}

function documentStyles(html) {
  const style = html.match(/<style>([\s\S]*?)<\/style>/);
  assert.ok(style, 'expected a document stylesheet');
  return style[1];
}

function headings(body) {
  return Array.from(body.matchAll(/<h2>([\s\S]*?)<\/h2>/g), match => match[1]);
}

test('the report nav appears once as the first body element', () => {
  const html = renderDocument(record, eliza, undefined);
  assert.equal(html.match(/<nav\b/g)?.length ?? 0, 1);
  assert.ok(/<body>\s*<nav class="report-nav">/.test(html));
});

test('the Eliza theme labels the report Internal Filing Brief (DEMO)', () => {
  assert.equal(eliza.brand.reportLabel, 'Internal Filing Brief (DEMO)');
});

test('the Eliza top row links the verbatim logo to #top and shows the report label alone', () => {
  const { top } = navRows(navContent(renderDocument(record, eliza, undefined)));
  const anchor = top.match(/<a\b[^>]*\shref="#top"[^>]*>([\s\S]*?)<\/a>/);
  assert.ok(anchor, 'expected a logo link to #top');
  assert.match(eliza.brand.logoSvg, /^<svg\b/);
  assert.ok(anchor[1].includes(eliza.brand.logoSvg), 'expected the theme SVG verbatim inside the link');
  assert.equal(top.replace(eliza.brand.logoSvg, '').replace(/<[^>]*>/g, '').trim(), eliza.brand.reportLabel);
});

test('section links match every body heading in order', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
  const titles = headings(renderBody(record));
  assert.ok(titles.length > 1, 'expected multiple headings in the ok fixture');
  const nav = navContent(renderDocument(record, eliza, undefined));
  const row = navRows(nav).links;
  const links = Array.from(row.matchAll(/<a href="(#s-[^"]*)">([\s\S]*?)<\/a>/g),
    match => [match[1], match[2]]);
  assert.deepEqual(links, titles.map((title, index) => [`#s-${index + 1}`, title]));
});

test('the report starts at #top and only document headings gain section IDs', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
  const body = renderBody(record);
  assert.doesNotMatch(body, /\sid="s-/);
  const html = renderDocument(record, eliza, undefined);
  const report = reportContent(html);
  let number = 0;
  const expected = body.replace(/<h2>/g, () => `<h2 id="s-${++number}">`);
  assert.ok(number > 0, 'expected headings to receive IDs');
  assert.ok(report === expected, 'expected the renderBody bytes apart from the top and heading IDs');
});

test('the document stylesheet makes the report nav sticky at the top', () => {
  const html = renderDocument(record, eliza, undefined);
  const rules = Array.from(documentStyles(html).matchAll(/(?:^|[{}])\s*(?:nav(?:\.report-nav)?|\.report-nav)\s*\{([^{}]*)/g),
    match => match[1]).join(';');
  assert.match(rules, /(?:^|;)\s*position\s*:\s*sticky\s*(?:;|$)/);
  assert.match(rules, /(?:^|;)\s*top\s*:\s*0\s*(?:;|$)/);
});

test('the document stylesheet centres the nav title', () => {
  const html = renderDocument(record, eliza, undefined);
  const { top } = navRows(navContent(html));
  const title = Array.from(top.matchAll(/<([\w-]+)\b([^>]*)>([^<>]+)<\/\1>/g))
    .find(([, , , text]) => text.trim() === eliza.brand.reportLabel);
  assert.ok(title, 'expected an element holding the nav title');
  const [, tag, attributes] = title;
  const classes = attributes.match(/\sclass="([^"]+)"/)?.[1].split(/\s+/) ?? [];
  const selectors = [tag, ...classes.flatMap(name => [`.${name}`, `${tag}.${name}`])];
  const rules = Array.from(documentStyles(html).matchAll(/([^{}]+)\{([^{}]*)\}/g))
    .filter(([, group]) => group.split(',').some(selector => {
      const target = selector.trim()
        .replace(/^(?:nav(?:\.report-nav)?|\.report-nav)(?:\s*>\s*|\s+)/, '')
        .replace(/^(?:div)?\.report-nav-top(?:\s*>\s*|\s+)/, '');
      return selectors.includes(target);
    }))
    .map(([, , declarations]) => declarations).join(';');
  const centered = /(?:^|;)\s*text-align\s*:\s*center\s*(?:;|$)/i.test(rules);
  const flex = /(?:^|;)\s*display\s*:\s*(?:inline-)?flex\s*(?:;|$)/i.test(rules);
  const justified = /(?:^|;)\s*justify-content\s*:\s*center\s*(?:;|$)/i.test(rules);
  assert.ok(centered || (flex && justified), 'expected the title rule to centre its text or flex content');
});

test('the default nav shows RCA Report alone without a logo', () => {
  assert.equal(defaultTheme.brand.reportLabel, 'RCA Report');
  const nav = navContent(renderDocument(record, defaultTheme, undefined));
  assert.doesNotMatch(nav, /<(?:img|svg)\b/i);
  assert.equal(navRows(nav).top.replace(/<[^>]*>/g, '').trim(), defaultTheme.brand.reportLabel);
});

test('an error paragraph still gets a report nav with no section links', () => {
  const failed = { ...record, status: 'failed', record_version: 2 };
  const body = renderBody(failed);
  assert.match(body, /^<p class="error">/);
  const html = renderDocument(failed, eliza, undefined);
  const nav = navContent(html);
  assert.doesNotMatch(nav, /href="#s-/);
  navRows(nav);
  assert.equal(reportContent(html), body);
});

test('an ampersand in a company heading stays escaped in its section link', { skip: "old one-page layout pin; see tests/MISSING-TESTS.md" }, () => {
  const companyRecord = {
    ...record,
    workflow: { v: 1, scope: { how: 'given', tickers: ['NVDA'] }, rounds: [] },
    resolution: { companies: [{ ticker: 'NVDA', name: 'A & B' }] },
  };
  const titles = headings(renderBody(companyRecord));
  const index = titles.findIndex(title => title.includes('A &amp; B'));
  assert.ok(index >= 0, 'expected an escaped company heading in the report body');
  const nav = navContent(renderDocument(companyRecord, eliza, undefined));
  assert.ok(nav.includes(`<a href="#s-${index + 1}">${titles[index]}</a>`));
});
