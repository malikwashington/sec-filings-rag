"""rekey_pins.py moves a pin table from raw-file digests to canonical page digests."""
import gzip
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO))
import check_extraction as ce  # noqa: E402
from tests.scripts.ingestion.check_extraction.test_check_extraction import PAGE  # noqa: E402

REKEY = REPO / "scripts" / "rekey_pins.py"


def tagged(page: bytes, path: str) -> bytes:
    tag = f'<script type="text/javascript"  src="/{path}"></script>'.encode()
    return page.replace(b"</body>", tag + b"</body>", 1)


DOWNLOAD = tagged(PAGE, "include/first/abc123")


class RekeyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.audit = self.root / "audit"
        self.audit.mkdir()
        rows = []
        with sqlite3.connect(self.root / "catalog.sqlite") as db:
            db.execute("CREATE TABLE filings (accession TEXT, form TEXT)")
            db.execute("CREATE TABLE documents (accession TEXT, filename TEXT, is_main INT, status TEXT, raw_path TEXT)")
            for accession in ("a", "b"):
                self.put_page(accession, DOWNLOAD)
                db.execute("INSERT INTO filings VALUES (?, '10-K')", (accession,))
                db.execute("INSERT INTO documents VALUES (?, 'x.htm', 1, 'fetched', ?)", (accession, f"{accession}.htm.gz"))
                # A row as pins were written before: the SHA-256 of the file as downloaded.
                rows.append(dict(ce.pin_row(accession, DOWNLOAD), page_sha256=hashlib.sha256(DOWNLOAD).hexdigest()))
        db.close()
        table = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)
        (self.audit / "page_readings.jsonl").write_text(table)
        log = {"when": "2026-11-27T00:00:00+00:00", "reason": "first", "reader_version": "1", "filings": 2,
               "table_sha256": hashlib.sha256(table.encode()).hexdigest()}
        (self.audit / "pins.jsonl").write_text(json.dumps(log) + "\n")
        self.rows_before = rows

    def put_page(self, accession, page):
        (self.root / f"{accession}.htm.gz").write_bytes(gzip.compress(page, mtime=0))

    def rekey(self, *extra):
        return subprocess.run([sys.executable, str(REKEY), "--audit", str(self.audit), "--catalog",
                               str(self.root / "catalog.sqlite"), "--pages-root", str(self.root),
                               "--reason", "canonical digests", *extra], capture_output=True, text=True, cwd=REPO)

    def audit_bytes(self):
        return {path.name: path.read_bytes() for path in self.audit.iterdir()}

    def rows(self):
        return [json.loads(line) for line in (self.audit / "page_readings.jsonl").read_text().splitlines()]

    def test_every_row_gets_its_canonical_digest_and_nothing_else_changes(self):
        result = self.rekey()
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.rows()
        self.assertEqual([row["page_sha256"] for row in after], [ce.page_digest(DOWNLOAD)] * 2)
        self.assertEqual([dict(row, page_sha256=None) for row in after],
                         [dict(row, page_sha256=None) for row in self.rows_before])
        log = json.loads((self.audit / "pins.jsonl").read_text().splitlines()[-1])
        self.assertEqual((log["changed"], log["filings"], log["page_digest"]), (2, 2, "canonical"))

    def test_the_rewritten_table_is_trusted_and_a_second_run_changes_nothing(self):
        self.assertEqual(self.rekey().returncode, 0)
        ce_pins, ce_log = ce.PINS, ce.PIN_LOG
        try:
            ce.PINS, ce.PIN_LOG = self.audit / "page_readings.jsonl", self.audit / "pins.jsonl"
            pins, _ = ce.trusted_pins()
        finally:
            ce.PINS, ce.PIN_LOG = ce_pins, ce_log
        self.assertEqual(sorted(pins), ["a", "b"])
        before = self.audit_bytes()
        result = self.rekey()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["already"], 2)
        self.assertEqual(self.audit_bytes(), before)

    def test_a_page_that_is_not_the_pinned_page_stops_the_rewrite(self):
        self.put_page("b", tagged(PAGE.replace(b"Results of operations", b"Results"), "include/first/abc123"))
        before = self.audit_bytes()
        result = self.rekey()
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual((report["rekeyed"], report["differs"], report["differs_first"]), (1, 1, ["b"]))
        self.assertEqual(self.audit_bytes(), before)

    def test_a_missing_page_stops_the_rewrite(self):
        (self.root / "a.htm.gz").unlink()
        before = self.audit_bytes()
        result = self.rekey()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["missing_first"], ["a"])
        self.assertEqual(self.audit_bytes(), before)

    def test_a_dry_run_reports_and_writes_nothing(self):
        before = self.audit_bytes()
        result = self.rekey("--dry-run")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["rekeyed"], 2)
        self.assertEqual(self.audit_bytes(), before)


if __name__ == "__main__":
    unittest.main()
