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

const notFoundWordings = {
  "no evidence served": "No evidence was found for this.",
  "company not in corpus": "That company is not in the filings available.",
  "period not covered": "The filings in scope do not cover that period.",
  "metric not available": "That measure is not available from these filings.",
};

export function renderReport(record) {
  const malformed = '<p class="error">Malformed report record.</p>';
  try {
    if (record?.record_version === 1 && (
      !Array.isArray(record.sections)
      || !Array.isArray(record.ledger)
      || !Array.isArray(record.rejected)
      || !Array.isArray(record.not_found)
      || record.sections.some((section) => !Array.isArray(section?.blocks)
        || section.blocks.some((claim) => !Array.isArray(claim?.parts)))
    )) {
      return malformed;
    }
    return renderRecord(record);
  } catch {
    return malformed;
  }
}

function renderRecord(record) {
  if (record === null || typeof record !== "object") {
    return '<p class="error">Invalid report record.</p>';
  }

  const version = record.record_version;
  if (version !== 1) {
    return `<p class="error">Unsupported record_version: ${escape(version)}</p>`;
  }

  const question = escape(record.question).replaceAll("&#39;", "'");
  const heading = `<h1>${question}</h1><p>Status: ${escape(record.status)}</p>`;
  const calls = [...record.ledger].sort((first, second) => first.sequence - second.sequence)
    .map(({ call_id, tool, arguments: args, disposition, handles }) => {
      const served = handles.map(escape).join(", ");
      const count = `${handles.length} ${handles.length === 1 ? "handle" : "handles"}`;
      return `<li>${escape(call_id)} ${escape(tool)} <code>${escape(JSON.stringify(args))}</code>`
        + ` — ${escape(disposition)}, ${count}${served ? ` (${served})` : ""}</li>`;
    }).join("");
  const lookup = `<section><h2>What was looked up</h2><ol>${calls}</ol></section>`;
  if (record.status === "failed") {
    return `<article class="report">${heading}<p>Failure: ${escape(record.failure)}</p>${lookup}</article>`;
  }

  const outcome = `<p>Outcome: ${escape(record.outcome)}</p>`;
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

  const notFound = record.not_found.length > 0
    ? `<section><h2>Not found</h2><ul>${record.not_found.map((entry) => {
      const { reason, subject, wording } = entry;
      const message = Object.hasOwn(notFoundWordings, reason) ? notFoundWordings[reason] : (wording ?? reason);
      return `<li>${escape(subject)}: ${escape(message)}</li>`;
    }).join("")}</ul></section>`
    : "";
  const rejected = record.rejected.length > 0
    ? `<p>Rejected claims: ${record.rejected.length}</p>`
    : "";

  return `<article class="report">${heading}${outcome}${sections}${notFound}${rejected}${lookup}</article>`;
}

export function citations(record) {
  try {
    if (record?.record_version !== 1 || record.status !== "ok"
      || !Array.isArray(record.sections)
      || !Array.isArray(record.ledger)
      || record.ledger.some((entry) => !Array.isArray(entry?.handles))
      || !Array.isArray(record.rejected)
      || !Array.isArray(record.not_found)
      || record.not_found.some((entry) => entry === null || typeof entry !== "object")
      || !Array.isArray(record.scope?.tickers)
      || !Array.isArray(record.scope?.forms)
      || (record.tokens != null && (typeof record.tokens !== "object" || Array.isArray(record.tokens)))) {
      return [];
    }

    const found = [];
    for (const [section, { blocks }] of record.sections.entries()) {
      if (!Array.isArray(blocks)) return [];
      for (const [block, { parts }] of blocks.entries()) {
        if (!Array.isArray(parts)) return [];
        for (const [part, { ref, start, end, rendered, text }] of parts.entries()) {
          if (ref === undefined && typeof text === "string") continue;
          if (typeof ref !== "string" || (rendered?.kind !== "fact" && rendered?.kind !== "text")) return [];
          found.push({ n: found.length + 1, section, block, part, ref, start: start ?? null, end: end ?? null, rendered });
        }
      }
    }
    return found;
  } catch {
    return [];
  }
}

function compareText(first, second) {
  return first < second ? -1 : first > second ? 1 : 0;
}

export function figureRows(record) {
  try {
    return citations(record)
      .filter(({ rendered }) => rendered.kind === "fact")
      .sort((first, second) => {
        const a = first.rendered;
        const b = second.rendered;
        return compareText(a.company, b.company)
          || compareText(a.metric, b.metric)
          || compareText(a.period_end, b.period_end)
          || first.n - second.n;
      })
      .map(({ n, rendered }) => {
        const { company, metric, period_start, period_end, display, scale, unit, display_source, filed, sec_url } = rendered;
        return {
          n,
          company,
          measure: metric,
          period: period_start ? `${period_start} to ${period_end}` : period_end,
          value: scale === "units" ? `${display} ${unit}` : `${display} ${scale} ${unit}`,
          as_printed: display_source === "cell" ? "as printed in the filing" : "value from tag",
          filed,
          sec_url,
        };
      });
  } catch {
    return [];
  }
}

