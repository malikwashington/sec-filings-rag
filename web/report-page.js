import { reportIdFrom } from './page.mjs';
import { lineageCsv, renderDocument } from './report/render.mjs';

async function fetchJson(url) {
  try {
    const response = await fetch(url);
    if (response.ok) return await response.json();
  } catch {
    // Treat a network error or unreadable JSON as an unavailable resource.
  }
  return undefined;
}

async function loadTheme() {
  return (await fetchJson('/report/themes/eliza.json')) ?? fetchJson('/report/theme.json');
}

async function fetchLineageGraph(record) {
  const response = await fetch('/api/lineage-graph', {
    method: 'POST',
    headers: { 'Content-Type': 'text/csv;charset=utf-8' },
    body: lineageCsv(record),
  });
  if (response.ok) return response.text();
}

function showMissingReport() {
  const status = document.getElementById('report-status');
  status.textContent = 'No such report.';
  const link = document.createElement('a');
  link.href = './';
  link.textContent = 'Ask another question';
  status.after(link);
}

function newQuestionLink() {
  const link = document.createElement('a');
  link.href = './';
  link.textContent = 'Ask a New Question';
  link.setAttribute('style', 'text-decoration: underline');
  return link;
}

function lineagePageLink(page, id, label) {
  const link = document.createElement('a');
  link.href = `${page}?id=${encodeURIComponent(id)}`;
  link.target = '_blank';
  link.rel = 'noopener';
  link.textContent = label;
  return link;
}

async function showReport() {
  const id = reportIdFrom(location.search);
  const record = id && await fetchJson('/api/record/' + encodeURIComponent(id));
  if (!record) {
    showMissingReport();
    return;
  }

  const [theme, graph] = await Promise.all([
    loadTheme(),
    fetchLineageGraph(record).catch(() => undefined),
  ]);
  const html = renderDocument(record, theme, graph);
  document.open();
  document.write(html);
  document.close();

  const downloads = document.querySelector('.csv-download');
  if (downloads) {
    downloads.replaceChildren(
      lineagePageLink('lineage.html', id, 'Open data lineage'),
      ' · ',
      lineagePageLink('graph.html', id, 'Open lineage graph'),
    );
  }

  const nav = document.querySelector('nav.report-nav');
  if (nav) {
    const link = document.createElement('a');
    link.id = 'download-report';
    link.download = `filing-report-${id}.html`;
    link.textContent = 'Download Report (HTML)';
    link.setAttribute('style', 'text-decoration: underline');
    link.href = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }));
    const downloadRow = document.createElement('div');
    downloadRow.className = 'report-nav-download';
    downloadRow.setAttribute('style', 'grid-column: 2; grid-row: 2; text-align: center;');
    downloadRow.append(link, ' · ', newQuestionLink());
    const top = document.querySelector('nav.report-nav > .report-nav-top');
    if (top) {
      const logo = top.querySelector('.logo');
      if (logo) logo.style.gridRow = '1 / span 2';
      const title = top.querySelector('.report-nav-title');
      if (title) title.style.gridRow = '1';
      top.append(downloadRow);
    } else {
      nav.append(downloadRow);
    }
  }
  const bottomRow = document.createElement('p');
  bottomRow.setAttribute('style', 'text-align:center');
  bottomRow.append(newQuestionLink());
  document.body.append(bottomRow);
}

await showReport();
