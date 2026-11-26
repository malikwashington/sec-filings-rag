import gzip
import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import reconcile_oec as ro  # noqa: E402

FILING = " ".join(f"Sentence number {i} of the annual report describes item {i * 7}." for i in range(200))
OTHER = " ".join(f"Paragraph {i} of a different company's quarterly report covers topic {i * 13}." for i in range(200))


class Compare(unittest.TestCase):
    def test_same_text_in_different_layout_is_confirmed(self):
        page = FILING.replace(". ", ".\n").replace(" ", "  ")
        r = ro.compare(FILING, page)
        self.assertEqual(r["status"], "confirmed")
        self.assertEqual(r["contained"], 1)
        self.assertEqual(r["page_extra_share"], 0.0)

    def test_a_different_filing_differs(self):
        r = ro.compare(FILING, OTHER)
        self.assertEqual(r["status"], "differs")
        self.assertEqual(r["contained"], 0)
        self.assertIsNone(r["page_extra_share"])

    def test_one_changed_digit_differs(self):
        # The sampled shares would let a single changed figure through; the verdict must not.
        page = FILING.replace("item 700.", "item 701.")
        self.assertNotEqual(page, FILING)
        self.assertEqual(ro.compare(FILING, page)["status"], "differs")

    def test_oec_missing_one_percent_of_the_page_differs(self):
        cut = FILING[: int(len(FILING) * 0.99)]
        self.assertEqual(ro.compare(cut, FILING)["status"], "differs")

    def test_oec_missing_part_of_the_page_differs(self):
        cut = FILING[: int(len(FILING) * 0.9)]
        r = ro.compare(cut, FILING)
        self.assertEqual(r["contained"], 1)
        self.assertGreater(r["page_extra_share"], ro.MAX_PAGE_EXTRA_SHARE)
        self.assertEqual(r["status"], "differs")

    def test_page_holding_two_filings_differs(self):
        self.assertEqual(ro.compare(FILING, FILING + " " + OTHER)["status"], "differs")

    def test_short_text_is_too_short_not_confirmed(self):
        short = "x" * (ro.MIN_COMPARED_CHARS - 1)
        r = ro.compare(short, short)
        self.assertEqual(r["status"], "too_short")
        self.assertIsNone(r["contained"])

    def test_empty_body_is_not_confirmed(self):
        self.assertEqual(ro.compare("", FILING)["status"], "too_short")


class Coverage(unittest.TestCase):
    def test_text_too_short_to_sample_is_none_not_zero(self):
        self.assertIsNone(ro.coverage("abc", "abc"))

    def test_disjoint_texts_score_zero(self):
        self.assertEqual(ro.coverage("a" * 500, "b" * 500), 0.0)


