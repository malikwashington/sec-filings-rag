---
id: review-01-extract-text-review3
title: Third review of handoff 01 (text extraction), fixes R1 to R4 only
status: complete
date: 2026-11-22
depends_on:
  - 01-extract-text-rereview.md
  - 01-extract-text.md
  - ../handoffs/01-extract-text.md
  - ../handoffs/review-against-libraries.md
  - ../decision-log.md
---

# Review 3 of 01: the fixes for R1 to R4

Scope: the four findings R1 to R4 of `01-extract-text-rereview.md` and whatever their fixes changed. Reviewed as they stood at these SHA-256 values: `scripts/extract_text.py` `032810f7…bef4` (510 lines), `scripts/filing_text.py` `c2c0090a…2fcb` (210 lines), `tests/test_extract_text.py` `277574e3…2189` (693 lines). I wrote none of the code and neither earlier review. The builder's reply at the end of the re-review was read as a list of claims; nothing below rests on it.

The findings that D34 leaves standing (N5, N3, A4 in part, A7 in part) were not re-examined. None of the four fixes touches them.

Library links point into `~/Documents/Projects/pattern library/` and resolve only on this machine.

## 1. Verdict

**Accept with advisories.** No blocking finding.

- 39 of 39 tests pass.
- R1, R2, R3 and R4 are each resolved.
- The R1 ordering test and the R2 tests each go red when their fix is removed (section 4).
- The new refusal rule was run against every stored `.htm.gz` file, not a sample: 20,748 files from 186 company folders, 0 refused, so 0 wrongly refused (section 5).
- Four new advisory findings (T1 to T4) and three notes with no library entry (P1 to P3).

## 2. Checks run

| # | Command | Result |
|---|---|---|
| 1 | `python3 -m unittest discover -s tests -v` from the repository root (Python 3.14.8) | `Ran 39 tests in 4.157s`, `OK`. `ls data/reports` showed the same four files before and after; `git status --short` unchanged (` M docs/decision-log.md`, `?? docs/handoffs/`, `?? docs/reviews/`, `?? scripts/extract_text.py`, `?? scripts/filing_text.py`, `?? tests/`). |
| 2 | Removal runs. `scripts/` and `tests/` copied five times into the scratch directory (`m0` to `m4`), one fix removed per copy by `mutate.py`, then `python3 -B -m unittest discover -s tests` in each copy | `m0` (unchanged): 39 of 39. The others are in section 4. |
| 3 | `python3 -B probe_html.py <repo>/scripts`: 35 synthetic inputs through the repository's `html_to_text`, each also through a bare `HTMLParser` to see what the parser does with no check | Section 5, first table. |
| 4 | `python3 -B scan_real.py marker`: `_unclosed_marker` on every stored `.htm.gz`, gunzipped in memory | 20,572 files, 186 company folders: 0 refused. 19,359 files hold at least one `<!--` (89,027 comments in all); 0 hold `<![CDATA[`. |
| 5 | `python3 -B scan_real.py full 8`, then `python3 -B scan_real.py full 100000`: the repository's `decode` and `html_to_text` on a seeded sample of up to 8 files per company folder, then on every file | Sample: 1,485 files from 186 folders, 1,485 converted, 0 refused, 0 `AssertionError`. All files: 20,748 converted, 0 refused, 0 `AssertionError`, 0 unreadable, 0 with empty output. |
| 6 | `python3 -B scan_pending.py`: for every stored `.htm.gz`, whether the parser still holds unparsed markup after the last byte (the case in T3). Calibrated first on a synthetic unclosed tag, which it detects | 21,413 files: 0 with any unparsed remainder, 0 ending inside a dropped element. |
| 7 | `python3 -B probe_report.py`: `main()` on temporary catalogs in a child process, for the cases in T1, T2 and P1 | Section 6. |

The file counts in checks 4 to 6 differ because the download was adding files while they ran.

Scratch files: `/private/tmp/claude-501/-Users-malik-Desktop-jobs-eliza-corpus/f8ccceeb-31ff-4432-a255-e394ee147cb4/scratchpad/review3/` (`mutate.py`, `probe_html.py`, `scan_real.py`, `scan_pending.py`, `probe_report.py`, `driver.py`, copies `m0` to `m4`).

Not run:

- `python3 scripts/extract_text.py`: forbidden by the brief, and it writes under `data/`.
- No query of `data/catalog.sqlite`. The brief allowed reading the raw files only. So the three new report counts (R3) were checked on temporary catalogs, not against the real one, and no figure for how many real filings T2 affects is given.
- `.txt` raw files (38) were not scanned: they do not pass through the converter.
- A failing `commit()` was not injected again. The re-review reproduced it (its check 6); the order it depends on is the one mutation `m1` reverses.
- No linter or type checker: the project declares none.

