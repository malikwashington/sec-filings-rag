---
id: review-01-extract-text
title: Review of handoff 01 (text extraction) against the pattern and anti-pattern libraries
status: complete
date: 2026-11-22
depends_on:
  - ../handoffs/01-extract-text.md
  - ../handoffs/review-against-libraries.md
  - ../decision-log.md
---

# Review 01: text extraction

Reviewed: `scripts/extract_text.py` (289 lines), `scripts/filing_text.py` (163 lines) and `tests/test_extract_text.py` (292 lines), all untracked. The only tracked change is `docs/decision-log.md` (rows D26 to D28 added, Q18 removed), which contains no code. `fetch_filings.py`, `build_catalog.py` and `section_filings.py` were read for context only.

Library links point into `~/Documents/Projects/pattern library/` and resolve only on this machine.

## 1. Verdict

**Changes required.** Two blocking findings, nine advisory, and five notes with no library entry.

The code meets ten of the eleven Build requirements outright, all 16 tests pass, and most of the anti-patterns the decision log lists for parsing are countered and tested. The two blockers are narrow:

1. A run that stops on a fatal error during a re-extraction leaves text files replaced while their rows still describe the old text (reproduced).
2. The exit-code gate leaves out documents fetched during the run, which the handoff's wording does not allow. One stored run report shows the exit code differing because of it.

## 2. Checks run

| # | Command | Result |
|---|---|---|
| 1 | `python3 -m unittest discover -s tests -v` (Python 3.14.8) | `Ran 16 tests in 1.569s`, `OK`. Three `ResourceWarning: unclosed database` lines were printed (note N1). Before running it I read the test file: every test builds its catalog under `tempfile.TemporaryDirectory()` (line 91) and passes that root to `extract()` or `main()`. |
| 2 | `git status --short` and `git diff HEAD` | ` M docs/decision-log.md`, `?? docs/handoffs/`, `?? scripts/extract_text.py`, `?? scripts/filing_text.py`, `?? tests/`. |
| 3 | `grep -n "HTMLParser\|html.parser\|re.sub(r\"<\|unescape" scripts/section_filings.py scripts/build_catalog.py scripts/fetch_filings.py` | No second HTML-to-text converter. `build_catalog.py:120` and `fetch_filings.py:124,129` strip tags from index-page table cells with a regex. Those are baseline and are not filing conversion. |
| 4 | In-memory calls to `html_to_text` and `decode` with malformed input (`python3 -B -c ...` from `scripts/`, nothing written) | Unclosed `<ix:header>`, `<script>` or `<style>` in the body: everything after it is dropped, output `'kept\n'`, no error (finding A1). `<td>a</td><td>b</td>` outside a row gives `'ab'` (note N2). Three malformed declarations raised nothing (note N3). |
| 5 | A probe script in the session scratchpad, run in a temporary directory with the `fork` start method: five documents extracted, then re-extracted under a patched `PARSER_VERSION` with a converter that raises `TypeError` on the fifth | The `TypeError` reached the parent, so requirement 8 holds through the pool. Afterwards four rows read `ok`, version `1`, with a `text_sha256` that no longer matched the file on disk, which held the new text (finding B1). |
| 6 | `ls data/reports` and a read of the three report files | Three reports exist (17:50:47Z, 17:54:01Z, 17:54:23Z). Latest: 6,061 fetched documents, 5,998 `ok`, 63 `unsupported`, ok share 1,353 of 1,415 = 0.9562 against 0.90. |
| 7 | One read-only query on the catalog (`sqlite3.connect("file:data/catalog.sqlite?mode=ro", uri=True)`, `fetchall()` then close) | Every non-`ok` document is a `.pdf`: 6 main 10-K, 18 main 10-Q, 38 main UPLOAD, 1 8-K exhibit. No `ok` row has a `text_reason`. Shortest `ok` main document by form: 10-K 8,625, 10-Q 57,831, 8-K 2,625, CORRESP 1,155, UPLOAD 912 characters. Filings in the catalog: 1,506 10-K, 4,430 10-Q, 18,933 8-K, 669 CORRESP, 801 UPLOAD. |
| 8 | A read-only scan of the 8,095 stored `.htm` raw files, counting opening and closing tags for `ix:header`, `script`, `style` and `head` | No file has more openings than closings. The path in A1 is not triggered by anything stored so far. |

