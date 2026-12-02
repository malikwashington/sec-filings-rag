# web

These files are the page that `filingqa serve-page` serves (its `--web` option defaults to this folder). There is no build step. The page loads `app.js` as a module, and `app.js` imports the other two scripts.

| File | What it is |
|---|---|
| `index.html` | The page: the question box, the form and period options, the saved-reports list, and the download buttons |
| `app.js` | Talks to the HTTP API (`/api/options`, `/api/companies`, `/api/ask`, `/api/records`, `/api/record/<id>`, `/api/lineage-graph`) and puts the report on the page |
| `page.mjs` | Form checks, the request body and status wording. Pure functions, tested in `tests/web/` |
| `report/render.mjs` | Builds the report from a saved answer record and nothing else, so a record renders the same way with no store or network. The page and the "Download report (HTML)" button both use it. It escapes every string from a filing or the model, and links only to `https://www.sec.gov/`. Tested in `tests/web/report/` |
| `report/theme.json`, `report/themes/eliza.json` | Fonts and colours. The page uses the Eliza theme when it loads and falls back to `theme.json` |

`report/rca-report-generator.js`, its `README.md`, `package.json` and `samples/` are the owner's report generator, kept as the starting point for `render.mjs`. The page does not load them, and their README describes that generator, not this report.

The report as a page needs no server beyond the record. The lineage graph is the exception: the page posts the lineage rows to `/api/lineage-graph`, where the vendored kit in `filingqa/lineage_vendor/` builds one self-contained HTML page.
