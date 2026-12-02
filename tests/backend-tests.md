# Back-end tests still to write

On 2026-12-02 the back-end fixes below were built without the tests they need, to get them in for the interview. This file lists each missing test, what it has to pin and why, so it can be written later. Remove an entry when its test is committed.

Atom ids refer to `plan-s8c.md`. Run-7 findings are in `stores/workflow-run-7/results.md`.

## Fixes built with no test

### Sector "largest" questions are ranked by code (MS12, RF34, CO6, RF35)

Run 7: a "largest pharmaceutical / semiconductor companies" question that took the model-proposed path was never ranked by revenue, and nobody left out was named.

- `companies.resolve` reads "largest / biggest / top N" from the question into `resolution["largest"]`.
- `model_steps._needs_scope` keeps the sector's members when the model also proposes companies; the proposal does not replace the sector.
- `retrieve_first._gather_scope` labels that scope "sector".
- `retrieve_first.create_response` ranks by revenue whenever `largest` is set, whatever path proposed the companies, and records who was left out and why.
- Fixture that must fail an unranked build: the model proposes 8 companies that are not the top 8 by revenue, in an order that is neither alphabetical nor by revenue.

### Search reliability (TL16, EM5, MC20, TL17, the ledger-timing atom)

Run 7, Q2: one of 61 searches failed with "timeout"; the 5 s deadline was also counting the Voyage embedding call.

- An embedding delay of 4.5 s does not cause "timeout"; a store delay over 5 s still does.
- Query embeddings use a short retry limit and request timeout, separate from the index-build policy (8 retries, up to 30 s each).
- An `EmbedError` reaches the caller as `embedding_unavailable`, not as a timeout or a generic error.
- Each search result carries embed, index and store timings, and the ledger stores them.
- A failed multi-company search is retried once per company (RF36); a second failure stays a failure.

### Index file closed at shutdown (MC21)

`server_mcp.build_app(index_path=...)` opens the index (`index.py:186`, `open_index`) and nothing closes it: 49 unclosed-file warnings across `test_server_mcp_s2v`.

- An index that `build_app` opened itself is closed at app shutdown.
- An index passed in through settings is left open (the caller owns it).

### Cost block in the emergency record (ask.py, after AK17)

`ask.store_minimal` bypasses `build_record`, so its record has no `cost`.

- The minimal record carries the same `cost` shape, with nulls for whatever is unknown.

### Order-dependent workflow test (gc guard in `test_workflow_whole_s8c.py`)

`test_01_one_named_company` failed when run after `test_ask` or `test_record_s4`: leaked sqlite connections are collected while the test captures stderr, and "ResourceWarning: unclosed database" lands in output pinned as exactly "". The guard (`gc.collect()` before each capture) is a fix, not a test; nothing yet proves the suite passes in any order.

- A check that runs the suite in a shuffled order (or the known bad pairs) and passes.

## Tests written but not reviewed

Codex wrote these before the stop; nobody has reviewed them.

- CL40 (no helper daily limit by default): `test_cli_qa_nolimit.py`, plus revisions to `test_cli_s8`, `test_cli_s8g`, `test_cli_s8h`.
- RD18 (`record.cost` block): `test_record_qa_cost.py`, plus 14 revised record tests. Untested: a record with no `workflow.cost_usd` gives `mismatch: null`; an answer model chosen only inside the provider adapter.

## Gaps in reviewed tests

- CK10: "One-time" and "ONE-OFF" (capitals) are not pinned, so a case-sensitive exemption passes. Add them to the loops at `test_check_qa_matched.py:63` and `:77`, and add the plural "one-offs" as exempt.
- CK10: "two-year" and "three-month" must stay rejected (they are quantities a filing has to support); not pinned.
- MC19: its own tests check only the 403 status; a JSON body added to the 401 would be caught only by SI4's tests.

## Test hygiene

### Leaked sqlite connections in tests (55, none in `filingqa/`)

Close each with `with closing(sqlite3.connect(...)) as db, db:` or `addCleanup(db.close)`:

- `test_record_s4.py:258` (34; its store helper is also used by `test_record_s6`, `s6b`, `s8`, `s8c`)
- `test_cases.py:124` (7)
- `test_record.py:542` (6)
- `test_build_catalog.py:15`, `catalog()` (4)
- one each: `test_ask.py:401` and `:424`, `test_openai_provider_s3.py:1582`, `test_listing.py:60`, `test_seam.py:79`, `test_front.py:38`

### CI gate for leaks

`python -W error::ResourceWarning -m unittest` does not fail on these: the warnings are raised during garbage collection ("Exception ignored ..."), and the run still exits 0. The gate must also fail when the output contains "ResourceWarning: unclosed", or install `sys.unraisablehook` in a test-support module. Turn it on only after the connection leaks above and the index leak are fixed.
