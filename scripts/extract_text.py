"""Turn each fetched raw document into plain text, once per parser version.

Reads `documents` rows with status 'fetched', checks each raw file against
its recorded SHA-256, converts it and writes data/text/<cik>/<accession>/
<filename>.txt. Every document gets a text_status:

    ok           text written
    empty        no text, or a main document under MIN_MAIN_CHARS
    corrupt      raw file does not gunzip or does not match its recorded hash
    absent       raw file is missing
    unsupported  not .htm, .html or .txt
    error        the document could not be read or parsed

Only an `ok` row describes usable text. A document that was ok and is now
corrupt, absent or error keeps its last good text file, and the text_path,
text_sha256, text_chars and parser_version of that file, because the raw
bytes that would replace it could not be read.

A document is skipped only when it is ok at the current extraction version
and was extracted from the raw SHA-256 the catalog records now. Everything
else is redone on every run.

Writes a run report to data/reports/. The gate is decision D30: for each
form, the share of main documents that are ok, among the documents already
fetched when the run started, must reach MIN_OK_SHARE.

Exit code: 0 every form passed, 1 a form is below the threshold, 2 a form
had no fetched main document to measure, 3 the run stopped on a bug or a
database error (the report then has the verdict "aborted" and the error).

Usage: python3 scripts/extract_text.py [--workers N]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import traceback
import zlib
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import filing_text
from filing_text import PARSER_VERSION, UnclosedElement, decode, html_to_text

ROOT = Path(__file__).resolve().parent.parent

# A main document shorter than this is a stub or a failed conversion. The
# shortest main documents in the catalog are SEC letters closing a review; of
# the 76 fetched by 2026-11-22 the shortest was 911 characters.
MIN_MAIN_CHARS = 200

# D30: each form must reach this share on its own, so that one form failing
# throughout cannot hide in a pooled figure.
MIN_OK_SHARE = 0.98

# fetch_filings.py holds the write lock for a whole batch of downloads, which
# can last several minutes, so waiting 60 seconds for it is not enough.
DB_TIMEOUT_S = 900
# Each write may wait that long, so results are written in few, large batches.
WRITE_BATCH = 2000

FORMS = ("10-K", "10-Q", "8-K", "UPLOAD", "CORRESP")

# text_raw_sha256 is the raw hash the text was extracted from. Comparing it
# with documents.sha256 is how a re-downloaded document is noticed.
COLUMNS = {
    "text_status": "TEXT",
    "text_reason": "TEXT",
    "text_path": "TEXT",
    "text_sha256": "TEXT",
    "text_chars": "INTEGER",
    "parser_version": "TEXT",
    "text_raw_sha256": "TEXT",
}

# Outcomes reached without reading verified raw bytes. They say nothing about
# the content, so the text of an earlier good extraction is kept.
KEEPS_LAST_TEXT = frozenset({"corrupt", "absent", "error"})

CURRENT_OK = "d.text_status IS 'ok' AND d.parser_version IS ? AND d.text_raw_sha256 IS d.sha256"

# D29: the main document of a filing is its lowest-sequence HTML or text
# document whose type is the filing's form; for an SEC staff letter (UPLOAD)
# it is the text extract. documents.is_main is not used: it also flags PDF
# copies and both halves of each letter.
MAIN_DOCUMENTS = """
WITH main_documents AS (
    SELECT accession, filename FROM (
        SELECT d.accession, d.filename, ROW_NUMBER() OVER (
                   PARTITION BY d.accession
                   ORDER BY d.sequence IS NULL, d.sequence, d.filename) AS position
        FROM documents d JOIN filings f USING (accession)
        WHERE (lower(d.filename) LIKE '%.htm' OR lower(d.filename) LIKE '%.html'
               OR lower(d.filename) LIKE '%.txt')
          AND (d.doc_type IN (f.form, f.form || '/A')
               OR (f.form = 'UPLOAD' AND d.doc_type = 'TEXT-EXTRACT'))
    ) WHERE position = 1
)
"""
FETCHED = """
FROM documents d JOIN filings f USING (accession)
LEFT JOIN main_documents m ON m.accession = d.accession AND m.filename = d.filename
WHERE d.status = 'fetched'
"""


def extraction_version() -> str:
    """The value stored in documents.parser_version.

    MIN_MAIN_CHARS is part of it because it decides between ok and empty:
    raising it must redo the main documents already recorded as ok.
    """
    return f"{PARSER_VERSION}/min-main-{MIN_MAIN_CHARS}"


class Job(NamedTuple):
    accession: str
    filename: str
    is_main: int
    raw_file: str | None    # absolute
    sha256: str | None      # of the uncompressed raw bytes, as the catalog records it
    text_file: str          # absolute
    temp_file: str          # absolute; where the worker leaves the text


class Outcome(NamedTuple):
    accession: str
    filename: str
    status: str
    reason: str | None
    text_sha256: str | None = None
    chars: int | None = None


class Run(NamedTuple):
    counts: dict
    snapshot_utc: str
    snapshot: frozenset     # (accession, filename) of every document fetched at the start


def extract_one(job: Job) -> Outcome:
    """Convert one document and leave its text in job.temp_file. Runs in a worker process.

    The text file itself is not touched: record() moves the temporary file
    into place together with the row that describes it.

    Only failures that belong to the document become an outcome. Anything
    else, a bug included, propagates and stops the run.
    """
    def outcome(status: str, reason: str | None = None, **kw) -> Outcome:
        return Outcome(job.accession, job.filename, status, reason, **kw)

    if job.raw_file is None:
        return outcome("absent", "no raw_path recorded")
    try:
        with gzip.open(job.raw_file) as f:
            raw = f.read()
    except FileNotFoundError:
        return outcome("absent", "raw file not found")
    except (gzip.BadGzipFile, EOFError, zlib.error) as e:
        return outcome("corrupt", f"gunzip failed: {type(e).__name__}: {e}")
    except OSError as e:
        return outcome("error", f"{type(e).__name__}: {e}")

    digest = hashlib.sha256(raw).hexdigest()
    if digest != job.sha256:
        return outcome("corrupt", f"raw sha256 is {digest}, catalog records {job.sha256}")

    extension = Path(job.filename).suffix.lower()
    if extension not in (".htm", ".html", ".txt"):
        return outcome("unsupported", extension or "no extension")
    text, replaced = decode(raw)
    if extension != ".txt":
        try:
            text = html_to_text(text)
        except (AssertionError, UnclosedElement) as e:
            # AssertionError is how html.parser reports a declaration it cannot read.
            return outcome("error", f"{type(e).__name__}: {e}")

    chars = len(text)
    visible = len(text.strip())
    if visible == 0 or (job.is_main and visible < MIN_MAIN_CHARS):
        minimum = MIN_MAIN_CHARS if job.is_main else 1
        return outcome("empty", f"{visible} characters, minimum {minimum}", chars=chars)

    data = text.encode("utf-8")
    temporary = Path(job.temp_file)
    temporary.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(temporary, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    reason = f"{replaced} bytes not in Windows-1252 replaced" if replaced else None
    return outcome("ok", reason, text_sha256=hashlib.sha256(data).hexdigest(), chars=chars)


def ensure_columns(db: sqlite3.Connection) -> None:
    present = {row[1] for row in db.execute("PRAGMA table_info(documents)").fetchall()}
    for name, kind in COLUMNS.items():
        if name not in present:
            db.execute(f"ALTER TABLE documents ADD COLUMN {name} {kind}")
    db.commit()


def text_path(cik: int, accession: str, filename: str) -> str:
    """Path of a document's text file, relative to the project root."""
    return f"data/text/{cik}/{accession}/{filename}.txt"


