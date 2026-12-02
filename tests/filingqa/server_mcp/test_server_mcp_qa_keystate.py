"""MC19 exposes a refused key's state at the MCP HTTP boundary."""

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from starlette.testclient import TestClient

from filingqa import server_mcp
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.support.s1b import build_store


class KeyStateTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "private-ledger.sqlite"
        self.ledger = Ledger(self.path)
        self.now = datetime(2026, 12, 2, tzinfo=UTC)
        app = server_mcp.build_app(build_store(root / "store.sqlite", []), self.ledger,
                                   "fixture-token", clock=lambda: self.now)
        self.client = self.enterContext(TestClient(app))

    def open_key(self):
        self.ledger.open_question("q-fixture", "fixture-key", Scope((), ("10-K",)),
                                  2, 6000, 30, self.now)

    def initialize(self, token="fixture-token"):
        return self.client.post("/mcp", headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}", "X-Request-Key": "fixture-key",
        }, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "qa", "version": "1"},
        }})

    def assert_refused(self, reason):
        response = self.initialize()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers.get("content-type", "").split(";")[0], "application/json")
        self.assertNotIn(str(self.path), response.text)
        self.assertEqual(response.json(), {"error": reason})

    def test_unknown_key(self):
        self.assert_refused("unknown_key")

    def test_closed_key(self):
        self.open_key()
        self.ledger.close("q-fixture", self.now)
        self.assert_refused("closed")

    def test_expired_key(self):
        self.open_key()
        self.now += timedelta(seconds=30)
        self.assert_refused("expired")

    def test_live_key(self):
        """DELIBERATE PIN. A live question completes the MCP handshake."""
        self.open_key()
        response = self.initialize()
        self.assertEqual(response.status_code, 200)
        self.assertIn("serverInfo", response.json()["result"])

    def test_wrong_token(self):
        """DELIBERATE PIN. An invalid bearer gets 401 even for an unknown key."""
        self.assertEqual(self.initialize("wrong-token").status_code, 401)

    def test_a_refused_bearer_gets_no_body_and_names_no_key_state(self):
        """The 401 carries no JSON error body: only a valid bearer is told a key's state."""
        for label, open_first in (("unknown key", False), ("live key", True)):
            with self.subTest(label):
                if open_first:
                    self.open_key()
                response = self.initialize("wrong-token")
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.content, b"")
                self.assertNotIn("application/json", response.headers.get("content-type", ""))
                self.assertNotIn(str(self.path), response.text)
