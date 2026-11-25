---
id: handoff-01-extract-text
title: Text extraction from stored raw filings
status: building
date: 2026-11-22
depends_on:
  - ../decision-log.md
---

# Handoff 01: text extraction

## Context you need

- `docs/decision-log.md` is the decision record. Read D22, D23, D24, D26 and the sections "Design rules adopted from the harness" and "Library findings". Settled decisions are not re-opened; cite them.
- `scripts/fetch_filings.py` downloads every filing document to `data/raw/filings/<cik>/<accession>/<filename>.gz` and records it in the `documents` table of `data/catalog.sqlite`, with the SHA-256 of the uncompressed bytes. **It is running now, in the background, for several hours.** Do not stop it, do not edit it, and do not change the columns it writes. Open the database with a timeout of at least 60 seconds and keep write transactions short.
- `scripts/section_filings.py` is the old sectioner. It reads text files produced by an earlier approach. Leave it alone; it is replaced in a later handoff.

## Build

`scripts/extract_text.py`: turn each fetched raw document into plain text, once per parser version, with a record of what happened to every document.

1. **Input.** Rows of `documents` with `status = 'fetched'`.
2. **Integrity.** Gunzip the raw file and compare its SHA-256 with `documents.sha256` before parsing. A mismatch is recorded as `corrupt`, a missing raw file as `absent`. These are different outcomes.
3. **Conversion.** `.htm` and `.html` are converted with the standard-library HTML parser: block elements become line breaks, table cells are joined with ` | ` so a financial-statement row stays on one line, runs of empty cells are collapsed, and `script`, `style`, `head` and `ix:header` content is dropped. `.txt` is decoded as is. Any other extension is `unsupported`, with the extension as the reason.
4. **One converter.** The HTML-to-text function lives in one importable module (suggest `scripts/filing_text.py`). Nothing else may carry its own copy.
5. **Output.** `data/text/<cik>/<accession>/<filename>.txt`, written to a temporary file and renamed. Add columns to `documents` for: extraction status, reason, text path, text SHA-256, character count, parser version. Use `ALTER TABLE ... ADD COLUMN` only if the column is missing. `documents.text_path` already exists.
6. **Statuses.** `ok`, `empty`, `corrupt`, `absent`, `unsupported`, `error`. A main document (`is_main = 1`) whose text is under a declared minimum length is `empty`, not `ok`. `error` carries the exception class and message.
7. **Skip rule.** Skip a document only when its status is `ok`, its recorded parser version equals the current `PARSER_VERSION` constant, and its raw SHA-256 is unchanged. Existence of the output file is not a reason to skip.
8. **Error scope.** One bad document is recorded and the run continues. A programming error (`TypeError`, `AttributeError`, `NameError`, `KeyError`) or a database error stops the run with a non-zero exit. Do not use a bare `except Exception` that turns a bug into a row.
9. **Speed.** Conversion is CPU-bound and there will be about 100,000 documents; use a process pool. Database writes stay in the parent process.
10. **Run report.** Write `data/reports/extract_text-<UTC timestamp>.json` containing: parser version, counts by status over the **whole** `documents` table (not only this run's rows), counts for this run, and for each form (10-K, 10-Q, 8-K, UPLOAD, CORRESP) the number of fetched main documents and how many are `ok`. Print the same summary. Exit non-zero if the share of `ok` among fetched main documents is below a declared threshold constant, and state got and needed.
11. **Tests.** `tests/test_extract_text.py` using `unittest` from the standard library (no new dependencies). At minimum:
    - a small HTML fixture with a table and an `ix:header` block converts to the exact expected text;
    - a raw file whose hash does not match is `corrupt`; a missing one is `absent`;
    - a near-empty main document is `empty`;
    - a document already `ok` at the current parser version is skipped, and is redone when the version changes;
    - one end-to-end test on a temporary database and directory: a `documents` row goes in, a text file and a filled row come out, and the stored text hash matches the file.
    Tests must not touch `data/` or the network.

## Rules

- **Do not commit.** D26: code is committed only after its diff has been reviewed against the pattern and anti-pattern libraries. Leave your work uncommitted.
- Do not write anything under `~/Documents/Projects/pattern library/`.
- Comments and docstrings follow the `documenting-code` skill: say why, give provenance, no banners, no restating the code.
- Python standard library only. Python 3.14 is at `python3`.
- Stay inside this handoff. If something outside it looks wrong, write it in your report; do not fix it.

## Done means

1. `python3 -m unittest discover -s tests -v` passes.
2. `python3 scripts/extract_text.py` has run against the documents fetched so far and written a run report.
3. Your final message states: the files you created, the test result, the numbers from the run report, anything you could not verify, and anything outside this handoff that you think is wrong. Then stop and wait.
