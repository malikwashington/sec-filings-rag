import hashlib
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
from filingqa import facts, receipt, record, server_mcp, standin, store  # noqa: E402
from filingqa.check import check  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
KEY = "reply-record-crossing-key"
TOKEN = "reply-record-crossing-token"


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
    thread = threading.Thread(target=server.run, name="reply-record-crossing", daemon=True)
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


class ReplyRecordCrossingTests(unittest.TestCase):
    def test_actual_provider_output_crosses_receipt_check_and_record(self):
        with tempfile.TemporaryDirectory() as folder:
            extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            store_path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1])
            scope = Scope(("NVDA",), ("10-K",))
            ledger = Ledger(Path(folder) / "ledger.sqlite")
            ledger.open_question("q-crossing", KEY, scope, 8, 24000, 60, NOW)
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
                provider_request = {
                    "instructions": "Fetch before claiming.", "input": "Question", "store": False,
                    "tools": [{
                        "type": "mcp", "server_label": "filingqa", "server_url": mcp_url,
                        "headers": {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY},
                        "allowed_tools": ["get_facts", "search_text"], "require_approval": "never",
                    }],
                    "text": {"format": {"type": "json_schema", "strict": True, "schema": {}}},
                }
                response = standin.ScriptedProvider(script).create_response(provider_request)
            ledger.close("q-crossing", NOW)
            entries = ledger.entries("q-crossing")
            self.assertEqual(len(entries), 1)
            evidence = receipt.served_evidence(response, entries)
            # Items are found by type: the provider's response begins with an mcp_list_tools item.
            calls = [item for item in response["output"] if item["type"] == "mcp_call"]
            self.assertEqual(len(calls), 1)
            self.assertEqual(list(evidence), [json.loads(calls[0]["output"])["items"][0]["handle"]])
            self.assertEqual(response["output"][-1]["type"], "message")
            reply = json.loads(response["output"][-1]["content"][0]["text"])
            checked = check(reply, evidence)
            self.assertTrue(checked["schema_ok"])
            self.assertEqual(checked["rejected"], [])
            self.assertEqual(checked["outcome"], "answered")
            db = store.open_store(store_path)
            self.addCleanup(db.close)
            # build_record takes the caller's copy of the request, which carries the record's
            # metadata as top-level keys (section 7); the provider was sent none of them.
            settings = {"max_tool_calls": 8, "max_result_chars": 24000}
            key_sha256 = hashlib.sha256(KEY.encode()).hexdigest()
            record_request = dict(
                provider_request, model="stand-in", instructions_version="s1-1", settings=settings,
                submission_id="submission-crossing", key_sha256=key_sha256,
            )
            self.assertEqual(set(record_request) - set(provider_request),
                             {"model", "instructions_version", "settings", "submission_id", "key_sha256"})
            built = record.build_record(
                "Question", "q-crossing", scope, record_request, response, "ok", None,
                entries, evidence, checked, db, NOW,
            )
            self.assertEqual(
                (built["submission_id"], built["instructions_version"], built["model"], built["settings"],
                 built["key_sha256"]),
                ("submission-crossing", "s1-1", "stand-in", settings, key_sha256),
            )
            self.assertEqual(built["store_sha256"], store.fingerprint(store_path))
            self.assertEqual(built["store_sha256"], entries[0]["store_sha256"])
            self.assertEqual(built["status"], "ok")
            self.assertEqual(built["outcome"], "answered")
            self.assertEqual(built["reply"], reply)
            self.assertIs(built["ledger"][0]["matched"], True)
            part = built["sections"][0]["blocks"][0]["parts"][1]
            original_item = facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"])[0]
            self.assertEqual(part["ref"], original_item["handle"])
            self.assertEqual(part["rendered"], {
                "kind": "fact", "value": "120", "unit": "USD", "scale": "units", "display": "120",
                "display_source": "cell", "company": "NVDA", "metric": "revenue",
                "period_start": "2025-01-27", "period_end": "2026-01-25", "accession": ACC1,
                "filed": "2026-02-25",
                "sec_url": f"https://www.sec.gov/Archives/edgar/data/1045810/{ACC1.replace('-', '')}/filing.htm",
                "location": {"block": 1, "row": 2, "position": 1},
                "label": "Revenue",
            })
            records = Path(folder) / "records"
            records.mkdir()
            output = record.write_record(built, records)
            self.assertEqual(json.loads(output.read_bytes()), built)
            self.assertNotIn(KEY, output.read_text())


if __name__ == "__main__":
    unittest.main()
