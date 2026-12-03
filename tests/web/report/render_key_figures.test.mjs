import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { renderDocument, renderFact } from '../../../web/report/render.mjs';

const record = JSON.parse(readFileSync(new URL('../../fixtures/s1/record.json', import.meta.url), 'utf8'));

function keyFigures(entries) {
  const html = renderDocument({ ...record, key_figures: entries });
  const section = html.match(/<section id="key-figures">[\s\S]*?<\/section>/);
  assert.ok(section, 'expected a Key figures section');
  return section[0];
}

function rows(section) {
  return Array.from(section.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/g), ([, row]) =>
    Array.from(row.matchAll(/<t[dh]\b[^>]*>([\s\S]*?)<\/t[dh]>/g), ([, cell]) =>
      cell.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()));
}

function figure(value, year, unit = 'USD', extra = {}) {
  return { value, period_end: `${year}-12-31`, unit, ...extra };
}

test('Key figures groups metrics by company and aligns their values under shared fiscal years', () => {
  const section = keyFigures([
    { ticker: 'AAA', metric: 'revenue', values: [
      figure('65234000000', 2025, 'USD', { display: '65,234', scale: 'millions', label: 'Net sales' }),
      figure(58200000000, 2024),
    ] },
    { ticker: 'BBB', metric: 'revenue', values: [figure(9000000, 2025), figure(7500000, 2024)] },
    { ticker: 'AAA', metric: 'operating_margin', values: [figure('0.236', 2025, 'ratio'), figure('0.19', 2024, 'ratio')] },
  ]);
  assert.deepEqual(rows(section), [
    ['Company', 'Metric', 'FY2025', 'FY2024'],
    ['AAA', 'Revenue', '$65.2B', '$58.2B'],
    ['Operating margin', '23.6%', '19.0%'],
    ['BBB', 'Revenue', '$9.0M', '$7.5M'],
  ]);
  assert.match(section, /<th\b[^>]*rowspan="2"[^>]*>AAA<\/th>/);
  assert.doesNotMatch(section, /<sup>\*<\/sup>/);
});

test('companies with different fiscal years show Latest and Prior with the year in each value cell', () => {
  const section = keyFigures([
    { ticker: 'AAA', metric: 'net_income', values: [figure(0, 2025), figure(-2500000, 2024)] },
    { ticker: 'BBB', metric: 'net_income', values: [figure(1750, 2024), figure(420, 2023)] },
  ]);
  assert.deepEqual(rows(section), [
    ['Company', 'Metric', 'Latest', 'Prior'],
    ['AAA', 'Net income', '$0 FY2025', '-$2.5M FY2024'],
    ['BBB', 'Net income', '$1,750 FY2024', '$420 FY2023'],
  ]);
});

test('missing EBITDA and margin values share a footnote while missing facts retain their reason', () => {
  const section = keyFigures([
    { ticker: 'AAA', metric: 'ebitda', values: [figure(3000000, 2025), null] },
    { ticker: 'AAA', metric: 'ebitda_margin', values: [] },
    { ticker: 'AAA', metric: 'operating_margin', values: [] },
    { ticker: 'AAA', metric: 'revenue', values: [], missing: 'not reported' },
    { ticker: 'AAA', metric: 'net_income', values: [] },
  ]);
  assert.deepEqual(rows(section).slice(1), [
    ['AAA', 'EBITDA', '$3.0M FY2025', 'not computable *'],
    ['EBITDA margin', 'not computable *', 'not computable *'],
    ['Operating margin', 'not computable *', 'not computable *'],
    ['Revenue', 'not reported', 'not reported'],
    ['Net income', '—', '—'],
  ]);
  const notes = section.match(/<sup>\*<\/sup> EBITDA is operating income plus depreciation and amortisation[^<]+/g) ?? [];
  assert.equal(notes.length, 1);
  assert.match(notes[0], /pre-tax income plus interest plus D&amp;A/);
});

test('pre-tax EBITDA uses the recorded label and supplies a label when only the basis is saved', () => {
  for (const label of ['EBITDA on a pre-tax basis', undefined]) {
    const section = keyFigures([{ ticker: 'AAA', metric: 'ebitda', values: [
      figure(4000000, 2025, 'USD', { basis: 'pretax', label }),
      figure(3000000, 2024, 'USD', { basis: 'pretax' }),
    ] }]);
    assert.deepEqual(rows(section)[1], ['AAA', label ?? 'EBITDA (from pre-tax income)', '$4.0M', '$3.0M']);
    assert.match(section, /<sup>\*<\/sup> EBITDA is operating income/);
  }
});

test('mixed EBITDA bases mark only the pre-tax value and keep the standard metric label', () => {
  const section = keyFigures([{ ticker: 'AAA', metric: 'ebitda_margin', values: [
    figure(0.18, 2025, 'ratio', { basis: 'operating', label: 'Operating basis margin' }),
    figure(0.16, 2024, 'ratio', { basis: 'pretax', label: 'EBITDA margin (from pre-tax income)' }),
  ] }]);
  assert.deepEqual(rows(section)[1], ['AAA', 'EBITDA margin', '18.0%', '16.0% (pre-tax basis)']);
});

test('the figure formatter uses value and unit, retaining printed figures when either is absent', () => {
  const cases = [
    [{ value: 1000000000, unit: 'USD' }, '$1.0B'],
    [{ value: -1000000, unit: 'USD' }, '-$1.0M'],
    [{ value: 999999.25, unit: 'USD' }, '$999,999.25'],
    [{ value: '0.1245', unit: 'ratio' }, '12.4%'],
    [{ value: '0.1255', unit: 'ratio' }, '12.6%'],
    [{ value: 12.34, unit: 'percent' }, '12.3%'],
    [{ value: 12, unit: '%' }, '12.0%'],
    [{ value: 1234.5, unit: 'shares' }, '1,234.5 shares'],
    [{ display: '2.3', scale: 'millions', unit: 'USD' }, '2.3 millions USD'],
    [{ display: '31%', scale: 'units', unit: 'ratio' }, '31%'],
    [{ value: 42, display: 'forty-two' }, 'forty-two'],
  ];
  for (const [input, expected] of cases) {
    const html = renderFact({ display: 'as printed', company: 'AAA', ...input });
    const visible = html.replace(/<[^>]+>/g, '');
    assert.equal(visible.split(' (AAA,')[0], expected, JSON.stringify(input));
  }
});
