# Ask page / report page split: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/` becomes only the question form; answers open on a new page `/report.html?id=<question_id>`.

**Architecture:** Front end only, in `web/`. Pure helpers go in `web/page.mjs` (unit-tested in Node). The ask page script `web/app.js` loses everything that shows a record and navigates to the report page when an answer is ready. A new page `web/report.html` with script `web/report-page.js` fetches one record and shows it with the companies it covered and the print/download buttons moved from `app.js`. No server change: `serve-page` serves any file under `web/` and `/api/record/{id}`.

**Tech Stack:** plain ES modules in the browser, `node --test` for `tests/web/`, Python `unittest` suite via `scripts/run_tests.py`.

**Spec:** `docs/superpowers/specs/2026-12-02-ask-report-split-design.md`

**Roles (D37):** Kimi writes every test file; Codex writes every product file; Claude reviews against the spec. One task = one file = one commit (CI `one-file-per-commit`).

## Global Constraints

- No change under `filingqa/`, `scripts/`, `audit/`, `web/report/`.
- The renderer is used as is: `renderBody`, `renderDocument`, `lineageCsv` from `web/report/render.mjs`.
- Existing status words in `statusWords` stay byte-identical except `view_only` (Task 1).
- Button words stay: `Print`, `Download report (HTML)`, `Download lineage (CSV)`, `Download lineage graph (HTML)`.
- Download file names stay: `filing-report-<question_id>.html`, `lineage-<question_id>.csv`, `lineage-graph-<question_id>.html`.
- Live check server: `http://127.0.0.1:8780/` serves this worktree's `web/`; reload to see a change.

## Review Focus

1. A record id with characters that need escaping (`q-a b`, `../x`): the report page must `encodeURIComponent` it in the fetch, never build a path from it raw. Test in Task 6.
2. The poll comes back done with a `question_id` but `status: "failed"`: the browser still goes to the report page, which shows the failure words. Tests in Tasks 6 and 9.
3. The poll comes back done with no `question_id` (a failure before any record): stay on the form and show the failure words; no navigation. Test in Task 9.
4. Covered companies whose name is unknown (no `resolution.companies` entry): show the ticker alone, never `undefined`. Test in Task 2.
5. Record text reaching the page (`question`, company names): set with `textContent`, never `innerHTML`, except the renderer's own `renderBody` output. Test in Task 6.

---

### Task 1: helpers in `web/page.mjs`

**Files:**
- Modify: `web/page.mjs`
- Test: `tests/web/page_split.test.mjs` (new; Kimi; written first, committed separately as Task 2)

**Interfaces — Produces:**
- `reportAddress(id: string) -> string` returns `'report.html?id=' + encodeURIComponent(id)` (relative, so it works under any mount).
- `reportIdFrom(search: string) -> string | null` returns the `id` query value, or `null` when missing or empty.
- `coveredCompanies(record: object | null, companies: {ticker, name}[]) -> {ticker: string, label: string}[]` — tickers from `record.workflow.scope.tickers` if present, else `resolution.companies[].ticker` then `resolution.sectors[].tickers`, de-duplicated, in that order; `label` is `"<name> (<ticker>)"` when a name is known (from `resolution.companies` first, then `companies`), else `"<ticker>"`. Same rule as today's `showResolvedCompanies` in `web/app.js:176-182`.
- `statusWords('view_only')` returns `'Asking is switched off on this server.'` (the sentence about saved reports goes: there are none on this page now).

- [ ] Step 1: Codex implements the four items. Step 2: `node --test tests/web/page_split.test.mjs` passes. Step 3: commit `web/page.mjs` alone.

### Task 2: tests for Task 1 — `tests/web/page_split.test.mjs` (Kimi, before Task 1)