def record(db: sqlite3.Connection, outcomes: list[Outcome],
           jobs: dict[tuple, tuple[Job, int]]) -> None:
    """Store a batch of outcomes: rows and text files change together.

    The rows are written first, inside the transaction, because waiting for
    the downloader's lock is the step most likely to fail; a failure there
    leaves the old rows beside the old files. The new text files are then
    moved into place and the transaction committed.

    A file move and a commit cannot be one step. If a move fails part-way
    through the batch, or the commit fails, the rows are rolled back but the
    files already moved stay moved: new text beside a row that still
    describes the old text. Such a row is not current, which is why it was
    being redone, so the next run redoes it. Do not commit before moving: a
    failed move would then leave a current row over an old file, and the skip
    rule would never come back to it.
    """
    version = extraction_version()
    full, status_only = [], []
    for o in outcomes:
        job, cik = jobs[o.accession, o.filename]
        if o.status in KEEPS_LAST_TEXT:
            status_only.append((o.status, o.reason, o.accession, o.filename))
            continue
        ok = o.status == "ok"
        full.append((o.status, o.reason,
                     text_path(cik, o.accession, o.filename) if ok else None,
                     o.text_sha256, o.chars, version,
                     job.sha256 if ok else None, o.accession, o.filename))
    try:
        db.executemany(
            "UPDATE documents SET text_status=?, text_reason=?, text_path=?, text_sha256=?, "
            "text_chars=?, parser_version=?, text_raw_sha256=? WHERE accession=? AND filename=?",
            full)
        db.executemany(
            "UPDATE documents SET text_status=?, text_reason=? WHERE accession=? AND filename=?",
            status_only)
        for o in outcomes:
            if o.status == "ok":
                job = jobs[o.accession, o.filename][0]
                os.replace(job.temp_file, job.text_file)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    # After the commit, so a crash here leaves a stray file and not a row
    # pointing at a file that is gone.
    for o in outcomes:
        if o.status not in KEEPS_LAST_TEXT and o.status != "ok":
            Path(jobs[o.accession, o.filename][0].text_file).unlink(missing_ok=True)


