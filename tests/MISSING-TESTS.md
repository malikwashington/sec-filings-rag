# Missing tests: ask/report split

Only the whole check remains. Tests cover the report renderer, lineage and graph pages, report-page flow and `page.mjs`.
Of the 137 previously skipped Node tests, 4 were deleted as obsolete or duplicated (reasons in their commit messages)
and the rest were revised and unskipped. The back end re-pinned the 14 skipped Python methods in PR 77
(see `tests/backend-tests.md`).

`tests/web/ask_page_redesign.test.mjs` and the two unskipped tests in `tests/web/ask_page.test.mjs` cover the
redesigned ask page's markup and DOM behavior. The report opens in the same tab, so the former `window.open` flow is obsolete.

## Still not done

| Item | Reason |
|---|---|
| Whole check (Python suite, lint, `one_file_per_commit.sh`, live check of `/` and `/report.html?id=...`) | Not a test file; dev has no suite gate by the owner's rule. Runs at dev to main. |
