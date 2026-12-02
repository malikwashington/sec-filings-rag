import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store, tools  # noqa: E402
from tests.support.s1 import ACC1, ACC2, ISO4217, make_corpus, make_extraction, make_filing  # noqa: E402


class StoreToolsCrossingTests(unittest.TestCase):
    def test_actual_store_rows_cross_into_fact_search_payloads_and_handles(self):
        with tempfile.TemporaryDirectory() as folder:
            # The earlier filing reports the earlier fiscal year. With the same period in both,
            # section 3.4 would pick the earlier filing's figure for it, not the later one's.
            early_extraction, early_page = make_extraction(
                values=("100",), prior_values=(), hidden=False, prose_text="Export controls early.",
                period_start="2024-01-29", period_end="2025-01-26",
            )
            specs = [
                make_filing(ACC1, extraction=early_extraction, page=early_page,
                            filed="2025-02-26", period_end="2025-01-26"),
                make_filing(ACC2, values=("220",), prior_values=(), hidden=False,
                            prose_text="Export controls latest.", filed="2026-02-25"),
            ]
            corpus = make_corpus(Path(folder), specs)
            output = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, output, [ACC1, ACC2])
            db = sqlite3.connect(output)
            self.addCleanup(db.close)
            search.build_passages(db)
            scope = tools.Scope(("NVDA",), ("10-K",))

            fact_result = tools.call(db, scope, "get_facts",
                                     {"tickers": ["NVDA"], "metric": "revenue", "span": "year",
                                      "period_end": "2026-01-25"}, "cross-fact")
            identity = [ACC2, "us-gaap:Revenues", [], [[[ISO4217, "USD"]], []], "2025-01-27", "2026-01-25"]
            raw_identity = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
            expected_handle = "F-" + hashlib.sha256(raw_identity).hexdigest()[:16]
            self.assertEqual([(item["accession"], item["value"], item["handle"]) for item in fact_result["items"]],
                             [(ACC2, "220", expected_handle)])
            fact_payload = tools.payload("cross-fact", "get_facts", fact_result)
            decoded_fact = json.loads(fact_payload)
            self.assertEqual(decoded_fact, {"v": 1, "call_id": "cross-fact", "tool": "get_facts",
                                            "items": fact_result["items"], "left_out": None})
            self.assertEqual(tools.handles(fact_result), [expected_handle])

            search_result = tools.call(db, scope, "search_text",
                                       {"query": "export controls", "tickers": ["NVDA"], "k": 10}, "cross-search")
            self.assertEqual(len(search_result["items"]), 2)
            self.assertEqual({item["accession"] for item in search_result["items"]}, {ACC1, ACC2})
            for item in search_result["items"]:
                with self.subTest(accession=item["accession"]):
                    prefix, interval = item["handle"].split("@")
                    self.assertEqual(prefix, f"S-{item['accession']}/0")
                    start, end = map(int, interval.split("-"))
                    block_text = db.execute("SELECT text FROM block WHERE accession=? AND ordinal=0",
                                            (item["accession"],)).fetchone()[0]
                    self.assertEqual(item["text"], block_text[start:end])
                    self.assertEqual(start, 0)
                    self.assertTrue(item["text"].startswith("Export controls"))
                    self.assertEqual(item["passage_id"],
                                     "P-" + hashlib.sha256(f"{item['accession']}|0|0|{len(block_text)}".encode()).hexdigest()[:16])

            search_payload = tools.payload("cross-search", "search_text", search_result)
            self.assertEqual(json.loads(search_payload)["items"], search_result["items"])
            self.assertEqual(tools.handles(search_result), [item["handle"] for item in search_result["items"]])
            for handle in tools.handles(search_result):
                self.assertIn(handle, search_payload.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
