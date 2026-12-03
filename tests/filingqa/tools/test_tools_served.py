"""TL15: a tools call leaves out evidence already served to the same question."""
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from filingqa import companies, tools
from tests.support.s1b import build_store, filing


SCOPE = tools.Scope(("GOOGL",), ("10-K",))
SEARCH = {"query": "tariff", "tickers": ["GOOGL"], "k": 10}
ONE = "1 item already served to this question was left out."


def many(n):
    return f"{n} items already served to this question were left out."


class ServedTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = path = build_store(Path(directory.name) / "store.sqlite", [
            filing("0000000001-25-000001", "GOOGL", "10-K", "2025-02-10",
                   [f"The tariff raised costs for product {i}." for i in range(10)]),
        ])
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)

    def call(self, **options):
        return tools.call(self.db, SCOPE, "search_text", SEARCH, "c1", **options)

    def test_served_handles_are_dropped_with_a_plural_note(self):
        first = self.call()
        handles = tools.handles(first)
        self.assertEqual(len(handles), 10)
        result = self.call(served=frozenset(handles[:3]))
        self.assertFalse(set(tools.handles(result)) & set(handles[:3]))
        self.assertEqual(tools.handles(result)[:7], handles[3:])
        self.assertEqual(result["note"], [many(3)])

    def test_one_dropped_item_has_the_singular_note(self):
        handles = tools.handles(self.call())
        result = self.call(served=frozenset(handles[:1]))
        self.assertEqual(result["note"], [ONE])
        self.assertIn(ONE, tools.payload("c1", "search_text", result).decode("utf-8"))

    def test_the_note_is_appended_after_existing_notes(self):
        table = companies.load(self.path)
        handles = tools.handles(self.call())
        arguments = {"query": "tariff", "tickers": ["googl"], "k": 10}
        plain = tools.call(self.db, SCOPE, "search_text", arguments, "c1", companies=table)
        self.assertEqual(plain["note"], ["googl was read as GOOGL (Alphabet Inc.)."])
        result = tools.call(self.db, SCOPE, "search_text", arguments, "c1", companies=table,
                            served=frozenset(handles[:2]))
        self.assertEqual(result["note"], [*plain["note"], many(2)])

    def test_dropped_before_the_trims_so_new_items_take_their_place(self):
        everything = tools.handles(self.call(max_items=20))
        self.assertEqual(len(everything), 10)
        first = self.call(max_items=4)
        result = self.call(max_items=4, served=frozenset(tools.handles(first)))
        self.assertEqual(tools.handles(result), everything[4:8])
        self.assertEqual(result["note"], [many(4)])

        size = len(tools.payload("c1", "search_text", first).decode("utf-8"))
        trimmed = self.call(max_chars=size)
        self.assertEqual(tools.handles(trimmed), tools.handles(first))
        again = self.call(max_chars=size + 80, served=frozenset(tools.handles(first)))
        self.assertTrue(tools.handles(again))
        self.assertFalse(set(tools.handles(again)) & set(tools.handles(first)))
        self.assertEqual(tools.handles(again)[0], everything[4])

    def test_an_empty_set_or_unrelated_handles_change_nothing(self):
        plain = self.call()
        for served in (frozenset(), frozenset({"S-0000000009-25-000009/0@0-5"})):
            with self.subTest(served=served):
                result = self.call(served=served)
                self.assertEqual(result, plain)
                self.assertEqual(tools.payload("c1", "search_text", result),
                                 tools.payload("c1", "search_text", plain))

    def test_everything_already_served_leaves_an_empty_list_and_the_note(self):
        handles = tools.handles(self.call(max_items=20))
        result = self.call(max_items=20, served=frozenset(handles))
        self.assertEqual(result["items"], [])
        self.assertIsNone(result["left_out"])
        self.assertEqual(result["note"], [many(10)])


if __name__ == "__main__":
    unittest.main()
