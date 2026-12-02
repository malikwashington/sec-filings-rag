"""S4 store_tools back: tools.call and payload carry C- and instant items unchanged."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store, tools  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing  # noqa: E402

ACC = "0000063908-26-000035"
G = "us-gaap:"
CALC_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end",
             "unit", "value", "rule", "version", "places", "accession", "filed", "inputs"}
TAGGED_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end",
               "unit", "value", "tag", "rule", "accession", "filed", "restated_in"}


def make_store(root):
    def figure(tag, text, context):
        return (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="usd" '
                f'scale="6">{text}</ix:nonFraction>')
    contexts = """<xbrli:context id="fy"><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="end"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>"""
    rows = [
        ("Operating income", figure(G + "OperatingIncomeLoss", "12,393", "fy")),
        ("Depreciation and amortization", figure(G + "DepreciationDepletionAndAmortization", "457", "fy")),
        ("Depreciation and amortization", figure(G + "DepreciationAndAmortization", "2,199", "fy")),
        ("Cash and cash equivalents", figure(G + "CashAndCashEquivalentsAtCarryingValue", "774", "end")),
    ]
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:xbrli="{XBRLI}"
 xmlns:iso4217="{ISO4217}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body>
<ix:header>{UNIT_DECLARATIONS}{contexts}</ix:header><p>CONSOLIDATED STATEMENTS OF INCOME</p>
<table>{''.join(f'<tr><td>{label}</td><td>{value}</td></tr>' for label, value in rows)}</table>
</body></html>""".encode()
    spec = make_filing(ACC, extraction=extract(page.decode()), page=page, ticker="MCD",
                       filed="2026-02-24", period_end="2025-12-31")
    corpus = make_corpus(root / "corpus", [spec])
    path = root / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, path, [ACC])
    return store.open_store(path)


class ToolsBackS4Tests(unittest.TestCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_calculated_and_instant_results_cross_call_payload_and_handles(self):
        with tempfile.TemporaryDirectory() as folder:
            db = make_store(Path(folder))
            self.addCleanup(db.close)
            scope = tools.Scope(("MCD",), ("10-K",))
            calculated = tools.call(db, scope, "get_facts", {
                "tickers": ["MCD"], "metric": "ebitda", "span": "year", "period_end": "2025-12-31",
            }, "s4-calc")
            self.assertIsNone(calculated["left_out"])
            self.assertEqual(len(calculated["items"]), 1)
            item = calculated["items"][0]
            self.assertEqual(set(item), CALC_KEYS)
            self.assertEqual((item["kind"], item["ticker"], item["metric"], item["span"], item["unit"],
                              item["value"], item["rule"], item["version"], item["places"]),
                             ("evidence", "MCD", "ebitda", "year", "USD", "14592000000", "sum", 1, None))
            self.assertEqual((item["period_start"], item["period_end"], item["accession"], item["filed"]),
                             ("2025-01-01", "2025-12-31", ACC, "2026-02-24"))
            self.assertRegex(item["handle"], r"\AC-[0-9a-f]{16}\Z")
            self.assertEqual([{key: entry[key] for key in ("role", "metric", "value")}
                              for entry in item["inputs"]], [
                {"role": "plus", "metric": "operating_income", "value": "12393000000"},
                {"role": "plus", "metric": "depreciation_amortization", "value": "2199000000"},
            ])
            self.assertTrue(all(set(entry) == {"role", "metric", "handle", "value"}
                                for entry in item["inputs"]))

            instant = tools.call(db, scope, "get_facts", {
                "tickers": ["MCD"], "metric": "cash", "span": "year", "period_end": "2025-12-31",
            }, "s4-instant")
            self.assertEqual(len(instant["items"]), 1)
            cash = instant["items"][0]
            self.assertEqual(set(cash), TAGGED_KEYS)
            self.assertEqual((cash["value"], cash["span"], cash["period_start"], cash["period_end"],
                              cash["tag"], cash["restated_in"]),
                             ("774000000", "year", None, "2025-12-31",
                              G + "CashAndCashEquivalentsAtCarryingValue", []))
            for call_id, result in (("s4-calc", calculated), ("s4-instant", instant)):
                with self.subTest(call_id=call_id):
                    body = tools.payload(call_id, "get_facts", result)
                    self.assertLessEqual(len(body.decode("utf-8")), 6000)
                    expected = {"v": 1, "call_id": call_id, "tool": "get_facts",
                                "items": result["items"], "left_out": None}
                    self.assertEqual(body, json.dumps(expected, ensure_ascii=False, sort_keys=True,
                                                      separators=(",", ":")).encode("utf-8"))
                    self.assertEqual(json.loads(body), expected)
                    self.assertEqual(tools.handles(result), [result["items"][0]["handle"]])


if __name__ == "__main__":
    unittest.main()
