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
from filingqa import ledger, receipt, server_mcp, store, tools  # noqa: E402
import httpx2  # noqa: E402
import uvicorn  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing  # noqa: E402


TOKEN = "seam-crossing-token"
KEY = "seam-crossing-key"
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


class ToolsLedgerCrossingTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_server_output_crosses_ledger_entries_into_receipt_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            corpus = make_corpus(root, [make_filing(ACC1)])
            store_path = root / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1])
            book = ledger.Ledger(root / "ledger.sqlite")
            scope = tools.Scope(tickers=("NVDA",), forms=("10-K",))
            now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
            book.open_question("q-crossing", KEY, scope, 2, 6000, 60, now)
            app = server_mcp.build_app(store_path, book, TOKEN, clock=lambda: now)

            with RunningApp(app) as url:
                async with mcp_session(url) as session:
                    response = await session.call_tool("get_facts", ARGUMENTS)

            self.assertEqual(len(response.content), 1)
            emitted = response.content[0].text
            parsed = json.loads(emitted)
            entries = book.entries("q-crossing")
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["call_id"], parsed["call_id"])
            self.assertEqual(entries[0]["disposition"], "served")
            self.assertEqual(entries[0]["payload"], emitted)
            self.assertEqual(entries[0]["payload_sha256"], hashlib.sha256(emitted.encode()).hexdigest())
            provider_response = {"output": [
                {
                    "type": "mcp_call", "id": "provider-crossing", "server_label": "filingqa",
                    "status": "completed", "name": "get_facts",
                    "arguments": json.dumps(ARGUMENTS, sort_keys=True, separators=(",", ":")),
                    "output": emitted, "error": None,
                },
                {"type": "message", "content": []},
            ]}

            evidence = receipt.served_evidence(provider_response, entries)
            self.assertEqual(evidence, {parsed["items"][0]["handle"]: parsed["items"][0]})
            self.assertEqual(list(evidence), entries[0]["handles"])
            self.assertEqual(evidence[parsed["items"][0]["handle"]]["value"], "120")
            self.assertEqual(
                evidence[parsed["items"][0]["handle"]]["accession"], ACC1,
            )


if __name__ == "__main__":
    unittest.main()
