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
from tests.support.s1 import ACC1, ISO4217, make_corpus, make_filing  # noqa: E402


def fact_id():
    identity = [ACC1, "us-gaap:Revenues", [], [[[ISO4217, "USD"]], []], "2025-01-27", "2026-01-25"]
    raw = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return "F-" + hashlib.sha256(raw).hexdigest()[:16]


class ToolsBackTests(unittest.TestCase):
    def make_db(self, folder):
        corpus = make_corpus(Path(folder), [make_filing(
            ACC1, values=("120",), prior_values=(), hidden=False, prose_text="Alpha export controls."
        )])
        output = Path(folder) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [ACC1])
        db = sqlite3.connect(output)
        self.addCleanup(db.close)
        search.build_passages(db)
        return db

    def test_accepts_store_rows_and_returns_the_exact_evidence_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.make_db(folder)
            scope = tools.Scope(("NVDA",), ("10-K",))
            result = tools.call(db, scope, "get_facts",
                                {"tickers": ["NVDA"], "metric": "revenue", "span": "year",
                                 "period_end": "2026-01-25"}, "back-fact")
            self.assertEqual(result["left_out"], None)
            self.assertEqual(result["items"], [{
                "kind": "evidence", "handle": fact_id(), "ticker": "NVDA", "metric": "revenue", "span": "year",
                "period_start": "2025-01-27", "period_end": "2026-01-25", "unit": "USD", "value": "120",
                "tag": "us-gaap:Revenues", "rule": "first", "accession": ACC1, "filed": "2026-02-25",
                "restated_in": [],
            }])

            found = tools.call(db, scope, "search_text", {"query": "export", "tickers": ["NVDA"]}, "back-search")
            passage = "P-" + hashlib.sha256(f"{ACC1}|0|0|22".encode()).hexdigest()[:16]
            self.assertEqual(found["items"], [{
                "kind": "evidence", "handle": f"S-{ACC1}/0@6-22", "text": "export controls.",
                "ticker": "NVDA", "accession": ACC1, "form": "10-K", "filed": "2026-02-25",
                "passage_id": passage,
            }])

    def test_refuses_malformed_arguments_with_the_stated_consumer_error(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.make_db(folder)
            scope = tools.Scope(("NVDA",), ("10-K",))
            cases = [
                ("get_facts", {"tickers": ["NVDA"], "span": "year"}),
                ("get_facts", {"tickers": ["NVDA"], "metric": "revenue", "span": "year",
                               "period_end": "2026-02-30"}),
                ("search_text", {"query": "export", "tickers": ["NVDA"], "k": 0}),
                ("search_text", {"query": "", "tickers": ["NVDA"]}),
            ]
            for tool, arguments in cases:
                with self.subTest(tool=tool, arguments=arguments):
                    with self.assertRaises(tools.ToolError) as caught:
                        tools.call(db, scope, tool, arguments, "bad-back")
                    self.assertEqual(caught.exception.code, "bad_arguments")

    def test_conflicting_store_fact_is_not_served_as_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.make_db(folder)
            db.execute("UPDATE fact SET conflict=1 WHERE fact_id=?", (fact_id(),))
            result = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "get_facts",
                                {"tickers": ["NVDA"], "metric": "revenue", "span": "year",
                                 "period_end": "2026-01-25"}, "conflict-back")
            self.assertEqual(result, {"items": [{"kind": "status", "status": "no tag found", "ticker": "NVDA",
                                                  "metric": "revenue", "span": "year", "period_end": "2026-01-25"}],
                                      "left_out": None})
            self.assertEqual(tools.handles(result), [])


if __name__ == "__main__":
    unittest.main()