## 3. R1 to R4

| # | Asked for | State | Lines that show it |
|---|---|---|---|
| R1 | The docstring on `record()` states what can happen; a test pins the order of rename and commit | **resolved** | `extract_text.py:231-237`: "If a move fails part-way through the batch, or the commit fails, the rows are rolled back but the files already moved stay moved: new text beside a row that still describes the old text. Such a row is not current, which is why it was being redone, so the next run redoes it. Do not commit before moving: a failed move would then leave a current row over an old file, and the skip rule would never come back to it." This matches the code at `:259-266` (`os.replace(job.temp_file, job.text_file)` in the loop, then `db.commit()`, `except BaseException: db.rollback()`), and the claim "not current" holds because `extract()` builds a job only for a row that fails `CURRENT_OK` (`:290-291`). Test `tests/test_extract_text.py:369-408`: `os.replace` raises on the second of three files (`:386-390`); `:397` asserts all three rows are unchanged, `:398` that the first file already holds new text, `:403` `self.assertEqual(self.catalog.run()["processed"], 3)`, `:407` that each row's hash equals its file's. Red when the order is reversed (section 4). |
| R2 | An unclosed `<!--` or `<![CDATA[` is refused, not recorded `ok` | **resolved** | `filing_text.py:46-53`: `start = markup.rfind("<!--")`, `if start != -1 and markup.find("-->", start + 2) == -1 and markup.find("--!>", start + 4) == -1: return "<!--"`, and the same for `<![CDATA[` and `]]>`. `:192-193`: `if marker := _unclosed_marker(markup): raise UnclosedElement(f"{marker} is never closed")`, before any parsing. `extract_text.py:184` turns it into an `error` row. `PARSER_VERSION = "3"` (`filing_text.py:14`), so stored documents are redone. Tests `:179-184` (both markers refused), `:186-189` (closed forms kept), `:243-249` (`("error", "UnclosedElement: <!-- is never closed")`). Red without the check (section 4). Checked against the stored filings in section 5. |
| R3 | Per form: filings covered by the snapshot out of filings catalogued; filings with no main document under D29 | **resolved** | `extract_text.py:388-399`: every form starts with `"filings_in_catalog": 0, "filings_in_snapshot": 0, "filings_without_main_document": 0`; `:394-395` counts every row of `filings`; `:396-397` counts distinct accessions in `run.snapshot`; `:382-386` counts filings with a fetched document `AND NOT EXISTS (SELECT 1 FROM main_documents m WHERE m.accession = f.accession)`. The note in the report says how to read them (`:429-430`). The verdict rule is unchanged (`:412-416`). Test `:627-646` asserts `(5, 2, 1, 1)` for 10-K and `(1, 1, 0)` for 10-Q. Red when the no-main count is dropped (`m4`). Two gaps in what these counts cover are T2. |
| R4 | A crash exits with its own code, distinct from "a form is below the threshold" | **resolved** for the path R4 named | `extract_text.py:477-484`: `except Exception as failure:`, `traceback.print_exc()`, `report = aborted_report(root, failure)`; `:460-461` `"verdict": "aborted"`, `"error": f"{type(failure).__name__}: {failure}"`; `:506` `return {"pass": 0, "fail": 1, "not_evaluated": 2, "aborted": 3}[report["verdict"]]`. Module docstring `:27-29` states the four codes. Tests `:410-419` (bug in a real worker: code 3, verdict `aborted`, error starts `TypeError: `, six documents counted) and `:682-689` (no database: code 3). Red when `aborted` maps to 1 (`m3`). One other crash still exits 1: T1. |

## 4. Does each new test fail without its fix?

Whole suite on a scratch copy with one change. The unchanged copy `m0` passed 39 of 39.

| Copy | Fix removed | Result | Tests that went red |
|---|---|---|---|
| `m1` | R1 order: `db.commit()` moved above the loop of `os.replace` in `record()` | **red**, 1 failure, 38 pass | `test_failed_move_part_way_through_a_batch_is_repaired_by_the_next_run`, at `:397` (the rows were committed, so they no longer equal `before`). The assertion at `:403` would also fail: the committed rows are current and the next run would process 0. |
| `m2` | R2: the two lines `filing_text.py:192-193` deleted | **red**, 3 failures | `test_unclosed_comment_or_cdata_is_refused_not_truncated` (both sub-cases, `<!--` and `<![CDATA[`), `test_unclosed_comment_is_error_not_a_short_ok` |
| `m3` | R4: `"aborted": 3` changed to `"aborted": 1` | red, 2 failures | `test_stopped_run_exits_3_and_reports_what_stopped_it`, `test_main_without_a_root_cannot_reach_the_real_data` |
| `m4` | R3: the assignment at `:399` replaced by `pass` | red, 1 failure | `test_report_counts_filings_covered_and_filings_with_no_main_document` |

