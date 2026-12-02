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

function renderClaimNotes(findings) {
  if (!Array.isArray(findings)) return "";

  let notes = "";
  for (const finding of findings) {
    if (finding === null || typeof finding !== "object" || Array.isArray(finding)) continue;
    const { kind, word, expected, ticker } = finding;
    if (kind !== "name_spelling" || typeof word !== "string"
      || typeof expected !== "string" || typeof ticker !== "string") continue;
    notes += `<p class="claim-note">Spelling: "${escape(word)}" should read "${escape(expected)}".</p>`;
  }
  return notes;
}

export function renderFact(rendered) {
  const { company, metric, period_start, period_end, sec_url, location } = rendered;
  const figure = escape(figureValue(rendered));
  const linkedFigure = sec_url?.startsWith("https://www.sec.gov/")
    ? `<a href="${escape(sec_url)}">${figure}</a>`
    : figure;
  const period = period_start
    ? `${escape(period_start)} to ${escape(period_end)}`
    : escape(period_end);
  const locationLabel = location === null || location === undefined
    ? ""
    : `, block ${escape(location.block)}, row ${escape(location.row)}, position ${escape(location.position)}`;

  return `<span class="fact" title="${escape(figureDescription(rendered))}">${linkedFigure} (${escape(company)}, ${escape(metric)}, ${period}${locationLabel})</span>`;
}

export function renderCalc(rendered) {
  const { metric, company, period_start, period_end, inputs } = rendered;
  const period = period_start
    ? `${escape(period_start)} to ${escape(period_end)}`
    : escape(period_end);
  const formula = inputs.map(({ role, rendered: fact }) =>
    `${escape(role)} ${fact === null ? "input not recorded" : renderFact(fact)}`).join("; ");

  return `<span class="calc" title="${escape(figureDescription(rendered))}">${escape(figureValue(rendered))} (computed by us: `
    + `${escape(metric)}, ${escape(company)}, ${period}; ${formula})</span>`;
}

function passageUrl({ link, sec_url, url, quote }) {
  const address = link || sec_url || url;
  if (typeof address !== "string") return "";
  const base = address.split("#", 1)[0];
  let run = [];
  let best = [];
  for (const word of (quote ?? "").trim().split(/\s+/u).slice(1)) {
    if (!/^[\p{L}'’-]+$/u.test(word) || !/\p{L}/u.test(word)) {
      run = [];
      continue;
    }
    run.push(word);
    if (run.length > best.length) best = run;
    if (run.length === 6) break;
  }
  if (best.length < 3) return base;
  const phrase = encodeURIComponent(best.join(" ")).replaceAll("-", "%2D").replaceAll("'", "%27");
  return base + "#:~:text=" + phrase;
}

export function renderText(rendered) {
  const { quote, accession, filed, block, context } = rendered;
  const passageLink = lineageLink(passageUrl(rendered), "open at this passage");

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
  const lookup = renderLookup(record);
  if (record.status === "failed") {
    return `<article class="report">${heading}<p>Failure: ${escape(record.failure)}</p>${lookup}</article>`;
  }

  const outcome = `<p>Outcome: ${escape(record.outcome)}</p>`;
  const sections = record.sections.map(({ kind, blocks }) => {
    const claims = blocks.map(({ parts, findings }) => {
      const content = parts.map(({ text, rendered }) => {
        if (text !== undefined) {
          return escape(text);
        }
        if (rendered.kind === "calc") return renderCalc(rendered);
        return rendered.kind === "fact" ? renderFact(rendered) : renderText(rendered);
      }).join("");
      return `<p>${content}</p>${renderClaimNotes(findings)}`;
    }).join("");
    return `<section><h2>${sectionHeadings[kind]}</h2>${claims}</section>`;
  }).join("");

  const notFound = renderNotFound(record);
  const rejected = record.rejected.length > 0
    ? `<p>Rejected claims: ${record.rejected.length}</p>`
    : "";

  return `<article class="report">${heading}${outcome}${sections}${notFound}${rejected}${lookup}</article>`;
}

function renderLookup(record) {
  const calls = [...record.ledger].sort((first, second) => first.sequence - second.sequence)
    .map(({ call_id, tool, arguments: args, disposition, handles }) => {
      const served = handles.map(escape).join(", ");
      const count = `${handles.length} ${handles.length === 1 ? "handle" : "handles"}`;
      return `<li>${escape(call_id)} ${escape(tool)} <code>${escape(JSON.stringify(args))}</code>`
        + ` — ${escape(disposition)}, ${count}${served ? ` (${served})` : ""}</li>`;
    }).join("");
  return `<section><h2>What was looked up</h2><ol>${calls}</ol></section>`;
}

function renderNotFound(record) {
  return record.not_found.length > 0
    ? `<section><h2>Not found</h2><ul>${record.not_found.map((entry) => {
      const { reason, subject, wording, need, cited } = entry;
      const message = cited !== true && Object.hasOwn(notFoundWordings, reason)
        ? notFoundWordings[reason]
        : (wording ?? reason);
      return `<li>${escape(subject)}: ${escape(message)}${need == null ? "" : ` ${escape(need)}`}</li>`;
    }).join("")}</ul></section>`
    : "";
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
          if (typeof ref !== "string" || !["fact", "text", "calc"].includes(rendered?.kind)) return [];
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

const computedFigureLabel = "computed by us";

function printedLabel(rendered) {
  return Object.hasOwn(rendered, "label") ? (rendered.label ?? "") : "not recorded";
}

export function figureRows(record, cited = citations(record)) {
  try {
    return cited
      .filter(({ rendered }) => rendered.kind === "fact" || rendered.kind === "calc")
      .sort((first, second) => {
        const a = first.rendered;
        const b = second.rendered;
        return compareText(a.company, b.company)
          || compareText(a.metric, b.metric)
          || compareText(a.period_end, b.period_end)
          || first.n - second.n;
      })
      .map(({ n, rendered }) => {
        const { company, metric, period_start, period_end, display_source, filed, sec_url } = rendered;
        const computed = rendered.kind === "calc";
        const factLabel = display_source === "cell" ? "as printed in the filing" : "value from tag";
        return {
          n,
          company,
          measure: metric,
          period: period_start ? `${period_start} to ${period_end}` : period_end,
          value: figureValue(rendered),
          as_printed: computed ? computedFigureLabel : factLabel,
          label: computed ? computedFigureLabel : printedLabel(rendered),
          filed,
          sec_url,
        };
      });
  } catch {
    return [];
  }
}

export function renderFigures(record) {
  const cited = citations(record);
  const rows = figureRows(record, cited);
  if (rows.length === 0) {
    const report = renderReport(record);
    return report.startsWith('<p class="error">') ? report : "";
  }

  try {
    const body = rows.map(({ n, company, measure, period, value, as_printed, sec_url }) => {
      const title = figureDescription(cited[n - 1].rendered);
      const source = typeof sec_url === "string" && sec_url.startsWith("https://www.sec.gov/")
        ? `<a href="${escape(sec_url)}">SEC filing</a>`
        : "";
      return `<tr><td>${escape(company)}</td><td>${escape(measure)}</td><td>${escape(period)}</td>`
        + `<td style="text-align: right" title="${escape(title)}">${escape(value)}</td><td>${escape(as_printed)}</td>`
        + `<td>${source}</td><td><a href="#L${n}">[${n}]</a></td></tr>`;
    }).join("");

    const note = rows.some(({ as_printed }) => as_printed === computedFigureLabel)
      ? "<p>Computed figures are our arithmetic on the filing's tagged figures. "
        + "They are not the company's own adjusted measures.</p>"
      : "";
    return '<section><h2>Figures cited</h2><table><thead><tr>'
      + '<th>Company</th><th>Measure</th><th>Period</th><th style="text-align: right">Value</th>'
      + '<th>Value source</th><th>Source</th><th>Lineage</th></tr></thead>'
      + `<tbody>${body}</tbody></table>${note}</section>`;
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}

export function unavailableRows(record) {
  if (record?.status !== "ok" || !Array.isArray(record.unavailable) || record.unavailable.length === 0
    || renderReport(record).startsWith('<p class="error">')) return [];

  try {
    return record.unavailable.map(({ ticker, metric, period_end, status, sequence }, index) => ({
      n: index + 1,
      company: ticker,
      metric,
      period: period_end,
      why: status,
      call: sequence,
    }));
  } catch {
    return [];
  }
}

export function renderUnavailable(record) {
  const rows = unavailableRows(record);
  if (rows.length === 0) return "";

  return '<section><h2>Not available, and why</h2>' + unavailableTable(rows) + '</section>';
}

function unavailableTable(rows) {
  const body = rows.map(({ company, metric, period, why, call }) =>
    `<tr><td>${escape(company)}</td><td>${escape(metric)}</td><td>${escape(period)}</td>`
    + `<td>${escape(why)}</td><td>${escape(call)}</td></tr>`).join("");
  return '<table><thead><tr>'
    + '<th>Company</th><th>Metric</th><th>Period</th><th>Why</th><th>Call</th></tr></thead>'
    + `<tbody>${body}</tbody></table>`;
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
    const askMode = record.settings?.ask_mode;
    const useQuotationCompany = record.workflow != null || askMode === "workflow" || askMode === "loop";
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
    const provenance = record.provenance;
    const unrecorded = "not recorded";
    const setupFingerprint = provenance == null ? unrecorded : provenance.setup.fingerprint ?? "";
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
      const isCalc = rendered.kind === "calc";
      const figure = isFact || isCalc ? rendered : {};
      const fact = isFact ? rendered : {};
      const quote = rendered.kind === "text" ? rendered : {};
      const quoteCompany = useQuotationCompany && typeof quote.company === "string" && quote.company !== ""
        ? quote.company
        : companies[rendered.accession] ?? scopeCompany;
      const handle = start !== null && end !== null
        ? ref.replace(/@[^@]*$/, `@${start}-${end}`)
        : ref;
      const call = calls[ref];
      const missingCall = call ? "" : "no matching call";
      const source = provenance?.sources.find((entry) => entry.accession === rendered.accession);

      return {
        n,
        section: kind ?? "",
        claim,
        handle,
        kind: isCalc ? "computed figure" : isFact ? "tagged fact" : "text",
        company: isFact || isCalc ? figure.company ?? "" : quoteCompany,
        form,
        filed: rendered.filed ?? "",
        accession: rendered.accession ?? "",
        sec_url: rendered.sec_url ?? "",
        link: quote.link ?? "",
        metric: (isCalc && figure.basis !== "operating" ? figure.label : null) ?? figure.metric ?? "",
        tag: isFact ? "not recorded" : "",
        label: isCalc ? computedFigureLabel : isFact ? printedLabel(fact) : "",
        period_start: figure.period_start ?? "",
        period_end: figure.period_end ?? "",
        unit: figure.unit ?? "",
        value: figure.value ?? "",
        display: figure.display ?? "",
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
        inputs: isCalc ? rendered.inputs.map(({ role, metric, rendered: input }) => {
          const detail = input === null ? "input not recorded" : `${input.value} "${printedLabel(input)}"`;
          return `${role} ${metric} ${detail}`;
        }).join("; ") : "",
        question_id: record.question_id ?? "",
        document_sha256: source ? source.document_canonical_sha256 ?? "" : unrecorded,
        fetched_at: source ? source.fetched_at ?? "" : unrecorded,
        extraction_sha256: source ? source.extraction_sha256 ?? "" : unrecorded,
        setup_fingerprint: setupFingerprint,
      };
    });
  } catch {
    return [];
  }
}