Assertions:
- `reportAddress('q-abc')` → `'report.html?id=q-abc'`; `reportAddress('q a/b')` → `'report.html?id=q%20a%2Fb'`.
- `reportIdFrom('?id=q-abc')` → `'q-abc'`; `reportIdFrom('')`, `reportIdFrom('?id=')`, `reportIdFrom('?x=1')` → `null`; `reportIdFrom('?id=q%20a')` → `'q a'`.
- `coveredCompanies` with `workflow.scope.tickers: ['NVDA','AMD']` and `companies` naming NVDA only → `[{ticker:'NVDA',label:'NVIDIA Corp (NVDA)'},{ticker:'AMD',label:'AMD'}]`.
- `coveredCompanies` with no workflow, `resolution.companies: [{ticker:'GOOGL',name:'Alphabet Inc.'}]`, `resolution.sectors: [{tickers:['GOOGL','META']}]` → GOOGL then META, GOOGL once, label from the resolution name.
- `coveredCompanies(null, [])` → `[]`.
- `statusWords('view_only')` → `'Asking is switched off on this server.'`.

- [ ] Run: `node --test tests/web/page_split.test.mjs` → FAIL (helpers missing). Commit the test file alone.

### Task 3: report page markup — `web/report.html` (new)

Children of `<body>`, in order:
- `<p><a id="ask-another" href="./">Ask another question</a></p>`
- `<p id="report-status" role="status"></p>`
- `<section id="covered" hidden><h2>Companies in this answer</h2><ul id="covered-list"></ul></section>`
- `<div id="report-actions">` with four `type="button"` buttons, all `hidden`: `#print`, `#download-html`, `#download-csv`, `#download-graph`, words as in Global Constraints.
- `<main id="report"></main>`
- `<script type="module" src="./report-page.js"></script>`

`<title>Filing QA report</title>`. Same base CSS as `web/index.html` for `body` and `@media print` (only `#report` prints). Ids unique.

- [ ] Codex writes the file; Task 4's markup tests pass; commit alone.

### Task 4: tests for report markup — `tests/web/report_page_html.test.mjs` (Kimi)

Parse `web/report.html` as text the way `tests/web/page_s8.test.mjs` does. Assert: each id above exists exactly once; the four buttons are `type="button"` and `hidden` with the exact words; `#covered` is `hidden`; the only script is `./report-page.js` as a module; `#ask-another` has `href="./"`; the print media rule hides everything but `#report`.

- [ ] Run → FAIL (file missing). Commit alone.

### Task 5: report page script — `web/report-page.js` (new)

**Interfaces — Consumes:** `reportIdFrom`, `coveredCompanies`, `statusWords` (Task 1); `renderBody`, `renderDocument`, `lineageCsv` (`web/report/render.mjs`).

Behaviour:
- Load theme as `web/app.js:48-69` does today (eliza theme, fallback `theme.json`), prepend its CSS.
- `id = reportIdFrom(location.search)`. If `null`: `#report-status` = `'No such report.'`, stop.
- Fetch `/api/record/${encodeURIComponent(id)}` and `/api/companies` (the latter only for names; its failure is ignored). Record fetch fails → `'No such report.'`, buttons stay hidden.
- On success: `#report.innerHTML = renderBody(record)`; `#report-status` = `statusWords(record.status === 'ok' ? 'done_ok' : 'done_failed', record)`; `#covered-list` gets one `<li>` per `coveredCompanies` entry with `textContent = label`; `#covered.hidden = list empty`; buttons shown only when `record.status === 'ok'`.
- `document.title = 'Filing QA report: ' + record.question` (via the property, which is text).
- Buttons: move `download`, `fetchLineageGraph`, and the four click handlers from `web/app.js:307-369` unchanged in behaviour; graph failure message goes to `#report-status`.

- [ ] Codex writes the file; Task 6 tests pass; commit alone.

### Task 6: tests for report script — `tests/web/report_page.test.mjs` (Kimi)

