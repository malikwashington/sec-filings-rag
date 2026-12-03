"""Pins by canonical page digest, checks over part of the pinned scope, and --root.

Rebuild audit 2026-12-02, items G2, G3 and G6. The checker is run as a
program, as a rebuild runs it, against a folder laid out as --root expects.
"""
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
from filingqa import source_digest  # noqa: E402
from tests.scripts.ingestion.check_extraction.test_check_extraction import PAGE, faithful  # noqa: E402

CHECKER = REPO / "scripts" / "check_extraction.py"


def tagged(page: bytes, path: str) -> bytes:
    """The page as the SEC serves it: a script tag of its own just before </body>."""
    tag = f'<script type="text/javascript"  src="/{path}"></script>'.encode()
    return page.replace(b"</body>", tag + b"</body>", 1)


FIRST_DOWNLOAD = tagged(PAGE, "include/first/abc123")
SECOND_DOWNLOAD = tagged(PAGE, "include/second/xyz789")
# The same page with one word of its content changed, under the first tag.
CHANGED = tagged(PAGE.replace(b"Results of operations", b"Results of operation"), "include/first/abc123")


class PageDigest(unittest.TestCase):
    def test_the_pinned_page_digest_is_the_canonical_digest_of_source_digest(self):
        stripped, removed = source_digest.canonical(FIRST_DOWNLOAD)
        self.assertTrue(removed)
        self.assertEqual(ce.page_digest(FIRST_DOWNLOAD), hashlib.sha256(stripped).hexdigest())
        self.assertEqual(ce.pin_row("a", FIRST_DOWNLOAD)["page_sha256"], hashlib.sha256(stripped).hexdigest())

    def test_two_downloads_that_differ_only_in_the_injected_tag_have_one_digest(self):
        self.assertNotEqual(hashlib.sha256(FIRST_DOWNLOAD).digest(), hashlib.sha256(SECOND_DOWNLOAD).digest())
        self.assertEqual(ce.page_digest(FIRST_DOWNLOAD), ce.page_digest(SECOND_DOWNLOAD))
        self.assertEqual(ce.page_digest(FIRST_DOWNLOAD), ce.page_digest(PAGE))

    def test_a_page_differing_only_in_the_injected_tag_passes(self):
        pin = ce.pin_row("a", FIRST_DOWNLOAD)
        verdict = ce.check_filing(pin, SECOND_DOWNLOAD, faithful(SECOND_DOWNLOAD))
        self.assertEqual((verdict["pass"], verdict["differences"]), (True, []))

    def test_a_real_change_in_the_page_fails_as_page_changed(self):
        pin = ce.pin_row("a", FIRST_DOWNLOAD)
        verdict = ce.check_filing(pin, CHANGED, faithful(CHANGED))
        self.assertEqual((verdict["pass"], verdict["failure"]), (False, "page_changed"))


