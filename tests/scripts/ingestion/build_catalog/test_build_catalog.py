import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import build_catalog as bc  # noqa: E402


def catalog() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(bc.SCHEMA)
    return db


def add_company(db, cik, tickers):
    db.execute("INSERT INTO companies VALUES (?,?,?,?,?,?)", (cik, f"Co {cik}", tickers, "1231", None, None))


def add_10k(db, cik, filed, amendment=0):
    db.execute(
        "INSERT INTO filings (accession, cik, form, is_amendment, filing_date, period_of_report, "
        "primary_document, source_url, size_bytes) VALUES (?,?,?,?,?,?,?,?,?)",
        (f"{cik}-{filed}-{amendment}", cik, "10-K", amendment, filed, filed, "a.htm", "u", 1))


class CoverageGaps(unittest.TestCase):
    def test_predecessor_filing_covers_its_successor(self):
        db = catalog()
        self.addCleanup(db.close)
        add_company(db, 200, "NEW")
        add_company(db, 100, "NEW")
        db.execute("INSERT INTO company_relations VALUES (100, 200, 'predecessor_of')")
        add_10k(db, 100, "2023-02-01")
        gaps = bc.coverage_gaps(db, range(2023, 2024))
        self.assertEqual(gaps["2023"], {"considered": 1, "missing": []})

    def test_member_without_a_10k_is_named_with_its_number(self):
        db = catalog()
        self.addCleanup(db.close)
        add_company(db, 200, "NEW")
        add_company(db, 300, "HAS")
        add_10k(db, 300, "2023-02-01")
        gaps = bc.coverage_gaps(db, range(2023, 2024))
        self.assertEqual(gaps["2023"]["considered"], 2)
        self.assertEqual(gaps["2023"]["missing"], [{"cik": 200, "tickers": "NEW"}])

    def test_amendment_alone_does_not_cover_a_year(self):
        db = catalog()
        self.addCleanup(db.close)
        add_company(db, 300, "HAS")
        add_10k(db, 300, "2023-02-01", amendment=1)
        self.assertEqual(len(bc.coverage_gaps(db, range(2023, 2024))["2023"]["missing"]), 1)

    def test_predecessor_row_is_not_itself_tested(self):
        db = catalog()
        self.addCleanup(db.close)
        add_company(db, 200, "NEW")
        add_company(db, 100, "NEW")
        db.execute("INSERT INTO company_relations VALUES (100, 200, 'predecessor_of')")
        add_10k(db, 200, "2023-02-01")
        self.assertEqual(bc.coverage_gaps(db, range(2023, 2024))["2023"], {"considered": 1, "missing": []})


class FetchFreshness(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = Path(self.dir.name) / "CIK0000000001.json"
        self.cache.write_bytes(b"old")
        bc.STALE_USED.clear()
        self.addCleanup(bc.STALE_USED.clear)

    def age(self, hours):
        t = time.time() - hours * 3600
        os.utime(self.cache, (t, t))

    def test_fresh_cache_is_used_without_a_request(self):
        self.age(1)
        with mock.patch.object(bc.urllib.request, "urlopen", side_effect=AssertionError("no request expected")):
            self.assertEqual(bc.fetch("http://x", self.cache, max_age_hours=24), b"old")

    def test_cache_past_its_age_is_fetched_again(self):
        self.age(48)
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = b"new"
        with mock.patch.object(bc.urllib.request, "urlopen", return_value=reply), \
                mock.patch.object(bc.time, "sleep"):
            self.assertEqual(bc.fetch("http://x", self.cache, max_age_hours=24), b"new")
        self.assertEqual(self.cache.read_bytes(), b"new")
        self.assertEqual(bc.STALE_USED, [])

    def test_failed_refresh_falls_back_and_is_recorded(self):
        self.age(48)
        with mock.patch.object(bc.urllib.request, "urlopen", side_effect=OSError("down")), \
                mock.patch.object(bc.time, "sleep"):
            self.assertEqual(bc.fetch("http://x", self.cache, max_age_hours=24), b"old")
        self.assertEqual(bc.STALE_USED, ["CIK0000000001.json"])

    def test_no_age_limit_means_the_cache_is_always_used(self):
        self.age(10_000)
        with mock.patch.object(bc.urllib.request, "urlopen", side_effect=AssertionError("no request expected")):
            self.assertEqual(bc.fetch("http://x", self.cache), b"old")

    def test_no_cache_and_no_network_raises(self):
        self.cache.unlink()
        with mock.patch.object(bc.urllib.request, "urlopen", side_effect=OSError("down")), \
                mock.patch.object(bc.time, "sleep"):
            with self.assertRaises(OSError):
                bc.fetch("http://x", self.cache, max_age_hours=24)


if __name__ == "__main__":
    unittest.main()
