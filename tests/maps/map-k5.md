# Group 5 test map

| Requirement or section | What is asserted | Test (file::class::method) |
|---|---|---|
| S1 3.13 `GET /` and files under `web/` | `/`, `/index.html`, `/app.js`, and `/report/render.mjs` return HTTP 200 and the exact file bytes. | tests/filingqa/server_http/test_server_http.py::ServerHTTPTests::test_root_and_files_under_web_are_served_verbatim |
| S1 3.13 `GET /api/records` | A JSON array projects to the exact `(id, question, status)` values in newest-first order: `q-new` at 19:00 before `q-old` at 18:00. | tests/filingqa/server_http/test_server_http.py::ServerHTTPTests::test_record_ids_questions_and_statuses_are_newest_first |
| S1 3.13 `GET /api/record/<id>` | A known id returns exactly its stored record; an unknown id returns exactly HTTP 404 and does not leak another record. | tests/filingqa/server_http/test_server_http.py::ServerHTTPTests::test_record_by_id_is_exact_and_an_unknown_id_is_404 |
| S1 3.13 “Nothing else” | POST/PUT/DELETE on known GET resources return 405; unknown API, extra path components, and unknown files return 404. | tests/filingqa/server_http/test_server_http.py::ServerHTTPTests::test_post_other_methods_and_other_paths_are_refused |
| S1 3.13 traversal refusal | Plain and percent-encoded traversal out of both `web/` and `records/` returns 404 and never returns the outside file's contents. | tests/filingqa/server_http/test_server_http.py::ServerHTTPTests::test_path_traversal_out_of_web_or_records_is_refused |
| S1 3.13 `filingqa load` success | A real checked temporary corpus loads through `main(argv)`, exits 0, has empty stderr, prints exactly one JSON line, reports one filing, and names the actual store SHA-256. | tests/filingqa/cli/test_cli.py::CLITests::test_load_success_prints_exactly_one_json_line_and_exits_zero |
| S1 3.13 CLI failure | A real load with no passing checker run exits 1, prints no stdout, and writes exactly `no_passing_run` plus a newline to stderr. | tests/filingqa/cli/test_cli.py::CLITests::test_load_failure_has_the_exact_reason_on_stderr_and_no_stdout |
| S1 3.13 `serve-mcp` token required | Without `FILINGQA_TOKEN`, startup is refused with exit 1, no stdout, the variable named on stderr, and no app construction. | tests/filingqa/cli/test_cli.py::CLITests::test_serve_mcp_refuses_to_start_without_filingqa_token |
| S1 3.13 `serve-mcp` token source | The exact environment value `secret-from-environment` reaches `server_mcp.build_app` as its bearer token; a deliberate stop prevents a blocking server. | tests/filingqa/cli/test_cli.py::CLITests::test_serve_mcp_takes_the_token_from_filingqa_token |
| S1 3.13 command argument failures | No command, an unknown command, and missing stated arguments for `load`, `ask`, `serve-mcp`, and `serve-page` exit 1, print no stdout, and name the missing/unknown input on stderr. | tests/filingqa/cli/test_cli.py::CLITests::test_missing_command_arguments_and_unknown_commands_exit_one_with_a_reason |
| S1 3.13 unsupported record version | Versions `0`, `2`, string `"1"`, and null render an error and do not render the fixture's fact. | tests/web/report/render.test.mjs::test::record versions other than 1 render an error instead of the report |
| S1 3.13 / U2 escaping | Question, claim text, quote, context, company, and an attribute-breaking SEC URL cannot emit raw `<script>` or `<img>` markup; exact escaped forms, including `&quot;`, are present. | tests/web/report/render.test.mjs::test::record strings, script markup, and attribute-breaking strings are escaped |
| S1 3.11 / U3 figure rendering | Exact `215,938`, `millions`, `USD`, `NVDA`, `revenue`, period dates, accession, filed date, SEC href, and block 41/row 3/position 2 appear. | tests/web/report/render.test.mjs::test::a fact shows its display scale unit generated labels period link and cell location |
| S1 3.11 / U5 / U5a text rendering | Exact quote, context, accession, filed date, block 12, and text-fragment href appear. | tests/web/report/render.test.mjs::test::a text reference shows quote context filing block ordinal and text-fragment link |
| S1 3.13 / Q7 status display | The exact question, outcome `partial`, and status `ok` are visible. | tests/web/report/render.test.mjs::test::the question, outcome, and ok status are shown |
| S1 3.11 / R1 fixed `not_found` wording | All four reasons map to their exact fixed sentences even when the record contains `untrusted wording` instead. | tests/web/report/render.test.mjs::test::every not_found reason uses its exact fixed wording |
| S1 3.13 / Q5 / U7 rejected count | The fixture shows exactly one rejected claim and does not render its rejected text. | tests/web/report/render.test.mjs::test::not_found uses fixed wording and rejected claims are counted exactly |
| S1 3.13 / U7 tool calls | `call-001`/`get_facts` precedes `call-002`/`search_text`; exact arguments and both served handles are shown. | tests/web/report/render.test.mjs::test::tool calls render in ledger order with their arguments |
| S1 3.13 renderer isolation | Renderer source contains no import/require, network API, Node builtin, process, browser, global, or console access. | tests/web/report/render.test.mjs::test::the renderer source uses no network, Node-only module, or browser global |
| S1 3.11 / Q7 failed record | `failed` and exact reason `provider_error` are visible; sections, refusal wording, and the ok-report figure are absent. | tests/web/report/render.test.mjs::test::a failed record shows its status and failure and no ok-report content |
| S1 4 / 3.11 record producer | A real loaded store, tool payloads, receipt evidence, and checked reply produce exactly the recursive key/list structure of section 6's fixture, with exact scope/time, matched receipts, and resolved fact value. | tests/seams/record_report/test_front.py::RecordReportFrontTests::test_build_record_emits_the_fixture_key_structure |
| S1 4 record consumer | Node accepts the fixture and returns its fact and quote; null, missing, wrong-version, null-sections, object-ledger, and null-parts records each produce an error string without throwing or rendering the figure. | tests/seams/record_report/test_back.py::RecordReportBackTests::test_renderer_accepts_the_fixture_and_refuses_malformed_records |
| S1 4 record/report crossing | A real two-filing store and sequential stand-in/MCP run produce and canonically write a record; Node renders its actual figure display and exact stored quote; exactly one provider call occurs. | tests/seams/record_report/test_seam.py::RecordReportCrossingTests::test_real_store_standin_record_and_report_cross_the_seam |
| S1 5 case A | End-to-end status `ok`, outcome `answered`, one provider call, exact value/unit/period/accession/empty `restated_in`, cell display `215,938` in millions, and exact location 41/3/2. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_a_latest_figure_end_to_end |
| S1 5 case A2 / F2 | End-to-end value `130497000000` comes from earlier accession `0001045810-25-000023`, with no restatement, despite the later comparative figure. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_a2_uses_first_reported_figure |
| S1 5 case B / R2 | Outcome `answered`; rendered quote exactly equals stored `block.text[start:end]`, begins with a query word ignoring case, and retains its exact handle offsets and SEC link. Results include `S-0001045810-26-000021/12@36899-…`, whose stored text begins `export control restriction` and equals the served snippet. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_b_excerpt_matches_the_stored_interval_and_finds_the_hand_checked_block |
| S1 5 case C / F7 / Q7 | Exact `no tag found` status item for 2015-01-25, no claims/rejections, outcome `not_found`, exact subject/reason/wording, and fixed report sentence. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_c_missing_period_has_status_item_outcome_and_fixed_report_wording |
| S1 5 case D / Q3 | The real stand-in response is changed only to narrow the actual served handle to `[end, end+50)`; exactly that claim is rejected at section 0/block 0 for `interval_outside_served`, with outcome `not_found`. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_d_interval_beyond_the_served_handle_is_rejected |
| S1 5 case E / Q4 | Exact text `Revenue was 215.9 billion` causes `literal_number`; no claim survives and outcome is `not_found`. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_e_typed_figure_is_rejected_as_literal_number |
| S1 5 case F / Q2 / Q3 | A real fiscal-2025 fact handle absent from the served current-year payload is different from the served handle and is rejected as `unknown_reference`; no claim survives. | tests/filingqa/cases/test_cases.py::HandCheckedCaseTests::test_case_f_unserved_prior_year_fact_is_rejected_as_unknown_reference |