Not run:

- `python3 scripts/extract_text.py`: it writes under `data/`, and the download is in progress.
- No linter or type checker: the project declares none and the handoff allows the standard library only.
- The converter was not run over stored filings, so its output on real documents was not compared with anything. Check 8 is a byte-level proxy, not a parse.
- The handoff's rule that comments follow the `documenting-code` skill was not audited line by line.

## 3. Findings

### Blocking

| # | File and line | Library entry | Kind | What the code does | Smallest change that clears it |
|---|---|---|---|---|---|
| B1 | `scripts/extract_text.py:140` `os.replace(temporary, target)`, with `:200-211` (`for outcome in pool.map(...)` ... `finally: pool.shutdown(cancel_futures=True)`) | [partial-apply-then-die](<../../../../Documents/Projects/pattern library/anti-patterns/partial-apply-then-die.md>); counter [fatal-vs-per-item-errors](<../../../../Documents/Projects/pattern library/patterns/fatal-vs-per-item-errors.md>) ("save progress before stopping") | anti-pattern | Each worker replaces the text file at once. The row is updated later by the parent, in batches of 2,000. When any document raises a bug, or a database write fails, the run stops as requirement 8 asks, but outcomes already computed are dropped: up to 1,999 in `pending`, plus every document sharing a chunk of 8 with the failing one. On a re-extraction (new parser version or new raw hash) those rows still say `ok` at the old version with the old `text_sha256`, while the file holds new text. No report is written on that path. Reproduced in check 5. The next run repairs it, because the skip rule reads the row, but until then row and file disagree and nothing lists which. | Move the rename out of the worker: the worker writes the `.tmp` file and returns its path, and `record()` renames each file in the same step that commits its rows. A fatal error then leaves old files beside old rows. Also call `record(db, pending, jobs)` before re-raising. |
| B2 | `scripts/extract_text.py:241` `extracted = sum(f["fetched_main"] - f["awaiting_extraction"] for f in forms.values())` and `:281` `if share["got"] < MIN_OK_SHARE:` | Handoff requirement 10; [unevaluated-is-not-pass](<../../../../Documents/Projects/pattern library/patterns/unevaluated-is-not-pass.md>) (R4) | handoff requirement not met as written | The handoff says to exit non-zero when "the share of `ok` among fetched main documents" is below the threshold. The code divides by fetched main documents minus those fetched after the run chose its input. The exclusion is deliberate, stated in the docstring at `:221-226`, and the excluded count is in the report. It still changes the exit code: the report of 17:54:01Z has 1,415 fetched main documents, 150 awaiting and 1,203 `ok`. The code computed 1,203 / 1,265 = 0.951 and exited 0. The handoff's share is 1,203 / 1,415 = 0.850, which is below 0.90. | Either count awaiting documents in the denominator as the handoff says, or keep the code and record the deviation in the decision log with its reason (D26 allows a finding to stand when recorded). If it stays, exit with a distinct code when `awaiting_extraction > 0`, so a pass on partial coverage is not the same exit as a pass on all of it. |

### Advisory

