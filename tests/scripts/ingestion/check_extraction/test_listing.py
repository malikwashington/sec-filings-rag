import hashlib
import json
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_filing  # noqa: E402


def hand_digest(extractions, accessions):
    digest = hashlib.sha256()
    for accession in accessions:
        path = extractions / f"{accession}.json"
        if path.is_file():
            raw = path.read_bytes()
            digest.update(accession.encode() + b"\0" + hashlib.sha256(raw).digest())
    return digest.hexdigest()


class ListingTests(unittest.TestCase):
    def test_empty_listing_is_the_empty_sha256(self):
        self.assertEqual(ce.Listing().hexdigest(), hashlib.sha256().hexdigest())

    def test_add_hashes_accession_nul_and_raw_digest_in_call_order(self):
        listing = ce.Listing()
        expected = hashlib.sha256()
        entries = [(ACC2, b'{"second":true}\n'), (ACC1, b"first\x00bytes")]
        for accession, raw in entries:
            self.assertIsNone(listing.add(accession, raw))
            expected.update(accession.encode() + b"\0" + hashlib.sha256(raw).digest())
            self.assertEqual(listing.hexdigest(), expected.hexdigest())
        self.assertEqual(listing.hexdigest(), "6764032353d036d435f7e94c4e11da4e8a23edf0e444c28bf053831e704f568c")

    def test_order_changes_the_digest(self):
        first, second = ce.Listing(), ce.Listing()
        for accession in (ACC1, ACC2):
            first.add(accession, accession.encode())
        for accession in (ACC2, ACC1):
            second.add(accession, accession.encode())
        self.assertNotEqual(first.hexdigest(), second.hexdigest())


class ExpectedAccessionsTests(unittest.TestCase):
    def test_order_is_catalog_union_pins_and_paths_cover_only_selected_catalog_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC2), make_filing(ACC1)])
            pinned_only = "9999999999-99-999999"
            rows = [json.loads(line) for line in corpus.pins.read_text().splitlines()]
            rows.append(dict(rows[0], accession=pinned_only))
            corpus.pins.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
            log = [json.loads(line) for line in corpus.pin_log.read_text().splitlines()]
            log[-1].update(filings=len(rows), table_sha256=hashlib.sha256(corpus.pins.read_bytes()).hexdigest())
            corpus.pin_log.write_text("".join(json.dumps(row) + "\n" for row in log))
            with closing(sqlite3.connect(corpus.catalog)) as db, db:
                ignored = [
                    ("0000000000-26-000003", "8-K", "ignored-8k.htm", 1, "fetched", "ignored-8k.htm.gz"),
                    ("0000000000-26-000004", "10-K", "ignored.xml", 1, "fetched", "ignored-xml.htm.gz"),
                    ("0000000000-26-000005", "10-K", "not-main.htm", 0, "fetched", "not-main.htm.gz"),
                    ("0000000000-26-000006", "10-Q", "pending.htm", 1, "pending", "pending.htm.gz"),
                ]
                for accession, form, filename, main, status, raw_path in ignored:
                    db.execute("INSERT INTO filings VALUES (?, 1045810, ?, 0, '2026-01-01', '2025-12-31', ?, 'https://www.sec.gov/')",
                               (accession, form, filename))
                    db.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?)",
                               (accession, raw_path, main, status, filename))
            with corpus.patched():
                accessions, pages = ce.expected_accessions()
            self.assertEqual(accessions, sorted([ACC1, ACC2, pinned_only]))
            self.assertEqual(pages, {
                ACC1: f"pages/{ACC1}.htm.gz",
                ACC2: f"pages/{ACC2}.htm.gz",
            })

    def test_run_check_records_the_hand_computed_digest(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC2), make_filing(ACC1)])
            listing = ce.Listing()
            for accession in (ACC1, ACC2):
                listing.add(accession, (corpus.extractions / f"{accession}.json").read_bytes())
            expected = hand_digest(corpus.extractions, [ACC1, ACC2])
            self.assertEqual(listing.hexdigest(), expected)
            self.assertEqual(corpus.run["extractions_sha256"], expected)
            self.assertEqual((corpus.run["status"], corpus.run["limit"], corpus.run["summary"]["met"]),
                             ("completed", None, True))


if __name__ == "__main__":
    unittest.main()
