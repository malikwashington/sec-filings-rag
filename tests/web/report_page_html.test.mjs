import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

function startTags(html) {
  const tags = /<([a-z][\w:-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>/gi;
  const attributes = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  return Array.from(html.matchAll(tags), ([, name, rest]) => ({
    name: name.toLowerCase(),
    attrs: Object.fromEntries(Array.from(rest.matchAll(attributes), ([, key, double, single, bare]) =>
      [key.toLowerCase(), double ?? single ?? bare ?? ''])),
  }));
}

for (const page of ['report', 'lineage', 'graph']) {
  test(`${page}.html has a title, one status element, and only its page module`, () => {
    const file = new URL(`../../web/${page}.html`, import.meta.url);
    const html = readFileSync(file, 'utf8').replace(/<!--[\s\S]*?-->/g, '');
    const tags = startTags(html);
    assert.ok(tags.some(tag => tag.name === 'title'), 'missing title');

    const statusId = `${page}-status`;
    assert.equal(tags.filter(tag => tag.attrs.id === statusId).length, 1, `expected one #${statusId}`);

    const scripts = tags.filter(tag => tag.name === 'script');
    assert.equal(scripts.length, 1, 'expected one script');
    assert.equal(scripts[0].attrs.type, 'module');
    assert.equal(scripts[0].attrs.src, `./${page}-page.js`);
  });
}
