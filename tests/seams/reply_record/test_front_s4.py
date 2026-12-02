"""S4 reply_record front: ScriptedProvider returns a served C- item and cites it."""
import json
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ACC = "0000063908-26-000035"
KEY = "made-up-reply-record-s4-key"
TOKEN = "made-up-reply-record-s4-token"


def make_store(root):
    def figure(tag, text):
        return (f'<ix:nonFraction name="{tag}" contextRef="fy" unitRef="usd" '
                f'scale="6">{text}</ix:nonFraction>')
    context = """<xbrli:context id="fy"><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>"""
    rows = [("Operating income", figure("us-gaap:OperatingIncomeLoss", "12,393")),
            ("Depreciation and amortization", figure("us-gaap:DepreciationAndAmortization", "2,199"))]
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:xbrli="{XBRLI}"
 xmlns:iso4217="{ISO4217}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body>
<ix:header>{UNIT_DECLARATIONS}{context}</ix:header><p>CONSOLIDATED STATEMENTS OF INCOME</p>
<table>{''.join(f'<tr><td>{label}</td><td>{value}</td></tr>' for label, value in rows)}</table>
</body></html>""".encode()
    spec = make_filing(ACC, extraction=extract(page.decode()), page=page, ticker="MCD",
                       filed="2026-02-24", period_end="2025-12-31")
    corpus = make_corpus(root / "corpus", [spec])
    path = root / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, path, [ACC])
    return path


@contextmanager
def running(app):
    import uvicorn

    started = threading.Event()

    async def observed(scope, receive, send):
        if scope["type"] != "lifespan":
            await app(scope, receive, send)
            return

        async def sending(message):
            if message["type"] == "lifespan.startup.complete":
                started.set()
            await send(message)
        await app(scope, receive, sending)

    server = uvicorn.Server(uvicorn.Config(observed, host="127.0.0.1", port=0, log_level="critical",
                                           access_log=False, lifespan="on"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    host, port = sock.getsockname()
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        if not started.wait(10):
            raise AssertionError("MCP server did not start")
        yield f"http://{host}:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
        if thread.is_alive():
            raise AssertionError("MCP server did not stop")


class ProviderResponseFrontS4Tests(unittest.TestCase):
    def test_scripted_response_cites_the_computed_handle_it_received(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store_path = make_store(root)
            question_ledger = Ledger(root / "ledger.sqlite")
            question_ledger.open_question("q-s4-front", KEY, Scope(("MCD",), ("10-K",)),
                                          8, 24000, 300, NOW)
            app = server_mcp.build_app(store_path, question_ledger, TOKEN, clock=lambda: NOW)
            script = {
                "calls": [{"tool": "get_facts", "arguments": {
                    "tickers": ["MCD"], "metric": "ebitda", "span": "year", "period_end": "2025-12-31",
                }}],
                "reply": {"sections": [{"kind": "summary", "blocks": [{"type": "claim", "parts": [
                    {"text": "EBITDA, computed by us, was "}, {"ref": "$handle:0:0"}, {"text": "."},
                ]}]}], "not_found": []},
            }
            request = {
                "instructions": "Use served evidence.", "input": "Question", "store": False,
                "tools": [{"type": "mcp", "server_label": "filings", "server_url": "",
                           "headers": {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY},
                           "allowed_tools": ["get_facts", "search_text"], "require_approval": "never"}],
                "text": {"format": {"type": "json_schema", "strict": True, "schema": {}}},
            }
            with running(app) as url:
                request["tools"][0]["server_url"] = url
                response = standin.ScriptedProvider(script).create_response(request)
            call = next(item for item in response["output"] if item["type"] == "mcp_call")
            self.assertEqual((call["status"], call["error"], call["name"]), ("completed", None, "get_facts"))
            payload = json.loads(call["output"])
            self.assertEqual(len(payload["items"]), 1)
            item = payload["items"][0]
            self.assertEqual((item["value"], item["unit"], item["metric"]), ("14592000000", "USD", "ebitda"))
            self.assertRegex(item["handle"], r"\AC-[0-9a-f]{16}\Z")
            reply = json.loads(response["output"][-1]["content"][0]["text"])
            self.assertEqual(reply["sections"][0]["blocks"][0]["parts"][1]["ref"], item["handle"])
            self.assertEqual(call["output"], question_ledger.entries("q-s4-front")[0]["payload"])


if __name__ == "__main__":
    unittest.main()
