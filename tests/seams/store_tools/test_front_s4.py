"""S4 store_tools front: a loaded store holds calculated inputs and an instant fact."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing  # noqa: E402

ACC = "0000063908-26-000035"
G = "us-gaap:"


def figure(tag, text, context="fy"):
    return (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="usd" '
            f'scale="6">{text}</ix:nonFraction>')


def loaded(path):
    contexts = """<xbrli:context id="fy"><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="end"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>"""
    rows = [
        ("Operating income", figure(G + "OperatingIncomeLoss", "12,393")),
        ("Depreciation and amortization", figure(G + "DepreciationDepletionAndAmortization", "457")),
        ("Depreciation and amortization", figure(G + "DepreciationAndAmortization", "2,199")),
        ("Cash and cash equivalents", figure(G + "CashAndCashEquivalentsAtCarryingValue", "774", "end")),
    ]
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:xbrli="{XBRLI}"
 xmlns:iso4217="{ISO4217}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body>
<ix:header>{UNIT_DECLARATIONS}{contexts}</ix:header><p>CONSOLIDATED STATEMENTS OF INCOME</p>
<table>{''.join(f'<tr><td>{label}</td><td>{value}</td></tr>' for label, value in rows)}</table>
</body></html>""".encode()
    spec = make_filing(ACC, extraction=extract(page.decode()), page=page, ticker="MCD",
                       registrant="McDonald's Corporation", filed="2026-02-24", period_end="2025-12-31")
    corpus = make_corpus(path / "corpus", [spec])
    with corpus.patched():
        store.load(corpus.extractions, path / "store.sqlite", [ACC])
    return path / "store.sqlite"


class StoreFrontS4Tests(unittest.TestCase):
    def test_store_emits_both_da_candidates_and_the_report_date_instant(self):
        """DELIBERATE PIN: the existing extractor and loader preserve the rows S4 consumes."""
        with tempfile.TemporaryDirectory() as folder:
            db = store.open_store(loaded(Path(folder)))
            self.addCleanup(db.close)
            rows = db.execute("""SELECT name, period_start, period_end, span, value FROM fact
                                 WHERE accession=? ORDER BY name""", (ACC,)).fetchall()
            self.assertEqual(rows, [
                (G + "CashAndCashEquivalentsAtCarryingValue", None, "2025-12-31", "instant", "774000000"),
                (G + "DepreciationAndAmortization", "2025-01-01", "2025-12-31", "year", "2199000000"),
                (G + "DepreciationDepletionAndAmortization", "2025-01-01", "2025-12-31", "year", "457000000"),
                (G + "OperatingIncomeLoss", "2025-01-01", "2025-12-31", "year", "12393000000"),
            ])
            labels = db.execute("""SELECT DISTINCT cell.text FROM cell
                                   WHERE cell.position=0 AND EXISTS (SELECT 1 FROM figure
                                     WHERE figure.accession=cell.accession AND figure.block=cell.block
                                     AND figure.row=cell.row) ORDER BY cell.text""").fetchall()
            self.assertEqual([row[0] for row in labels], [
                "Cash and cash equivalents", "Depreciation and amortization", "Operating income",
            ])
            self.assertEqual(db.execute("SELECT ticker, period_end FROM filing").fetchone(),
                             ("MCD", "2025-12-31"))


if __name__ == "__main__":
    unittest.main()
