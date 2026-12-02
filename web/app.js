import { renderReport } from './report/render.mjs';

const records = document.querySelector('#records');
const report = document.querySelector('#report');
let latestRequest = 0;

async function fetchJson(url) {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return response.json();
}

async function showRecord(id) {
  const request = ++latestRequest;
  try {
    const record = await fetchJson(`/api/record/${encodeURIComponent(id)}`);
    if (request === latestRequest) {
      report.innerHTML = renderReport(record);
    }
  } catch {
    if (request === latestRequest) {
      report.textContent = 'Could not load the record.';
    }
  }
}

try {
  const entries = await fetchJson('/api/records');
  const options = entries.map(({ id, question }) => new Option(question, id));
  records.replaceChildren(...options);
  records.addEventListener('change', () => showRecord(records.value));
  if (options.length > 0) {
    await showRecord(records.value);
  }
} catch {
  report.textContent = 'Could not load the records.';
}