const lineageColumns = [
  "n", "section", "claim", "handle", "kind", "company", "form", "filed", "accession", "sec_url", "link",
  "metric", "tag", "label", "period_start", "period_end", "unit", "value", "display", "scale", "display_source",
  "block", "row", "position", "start", "end", "quote", "call_sequence", "call_tool", "call_arguments",
  "call_id", "call_recorded", "payload_sha256", "store_sha256", "inputs", "question_id",
  "document_sha256", "fetched_at", "extraction_sha256", "setup_fingerprint",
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

function isLineageDigest(digest) {
  return typeof digest === "string" && digest.length === 64 && !/[^0-9a-f]/i.test(digest);
}

function lineageDocumentDigest(digest) {
  if (digest === "not recorded") return " · SHA-256 not recorded";
  if (isLineageDigest(digest)) {
    return ` · SHA-256 <code title="${escape(digest)}">${escape(digest.slice(0, 12))}</code>`;
  }
  return "";
}

function lineageSetup(provenance) {
  if (provenance == null) return "not recorded";
  const { fingerprint, errors } = provenance.setup;
  if (fingerprint !== null) return `<code>${escape(fingerprint)}</code>`;
  const reasons = Object.keys(errors).sort().map((part) => `${escape(part)}: ${escape(errors[part])}`);
  return `not computed (${reasons.join("; ")})`;
}

function lineagePosition(row, isFigure) {
  const block = row.block === "" ? "" : `block ${escape(row.block)}`;
  const period = row.period_start ? `${escape(row.period_start)} to ${escape(row.period_end)}` : escape(row.period_end);
  const location = block && `${block}, row ${escape(row.row)}, position ${escape(row.position)}`;
  return isFigure
    ? [escape(row.metric), escape(row.tag), period, escape(row.unit), location]
      .filter((part) => part).join(" · ")
    : `${block}, characters ${escape(row.start)}–${escape(row.end)}`;
}

function briefLineagePosition(row) {
  return [row.block !== "" && `Block ${escape(row.block)}`,
    row.row !== "" && `row ${escape(row.row)}`, row.position !== "" && `col ${escape(row.position)}`,
    row.start !== "" && row.end !== "" && `chars ${escape(row.start)}–${escape(row.end)}`]
    .filter(part => part).join(" · ");
}

function renderLineageRow(row, rendered, brief) {
  const isFigure = row.kind === "tagged fact" || row.kind === "computed figure";
  const unmatched = row.call_sequence === "no matching call";
  const position = brief ? briefLineagePosition(row) : lineagePosition(row, isFigure);
  const value = isFigure
    ? `<span title="${escape(figureDescription(rendered))}">${escape(figureValue(rendered))}</span>`
    : escape(Array.from(row.quote).slice(0, 160).join(""));
  const call = unmatched
    ? "no matching call"
    : `${escape(row.call_sequence)} ${escape(row.call_tool)} <code>${escape(row.call_arguments)}</code>`;
  const digest = unmatched ? "no matching call" : String(row.payload_sha256).slice(0, 12);
  const tone = unmatched ? ' style="background-color: #fee2e2; color: #991b1b"' : "";

  const section = Object.hasOwn(sectionHeadings, row.section) ? sectionHeadings[row.section] : row.section;
  const claim = escape(row.claim);
  const claimCell = brief ? `<td title="${claim}"><span class="lineage-claim">${claim}</span></td>`
    : `<td title="${escape(section)}">${claim}</td>`;
  const filed = isFigure ? "" : ` · ${escape(row.filed)}`;
  const inputs = rendered.kind === "calc" ? rendered.inputs.map(({ role, metric, rendered: input }) =>
    `${role} ${metric} ${input ? figureValue(input) : "input not recorded"}`).join("; ") : "";
  const number = escape(row.n);
  return `<tr id="L${number}"${tone}><td>${number}</td>${claimCell}`
    + `<td>${escape(row.kind)} <code>${escape(row.handle)}</code></td><td>${escape(row.company)}</td>`
    + `<td>${escape(row.form)}${filed} · ${escape(row.accession)}`
    + lineageLink(row.sec_url, "SEC filing")
    + (rendered.kind === "text" ? lineageLink(passageUrl(rendered), "open at this passage") : "")
    + lineageDocumentDigest(row.document_sha256) + "</td>"
    + `<td>${position}</td><td>${value}</td><td>${call}</td>`
    + `<td title="${escape(row.payload_sha256)}">${escape(digest)}</td>`
    + `<td>${escape(String(row.store_sha256).slice(0, 12))}</td><td>${escape(inputs)}</td></tr>`;
}

export function renderLineage(record, brief = false) {
  const rows = lineageRows(record);
  if (rows.length === 0) {
    const report = renderReport(record);
    return report.startsWith('<p class="error">') ? report : "";
  }

  try {
    const headings = lineageHeadings.map((heading) => `<th>${brief && heading === "Value or quotation" ? "Value or Quotation" : heading}</th>`).join("");
    const cited = citations(record);
    const body = rows.map((row, index) => renderLineageRow(row, cited[index].rendered, brief)).join("");
    const check = rows.some((row) => isLineageDigest(row.document_sha256))
      ? "Each figure can be checked against the SEC's copy of its filing. The SEC adds one script tag, "
        + "whose address changes over time, just before the end of every HTML page it serves, so a digest "
        + "of the page as downloaded does not repeat. The SHA-256 in each row is of the filing's document "
        + "with that tag removed: <code>filingqa verify-source --record FILE</code> downloads each filing "
        + "this answer cites, removes the tag and compares. A row with no SHA-256 cannot be checked this way. "
        + "A matching digest shows the answer was read from that exact document. It is not a signature "
        + "and does not show that this report was not edited."
      : "This answer's filings cannot be checked by digest: its record holds no SHA-256 of the filings' "
        + "documents with the SEC's injected script tag removed. The SEC adds that tag, whose address "
        + "changes over time, to every HTML page it serves, so a digest of the page as served cannot be "
        + "reproduced. <code>filingqa verify-source --record FILE</code> reports such filings as not checked.";
    if (!brief) {
      return `<p class="lineage-check">${check}</p>`
        + `<p class="lineage-setup">Setup fingerprint: ${lineageSetup(record.provenance)}</p>`
        + `<table><thead><tr>${headings}</tr></thead><tbody>${body}</tbody></table>`
        + '<p class="lineage-legend">“not recorded” marks missing filing form, quotation company or fact tag, '
        + "and provenance in records made before it was recorded. The record also omits the choosing rule, "
        + "payload text, per-call store fingerprints, restatements and SEC table-cell anchors. "
        + "The SHA-256 column is of each document with the SEC's injected script tag removed; "
        + "the record also keeps the digest of the page as served.</p>";
    }
    return `<table><thead><tr>${headings}</tr></thead><tbody>${body}</tbody></table>`
      + '<p class="lineage-legend"><strong>#</strong> the citation number used in the text; '
      + '<strong>Claim</strong> the sentence that cites it; <strong>Company</strong> the ticker; '
      + '<strong>Filing</strong> link to the SEC copy of the filing; <strong>Position</strong> where in the filing: '
      + '<em>Block</em> is the numbered paragraph or table in the filing’s text as extracted, '
      + '<em>row/col</em> the cell of a table, <em>chars</em> the start and end of the quotation within the block; '
      + '<strong>Value or Quotation</strong> the figure as printed, or the quoted words.</p>'
      + `<details><summary>How to verify these sources</summary><p class="lineage-check">${check}</p>`
      + (record.provenance?.setup ? `<p class="lineage-setup">Setup fingerprint: ${lineageSetup(record.provenance)}</p>` : "")
      + "</details>";
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}

const outcomeBadges = {
  answered: ["Answered", "green"],
  partial: ["Partly answered", "amber"],
  not_found: ["Not found", "amber"],
  failed: ["Failed", "red"],
};

function formatReportCost(value) {
  if (typeof value !== "number" && typeof value !== "string") return "";
  const decimal = /^([+-]?)(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/.exec(String(value));
  if (!decimal) return "";

  const [, sign, whole, fraction = "", exponent = "0"] = decimal;
  const coefficient = whole + fraction;
  if (!coefficient) return "";
  const prefix = sign === "-" ? "-" : "";
  const kept = whole.length + +exponent + 4;
  if (kept < 0 || !/[1-9]/.test(coefficient)) return prefix + "0.0000";

  const digits = Array.from(("0" + coefficient.slice(0, kept).padEnd(kept, "0")).padStart(5, "0"));
  if (coefficient[kept] >= "5") {
    let at = digits.length - 1;
    while (digits[at] === "9") {
      digits[at] = "0";
      at -= 1;
    }
    digits[at] = String(+digits[at] + 1);
  }
  const integer = digits.slice(0, -4).join("").replace(/^0+(?=\d)/, "");
  return `${prefix}${integer}.${digits.slice(-4).join("")}`;
}

function askedAt(created) {
  // Stored timestamps are UTC. Keep unrecognised legacy dates as supplied.
  const utc = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(?:Z|\+00:00)$/.exec(created);
  if (!utc) return created;
  const [, year, month, day, time] = utc;
  const months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
  return months[+month - 1] ? `${+day} ${months[+month - 1]} ${year}, ${time} UTC` : created;
}

const lookupActions = {
  search_text: "Searched filing text", get_facts: "Looked up figures", select_evidence: "Selected evidence",
};

function lookupLines(record) {
  const calls = [...record.ledger].sort((a, b) => a.sequence - b.sequence);
  const handleCompanies = Object.create(null);
  const lines = calls.map(({ tool, arguments: args, handles, disposition }) => {
    const what = args?.query ? `“${args.query}”`
      : [args?.metric?.replaceAll("_", " "), args?.span].filter(part => part).join(", ");
    const tickers = args?.tickers ?? (args?.handles ?? []).flatMap(handle => handleCompanies[handle] ?? [])
      .filter((ticker, index, all) => all.indexOf(ticker) === index);
    const counts = Object.create(null);
    for (const handle of handles) {
      if (args?.tickers) handleCompanies[handle] = args.tickers;
      const type = handle.startsWith("C-") ? "calculation" : handle.startsWith("F-") ? "figure"
        : handle.startsWith("S-") || tool === "search_text" ? "passage" : "result";
      counts[type] = (counts[type] ?? 0) + 1;
    }
    if (!handles.length) counts[tool === "search_text" ? "passage" : tool === "get_facts" ? "figure" : "result"] = 0;
    const result = disposition === "served" ? Object.entries(counts).map(([type, count]) =>
      `${count} ${type}${count === 1 ? "" : "s"}`).join(", ") : disposition;
    const action = Object.hasOwn(lookupActions, tool) ? lookupActions[tool] : tool;
    return `<li>${[action, what, tickers.join(", "), result].map(escape).join(" — ")}</li>`;
  });
  return `<section><h2>What was looked up</h2><ol>${lines.join("")}</ol></section>`;
}

function printedFigure(figure) {
  const scale = figure.scale === "units" ? "" : figure.scale;
  const unit = figure.unit === "ratio" && String(figure.display).endsWith("%") ? "" : figure.unit;
  return [figure.display, scale, unit].filter(value => value != null && value !== "").join(" ");
}

function figureDescription(figure) {
  const { company, metric, label, period_start, period_end, location } = figure;
  const period = [period_start, period_end].filter(part => part).join(" to ");
  const description = [figure.display != null && printedFigure(figure), company, metric, label && `printed as "${label}"`, period, figure.filed && `filed ${figure.filed}`,
    location?.block != null && `block ${location.block}`, location?.row != null && `row ${location.row}`,
    location?.position != null && `position ${location.position}`].filter(part => part).join(", ");
  if (figure.kind !== "calc") return description;
  const inputs = (figure.inputs ?? []).map(({ role, rendered }) => [role,
    rendered ? `${figureValue(rendered)} (${figureDescription(rendered)})` : "input not recorded"].filter(part => part).join(" "));
  return ["computed by us: " + description, ...inputs].join("; ");
}

function claimEvidence(rendered, forms) {
  const { quote, context, filed, link, sec_url } = rendered;
  const full = [quote && !context?.includes(quote) && quote, context]
    .filter(part => part);
  const passage = quote ? `<blockquote class="quote-preview">${escape(quote)}</blockquote>` : "";
  const details = full.length ? `<details><summary>Show full passage</summary>${full
    .map(text => `<p>${escape(text)}</p>`).join("")}</details>` : "";
  const form = rendered.form ?? (forms?.length === 1 ? forms[0] : "");
  const source = [escape(form), rendered.kind === "text" && filed && `filed ${escape(filed)}`,
    lineageLink(rendered.kind === "text" ? passageUrl(rendered) : link || sec_url,
      "Open in SEC filing ↗").trim()].filter(part => part).join(" · ");
  return passage + details + (source ? `<p class="claim-source">${source}</p>` : "");
}

function passageHeadingSuffix(workflow, ledger, ticker) {
  if (workflow == null || (workflow.rounds != null && !Array.isArray(workflow.rounds))) return "";

  let gathered = 0;
  let relevant = 0;
  const batches = [];
  for (const { actions, judged } of workflow.rounds ?? []) {
    for (const { need, tool, arguments: args, sequence } of actions) {
      if (need === null || tool !== "search_text" || args?.tickers?.length !== 1
        || args.tickers[0] !== ticker || sequence === null) continue;
      const call = ledger.find((entry) => entry.sequence === sequence);
      gathered += call?.handles.length ?? 0;
    }
    for (const batch of judged) {
      if (batch.ticker !== ticker) continue;
      batches.push(batch);
      relevant += batch.grades.filter(({ grade }) => ["answers", "part", "related"].includes(grade)).length;
    }
  }

  if (batches.length && batches.every(({ status }) => status === "unscored")) {
    let reason = "the judge's reply could not be read";
    if (batches.some((batch) => batch.reason === "bounds")) {
      reason = "the judge's cost or time bound was reached";
    } else if (batches.every(({ model }) => model === "none")) {
      reason = "no judge was configured";
    }
    return `${gathered} passages gathered, relevance not judged (${escape(reason)})`;
  }
  return `${gathered} passages gathered, ${relevant} judged relevant`;
}

function renderAnswer(record, cited) {
  const workflow = record.workflow !== null && typeof record.workflow === "object" && !Array.isArray(record.workflow)
    ? record.workflow : null;
  const companies = [];
  const groups = Object.create(null);
  for (const { rendered: { company } } of cited) {
    if (company && !Object.hasOwn(groups, company)) {
      companies.push(company);
      groups[company] = [];
    }
  }
  const grouped = workflow !== null || companies.length >= 2;
  const across = [];
  let next = 0;
  const sections = record.sections.map(({ kind, blocks }) => {
    const claims = blocks.map(({ parts, findings }) => {
      const evidence = [];
      let paragraph = "";
      const claimCompanies = [];
      for (const part of parts) {
        if (part.ref === undefined) {
          paragraph += escape(part.text);
          continue;
        }
        const { n, rendered } = cited[next++];
        if (grouped && rendered.company && !claimCompanies.includes(rendered.company)) {
          claimCompanies.push(rendered.company);
        }
        const link = `<sup><a href="#L${n}">[${n}]</a></sup>`;
        if (rendered.kind !== "text") {
          const value = escape(figureValue(rendered));
          const linked = rendered.kind === "fact" && lineageLink(rendered.sec_url, value).trim();
          paragraph += `<span class="${rendered.kind}" title="${escape(figureDescription(rendered))}">${linked || value}</span>`;
        }
        paragraph += link;
        if (kind !== "summary") evidence.push(rendered);
      }
      const quotes = evidence.filter(item => item.kind === "text");
      const sources = quotes.length ? quotes : evidence.filter((item, index) =>
        evidence.findIndex(other => other.sec_url === item.sec_url && other.filed === item.filed) === index);
      const content = sources.map(item => claimEvidence(item, record.scope.forms)).join("");
      const claim = `<div class="claim"><p>${paragraph}</p>${content}${renderClaimNotes(findings)}</div>`;
      if (grouped && kind !== "summary") {
        const group = kind !== "comparison" && claimCompanies.length === 1 ? groups[claimCompanies[0]] : across;
        group.push(claim);
        return "";
      }
      return claim;
    }).join("");
    if (grouped && kind !== "summary") return "";
    const title = Object.hasOwn(sectionHeadings, kind) ? sectionHeadings[kind] : "Answer";
    return `<section><h2>${title}</h2>${claims}</section>`;
  }).join("");
  if (!grouped) return sections;

  const claimless = (workflow?.scope?.tickers ?? []).filter((ticker) => !Object.hasOwn(groups, ticker));
  const unavailable = claimless.length ? unavailableRows(record) : [];
  const companySections = companies.concat(claimless).map((ticker) => {
    const name = record.resolution?.companies?.find((company) => company.ticker === ticker)?.name;
    const title = name ? `${name.replace(/\bCORP\.?$/, "Corporation")} (${ticker})` : ticker;
    const claims = groups[ticker];
    let content = claims ? claims.join("") : "<p>Nothing in the filings searched answered this.</p>";
    if (!claims) {
      const gaps = record.not_found.filter(({ subject, reason, need }) =>
        subject === ticker && reason === "no evidence served" && need != null);
      const rows = unavailable.filter(({ company }) => company === ticker);
      if (gaps.length) {
        content += `<ul>${gaps.map(({ need }) =>
          `<li>${notFoundWordings["no evidence served"]} ${escape(need)}</li>`).join("")}</ul>`;
      }
      if (rows.length) content += unavailableTable(rows);
    }
    const count = passageHeadingSuffix(workflow, record.ledger, ticker);
    return `<section><h2>${escape(title)}</h2>${count ? `<p class="passage-count">${count}</p>` : ""}${content}</section>`;
  });
  if (across.length) companySections.push(`<section><h2>Across companies</h2>${across.join("")}</section>`);
  return sections + companySections.join("");
}

function reportCompanyScope(record) {
  const given = record.scope.tickers;
  if (given.length) return { companies: given.join(", ") };

  const scope = record.workflow?.scope;
  if (!scope) {
    const named = (record.resolution?.companies ?? []).map(({ ticker }) => ticker);
    return { companies: named.length ? `${named.join(", ")}, named in the question` : "every company in the corpus" };
  }

  const { tickers, how } = scope;
  const chosen = tickers.join(", ");
  const sectors = record.resolution?.sectors ?? [];
  const labels = sectors.map(({ label }) => label).join(", ");
  if (how === "resolved") return { companies: `${chosen}, named in the question` };
  if (how === "proposed") return { companies: `${chosen} (proposed by the needs step)` };
  if (how === "sector") {
    const sector = labels || (record.workflow.needs?.proposed?.sectors ?? []).join(", ");
    return { companies: `${chosen} (sector${sector ? ` ${sector}` : ""})` };
  }
  if (how === "candidate_search") {
    if (!sectors.length) return { companies: `${chosen} (chosen by candidate search)` };
    const members = sectors.flatMap(({ tickers }) => tickers)
      .filter((ticker, index, all) => all.indexOf(ticker) === index);
    const unsearched = members.filter((ticker) => !tickers.includes(ticker));
    return {
      companies: `${chosen} (the ${tickers.length} companies with most matches of ${members.length} in ${labels})`,
      notice: unsearched.length
        ? `${unsearched.length} more ${unsearched.length === 1 ? "company in this sector was" : "companies in this sector were"} not searched: ${unsearched.join(", ")}.`
        : "",
    };
  }
  if (how === "sector_largest") {
    const { kept, dropped, of, missing } = scope.largest;
    const largest = kept.map(({ ticker }) => ticker).join(", ");
    const sector = sectors.length ? labels : (record.workflow.needs?.proposed?.sectors ?? []).join(", ");
    const ranking = Array.isArray(missing) && missing.length
      ? `, ranked by latest annual revenue; no revenue found for: ${missing.map(({ ticker }) => ticker).join(", ")}`
      : " by latest annual revenue";
    return {
      companies: `${largest} (the ${kept.length} largest of ${of} companies in ${sector}${ranking})`,
      notice: dropped.length ? `Not included: ${dropped.map(({ ticker }) => ticker).join(", ")}.` : "",
    };
  }
  return { companies: chosen };
}

function renderWorkflowStop(stop) {
  if (stop === null || typeof stop !== "object" || Array.isArray(stop)) return "";
  const ending = stop.answer_sent === false
    ? "No answering request was made."
    : "The answer uses what was gathered before the stop.";
  return `<p class="workflow-stop">The workflow stopped early, at ${escape(stop.step)}: ${escape(stop.detail)} ${ending}</p>`;
}

const workflowVerdicts = {
  enough: "enough evidence",
  gather_more: "more evidence needed",
  cannot_answer: "the question cannot be answered from these filings",
};

const workflowNeedStates = {
  partly: "partly covered",
  not_met: "not covered",
  not_judged: "not judged",
};

function workflowNextWords(next) {
  switch (next?.action) {
    case "search": return `asked to search again for "${next.value}"`;
    case "other_period": return `asked to try the period ${next.value}`;
    case "other_form": return `asked to try the form ${next.value}`;
    case "give_up": return next.value ? `asked to give up (${next.value})` : "asked to give up";
    default: return "no further action asked for";
  }
}

const workflowRestrictionFields = [
  "need", "ticker", "form", "which", "period", "accessions", "filed", "kept", "left_out", "refetched",
];

function renderWorkflowRestriction(row) {
  const { ticker, form, which, period, filed, left_out, refetched } = row;
  let words = `Restricted to filings covering ${period} for ${ticker}`;
  if (which === "latest") {
    const report = form === "10-Q" ? "quarterly" : "annual";
    const filing = filed === null ? "not found in the filings searched" : `filed ${filed}`;
    words = `Restricted to the latest ${report} report of ${ticker} (${filing})`;
  }
  if (left_out === 1) {
    words += "; one passage from another filing was left out";
  } else if (left_out > 1) {
    words += `; ${left_out} passages from other filings were left out`;
  }
  words += refetched ? ". A second search was made." : ".";
  return `<span class="workflow-restricted">${escape(words)}</span>`;
}

function roundLimitAction(next) {
  const companies = next?.tickers?.join(", ");
  switch (next?.action) {
    case "search": return `Next search, not made (round limit reached): "${next.query}" for ${companies}`;
    case "other_period": return `Next step, not made (round limit reached): look in another period (${next.value}) for ${companies}`;
    case "other_form": return `Next step, not made (round limit reached): look in another filing type (${next.value}) for ${companies}`;
    case "give_up": return `No further search would have helped for ${companies}`;
    default: return "";
  }
}

function renderWorkflowRound({ n, actions, enough, restricted }, items, atLimit) {
  const { verdict, status, reason, needs } = enough;
  const words = Object.hasOwn(workflowVerdicts, verdict) ? workflowVerdicts[verdict]
    : `no verdict (the sufficiency step ${status}${reason ? `: ${reason}` : ""})`;
  const tickers = (actions ?? []).flatMap(({ arguments: args }) => args?.tickers ?? [])
    .filter((ticker, index, all) => all.indexOf(ticker) === index);
  const explainLimit = atLimit && Array.isArray(needs) && needs.length > 0;
  const rows = (needs ?? []).filter(({ state }) => explainLimit ? state !== "met" : Object.hasOwn(workflowNeedStates, state))
    .map(({ id, state, next, would_search }) => {
      const item = items.find((need) => need.id === id);
      if (explainLimit) {
        const label = item?.topic ?? item?.metric ?? id;
        const action = roundLimitAction(would_search);
        return `<li>${escape(label)} (${escape(state)})${action ? ` — ${escape(action)}` : ""}</li>`;
      }
      const label = item ? [item.company, item.topic ?? item.metric].filter((part) => part).join(" ") : id;
      return `<li>${escape(`${label}: ${workflowNeedStates[state]}; ${workflowNextWords(next)}.`)}</li>`;
    }).join("");
  const searched = tickers.length ? tickers.join(", ") : "nothing";
  const restrictions = Array.isArray(restricted)
    ? restricted.filter((row) => row != null && workflowRestrictionFields.every((key) => Object.hasOwn(row, key)))
      .map(renderWorkflowRestriction).join(" ")
    : "";
  const limitLine = explainLimit
    ? `<p>${escape(rows ? `Round ${n} limit reached. Another round would have looked for:` : `Round ${n}: all needs covered.`)}</p>` : "";
  return `<li>${escape(`Round ${n}: ${words}. Searched: ${searched}.`)}${restrictions ? ` ${restrictions}` : ""}${limitLine}${rows ? `<ul>${rows}</ul>` : ""}</li>`;
}

const workflowStoppedReasons = {
  nothing_new: "another search found nothing new",
  enough_unscored: "the sufficiency step gave no usable reply",
  cannot_answer: "the sufficiency step judged that the question cannot be answered from these filings",
  no_companies: "no companies were found to search",
};

function renderWorkflowStopped(workflow) {
  const { stop, stopped } = workflow;
  if (stop || !stopped || stopped === "enough") return "";
  let words = `The workflow stopped (${stopped}).`;
  if (stopped === "bounds") {
    const limit = workflow.settings?.bounds?.rounds;
    words = `The workflow stopped because the ${limit == null ? "round limit" : `limit of ${limit} rounds`} was reached.`;
  } else if (Object.hasOwn(workflowStoppedReasons, stopped)) {
    words = `The workflow stopped because ${workflowStoppedReasons[stopped]}.`;
  }
  return `<p class="workflow-stopped">${escape(words)}</p>`;
}

function renderWorkflow(workflow) {
  const rounds = Array.isArray(workflow?.rounds) ? workflow.rounds.filter(({ enough }) => enough != null) : [];
  const note = workflow?.settings?.helpers?.note;
  const helpers = typeof note === "string" && note.length
    ? `<p class="workflow-helpers">${escape(note)}</p>`
    : "";
  const stop = workflow?.stop;
  const beforeRounds = stop ? helpers + renderWorkflowStop(stop) : "";
  const afterRounds = stop ? "" : helpers;
  if (!rounds.length) return beforeRounds + afterRounds;
  const items = workflow.needs?.items ?? [];
  const last = workflow.rounds.at(-1);
  const limit = workflow.settings?.bounds?.rounds;
  const atLimit = workflow.stopped === "bounds" || (limit != null && last.n === limit);
  const rows = rounds.map(round => renderWorkflowRound(round, items,
    atLimit && round === last && Array.isArray(workflow.needs?.items))).join("");
  return `${beforeRounds}<section class="workflow-rounds"><ul>${rows}</ul></section>`
    + afterRounds + renderWorkflowStopped(workflow);
}

function searchRounds(workflow) {
  const rounds = workflow?.rounds;
  const used = Array.isArray(rounds) ? rounds.length : rounds;
  if (!Number.isSafeInteger(used) || used < 0) return null;
  const limit = workflow.settings?.bounds?.rounds;
  const count = used.toLocaleString("en-US");
  const total = Number.isSafeInteger(limit) && limit >= 0 ? `${count} of ${limit.toLocaleString("en-US")}` : count;
  // The workflow records round exhaustion as "bounds" without a separate stop cause.
  const reached = workflow.stop?.cause === "rounds" || (workflow.stop == null && workflow.stopped === "bounds");
  return reached ? total + " (limit reached)" : total;
}

export function renderBody(record) {
  const legacy = renderReport(record);
  if (legacy.startsWith('<p class="error">')) return legacy;

  try {
    const { status, outcome, scope, question, created, model, instructions_version } = record;
    const failed = status === "failed";
    const badge = failed ? "failed" : outcome;
    const [label, tone] = Object.hasOwn(outcomeBadges, badge) ? outcomeBadges[badge] : outcomeBadges.not_found;
    const { companies, notice } = reportCompanyScope(record);
    const rows = [["Companies", companies], ["Filings", scope.forms.join(", ")], ["Asked", askedAt(created)],
      ["Model", model], ["Instructions", instructions_version], ["Search rounds", searchRounds(record.workflow)]]
      .filter(([, value]) => value != null && value !== "");
    const header = `<header><h1>${escape(question)}</h1><span class="badge ${tone}">${label}</span>`
      + (rows.length ? `<table class="details"><tbody>${rows.map(([key, value]) =>
        `<tr><th scope="row">${key}</th><td>${escape(value)}</td></tr>`).join("")}</tbody></table>` : "")
      + (notice ? `<p>${escape(notice)}</p>` : "") + "</header>";
    const workflow = renderWorkflow(record.workflow);
    const lookup = lookupLines(record);
    if (failed) {
      let message;
      switch (record.failure) {
        case "ledger_mismatch":
          message = "This question failed. The page and the tool server are using different ledger files. Restart both with the same --ledger.";
          break;
        case "tools_refused":
          message = "This question failed. The tool server refused this question (wrong token or expired key). Tell the operator.";
          break;
        default:
          message = `This question failed: ${escape(record.failure)}.`;
      }
      return `<article class="report">${header}${workflow}<p>${message}</p>${lookup}</article>`;
    }

    const numberRejections = record.rejected.filter((entry) => entry.reason === "literal_number");
    const numberCount = numberRejections.length;
    const matched = numberRejections.flatMap((entry) => entry.matched ?? [])
      .map((value) => `"${escape(value)}"`);
    const numbers = matched.length ? ` (${matched.join(", ")})` : "";
    const omittedNumbers = numberCount
      ? `<p>Left out: ${numberCount} ${numberCount === 1 ? "statement because it" : "statements because they"} typed a number${numbers} instead of citing it.</p>`
      : "";
    const count = record.rejected.length - numberCount;
    const omitted = count ? `<p>Left out: ${count} statement${count === 1 ? "" : "s"} the evidence did not support.</p>` : "";
    const answer = renderAnswer(record, citations(record));
    const sources = renderSources(record);
    const filings = sources ? `<div class="sources">${sources}</div>` : "";
    return `<article class="report">${header}${workflow}${answer}${renderFigures(record)}${renderUnavailable(record)}`
      + `${renderNotFound(record)}${omittedNumbers}${omitted}`
      + `${filings}<section id="lineage"><h2>Data lineage</h2>${renderLineage(record, true)}</section>`
      + `${lookup}</article>`;
  } catch {
    return '<p class="error">Malformed report record.</p>';
  }
}

const reportTheme = {
  brand: { name: "Your Organisation", reportLabel: "RCA Report" },
  fonts: {
    body: "'Segoe UI',Arial,sans-serif",
    mono: "'Cascadia Code','Consolas','Courier New',monospace",
  },
  colors: {
    primary: "#1F4E79",
    primaryDark: "#163A5C",
    accent: "#0F8B8D",
    navLink: "#CFE3FF",
    navText: "#ffffff",
    pageBg: "#F3F5F8",
    surface: "#ffffff",
    surfaceTint: "#F7F9FC",
    border: "#DDE3EC",
    rowBorder: "#E6EAF0",
    text: "#1A1A1A",
    muted: "#888888",
    detail: "#555555",
    inlineCodeBg: "#EEF2F7",
    highlight: "#fff9c4",
    neutralTint: "#f8f9fa",
    shadow: "rgba(31,78,121,0.10)",
  },
  tones: {
    green: { fg: "#28a745", bg: "#d4edda" },
    amber: { fg: "#e6a817", bg: "#fff3cd" },
    red: { fg: "#dc3545", bg: "#f8d7da" },
  },
};

function themeValue(value, fallback) {
  return typeof value === "string" && !/[{}<>;\\]|\/\/|\/\*|url\(|@import|expression\(|image(?:-set)?\(/i.test(value)
    ? value
    : fallback;
}

function themeGroup(values, defaults) {
  return Object.fromEntries(Object.entries(defaults).map(([key, fallback]) =>
    [key, themeValue(values?.[key], fallback)]));
}

function reportStyles(theme, record) {
  const fonts = themeGroup(theme?.fonts, reportTheme.fonts);
  fonts.heading = themeValue(theme?.fonts?.heading, fonts.body);
  const colors = themeGroup(theme?.colors, reportTheme.colors);
  const groups = [["font", fonts], ["color", colors], ...Object.entries(reportTheme.tones)
    .map(([tone, defaults]) => [tone, themeGroup(theme?.tones?.[tone], defaults)])];
  const variables = groups.flatMap(([group, values]) => Object.entries(values)
    .map(([key, value]) => `  --${group}-${key}: ${value};`)).join("\n");
  const scopeStyles = typeof record?.scope_note === "string"
    ? ".scope-note { border-left: .25rem solid var(--color-accent); padding: .75rem 1rem; background: var(--color-surfaceTint); }\n"
    : "";
  const figureStyles = Array.isArray(record?.key_figures) && record.key_figures.length ? `
#key-figures thead th:nth-last-child(-n+2), #key-figures td:nth-last-child(-n+2) { text-align: right; white-space: nowrap; }
#key-figures small { display: block; }
#key-figures small, #key-figures .missing { color: var(--color-detail); }
` : "";
  return `
:root {
${variables}
  --logo-height: ${themeValue(theme?.brand?.logoHeight, "20px")};
  scroll-padding-top: calc(max(var(--logo-height), 3rem) + 4rem);
}
body { margin: 0; background: var(--color-pageBg); color: var(--color-text); font-family: var(--font-body); }
h1, h2 { font-family: var(--font-heading); color: var(--color-primaryDark); }
main, footer { max-width: 1100px; margin: auto; padding: 1rem; box-sizing: border-box; }
.report-nav {
  position: sticky; top: 0; z-index: 200; padding: 10px 24px;
  background: var(--color-primary); color: var(--color-navText);
}
.report-nav-top {
  display: grid; grid-template-columns: minmax(0, 1fr) fit-content(60%) minmax(0, 1fr); align-items: center;
  grid-auto-rows: auto; gap: 0;
}
.report-nav-title { grid-column: 2; text-align: center; overflow-wrap: anywhere; font-weight: 700; }
.report-nav .logo { grid-column: 1; justify-self: start; align-self: end; display: inline-flex; padding: 0; max-width: 100%; }
.report-nav .logo svg { height: var(--logo-height); width: auto; max-width: 100%; }
.report-nav-links { display: flex; justify-content: center; justify-content: safe center; gap: 30px; overflow-x: auto; margin: 0; }
.report-nav a { color: var(--color-navLink); text-decoration: none; white-space: nowrap; font-size: 12px; padding: 4px 0; }
.report-nav-links a { color: #d88fa6; }
.report-nav a:hover { text-decoration: underline; }
.report > header, .report section {
  background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: .5rem; padding: 1rem; margin-bottom: 1rem;
  box-shadow: 0 2px 8px var(--color-shadow); overflow-x: auto;
}
a { color: var(--color-primary); }
${scopeStyles}${figureStyles}.metric-tiles { display: flex; flex-wrap: wrap; gap: .75rem; margin: 0; }
.metric-tiles > div { padding: .5rem .75rem; border: 1px solid var(--color-border); border-radius: .25rem; }
.metric-tiles dt { color: var(--color-detail); }
.metric-tiles dd { margin: .25rem 0 0; font-weight: 700; font-variant-numeric: tabular-nums; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: .5rem; text-align: left; vertical-align: top; border-bottom: 1px solid var(--color-rowBorder); }
th { background: var(--color-surfaceTint); }
.fact, td { font-variant-numeric: tabular-nums; }
blockquote { border-left: .25rem solid var(--color-accent); margin-left: 0; padding-left: 1rem; }
.details { margin-top: .75rem; width: auto; }
.passage-count, .claim-source { color: var(--color-detail); font-size: .875rem; }
.quote-preview, .lineage-claim { display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden; }
.quote-preview { -webkit-line-clamp: 4; }
.lineage-claim { -webkit-line-clamp: 3; }
#lineage th:first-child, #lineage td:first-child { white-space: nowrap; min-width: 2.5em; }
details { background: var(--color-neutralTint); }
code { font-family: var(--font-mono); background: var(--color-inlineCodeBg); }
footer, .lineage-legend { color: var(--color-detail); }
.sources { overflow-wrap: anywhere; }
#lineage { overflow-x: auto; overflow-wrap: normal; word-break: normal; hyphens: none; }
#lineage th, #lineage td:first-child, #lineage td:nth-child(3),
#lineage td:nth-child(4), #lineage td:nth-child(5) { white-space: nowrap; }
@media screen {
  #lineage { box-sizing: border-box; width: calc(100vw - 2rem); margin-left: calc(50% - 50vw + 1rem); }
  #lineage table { table-layout: fixed; min-width: 60rem; }
  #lineage th { box-sizing: border-box; }
  #lineage th:nth-child(1) { width: 3.5em; }
  #lineage th:nth-child(2) { width: 40%; }
  #lineage th:nth-child(3) { width: 6em; }
  #lineage th:nth-child(4) { width: 11em; }
  #lineage th:nth-child(5) { width: 10em; }
  #lineage td:nth-child(4) a { display: block; }
  #lineage td:nth-child(5) { white-space: normal; }
  #lineage .nw { white-space: nowrap; }
}
tr:target { background: var(--color-highlight); }
.badge { display: inline-block; padding: .25rem .5rem; border-radius: .25rem; }
.badge.green { color: var(--green-fg); background: var(--green-bg); }
.badge.amber { color: var(--amber-fg); background: var(--amber-bg); }
.badge.red { color: var(--red-fg); background: var(--red-bg); }
@page { margin: 14mm }
@media print {
  .report-nav, .csv-download { display: none; }
  body { font-size: 10pt; }
  * { background: transparent !important; box-shadow: none !important; color: black !important; }
  .report section, #lineage { overflow: visible; }
  tr, blockquote, .claim, .metric-tiles > div { break-inside: avoid; }
  #lineage { break-before: page; font-size: 7.5pt; }
  #lineage th, #lineage td { padding: .15rem; }
  #lineage th { white-space: normal; overflow-wrap: normal; }
  .sources a[href^="https://www.sec.gov/"]::after { content: " (" attr(href) ")" }
  details:not([open]) > :not(summary) { display: none; }
}
`;
}

function encodeReportCsv(csv) {
  let encoded = "";
  const byte = (value) => "%" + value.toString(16).toUpperCase().padStart(2, "0");
  for (const character of csv.toWellFormed()) {
    if (/^[A-Za-z0-9_.~-]$/.test(character)) {
      encoded += character;
      continue;
    }
    const point = character.codePointAt(0);
    if (point < 0x80) encoded += byte(point);
    else if (point < 0x800) encoded += byte(0xc0 | (point >> 6)) + byte(0x80 | (point & 0x3f));
    else if (point < 0x10000) {
      encoded += byte(0xe0 | (point >> 12)) + byte(0x80 | ((point >> 6) & 0x3f)) + byte(0x80 | (point & 0x3f));
    } else {
      encoded += byte(0xf0 | (point >> 18)) + byte(0x80 | ((point >> 12) & 0x3f))
        + byte(0x80 | ((point >> 6) & 0x3f)) + byte(0x80 | (point & 0x3f));
    }
  }
  return encoded;
}

export function renderCost(record) {
  const cost = record?.cost;
  if (cost == null || typeof cost !== "object" || Array.isArray(cost)) return "";

  const { answer, helpers, embeddings, total_usd, mismatch } = cost;
  const money = (value) => value == null ? "unknown" : `$${escape(value)}`;
  const row = (label, model, calls, costHtml, detail = "") => `<tr><td>${label}</td><td>${escape(model)}</td>`
    + `<td>${escape(calls)}</td><td>${costHtml}`
    + (detail ? `<br><small style="color: var(--color-detail)">${escape(detail)}</small>` : "") + "</td></tr>";
  const answerModel = [answer?.provider, answer?.model].filter(Boolean).join(" ");
  let rows = row("The answer", answerModel, answer?.calls, money(answer?.cost_usd));
  if (helpers?.calls) {
    const models = [helpers.provider, helpers.models?.join(", ")].filter(Boolean).join(" ");
    rows += row("Helper calls before it", models, helpers.calls, money(helpers.cost_usd));
  }
  if (embeddings) {
    const provider = (embeddings.provider ?? "").replace(/^./u, letter => letter.toUpperCase());
    const model = [provider, embeddings.model].filter(Boolean).join(" ");
    const price = embeddings.cost_usd == null ? "price not set (not in total)" : money(embeddings.cost_usd);
    const tokens = Number.isFinite(embeddings.tokens) ? `${embeddings.tokens} tokens` : "";
    rows += row("Query embeddings", model, embeddings.calls, price, tokens);
  }
  const modelCalls = (answer?.calls ?? 0) + (helpers?.calls ?? 0);
  const calls = embeddings ? `${modelCalls} model + ${embeddings.calls ?? 0} embedding` : modelCalls;
  const exclusion = cost.total_excludes?.includes("embeddings") ? "excludes query embeddings" : "";
  rows += row("Total", "", calls, money(total_usd), exclusion);
  const note = mismatch == null ? "" : `<p>The workflow reported ${money(mismatch.workflow_cost_usd)}. `
    + `The individual steps sum to ${money(mismatch.steps_sum_usd)}.</p>`;
  return "<section><h2>Cost</h2><table><thead><tr><th>Calls</th><th>Provider and model</th>"
    + `<th>Number of calls</th><th>Cost</th></tr></thead><tbody>${rows}</tbody></table>${note}</section>`;
}

export function sectionLinkLabel(headingText) {
  // Undo the single layer of escaping applied by renderBody before counting characters.
  const text = headingText.replace(/&(amp|lt|gt|quot|#39);/g, (_, entity) =>
    ({ amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" })[entity]);
  switch (text) {
    case "Across companies": return "Comparison";
    case "Figures cited": return "Figures";
    case "Key figures": return "Key Figures";
    case "Not available, and why": return "Not Available";
    case "Filings cited": return "Sources";
    case "Data lineage": return "Lineage";
    case "What was looked up": return "Lookup";
  }
  const ticker = /^.+? \(([A-Z0-9.-]+)\)(?: · |$)/u.exec(text);
  const label = text.split(" · ", 1)[0];
  if (ticker) return ticker[1];
  const titled = /^[A-Z0-9.-]+$/u.test(label) ? label
    : label.toLowerCase().replace(/(^|[^\p{L}\p{N}'’])(\p{L})/gu, (_, before, letter) => before + letter.toUpperCase());
  return Array.from(titled).slice(0, 24).join("");
}

function metricCost(value) {
  if (value === undefined) return undefined;
  const amount = Number.isFinite(Number(value)) && formatReportCost(value);
  return amount ? `$${amount}` : "unknown";
}

function renderMetrics(record) {
  const { workflow, seconds, tokens, provider_calls, cost } = record;
  const duration = workflow?.seconds ?? seconds;
  const costs = cost == null
    ? [["Answer cost", tokens?.cost_usd], ["Workflow cost", workflow?.cost_usd]]
    : [["Answer cost", cost.answer?.cost_usd], ["Helper cost", cost.helpers?.cost_usd]];
  const metrics = [
    ["Time taken", duration == null ? undefined : `${Math.round(duration)} s`],
    ...costs.map(([label, value]) => [label, metricCost(value)]),
    ["Embedding cost", cost?.embeddings && (cost.embeddings.cost_usd == null ? "price not set" : metricCost(cost.embeddings.cost_usd))],
    ["Total cost", metricCost(cost?.total_usd)],
    ["Model calls", Array.isArray(provider_calls) ? provider_calls.length : provider_calls],
    ["Search rounds", searchRounds(workflow)],
    ["Tokens in", tokens?.input_tokens],
    ["Tokens out", tokens?.output_tokens],
  ];
  const tiles = metrics.filter(([, value]) => value != null).map(([label, value]) => {
    const grouped = String(value).replace(/^(-?\d+)(?= s$|$)/, digits => digits.replace(/\B(?=(?:\d{3})+$)/g, ","));
    return `<div><dt>${escape(label)}</dt><dd>${escape(grouped)}</dd></div>`;
  }).join("");
  return tiles ? `<section id="metrics"><h2>Metrics</h2><dl class="metric-tiles">${tiles}</dl></section>` : "";
}

const groupedFigure = new Intl.NumberFormat("en-US", { maximumFractionDigits: 20 });
const decimalFigure = new Intl.NumberFormat("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const ratioFigure = new Intl.NumberFormat("en-US", {
  style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1, roundingMode: "halfEven",
});

function figureValue(figure) {
  const { value, unit } = figure;
  if (value == null || value === "" || !unit) return printedFigure(figure);
  if (unit === "USD") {
    const magnitude = Math.abs(Number(value));
    const prefix = Number(value) < 0 ? "-$" : "$";
    if (magnitude >= 1e9) return prefix + decimalFigure.format(magnitude / 1e9) + "B";
    if (magnitude >= 1e6) return prefix + decimalFigure.format(magnitude / 1e6) + "M";
    return prefix + groupedFigure.format(magnitude);
  }
  if (unit === "ratio") return ratioFigure.format(value);
  if (unit === "percent" || unit === "%") return decimalFigure.format(value) + "%";
  return [groupedFigure.format(value), unit].filter(Boolean).join(" ");
}

function keyFigureYear(value) {
  const period = String(value.period_end || value.period || "");
  const year = period.match(/\d{4}(?!\d)/g)?.at(-1);
  return year ? "FY" + year : "";
}

function hasKeyFigure(figure) {
  return figure != null && [figure.value, figure.display].some(part => part != null && part !== "");
}

function keyFigureCell(value, showYear, pretax, mixedBasis) {
  const display = escape(figureValue(value));
  const figure = typeof value.sec_url === "string" && value.sec_url.startsWith("https://www.sec.gov/")
    ? `<a href="${escape(value.sec_url)}">${display}</a>` : display;
  const title = [figureDescription(value), pretax && "pre-tax basis"].filter(Boolean).join(", ");
  const year = showYear && keyFigureYear(value);
  const note = pretax && mixedBasis ? "<small>(pre-tax basis)</small>" : "";
  return `<td title="${escape(title)}">${figure}${note}${year ? `<small>${escape(year)}</small>` : ""}</td>`;
}

function renderKeyFigures(figures) {
  if (!Array.isArray(figures) || !figures.length) return "";
  const labels = { revenue: "Revenue", net_income: "Net income", ebitda: "EBITDA",
    ebitda_margin: "EBITDA margin", operating_margin: "Operating margin" };
  const groups = new Map();
  const years = [new Set(), new Set()];
  for (const figure of figures) {
    if (!figure) continue;
    if (!groups.has(figure.ticker)) groups.set(figure.ticker, []);
    groups.get(figure.ticker).push(figure);
    years.forEach((column, index) => {
      const value = figure.values?.[index];
      if (hasKeyFigure(value)) column.add(keyFigureYear(value));
    });
  }
  const sharedYears = years.every(column => column.size === 1 && !column.has(""));
  const headers = sharedYears ? years.map(column => [...column][0]) : ["Latest", "Prior"];
  let body = "";
  let needsFootnote = false;
  for (const [ticker, entries] of groups) {
    const rows = entries.map(({ metric, values, missing }, index) => {
      const company = index === 0 ? `<th scope="rowgroup" rowspan="${entries.length}">${escape(ticker)}</th>` : "";
      const isEbitda = metric === "ebitda" || metric === "ebitda_margin";
      const present = [values?.[0], values?.[1]].filter(hasKeyFigure);
      const hasPretax = isEbitda && present.some(value => value.basis === "pretax");
      const mixedBasis = hasPretax && present.some(value => value.basis !== "pretax");
      // The record's own label for a fallback-route figure ("EBITDA (from pre-tax income)") is the one source of that text;
      // without it a pre-tax row gets the same words from its basis. Mixed bases keep the plain label and mark the value instead.
      // Only calculated values carry a basis; a fact's `label` is its printed label and must not rename the row.
      const routed = values?.find(value => value?.label && value.basis && value.basis !== "operating");
      let label = Object.hasOwn(labels, metric) ? labels[metric] : metric;
      if (hasPretax) {
        needsFootnote = true;
        if (!mixedBasis) label = routed ? routed.label : label + " (from pre-tax income)";
      } else if (routed) label = routed.label;
      const cells = headers.map((_, i) => {
        const value = values?.[i];
        if (hasKeyFigure(value)) return keyFigureCell(value, !sharedYears, isEbitda && value.basis === "pretax", mixedBasis);
        if (isEbitda || metric === "operating_margin") {
          needsFootnote = true;
          return '<td class="missing">not computable<sup>*</sup></td>';
        }
        return `<td class="missing">${escape(missing ?? "—")}</td>`;
      }).join("");
      return `<tr>${company}<td>${escape(label)}</td>${cells}</tr>`;
    });
    body += `<tbody>${rows.join("")}</tbody>`;
  }
  const footnote = needsFootnote
    ? "<p><small><sup>*</sup> EBITDA is operating income plus depreciation and amortisation; where a company tags no consolidated operating income it is computed from pre-tax income plus interest plus D&amp;A and labelled so.</small></p>"
    : "";
  return '<section id="key-figures"><h2>Key figures</h2><table><thead><tr><th>Company</th>'
    + `<th>Metric</th>${headers.map(label => `<th>${escape(label)}</th>`).join("")}</tr></thead>${body}</table>${footnote}</section>`;
}

export function renderDocument(record, theme, graph) {
  function shortenLineageRow(row, openingTag, content) {
    // Split between adjacent cells so nested markup and cell attributes survive intact.
    const cells = content.split(/(?<=<\/t[dh]>)(?=<t[dh]\b)/);
    if (cells.length !== lineageHeadings.length) return row;
    if (cells[4].startsWith("<td>")) {
      const links = cells[4].match(/<a href="https:\/\/www\.sec\.gov\/[^"<>]*">[^<]*<\/a>/g) ?? [];
      cells[4] = `<td>${links.join(" ")}</td>`;
      // Skip tags and entities. Wrap standalone numbers, leaving label fragments like alert(1) intact.
      cells[5] = cells[5].replace(/<[^>]*>|&(?:#\d+|#[xX][\da-fA-F]+|\w+);|(?<=^|[\s>])(\d+(?:[.,]\d+)*(?:[–—-]\d+(?:[.,]\d+)*)*)(?=$|[\s,<])/g,
        (match, number) => number ? `<span class="nw">${number}</span>` : match);
    }
    return openingTag + [0, 1, 3, 4, 5, 6].map(index => cells[index]).join("") + "</tr>";
  }

  const body = renderBody(record).replace("</header>", header => {
    const note = typeof record.scope_note === "string" ? `<p class="scope-note">${escape(record.scope_note)}</p>` : "";
    return header + note + renderMetrics(record) + renderKeyFigures(record.key_figures);
  }) + renderCost(record);
  let title = "";
  let footer = "";
  let download = "";
  let label = reportTheme.brand.reportLabel;
  let logo = "";
  let styles = reportStyles(undefined, record);
  try {
    const themedStyles = reportStyles(theme, record);
    label = themeValue(theme?.brand?.reportLabel, label);
    const svg = theme?.brand?.logoSvg;
    if (typeof svg === "string" && svg && !/(?:href|src)\s*=|url\s*\(|@import|<script|\son\w+\s*=/i.test(svg)) {
      logo = `<a href="#top" class="logo" aria-label="Top of report">${svg}</a>`;
    }
    styles = themedStyles;
    title = escape(Array.from(String(record?.question ?? "")).slice(0, 80).join(""));
    if (!body.startsWith('<p class="error">')) {
      const id = escape(record.question_id);
      const store = escape(String(record.store_sha256 ?? "").slice(0, 12));
      const csv = encodeReportCsv(lineageCsv(record));
      const graphLink = typeof graph === "string" && graph.length > 0
        ? ` · <a download="lineage-graph-${id}.html" href="data:text/html;charset=utf-8,${encodeReportCsv(graph)}">Download lineage graph (HTML)</a>`
        : "";
      download = `<p class="csv-download"><a download="lineage-${id}.csv" href="data:text/csv;charset=utf-8,${csv}">Download lineage (CSV)</a>${graphLink}</p>`;
      footer = `<footer>Generated from record ${id}. Store ${store}. `
        + "Every figure and quotation on this page is printed by code from the filing data.</footer>";
    }
  } catch {
    // The report body can still be shown when document metadata is malformed.
  }
  const links = [];
  const linkedBody = body.replace(/^<([\w-]+)/, '<$1 id="top"')
    .replace(/<section id="lineage">[\s\S]*?<\/section>/, section =>
      section.replace(/(<tr\b[^<>]*>)([\s\S]*?)<\/tr>/g, shortenLineageRow))
    .replace(/<h2>([\s\S]*?)<\/h2>/g, (_, heading) => {
      const id = `s-${links.length + 1}`;
      links.push(`<a href="#${id}">${escape(sectionLinkLabel(heading))}</a>`);
      return `<h2 id="${id}">${heading}</h2>`;
    });
  return (`<!doctype html><html lang="en"><head><meta charset="utf-8">`
    + '<meta name="viewport" content="width=device-width, initial-scale=1">'
    + `<title>Filing report: ${title}</title><style>${styles}</style></head><body>`
    + `<nav class="report-nav"><div class="report-nav-top">${logo}<span class="report-nav-title">${escape(label)}</span></div>`
    + `<div class="report-nav-links">${links.join("")}</div></nav>`
    + `<main>${linkedBody}${download}</main>${footer}</body></html>`).toWellFormed();
}
