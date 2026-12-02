# Split the ask page and the report page

Approved by Malik, 2026-12-02 10:43. Branch `ui/ask-page`, worktree `eliza-build/wt/frontend`.

## Why

The page at `/` does three jobs: asking, reading the answer, browsing old answers. Malik
wants it to do one: "this first page is just for entering questions. the report is for
returning answers." He is preparing a demo on the live workflow page.

## Goals

- `/` holds only the question form.
- The answer is shown on its own page with its own address.

## Non-goals

- How either page looks. That is the next piece of work, after the split works.
- Any server or Python change.
- A list of earlier reports.

## Approaches considered

1. **Separate report page (chosen).** Ask navigates to `/report.html?id=<question_id>`
   when the answer is ready. Each answer has a link that can be reopened or shared.
2. **Swap in place.** The report replaces the form on the same page, with "Ask another".
   Rejected: no address per answer, and it is still one page doing two jobs.

## Design

### Ask page: `web/index.html`, `web/app.js`

- Keeps: the question box and count, examples, the company, filing and period fields,
  the Ask button, the model line, the status line.
- Removes: `#resolved` ("Companies in this answer"), the four buttons (`#print`,
  `#download-html`, `#download-csv`, `#download-graph`), `#report`, and the `#records`
  "Earlier reports" section, with the code in `app.js` that served them.
- On submit: post to `/api/ask`, poll `/api/ask/<submission_id>` as today, showing the
  status words while pending. When the poll is done and carries a `question_id`, go to
  `report.html?id=<question_id>` (`location.assign`). If it is done without a
  `question_id`, or fails, stay on the form and show the status as today.
- `/?id=...` no longer shows a record. (Malik's call to drop earlier reports; links to
  answers are now `report.html?id=...`.)

### Revision 2026-12-02 11:45 (Malik, after using the live page)

"what should happen is that the html report should load after submit. I am missing the
styling that it came with and the hyperlinks from the top of the report. option to dl the
html report should be included as well."

- The report page shows the **full HTML report document** (`renderDocument(record, theme,
  graph)`), the same file "Download report (HTML)" saves, with its own styling. Not
  `renderBody` inside the ask page's chrome.
- The report gets back the **sticky branded bar with section links** the Eliza design
  had (`web/report/samples/restaurant-peers.eliza.html`: `<nav>` with the theme's
  `brand.logoSvg`, "Eliza — Filing Brief", then one `<a href="#...">` per section). Today
  `renderDocument` prints only `<header class="report-bar">` and ignores `logoSvg`.
- A **Download report (HTML)** link sits in that bar on the live page.
- This lifts the earlier "no change under `web/report/`" limit for `renderDocument` and
  its styles only. `renderBody` is not edited (the back-end branch `build/s1b` edits it).

### Report page: new `web/report.html`, new `web/report-page.js`

(Superseded where it conflicts with the revision above: the page's content is the full
report document, and the covered companies are already in the report header.)

- Reads `id` from the query string and fetches `/api/record/<id>`.
- Shows: the report (`renderBody` from `web/report/render.mjs`), the companies the answer
  covered (the content of today's `#resolved` chips, read-only: no "remove" or "narrow"
  controls, since there is no form here), and the print / download HTML / download CSV /
  download lineage graph buttons, moved over from `app.js` unchanged in behaviour.
- Loads the theme the same way `app.js` does today (`/report/themes/eliza.json`, falling
  back to `/report/theme.json`).
- A link "Ask another question" back to `/`.
- No `id`, or a record that cannot be fetched: a plain message "No such report." with the
  same link. Buttons hidden.
- Print CSS: only the report prints, as today.

### Shared code

Pure helpers the two pages both need (for example the status words, which stay in
`page.mjs`) stay in `page.mjs`. New pure helpers for the report page (reading the id from
a query string, the companies-covered list from a record) go in `page.mjs` so they can be
unit-tested in Node like the existing ones.

### Server

None. `serve-page` serves any file under `web/` and records by id
(`filingqa/server_http.py` `serve_file`, `/api/record/{id}`).

### Tests

- `tests/web/page_s3.test.mjs`, `page_s7.test.mjs`, `page_s8.test.mjs` pin the one-page
  layout. Revise them to the split (recorded as design changes; tests may change with the
  design during the build).
- New tests for the report page and the new helpers, in `tests/web/`.
- Python tests that read `web/index.html` bytes (`tests/filingqa/cli/test_cli.py`,
  `test_cli_s3.py`) compare against the file on disk and should still pass; confirm.

