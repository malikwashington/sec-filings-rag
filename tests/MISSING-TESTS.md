# Missing and failing tests: ask/report split (2026-12-02)

Written under demo time pressure: the owner stopped test writing at 12:00 on 2026-12-02. This file lists what the plan
(`docs/superpowers/plans/2026-12-02-ask-report-split.md`) called for and was not done, and the existing tests that now
fail because of the split. Nothing here is a hidden failure: each item is a decision still to be made.

## Called for by the plan, not written

| Task | File it would have been | What it would assert |
|---|---|---|
| R3 markup (plan Task 4, superseded) | `tests/web/report_page_html.test.mjs` | `web/report.html` has `<title>`, `#report-status` once, and the only script is `./report-page.js` as a module. |
| Task 10 (whole check) | none | Python suite (`scripts/run_tests.py`), lint and `one_file_per_commit.sh` on the final branch; a live check of `/`, `/report.html?id=<record>` and `?id=nope`. Run by the operator, results in the hand-off report. |
| Cost section (spec 12:12) | `tests/web/report/render_cost.test.mjs` | `renderCost(record)`: answer, helper and Total rows; `null` cost prints `unknown`; Total is `total_usd` or `unknown`, never computed; `mismatch` note shows both figures; no helpers means two rows; no `record.cost` means no Cost section and `renderDocument` unchanged; values escaped; the Cost section gets a nav link. Only a throwaway `node -e` check was run. |
| Task 9 (ask page script) | `tests/web/page_s3.test.mjs`, `page_s7.test.mjs` | Revised, but not rerun against the final `web/app.js` beyond the whole-suite run below. |
| Lineage headers (spec 11:57) | `tests/web/report/render_nav.test.mjs` | The style has `#lineage th` with `white-space: nowrap`, screen `#lineage` has `overflow-x: auto`, the print rule lets headers wrap between words only. Asked for in R1 revision; not added to the file. |

## Existing tests failing after the split (19, `node --test tests/web/`)

Each pins the old one-page layout or the old report bar (`<header class="report-bar">`, no ids on `<h2>`, no `id="top"`,
`renderBody` found verbatim inside the document). They need revising to the new bar, or deleting where obsolete.

`tests/web/page_s8.test.mjs` (the companies chips lived on the ask page and are gone; spec Non-goals and Design):
- empty workflow scope, null resolution, and older records hide previously visible chips
- Remove narrows only the next explicit Ask and hides resolved companies while asking
- removing a named resolution chip sends the remaining scope on the next Ask
- removing a sector resolution chip sends the remaining scope on the next Ask
- resolution supplies named companies and sector members on successive saved records
- saved workflow companies are visible with asking switched off
- viewing covered companies leaves the next Ask unscoped until the reader narrows it
- workflow tickers take precedence and chip labels and buttons use literal text
- (suite) PG11 app.js

`tests/web/report/render_s3.test.mjs` (renderDocument's bar and ids changed, specs 11:45 and 11:49):
- a complete page: doctype, charset, title, one style, the top bar, the body and the footer
- a failed record and a malformed record still give a complete page
- a record renderReport answers with its error block gets that block here too
- a single self-contained file: no script, link, image or frame, and no address but sec.gov
- every string from the record is escaped in the report, the tables and the whole page
- no theme value can name another host (the theme's `brand.logoSvg` is now printed verbatim as trusted theme data; this test feeds it a hostile address)
- print styling is under @media print, as C7 lists it
- the theme's brand, fonts, colours and tones are used
- with no theme, or a theme that is not an object, the values of theme.json are used

`tests/web/report/render_s4.test.mjs`:
- every string of a computed figure is escaped in the page and written as it is in the CSV

`tests/web/report/render_s7.test.mjs`:
- DELIBERATE PIN: an error paragraph preserves the pre-S7 document even with a graph (the bar changed)

Suites that report failed only because they contain the failures above: renderBody (RN12), renderDocument (RN12),
every function: escaping, purity and the bare realm (C3).