class RootedCorpus(unittest.TestCase):
    """A build folder: <root>/data/catalog.sqlite, pages under <root>/data/raw, pins in <root>/audit."""

    ACCESSIONS = ("a", "b", "c")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "build"
        (self.root / "data" / "raw").mkdir(parents=True)
        self.extractions = Path(folder.name) / "extractions"
        self.extractions.mkdir()
        with sqlite3.connect(self.root / "data" / "catalog.sqlite") as db:
            db.execute("CREATE TABLE filings (accession TEXT, form TEXT)")
            db.execute("CREATE TABLE documents (accession TEXT, filename TEXT, is_main INT, status TEXT, raw_path TEXT)")
            for accession in self.ACCESSIONS:
                self.put_page(accession, FIRST_DOWNLOAD)
                db.execute("INSERT INTO filings VALUES (?, '10-K')", (accession,))
                db.execute("INSERT INTO documents VALUES (?, 'x.htm', 1, 'fetched', ?)",
                           (accession, f"data/raw/{accession}.htm.gz"))
                (self.extractions / f"{accession}.json").write_text(json.dumps(faithful(FIRST_DOWNLOAD)))
        db.close()
        self.assertEqual(self.run_checker("--pin", "--reason", "first pin").returncode, 0)
        self.pins_before = self.audit_bytes()

    def put_page(self, accession, page):
        (self.root / "data" / "raw" / f"{accession}.htm.gz").write_bytes(gzip.compress(page, mtime=0))

    def run_checker(self, *argv):
        return subprocess.run([sys.executable, str(CHECKER), "--root", str(self.root), *argv],
                              capture_output=True, text=True, cwd=REPO)

    def check(self):
        return self.run_checker("--extractions", str(self.extractions))

    def audit_bytes(self):
        return {path.name: path.read_bytes() for path in (self.root / "audit").iterdir()}

    def last_run(self):
        lines = (self.root / "data" / "check_extraction" / "runs.jsonl").read_text().splitlines()
        return json.loads(lines[-1])

    def drop_from_catalog(self, accession):
        with sqlite3.connect(self.root / "data" / "catalog.sqlite") as db:
            db.execute("DELETE FROM documents WHERE accession = ?", (accession,))
        db.close()

    def test_pages_downloaded_again_with_new_tags_pass_against_the_old_pins(self):
        for accession in self.ACCESSIONS:
            self.put_page(accession, SECOND_DOWNLOAD)
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.last_run()["summary"]["passed"], 3)

    def test_a_page_whose_content_changed_fails_the_run(self):
        self.put_page("b", CHANGED)
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.last_run()["summary"]["failed"], {"page_changed": 1})

    def test_a_catalog_holding_part_of_the_pinned_scope_passes_without_repinning(self):
        self.drop_from_catalog("b")
        self.drop_from_catalog("c")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = self.last_run()["summary"]
        self.assertEqual((summary["filings"], summary["pinned_outside_scope"], summary["met"]), (1, 2, True))
        self.assertEqual(self.audit_bytes(), self.pins_before)

    def test_a_catalogued_filing_that_is_not_pinned_fails_the_run(self):
        self.put_page("d", FIRST_DOWNLOAD)
        with sqlite3.connect(self.root / "data" / "catalog.sqlite") as db:
            db.execute("INSERT INTO filings VALUES ('d', '10-Q')")
            db.execute("INSERT INTO documents VALUES ('d', 'x.htm', 1, 'fetched', 'data/raw/d.htm.gz')")
        db.close()
        (self.extractions / "d.json").write_text(json.dumps(faithful(FIRST_DOWNLOAD)))
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.last_run()["summary"]["failed"], {"not_pinned": 1})

    def test_a_check_writes_its_log_under_data_and_leaves_audit_as_it_was(self):
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.audit_bytes(), self.pins_before)
        self.assertEqual(sorted(p.name for p in (self.root / "audit").iterdir()), ["page_readings.jsonl", "pins.jsonl"])
        self.assertTrue((self.root / "data" / "check_extraction" / "runs.jsonl").is_file())

    def test_a_check_under_another_root_leaves_the_repository_audit_folder_as_it_was(self):
        tracked = sorted((REPO / "audit").rglob("*"))
        before = {path: path.read_bytes() for path in tracked if path.is_file()}
        self.assertEqual(self.check().returncode, 0)
        after = {path: path.read_bytes() for path in sorted((REPO / "audit").rglob("*")) if path.is_file()}
        self.assertEqual(after, before)

    def test_pins_are_read_from_the_root_not_from_the_repository(self):
        self.assertEqual(self.last_pin_log_filings(), 3)
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.last_run()["pins_sha256"],
                         hashlib.sha256((self.root / "audit" / "page_readings.jsonl").read_bytes()).hexdigest())

    def last_pin_log_filings(self):
        return json.loads((self.root / "audit" / "pins.jsonl").read_text().splitlines()[-1])["filings"]

    def test_a_root_without_a_catalog_is_refused_and_nothing_is_written(self):
        empty = self.root.parent / "empty"
        empty.mkdir()
        result = subprocess.run([sys.executable, str(CHECKER), "--root", str(empty), "--extractions", str(self.extractions)],
                                capture_output=True, text=True, cwd=REPO)
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"no catalog under {empty.resolve()}", result.stderr)
        self.assertEqual(list(empty.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
