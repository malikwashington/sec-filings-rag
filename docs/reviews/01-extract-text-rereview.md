---
id: review-01-extract-text-rereview
title: Re-review of handoff 01 (text extraction) after the builder's fixes
status: complete
date: 2026-11-22
depends_on:
  - 01-extract-text.md
  - ../handoffs/01-extract-text.md
  - ../handoffs/review-against-libraries.md
  - ../decision-log.md
---

# Re-review 01: text extraction

Reviewed: `scripts/extract_text.py` (435 lines), `scripts/filing_text.py` (188 lines) and `tests/test_extract_text.py` (585 lines), all untracked, as they stood when the hashes in check 2 were taken. `fetch_filings.py` was read for its schema and import-time behaviour only. I did not write the code or the first review. The builder's replies in `01-extract-text.md` were read as claims and checked against the code; none is used as evidence here.

Library links point into `~/Documents/Projects/pattern library/` and resolve only on this machine.

## 1. Verdict

**Accept with advisories.** No blocking finding.

- All 33 tests pass.
- Of the 16 findings in the first review, 12 are resolved, 2 are resolved in part (A4, A7) and 2 stand with a stated reason (N3, N5).
- Both blocking findings (B1, B2) are resolved. B1's reproduced trigger no longer reaches the text files. B2 is settled by D30 and the code implements D30.
- The new tests for B1, the gate and the unclosed-tag refusal each fail when the fix they cover is removed (check 5).
- Four new advisory findings (R1 to R4) and five notes with no library entry (M1 to M5).

Two of the new advisories deserve attention before the next handoff builds on this one:

1. **R1.** A failure inside `record()` itself (a rename that fails part-way through a batch, or a commit that fails) still leaves new text files beside rows that describe the old text. Reproduced. The next run repairs it. The docstring says this cannot happen, and no test pins the order that makes the repair work.
2. **R2.** An unclosed HTML comment or CDATA section drops the rest of a document and the result is recorded `ok`. This is the same loss the unclosed-tag fix was written to stop, through a path the fix does not cover. Reproduced on synthetic input only; I was not permitted to read the stored raw files, so whether any stored filing triggers it is unknown.

## 2. Checks run

| # | Command | Result |
|---|---|---|
| 1 | Read `tests/test_extract_text.py` in full before running anything | Every test builds its catalog under `tempfile.TemporaryDirectory()` (`:148-150`) and passes that root to `extract()` or `main()`. `setUpModule` (`:58-63`) points `extract_text.ROOT` at `/nonexistent/extract-text-tests`, so a call without `root=` cannot open the real catalog. Importing `fetch_filings` runs no code beyond constants. No network use. |
| 2 | `python3 -m unittest discover -s tests -v` from the repository root (Python 3.14.8), and again with `-B -W default` | `Ran 33 tests in 4.223s`, `OK`. With warnings on, no `ResourceWarning` (first-review note N1). `ls data/reports` showed the same four files before and after, and `git status --short` was unchanged. SHA-256 of the files reviewed: `extract_text.py` `a689777c…7b87`, `filing_text.py` `5394d881…b17d`. |
| 3 | `git status --short` | ` M docs/decision-log.md`, `?? docs/handoffs/`, `?? docs/reviews/`, `?? scripts/extract_text.py`, `?? scripts/filing_text.py`, `?? tests/`. Nothing committed since baseline `6a4b687`. |
| 4 | Read of `data/reports/extract_text-20261122T181402Z.json`, and one read-only catalog session (`sqlite3.connect("file:data/catalog.sqlite?mode=ro", uri=True)`, `fetchall()` on each query, then close) | The report's `source.sha256` values equal the hashes in check 2, so the report was produced by the code reviewed here. Figures verified in section 8. |
| 5 | Mutation runs. `scripts/` and `tests/` were copied to a scratch directory outside the repository, one fix was removed from the copy, and the suite was run on the copy. An unmodified copy passed 33 of 33 first. | See section 4. Every mutation but one turned at least one test red. The exception is the order of rename and commit inside `record()` (R1). |
| 6 | Probe of `record()` in a temporary directory: five documents extracted, then re-extracted under a patched `PARSER_VERSION` with (a) `os.replace` raising `OSError` on the third file, (b) a connection wrapper whose `commit()` raises `sqlite3.OperationalError` | (a) Two files held new text beside old rows, three were untouched. (b) All five files held new text beside old rows. In both cases no temporary file was left, and the next run at the new version processed all five and left every row matching its file. Finding R1. |
| 7 | In-memory calls to `html_to_text` with 21 malformed inputs (nothing written) | Unclosed `ix:header`, `script`, `style`, and `head` with no `body`: `UnclosedElement`. Self-closed `<script/>` and `<ix:header/>`, upper-case tags, nested `ix:header`: correct. Unclosed `<!--`: output `'kept\n'`, no error. Unclosed `<![CDATA[`: output `'kept\n'`, no error (R2). Unclosed `title` outside `head`, `textarea`, `xmp`, `plaintext`: the rest of the document comes back as raw markup (M2). |
| 8 | Arithmetic check of `counts["ok"] >= MIN_OK_SHARE * total` for every total that is a multiple of 50 up to 20,000 with exactly 98% ok | No total where floating-point multiplication fails a form that is exactly at the threshold. |