class Fixture(unittest.TestCase):
    """A temporary project: one OEC file, its page, and a catalog that records the page."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        (self.root / "edgar_corpus").mkdir()
        (self.root / "data" / "raw" / "eliza_originals").mkdir(parents=True)
        self.db_path = self.root / "data" / "catalog.sqlite"
        for name, value in (("ROOT", self.root), ("DB", self.db_path), ("OEC", self.root / "edgar_corpus"),
                            ("ORIGINALS", self.root / "data" / "raw" / "eliza_originals"),
                            ("REPORTS", self.root / "data" / "reports")):
            p = mock.patch.object(ro, name, value)
            p.start()
            self.addCleanup(p.stop)
        db = sqlite3.connect(self.db_path)
        db.executescript(
            "CREATE TABLE filings (accession TEXT PRIMARY KEY, cik INTEGER, form TEXT, filing_date TEXT, period_of_report TEXT);"
            "CREATE TABLE documents (accession TEXT, filename TEXT, status TEXT, raw_path TEXT, sha256 TEXT);")
        db.commit()
        db.close()
        self.accession = "0000000001-24-000001"
        self.raw = ("<html><body><p>UNITED STATES SECURITIES AND EXCHANGE COMMISSION</p><p>"
                    + FILING + "</p></body></html>").encode()
        self.page = self.root / "data" / "raw" / "page.htm.gz"
        self.page.write_bytes(gzip.compress(self.raw))
        self.oec_file = self.root / "edgar_corpus" / "ACME_10K_2024-02-01_full.txt"
        self.write_oec()

    def write_oec(self, url=None):
        url = url or "https://www.sec.gov/Archives/edgar/data/1/000000000124000001/acme.htm"
        self.oec_file.write_text(
            "Company: Acme Corp\nTicker: ACME\nFiling Type: 10-K (Annual Report)\nFiling Date: 2024-02-01\n"
            f"CIK: 0000000001\nURL: {url}\n" + ro.SEPARATOR + "\njunk before the cover\n"
            "UNITED STATES SECURITIES AND EXCHANGE COMMISSION\n" + FILING + "\n", encoding="utf-8")

    def record(self, sha):
        db = sqlite3.connect(self.db_path)
        db.execute("INSERT INTO filings VALUES (?,?,?,?,?)", (self.accession, 1, "10-K", "2024-02-01", "2023-12-31"))
        db.execute("INSERT INTO documents VALUES (?,?,?,?,?)", (self.accession, "acme.htm", "fetched", str(self.page), sha))
        db.commit()
        db.close()

    def check(self):
        db = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            return ro.check_one(db, self.oec_file, "now")
        finally:
            db.close()


class CheckOne(Fixture):
    def test_matching_page_with_recorded_hash_is_confirmed(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        row = self.check()
        self.assertEqual(row["status"], "confirmed")
        self.assertEqual(row["in_catalog"], 1)
        self.assertEqual(row["header_disagreements"], [])

    def test_no_recorded_hash_is_not_confirmed(self):
        self.record(None)
        self.assertEqual(self.check()["status"], "hash_not_recorded")

    def test_wrong_hash_is_corrupt(self):
        self.record("0" * 64)
        self.assertEqual(self.check()["status"], "original_corrupt")

    def test_damaged_gzip_is_corrupt(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        good = self.page.read_bytes()
        self.page.write_bytes(good[:20] + b"\x00" * 30 + good[50:])
        self.assertEqual(self.check()["status"], "original_corrupt")

    def test_page_not_held_is_absent(self):
        self.assertEqual(self.check()["status"], "original_absent")

    def test_header_disagreeing_with_catalog_is_listed(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        db = sqlite3.connect(self.db_path)
        db.execute("UPDATE filings SET filing_date='2024-03-01'")
        db.commit()
        db.close()
        fields = [d["field"] for d in self.check()["header_disagreements"]]
        self.assertEqual(fields, ["filing_date"])

    def test_header_without_accession_raises(self):
        self.write_oec(url="https://www.sec.gov/none.htm")
        with self.assertRaises(ValueError):
            ro.read_oec(self.oec_file)


class Write(Fixture):
    def origins(self):
        db = sqlite3.connect(self.db_path)
        try:
            return dict(db.execute("SELECT accession, origin FROM filing_origin"))
        finally:
            db.close()

    def run_main(self, *args):
        (self.root / "edgar_corpus" / "manifest.json").write_text('{"files": ["%s"]}' % self.oec_file.name)
        with mock.patch.object(sys, "argv", ["reconcile_oec.py", *args]), mock.patch("builtins.print"):
            return ro.main()

    def test_write_labels_confirmed_filing_oec_and_others_added(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        db = sqlite3.connect(self.db_path)
        db.execute("INSERT INTO filings VALUES ('0000000002-24-000009', 2, '10-Q', '2024-05-01', '2024-03-31')")
        db.commit()
        db.close()
        self.assertEqual(self.run_main("--write"), 0)
        self.assertEqual(self.origins(), {self.accession: "OEC", "0000000002-24-000009": "added"})

    def test_before_any_reconciliation_nothing_is_called_added(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        db = sqlite3.connect(self.db_path)
        db.execute(ro.TABLE_SQL)
        db.execute(ro.MARKER_SQL)
        db.execute(ro.VIEW_SQL)
        db.close()
        self.assertEqual(self.origins(), {self.accession: "not reconciled"})

    def test_failed_insert_leaves_previous_rows_and_marker(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(self.run_main("--write"), 0)
        bad = [{**self.check(), "accession": "0000000009-24-000009", "oec_file": None}]  # oec_file is NOT NULL
        with self.assertRaises(sqlite3.Error):
            ro.write_rows(self.db_path, bad, {"checked_at": "x", "oec_files": 1, "by_status": {}})
        self.assertEqual(self.origins(), {self.accession: "OEC"})

    def test_table_with_an_older_layout_is_replaced(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        db = sqlite3.connect(self.db_path)
        db.execute("CREATE TABLE oec_filings (accession TEXT PRIMARY KEY, status TEXT)")
        db.execute("INSERT INTO oec_filings VALUES ('old', 'confirmed')")
        db.commit()
        db.close()
        self.assertEqual(self.run_main("--write"), 0)
        self.assertEqual(self.origins(), {self.accession: "OEC"})

    def test_unreadable_header_blocks_the_write(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        self.write_oec(url="https://www.sec.gov/none.htm")
        self.assertEqual(self.run_main("--write"), 2)
        db = sqlite3.connect(self.db_path)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        db.close()
        self.assertNotIn("oec_filings", tables)

    def test_without_write_the_catalog_is_untouched(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(self.run_main(), 0)
        db = sqlite3.connect(self.db_path)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        db.close()
        self.assertNotIn("oec_filings", tables)

    def test_empty_oec_folder_is_refused_and_writes_nothing(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(self.run_main("--write"), 0)
        self.oec_file.unlink()
        (self.root / "edgar_corpus" / "manifest.json").write_text('{"files": []}')
        with mock.patch.object(sys, "argv", ["reconcile_oec.py", "--write"]), mock.patch("builtins.print"):
            self.assertEqual(ro.main(), 2)
        self.assertEqual(self.origins(), {self.accession: "OEC"})

    def test_failed_write_exits_three_and_keeps_the_report(self):
        self.record(hashlib.sha256(self.raw).hexdigest())
        with mock.patch.object(ro, "write_rows", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.run_main("--write"), 3)
        import json
        reports = list((self.root / "data" / "reports").glob("reconcile_oec-*.json"))
        self.assertEqual(len(reports), 1)
        summary = json.loads(reports[0].read_text())["summary"]
        self.assertFalse(summary["written_to_catalog"])
        self.assertIn("database is locked", summary["write_error"])

    def test_report_names_an_oec_filing_missing_from_the_catalog(self):
        self.assertEqual(self.run_main(), 1)   # page not held, filing not catalogued
        import json
        report = next((self.root / "data" / "reports").glob("reconcile_oec-*.json"))
        self.assertEqual(json.loads(report.read_text())["summary"]["oec_not_in_catalog"], [self.oec_file.name])

    def test_unconfirmed_filing_exits_one(self):
        self.record(None)
        self.assertEqual(self.run_main(), 1)


if __name__ == "__main__":
    unittest.main()
