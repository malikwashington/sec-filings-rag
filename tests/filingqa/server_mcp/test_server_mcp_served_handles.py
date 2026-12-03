"""TL15 at the server: a search leaves out what was already served to the same question."""
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from starlette.testclient import TestClient

from filingqa import server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import build_store, filing


NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
SCOPE = tools.Scope(("GOOGL",), ("10-K",))
SEARCH = {"name": "search_text", "arguments": {"query": "tariff", "tickers": ["GOOGL"], "k": 4}}
WIDER = {"name": "search_text", "arguments": {"query": "tariff", "tickers": ["GOOGL"], "k": 10}}
FACTS = {"name": "get_facts", "arguments": {"metric": "revenue", "span": "year", "tickers": ["GOOGL"]}}


class ServedHandlesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = build_store(root / "store.sqlite", [
            filing("0000000001-25-000001", "GOOGL", "10-K", "2025-02-10",
                   [f"The tariff raised costs for product {i}." for i in range(10)]),
        ])
        self.ledger = Ledger(root / "ledger.sqlite")
        for name in ("one", "two"):
            self.ledger.open_question(name, "key-" + name, SCOPE, 8, 48000, 60, NOW)

    def client(self, **options):
        return TestClient(server_mcp.build_app(self.store, self.ledger, "fixture",
                                               clock=lambda: NOW, **options))

    def call(self, client, name, params=SEARCH):
        response = client.post("/mcp", headers={
            "X-Request-Key": "key-" + name, "Authorization": "Bearer fixture",
            "Accept": "application/json, text/event-stream",
        }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertIs(result["isError"], False, result)
        content, = result["content"]
        return json.loads(content["text"])

    @staticmethod
    def handles(payload):
        return [item["handle"] for item in payload["items"] if item["kind"] == "evidence"]

    def test_a_second_identical_search_serves_no_repeats_and_says_so(self):
        with self.client(drop_served=True) as client:
            first = self.call(client, "one")
            self.assertEqual(len(self.handles(first)), 4)
            self.assertNotIn("note", first)
            second = self.call(client, "one")
        # The search finds the same four passages again; none is served twice.
        self.assertEqual(second["items"], [])
        self.assertEqual(second["note"], ["4 items already served to this question were left out."])
        recorded = self.ledger.entries("one")
        self.assertEqual(recorded[1]["handles"], self.handles(second))
        self.assertEqual(json.loads(recorded[1]["payload"]), second)

    def test_a_wider_search_serves_only_the_passages_not_yet_served(self):
        with self.client(drop_served=True) as client:
            wide = self.call(client, "two", WIDER)
            first = self.call(client, "one")
            second = self.call(client, "one", WIDER)
        self.assertEqual(self.handles(first), self.handles(wide)[:4])
        self.assertEqual(self.handles(second), self.handles(wide)[4:])
        self.assertEqual(second["note"], ["4 items already served to this question were left out."])

    def test_another_question_still_gets_the_same_items(self):
        with self.client(drop_served=True) as client:
            first = self.call(client, "one")
            other = self.call(client, "two")
        self.assertEqual(self.handles(other), self.handles(first))
        self.assertNotIn("note", other)

    def test_without_drop_served_a_repeat_is_served_again(self):
        with self.client() as client:
            first = self.call(client, "one")
            second = self.call(client, "one")
        self.assertEqual(self.handles(second), self.handles(first))
        self.assertNotIn("note", second)

    def test_get_facts_is_served_again(self):
        with self.client(drop_served=True) as client:
            first = self.call(client, "one", FACTS)
            second = self.call(client, "one", FACTS)
        self.assertEqual(second["items"], first["items"])
        self.assertNotIn("note", second)


if __name__ == "__main__":
    unittest.main()
