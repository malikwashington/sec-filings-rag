"""S4 record_report crossing: the saved build_record JSON drives the real report."""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import check, receipt, record, store, tools  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ACC = "0000063908-26-000035"
NODE = shutil.which("node")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def make_db(root):
    def figure(tag, text):
        return f'<ix:nonFraction name="{tag}" contextRef="fy" unitRef="usd" scale="6">{text}</ix:nonFraction>'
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
    return store.open_store(path)


class RecordReportCrossingS4Tests(unittest.TestCase):
    def test_saved_record_crosses_into_report_body_and_lineage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = make_db(root)
            self.addCleanup(db.close)
            scope = tools.Scope(("MCD",), ("10-K",))
            arguments = {"tickers": ["MCD"], "metric": "ebitda", "span": "year", "period_end": "2025-12-31"}
            result = tools.call(db, scope, "get_facts", arguments, "call-record-report-s4")
            item = result["items"][0]
            payload = tools.payload("call-record-report-s4", "get_facts", result).decode()
            entry = {
                "question_id": "q-record-report-s4", "call_id": "call-record-report-s4", "sequence": 1,
                "tool": "get_facts", "arguments": arguments, "disposition": "served", "payload": payload,
                "payload_sha256": hashlib.sha256(canonical(json.loads(payload))).hexdigest(),
                "handles": [item["handle"]], "store_sha256": "made-up-store-hash",
                "admitted": NOW.isoformat(), "recorded": NOW.isoformat(),
            }
            reply = {"sections": [{"kind": "summary", "blocks": [{"type": "claim", "parts": [
                {"text": "EBITDA, computed by us, was "}, {"ref": item["handle"]}, {"text": "."},
            ]}]}], "not_found": []}
            response = {"output": [
                {"type": "mcp_call", "id": "provider-call", "server_label": "filings", "status": "completed",
                 "name": "get_facts", "arguments": canonical(arguments).decode(), "output": payload, "error": None},
                {"type": "message", "content": [{"type": "output_text", "text": canonical(reply).decode()}]},
            ]}
            evidence = receipt.served_evidence(response, [entry])
            checked = check.check(reply, evidence)
            request = {"input": "Question", "store": False, "model": "stand-in",
                       "instructions_version": "s4-1", "settings": {"max_tool_calls": 8},
                       "submission_id": "record-report-s4", "provider_calls": 1}
            built = record.build_record("Question", "q-record-report-s4", scope, request, response,
                                        "ok", None, [entry], evidence, checked, db, NOW)
            output = record.write_record(built, root / "records")
            self.assertEqual(output.read_bytes(), canonical(built))
            restored = json.loads(output.read_bytes())
            part = restored["sections"][0]["blocks"][0]["parts"][1]
            self.assertEqual(part["ref"], item["handle"])
            rendered = part["rendered"]
            self.assertEqual(set(rendered), {
                "kind", "value", "unit", "display", "company", "metric", "rule", "places",
                "period_start", "period_end", "accession", "filed", "sec_url", "inputs", "basis", "label",
            })
            self.assertEqual((rendered["basis"], rendered["label"]), ("operating", "EBITDA"))
            self.assertEqual((rendered["kind"], rendered["value"], rendered["display"]),
                             ("calc", "14592000000", "14,592,000,000"))
            self.assertEqual(restored["unavailable"], [])
            self.assertEqual(restored["ledger"][0]["matched"], True)
            for input_item in rendered["inputs"]:
                self.assertEqual(set(input_item), {"role", "metric", "rendered"})
                self.assertEqual(input_item["rendered"]["kind"], "fact")
                self.assertIsNotNone(input_item["rendered"]["label"])

            if not NODE:
                self.skipTest("Node.js is not installed; the saved record was not rendered")
            renderer = (ROOT / "web" / "report" / "render.mjs").as_uri()
            source = f"""
import {{readFileSync}} from 'node:fs';
import {{renderReport, renderBody, figureRows, lineageRows}} from {json.dumps(renderer)};
const record = JSON.parse(readFileSync({json.dumps(str(output))}, 'utf8'));
process.stdout.write(JSON.stringify({{plain: renderReport(record), body: renderBody(record),
  figures: figureRows(record), lineage: lineageRows(record)}}));
"""
            completed = subprocess.run([NODE, "--input-type=module", "--eval", source],
                                       capture_output=True, text=True, timeout=30, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(completed.stdout)
            self.assertIn("computed by us", report["plain"])
            # Figures print with units ($14.6B); the whole amount and the inputs' printed
            # labels stay in the hover title.
            self.assertIn("$14.6B (computed by us", report["plain"])
            self.assertIn("computed by us: 14,592,000,000 USD", report["plain"])
            self.assertIn('printed as "Operating income"', unescape(report["body"]))
            self.assertIn("$14.6B", report["body"])
            self.assertEqual(report["figures"][0]["as_printed"], "computed by us")
            self.assertEqual(report["figures"][0]["label"], "computed by us")
            self.assertEqual(report["lineage"][0]["kind"], "computed figure")
            self.assertEqual(report["lineage"][0]["handle"], item["handle"])
            self.assertEqual(str(report["lineage"][0]["call_sequence"]), "1")
            self.assertIn("Operating income", report["lineage"][0]["inputs"])
            self.assertIn("Depreciation and amortization", report["lineage"][0]["inputs"])


if __name__ == "__main__":
    unittest.main()
