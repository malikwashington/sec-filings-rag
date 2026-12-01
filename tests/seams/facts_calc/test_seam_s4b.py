"""S4b facts_calc crossing: get_facts dispatches EBITDA through the refused input."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import facts, store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing  # noqa: E402

ACC = "0000773840-26-000013"
OI = "us-gaap:OperatingIncomeLoss"


def figure(tag, text, unit="usd", scale=6):
    return (f'<ix:nonFraction name="{tag}" contextRef="fy" unitRef="{unit}" '
            f'scale="{scale}">{text}</ix:nonFraction>')


def table(rows):
    return "<table>" + "".join(
        f"<tr><td>{label}</td><td>{value}</td></tr>" for label, value in rows
    ) + "</table>"


def honeywell_store(root):
    context = """<xbrli:context id="fy"><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>"""
    statement = table([
        ("Net sales", figure("us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "37,442")),
        ("Tax expense", figure("us-gaap:IncomeTaxExpenseBenefit", "1,008")),
        ("Net income", figure("us-gaap:ProfitLoss", "4,772")),
        ("Total earnings per share of common stock—basic",
         figure("us-gaap:EarningsPerShareBasic", "7.40", "USD_per_share", 0)),
    ])
    segments = table([
        ("Total Net sales", figure("us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "37,442")),
        ("Total Segment profit", figure(OI, "8,127")),
        ("Depreciation and amortization", figure("us-gaap:DepreciationDepletionAndAmortization", "1,388")),
    ])
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:xbrli="{XBRLI}"
 xmlns:iso4217="{ISO4217}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body>
<ix:header>{UNIT_DECLARATIONS}{context}</ix:header>
<p>HONEYWELL INTERNATIONAL INC. CONSOLIDATED STATEMENT OF OPERATIONS</p>{statement}
<p>HONEYWELL INTERNATIONAL INC. NOTES TO CONSOLIDATED FINANCIAL STATEMENTS—(Continued)
(Dollars in tables in millions, except per share amounts)</p>{segments}
</body></html>""".encode()
    spec = make_filing(ACC, extraction=extract(page.decode()), page=page, ticker="HON",
                       registrant="Honeywell International Inc.", filed="2026-02-17",
                       period_end="2025-12-31")
    corpus = make_corpus(root / "corpus", [spec])
    path = root / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, path, [ACC])
    return path


class FactsCalcCrossingS4bTests(unittest.TestCase):
    def test_the_same_refusal_crosses_facts_into_calculate_without_a_computed_handle(self):
        with tempfile.TemporaryDirectory() as folder:
            db = store.open_store(honeywell_store(Path(folder)))
            self.addCleanup(db.close)
            refused_handle = db.execute("SELECT fact_id FROM fact WHERE accession=? AND name=? AND members='[]'",
                                        (ACC, OI)).fetchone()[0]
            operating = facts.get_facts(db, ["HON"], "operating_income", "year", "2025-12-31", ["10-K"])
            self.assertEqual(operating[0]["status"], 'label mismatch: "Total Segment profit"')
            items = facts.get_facts(db, ["HON"], "ebitda", "year", "2025-12-31", ["10-K"])
            self.assertEqual(items, [{
                "kind": "status",
                "status": 'inputs missing: operating_income (label mismatch: "Total Segment profit")',
                "ticker": "HON", "metric": "ebitda", "span": "year", "period_end": "2025-12-31",
            }])
            self.assertNotIn(refused_handle, json.dumps(items))
            self.assertFalse(any(item.get("handle", "").startswith("C-") for item in items))
            self.assertEqual(facts.get_facts(db, ["HON"], "ebitda", "year", None, ["10-K"]), [])


if __name__ == "__main__":
    unittest.main()
