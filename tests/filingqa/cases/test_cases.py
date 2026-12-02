import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "s1"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
from filingqa import ask, facts, ledger, search, server_mcp, standin, store, tools  # noqa: E402
from tests.support.s1 import ACC1, ACC2  # noqa: E402

NODE = shutil.which("node")
NOW = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
HANDLE = re.compile(r"^S-([^/]+)/(\d+)@(\d+)-(\d+)$")


class CountingProvider:
    def __init__(self, script):
        self.provider = standin.ScriptedProvider(script)
        self.calls = 0

    def create_response(self, request):
        self.calls += 1
        return self.provider.create_response(request)


class OutsideIntervalProvider(CountingProvider):
    def create_response(self, request):
        response = super().create_response(request)
        # Items are found by type: the response begins with an mcp_list_tools item.
        call = next(item for item in response["output"] if item["type"] == "mcp_call")
        served = json.loads(call["output"])
        handle = served["items"][0]["handle"]
        end = int(HANDLE.match(handle).group(4))
        message = next(item for item in response["output"] if item["type"] == "message")
        reply = json.loads(message["content"][0]["text"])
        reply["sections"][0]["blocks"][0]["parts"] = [
            {"text": "The company describes its exposure: "},
            {"ref": handle, "start": end, "end": end + 50},
        ]
        message["content"][0]["text"] = json.dumps(
            reply, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return response


@contextmanager
def loopback_server(app):
    """Serve the ASGI application on a loopback port with uvicorn, which runs the lifespan
    protocol the MCP application needs and keeps one event loop for all requests."""
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="critical", access_log=False, lifespan="on",
    ))
    thread = threading.Thread(target=server.run, name="s1-cases-mcp", daemon=True)
    thread.start()
    try:
        # uvicorn sets `started` once the lifespan startup is complete and its socket is bound.
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise AssertionError("the in-process MCP server did not start")
            time.sleep(0.005)
        host, port = server.servers[0].sockets[0].getsockname()[:2]
        yield f"http://{host}:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(10)
        if thread.is_alive():
            raise AssertionError("the in-process MCP server did not stop")


def fact_script(period_end, ref="$handle:0:0", text="Revenue for the fiscal year was "):
    return {
        "calls": [{"tool": "get_facts", "arguments": {
            "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": period_end,
        }}],
        "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": text}, {"ref": ref}, {"text": "."}]},
        ]}], "not_found": []},
    }


def search_script():
    return {
        "calls": [{"tool": "search_text", "arguments": {
            "query": "export control restrictions", "tickers": ["NVDA"], "k": 10,
        }}],
        "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "The company describes its exposure: "},
                                        {"ref": "$handle:0:0"}]},
        ]}], "not_found": []},
    }


class HandCheckedCaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = self.root / "store.sqlite"
        with mock.patch.multiple(
            ce,
            ROOT=FIXTURES,
            CATALOG=FIXTURES / "catalog.sqlite",
            PINS=FIXTURES / "page_readings.jsonl",
            PIN_LOG=FIXTURES / "pins.jsonl",
            AUDIT=FIXTURES / "check_extraction",
        ):
            store.load(FIXTURES / "extractions", self.store_path, [ACC1, ACC2])
        with closing(sqlite3.connect(self.store_path)) as db, db:
            search.build_passages(db)
        self.ledger = ledger.Ledger(self.root / "ledger.sqlite")
        self.records = self.root / "records"
        self.records.mkdir()
        app = server_mcp.build_app(self.store_path, self.ledger, "s1-test-token", clock=lambda: NOW)
        server = loopback_server(app)
        self.mcp_url = server.__enter__()
        self.addCleanup(lambda: server.__exit__(None, None, None))

    def run_provider(self, provider, submission_id, question):
        result = ask.ask(
            question, tools.Scope(("NVDA",), ("10-K",)), submission_id, provider,
            self.store_path, self.ledger, self.records, self.mcp_url, "s1-test-token",
            {"max_tool_calls": 8, "max_result_chars": 24000}, now=lambda: NOW,
        )
        self.assertEqual(provider.calls, 1)
        self.assertEqual(result["status"], "ok")
        return result

    def run_script(self, script, submission_id, question):
        return self.run_provider(CountingProvider(script), submission_id, question)

    def payload_items(self, result, call=0):
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["sequence"], 1)
        self.assertEqual(entries[0]["disposition"], "served")
        return json.loads(entries[call]["payload"])["items"]

    def render(self, result):
        path = self.records / f"{result['question_id']}.json"
        self.assertTrue(path.is_file())
        if not NODE:
            # Every assertion up to the rendering has run; only the report itself needs Node.
            self.skipTest("Node.js is not installed; the report was not rendered")
        renderer = (ROOT / "web" / "report" / "render.mjs").as_uri()
        source = f"""
import {{readFileSync}} from 'node:fs';
import {{renderReport}} from {json.dumps(renderer)};
process.stdout.write(renderReport(JSON.parse(readFileSync({json.dumps(str(path))}, 'utf8'))));
"""
        completed = subprocess.run([NODE, "--input-type=module", "--eval", source],
                                   capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotRegex(completed.stdout, r"unsupported record version")
        return completed.stdout

    def block_text(self, accession, block):
        db = store.open_store(self.store_path)
        self.addCleanup(db.close)
        row = db.execute("SELECT text FROM block WHERE accession=? AND ordinal=?",
                         (accession, block)).fetchone()
        self.assertIsNotNone(row)
        return row[0]

    def test_case_a_latest_figure_end_to_end(self):
        result = self.run_script(
            fact_script("2026-01-25"), "case-a", "What was NVIDIA's revenue in its latest fiscal year?"
        )
        self.assertEqual(result["outcome"], "answered")
        item = self.payload_items(result)[0]
        self.assertEqual(
            {key: item[key] for key in ("value", "unit", "period_start", "period_end", "accession", "restated_in")},
            {"value": "215938000000", "unit": "USD", "period_start": "2025-01-27",
             "period_end": "2026-01-25", "accession": ACC2, "restated_in": []},
        )
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual((rendered["display"], rendered["scale"], rendered["unit"]),
                         ("215,938", "millions", "USD"))
        self.assertEqual(rendered["location"], {"block": 41, "row": 3, "position": 2})
        self.assertTrue(rendered["sec_url"].startswith("https://www.sec.gov/"))
        html = self.render(result)
        self.assertIn("215,938", html)
        self.assertIn("millions", html)

    def test_case_a2_uses_first_reported_figure(self):
        result = self.run_script(
            fact_script("2025-01-26"), "case-a2", "What was NVIDIA's revenue in its prior fiscal year?"
        )
        self.assertEqual(result["outcome"], "answered")
        item = self.payload_items(result)[0]
        self.assertEqual((item["value"], item["accession"], item["restated_in"]),
                         ("130497000000", ACC1, []))
        self.assertEqual(result["sections"][0]["blocks"][0]["parts"][1]["rendered"]["value"],
                         "130497000000")
        self.render(result)

    def test_case_b_excerpt_matches_the_stored_interval_and_finds_the_hand_checked_block(self):
        result = self.run_script(
            search_script(), "case-b", "What does NVIDIA say about export controls?"
        )
        self.assertEqual(result["outcome"], "answered")
        items = self.payload_items(result)
        handle = items[0]["handle"]
        match = HANDLE.match(handle)
        self.assertIsNotNone(match)
        accession, block, start, end = match.group(1), int(match.group(2)), int(match.group(3)), int(match.group(4))
        text = self.block_text(accession, block)
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(rendered["quote"], text[start:end])
        self.assertTrue(any(rendered["quote"].lower().startswith(word)
                            for word in ("export", "control", "restrictions")))
        self.assertEqual((rendered["block"], rendered["start"], rendered["end"]), (block, start, end))
        target = next(item for item in items
                      if item["handle"].startswith(f"S-{ACC2}/12@36899-"))
        target_match = HANDLE.match(target["handle"])
        target_start, target_end = int(target_match.group(3)), int(target_match.group(4))
        target_block = self.block_text(ACC2, 12)
        self.assertEqual(target_block[target_start:].lower().startswith("export control restriction"), True)
        self.assertEqual(target["text"], target_block[target_start:target_end])
        self.assertTrue(rendered["link"].startswith("https://www.sec.gov/"))
        self.render(result)

    def test_case_c_missing_period_has_status_item_outcome_and_fixed_report_wording(self):
        script = fact_script("2015-01-25")
        script["reply"] = {"sections": [], "not_found": [{"reason": "period not covered", "subject": "NVDA"}]}
        result = self.run_script(script, "case-c", "What was NVIDIA's revenue in fiscal 2015?")
        self.assertEqual(result["outcome"], "not_found")
        self.assertEqual(self.payload_items(result), [{
            "kind": "status", "status": "no tag found", "ticker": "NVDA", "metric": "revenue",
            "span": "year", "period_end": "2015-01-25",
        }])
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["not_found"], [{
            "reason": "period not covered", "subject": "NVDA",
            "wording": "The filings in scope do not cover that period.",
        }])
        # The call served a status item and no handle; the response lists it, so it is matched.
        self.assertEqual([(entry["handles"], entry["matched"]) for entry in result["ledger"]], [([], True)])
        self.assertIn("The filings in scope do not cover that period.", self.render(result))

    def test_case_d_interval_beyond_the_served_handle_is_rejected(self):
        provider = OutsideIntervalProvider(search_script())
        result = self.run_provider(provider, "case-d", "What does NVIDIA say about export controls?")
        self.assertEqual(result["outcome"], "not_found")
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["not_found"], [])
        self.assertEqual(len(result["rejected"]), 1)
        rejected = result["rejected"][0]
        self.assertEqual((rejected["section"], rejected["block"], rejected["reason"]),
                         (0, 0, "interval_outside_served"))
        handle = rejected["parts"][1]["ref"]
        end = int(HANDLE.match(handle).group(4))
        self.assertEqual((rejected["parts"][1]["start"], rejected["parts"][1]["end"]), (end, end + 50))
        self.render(result)

    def test_case_e_typed_figure_is_rejected_as_literal_number(self):
        script = fact_script("2026-01-25", text="Revenue was 215.9 billion")
        result = self.run_script(script, "case-e", "What was NVIDIA's revenue in its latest fiscal year?")
        self.assertEqual(result["outcome"], "not_found")
        self.assertEqual(result["sections"], [])
        self.assertEqual(len(result["rejected"]), 1)
        rejected = result["rejected"][0]
        self.assertEqual(rejected["reason"], "literal_number")
        self.assertEqual(rejected["parts"][0]["text"], "Revenue was 215.9 billion")
        self.render(result)

    def test_case_f_unserved_prior_year_fact_is_rejected_as_unknown_reference(self):
        db = store.open_store(self.store_path)
        prior = facts.get_facts(db, ["NVDA"], "revenue", "year", "2025-01-26", ["10-K"])
        db.close()
        unserved = prior[0]["handle"]
        result = self.run_script(
            fact_script("2026-01-25", ref=unserved), "case-f",
            "What was NVIDIA's revenue in its latest fiscal year?",
        )
        current = self.payload_items(result)[0]["handle"]
        self.assertNotEqual(unserved, current)
        self.assertEqual(result["outcome"], "not_found")
        self.assertEqual(result["sections"], [])
        self.assertEqual(len(result["rejected"]), 1)
        rejected = result["rejected"][0]
        self.assertEqual(rejected["reason"], "unknown_reference")
        self.assertEqual(rejected["parts"][1], {"ref": unserved})
        self.render(result)


if __name__ == "__main__":
    unittest.main()
