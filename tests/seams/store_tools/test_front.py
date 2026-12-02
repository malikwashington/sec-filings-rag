import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store  # noqa: E402
from tests.support.s1 import ACC1, ISO4217, make_corpus, make_filing  # noqa: E402


class StoreFrontTests(unittest.TestCase):
    def test_store_emits_the_fact_and_passage_shape_tools_consume(self):
        with tempfile.TemporaryDirectory() as folder:
            spec = make_filing(ACC1, values=("120",), prior_values=(), hidden=False, prose_text="Alpha export controls.")
            corpus = make_corpus(Path(folder), [spec])
            output = Path(folder) / "store.sqlite"
            with corpus.patched():
                report = store.load(corpus.extractions, output, [ACC1])
            self.assertEqual(report["filings"], 1)
            self.assertEqual(report["store_sha256"], store.fingerprint(output))

            db = sqlite3.connect(output)
            self.addCleanup(db.close)
            self.assertEqual(db.execute(
                "SELECT accession, ticker, form, filed, period_end FROM filing"
            ).fetchall(), [(ACC1, "NVDA", "10-K", "2026-02-25", "2026-01-25")])

            identity = [ACC1, "us-gaap:Revenues", [], [[[ISO4217, "USD"]], []], "2025-01-27", "2026-01-25"]
            canonical = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
            fact_id = "F-" + hashlib.sha256(canonical).hexdigest()[:16]
            self.assertEqual(db.execute("""SELECT fact_id, accession, name, period_start, period_end,
                                           span, members, value, conflict FROM fact""").fetchall(),
                             [(fact_id, ACC1, "us-gaap:Revenues", "2025-01-27", "2026-01-25",
                               "year", "[]", "120", 0)])
            self.assertEqual(db.execute("SELECT ordinal, kind, text FROM block WHERE ordinal=0").fetchall(),
                             [(0, "prose", "Alpha export controls.")])

            self.assertEqual(search.build_passages(db), 2)
            digest = hashlib.sha256(f"{ACC1}|0|0|22".encode()).hexdigest()[:16]
            self.assertEqual(db.execute("SELECT passage_id, accession, block, start, end FROM passage WHERE block=0").fetchall(),
                             [("P-" + digest, ACC1, 0, 0, 22)])


if __name__ == "__main__":
    unittest.main()
