import hashlib
import json
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger, server_mcp, store, tools  # noqa: E402
import httpx2  # noqa: E402
import uvicorn  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing  # noqa: E402


TOKEN = "seam-front-token"
KEY = "seam-front-key"
ARGUMENTS = {
    "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
}


class ReadyServer(uvicorn.Server):
    def __init__(self, config):
        super().__init__(config)
        self.ready = threading.Event()

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            self.ready.set()


class RunningApp:
    def __init__(self, app):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.port = self.socket.getsockname()[1]
        self.server = ReadyServer(uvicorn.Config(app, log_level="critical", access_log=False))
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True,
        )

    def __enter__(self):
        self.thread.start()
        if not self.server.ready.wait(10):
            self.server.should_exit = True
            self.thread.join(10)
            self.socket.close()
            raise AssertionError("uvicorn did not start")
        return f"http://127.0.0.1:{self.port}/mcp"

    def __exit__(self, exc_type, exc_value, traceback):
        self.server.should_exit = True
        self.thread.join(10)
        self.socket.close()
        if self.thread.is_alive():
            raise AssertionError("uvicorn did not stop")


@asynccontextmanager
async def mcp_session(url):
    headers = {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY}
    async with httpx2.AsyncClient(headers=headers) as http_client:
        async with streamable_http_client(
            url, http_client=http_client, terminate_on_close=False,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


class ToolsLedgerFrontTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_emits_one_canonical_versioned_payload_and_a_matching_ledger_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            corpus = make_corpus(root, [make_filing(ACC1)])
            store_path = root / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1])
            book = ledger.Ledger(root / "ledger.sqlite")
            scope = tools.Scope(tickers=("NVDA",), forms=("10-K",))
            now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
            book.open_question("q-front", KEY, scope, 2, 6000, 60, now)
            app = server_mcp.build_app(store_path, book, TOKEN, clock=lambda: now)

            with RunningApp(app) as url:
                async with mcp_session(url) as session:
                    response = await session.call_tool("get_facts", ARGUMENTS)

            self.assertFalse(response.is_error)
            self.assertEqual(len(response.content), 1)
            self.assertEqual(response.content[0].type, "text")
            emitted = response.content[0].text
            parsed = json.loads(emitted)
            self.assertEqual(set(parsed), {"v", "call_id", "tool", "items", "left_out"})
            self.assertEqual(parsed["v"], 1)
            self.assertEqual(parsed["tool"], "get_facts")
            self.assertIsNone(parsed["left_out"])
            self.assertEqual(
                emitted.encode(),
                json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(),
            )
            self.assertEqual(len(parsed["items"]), 1)
            item = parsed["items"][0]
            self.assertEqual(set(item), {
                "kind", "handle", "ticker", "metric", "span", "period_start", "period_end",
                "unit", "value", "tag", "rule", "accession", "filed", "restated_in",
            })
            self.assertEqual(item, {
                "kind": "evidence", "handle": item["handle"], "ticker": "NVDA",
                "metric": "revenue", "span": "year", "period_start": "2025-01-27",
                "period_end": "2026-01-25", "unit": "USD", "value": "120",
                "tag": "us-gaap:Revenues", "rule": "first", "accession": ACC1,
                "filed": "2026-02-25", "restated_in": [],
            })
            self.assertTrue(item["handle"].startswith("F-"))
            self.assertEqual(len(item["handle"]), 18)

            entries = book.entries("q-front")
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["call_id"], parsed["call_id"])
            self.assertEqual(entries[0]["disposition"], "served")
            self.assertEqual(entries[0]["payload"], emitted)
            self.assertEqual(entries[0]["payload_sha256"], hashlib.sha256(emitted.encode()).hexdigest())
            self.assertEqual(entries[0]["handles"], [item["handle"]])


if __name__ == "__main__":
    unittest.main()