## 5. Can the new refusal reject a well-formed document?

### Synthetic inputs (check 3)

"Parser alone" is what a bare `HTMLParser` collects as text, which shows whether anything would have been lost without the check.

| Input | Converter | Parser alone | Judgement |
|---|---|---|---|
| `<!-- note -->`, two comments in a row, a comment containing a second `<!--`, `<!---->`, `<!-->`, `<!--->`, `<!-- x --!>` | accepted, `'a\nb\n'` | nothing lost | correct |
| Conditional comment, hidden: `<!--[if lt IE 9]>…<![endif]-->` | accepted, content dropped as a comment | same | correct |
| Conditional comment, revealed: `<![if !IE]><p>shown</p><![endif]>` and `<!--[if !IE]><!--><p>shown</p><!--<![endif]-->` | accepted, `shown` kept | same | correct |
| `<![CDATA[ hidden ]]>`, `<![CDATA[ x > y ]]>`, CDATA inside `<svg>` | accepted | nothing after it lost | correct |
| `<script><!--` … `//--></script>`, `<style><!-- … --></style>`, `<script>//<![CDATA[ … //]]></script>` | accepted | nothing lost | correct |
| `<script>var s='<!--';</script>` followed later by any comment | accepted | nothing lost | correct |
| `&lt;!--` in text | accepted, shown as text | nothing lost | correct |
| Unclosed `<!--` (five variants, among them `-->` only before it, `<!---` at the end, `-- >` with a space) | refused | rest of the document lost | correct refusal |
| Unclosed `<![CDATA[`, with and without a later `>` | refused | rest lost | correct refusal |
| `<script>var s='<!--';</script><p>b</p>`, nothing closing after it | **refused** | nothing lost | **wrong refusal** (T4) |
| `<style><!-- p{color:red}</style><p>b</p>`, no `-->` | **refused** | nothing lost | **wrong refusal** (T4) |
| `<a title='<!--'>x</a><p>b</p>`, last in the document | **refused** | nothing lost | **wrong refusal** (T4) |
| `<script>var s='<![CDATA[';</script><p>b</p>` | **refused** | nothing lost | **wrong refusal** (T4) |
| `<div class='x <p>lost</p>` (a start tag that never ends) | accepted, `'a\n'` | rest lost | loss not refused (T3; older than these fixes) |

No input was found where a comment or CDATA section swallows text and the check lets it through. The reasoning holds in general: if the last `<!--` has a `-->` after it, every earlier `<!--` has that same `-->` after it too, so no comment the parser opens can run to the end.

So the rule can refuse a well-formed document in one narrow shape: the last `<!--` or `<![CDATA[` in the file sits inside a script, a style block or an attribute value, and no closing marker follows anywhere. The docstring says so for the script case (`filing_text.py:42-44`: "a last "<!--" inside a script, with no "-->" after it, is refused too").

### Stored filings (checks 4 to 6)

| Measure | Files | Company folders | Refused | Wrongly refused |
|---|---|---|---|---|
| Seeded sample, up to 8 per folder, full converter | 1,485 | 186 | 0 | 0 |
| Every stored `.htm.gz`, full converter | 20,748 | 186 | 0 | 0 |
| Every stored `.htm.gz`, marker check only | 20,572 | 186 | 0 | 0 |

No file was refused, so there was no raw HTML to inspect near a cause. 19,359 of the files contain comments (89,027 in all) and every one of them is closed; none contains a CDATA section. R2's loss is therefore not present in the stored filings, and neither is the false refusal of T4.

## 6. Findings

### Blocking

None.

### Advisory

