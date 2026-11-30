const entities = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => entities[character]);
}

export function renderReport(record) {
  if (record === null || typeof record !== "object") {
    return '<p class="error">Invalid report record.</p>';
  }

  const version = record.record_version;
  if (version !== 1) {
    return `<p class="error">Unsupported record_version: ${escape(version)}</p>`;
  }

  return '<article class="report"></article>';
}
