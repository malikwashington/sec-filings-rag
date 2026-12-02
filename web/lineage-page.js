import { reportIdFrom } from './page.mjs';
import { escape, lineageCsv, renderDocument, renderLineage } from './report/render.mjs';

async function fetchJson(url) {
  try {
    const response = await fetch(url);
    if (response.ok) return await response.json();
  } catch {
    // A network error or unreadable JSON makes this resource unavailable.
  }
}

function lineageDocument(record, theme) {
  // Render an empty report shell to reuse the themed styles and validated logo.
  const shell = new DOMParser().parseFromString(renderDocument({}, theme), 'text/html');
  const style = shell.querySelector('style');
  const nav = shell.querySelector('.report-nav');
  const title = 'Data lineage — ' + (record.question ?? '');
  nav.querySelector('.report-nav-title').textContent = title;
  nav.querySelector('.report-nav-links').replaceChildren();

  return '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width, initial-scale=1">'
    + `<title>${escape(title)}</title>${style.outerHTML}</head><body>${nav.outerHTML}`
    + '<main id="top" class="report"><section aria-labelledby="lineage-heading" style="overflow-x:auto">'
    + `<h1 id="lineage-heading">Data lineage</h1>${renderLineage(record)}</section></main></body></html>`;
}

async function showLineage() {
  const id = reportIdFrom(location.search);
  const record = id && await fetchJson('/api/record/' + encodeURIComponent(id));
  if (!record) {
    const status = document.getElementById('lineage-status');
    status.textContent = 'No such report.';
    const link = document.createElement('a');
    link.href = './';
    link.textContent = 'Ask another question';
    status.after(link);
    return;
  }

  const theme = await fetchJson('/report/themes/eliza.json') ?? await fetchJson('/report/theme.json');
  const html = lineageDocument(record, theme);
  document.open();
  document.write(html);
  document.close();

  const link = document.createElement('a');
  link.id = 'download-lineage';
  link.download = `lineage-${id}.csv`;
  link.textContent = 'Download lineage (CSV)';
  link.href = URL.createObjectURL(new Blob([lineageCsv(record)], { type: 'text/csv;charset=utf-8' }));
  document.querySelector('.report-nav-links').append(link);
}

await showLineage();