export function renderFigures(record) {
  const rows = figureRows(record);
  if (rows.length === 0) {
    const report = renderReport(record);
    return report.startsWith('<p class="error">') ? report : "";
  }

  try {
    const body = rows.map(({ n, company, measure, period, value, as_printed, filed, sec_url }) => {
      const source = typeof sec_url === "string" && sec_url.startsWith("https://www.sec.gov/")
        ? `<a href="${escape(sec_url)}">SEC filing</a>`
        : "";
      return `<tr><td>${escape(company)}</td><td>${escape(measure)}</td><td>${escape(period)}</td>`
        + `<td style="text-align: right">${escape(value)}</td><td>${escape(as_printed)}</td><td>${escape(filed)}</td>`
        + `<td>${source}</td><td><a href="#L${n}">[${n}]</a></td></tr>`;
    }).join("");

    return '<section><h2>Figures cited</h2><table><thead><tr>'
      + '<th>Company</th><th>Measure</th><th>Period</th><th style="text-align: right">Value</th>'
      + '<th>As printed</th><th>Filed</th><th>Source</th><th>Lineage</th></tr></thead>'
      + `<tbody>${body}</tbody></table></section>`;
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}

export function renderSources(record) {
  const cited = citations(record);
  if (cited.length === 0) {
    const report = renderReport(record);
    return report.startsWith('<p class="error">') ? report : "";
  }

  try {
    const filings = Object.create(null);
    for (const { n, rendered: { accession, filed, sec_url } } of cited) {
      filings[accession] ??= { accession, filed, sec_url, numbers: [] };
      filings[accession].numbers.push(n);
    }

    const rows = Object.values(filings).sort((first, second) =>
      compareText(second.filed, first.filed) || compareText(first.accession, second.accession));
    const body = rows.map(({ accession, filed, sec_url, numbers }) => {
      const source = typeof sec_url === "string" && sec_url.startsWith("https://www.sec.gov/")
        ? `<a href="${escape(sec_url)}">Open on sec.gov</a>`
        : "";
      const links = numbers.map((n) => `<a href="#L${n}">[${n}]</a>`).join(" ");
      return `<tr><td>${escape(accession)}</td><td>${escape(filed)}</td><td>${source}</td>`
        + `<td>${numbers.length}</td><td>${links}</td></tr>`;
    }).join("");

    return '<section><h2>Filings cited</h2><table><thead><tr>'
      + '<th>Accession</th><th>Filed</th><th>Source</th><th>Citations</th><th>Lineage</th></tr></thead>'
      + `<tbody>${body}</tbody></table></section>`;
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}

function scopeLabel(values) {
  return values.length === 1 ? `${values[0]} (from the scope)` : "not recorded";
}

export function lineageRows(record) {
  try {
    const cited = citations(record);
    if (cited.length === 0) return [];

    const form = scopeLabel(record.scope.forms);
    const scopeCompany = scopeLabel(record.scope.tickers);
    const companies = Object.create(null);
    for (const { rendered } of cited) {
      if (rendered.kind === "fact") companies[rendered.accession] ??= rendered.company;
    }

    const calls = Object.create(null);
    for (const entry of record.ledger) {
      if (entry.matched !== true) continue;
      for (const handle of entry.handles) {
        if (!calls[handle] || entry.sequence - calls[handle].sequence < 0) {
          calls[handle] = entry;
        }
      }
    }

    let claimSection;
    let claimBlock;
    let claim;
    return cited.map(({ n, section, block, ref, start, end, rendered }) => {
      const { kind, blocks } = record.sections[section];
      if (section !== claimSection || block !== claimBlock) {
        let number = n;
        claim = blocks[block].parts.map((part) =>
          part.ref === undefined ? part.text : `[${number++}]`).join("");
        claimSection = section;
        claimBlock = block;
      }

      const isFact = rendered.kind === "fact";
      const fact = isFact ? rendered : {};
      const quote = isFact ? {} : rendered;
      const handle = start !== null && end !== null
        ? ref.replace(/@[^@]*$/, `@${start}-${end}`)
        : ref;
      const call = calls[ref];
      const missingCall = call ? "" : "no matching call";

      return {
        n,
        section: kind ?? "",
        claim,
        handle,
        kind: isFact ? "tagged fact" : "text",
        company: isFact ? fact.company ?? "" : companies[rendered.accession] ?? scopeCompany,
        form,
        filed: rendered.filed ?? "",
        accession: rendered.accession ?? "",
        sec_url: rendered.sec_url ?? "",
        link: quote.link ?? "",
        metric: fact.metric ?? "",
        tag: isFact ? "not recorded" : "",
        period_start: fact.period_start ?? "",
        period_end: fact.period_end ?? "",
        unit: fact.unit ?? "",
        value: fact.value ?? "",
        display: fact.display ?? "",
        scale: fact.scale ?? "",
        display_source: fact.display_source ?? "",
        block: fact.location?.block ?? quote.block ?? "",
        row: fact.location?.row ?? "",
        position: fact.location?.position ?? "",
        start: quote.start ?? "",
        end: quote.end ?? "",
        quote: quote.quote ?? "",
        call_sequence: call?.sequence ?? missingCall,
        call_tool: call?.tool ?? missingCall,
        call_arguments: call ? JSON.stringify(call.arguments) ?? "" : missingCall,
        call_id: call?.call_id ?? missingCall,
        call_recorded: call?.recorded ?? missingCall,
        payload_sha256: call?.payload_sha256 ?? missingCall,
        store_sha256: record.store_sha256 ?? "",
        inputs: "",
        question_id: record.question_id ?? "",
      };
    });
  } catch {
    return [];
  }
}

const lineageColumns = [
  "n", "section", "claim", "handle", "kind", "company", "form", "filed", "accession", "sec_url", "link",
  "metric", "tag", "period_start", "period_end", "unit", "value", "display", "scale", "display_source",
  "block", "row", "position", "start", "end", "quote", "call_sequence", "call_tool", "call_arguments",
  "call_id", "call_recorded", "payload_sha256", "store_sha256", "inputs", "question_id",
];

function csvLine(values) {
  return values.map((value) => {
    const cell = String(value ?? "");
    const guard = /^[=+@\t\r]/.test(cell)
      || (cell.startsWith("-") && !/^-(?:\d+(?:,\d+)*(?:\.\d*)?|\.\d+)(?![\s\S])/.test(cell));
    return `"${guard ? "'" : ""}${cell.replaceAll('"', '""')}"`;
  }).join(",") + "\r\n";
}

export function lineageCsv(record) {
  try {
    const rows = lineageRows(record).map((row) => csvLine(lineageColumns.map((column) => row[column])));
    return csvLine(lineageColumns) + rows.join("");
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}

const lineageHeadings = [
  "#", "Claim", "Evidence", "Company", "Filing", "Position", "Value or quotation", "Tool call",
  "Payload digest", "Store", "Inputs",
];

function lineageLink(address, label) {
  return typeof address === "string" && address.startsWith("https://www.sec.gov/")
    ? ` <a href="${escape(address)}">${label}</a>`
    : "";
}

function renderLineageRow(row) {
  const isFact = row.kind === "tagged fact";
  const unmatched = row.call_sequence === "no matching call";
  const block = row.block === "" ? "" : `block ${escape(row.block)}`;
  const period = row.period_start ? `${escape(row.period_start)} to ${escape(row.period_end)}` : escape(row.period_end);
  const location = block && `${block}, row ${escape(row.row)}, position ${escape(row.position)}`;
  const position = isFact
    ? [escape(row.metric), escape(row.tag), period, escape(row.unit), location].filter((part) => part).join(" · ")
    : `${block}, characters ${escape(row.start)}–${escape(row.end)}`;
  const scale = row.scale === "units" ? "" : ` ${escape(row.scale)}`;
  const value = isFact
    ? `${escape(row.display)}${scale} ${escape(row.unit)}`
    : escape(Array.from(row.quote).slice(0, 160).join(""));
  const call = unmatched
    ? "no matching call"
    : `${escape(row.call_sequence)} ${escape(row.call_tool)} <code>${escape(row.call_arguments)}</code>`;
  const digest = unmatched ? "no matching call" : String(row.payload_sha256).slice(0, 12);
  const tone = unmatched ? ' style="background-color: #fee2e2; color: #991b1b"' : "";
  const section = Object.hasOwn(sectionHeadings, row.section) ? sectionHeadings[row.section] : row.section;

  return `<tr id="L${row.n}"${tone}><td>${row.n}</td><td title="${escape(section)}">${escape(row.claim)}</td>`
    + `<td>${escape(row.kind)} <code>${escape(row.handle)}</code></td><td>${escape(row.company)}</td>`
    + `<td>${escape(row.form)} · ${escape(row.filed)} · ${escape(row.accession)}`
    + lineageLink(row.sec_url, "SEC filing") + lineageLink(row.link, "open at this passage") + "</td>"
    + `<td>${position}</td><td>${value}</td><td>${call}</td>`
    + `<td title="${escape(row.payload_sha256)}">${escape(digest)}</td>`
    + `<td>${escape(String(row.store_sha256).slice(0, 12))}</td><td>${escape(row.inputs)}</td></tr>`;
}

export function renderLineage(record) {
  const rows = lineageRows(record);
  if (rows.length === 0) {
    const report = renderReport(record);
    return report.startsWith('<p class="error">') ? report : "";
  }

  try {
    const headings = lineageHeadings.map((heading) => `<th>${heading}</th>`).join("");
    const body = rows.map(renderLineageRow).join("");
    return `<table><thead><tr>${headings}</tr></thead><tbody>${body}</tbody></table>`
      + '<p class="lineage-legend">“not recorded” marks missing filing form, quotation company or fact tag. '
      + "The record also omits the choosing rule, payload text, per-call and search index fingerprints, "
      + "restatements, computed inputs and SEC table-cell anchors.</p>";
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}