## Left to the builder

Element ids on the report page, the exact markup, and how the download code is shared
(moved to the new script, or a small shared module).

### Revision 2026-12-02 11:49 (Malik)

"the logo should match the company logo and it should link to the top of the report. the
title of each report should be centered and it should read: Internal Filing Brief (DEMO)"

- The bar's logo is the Eliza logo (`brand.logoSvg` from `web/report/themes/eliza.json`),
  wrapped in a link to the top of the report (`<a href="#top">`, with `id="top"` on the
  report's first element, so it also works in the saved file).
- The bar's title is centred in the bar and reads exactly `Internal Filing Brief (DEMO)`:
  `brand.reportLabel` in `themes/eliza.json` becomes that string, and the bar shows the
  label alone (no `Eliza — ` before it; the logo carries the name). Section links sit on
  a row under the logo/title row so the title stays centred at any width.
- `tests/web/report/render_s3.test.mjs:1515` pins `['Eliza', 'Filing Brief']` in order;
  revise it to the new label (recorded design change).
- Open question for Malik, not blocking: "company logo" read as Eliza's logo. If he meant
  the logo of the company the filing is about (e.g. Alphabet), that is a different feature.

### Revision 2026-12-02 11:57 (Malik): data lineage table headers

"the table for data lineage is horrible looking, the headers are not easily legible. each
title should cover a single line, or at least a single line per word"

Cause: `reportStyles` sets `#lineage { overflow-wrap: anywhere; }`, so in the 11-column
table (`#, Claim, Evidence, Company, Filing, Position, Value or quotation, Tool call,
Payload digest, Store, Inputs`) at `width: 100%` the header words break mid-word.

Fix, in `reportStyles` only (the table markup comes from `renderLineage`, which is under
`renderBody` and must not change):
- `#lineage th { white-space: nowrap; overflow-wrap: normal; word-break: normal; hyphens: none; }`
  so every header is one line.
- On screen, `#lineage` scrolls sideways (`overflow-x: auto`) instead of squeezing the
  table; cells keep `overflow-wrap: anywhere` for long digests.
- Print keeps today's small print rules, with headers allowed to wrap between words
  (`white-space: normal; overflow-wrap: normal`) — never inside a word.

### Revision 2026-12-02 12:12 (back-end session, on Malik's instruction): Cost section

Every report gets a "Cost" section (`<h2>Cost</h2>`, so it gets a bar link):

| Calls | Provider and model | Number of calls | Cost |
|---|---|---|---|
| The answer | OpenAI gpt-6.2-sol | 1 | $0.042 |
| Helper calls before it | Anthropic claude-opus-5-5 | 7 | $0.381 |
| Total | | 8 | $0.423 |

- Data: `record.cost` = `{answer: {provider, model, calls, cost_usd}, helpers: {provider,
  models[], calls, cost_usd, by_step: {needs, judge, enough: {calls, cost_usd}}},
  total_usd, mismatch: null | {workflow_cost_usd, steps_sum_usd}}`. Costs are decimal
  strings, `null` when unknown. Shape not final; the back end will confirm when merged.
- A null cost prints `unknown`. Never compute a total the record does not give: the Total
  row's cost is `total_usd` or `unknown`.
- `mismatch` not null: a note under the table giving both figures.
- No helpers (`helpers` null or `calls` 0): only the answer and Total rows.
- No `record.cost` at all (older records): no Cost section.
- Built as `renderCost(record)` in `web/report/render.mjs`, inserted by `renderDocument`
  after the body, so `renderBody` stays untouched. All values escaped.
- Order: after the report page (R5) is live; demo path first.

### Revision 2026-12-02 12:55 (Malik): reusable section links, metrics

"the section links need to be generalized, so that they are reuseable. I also do not see
the metrics in the report" — he chose "fixed set + tickers" and "both" (run metrics and
financial figures).

**Section links.** One exported function `sectionLinkLabel(headingText) -> string` in
`render.mjs` maps each `<h2>` to a short fixed label; the bar uses it for every report:

| h2 | label |
|---|---|
| Summary | Summary |
| `<Company name> (<TICKER>) · …` (per-company section) | `<TICKER>` |
| Across companies | Comparison |
| Figures cited | Figures |
| Not available, and why | Not available |
| Not found | Not found |
| Filings cited | Sources |
| Data lineage | Lineage |
| What was looked up | Lookup |
| Cost | Cost |
| Metrics | Metrics |
| anything else | the heading text up to the first ` · `, max 24 characters |

