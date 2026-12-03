import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderDocument } from '../../../web/report/render.mjs';

const record = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));

function lineageStyles(medium, selector) {
  const style = renderDocument(record).match(/<style>([\s\S]*?)<\/style>/);
  assert.ok(style, 'expected a stylesheet in the report document');
  const css = style[1].replace(/@media\s+([^{}]+)\{((?:[^{}]|\{[^{}]*\})*)\}/g,
    (_, media, rules) => media.trim() === medium ? rules : '');

  const properties = new Map();
  for (const [, selectors, declarations] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!selectors.split(',').some(target => target.trim() === selector)) continue;
    for (const [, name, value] of declarations.matchAll(/(?:^|;)\s*([\w-]+)\s*:\s*([^;]+)/g)) {
      properties.set(name, value.trim());
    }
  }
  return properties;
}

test('lineage table headers stay on one line on screen', () => {
  assert.equal(lineageStyles('screen', '#lineage th').get('white-space'), 'nowrap');
});

test('the lineage section scrolls horizontally on screen when needed', () => {
  assert.equal(lineageStyles('screen', '#lineage').get('overflow-x'), 'auto');
});

test('printed lineage headers wrap between words only', () => {
  const headers = lineageStyles('print', '#lineage th');
  assert.equal(headers.get('white-space'), 'normal');
  assert.equal(headers.get('overflow-wrap'), 'normal');
});