| # | File and line | Library entry | Kind | What the code does | Smallest change that clears it |
|---|---|---|---|---|---|
| A1 | `scripts/filing_text.py:72-73` `if tag in DROPPED: self.dropping, self.drop_depth = tag, 1`, and `finish()` at `:130-137`, which never looks at `self.dropping` | [silent-truncation](<../../../../Documents/Projects/pattern library/anti-patterns/silent-truncation.md>) | anti-pattern, latent | An `ix:header`, `script` or `style` that is never closed drops the rest of the document. The text that comes back is short, and a non-main document is recorded `ok`. Only the unclosed `head` case is handled (`:68-70`). Rated advisory, not blocking, because it was reproduced only on synthetic input and no stored file can trigger it (check 8: 0 of 8,095). | In `finish()`, if `self.dropping` is still set, raise a named exception that `extract_one` records as `error` with the tag name. Add one test. |
| A2 | `scripts/extract_text.py:47-50` (`MIN_OK_SHARE = 0.90` and its comment) and `:241-242` | [systematic-vs-individual-error](<../../../../Documents/Projects/pattern library/patterns/systematic-vs-individual-error.md>); [coverage-ratio-guard-before-write](<../../../../Documents/Projects/pattern library/patterns/coverage-ratio-guard-before-write.md>); [vacuous-pass-on-empty-input](<../../../../Documents/Projects/pattern library/anti-patterns/vacuous-pass-on-empty-input.md>) | pattern not applied | One threshold covers all forms and was set low to absorb PDF copies that the downloader marks as main documents. All 62 non-`ok` main documents today are such PDFs (check 7). The slack this leaves is larger than a whole form. Projected to the full catalog (about 27,300 main documents, about 990 of them PDFs), every one of the 1,506 10-K documents could fail and the share would be about 0.909, so the run would exit 0. The comment at `:47-49` names only UPLOAD; 10-K and 10-Q filings carry main PDFs too (6 and 18 so far). | Apply the threshold to each form in `FORMS`, not only to the total. Leave `unsupported` `.pdf` main documents out of each denominator and report their count beside it, so the threshold can go back up. Correct the comment. |
| A3 | `scripts/extract_text.py:243-254` (report body) and `:276-285` (both failures `return 1`) | [structured-run-report](<../../../../Documents/Projects/pattern library/patterns/structured-run-report.md>); [fingerprint-once-per-run](<../../../../Documents/Projects/pattern library/patterns/fingerprint-once-per-run.md>); [empty-diff-not-pass](<../../../../Documents/Projects/pattern library/patterns/empty-diff-not-pass.md>) | pattern partly applied | The report has `got` and `needed` but no verdict field, so a reader must redo the comparison to know whether the run passed. It has no count by reason, so "63 unsupported" cannot be told from "6 annual reports have no text" without a database query (it took check 7 to find out). It records the parser version but not `MIN_MAIN_CHARS` or the code revision. "Nothing to measure" and "below threshold" share exit code 1. | Add `"verdict": "pass" | "fail" | "not_evaluated"`, `"min_main_chars"`, the git revision, and a count by `(text_status, text_reason)` for `unsupported` at least. Use exit code 2 for not evaluated. |
| A4 | `scripts/filing_text.py:3-5` ("any change to the output of this module needs a new version") with `:11` `PARSER_VERSION = "1"`; `scripts/extract_text.py:45` `MIN_MAIN_CHARS = 200` and `:72` `CURRENT_OK` | [input-fingerprint-skip-cache](<../../../../Documents/Projects/pattern library/patterns/input-fingerprint-skip-cache.md>); see also [prose-only-enforcement](<../../../../Documents/Projects/pattern library/anti-patterns/prose-only-enforcement.md>) | pattern partly applied | The skip key is parser version plus raw hash, as the handoff asks. Two inputs of the outcome are outside it. The version is bumped by hand and nothing fails when converter output changes without a bump. `MIN_MAIN_CHARS` and the `.txt` and extension handling live in `extract_text.py`, which the docstring's rule does not cover; raising the minimum leaves short main documents `ok`. The anti-pattern is not judged present, because the docstring states a rule and does not claim it is enforced. | In the test, key the expected fixture text by version (`EXPECTED = {"1": ...}` and compare with `EXPECTED[PARSER_VERSION]`), so a changed output fails until a new version is added. Extend the docstring rule to `extract_one` and `MIN_MAIN_CHARS`, or store the minimum in the `parser_version` value. |
| A5 | `tests/test_extract_text.py:162-173` (`extract_text.extract_one(job)` called in the test process) | [seam-untested-ends-tested](<../../../../Documents/Projects/pattern library/anti-patterns/seam-untested-ends-tested.md>); [fault-injection-suite](<../../../../Documents/Projects/pattern library/patterns/fault-injection-suite.md>) | pattern not applied | The test proves `extract_one` re-raises a `TypeError`. No test proves the exception crosses the process pool, stops `extract()` and leaves no row, which is the behaviour requirement 8 names. Check 5 shows it does. Also untested: a truncated gzip (`EOFError`), the `OSError` to `error` branch, and a database error stopping the run. `mock.patch` does not reach workers under the default `spawn` start method, which is why the probe used `fork`. | One test that drives `extract()` with a job the worker cannot handle and asserts the exception and the unchanged row. One test with a gzip file cut short. |
| A6 | `scripts/extract_text.py:172-175` `if o.status != "ok": Path(...).unlink(missing_ok=True)` | [never-erase-merge](<../../../../Documents/Projects/pattern library/patterns/never-erase-merge.md>); [absent-vs-corrupt-store](<../../../../Documents/Projects/pattern library/patterns/absent-vs-corrupt-store.md>) ("quarantine instead of healing") | pattern not applied | When a document that was `ok` is re-extracted and its raw file is now missing, corrupt or unreadable, the last good text file is deleted and its hash and path are cleared. In the corrupt and absent cases that text is the only local copy of the content. | Delete the old text only when the new outcome came from verified raw bytes (`empty`, `unsupported`). For `corrupt`, `absent` and `error`, leave the file and keep its path, or rename it aside. |
| A7 | `scripts/extract_text.py:138-140` `temporary.write_bytes(data)` then `os.replace(temporary, target)` | [crash-safe-directory-commit](<../../../../Documents/Projects/pattern library/patterns/crash-safe-directory-commit.md>); [unapplied-integrity-checks](<../../../../Documents/Projects/pattern library/anti-patterns/unapplied-integrity-checks.md>) (risk) | pattern partly applied | Temp file and rename are there. There is no `fsync` before the rename, and a write that fails leaves the `.tmp` file behind. `text_sha256` is stored, and the skip rule (by the handoff's design) never compares it with the file, so a text file deleted or damaged after extraction is not noticed by this script. | Remove the temp file in a `finally` when the rename did not happen. State in the next handoff that every reader of `data/text/` verifies `text_sha256` before use. |
| A8 | `scripts/extract_text.py:257` `def main(argv: list[str] | None = None, root: Path = ROOT) -> int:` | [opt-in-test-isolation](<../../../../Documents/Projects/pattern library/anti-patterns/opt-in-test-isolation.md>) (risk) | risk | Tests stay out of `data/` only because each one passes `root=`. A later test that calls `main([])` would write to the live catalog. No current test does. | In the test module, fail fast if the real root is used, for example a `setUpModule` that patches `extract_text.ROOT` and makes `main` read it at call time (`root: Path | None = None`). |
| A9 | `scripts/extract_text.py:168-170` `UPDATE documents SET text_status=?, ...` | [write-once-row-appended-status](<../../../../Documents/Projects/pattern library/patterns/write-once-row-appended-status.md>) | pattern not applied, by handoff design | Each run overwrites the document's extraction status in place, so the history of a document (was `ok`, became `corrupt`) exists only as totals in the run reports. The handoff prescribes status columns on `documents`, so this is a finding about the handoff, not the code. | No code change. Record in the decision log that the pattern, listed there for the download step, was not adopted for extraction, and why. |

### No entry

Findings with no library entry behind them.

- **N1.** `tests/test_extract_text.py:244`, `:281`, `:288` reconnect with `self.catalog.db = sqlite3.connect(...)` after `main()`, but the cleanup registered at `:94` (`self.addCleanup(self.catalog.db.close)`) is bound to the first connection. The new ones are never closed, which is the source of the `ResourceWarning: unclosed database` lines in check 1. At `:281` and `:288` the reconnect has no other purpose.
- **N2.** `scripts/filing_text.py:90-92`: a `td` or `th` outside any row is ignored (`if self.in_row(): self.end_cell()`), so `<td>a</td><td>b</td>` becomes `ab` with no separator. Two adjacent figures would be joined into one number.
- **N3.** `scripts/extract_text.py:125-127` catches `AssertionError` from the parser. I could not make Python 3.14.8 raise one with three malformed declarations (check 4), though `_markupbase.py` still has the raise sites. The branch is exercised only through a mock (`tests/test_extract_text.py:171-173`). A failed `assert` added to the converter later would also be recorded as a document error and not stop the run.
- **N4.** `scripts/filing_text.py:160`: a UTF-8 byte-order mark is kept as the first character of the text.
- **N5.** `scripts/filing_text.py:50-56`: empty cells are removed entirely, which is one reading of "runs of empty cells are collapsed". A header row (`2024 | 2023`) therefore has fewer cells than its data rows (`Net sales | $ | 391,035 | $ | 383,285`), and a value can no longer be matched to its column by position. Relevant to lesson L3 in the decision log.

Outside this handoff, in baseline code: `fetch_filings.py:130` marks PDF copies of 10-K and 10-Q filings and the PDF of every SEC letter as main documents. That is what finding A2's threshold was lowered to absorb.

## 4. Patterns the code applies correctly

| Entry | Where | What was checked |
|---|---|---|
| [absent-vs-corrupt-store](<../../../../Documents/Projects/pattern library/patterns/absent-vs-corrupt-store.md>) | `extract_text.py:102-116`; test `:116-131` | No path, missing file, failed gunzip and hash mismatch are separate outcomes with separate reasons. |
| [unapplied-integrity-checks](<../../../../Documents/Projects/pattern library/anti-patterns/unapplied-integrity-checks.md>) (countered) | `extract_text.py:114-116` | The raw SHA-256 is checked on every document before parsing, with no flag to turn it off. |
| [input-fingerprint-skip-cache](<../../../../Documents/Projects/pattern library/patterns/input-fingerprint-skip-cache.md>), [verdict-bound-to-exact-content](<../../../../Documents/Projects/pattern library/patterns/verdict-bound-to-exact-content.md>) | `extract_text.py:72`, `:166-167`; tests `:177-211` | Skip needs `ok`, the current version and the same raw hash. The hash stored is the one the job was read with, not one re-read at write time. |
| [exists-check-as-freshness](<../../../../Documents/Projects/pattern library/anti-patterns/exists-check-as-freshness.md>) (countered) | `extract_text.py:183-187`; tests `:183-187`, `:213-219` | The output file is never consulted. A marker written into the file survives a skipped run and is overwritten by a redo. |
| [fatal-vs-per-item-errors](<../../../../Documents/Projects/pattern library/patterns/fatal-vs-per-item-errors.md>), [fail-open-verification](<../../../../Documents/Projects/pattern library/anti-patterns/fail-open-verification.md>) (countered) | `extract_text.py:104-112`, `:123-127` | Only named, document-scoped exceptions become rows. There is no blanket `except`. Check 5 confirmed a `TypeError` in a worker stops the run. See B1 for what the stop leaves behind. |
| [two-meanings-one-name](<../../../../Documents/Projects/pattern library/anti-patterns/two-meanings-one-name.md>) (countered) | `extract_text.py:7-12`, `:99-133` | Six statuses, each with a reason, replace the single `failed` the decision log recorded. |
| [batch-scoped-check-blinded-by-skip](<../../../../Documents/Projects/pattern library/anti-patterns/batch-scoped-check-blinded-by-skip.md>) (countered) | `extract_text.py:227-237` | Report counts and the gate are computed over the whole table after the run, not over this run's rows. |
| [declare-loss-beside-value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>) | `extract_text.py:141`, `:228-231`, `:238`; `filing_text.py:153-163` | Replaced bytes are counted and stored on the row. `awaiting_extraction`, `stale` and `not_fetched` are separate states. Forms with no documents are reported as zero, not left out. |
| [unevaluated-is-not-pass](<../../../../Documents/Projects/pattern library/patterns/unevaluated-is-not-pass.md>), [empty-diff-not-pass](<../../../../Documents/Projects/pattern library/patterns/empty-diff-not-pass.md>) | `extract_text.py:251`, `:277-280`; test `:283-288` | With nothing extracted the share is `None` and the run exits 1. See B2 and A3 for the two gaps. |
| [print-only-check-verdict](<../../../../Documents/Projects/pattern library/anti-patterns/print-only-check-verdict.md>) (countered) | `extract_text.py:269-285` | The report is written to a file before the gate decides, and the exit code carries the verdict. |
| [gating-counts-derived-not-typed](<../../../../Documents/Projects/pattern library/patterns/gating-counts-derived-not-typed.md>) | `extract_text.py:227-242` | Every gating number comes from SQL over the rows. No count is passed in. |
| [vacuous-pass-on-empty-input](<../../../../Documents/Projects/pattern library/anti-patterns/vacuous-pass-on-empty-input.md>) (countered in part) | `extract_text.py:129-133`; test `:133-146` | Zero visible characters, or a main document under 200, is `empty` and no file is written. One minimum for all forms is weak for a 10-K (see A2). |
| [assert-denominator-not-outcome](<../../../../Documents/Projects/pattern library/patterns/assert-denominator-not-outcome.md>) | `extract_text.py:212-217`; tests `:125`, `:180`, `:186` | `extract()` returns processed and skipped counts, and the tests assert them. |
| [known-answer-calibration](<../../../../Documents/Projects/pattern library/patterns/known-answer-calibration.md>) | tests `:23-47`, `:98-99` | The converter is pinned to an exact expected text on a planted fixture. |
| [marker-value-diff-probe](<../../../../Documents/Projects/pattern library/patterns/marker-value-diff-probe.md>) | tests `:183-193` | A marker value shows whether the file was rewritten, checked in both directions. |
| [pin-bug-then-fix](<../../../../Documents/Projects/pattern library/patterns/pin-bug-then-fix.md>) | tests `:101-107` | Nested tables and an unclosed `head` each have a named case. |
| [process-randomized-hash-as-stable-id](<../../../../Documents/Projects/pattern library/anti-patterns/process-randomized-hash-as-stable-id.md>) (avoided) | `extract_text.py:114`, `:142`, `:186` | SHA-256 throughout, and the work list has an `ORDER BY`. |
| [persist-intent-before-destroy](<../../../../Documents/Projects/pattern library/patterns/persist-intent-before-destroy.md>) | `extract_text.py:171-175` | The row is committed with a null path before the old file is removed, so a crash between the two leaves a stray file and not a row pointing at nothing. |
| [identity-precondition-on-destructive-write](<../../../../Documents/Projects/pattern library/patterns/identity-precondition-on-destructive-write.md>) (in part) | `extract_text.py:167` | The raw hash the decision was made on travels with the write. If the downloader changed the hash meanwhile, the row is not current and is redone. |
| [exit-only-in-main](<../../../../Documents/Projects/pattern library/patterns/exit-only-in-main.md>) (`languages: [go]`) | `extract_text.py:257`, `:288-289` | The idea holds outside Go: `main` returns an int and only the `__main__` guard exits, which is what lets the tests assert the exit code. |
| [pure-parser-split-from-io](<../../../../Documents/Projects/pattern library/patterns/pure-parser-split-from-io.md>) (`languages: [go]`) | `filing_text.py:140-163` | The idea holds outside Go: `html_to_text` and `decode` take and return values and do no I/O, so the converter tests need no files. |
| [fixture-factory-not-shared-value](<../../../../Documents/Projects/pattern library/patterns/fixture-factory-not-shared-value.md>), [manual-temp-and-cleanup-in-tests](<../../../../Documents/Projects/pattern library/anti-patterns/manual-temp-and-cleanup-in-tests.md>) (both `languages: [go]`) | tests `:89-94` | The ideas hold outside Go: each test gets a fresh catalog in its own temporary directory, removed through `addCleanup`. See N1 for the one handle that escapes. |

Checked and not present: [duplicated-rules-drift](<../../../../Documents/Projects/pattern library/anti-patterns/duplicated-rules-drift.md>) (one converter, check 3; the tests reuse the downloader's own `SCHEMA` at `:61` in place of a copy), [tests-that-never-run](<../../../../Documents/Projects/pattern library/anti-patterns/tests-that-never-run.md>) (16 collected, 16 run), [read-path-that-writes](<../../../../Documents/Projects/pattern library/anti-patterns/read-path-that-writes.md>) (`build_report` only reads), [negative-from-unvalidated-probe](<../../../../Documents/Projects/pattern library/anti-patterns/negative-from-unvalidated-probe.md>) (no "not found" claim is made by this step).

## 5. Handoff conformance

### Build

| # | Requirement | State | Line that shows it |
|---|---|---|---|
| 1 | Input is rows with `status = 'fetched'` | met | `extract_text.py:186` `WHERE d.status='fetched' AND NOT (...)` |
| 2 | Hash check before parsing; `corrupt` and `absent` distinct | met | `:107-110`, `:114-116` |
| 3 | Standard-library HTML conversion; `.txt` as is; other extensions `unsupported` with the extension | met | `filing_text.py:9`, `:15`, `:61`, `:93-94`; `extract_text.py:118-124`. "Collapsed" is read as "removed" (N5). |
| 4 | One converter in one importable module | met | `extract_text.py:38` `from filing_text import PARSER_VERSION, decode, html_to_text`; check 3 |
| 5 | Output path, temp file and rename, columns added only if missing | met | `:153-155`, `:138-140`, `:146-149`. One column beyond the list, `text_raw_sha256`, which requirement 7 needs. |
| 6 | Six statuses; short main document is `empty`; `error` carries class and message | met | `:103-133`, `:45`, `:112`, `:127` |
| 7 | Skip only on `ok`, same parser version, same raw hash; never on file existence | met | `:72`, `:186`; tests `:177-219` |
| 8 | Bad document recorded and run continues; bug or database error stops the run; no bare `except Exception` | met | `:104-112`, `:123-127`; check 5. Not covered by the suite through the pool (A5). What the stop leaves behind is B1. |
| 9 | Process pool; database writes in the parent | met | `:198-200`, `:204`, `:208` |
| 10 | Run report with whole-table counts, this run's counts, per-form numbers; printed; non-zero exit below threshold with got and needed | **not met as written** | Report and print: `:243-254`, `:269-274`, met. Exit rule: `:241` leaves awaiting documents out of the denominator (B2). |
| 11 | Tests with `unittest`; the five named cases; no `data/`, no network | met | Fixture `:98-99`; corrupt and absent `:116-131`; empty `:133-146`; skip and redo `:177-196`; end to end `:236-266`; temporary root `:91`. |

Also from "Context you need": the database is opened with `timeout=DB_TIMEOUT_S` of 900 seconds (`:54`, `:262`), reads use `fetchall()` so no cursor stays open, and each write transaction is one `executemany` followed by `commit` (`:168-171`). The downloader's columns are not written.

### Done means

| # | Requirement | State | Evidence |
|---|---|---|---|
| 1 | Unit tests pass | met | Check 1: 16 tests, `OK`. |
| 2 | The script has run on the documents fetched so far and written a report | met | Check 6: three reports under `data/reports/`. |
| 3 | The builder's final message | not checkable | The message is not in the repository. |

## 6. Library entries that came up and are not in the decision log's tables

Patterns: `structured-run-report`, `fingerprint-once-per-run`, `crash-safe-directory-commit`, `persist-intent-before-destroy`, `never-erase-merge`, `empty-diff-not-pass`, `marker-value-diff-probe`, `identity-precondition-on-destructive-write`, `exit-only-in-main` (go), `pure-parser-split-from-io` (go), `fixture-factory-not-shared-value` (go).

Anti-patterns: `prose-only-enforcement`, `seam-untested-ends-tested`, `opt-in-test-isolation`, `duplicated-rules-drift`, `tests-that-never-run`, `read-path-that-writes`, `manual-temp-and-cleanup-in-tests` (go).

## Builder response

Fixed, each with a test in `tests/test_extract_text.py`: B1, B2 (as D30), A1, A2 (as D29 and D30), A3, A4, A5, A6, A8, the temp-file half of A7, N1, N2, N4. One line for each item that stands, in whole or in part:

- **B1, remainder.** A fatal error still writes no run report, and documents in the same pool chunk as the failing one are not stored; they are left as old row beside old file and redone on the next run.
- **A4, remainder.** `MIN_MAIN_CHARS` is now part of the stored version and the fixture's expected text is keyed by `PARSER_VERSION`, but a change to the `.txt` or extension handling in `extract_one` is still covered only by the docstring rule in `filing_text.py`.
- **A7, remainder.** The skip rule still does not compare `text_sha256` with the file, because the handoff defines the skip rule without it; the rule that every reader of `data/text/` verifies `text_sha256` belongs in the next handoff and is not written anywhere yet.
- **A9 stands.** Status is overwritten in place because the handoff prescribes status columns on `documents`; the decision-log entry the review asks for is Malik's to add and has not been added.
- **N3 stands.** `AssertionError` is still caught around the converter, because `_markupbase.py` raises it for declarations it cannot read and that failure belongs to the document; the converter itself contains no `assert`.
- **N5 stands.** Empty cells are still removed: collapsing a run to one empty cell would not restore column positions either, since spacer cells and `colspan` vary by row, and aligning values to columns is the sectioning and table work of a later handoff (D24, L3).