Run `web/report-page.js` against a fake DOM and in-memory fetch, using the harness pattern in `tests/web/page_s7.test.mjs:140-230` (records `recordA` ok, `failed` status failed). Assert:
- `?id=q-alpha` → `#report` innerHTML equals `renderBody(recordA)`; four buttons visible; `#covered` lists the covered companies as text.
- `?id=q-failed` → failure words from `statusWords('done_failed', failed)` in `#report-status`; buttons hidden.
- no `id`, or `/api/record/...` returns 404 → `#report-status` is `'No such report.'`, `#report` empty, buttons hidden.
- `?id=q%20a%2Fb` → the fetch URL is `/api/record/q%20a%2Fb`.
- a company name `<b>x</b>` appears as literal text in `#covered-list` (no element created).
- download HTML / CSV / graph produce the file names in Global Constraints (port the s7 download assertions).

- [ ] Run → FAIL. Commit alone.

### Task 7: ask page markup — `web/index.html`

Remove `#resolved` section, the `<div>` with the four buttons, `<main id="report">`, the `#records` section, `#report` rules in `<style>`, and the `@media print` block. Nothing else changes.

- [ ] Codex edits; Task 9 revisions pass; commit alone.

### Task 8: ask page script — `web/app.js`

**Consumes:** `reportAddress` (Task 1).
- Remove: `renderBody`/`renderDocument`/`lineageCsv` import, theme loading, `showResolvedCompanies`, `displayRecord`, `recordAddress`, `showRecord`, `recordOption`, `selectedId`, `loadRecords`, the download code and handlers, the `records` and `popstate` listeners, and the final `await loadRecords()`.
- In `submit`: after the poll loop, if `poll.question_id` → `location.assign(reportAddress(poll.question_id))` and return; otherwise `transition({...poll, type:'poll'}, poll)` as today.
- No other behaviour change (form, validation, examples, companies picker, status words while asking).

- [ ] Codex edits; Task 9 revisions pass; commit alone.

### Task 9: revise pinned page tests (Kimi, one commit per file, before Tasks 7–8)

Each revision is a recorded design change citing the spec.
- `tests/web/page_s3.test.mjs`: drop `print`, `download-*`, `report`, `records` from the id lists (lines ~553, ~599, ~617-624, ~674-675, ~860); drop `/api/record/`, `/api/records` and the theme from the requested-paths test (~735-754) and allow `report.html?id=`; replace the `/?id=` + `history` test (~845) with: the script calls `location.assign` with `reportAddress(...)`; update the `view_only` words (~383).
- `tests/web/page_s7.test.mjs`: the download and record-switching tests move to Task 6's file; what stays asserts `index.html` has no `download-graph`, `report`, `records` ids, and that a done poll with `question_id: 'q-alpha'` calls `location.assign('report.html?id=q-alpha')`, and one with no `question_id` does not navigate.
- `tests/web/page_s8.test.mjs`: drop the removed ids (~173-177) and the `#resolved` placement test (~212-215).

- [ ] Run `node --test tests/web/` → the revised files FAIL against current `web/`. Commit each alone.

### Task 10: whole check

- [ ] `node --test tests/web/` all pass; `.venv/bin/python scripts/run_tests.py` no new failures (Python tests read `web/index.html` bytes from disk and must still pass); lint and one-file-per-commit clean.
- [ ] Live: on `http://127.0.0.1:8780/`, ask the Google antitrust example; browser lands on `report.html?id=q-…` with the report, the companies and working buttons; open `report.html?id=nope` → "No such report."

Order: 2, 4, 6, 9 (tests, Kimi) → 1, 3, 5, 7, 8 (code, Codex) → 10.

---

## Revision 2026-12-02 11:45 — the report page shows the full HTML report

Spec section "Revision 2026-12-02 11:45". This **replaces Tasks 3–6** and drops
`coveredCompanies` from Task 1/2 (the report header already names the companies).
Global Constraints change: `web/report/render.mjs` may change in `renderDocument` and
`reportStyles` only; `renderBody` and everything it calls stay byte-identical (back-end
branch `build/s1b` edits them).