def extract(db: sqlite3.Connection, root: Path, workers: int) -> Run:
    """Extract every fetched document that is not current.

    On a fatal error the outcomes already received are stored before the
    error is raised again, and no temporary file is left behind.
    """
    version = extraction_version()
    snapshot_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # fetchall() everywhere: an open cursor holds a read lock, and the
    # downloader cannot commit while one is held.
    fetched = db.execute(
        f"{MAIN_DOCUMENTS} SELECT d.accession, d.filename, f.cik, m.filename IS NOT NULL, "
        f"d.raw_path, d.sha256, {CURRENT_OK} {FETCHED} ORDER BY d.accession, d.filename",
        (version,)).fetchall()
    jobs = {}
    for accession, filename, cik, is_main, raw_path, sha256, current in fetched:
        if current:
            continue
        target = root / text_path(cik, accession, filename)
        job = Job(accession, filename, is_main,
                  str(root / raw_path) if raw_path else None, sha256,
                  str(target), f"{target}.{os.getpid()}.tmp")
        jobs[accession, filename] = (job, cik)

    by_status: dict[str, int] = {}
    pending: list[Outcome] = []
    done = 0
    pool = ProcessPoolExecutor(workers)
    try:
        for outcome in pool.map(extract_one, [job for job, _ in jobs.values()], chunksize=8):
            by_status[outcome.status] = by_status.get(outcome.status, 0) + 1
            pending.append(outcome)
            if len(pending) >= WRITE_BATCH:
                batch, pending = pending, []
                record(db, batch, jobs)
                done += len(batch)
                print(f"{done}/{len(jobs)} documents", flush=True)
        batch, pending = pending, []
        record(db, batch, jobs)
    except BaseException as failure:
        # Stops queued work and waits for documents in flight, which may
        # still be writing temporary files.
        pool.shutdown(cancel_futures=True)
        try:
            if pending and not isinstance(failure, sqlite3.Error):
                record(db, pending, jobs)
        finally:
            for job, _ in jobs.values():
                Path(job.temp_file).unlink(missing_ok=True)
        raise
    pool.shutdown()
    counts = {
        "fetched_documents": len(fetched),
        "skipped_as_current": len(fetched) - len(jobs),
        "processed": len(jobs),
        "by_status": dict(sorted(by_status.items())),
    }
    return Run(counts, snapshot_utc, frozenset((row[0], row[1]) for row in fetched))


