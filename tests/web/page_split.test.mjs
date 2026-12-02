import {test} from 'node:test';
import assert from 'node:assert/strict';

const page = () => import('../../web/page.mjs');

test('reportAddress builds a relative URL with an encoded id', async () => {
  const {reportAddress} = await page();
  assert.equal(reportAddress('q-abc'), 'report.html?id=q-abc');
  assert.equal(reportAddress('q a/b'), 'report.html?id=q%20a%2Fb');
  assert.equal(reportAddress('q/?&#雪'), 'report.html?id=q%2F%3F%26%23%E9%9B%AA');
});

test('reportIdFrom reads and decodes the id with or without a leading question mark', async () => {
  const {reportIdFrom} = await page();
  assert.equal(reportIdFrom('?id=q-abc'), 'q-abc');
  assert.equal(reportIdFrom('?id=q%20a'), 'q a');
  assert.equal(reportIdFrom('id=q-abc'), 'q-abc');
  assert.equal(reportIdFrom('?id=q%2F%3F%26%23%E9%9B%AA'), 'q/?&#雪');
});

test('reportIdFrom returns null for a missing or empty id', async () => {
  const {reportIdFrom} = await page();
  assert.equal(reportIdFrom(''), null);
  assert.equal(reportIdFrom('?id='), null);
  assert.equal(reportIdFrom('?x=1'), null);
});

test('reportIdFrom takes the first id and ignores surrounding parameters', async () => {
  const {reportIdFrom} = await page();
  assert.equal(reportIdFrom('?id=first&id=second'), 'first');
  assert.equal(reportIdFrom('?x=1&id=q-abc&y=2'), 'q-abc');
});

test('statusWords gives the view_only message for the ask page', async () => {
  const {statusWords} = await page();
  assert.equal(statusWords('view_only'), 'Asking is switched off on this server.');
});
