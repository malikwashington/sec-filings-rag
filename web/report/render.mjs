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

export function renderFact(rendered) {
  const { display, scale, unit, company, metric, period_start, period_end, sec_url, location } = rendered;
  const scaleLabel = scale === "units" ? "" : ` ${escape(scale)}`;
  const figure = `${escape(display)}${scaleLabel} ${escape(unit)}`;
  const linkedFigure = sec_url?.startsWith("https://www.sec.gov/")
    ? `<a href="${escape(sec_url)}">${figure}</a>`
    : figure;
  const period = period_start
    ? `${escape(period_start)} to ${escape(period_end)}`
    : escape(period_end);
  const locationLabel = location === null || location === undefined
    ? ""
    : `, block ${escape(location.block)}, row ${escape(location.row)}, position ${escape(location.position)}`;

  return `<span class="fact">${linkedFigure} (${escape(company)}, ${escape(metric)}, ${period}${locationLabel})</span>`;
}

export function renderText(rendered) {
  const { quote, accession, filed, block, link, context } = rendered;
  const passageLink = link?.startsWith("https://www.sec.gov/")
    ? ` <a href="${escape(link)}">open at this passage</a>`
    : "";

  return `<blockquote>${escape(quote)}</blockquote>`
    + `<p>Filing ${escape(accession)}, filed ${escape(filed)}, block ${escape(block)}${passageLink}</p>`
    + `<details><summary>Surrounding passage</summary>${escape(context)}</details>`;
}

const sectionHeadings = {
  summary: "Summary",
  figures: "Figures",
  discussion: "Discussion",
  comparison: "Comparison",
};

export function renderReport(record) {
  if (record === null || typeof record !== "object") {
    return '<p class="error">Invalid report record.</p>';
  }

  const version = record.record_version;
  if (version !== 1) {
    return `<p class="error">Unsupported record_version: ${escape(version)}</p>`;
  }

  const sections = record.sections.map(({ kind, blocks }) => {
    const claims = blocks.map(({ parts }) => {
      const content = parts.map(({ text, rendered }) => {
        if (text !== undefined) {
          return escape(text);
        }
        return rendered.kind === "fact" ? renderFact(rendered) : renderText(rendered);
      }).join("");
      return `<p>${content}</p>`;
    }).join("");
    return `<section><h2>${sectionHeadings[kind]}</h2>${claims}</section>`;
  }).join("");

  return `<article class="report">${sections}</article>`;
}