**Run metrics.** A "Metrics" section (`<section id="metrics"><h2>Metrics</h2>`), inserted by
`renderDocument` right after the report's first `</header>`, as a row of figure tiles from
fields records already carry: time taken (`workflow.seconds`, else `seconds`, as "41 s"),
answer cost (`tokens.cost_usd`), workflow cost (`workflow.cost_usd`), model calls
(`provider_calls` count or number), tokens in / out (`tokens.input_tokens`,
`tokens.output_tokens`). Missing value: tile omitted; unknown cost: "unknown". Costs as
`$0.0083` (4 decimals under $1). When `record.cost` exists (back end's next PR), the Cost
table section also renders (Revision 12:12) and the tiles take answer/helper/total from it.

**Financial figures.** Already rendered as "Figures cited" when the answer uses numbers
(e.g. the NVIDIA revenue question); risk-factor questions have none. It gets the
"Figures" bar link. No new work beyond that for the demo.

All in `renderDocument` (post-processing the body string) and `reportStyles`; `renderBody`
unchanged.

### Revision 2026-12-02 13:00 (Malik): shorter lineage table, no broken words

"the data lineage table on the report just needs #, claim, company, filing (this should
only be a link), posistion, value/quotation. be careful about wrapping, it should only
happen at breaks, not breaking up words or numbers"

- The report's lineage table shows six columns: `#`, `Claim`, `Company`, `Filing`,
  `Position`, `Value or quotation`. Dropped from the page: Evidence, Tool call, Payload
  digest, Store, Inputs. The CSV download (`lineageCsv`) keeps every column, so nothing
  is lost from the record trail.
- The Filing cell is only the existing SEC link (`<a href="https://www.sec.gov/...">…</a>`);
  the form, date and accession text around it go.
- Done in `renderDocument` by rewriting the `<section id="lineage">` table string
  (`renderLineage` / `renderBody` untouched): keep cells at indexes 0, 1, 3, 4, 5, 6.
- Wrapping: in `#lineage`, no `overflow-wrap: anywhere`; text wraps only at spaces
  (`overflow-wrap: normal; word-break: normal; hyphens: none`). `#`, Company, Filing and
  Position cells `white-space: nowrap` (numbers and ranges like `4266–5466` never split).
  Headers stay one line. The table may scroll sideways on narrow screens.

### Revision 2026-12-02 13:12 (back end, for Malik): Key figures, scope note, not searched

Source of the shapes: `/Users/malik/Documents/Projects/project-docs/sec-filings-rag/docs/plan-s8c.md`
§13 RD18 (~line 440), §14 RD19 (484), RD20 (502), RD21 (535). Lands in the back-end PR
(target merge ~14:20). Every field may be absent on older records: render nothing then.

- **Key figures** (`record.key_figures`: null, or `[{ticker, metric, values: [rendered,
  rendered] (0–2, newest first), missing: null | "not reported" | "not served"}]`, metric
  in revenue | net_income | ebitda | ebitda_margin | operating_margin). Section
  `<section id="key-figures"><h2>Key figures</h2>` inserted by `renderDocument` right after
  the Metrics section. One table: rows = company × metric (company cell = ticker, grouped),
  columns = `Company`, `Metric` (Revenue, Net income, EBITDA, EBITDA margin, Operating
  margin), `Latest`, `Prior`. A value cell prints the rendered object's `display` (never
  reformatted), with its `period` in small text and, when `sec_url` is set, the display as
  a link to it. Missing value: the `missing` reason in muted text ("not reported", "not
  served"), else "—". Numbers right-aligned, nowrap. Bar label "Key figures".
- **Scope note** (`record.scope_note`): when a string, a notice paragraph at the top of the
  report body (right after the report header, before Metrics), printed as given (escaped).
- **Not searched** (`record.not_found[].reason == "not searched"`, with `why`): already
  printed by the existing Not found section if it uses the record's wording; check, and
  only if it isn't shown, add it in `renderDocument`.
- **Cost**: as Revision 12:12, shape confirmed. With no helpers the back end sends
  `helpers: {models: [], calls: 0, cost_usd: "0", by_step: {}}` → only answer and Total rows.
- All in `renderDocument` / `reportStyles` / new helpers in `render.mjs`; `renderBody`
  unchanged. Sample: build a hand-made record from an existing record's cited figures
  (the NVIDIA record q-6fd509447b1b in stores/frontend-live/records, figures section) to
  check before the PR merges.
