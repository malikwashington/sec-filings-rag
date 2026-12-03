"""S4 record_report back: the real JavaScript consumers read a calculated record."""
import json
import shutil
import subprocess
import unittest
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NODE = shutil.which("node")
ACC = "0000063908-26-000035"
URL = "https://www.sec.gov/Archives/edgar/data/63908/000006390826000035/filing.htm"
HANDLE = "C-0123456789abcdef"


def fact(metric, value, display, label):
    return {"kind": "fact", "value": value, "unit": "USD", "scale": "millions", "display": display,
            "display_source": "cell", "company": "MCD", "metric": metric,
            "period_start": "2025-01-01", "period_end": "2025-12-31", "accession": ACC,
            "filed": "2026-02-24", "sec_url": URL, "location": None, "label": label}


def calculated_record():
    rendered = {
        "kind": "calc", "value": "14592000000", "unit": "USD", "display": "14,592,000,000",
        "company": "MCD", "metric": "ebitda", "rule": "sum", "places": None,
        "period_start": "2025-01-01", "period_end": "2025-12-31", "accession": ACC,
        "filed": "2026-02-24", "sec_url": URL,
        "inputs": [
            {"role": "plus", "metric": "operating_income",
             "rendered": fact("operating_income", "12393000000", "12,393", "Operating income")},
            {"role": "plus", "metric": "depreciation_amortization",
             "rendered": fact("depreciation_amortization", "2199000000", "2,199", "Depreciation and amortization")},
        ],
    }
    return {
        "record_version": 1, "question_id": "q-s4-report-back", "submission_id": "s4-report-back",
        "question": "What was EBITDA?", "created": "2026-12-01T12:00:00Z", "status": "ok",
        "failure": None, "outcome": "answered", "scope": {"tickers": ["MCD"], "forms": ["10-K"]},
        "instructions_version": "s4-1", "model": "stand-in", "settings": {}, "key_sha256": None,
        "store_sha256": "made-up-store-hash", "provider_calls": 1, "seconds": 0, "tokens": None,
        "ledger": [{"call_id": "call-s4-report", "sequence": 1, "tool": "get_facts", "arguments": {},
                    "disposition": "served", "payload_sha256": "made-up-payload-hash", "handles": [HANDLE],
                    "matched": True, "admitted": "2026-12-01T12:00:00Z", "recorded": "2026-12-01T12:00:00Z"}],
        "reply": {}, "sections": [{"kind": "summary", "blocks": [{"type": "claim", "parts": [
            {"text": "EBITDA, computed by us, was "}, {"ref": HANDLE, "rendered": rendered}, {"text": "."},
        ]}]}], "rejected": [], "not_found": [], "unavailable": [],
    }


@unittest.skipUnless(NODE, "Node.js is not installed; record/report consumer tests need node")
class RecordReportBackS4Tests(unittest.TestCase):
    def test_report_body_figures_and_lineage_accept_the_calc_shape(self):
        # The record travels as JSON text through the subprocess, not as a Python object.
        renderer = (ROOT / "web" / "report" / "render.mjs").as_uri()
        source = f"""
import {{renderReport, renderBody, figureRows, renderFigures, lineageRows}} from {json.dumps(renderer)};
const record = JSON.parse({json.dumps(json.dumps(calculated_record()))});
process.stdout.write(JSON.stringify({{plain: renderReport(record), body: renderBody(record),
  figures: figureRows(record), figureHtml: renderFigures(record), lineage: lineageRows(record)}}));
"""
        completed = subprocess.run([NODE, "--input-type=module", "--eval", source], cwd=ROOT,
                                   capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertIn("computed by us", result["plain"])
        # Figures print with units ($14.6B); the whole amount stays in the hover title.
        self.assertIn("$14.6B (computed by us", result["plain"])
        self.assertIn("computed by us: 14,592,000,000 USD", result["plain"])
        # The inputs' printed labels are in the figure's hover title, not in the visible text.
        self.assertIn('printed as "Operating income"', unescape(result["body"]))
        self.assertIn("$14.6B", result["body"])
        self.assertIn("Computed figures are our arithmetic on the filing's tagged figures. "
                      "They are not the company's own adjusted measures.", unescape(result["body"]))
        self.assertEqual(len(result["figures"]), 1)
        self.assertEqual(result["figures"][0], {
            "n": 1, "company": "MCD", "measure": "ebitda", "period": "2025-01-01 to 2025-12-31",
            "value": "$14.6B", "as_printed": "computed by us", "label": "computed by us",
            "filed": "2026-02-24", "sec_url": URL,
        })
        self.assertIn("<th>Value source</th>", result["figureHtml"])
        self.assertEqual(len(result["lineage"]), 1)
        row = result["lineage"][0]
        self.assertEqual({key: row[key] for key in (
            "n", "handle", "kind", "company", "filed", "accession", "sec_url", "metric", "tag",
            "period_start", "period_end", "unit", "value", "display", "block", "row", "position",
            "call_tool")}, {
            "n": 1, "handle": HANDLE, "kind": "computed figure", "company": "MCD", "filed": "2026-02-24",
            "accession": ACC, "sec_url": URL, "metric": "ebitda", "tag": "",
            "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "14592000000", "display": "14,592,000,000", "block": "", "row": "",
            "position": "", "call_tool": "get_facts",
        })
        self.assertEqual(str(row["call_sequence"]), "1")
        self.assertIn("plus operating_income", row["inputs"])
        self.assertIn("12393000000", row["inputs"])
        self.assertIn('"Operating income"', row["inputs"])
        self.assertIn("plus depreciation_amortization", row["inputs"])
        self.assertIn("2199000000", row["inputs"])
        self.assertIn('"Depreciation and amortization"', row["inputs"])


if __name__ == "__main__":
    unittest.main()