## Seams

| Seam | Front tests | Back tests | Crossing tests |
|---|---|---|---|
| `record_report` | `test_front.py::RecordReportFrontTests::test_build_record_emits_the_fixture_key_structure` | `test_back.py::RecordReportBackTests::test_renderer_accepts_the_fixture_and_refuses_malformed_records` | `test_seam.py::RecordReportCrossingTests::test_real_store_standin_record_and_report_cross_the_seam` |

## S1 fixture layout assumed

The end-to-end cases read, but never modify, this exact layout:

```text
tests/fixtures/s1/
  MANIFEST.json
  catalog.sqlite
  page_readings.jsonl
  pins.jsonl
  check_extraction/runs.jsonl
  extractions/0001045810-25-000023.json
  extractions/0001045810-26-000021.json
  pages/<file>.htm.gz
  record.json
```

The two page basenames are the catalog `documents.raw_path` values beneath `pages/`; the tests do not invent filenames. `store.load` resolves them through `check_extraction.expected_accessions` with `ROOT=tests/fixtures/s1`, `CATALOG=catalog.sqlite`, `PINS=page_readings.jsonl`, `PIN_LOG=pins.jsonl`, and `AUDIT=check_extraction`. Each run loads both accessions into a new temporary SQLite store. `MANIFEST.json` is the fixture inventory; no test rewrites it or uses it as a substitute for the checker's proofs.

