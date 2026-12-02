# Back-end tests: what is open

State on dev after PR 68: `python -m unittest discover -s tests -t .`, run as the CI step does (with the leak check), gives 4748 tests, 14 skipped, 0 failures and no "ResourceWarning: unclosed" lines.

Everything this file used to list as missing, failing on purpose, or skipped for old behaviour has since been covered or revised, with the exceptions below. Atom ids refer to `plan-s8c.md`.

## Still open

### Skipped tests (14)

All 14 carry `@unittest.skip("old report-body pin after the 2026-12-02 report cleanup; see tests/MISSING-TESTS.md")`. They pin the report body and lineage as the old report printed them; the ask/report split changed that output, and nobody has re-pinned them. Revise the expected output and remove the skip. The other skips in the code depend on the machine (no Node.js, no numpy, no git repository, a file system without nanosecond times) and did not trigger in the CI-style run.

- `tests/filingqa/cases/test_cases_s4.py`: `test_one_question_crosses_tools_receipt_check_record_and_report`
- `tests/seams/record_report/test_back_s4.py`: `test_report_body_figures_and_lineage_accept_the_calc_shape`
- `tests/seams/record_report/test_seam_s4.py`: `test_saved_record_crosses_into_report_body_and_lineage`
- `tests/seams/record_report/test_seam_s4b.py`: `test_saved_fact_carries_its_printed_heading_and_row_to_all_three_consumers`
- `tests/seams/record_report/test_seam_s8.py`: `test_saved_record_groups_each_claim_and_gap_once`, `test_only_selected_passages_reach_lineage`, `test_saved_loop_answer_uses_cited_company_count`
- `tests/seams/record_report/test_back_s8.py`: `test_groups_counts_and_comparison`, `test_empty_company_has_its_own_gaps`, `test_two_quotations_from_one_company_stay_together`, `test_judge_totals_across_rounds_and_unscored_company`, `test_resolved_scope_in_header`, `test_nonworkflow_groups_two_cited_companies`, `test_nonworkflow_single_company_answer_bytes`

### Cut and never built

- TL15: the tools call reads the question's ledger for previously served handles. Not built: the executor could not tell how the handles reach `tools.call()`. No test exists.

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
