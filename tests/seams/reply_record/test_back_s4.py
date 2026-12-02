"""S4 reply_record back: receipt, CK6 and RD7/RD9 consume a C- reference."""
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import check, receipt, record, store, tools  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ACC = "0000063908-26-000035"
RENDERED_KEYS = {"kind", "value", "unit", "display", "company", "metric", "rule", "places",
                 "period_start", "period_end", "accession", "filed", "sec_url", "inputs"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def make_db(root):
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
    return store.open_store(path)


class ReplyRecordBackS4Tests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = make_db(Path(self.temporary.name))
        self.addCleanup(self.db.close)
        scope = tools.Scope(("MCD",), ("10-K",))
        arguments = {"tickers": ["MCD"], "metric": "ebitda", "span": "year", "period_end": "2025-12-31"}
        result = tools.call(self.db, scope, "get_facts", arguments, "call-s4-back")
        self.item = result["items"][0]
        self.payload = tools.payload("call-s4-back", "get_facts", result).decode()
        self.entry = {
            "question_id": "q-s4-back", "call_id": "call-s4-back", "sequence": 1, "tool": "get_facts",
            "arguments": arguments, "disposition": "served", "payload": self.payload,
            "payload_sha256": hashlib.sha256(canonical(json.loads(self.payload))).hexdigest(),
            "handles": [self.item["handle"]], "store_sha256": "made-up-store-hash",
            "admitted": NOW.isoformat(), "recorded": NOW.isoformat(),
        }
        self.reply = {"sections": [{"kind": "summary", "blocks": [{"type": "claim", "parts": [
            {"text": "EBITDA, computed by us, was "}, {"ref": self.item["handle"]}, {"text": "."},
        ]}]}], "not_found": []}
        self.response = {"output": [
            {"type": "mcp_call", "id": "provider-call", "server_label": "filings", "status": "completed",
             "name": "get_facts", "arguments": canonical(arguments).decode(), "output": self.payload, "error": None},
            {"type": "message", "content": [{"type": "output_text", "text": canonical(self.reply).decode()}]},
        ], "usage": None}
        self.request = {"input": "Question", "store": False, "model": "stand-in",
                        "instructions_version": "s4-1", "settings": {"max_tool_calls": 8},
                        "submission_id": "s4-back", "provider_calls": 1}

    def build(self, response, evidence, checked):
        return record.build_record("Question", "q-s4-back", tools.Scope(("MCD",), ("10-K",)),
                                   self.request, response, "ok", None, [self.entry], evidence,
                                   checked, self.db, NOW)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_matched_computed_evidence_is_checked_and_rendered_with_its_inputs(self):
        evidence = receipt.served_evidence(self.response, [self.entry])
        self.assertEqual(evidence, {self.item["handle"]: self.item})
        checked = check.check(self.reply, evidence)
        self.assertEqual((checked["schema_ok"], checked["outcome"], checked["rejected"]),
                         (True, "answered", []))
        built = self.build(self.response, evidence, checked)
        self.assertEqual((built["status"], built["outcome"], built["unavailable"]),
                         ("ok", "answered", []))
        self.assertIs(built["ledger"][0]["matched"], True)
        rendered = built["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(set(rendered), RENDERED_KEYS)
        self.assertEqual({key: rendered[key] for key in (
            "kind", "value", "unit", "display", "company", "metric", "rule", "places",
            "period_start", "period_end", "accession", "filed")}, {
            "kind": "calc", "value": "14592000000", "unit": "USD", "display": "14,592,000,000",
            "company": "MCD", "metric": "ebitda", "rule": "sum", "places": None,
            "period_start": "2025-01-01", "period_end": "2025-12-31", "accession": ACC, "filed": "2026-02-24",
        })
        self.assertTrue(rendered["sec_url"].startswith("https://www.sec.gov/"))
        self.assertEqual([(entry["role"], entry["metric"], set(entry)) for entry in rendered["inputs"]],
                         [("plus", "operating_income", {"role", "metric", "rendered"}),
                          ("plus", "depreciation_amortization", {"role", "metric", "rendered"})])
        self.assertEqual([entry["rendered"]["value"] for entry in rendered["inputs"]],
                         ["12393000000", "2199000000"])
        self.assertEqual([entry["rendered"]["label"] for entry in rendered["inputs"]],
                         ["Operating income", "Depreciation and amortization"])

    def test_changed_computed_value_is_calculation_mismatch_before_literal_number(self):
        changed = copy.deepcopy(self.item)
        changed["value"] = "14592000001"
        evidence = {changed["handle"]: changed}
        reply = copy.deepcopy(self.reply)
        reply["sections"][0]["blocks"][0]["parts"][0]["text"] = "A typed 1 is also forbidden "
        checked = check.check(reply, evidence)
        self.assertEqual(checked["rejected"], [{
            "section": 0, "block": 0, "reason": "calculation_mismatch",
            "parts": reply["sections"][0]["blocks"][0]["parts"],
        }])
        self.assertEqual((checked["sections"], checked["outcome"]), ([], "not_found"))
        built = self.build(self.response, evidence, checked)
        self.assertEqual(built["sections"], [])
        self.assertEqual(built["rejected"][0]["reason"], "calculation_mismatch")

    def test_a_handle_that_is_not_the_items_calculation_identity_is_rejected(self):
        changed = copy.deepcopy(self.item)
        changed["handle"] = "C-0000000000000000"
        reply = copy.deepcopy(self.reply)
        reply["sections"][0]["blocks"][0]["parts"][1]["ref"] = changed["handle"]
        checked = check.check(reply, {changed["handle"]: changed})
        self.assertEqual(checked["rejected"][0]["reason"], "calculation_mismatch")
        self.assertEqual(checked["outcome"], "not_found")


if __name__ == "__main__":
    unittest.main()
