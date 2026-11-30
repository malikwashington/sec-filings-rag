import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
KEY = "reply-record-front-key"
TOKEN = "reply-record-front-token"


@contextmanager
def running_server(app):
    import uvicorn

    started = threading.Event()

    async def lifespan_observer(scope, receive, send):
        if scope["type"] != "lifespan":
            await app(scope, receive, send)
            return
        async def observed_send(message):
            if message["type"] == "lifespan.startup.complete":
                started.set()
            await send(message)
        await app(scope, receive, observed_send)

    server = uvicorn.Server(uvicorn.Config(
        lifespan_observer, host="127.0.0.1", port=0, log_level="critical", access_log=False, lifespan="on",
    ))
    thread = threading.Thread(target=server.run, name="reply-record-front", daemon=True)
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
        host, port = server.servers[0].sockets[0].getsockname()[:2]
        yield f"http://{host}:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(10)
        if thread.is_alive():
            raise AssertionError("the in-process MCP server did not stop")


class ProviderResponseFrontTests(unittest.TestCase):
    def test_scripted_provider_emits_the_documented_receipt_and_reply_shape(self):
        with tempfile.TemporaryDirectory() as folder:
            extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            store_path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1])
            ledger = Ledger(Path(folder) / "ledger.sqlite")
            ledger.open_question("q-front", KEY, Scope(("NVDA",), ("10-K",)), 8, 24000, 60, NOW)
            app = server_mcp.build_app(store_path, ledger, TOKEN, clock=lambda: NOW)
            script = {
                "calls": [{"tool": "get_facts", "arguments": {
                    "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
                }}],
                "reply": {
                    "sections": [{"kind": "summary", "blocks": [
                        {"type": "claim", "parts": [{"text": "Revenue: "}, {"ref": "$handle:0:0"}]},
                    ]}],
                    "not_found": [],
                },
            }
            with running_server(app) as mcp_url:
                request = {
                    "instructions": "Fetch before claiming.", "input": "Question", "store": False,
                    "tools": [{
                        "type": "mcp", "server_label": "filingqa", "server_url": mcp_url,
                        "headers": {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY},
                        "allowed_tools": ["get_facts", "search_text"], "require_approval": "never",
                    }],
                    "text": {"format": {"type": "json_schema", "strict": True, "schema": {}}},
                }
                response = standin.ScriptedProvider(script).create_response(request)
            self.assertEqual(set(response), {"output"})
            # Items are found by type, never by position: the provider's response begins with
            # an mcp_list_tools item, and the message is the last item.
            types = [item["type"] for item in response["output"]]
            self.assertEqual([kind for kind in types if kind != "mcp_list_tools"], ["mcp_call", "message"])
            self.assertEqual(types[-1], "message")
            call = next(item for item in response["output"] if item["type"] == "mcp_call")
            message = response["output"][-1]
            self.assertEqual(set(call), {
                "type", "id", "server_label", "status", "name", "arguments", "output", "error",
            })
            self.assertEqual(call["type"], "mcp_call")
            self.assertEqual(call["server_label"], "filingqa")
            self.assertEqual(call["status"], "completed")
            self.assertEqual(call["name"], "get_facts")
            self.assertEqual(json.loads(call["arguments"]), script["calls"][0]["arguments"])
            self.assertIsNone(call["error"])
            payload = json.loads(call["output"])
            self.assertEqual(set(payload), {"v", "call_id", "tool", "items", "left_out"})
            self.assertEqual(payload["v"], 1)
            self.assertEqual(payload["tool"], "get_facts")
            self.assertEqual(len(payload["items"]), 1)
            self.assertEqual(payload["items"][0]["value"], "120")
            entry = ledger.entries("q-front")[0]
            self.assertEqual(call["output"], entry["payload"])
            self.assertEqual(message["type"], "message")
            self.assertEqual(len(message["content"]), 1)
            self.assertEqual(message["content"][0]["type"], "output_text")
            reply = json.loads(message["content"][0]["text"])
            self.assertEqual(reply["sections"][0]["blocks"][0]["parts"][1]["ref"],
                             payload["items"][0]["handle"])
            self.assertEqual(reply["not_found"], [])


if __name__ == "__main__":
    unittest.main()