def source_fingerprint() -> dict:
    """Which code produced a report: the commit, and the hash of each source file.

    The file hashes are what identify the code while it is uncommitted.
    """
    here = Path(__file__).resolve().parent
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True,
            check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    files = (Path(__file__), Path(filing_text.__file__))
    return {"git_head": revision,
            "sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}


def documents_by_status(db: sqlite3.Connection) -> dict:
    whole = db.execute(
        "SELECT CASE WHEN d.status != 'fetched' THEN 'not_fetched' "
        "WHEN d.text_status IS NULL THEN 'awaiting_extraction' "
        f"WHEN d.text_status = 'ok' AND NOT ({CURRENT_OK}) THEN 'stale' "
        "ELSE d.text_status END AS state, COUNT(*) FROM documents d GROUP BY state ORDER BY state",
        (extraction_version(),)).fetchall()
    return dict(whole)


def build_report(db: sqlite3.Connection, run: Run) -> dict:
    """Counts over the whole `documents` table, read after the run, and the D30 gate.

    The gate covers the main documents (D29) that were fetched when the run
    started. Main documents the downloader fetched since then are counted
    per form as fetched_since_start and are outside the gate.

    A pass says nothing about filings not yet downloaded, so each form also
    states how many of its catalogued filings the snapshot holds a document
    of, and how many filings with a fetched document have no main document
    under D29 and so appear in no other count.
    """
    version = extraction_version()
    unsupported = db.execute(
        "SELECT text_reason, COUNT(*) FROM documents WHERE status='fetched' "
        "AND text_status='unsupported' GROUP BY text_reason ORDER BY text_reason").fetchall()
    main_rows = db.execute(
        f"{MAIN_DOCUMENTS} SELECT d.accession, d.filename, f.form, {CURRENT_OK} {FETCHED} "
        "AND m.filename IS NOT NULL", (version,)).fetchall()

    form_of = dict(db.execute("SELECT accession, form FROM filings").fetchall())
    without_main = dict(db.execute(
        f"{MAIN_DOCUMENTS} SELECT f.form, COUNT(*) FROM filings f "
        "WHERE EXISTS (SELECT 1 FROM documents d WHERE d.accession = f.accession "
        "AND d.status = 'fetched') AND NOT EXISTS (SELECT 1 FROM main_documents m "
        "WHERE m.accession = f.accession) GROUP BY f.form").fetchall())

    def new_counts() -> dict:
        return {"filings_in_catalog": 0, "filings_in_snapshot": 0,
                "filings_without_main_document": 0,
                "fetched_main_at_start": 0, "ok": 0, "fetched_since_start": 0}

    forms = {form: new_counts() for form in FORMS}
    for form in form_of.values():
        forms.setdefault(form, new_counts())["filings_in_catalog"] += 1
    for accession in {accession for accession, _ in run.snapshot}:
        forms[form_of[accession]]["filings_in_snapshot"] += 1
    for form, count in without_main.items():
        forms[form]["filings_without_main_document"] = count
    for accession, filename, form, ok in main_rows:
        counts = forms[form]
        if (accession, filename) in run.snapshot:
            counts["fetched_main_at_start"] += 1
            counts["ok"] += ok
        else:
            counts["fetched_since_start"] += 1
    for counts in forms.values():
        total = counts["fetched_main_at_start"]
        counts["got"] = round(counts["ok"] / total, 4) if total else None
        counts["needed"] = MIN_OK_SHARE
        # Compared as counts, so rounding `got` for display cannot pass a form.
        counts["verdict"] = ("not_evaluated" if not total
                             else "pass" if counts["ok"] >= MIN_OK_SHARE * total else "fail")
    verdicts = {counts["verdict"] for counts in forms.values()}
    verdict = ("fail" if "fail" in verdicts
               else "not_evaluated" if "not_evaluated" in verdicts else "pass")
    return {
        "verdict": verdict,
        "parser_version": PARSER_VERSION,
        "min_main_chars": MIN_MAIN_CHARS,
        "recorded_version": version,
        "source": source_fingerprint(),
        "snapshot": {
            "taken_utc": run.snapshot_utc,
            "fetched_documents": len(run.snapshot),
            "fetched_main_documents": sum(f["fetched_main_at_start"] for f in forms.values()),
            "note": "The gate covers main documents fetched by this time. Main documents "
                    "fetched later are counted as fetched_since_start and are outside it. "
                    "filings_in_snapshot of filings_in_catalog is how much of each form "
                    "the verdict covers.",
        },
        "documents_by_status": documents_by_status(db),
        "unsupported_by_extension": dict(unsupported),
        "this_run": run.counts,
        "fetched_main_by_form": forms,
    }


def run_and_report(root: Path, workers: int) -> dict:
    db = sqlite3.connect(root / "data" / "catalog.sqlite", timeout=DB_TIMEOUT_S)
    try:
        ensure_columns(db)
        return build_report(db, extract(db, root, workers))
    finally:
        db.close()


def aborted_report(root: Path, failure: Exception) -> dict:
    """Report for a run that stopped on an error: what stopped it, and the
    table's counts afterwards if the database can still be read."""
    try:
        db = sqlite3.connect(root / "data" / "catalog.sqlite", timeout=DB_TIMEOUT_S)
        try:
            counts = documents_by_status(db)
        finally:
            db.close()
    except sqlite3.Error:
        counts = None
    return {
        "verdict": "aborted",
        "error": f"{type(failure).__name__}: {failure}",
        "parser_version": PARSER_VERSION,
        "min_main_chars": MIN_MAIN_CHARS,
        "recorded_version": extraction_version(),
        "source": source_fingerprint(),
        "documents_by_status": counts,
    }


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    args = ap.parse_args(argv)
    # Read at call time so the tests can point ROOT away from the real data.
    root = ROOT if root is None else root

    try:
        report = run_and_report(root, args.workers)
    except Exception as failure:
        # The run still stops here. Catching is only so that a stopped run
        # has its own exit code and leaves a report: by now some outcomes may
        # have been stored, and exit code 1 means a form missed the threshold.
        traceback.print_exc()
        report = aborted_report(root, failure)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = root / "data" / "reports" / f"extract_text-{stamp}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + "\n")
    except OSError as e:
        if report["verdict"] != "aborted":
            raise
        print(f"report not written: {type(e).__name__}: {e}", file=sys.stderr)
    print(json.dumps(report, indent=2))
    print(f"report: {path}")

    for form, counts in report.get("fetched_main_by_form", {}).items():
        if counts["verdict"] == "fail":
            print(f"FAILED: {form}: {counts['ok']}/{counts['fetched_main_at_start']} fetched "
                  f"main documents are ok, got {counts['got']:.2%}, needed {MIN_OK_SHARE:.0%}",
                  file=sys.stderr)
        elif counts["verdict"] == "not_evaluated":
            print(f"NOT EVALUATED: {form}: no fetched main document, got nothing, "
                  f"needed {MIN_OK_SHARE:.0%}", file=sys.stderr)
    return {"pass": 0, "fail": 1, "not_evaluated": 2, "aborted": 3}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
