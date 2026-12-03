"""Rewrite a pin table's page digests from raw-file SHA-256 to canonical SHA-256.

Pins once held the SHA-256 of the page file as downloaded. The SEC adds a
script tag to every download that changes over time, so a page fetched again
never matched. check_extraction now pins check_extraction.page_digest, the
SHA-256 of the page without that tag. This script moves an existing table to
that digest without reading any page again through the page reader: reading
digests and counts are kept as they are.

For each pinned filing it reads the local page named by the catalog and
sorts the row into one of these:
  rekeyed       the file is the pinned file (raw SHA-256 equal); the row gets
                its canonical digest
  unchanged     the file is the pinned file and has no tag to leave out, so
                both digests are the same
  already       the row already holds the page's canonical digest
  differs       neither digest matches: the local page is not the page that
                was pinned
  missing       the catalog does not list the filing or the file is absent

The table is written only when no row differs or is missing, so the result
is every pinned filing confirmed against its page. Writing adds a line to the
pin log, as --pin does, so check_extraction.trusted_pins accepts the table.
The catalog and pages are opened read-only.

Usage:
    rekey_pins.py --audit DIR --catalog FILE --pages-root DIR --reason TEXT [--dry-run]
"""
import argparse
import gzip
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import check_extraction
import page_truth

MAIN_PAGES = (
    "SELECT d.accession, d.raw_path FROM documents d JOIN filings f USING (accession) "
    "WHERE d.is_main = 1 AND d.status = 'fetched' AND f.form IN ('10-K', '10-Q') "
    "AND lower(d.filename) LIKE '%.htm%'"
)


def page_paths(catalog: Path) -> dict[str, str]:
    with closing(sqlite3.connect(f"{catalog.resolve().as_uri()}?mode=ro", uri=True)) as db:
        return dict(db.execute(MAIN_PAGES).fetchall())


def sort_row(pin: dict, page: bytes | None) -> tuple[str, str]:
    """The row's status and the page digest it should hold."""
    if page is None:
        return "missing", pin["page_sha256"]
    canonical = check_extraction.page_digest(page)
    if hashlib.sha256(page).hexdigest() == pin["page_sha256"]:
        return ("unchanged" if canonical == pin["page_sha256"] else "rekeyed"), canonical
    if canonical == pin["page_sha256"]:
        return "already", canonical
    return "differs", pin["page_sha256"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--audit", type=Path, required=True, help="folder holding page_readings.jsonl and pins.jsonl")
    parser.add_argument("--catalog", type=Path, required=True, help="catalog naming each filing's page file")
    parser.add_argument("--pages-root", type=Path, required=True, help="folder the catalog's raw_path values are relative to")
    parser.add_argument("--reason", required=True, help="why the table is being rewritten, for the pin log")
    parser.add_argument("--dry-run", action="store_true", help="report the statuses and write nothing")
    args = parser.parse_args()

    check_extraction.PINS = args.audit / "page_readings.jsonl"
    check_extraction.PIN_LOG = args.audit / "pins.jsonl"
    try:
        pins, _ = check_extraction.trusted_pins()
    except check_extraction.PinsNotTrusted as refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 1
    paths = page_paths(args.catalog)

    statuses: dict[str, list[str]] = {}
    rows = {}
    for accession, pin in sorted(pins.items()):
        page = None
        if accession in paths and (args.pages_root / paths[accession]).is_file():
            page = gzip.decompress((args.pages_root / paths[accession]).read_bytes())
        status, digest = sort_row(pin, page)
        statuses.setdefault(status, []).append(accession)
        rows[accession] = dict(pin, page_sha256=digest)

    counts = Counter({status: len(accessions) for status, accessions in statuses.items()})
    report = {"filings": len(pins), **{s: counts[s] for s in ("rekeyed", "unchanged", "already", "differs", "missing")},
              "differs_first": statuses.get("differs", [])[:20], "missing_first": statuses.get("missing", [])[:20]}
    print(json.dumps(report, indent=1))
    if counts["differs"] or counts["missing"]:
        print("not written: every pinned filing must be confirmed against its page", file=sys.stderr)
        return 1
    if args.dry_run or not counts["rekeyed"]:
        print("nothing written" + (" (dry run)" if args.dry_run else ": no row changes"), file=sys.stderr)
        return 0

    table = "".join(json.dumps(rows[a], ensure_ascii=False, sort_keys=True) + "\n" for a in sorted(rows))
    check_extraction.PINS.write_text(table, encoding="utf-8")
    entry = {"when": datetime.now(UTC).isoformat(timespec="seconds"), **check_extraction.commit_state(),
             "reason": args.reason.strip(), "reader_version": page_truth.READER_VERSION, "filings": len(rows),
             "added": 0, "changed": counts["rekeyed"], "removed": 0, "page_digest": "canonical",
             "table_sha256": hashlib.sha256(table.encode("utf-8")).hexdigest()}
    check_extraction.append_line(check_extraction.PIN_LOG, entry)
    print(json.dumps(entry, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