### Task R1: tests for the report bar — `tests/web/report/render_nav.test.mjs` (Kimi)

Using `renderDocument(record, eliza, undefined)` with an ok record from
`tests/web/page_s7.test.mjs` fixtures and the theme `web/report/themes/eliza.json`:
- The document has exactly one `<nav class="report-nav">`, first element in `<body>`.
- It contains the theme's `brand.logoSvg` verbatim, then the text `Eliza — Filing Brief`
  (`brand.name`, U+2014 with spaces, `brand.reportLabel`).
- For every `<h2>` in `renderBody(record)`, in order, the nav has `<a href="#s-<n>">`
  with the h2's text (n = 1, 2, …), and the document has an element with `id="s-<n>"`
  on that h2. `renderBody(record)` itself is unchanged (byte-compare with origin/main's
  output is enough: no id attributes added there).
- The nav CSS (`position:sticky; top:0`) is in the document's `<style>`.
- Default theme (no `logoSvg`): no `<svg>` in the nav, text `Your Organisation — RCA Report`.
- A failed record (body starts `<p class="error">`) still gets the bar with no section links.
- `<h2>` text with `&amp;` stays escaped in the link text.

### Task R2: `web/report/render.mjs` — `renderDocument` + styles (Codex)

Replace `<header class="report-bar">` with `<nav class="report-nav">`: logo (the theme's
`brand.logoSvg` as given, it is trusted theme data), `brand.name — brand.reportLabel`,
then section links built from the body's `<h2>` elements by post-processing the
`renderBody` string inside `renderDocument` (add `id="s-<n>"` to each `<h2>`). Styles:
port the sample's `nav`, `nav .logo`, `nav .logo svg`, `nav a` rules
(`web/report/rca-report-generator.js:111-114`) into `reportStyles`, using theme colours.

### Task R3: `web/report.html` (new, Codex)

A minimal shell: `<title>Filing QA report</title>`, `<p id="report-status" role="status">`
with "Loading the report…", and `<script type="module" src="./report-page.js">`.

### Task R4: tests for the report page — `tests/web/report_page.test.mjs` (Kimi)

Run `web/report-page.js` with a fake `document` (record `document.open/write/close` calls
or `documentElement.innerHTML`, whichever the harness can observe — pin one: the script
**replaces the whole document with** `renderDocument(record, theme, graph)` via
`document.open(); document.write(html); document.close()`), in-memory `fetch`. Assert:
- `?id=q-alpha`: fetches `/api/record/q-alpha`, `/report/themes/eliza.json`, and POSTs
  `lineageCsv(record)` to `/api/lineage-graph`; writes exactly
  `renderDocument(recordA, eliza, graph)` plus the download link below.
- After writing, the nav holds `<a id="download-report" download="filing-report-q-alpha.html">Download report (HTML)</a>`
  whose blob content is the written document **without** that link.
- Graph request fails → document written with `graph` undefined (no graph link), still
  has the download link.
- Theme `eliza.json` 404 → falls back to `/report/theme.json`.
- No `id`, or record 404 → `#report-status` reads `No such report.`, nothing written,
  plus a link `Ask another question` to `./`.
- `?id=q%20a%2Fb` → fetch URL `/api/record/q%20a%2Fb`.
- Failed record → document written (renderDocument handles it), download link present.

### Task R5: `web/report-page.js` (new, Codex)

Implements R4. The download link is added to the live page only (so the saved file has no
link to itself): build the HTML once, save it as a Blob URL, insert the anchor into
`nav.report-nav` after writing.

Order: R1, R4 (Kimi) → R2, R3, R5 (Codex), then Tasks 7–8–9 and 10 as before.
Task 10's live check now expects: submit → browser on `report.html?id=…` showing the full
styled report with the Eliza bar, section links that jump, CSV/graph links, and
"Download report (HTML)" saving the same document.