| # | File and line | Library entry | Kind | What the code does | Smallest change that clears it |
|---|---|---|---|---|---|
| T1 | `scripts/extract_text.py:488-493` (`except OSError as e:`, `if report["verdict"] != "aborted": raise`) with the docstring at `:27-29` | [structured-run-report](<../../../../Documents/Projects/pattern library/patterns/structured-run-report.md>); [two-meanings-one-name](<../../../../Documents/Projects/pattern library/anti-patterns/two-meanings-one-name.md>) (risk, as in R4) | pattern partly applied | When the report file cannot be written after a run that was not aborted, the `OSError` leaves `main` uncaught. Check 7: with `data/reports` unwritable and every form passing, the process exits **1** with a traceback, the code the docstring gives to "a form is below the threshold". The extraction has been committed by then. This is the remainder of R4 on a second path; the path R4 named is fixed. | Treat it like the aborted case: print the report and the reason it was not written, and return 3. |
| T2 | `scripts/extract_text.py:382-386` and `:396-399` | [declare-loss-beside-value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>); [assert-denominator-not-outcome](<../../../../Documents/Projects/pattern library/patterns/assert-denominator-not-outcome.md>) | pattern partly applied | Two gaps in the new counts. (a) `main_documents` is built from all document rows, fetched or not, so a filing whose D29 main document is catalogued but `failed` or `pending`, with an exhibit already fetched, is in `filings_in_snapshot`, is not in `filings_without_main_document` and is not in `fetched_main_at_start`. Check 7: such a 10-K gives `"filings_in_snapshot": 2, "filings_without_main_document": 0, "fetched_main_at_start": 1`, verdict `pass`, exit 0. It can be found only by subtraction. (b) `filings_in_snapshot` is as of the start of the run, while `filings_without_main_document` is read after it over all fetched documents, so the two are not counts of the same set. R3 as written is met; this is what it leaves. | Add `filings_with_main_not_fetched` per form, and restrict both counts to accessions in `run.snapshot` (or name the later one as read at the end). |
| T3 | `scripts/filing_text.py:171-174` (`finish()` checks `self.dropping` only) | [silent-truncation](<../../../../Documents/Projects/pattern library/anti-patterns/silent-truncation.md>) | anti-pattern, latent; not introduced by these fixes | `html_to_text("<p>a</p><div class='x <p>lost</p>")` returns `'a\n'`: a start tag that never ends takes the rest of the document with it and the result would be recorded `ok`. The builder reported this and left it. It is the same loss as R2 by a third route, and it is not among the findings D34 records as standing. Check 6 looked for it in all 21,413 stored files and found none. | In `finish()`, before `self.close()`, raise `UnclosedElement` when `self.rawdata` still holds a `<`. Add the case to the test at `tests/test_extract_text.py:179`. Or record it in the decision log as standing. |
| T4 | `scripts/filing_text.py:46-53` | none for the refusal itself; the countering pattern [declare-loss-beside-value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>) is applied | no anti-pattern | Four well-formed inputs are refused (section 5): a last `<!--` or `<![CDATA[` inside a script, a style block or an attribute value with no closing marker after it. Not rated blocking: the outcome is a recorded `error` with its reason, not lost or altered text; a refused main document counts against its form in the gate, so it cannot pass unseen; and 0 of 20,748 stored files are affected. The docstring names the script case only. | Name style blocks and attribute values in the docstring at `:42-44`, and add one test that pins the script case as refused, so a later change to the rule is a decision and not an accident. |

### No entry

- **P1.** `scripts/extract_text.py:494-496`: when an aborted run cannot write its report, `report not written: …` goes to standard error and the next line still prints `report: <path>` for a file that does not exist (check 7). The exit code is 3, which is right.
- **P2.** `argparse` exits 2 on a bad argument (check 7), the code the docstring gives to "a form had no fetched main document to measure". It is the usual convention and no report is written, but a caller that reads only the exit code cannot tell the two apart.
- **P3.** `test_closed_comments_and_cdata_are_not_refused` (`tests/test_extract_text.py:186-189`) covers plain comments, the short forms and CDATA. Conditional comments and a `<!--` inside a script were checked here by probe only (section 5); no test holds them.

## 7. Patterns the fixes apply correctly

