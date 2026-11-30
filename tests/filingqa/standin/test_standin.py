import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import search, server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
TOKEN = "standin-test-bearer-token"
KEY = "standin-test-request-key"


class ObservedApp:
    def __init__(self, app, started):
        self.app = app
        self.started = started
        self.methods = []

    def record_methods(self, body):
        if not body:
            return
        try:
            message = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        messages = message if isinstance(message, list) else [message]
        for item in messages:
            if isinstance(item, dict) and isinstance(item.get("method"), str):
                self.methods.append(item["method"])

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            async def lifespan_send(message):
                if message["type"] == "lifespan.startup.complete":
                    self.started.set()
                await send(message)
            await self.app(scope, receive, lifespan_send)
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def observed_receive():
            message = await receive()
            if message["type"] == "http.request":
                self.record_methods(message.get("body", b""))
            return message

        await self.app(scope, observed_receive, send)


@contextmanager
def running_server(app):
    import uvicorn

    started = threading.Event()
    observed = ObservedApp(app, started)
    config = uvicorn.Config(
        observed, host="127.0.0.1", port=0, log_level="critical", access_log=False, lifespan="on",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="standin-test-mcp", daemon=True)
    thread.start()
    try:
        if not started.wait(10):
            raise AssertionError("the in-process MCP server did not start")
        # uvicorn opens its listening socket only after the lifespan startup has completed,
        # so `servers` exists once `started` is true, not when the application reports startup.
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise AssertionError("the in-process MCP server did not bind a port")
            time.sleep(0.005)
        sockets = server.servers[0].sockets
        host, port = sockets[0].getsockname()[:2]
        yield observed, f"http://{host}:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(10)
        if thread.is_alive():
            raise AssertionError("the in-process MCP server did not stop")


class ScriptedProviderTests(unittest.TestCase):
    def test_real_mcp_listing_ordered_calls_response_shape_and_handle_substitution(self):
        with tempfile.TemporaryDirectory() as folder:
            extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            store_path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1])
            writable = sqlite3.connect(store_path)
            search.build_passages(writable)
            writable.commit()
            writable.close()
            ledger = Ledger(Path(folder) / "ledger.sqlite")
            scope = Scope(("NVDA",), ("10-K",))
            ledger.open_question("q-standin", KEY, scope, 8, 24000, 60, NOW)
            app = server_mcp.build_app(store_path, ledger, TOKEN, clock=lambda: NOW)
            script = {
                "calls": [
                    {"tool": "get_facts", "arguments": {
                        "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
                    }},
                    {"tool": "search_text", "arguments": {
                        "query": "operating", "tickers": ["NVDA"], "k": 1,
                    }},
                ],
                "reply": {
                    "sections": [{"kind": "summary", "blocks": [
                        {"type": "claim", "parts": [{"text": "Fact: "}, {"ref": "$handle:0:0"}]},
                        {"type": "claim", "parts": [{"text": "Text: "}, {"ref": "$handle:1:0"}]},
                    ]}],
                    "not_found": [],
                },
            }
            provider = standin.ScriptedProvider(script)
            with running_server(app) as (observed, mcp_url):
                request = {
                    "instructions": "Fetch before claiming.",
                    "input": "Question",
                    "store": False,
                    "tools": [{
                        "type": "mcp", "server_label": "filingqa-test", "server_url": mcp_url,
                        "headers": {
                            "Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY,
                        },
                        "allowed_tools": ["get_facts", "search_text"], "require_approval": "never",
                    }],
                    "text": {"format": {"type": "json_schema", "strict": True, "schema": {}}},
                }
                response = provider.create_response(request)

            self.assertEqual(observed.methods.count("tools/list"), 1)
            self.assertLess(observed.methods.index("tools/list"), observed.methods.index("tools/call"))
            self.assertEqual([method for method in observed.methods if method == "tools/call"], ["tools/call"] * 2)
            self.assertEqual(set(response), {"output"})
            # Items are found by type, never by position: the provider's response begins with
            # an mcp_list_tools item, and the message is the last item.
            types = [item["type"] for item in response["output"]]
            self.assertEqual(types[0], "mcp_list_tools")
            self.assertEqual(types[-1], "message")
            self.assertEqual([kind for kind in types if kind != "mcp_list_tools"],
                             ["mcp_call", "mcp_call", "message"])
            self.assertLess(types.index("mcp_list_tools"), types.index("mcp_call"))
            calls = [item for item in response["output"] if item["type"] == "mcp_call"]
            entries = ledger.entries("q-standin")
            self.assertEqual([entry["sequence"] for entry in entries], [1, 2])
            self.assertEqual([entry["tool"] for entry in entries], ["get_facts", "search_text"])
            payloads = []
            for index, (item, scripted, entry) in enumerate(zip(calls, script["calls"], entries, strict=True)):
                with self.subTest(call=index):
                    self.assertEqual(set(item), {
                        "type", "id", "server_label", "status", "name", "arguments", "output", "error",
                    })
                    self.assertEqual(item["type"], "mcp_call")
                    self.assertIsInstance(item["id"], str)
                    self.assertNotEqual(item["id"], "")
                    self.assertEqual(item["server_label"], "filingqa-test")
                    self.assertEqual(item["status"], "completed")
                    self.assertEqual(item["name"], scripted["tool"])
                    self.assertIsInstance(item["arguments"], str)
                    self.assertEqual(json.loads(item["arguments"]), scripted["arguments"])
                    self.assertIsNone(item["error"])
                    self.assertIsInstance(item["output"], str)
                    payload = json.loads(item["output"])
                    payloads.append(payload)
                    self.assertEqual(payload["v"], 1)
                    self.assertEqual(payload["call_id"], entry["call_id"])
                    self.assertEqual(payload["tool"], scripted["tool"])
                    self.assertEqual(item["output"], entry["payload"])
                    self.assertEqual(entry["disposition"], "served")
                    self.assertEqual(entry["arguments"], scripted["arguments"])
                    self.assertEqual(len(payload["items"]), 1)
                    self.assertEqual(payload["items"][0]["kind"], "evidence")
                    self.assertTrue(payload["items"][0]["handle"])
            self.assertNotEqual(calls[0]["id"], calls[1]["id"])
            expected_reply = {
                "sections": [{"kind": "summary", "blocks": [
                    {"type": "claim", "parts": [
                        {"text": "Fact: "}, {"ref": payloads[0]["items"][0]["handle"]},
                    ]},
                    {"type": "claim", "parts": [
                        {"text": "Text: "}, {"ref": payloads[1]["items"][0]["handle"]},
                    ]},
                ]}],
                "not_found": [],
            }
            message = response["output"][-1]
            self.assertEqual(set(message), {"type", "content"})
            self.assertEqual(message["type"], "message")
            self.assertEqual(len(message["content"]), 1)
            self.assertEqual(set(message["content"][0]), {"type", "text"})
            self.assertEqual(message["content"][0]["type"], "output_text")
            self.assertIsInstance(message["content"][0]["text"], str)
            self.assertEqual(json.loads(message["content"][0]["text"]), expected_reply)


if __name__ == "__main__":
    unittest.main()
