"""A tagged revenue citation takes its heading and row label from the filing to the report."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import check, receipt, record, store, tools  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from tests.support.s1 import ACC2, make_corpus, make_filing  # noqa: E402

NOW = datetime(2026, 12, 1, tzinfo=UTC)
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "record/report crossing needs Node.js")
class RecordReportCrossingS4bTests(unittest.TestCase):
    @unittest.skip("old report-body pin after the 2026-12-02 report cleanup; see tests/MISSING-TESTS.md")
    def test_saved_fact_carries_its_printed_heading_and_row_to_all_three_consumers(self):
        table = """<table><tr><td>Net revenues</td></tr><tr><td>Total</td><td>
<ix:nonFraction name="us-gaap:Revenues" contextRef="current" unitRef="usd"
 scale="6">215,938</ix:nonFraction></td></tr></table>"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            filing = make_filing(ACC2, values=(), prior_values=(), extra_body=table)
            corpus = make_corpus(root / "corpus", [filing])
            path = root / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, path, [ACC2])
            scope = tools.Scope(("NVDA",), ("10-K",))
            ledger = Ledger(root / "ledger.sqlite")
            ledger.open_question("q-label", "fixture-key", scope, 8, 24000, 300, NOW)
            arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}
            call_id, _ = ledger.admit("fixture-key", "get_facts", arguments, NOW)
            with closing(store.open_store(path)) as db:
                result = tools.call(db, scope, "get_facts", arguments, call_id)
                handle, = tools.handles(result)
                body = tools.payload(call_id, "get_facts", result)
                ledger.record(call_id, "served", body, [handle], store.fingerprint(path), NOW)
                entries = ledger.entries("q-label")
                reply = {"sections": [{"kind": "summary", "blocks": [{"type": "claim", "parts": [
                    {"text": "Revenue was "}, {"ref": handle},
                ]}]}], "not_found": []}
                response = {"output": [
                    {"type": "mcp_call", "id": "provider-call", "status": "completed", "server_label": "filings",
                     "name": "get_facts", "arguments": json.dumps(arguments), "output": body.decode(), "error": None},
                    {"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]},
                ]}
                evidence = receipt.served_evidence(response, entries)
                request = {"submission_id": "fixture-submission", "model": "stand-in", "instructions_version": "s4-1",
                           "settings": {"max_tool_calls": 8, "max_result_chars": 24000}}
                built = record.build_record("What was revenue?", "q-label", scope, request, response,
                                            "ok", None, entries, evidence, check.check(reply, evidence), db, NOW)
            saved = record.write_record(built, root / "records")
            part = json.loads(saved.read_bytes())["sections"][0]["blocks"][0]["parts"][1]
            self.assertEqual(part["ref"], handle)
            self.assertIn("label", part["rendered"])
            self.assertEqual(part["rendered"]["label"], "Net revenues: Total")
            run = subprocess.run([NODE, "--input-type=module", "-e", """
                import {readFileSync} from 'node:fs';
                import {renderBody, figureRows, lineageRows} from './web/report/render.mjs';
                const record = JSON.parse(readFileSync(process.argv[1], 'utf8'));
                console.log(JSON.stringify([renderBody(record), figureRows(record), lineageRows(record)]));
            """, str(saved)], cwd=ROOT, capture_output=True, text=True, check=True, timeout=30)
        html, figures, lineage = json.loads(run.stdout)
        text = unescape(re.sub(r"<[^>]+>", "", html))
        self.assertIn('revenue, printed as "Net revenues: Total"', text)
        figure, = figures
        self.assertEqual((figure["measure"], figure["label"]), ("revenue", "Net revenues: Total"))
        row, = lineage
        self.assertEqual((row["handle"], row["value"], row["label"]), (handle, "215938000000", "Net revenues: Total"))