| Entry | Where | What was checked |
|---|---|---|
| [pin-bug-then-fix](<../../../../Documents/Projects/pattern library/patterns/pin-bug-then-fix.md>) | tests `:179-184`, `:243-249`, `:369-408`, `:410-419`, `:627-646` | Each of R1 to R4 has a named test, and each test is red without its fix (section 4). |
| [fault-injection-suite](<../../../../Documents/Projects/pattern library/patterns/fault-injection-suite.md>); [persist-intent-before-destroy](<../../../../Documents/Projects/pattern library/patterns/persist-intent-before-destroy.md>) ("give [the repair path] a test that kills the process between the steps") | tests `:384-408` | The failure is injected between two moves of one batch, and the repair by the next run is asserted row by row. |
| [commit-row-names-the-head](<../../../../Documents/Projects/pattern library/patterns/commit-row-names-the-head.md>) | `extract_text.py:259-263`, docstring `:231-237` | Files move before the commit, so a row never claims text its file does not hold; the docstring now states the window that remains. |
| [silent-truncation](<../../../../Documents/Projects/pattern library/anti-patterns/silent-truncation.md>) (countered for comments and CDATA) | `filing_text.py:46-53`, `:192-193` | The loss becomes an `error` row with a reason. See T3 for the route still open. |
| [known-answer-calibration](<../../../../Documents/Projects/pattern library/patterns/known-answer-calibration.md>) | tests `:186-189`; `:44-53` | The refusal is tested in both directions: unclosed refused, closed kept with exact output. `EXPECTED` is keyed by version `"3"`. |
| [partial-run-cannot-set-green](<../../../../Documents/Projects/pattern library/patterns/partial-run-cannot-set-green.md>); [declare-loss-beside-value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>) | `extract_text.py:388-399`, `:427-430` | The pass now carries, per form, how much of the catalog it covers. The verdict rule stays as D30 states it. See T2. |
| [structured-run-report](<../../../../Documents/Projects/pattern library/patterns/structured-run-report.md>) | `extract_text.py:448-467`, `:477-484` | A stopped run leaves a report with its own verdict, the error and the table's counts. See T1. |
| [unevaluated-is-not-pass](<../../../../Documents/Projects/pattern library/patterns/unevaluated-is-not-pass.md>) | `extract_text.py:506` | Four outcomes, four exit codes; `aborted` is not folded into `fail`. |
| [assertion-that-cannot-fail](<../../../../Documents/Projects/pattern library/anti-patterns/assertion-that-cannot-fail.md>) (`languages: [go]`; the idea, "break the code once and watch for red", holds outside Go) | section 4 | Checked and not present for the new tests: four breaks, four red. |

Checked and not present in the changed lines: [fail-open-verification](<../../../../Documents/Projects/pattern library/anti-patterns/fail-open-verification.md>) (the new check errs towards refusal, and `aborted_report` reports `documents_by_status: null` when the database cannot be read instead of zeros, `:457-458`); [blanket-except-defaults-all-keys](<../../../../Documents/Projects/pattern library/anti-patterns/blanket-except-defaults-all-keys.md>) (`except Exception` at `:479` prints the traceback, records the class and message and exits 3; nothing is defaulted); [negative-from-unvalidated-probe](<../../../../Documents/Projects/pattern library/anti-patterns/negative-from-unvalidated-probe.md>) (applies to this review's own scans: each "0 found" in checks 4 to 6 comes from a detector first shown to fire on a synthetic positive).

## 8. Handoff conformance

Only the requirements the four fixes touch. The rest stand as the re-review recorded them.

| # | Requirement | State | Line that shows it |
|---|---|---|---|
| Build 6 | Six statuses; `error` carries class and message | met | `extract_text.py:184-186`; test `:248-249` `("error", "UnclosedElement: <!-- is never closed")` |
| Build 7 | Skip only on `ok`, same version, same raw hash | met | `PARSER_VERSION = "3"` (`filing_text.py:14`) makes every stored document non-current, so the new rule reaches them on the next run |
| Build 8 | A bug or database error stops the run, non-zero | met | `extract_text.py:479-484`, `:506`: exit 3. The run still stops; nothing is retried |
| Build 10 | Run report; printed; non-zero exit below threshold with got and needed | met | `:486-506`; the three new counts are additions to `fetched_main_by_form` |
| Build 11 | Tests with `unittest`; no `data/`, no network | met | Check 1; the six new tests use `Catalog` under `tempfile.TemporaryDirectory()` |
| Done 1 | Unit tests pass | met | Check 1: 39 tests, `OK` |
| Done 2 | The script has run on the documents fetched so far and written a report | **not met for this version** | The newest report, `extract_text-20261122T181402Z.json`, was written by parser version 2. Nothing has been extracted under version 3. This is expected, since the run was withheld for review, and it is the next step, not a defect in the code. |

## 9. Library entries that came up and are not in the decision log's tables

Patterns: `structured-run-report`, `partial-run-cannot-set-green`, `commit-row-names-the-head`, `persist-intent-before-destroy`. Anti-patterns: `assertion-that-cannot-fail` (go), `blanket-except-defaults-all-keys`. The first four and `assertion-that-cannot-fail` were already listed by the re-review and are still not in the tables.
