"""MC20 carries a query embedding failure through MCP and into the call ledger."""
import json
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from starlette.testclient import TestClient

from filingqa import embed, index, server_mcp, tools
from filingqa.ledger import Ledger
from tests.support.s1b import scorer_store


class UnavailableEmbedder(embed.FakeEmbedder):
    def embed(self, texts, kind):
        if kind == "query":
            raise embed.EmbedError("embedding network error")
        return super().embed(texts, kind)


class EmbeddingErrorTests(unittest.TestCase):
    def test_query_failure_reaches_the_caller_and_the_ledger(self):
        """DELIBERATE PIN. A failed query gets the retryable embedding message and an error row."""
        root = Path(self.enterContext(TemporaryDirectory()))
        store_path = scorer_store(root)
        fake = UnavailableEmbedder()
        path = root / "index.bin"
        index.build(store_path, path, fake)
        opened = self.enterContext(closing(index.open_index(path)))
        ledger = Ledger(root / "ledger.sqlite")
        now = datetime(2026, 12, 1, tzinfo=UTC)
        ledger.open_question("q", "key", tools.Scope(("AAA",), ("10-K",)), 4, 12000, 60, now)
        app = server_mcp.build_app(store_path, ledger, "token", clock=lambda: now,
                                   settings=tools.SearchSettings(mode="vector", embedder=fake, index=opened))
        with TestClient(app) as client:
            response = client.post("/mcp", headers={
                "Authorization": "Bearer token", "X-Request-Key": "key",
                "Accept": "application/json, text/event-stream",
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "search_text", "arguments": {"query": "tariff", "tickers": ["AAA"]}}})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "embedding_unavailable")
        self.assertEqual(payload["error"]["message"], "the query could not be embedded; try again")
        entry, = ledger.entries("q")
        self.assertEqual(entry["call_id"], payload["call_id"])
        self.assertEqual(entry["disposition"], "error")
        self.assertEqual(json.loads(entry["payload"]), payload)
