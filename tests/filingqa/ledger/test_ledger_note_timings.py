"""`Ledger.note_timings` stores a call's stage timings and `Ledger.timings` reads them back.

The timings have their own column, so the stored server setup and `entries()` are
unchanged by them.
"""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from filingqa import tools
from filingqa.ledger import Ledger

NOW = datetime(2026, 12, 2, tzinfo=UTC)
ARGS = {"query": "tariff", "tickers": ["AAA"]}
TIMINGS = {"embed": 0.25, "index": 0.01, "store": 0.125}


class NoteTimingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "ledger.sqlite"
        self.ledger = Ledger(self.path)
        self.ledger.open_question("q", "key", tools.Scope(("AAA",), ("10-K",)), 4, 60000, 60, NOW)
        self.call_id, _ = self.ledger.admit("key", "search_text", ARGS, NOW)

    def test_timings_are_read_back_in_call_order(self):
        self.ledger.admit("key", "search_text", {"query": "lithium", "tickers": ["AAA"]}, NOW)
        third, _ = self.ledger.admit("key", "search_text", {"query": "nickel", "tickers": ["AAA"]}, NOW)
        self.ledger.note_timings(third, {"embed": 0.0, "index": 0.0, "store": 0.5})
        self.ledger.note_timings(self.call_id, TIMINGS)
        self.assertEqual(self.ledger.timings("q"),
                         [TIMINGS, None, {"embed": 0.0, "index": 0.0, "store": 0.5}])

    def test_the_server_setup_and_entries_are_left_as_they_were(self):
        setup = {"code_sha256": "c", "errors": {}}
        self.ledger.note_server_setup(self.call_id, setup)
        before = self.ledger.entries("q")
        self.ledger.note_timings(self.call_id, TIMINGS)
        self.assertEqual(self.ledger.server_setups("q"), [setup])
        self.assertEqual(self.ledger.entries("q"), before)

    def test_an_unknown_call_is_refused(self):
        with self.assertRaises(ValueError):
            self.ledger.note_timings("no-such-call", TIMINGS)

    def test_a_question_with_no_calls_has_no_timings(self):
        self.assertEqual(self.ledger.timings("other"), [])

    def test_a_ledger_from_before_the_column_gains_it_when_opened(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE calls DROP COLUMN timings")
        reopened = Ledger(self.path)
        self.assertEqual(reopened.timings("q"), [None])
        reopened.note_timings(self.call_id, TIMINGS)
        self.assertEqual(reopened.timings("q"), [TIMINGS])


if __name__ == "__main__":
    unittest.main()
