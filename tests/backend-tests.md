# Back-end tests: what is open

State on dev after PR 68: `python -m unittest discover -s tests -t .`, run as the CI step does (with the leak check), gives 4754 tests, 0 failures and no "ResourceWarning: unclosed" lines.

Everything this file used to list as missing, failing on purpose, or skipped for old behaviour has since been covered or revised, with the exceptions below. Atom ids refer to `plan-s8c.md`.

## Still open

### Skipped tests (14, being removed)

The 14 old report-body pins are re-pinned, and their skips removed, in PR 77. Until it merges they are skipped with `@unittest.skip("old report-body pin after the 2026-12-02 report cleanup; see tests/MISSING-TESTS.md")`. The other skips in the code depend on the machine (no Node.js, no numpy, no git repository, a file system without nanosecond times) and did not trigger in the CI-style run.

### Cut and never built

- TL15: the tools call reads the question's ledger for previously served handles. Not built: the executor could not tell how the handles reach `tools.call()`. No test exists.

## Rebuild (PRs 72 to 76)

The rebuild command and the changes around it came with their own tests. Nothing here is missing a test; the files are listed so they can be found.

- `tests/scripts/tooling/rebuild/test_rebuild.py`: the command, its scope, pins, stopping, `--from-step`, `--index` and completeness
- `tests/scripts/ingestion/fetch_filings/test_fetch_filings.py`, `tests/scripts/ingestion/rekey_pins/test_rekey_pins.py`
- `tests/scripts/ingestion/build_catalog/test_build_catalog_contact.py`, `test_build_catalog_corpus.py`
- `tests/scripts/ingestion/check_extraction/test_rebuild_pins.py`, `test_commit_state_code.py`
- `tests/scripts/ingestion/reconcile_oec/test_reconcile_oec_path.py`
- `tests/scripts/tooling/build_companies/test_build_companies_scope.py`, `tests/scripts/tooling/metric_check/test_metric_check_defaults.py`
- `tests/scripts/tooling/run_tests/test_run_tests_record.py`: a plain run writes nothing; `--record` writes the run line
- `tests/filingqa/store/test_store_canonical_pins.py`, `tests/filingqa/index/test_index_cost.py`, `tests/filingqa/companies/test_companies_partial_scope.py`, `tests/env_example/test_env_example.py`

## Test renames from PR 60

PR 60 changed no budget. It renamed five tests to match budgets that earlier changes had set (3 rounds plus 5 key figures: 18 calls for one company, 54 for three; 2 rounds: 14 and 42; judge deadline 90 s). Anything that refers to the old names should use the new ones.

- `test_workflow_rounds.RoundsBudgetTests.test_three_rounds_one_company_thirteen_calls` is now `test_three_rounds_one_company_eighteen_calls`
- `test_workflow_rounds.RoundsBudgetTests.test_three_rounds_three_companies_thirty_nine_calls` is now `test_three_rounds_three_companies_fifty_four_calls`
- `test_workflow_rounds.RoundsBudgetTests.test_default_bounds_give_thirteen_and_thirty_nine` is now `test_default_bounds_give_eighteen_and_fifty_four`
- `test_workflow_rounds.RoundsBudgetTests.test_two_rounds_keep_the_old_budget` is now `test_two_rounds_give_fourteen_and_forty_two`
- `test_workflow_s8.LoopTests.test_judge_deadline_below_and_at_sixty_seconds` is now `test_judge_deadline_below_and_at_ninety_seconds`

## Known limits

- EBITDA built from separate lines (operating income plus depreciation and amortisation as printed) leaves out capitalised-software amortisation when the filing prints it on its own line, so the figure can be slightly low.
- Humana's 2021 and 2022 EBITDA now come from the original 10-K's two separate lines: 2021 went from 3,744 to 3,861 and 2022 from 4,509 to 4,645.
- Design rule C5, "the sum of the parts is refused", is reversed by PR 58: a total built from its parts is now accepted.
- The built store and the search index were made before PRs 58 and 65, so they differ from what the code builds today until they are rebuilt.
