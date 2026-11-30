import asyncio
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ask, ledger, record, search, server_mcp, standin, store, tools  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_extraction, make_filing  # noqa: E402

NODE = shutil.which("node")
NOW = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
PROSE = "Export control restrictions apply to certain markets. Management describes the effect on operations."


class CountingProvider:
    def __init__(self, script):
        self.provider = standin.ScriptedProvider(script)
        self.calls = 0

    def create_response(self, request):
        self.calls += 1
        return self.provider.create_response(request)


@contextmanager
def loopback_server(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def handle_asgi(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            parsed = urlsplit(self.path)
            messages = []
            sent_request = False

            async def receive():
                nonlocal sent_request
                if not sent_request:
                    sent_request = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)

            scope = {
                "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1", "method": self.command, "scheme": "http",
                "path": unquote(parsed.path), "raw_path": parsed.path.encode("ascii"),
                "query_string": parsed.query.encode("ascii"),
                "headers": [(key.lower().encode(), value.encode())
                            for key, value in self.headers.items()],
                "client": self.client_address, "server": self.server.server_address,
            }
            asyncio.run(app(scope, receive, send))
            start = next(message for message in messages if message["type"] == "http.response.start")
            response = b"".join(message.get("body", b"") for message in messages
                                if message["type"] == "http.response.body")
            self.send_response(start["status"])
            for key, value in start["headers"]:
                self.send_header(key.decode(), value.decode())
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        do_GET = handle_asgi
        do_POST = handle_asgi

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/mcp"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@unittest.skipUnless(NODE, "Node.js is not installed; record/report crossing needs node")
class RecordReportCrossingTests(unittest.TestCase):
    def test_real_store_standin_record_and_report_cross_the_seam(self):
        with tempfile.TemporaryDirectory() as folder:
            first_extraction, first_page = make_extraction(
                values=("120",), prior_values=("100",), prose_text=PROSE,
            )
            second_extraction, second_page = make_extraction(
                values=("220",), prior_values=("120",), prose_text=PROSE,
            )
            specs = [
                make_filing(ACC1, extraction=first_extraction, page=first_page,
                            filed="2025-02-26", period_end="2025-01-26"),
                make_filing(ACC2, extraction=second_extraction, page=second_page),
            ]
            corpus = make_corpus(Path(folder), specs)
            store_path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1, ACC2])
            with sqlite3.connect(store_path) as db:
                search.build_passages(db)
            question_ledger = ledger.Ledger(Path(folder) / "ledger.sqlite")
            records = Path(folder) / "records"
            records.mkdir()
            app = server_mcp.build_app(store_path, question_ledger, "seam-token", clock=lambda: NOW)
            script = {
                "calls": [
                    {"tool": "get_facts", "arguments": {"tickers": ["NVDA"], "metric": "revenue",
                                                        "span": "year", "period_end": "2026-01-25"}},
                    {"tool": "search_text", "arguments": {"query": "export control restrictions",
                                                          "tickers": ["NVDA"], "k": 1}},
                ],
                "reply": {"sections": [{"kind": "summary", "blocks": [
                    {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}]},
                    {"type": "claim", "parts": [{"text": "The filing states "}, {"ref": "$handle:1:0"}]},
                ]}], "not_found": []},
            }
            provider = CountingProvider(script)
            with loopback_server(app) as mcp_url:
                emitted = ask.ask(
                    "Revenue and export controls", tools.Scope(("NVDA",), ("10-K",)),
                    "submission-seam", provider, store_path, question_ledger, records, mcp_url,
                    "seam-token", {"max_tool_calls": 8, "max_result_chars": 24000}, now=lambda: NOW,
                )
            self.assertEqual(provider.calls, 1)
            self.assertEqual((emitted["status"], emitted["outcome"]), ("ok", "answered"))
            path = record.write_record(emitted, records)
            self.assertEqual(path.read_bytes(), json.dumps(
                emitted, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8"))
            fact = emitted["sections"][0]["blocks"][0]["parts"][1]["rendered"]
            text = emitted["sections"][0]["blocks"][1]["parts"][1]["rendered"]
            self.assertEqual(fact["value"], "120")
            self.assertEqual(text["quote"], PROSE[:len(text["quote"])])

            renderer = (ROOT / "web" / "report" / "render.mjs").as_uri()
            source = f"""
import {{readFileSync}} from 'node:fs';
import {{renderReport}} from {json.dumps(renderer)};
const saved = JSON.parse(readFileSync({json.dumps(str(path))}, 'utf8'));
process.stdout.write(renderReport(saved));
"""
            completed = subprocess.run([NODE, "--input-type=module", "--eval", source],
                                       capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn(fact["display"], completed.stdout)
            self.assertIn(text["quote"], completed.stdout)


if __name__ == "__main__":
    unittest.main()