## Questions for the owner

1. **S1 3.13, HTTP application convention:** `build_app(records, web)` does not expressly say ASGI, unlike `server_mcp.build_app` in 3.8. The HTTP tests assume a standard ASGI 3 callable.
2. **S1 3.13, records-list representation:** the exact JSON envelope and item keys are not stated. The tests assume an array whose items expose `id`, `question`, and `status`, and use the record's `created` timestamp for newest-first ordering.
3. **S1 3.13, refusal statuses:** only an unknown record id has a stated status (404). The tests use 405 for a known resource with the wrong method and 404 for unknown paths and traversal; confirm those choices.
4. **S1 3.13, `ask` CLI:** the ellipsis after `--script FILE --question TEXT` leaves the remaining success-path arguments unspecified. Only its stated required-argument failure is tested; no successful `ask` CLI invocation is guessed.
5. **S1 3.13, long-running serve commands:** the meaning and timing of “prints one JSON line and exits 0 on success” for a server is unspecified. Per the task, serve tests cover only token/argument handling and stop before serving.
6. **S1 3.12, time injection:** `ask(..., now=…)` does not state whether `now` is a datetime or a zero-argument clock. The seam and case tests inject a zero-argument callable returning a fixed UTC datetime, matching the explicitly named `clock` convention in 3.8.
7. **S1 3.11–3.12, record metadata:** `build_record` must emit instructions version, model, and settings but has no separate arguments for them. The producer test supplies `instructions_version`, `model`, and `settings` at the top level of `provider_request`; confirm that this is their intended source.

## Not covered here

- **Actual `serve-mcp`/`serve-page` startup, success output, and bind addresses:** the task restricts serve commands to stated argument handling, and a successful server does not return without an additional lifecycle interface. Thus G1's loopback binding is not proved by calling the application object alone.
- **Successful `ask` CLI and its non-argument failures:** awaiting the full command-line interface in question 4. The underlying `ask` path is exercised end to end by the seam and seven cases.
- **`web/app.js` fetch/DOM behavior:** this task covers its exact static-file serving and `renderReport`; no browser or DOM interface is supplied for an offline unit test.
- **Single-file download, tables, calculations, and other post-S1 report shapes:** expressly outside S1; the shared fixture therefore follows the narrower S1 section 6 example rather than accepted-design Q8's later calculation/table example.
- **Live provider/network behavior:** all providers are `ScriptedProvider`; the only HTTP connections are to the real MCP app on an ephemeral `127.0.0.1` port.
