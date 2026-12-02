"""SI4 drives the public MCP client against the ASGI app in process."""

import tempfile
import unittest
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx2
from mcp import MCPError
from starlette.testclient import TestClient

from filingqa import server_mcp, standin
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.support.s1b import build_store, filing


class RefusalTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = datetime(2026, 12, 2, tzinfo=UTC)
        self.ledger = Ledger(root / "ledger.sqlite")
        self.ledger.open_question("q-live", "live-key", Scope(("AAA",), ("10-K",)), 2, 6000, 30, self.now)
        store = build_store(root / "store.sqlite", [
            filing("0000000001-25-000001", "AAA", "10-K", "2025-02-10", ["Tariffs raised costs."]),
        ])
        app = server_mcp.build_app(store, self.ledger, "test-token", clock=lambda: self.now)
        server = self.enterContext(TestClient(app))

        def send(request):
            response = server.request(request.method, request.url.raw_path.decode(),
                                      headers=request.headers, content=request.content)
            # A response hook runs before httpx has read the network body.
            return httpx2.Response(response.status_code, headers=response.headers,
                                   stream=httpx2.ByteStream(response.content))

        self.enterContext(patch.object(standin, "create_mcp_http_client",
                          partial(httpx2.AsyncClient, transport=httpx2.MockTransport(send))))

    def run_key(self, key, token="test-token", calls=()):
        return standin.run_calls({
            "server_url": "http://testserver/mcp", "server_label": "qa",
            "headers": {"Authorization": f"Bearer {token}", "X-Request-Key": key},
        }, list(calls))

    def assert_refusal(self, key, reason, token="test-token"):
        with self.assertRaises(Exception) as raised:
            self.run_key(key, token)
        self.assertNotIsInstance(raised.exception, BaseExceptionGroup)
        self.assertIsInstance(raised.exception, standin.ToolServerRefused)
        self.assertEqual(raised.exception.reason, reason)

    def test_unknown_key_reason(self):
        self.assert_refusal("unknown", "unknown_key")

    def test_wrong_token_fallback(self):
        self.assert_refusal("live-key", "http_401", token="wrong")

    def test_closed_key_reason(self):
        self.ledger.close("q-live", self.now)
        self.assert_refusal("live-key", "closed")

    def test_empty_403_on_spent_key_listing(self):
        self.ledger.mark_spent("q-live")
        self.assert_refusal("live-key", "http_403")

    def test_auth_response_with_json(self):
        for status, body, reason in ((401, {"error": "bad_token"}, "bad_token"),
                                     (403, {"message": "forbidden"}, "http_403")):
            with self.subTest(status=status):
                transport = httpx2.MockTransport(lambda request: httpx2.Response(status, json=body))
                factory = partial(httpx2.AsyncClient, transport=transport)
                with patch.object(standin, "create_mcp_http_client", factory):
                    self.assert_refusal("live-key", reason)

    def test_nested_refusal_reaches_caller_ungrouped(self):
        # SDK task-group depth can differ between transport versions. Exercise the
        # real client session with a transport that propagates a nested refusal.
        def send(request):
            refusal = standin.ToolServerRefused("expired")
            raise ExceptionGroup("transport", [ExceptionGroup("reader", [refusal]),
                                               standin.ToolServerRefused("closed")])

        factory = partial(httpx2.AsyncClient, transport=httpx2.MockTransport(send))
        with patch.object(standin, "create_mcp_http_client", factory):
            self.assert_refusal("live-key", "expired")

    def test_http_500_remains_an_mcp_error(self):
        """DELIBERATE PIN. A server error with an error field follows the SDK error path."""
        transport = httpx2.MockTransport(lambda request: httpx2.Response(500, json={"error": "closed"}))
        factory = partial(httpx2.AsyncClient, transport=transport)
        caught = False
        with patch.object(standin, "create_mcp_http_client", factory):
            try:
                self.run_key("live-key")
            except* MCPError:
                caught = True
        self.assertTrue(caught)

    def test_good_key_lists_and_calls_tools(self):
        """DELIBERATE PIN. A live key lists the tools and runs a real search."""
        action = {"tool": "search_text", "arguments": {"query": "tariffs", "tickers": ["AAA"], "k": 1}}
        listing, result = self.run_key("live-key", calls=[action])
        self.assertEqual(listing["type"], "mcp_list_tools")
        self.assertIn("get_facts", [tool["name"] for tool in listing["tools"]])
        self.assertEqual((result["name"], result["status"]), ("search_text", "completed"))
        entry, = self.ledger.entries("q-live")
        self.assertEqual(entry["disposition"], "served")