Scratch files: `/private/tmp/claude-501/-Users-malik-Desktop-jobs-eliza-corpus/f8ccceeb-31ff-4432-a255-e394ee147cb4/scratchpad/` (`probe_record.py`, `probe_html.py`, `q1.py`, `mutate.py`, and mutated copies `m0` to `m9`).

Not run:

- `python3 scripts/extract_text.py`: it writes under `data/`, and the download is in progress.
- No read of `data/raw/` or `data/text/`. My brief allowed a read-only catalog query and the files under `data/reports/` only. So R2 was not checked against stored filings, no stored text file was compared with its `text_sha256`, and I did not look for leftover `.tmp` files.
- The first-review code could not be run: it was never committed and no copy exists. "Fails without the fix" in section 4 means "fails on the current code with that fix removed".
- No linter or type checker: the project declares none.
- The `documenting-code` rule for comments was not audited line by line. Two comments that state something the code does not do are in R1 and M1.

## 3. Status of every first-review finding

| # | First-review finding | State | Line that shows it |
|---|---|---|---|
| B1 | Fatal error during a re-extraction left replaced files beside old rows | **resolved** | The worker no longer touches the text file: `extract_text.py:196-199` writes `job.temp_file` only. The move happens in the parent beside the row update: `:252` `os.replace(job.temp_file, job.text_file)` then `:253` `db.commit()`. Outcomes already received are stored before the error is raised again: `:308-309` `if pending and not isinstance(failure, sqlite3.Error): record(db, pending, jobs)`. Tests `:257-270`, `:304-323`, `:325-343`. What remains is R1 (a failure inside `record()`), and the builder's own remainder (no report on a fatal error, R4). |
| B2 | Exit gate left out documents fetched during the run, against the handoff's wording | **resolved by decision D30** | D30 makes the exclusion the rule. `:367-371` `if (accession, filename) in run.snapshot: … else: counts["fetched_since_start"] += 1`. The snapshot is stated in the report: `:388-394`. Test `:532-545`. |
| A1 | Unclosed `ix:header`, `script` or `style` dropped the rest of the document | **resolved** for those tags and `head` | `filing_text.py:153-154` `if self.dropping: raise UnclosedElement(f"<{self.dropping}> is never closed")`; recorded as `error` at `extract_text.py:182-184`. Tests `:167-174`, `:220-226`. The same loss through a comment or CDATA section is R2. |
| A2 | One pooled threshold of 0.90 | **resolved** (D29, D30) | `:60` `MIN_OK_SHARE = 0.98`; per form at `:377-378`; PDFs are out of the denominator through `MAIN_DOCUMENTS` (`:99-100`); the comment at `:58-59` is corrected. Tests `:489-521`. |
| A3 | Report had no verdict, no reasons, no settings; two failures shared exit code 1 | **resolved** | `:383` `"verdict"`, `:385` `"min_main_chars"`, `:387` `"source"` (commit and file hashes), `:396` `"unsupported_by_extension"`, `:431` `return {"pass": 0, "fail": 1, "not_evaluated": 2}[report["verdict"]]`. See R4 for the exit code a crash shares with a failed gate. |
| A4 | Inputs of the outcome outside the skip key | **resolved in part** | `:119` `return f"{PARSER_VERSION}/min-main-{MIN_MAIN_CHARS}"`; tests `:42-51` (`EXPECTED` keyed by version) and `:369-378`. Still open, as the builder says: a change to the `.txt` or extension handling in `extract_one` is covered only by the docstring rule at `filing_text.py:4-5`. |
| A5 | Fatal path not tested through the pool; truncated gzip, `OSError` and database error untested | **resolved** | Tests `:297-302` (bug in a real worker process), `:196-207` (gzip cut short), `:212-218` (`IsADirectoryError`), `:325-343` (database locked). |
| A6 | Last good text deleted when the raw file went bad | **resolved** | `:84` `KEEPS_LAST_TEXT = frozenset({"corrupt", "absent", "error"})`; `:233-235` writes status and reason only; `:260-261` deletes only for outcomes outside that set. Tests `:410-443`. |
| A7 | No `fsync`; temp file left on failure; `text_sha256` never compared with the file | **resolved in part** | Done: `:198-199` `f.flush()`, `os.fsync(f.fileno())`; `:200-202` removes the temp file on failure; `:311-312` removes all temp files on the fatal path. Not done: the parent directory is not synced after the rename, so after a power loss a committed row can describe a rename that did not survive, and the skip rule would never revisit it. A parent killed with SIGKILL leaves `.tmp` files that no later run removes, because the name carries the dead process id (`:285`). The rule that every reader of `data/text/` verifies `text_sha256` is still written nowhere (`grep` of `docs/handoffs/` finds nothing). |
| A8 | Tests stayed out of `data/` only by passing `root=` | **resolved** | Tests `:62` patch `ROOT`; `extract_text.py:407` `root = ROOT if root is None else root`; test `:579-581`. |
| A9 | Status overwritten in place, pattern not applied | **resolved by decision D32** | `docs/decision-log.md:41`. The first review asked for exactly this record and no code change. |
| N1 | Unclosed database handles in tests | **resolved** | Tests `:152` `self.addCleanup(lambda: self.catalog.db.close())`. No `ResourceWarning` in check 2. |
| N2 | Cells outside a row were run together | **resolved** | `filing_text.py:104-111`, `:134-135`. Test `:176-179`. |
| N3 | `AssertionError` caught around the converter | **stands**, reason given by the builder | `extract_text.py:182` `except (AssertionError, UnclosedElement) as e:`. An `assert` added to the converter later would still become a row. |
| N4 | UTF-8 byte-order mark kept as text | **resolved** | `filing_text.py:185` `return raw.decode("utf-8-sig"), 0`. Test `:186-187`. |
| N5 | Empty cells removed, so values cannot be matched to columns by position | **stands**, reason given by the builder | `filing_text.py:64-66`. Deferred to the sectioning and table handoff (D24, L3). |

