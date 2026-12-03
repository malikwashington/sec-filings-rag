# Missing tests: ask/report split

Everything earlier versions of this file listed is done: the report renderer, lineage and graph pages, report-page flow
and `page.mjs` are covered, the 137 skipped Node tests are revised and unskipped (4 deleted as obsolete or duplicated,
reasons in their commit messages), and the 14 skipped Python methods were re-pinned by the back end in PR 77 (see
`tests/backend-tests.md`).

## Still not done

| Item | Reason |
|---|---|
| `tests/web/ask_page.test.mjs`: "the ask page offers no company picker, resolved companies or report actions" (skipped) | Waiting on the ask-page redesign: it pins the current `web/index.html` markup. |
| `tests/web/ask_page.test.mjs`: "choosing an example fills only the question, resets the select and posts the configured scope" (skipped) | Waiting on the ask-page redesign: it drives the current `web/app.js` DOM. |
| Markup and DOM tests for `web/index.html` and `web/app.js`, including the new-tab flow (window.open before any await, blank tab closed on failure) | Waiting on the ask-page redesign. |
| Whole check (Python suite, lint, `one_file_per_commit.sh`, live check of `/` and `/report.html?id=...`) | Not a test file; dev has no suite gate by the owner's rule. Runs at dev to main. |
