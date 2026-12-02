"""S4 store_tools crossing: served identities recompute from actual store rows."""
import hashlib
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


def build(root):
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
    return path


class StoreToolsCrossingS4Tests(unittest.TestCase):
    def test_payload_handle_inputs_and_instant_match_the_store(self):
        with tempfile.TemporaryDirectory() as folder:
            path = build(Path(folder))
            db = store.open_store(path)
            self.addCleanup(db.close)
            scope = tools.Scope(("MCD",), ("10-K",))
            result = tools.call(db, scope, "get_facts", {
                "tickers": ["MCD"], "metric": "ebitda", "span": "year", "period_end": "2025-12-31",
            }, "s4-cross-calc")
            item = result["items"][0]
            body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
            canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            self.assertEqual(item["handle"], "C-" + hashlib.sha256(canonical).hexdigest()[:16])
            for input_item in item["inputs"]:
                stored = db.execute("SELECT accession, name, value, period_start, period_end FROM fact WHERE fact_id=?",
                                    (input_item["handle"],)).fetchone()
                self.assertIsNotNone(stored)
                self.assertEqual(stored[0], ACC)
                self.assertEqual(stored[2], input_item["value"])
                self.assertEqual((stored[3], stored[4]), ("2025-01-01", "2025-12-31"))
            self.assertEqual(db.execute("SELECT name FROM fact WHERE fact_id=?",
                                        (item["inputs"][1]["handle"],)).fetchone()[0],
                             G + "DepreciationAndAmortization")
            payload = json.loads(tools.payload("s4-cross-calc", "get_facts", result))
            self.assertEqual(payload["items"], [item])
            self.assertEqual(tools.handles(result), [item["handle"]])

            cash_result = tools.call(db, scope, "get_facts", {
                "tickers": ["MCD"], "metric": "cash", "span": "year", "period_end": "2025-12-31",
            }, "s4-cross-instant")
            cash = cash_result["items"][0]
            own_report = db.execute("""SELECT COUNT(*) FROM fact JOIN filing ON filing.accession=fact.accession
                                       WHERE fact.fact_id=? AND fact.span='instant'
                                       AND fact.period_end=filing.period_end AND filing.form='10-K'
                                       AND filing.is_amendment=0""", (cash["handle"],)).fetchone()[0]
            self.assertEqual(own_report, 1)
            self.assertEqual(cash["span"], "year")
            self.assertIsNone(cash["period_start"])
            self.assertEqual(json.loads(tools.payload("s4-cross-instant", "get_facts", cash_result))["items"], [cash])


if __name__ == "__main__":
    unittest.main()