The first review's note on baseline code (`fetch_filings.py:130` flags PDF copies and both halves of a letter as main) is worked around in the extractor by D29. The read-only query confirms the size of it today: 86 fetched `.pdf` documents carry `is_main = 1` (12 10-K, 36 10-Q, 38 UPLOAD) and none of them is a main document under D29.

## 4. Would each new test fail without its fix?

Each row is a run of the whole suite on a scratch copy with one change. The unmodified copy passed 33 of 33.

| Fix removed | Tests that went red | Shown? |
|---|---|---|
| **B1, part 1.** Worker renames into place itself, `record()` no longer moves files (the first-review behaviour) | `test_worker_leaves_the_text_file_alone`, `test_database_error_leaves_old_file_beside_old_row` | yes |
| **B1, part 2.** Outcomes already received are dropped on a fatal error (`:308-309` removed) | `test_outcomes_received_before_a_bug_are_stored_with_their_files` | yes |
| **B1, order.** `db.commit()` moved before the rename loop in `record()` | none: 33 of 33 pass | **no**, see R1 |
| **B2 / D30, snapshot.** Documents fetched during the run counted inside the gate (`:367` made always true, which is the handoff's original wording) | `test_documents_fetched_during_the_run_are_outside_the_gate` | yes, with the qualification in M5 |
| **D30, per form.** One pooled verdict at 0.90 (the first-review gate) | `test_one_failing_form_fails_the_run_whatever_the_others_do`, `test_threshold_is_98_percent_per_form`, `test_form_with_nothing_to_measure_is_not_evaluated` | yes |
| **D30, threshold.** `MIN_OK_SHARE = 0.90` | `test_one_failing_form…` (message text), `test_threshold_is_98_percent_per_form`, `test_row_in_text_file_and_filled_row_out` | yes |
| **Unclosed tag.** `filing_text.py:153-154` removed | `test_unclosed_dropped_element_is_refused_not_truncated` (all three sub-cases and the `head` case), `test_unclosed_dropped_element_is_error_not_a_short_ok` | yes |
| D29. `documents.is_main` used in place of `MAIN_DOCUMENTS` | 10 tests, among them all three in `MainDocumentTest` | yes |
| A6. `KEEPS_LAST_TEXT` emptied | `test_last_good_text_is_kept_when_the_raw_file_goes_bad` (both sub-cases) | yes |

## 5. Findings

### Blocking

None.

### Advisory

| # | File and line | Library entry | Kind | What the code does | Smallest change that clears it |
|---|---|---|---|---|---|
| R1 | `scripts/extract_text.py:249-256` (`for o in outcomes: … os.replace(job.temp_file, job.text_file)`, `db.commit()`, `except BaseException: db.rollback()`), and the docstring at `:224-227` ("a failure before that point leaves the old rows beside the old files") | [commit-row-names-the-head](<../../../../Documents/Projects/pattern library/patterns/commit-row-names-the-head.md>); [persist-intent-before-destroy](<../../../../Documents/Projects/pattern library/patterns/persist-intent-before-destroy.md>) ("give [the repair path] a test that kills the process between the steps"); [partial-apply-then-die](<../../../../Documents/Projects/pattern library/anti-patterns/partial-apply-then-die.md>) (not judged present, see below) | pattern partly applied | Up to 2,000 renames run inside the open transaction, then the commit. If a rename fails part-way, or the commit fails, the rollback restores the rows but not the files already moved. Check 6 reproduced both: new text beside rows that still carry the old `text_sha256`, and nothing lists which. The database is in rollback-journal mode (`PRAGMA journal_mode` returns `delete`), so the commit must wait for readers and can time out. The order chosen is the right one of the two: the stale row is not current, so the next run redoes it (confirmed in check 6), whereas commit-then-rename would leave a current row over the wrong file and the skip rule would never revisit it. Two things are wrong. The docstring claims a guarantee the code does not give. And no test depends on the order: with the commit moved before the renames the suite still passes (section 4). I do not rate this blocking, because the anti-pattern's stated fix is "validate everything first and then mutate", which is now what happens: all conversion finishes before any file moves, a bug in a document can no longer reach the files, and a file rename and a database commit cannot be made one atomic step. | Correct the docstring to say what a failure during the renames or the commit leaves, and that the next run repairs it. Add one test that makes `os.replace` raise on the second file of a batch and asserts that the following run leaves every row matching its file. That test would also fail if the order were reversed and the commit then failed. |
| R2 | `scripts/filing_text.py:151-154` (`finish()` checks `self.dropping` only) and `:172-174` | [silent-truncation](<../../../../Documents/Projects/pattern library/anti-patterns/silent-truncation.md>) | anti-pattern, latent | `html_to_text("<body><p>kept</p><!-- note <p>lost one</p><p>lost two</p></body>")` returns `'kept\n'`. The same for an unclosed `<![CDATA[`. The standard-library parser swallows everything after the opening marker and the builder never learns of it, so a non-main document is recorded `ok` and a main one is `ok` if 200 characters came before the marker. Rated advisory on the same ground as A1 in the first review: synthetic input only. Unlike A1, it has not been checked against the stored files, because I could not read them. Indirect evidence only: the run of 18:14Z recorded no `error` and no `empty` among 10,475 documents, and the shortest `ok` main document per form is 7,145 (10-K), 57,831 (10-Q), 2,625 (8-K), 1,155 (CORRESP) and 912 (UPLOAD) characters. | Before feeding, or in `finish()`, refuse a document whose last `<!--` has no `-->` after it, and the same for `<![CDATA[` and `]]>`, with the same `UnclosedElement`. Add the two cases to the test at `tests/test_extract_text.py:167`. Run the first review's check 8 again over the stored `.htm` files with these two markers added. |
| R3 | `scripts/extract_text.py:383` `"verdict": verdict` with `:388-394` (snapshot block) and `:358-371` | [partial-run-cannot-set-green](<../../../../Documents/Projects/pattern library/patterns/partial-run-cannot-set-green.md>); [scope-limited-override-renders-as-pass](<../../../../Documents/Projects/pattern library/anti-patterns/scope-limited-override-renders-as-pass.md>) (risk); [assert-denominator-not-outcome](<../../../../Documents/Projects/pattern library/patterns/assert-denominator-not-outcome.md>) | pattern partly applied | The gate is over the snapshot, as D30 decides, and the report says so. What the report does not say is how much of the catalog the snapshot is. The 18:14Z report reads `"verdict": "pass"` and exit code 0 on 1,953 main documents; the catalog holds 26,339 filings (1,506 10-K, 4,430 10-Q, 18,933 8-K, 669 CORRESP, 801 UPLOAD), so the pass covers 20.5% of 10-K filings and 3.7% of 8-K filings. A pass on the finished download will carry the same verdict and exit code. Separately, a filing whose documents include none that qualifies under D29 has no main document and appears in no count. The query finds none today among filings with document rows, so this is a blind spot and not a present loss. | Add to each form in `fetched_main_by_form`: `filings_in_catalog`, and `filings_without_main_document` (filings with at least one fetched document and no D29 main). Keep the verdict rule as D30 states it. A later step that needs the whole corpus can then check the coverage figure itself. |
| R4 | `scripts/extract_text.py:27-28` (exit codes in the docstring), `:412` (`report = build_report(db, extract(...))`, no report when `extract` raises) and `:431` | [structured-run-report](<../../../../Documents/Projects/pattern library/patterns/structured-run-report.md>) ("make the runner fail a run that ends without one"); [two-meanings-one-name](<../../../../Documents/Projects/pattern library/anti-patterns/two-meanings-one-name.md>) (risk) | pattern partly applied | A run stopped by a bug or a database error exits through an uncaught exception, which Python reports as exit code 1: the code the docstring reserves for "a form is below the threshold". No report is written on that path, although `:308-309` has by then stored some outcomes, so the catalog changed and no file says how far the run got. The builder lists the missing report as a known remainder. | In `main`, catch the failure from `extract`, write a report with `"verdict": "aborted"`, the exception class and message and the whole-table counts, then exit with a fourth code (for example 3). Handoff requirement 8 is met either way: the exit is non-zero. |

### No entry

- **M1.** `scripts/extract_text.py:82-84`: the comment says the `KEEPS_LAST_TEXT` outcomes are "reached without reading verified raw bytes". That is true of `corrupt` and `absent`. An `error` from `UnclosedElement` or `AssertionError` (`:182-184`) is reached after the hash check at `:171-173` passed. Keeping the earlier text is still defensible, since the row keeps the `text_raw_sha256` that text came from and its status is not `ok`. The comment should say so.
- **M2.** An unclosed `title` outside `head`, or an unclosed `textarea`, `xmp` or `plaintext`, makes the parser treat the rest of the document as character data: `html_to_text("<body><p>kept</p><textarea><p>lost one</p></body>")` returns `'kept\n<p>lost one</p></body>\n'`. Nothing is lost, but raw tags enter the stored text and the document is `ok`.
- **M3.** D29 says the main document's type "equals the filing's form". `scripts/extract_text.py:101` also accepts the amended type: `d.doc_type IN (f.form, f.form || '/A')`. The test at `tests/test_extract_text.py:473-483` relies on it. In the catalog today 38 main documents are selected through the `/A` branch (17 `10-K/A`, 4 `10-Q/A`, 17 `8-K/A`), so it matters. The code looks right and the decision's wording is narrower than what was built; D29 should be amended to say "or its `/A` form".
- **M4.** D26 says a finding that is not fixed is "recorded here with the reason it stands", meaning in the decision log. A9 was recorded there (D32). N3, N5 and the remainders of A4, A7 and B1 are recorded only in the builder's reply at the end of `01-extract-text.md`.
- **M5.** `test_documents_fetched_during_the_run_are_outside_the_gate` pins the rule D30 chose. It does not separate the new code from the first-review code on the point B2 raised, because the first-review code also left such documents out of the denominator; B2 was about that exclusion being undeclared, and the resolution is the decision, not a change of behaviour. The test does fail when late arrivals are counted in (section 4).

## 6. Patterns the code applies correctly

Entries the first review listed as applied still are, at their new line numbers; I rechecked the skip rule (`:86`, `:276-281`), the hash check before parsing (`:171-173`), the named exception classes with no blanket `except` around conversion (`:164-169`, `:182`) and the whole-table counts (`:349-360`). New or changed since the first review:

| Entry | Where | What was checked |
|---|---|---|
| [fatal-vs-per-item-errors](<../../../../Documents/Projects/pattern library/patterns/fatal-vs-per-item-errors.md>) ("save progress before stopping") | `extract_text.py:303-313`; tests `:304-323` | Outcomes received before a fatal error are stored with their files before the error is raised again. A database error skips that step and leaves old rows beside old files. Both shown by mutation. |
| [partial-apply-then-die](<../../../../Documents/Projects/pattern library/anti-patterns/partial-apply-then-die.md>) (countered) | `extract_text.py:196-199`, `:249-253` | Workers write temporary files only. No text file changes until its batch is being committed. See R1 for the window that remains. |
| [never-erase-merge](<../../../../Documents/Projects/pattern library/patterns/never-erase-merge.md>) | `extract_text.py:84`, `:233-235`, `:259-261`; tests `:410-443` | The last good text and its columns survive `corrupt`, `absent` and `error`. Text is removed only when verified raw bytes now give `empty` or `unsupported`. |
| [persist-intent-before-destroy](<../../../../Documents/Projects/pattern library/patterns/persist-intent-before-destroy.md>) | `extract_text.py:257-261` | The row is committed with a null path before the old file is removed. |
| [crash-safe-directory-commit](<../../../../Documents/Projects/pattern library/patterns/crash-safe-directory-commit.md>) (in part) | `extract_text.py:193-202`, `:252` | Temp name in the target's own directory, flush, `fsync`, rename; temp removed on failure. No sync of the parent directory and no reaping of old temp files (A7). |
| [systematic-vs-individual-error](<../../../../Documents/Projects/pattern library/patterns/systematic-vs-individual-error.md>) | `extract_text.py:372-381`; tests `:489-504` | Each form has its own verdict, and one failing form fails the run whatever the others do. |
| [unevaluated-is-not-pass](<../../../../Documents/Projects/pattern library/patterns/unevaluated-is-not-pass.md>), [empty-diff-not-pass](<../../../../Documents/Projects/pattern library/patterns/empty-diff-not-pass.md>) | `extract_text.py:377-381`, `:431`; tests `:523-530` | A form with nothing to measure is `not_evaluated` with its own exit code 2. `fail` outranks `not_evaluated`, which outranks `pass`. |
| [gating-counts-derived-not-typed](<../../../../Documents/Projects/pattern library/patterns/gating-counts-derived-not-typed.md>) | `extract_text.py:358-378` | Every gating number comes from the rows, and the comparison uses the counts, not the rounded share (`:376-378`). Check 8. |
| [declare-loss-beside-value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>) | `extract_text.py:362-371`, `:388-394`, `:396` | `fetched_since_start` per form, the snapshot time and note, and unsupported documents by extension. See R3 for the two counts still missing. |
| [fingerprint-once-per-run](<../../../../Documents/Projects/pattern library/patterns/fingerprint-once-per-run.md>), [identity-from-vcs-shippable-set](<../../../../Documents/Projects/pattern library/patterns/identity-from-vcs-shippable-set.md>) (in part) | `extract_text.py:324-338`, `:384-387` | The report carries the commit, the hash of both source files, the parser version and the minimum length. It is computed when the report is built, not at the start of the run, so a file edited during a run would be recorded as the code that ran. |
| [input-fingerprint-skip-cache](<../../../../Documents/Projects/pattern library/patterns/input-fingerprint-skip-cache.md>) | `extract_text.py:113-119`; tests `:369-378` | The minimum length is now part of the stored version, so raising it redoes the documents it could change. |
| [fault-injection-suite](<../../../../Documents/Projects/pattern library/patterns/fault-injection-suite.md>) | tests `:192-226`, `:287-343` | Wrong hash, missing file, garbage, gzip cut short, a directory in place of a file, an unclosed tag, a bug inside a real worker process, a locked database. |
| [marker-value-diff-probe](<../../../../Documents/Projects/pattern library/patterns/marker-value-diff-probe.md>) | tests `:330`, `:341`, `:354-364` | A marker shows whether the file was rewritten, asserted in both directions. |
| [known-answer-calibration](<../../../../Documents/Projects/pattern library/patterns/known-answer-calibration.md>), [pin-bug-then-fix](<../../../../Documents/Projects/pattern library/patterns/pin-bug-then-fix.md>) | tests `:42-51`, `:156-157`, `:164-179` | Exact expected text keyed by parser version; each converter defect from the first review has a named case. |
| [assert-denominator-not-outcome](<../../../../Documents/Projects/pattern library/patterns/assert-denominator-not-outcome.md>) | tests `:350`, `:356`, `:458`, `:519-520`, `:543-544` | Tests assert how many documents were processed, skipped and counted as main, not only the verdict. |
| [testmain-neutralises-ambient-state](<../../../../Documents/Projects/pattern library/patterns/testmain-neutralises-ambient-state.md>), [test-scoped-global-override](<../../../../Documents/Projects/pattern library/patterns/test-scoped-global-override.md>) (both `languages: [go]`) | tests `:58-67`, and every `mock.patch.object` used as a context manager | The ideas hold outside Go: the whole module is pointed away from the real data before any test runs, and each override restores itself. This counters [opt-in-test-isolation](<../../../../Documents/Projects/pattern library/anti-patterns/opt-in-test-isolation.md>) (A8). |
| [deterministic-order-final-tiebreak](<../../../../Documents/Projects/pattern library/patterns/deterministic-order-final-tiebreak.md>) (`languages: [go]`) | `extract_text.py:97` `ORDER BY d.sequence IS NULL, d.sequence, d.filename` | The idea holds outside Go: the choice of main document ends in the filename, which is unique within a filing, so two documents with the same sequence cannot swap between runs. |
| [assertion-that-cannot-fail](<../../../../Documents/Projects/pattern library/anti-patterns/assertion-that-cannot-fail.md>) (`languages: [go]`, checked and not present for the tests in section 4) | section 4 | The idea holds outside Go: "break the code once and watch for red". Nine breaks, eight red. The ninth is R1. |

Checked and not present: [test-mutates-process-global](<../../../../Documents/Projects/pattern library/anti-patterns/test-mutates-process-global.md>) (go; every override is restored by `tearDownModule` or a `with` block), [test-accommodation-in-production-path](<../../../../Documents/Projects/pattern library/anti-patterns/test-accommodation-in-production-path.md>) (go; `root` is a parameter, not a test-only branch), [exists-check-as-freshness](<../../../../Documents/Projects/pattern library/anti-patterns/exists-check-as-freshness.md>) (the move into place does not consult the target), [delete-rejected-records](<../../../../Documents/Projects/pattern library/anti-patterns/delete-rejected-records.md>) (non-`ok` rows are kept with a status and reason).

## 7. Decisions D29 and D30, and handoff conformance

### D29: which document is the main document

| Clause | State | Line that shows it |
|---|---|---|
| Lowest-sequence HTML or text document whose type equals the filing's form | implemented, with the `/A` extension noted in M3 | `:95-103`: `ROW_NUMBER() OVER (PARTITION BY d.accession ORDER BY d.sequence IS NULL, d.sequence, d.filename)`, `d.doc_type IN (f.form, f.form || '/A')`, `WHERE position = 1` |
| PDF copies are never main | implemented | `:99-100` admits only `.htm`, `.html`, `.txt`. Test `:449-459`. |
| For UPLOAD the text extract is main and the PDF is not | implemented | `:102` `OR (f.form = 'UPLOAD' AND d.doc_type = 'TEXT-EXTRACT')`. Test `:461-471`. All 38 fetched UPLOAD main documents in the catalog are `TEXT-EXTRACT` `.txt` files. |
| `documents.is_main` is not read | implemented | No use of the column in `extract_text.py`. The tests set it the wrong way round on purpose (`:102`, `:106`), and the mutation that reads it failed 10 tests. |

The same definition feeds both uses: the minimum-length rule (`:275`, `m.filename IS NOT NULL` becomes `job.is_main`) and the gate (`:359-360`).

### D30: what the gate measures

| Clause | State | Line that shows it |
|---|---|---|
| Per form, share of fetched main documents that are `ok` | implemented | `:364-378` |
| Over the documents fetched when the run started | implemented | `:321` builds the snapshot from the same `fetchall()` that chose the work; `:367` tests membership |
| Each form must reach 0.98 separately | implemented | `:60`, `:377-381` |
| Documents fetched during the run are reported as awaiting extraction and are outside the gate | implemented | `:351` `'awaiting_extraction'` in the whole-table counts; `:371` `fetched_since_start` per form |
| The report states the snapshot | implemented | `:388-394` |

### Handoff "Build"

| # | Requirement | State | Line that shows it |
|---|---|---|---|
| 1 | Input is rows with `status = 'fetched'` | met | `:109` |
| 2 | Hash check before parsing; `corrupt` and `absent` distinct | met | `:159-173` |
| 3 | Standard-library conversion; `.txt` as is; other extensions `unsupported` | met | `filing_text.py:12`, `:18`; `extract_text.py:175-181` |
| 4 | One converter in one module | met | `extract_text.py:48-49`; no HTML parsing elsewhere in the file |
| 5 | Output path, temp file and rename, columns added only if missing | met | `:217`, `:196-199` with `:252`, `:207-212` |
| 6 | Six statuses; short main document is `empty`; `error` carries class and message | met, with "main" as D29 defines it | `:160-204`, `:188-190`, `:169`, `:184` |
| 7 | Skip only on `ok`, same version, same raw hash; never on file existence | met | `:86`, `:280-281`; tests `:347-401` |
| 8 | Bad document recorded and run continues; bug or database error stops the run, non-zero | met | `:164-169`, `:182-184`, `:303-313`; tests `:297-343`. See R4 for the exit code. |
| 9 | Process pool; database writes in the parent | met | `:291-293`, `:298`, `:302` |
| 10 | Run report; printed; non-zero exit below threshold with got and needed | met, with the gate as D30 defines it | `:382-399`, `:419-431` |
| 11 | Tests with `unittest`; the five named cases; no `data/`, no network | met | tests `:156-157`, `:191-210`, `:228-241`, `:347-367`, `:549-577`; check 1 |

### Handoff "Done means"

| # | Requirement | State | Evidence |
|---|---|---|---|
| 1 | Unit tests pass | met | Check 2: 33 tests, `OK`. |
| 2 | The script has run on the documents fetched so far and written a report | met | Check 4: the 18:14Z report was written by the code reviewed here. |
| 3 | The builder's final message | not checkable | The message is not in the repository. |

## 8. Verified figures from the latest run report

`data/reports/extract_text-20261122T181402Z.json`, snapshot taken 2026-11-22T18:10:21Z, overall verdict `pass`. Each figure below was recomputed from the catalog (read-only) by counting D29 main documents with a non-null `text_status`, which are the documents that run processed.

| Form | Fetched main documents at start | `ok` | Share | Needed | Verdict | Fetched since start (outside the gate) |
|---|---|---|---|---|---|---|
| 10-K | 309 | 309 | 1.0000 | 0.98 | pass | 37 |
| 10-Q | 881 | 881 | 1.0000 | 0.98 | pass | 113 |
| 8-K | 694 | 694 | 1.0000 | 0.98 | pass | 0 |
| UPLOAD | 38 | 38 | 1.0000 | 0.98 | pass | 0 |
| CORRESP | 31 | 31 | 1.0000 | 0.98 | pass | 0 |
| Total | 1,953 | 1,953 | | | | 150 |

Also verified: 10,475 documents processed, 10,388 `ok` and 87 `unsupported`, all 87 `.pdf`; no `error`, `empty`, `corrupt` or `absent` row; every extracted row carries version `2/min-main-200`; no `ok` row has a reason. The `fetched_since_start` column is taken from the report and cannot be recomputed now. The download has moved on since: when I queried, 3,190 fetched documents were awaiting extraction, among them 113 main 10-K and 337 main 10-Q documents.

## 9. Library entries that came up and are not in the decision log's tables

New in this re-review. Patterns: `commit-row-names-the-head`, `partial-run-cannot-set-green`, `identity-from-vcs-shippable-set`, `testmain-neutralises-ambient-state` (go), `test-scoped-global-override` (go), `deterministic-order-final-tiebreak` (go). Anti-patterns: `scope-limited-override-renders-as-pass`, `assertion-that-cannot-fail` (go), `test-mutates-process-global` (go), `test-accommodation-in-production-path` (go), `delete-rejected-records`.

The list in section 6 of the first review still applies; none of its entries has been added to the decision log's tables.

## Builder response

R1 to R4 are fixed as below. Nothing else was changed, `scripts/fetch_filings.py` was not edited, and `scripts/extract_text.py` was not run. `python3 -m unittest discover -s tests`: 39 tests, `OK`.

- **R1.** The docstring of `record()` now says what a failed move or a failed commit leaves (rows rolled back, files already moved stay moved, the next run redoes them) and why the commit must not come first. New test `test_failed_move_part_way_through_a_batch_is_repaired_by_the_next_run`: `os.replace` fails on the second of three files, the rows are asserted rolled back, and the next run must leave every row matching its file. On a scratch copy with `db.commit()` moved before the moves, this test fails and the other 38 pass. A failing commit is not injected separately; the same test covers the order.
- **R2.** `html_to_text` raises `UnclosedElement` when the last `<!--` has no `-->` or `--!>` after it, or the last `<![CDATA[` has no `]]>` after it, and `extract_one` records that as `error`. New tests `test_unclosed_comment_or_cdata_is_refused_not_truncated`, `test_closed_comments_and_cdata_are_not_refused` and `test_unclosed_comment_is_error_not_a_short_ok`; with the check removed on a scratch copy, the first and third fail. `PARSER_VERSION` is now `"3"`, because the outcome of such a document changes, so the next run redoes every document. A read-only scan of the 16,220 `.htm` raw files stored at the time found none that the new check refuses.
- **R3.** Each form in `fetched_main_by_form` now carries `filings_in_catalog`, `filings_in_snapshot` (filings with at least one document fetched at run start) and `filings_without_main_document` (filings with a fetched document and no main document under D29). The verdict rule is unchanged. New test `test_report_counts_filings_covered_and_filings_with_no_main_document`.
- **R4.** A run stopped by a bug or a database error now exits 3, prints the traceback, and writes a report with `"verdict": "aborted"`, the exception class and message, and the whole-table counts if the database can still be read. Exit 1 now means only that a form is below the threshold. New test `test_stopped_run_exits_3_and_reports_what_stopped_it`; `test_main_without_a_root_cannot_reach_the_real_data` now expects exit 3 where it expected the exception.

Seen while fixing R2 and left alone, as outside the four findings: a start tag that is never closed (`<div class='x` running to the end of the file) also drops the rest of the document with no error.
