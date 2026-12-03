"""The MCP server writes search timings to the ledger and closes the index it opened.

A served search_text call stores its embed, index and store seconds with its ledger
row (beside the server setup, which stays the startup snapshot); other tools and
failed searches store none. An index that `build_app`
opened from `index_path` is closed at lifespan shutdown, or when an app that was
never served is dropped; an index passed in through settings stays open.
"""
import gc
import json
import tempfile
import unittest
import warnings
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from filingqa import embed, index, server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import scorer_store

NOW = datetime(2026, 12, 2, tzinfo=UTC)
HEADERS = {
    "Authorization": "Bearer token", "X-Request-Key": "key",
    "Accept": "application/json, text/event-stream",
}
SEARCH = {"name": "search_text", "arguments": {"query": "tariff", "tickers": ["AAA"]}}
FACTS = {"name": "get_facts", "arguments": {"tickers": ["AAA"], "metric": "revenue", "span": "year"}}


class UnavailableEmbedder(embed.FakeEmbedder):
    def embed(self, texts, kind, usage=None):
        if kind == "query":
            raise embed.EmbedError("embedding network error")
        return super().embed(texts, kind)


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store_path = scorer_store(self.root)
        self.embedder = embed.FakeEmbedder()
        self.index_path = self.root / "index.bin"
        index.build(self.store_path, self.index_path, self.embedder)
        self.ledger = Ledger(self.root / "ledger.sqlite")
        self.ledger.open_question("q", "key", tools.Scope(("AAA",), ("10-K", "10-Q")), 6, 24000, 60, NOW)

    def build_app(self, mode="vector", embedder=None, **options):
        settings = tools.SearchSettings(mode=mode, embedder=embedder or self.embedder,
                                        **options.pop("settings", {}))
        return server_mcp.build_app(self.store_path, self.ledger, "token", clock=lambda: NOW,
                                    settings=settings, **options)

    def call(self, client, params):
        response = client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]


class LedgerTimingTests(ServerCase):
    def test_a_served_search_stores_its_stage_timings(self):
        with TestClient(self.build_app(index_path=self.index_path)) as client:
            result = self.call(client, SEARCH)
        self.assertFalse(result["isError"])
        self.assertNotIn("timings", json.loads(result["content"][0]["text"]))
        timings, = self.ledger.timings("q")
        self.assertEqual(set(timings), {"embed", "index", "store"})
        self.assertTrue(all(isinstance(value, float) and value >= 0 for value in timings.values()))
        self.assertGreater(timings["index"], 0.0)
        setup, = self.ledger.server_setups("q")
        self.assertNotIn("timings", setup)
        self.assertIn("embedding", setup)

    def test_a_keyword_search_stores_timings_too(self):
        with TestClient(self.build_app(mode="any")) as client:
            self.assertFalse(self.call(client, SEARCH)["isError"])
        timings, = self.ledger.timings("q")
        self.assertEqual((timings["embed"], timings["index"]), (0.0, 0.0))

    def test_other_tools_store_no_timings(self):
        with TestClient(self.build_app(index_path=self.index_path)) as client:
            self.call(client, FACTS)
        self.assertEqual(self.ledger.timings("q"), [None])

    def test_an_embedding_failure_is_embedding_unavailable_with_no_timings(self):
        app = self.build_app(embedder=UnavailableEmbedder(), index_path=self.index_path)
        with TestClient(app) as client:
            result = self.call(client, SEARCH)
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["error"]["code"],
                         "embedding_unavailable")
        entry, = self.ledger.entries("q")
        self.assertEqual(entry["disposition"], "error")
        self.assertEqual(self.ledger.timings("q"), [None])

    def test_a_ledger_that_cannot_take_timings_does_not_fail_the_call(self):
        with mock.patch.object(self.ledger, "note_timings", side_effect=OSError("disk")), \
                TestClient(self.build_app(index_path=self.index_path)) as client:
            self.assertFalse(self.call(client, SEARCH)["isError"])
        self.assertEqual(self.ledger.entries("q")[0]["disposition"], "served")


class IndexClosingTests(ServerCase):
    def test_an_index_the_app_opened_is_closed_at_shutdown(self):
        app = self.build_app(index_path=self.index_path)
        opened = app.state.search_index
        with TestClient(app) as client:
            self.call(client, SEARCH)
            self.assertFalse(opened._file.closed)
        self.assertTrue(opened._file.closed)

    def test_an_index_passed_in_settings_stays_open(self):
        given = self.enterContext(closing(index.open_index(self.index_path)))
        app = self.build_app(settings={"index": given})
        with TestClient(app) as client:
            self.assertFalse(self.call(client, SEARCH)["isError"])
        self.assertFalse(given._file.closed)
        del app, client
        gc.collect()
        self.assertFalse(given._file.closed)

    def test_an_app_never_served_closes_its_index_when_dropped(self):
        app = self.build_app(index_path=self.index_path)
        opened = app.state.search_index
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            del app
            gc.collect()
        self.assertTrue(opened._file.closed)
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

    def test_a_keyword_app_without_an_index_shuts_down_cleanly(self):
        app = self.build_app(mode="any")
        with TestClient(app) as client:
            self.assertFalse(self.call(client, SEARCH)["isError"])
        self.assertIsNone(app.state.search_index)


if __name__ == "__main__":
    unittest.main()
