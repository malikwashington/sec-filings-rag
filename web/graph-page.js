import { reportIdFrom } from './page.mjs';
import { lineageCsv } from './report/render.mjs';

const failureMessage = 'The lineage graph could not be made.';

async function showServerError(status, response) {
  const body = await response.json().catch(() => null);
  status.textContent = typeof body?.message === 'string' && body.message.trim()
    ? body.message
    : failureMessage;
}

function showMissingReport(status) {
  status.textContent = 'No such report.';
  const link = document.createElement('a');
  link.href = './';
  link.textContent = 'Ask another question';
  status.after(link);
}

async function showGraph() {
  const status = document.getElementById('graph-status');
  const id = reportIdFrom(location.search);
  if (!id) return showMissingReport(status);

  try {
    const response = await fetch('/api/record/' + encodeURIComponent(id));
    if (response.status === 404) return showMissingReport(status);
    if (!response.ok) return await showServerError(status, response);

    const record = await response.json();
    const graph = await fetch('/api/lineage-graph', {
      method: 'POST',
      headers: { 'Content-Type': 'text/csv' },
      body: lineageCsv(record),
    });
    if (!graph.ok) return await showServerError(status, graph);

    const html = await graph.text();
    document.open();
    document.write(html);
    document.close();

    const link = document.createElement('a');
    link.id = 'download-graph';
    link.download = `lineage-graph-${id}.html`;
    link.textContent = 'Download lineage graph (HTML)';
    link.href = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }));
    link.style.cssText = 'position:fixed;bottom:1rem;right:1rem;z-index:2147483647;' +
      'background:#fff;color:#173a63;padding:.6rem 1rem;border:1px solid;border-radius:.35rem;' +
      'font:600 1rem/1.4 system-ui,sans-serif;text-decoration:underline;';
    document.body.append(link);
  } catch {
    status.textContent = failureMessage;
  }
}

await showGraph();
