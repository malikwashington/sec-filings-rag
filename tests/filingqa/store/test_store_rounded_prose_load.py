"""End to end through the real loader: a rounded prose mention no longer hides a figure.

Each fixture filing has a cash-flow statement (a table) and a paragraph that tags one of the
table's figures again, rounded. MRKX is Merck's 2025 shape: no operating income, so EBITDA takes
the pre-tax route, and depreciation 2,104 is repeated as "$2.1 billion". ABBX is AbbVie's shape:
amortisation of intangibles 7,377 repeated as "$7.4 billion". BADX's paragraph gives a figure
that is not a rounding of its table value, so that fact stays a conflict and BADX gets no EBITDA.
REVX rounds the other way: its table prints depreciation as 2,104 (millions) and its text gives
the exact 2,104,317 thousand, so the fact keeps the table value. REVBADX's text gives 2,105,600
thousand, which the table's 2,104 is not a rounding of, so that fact stays a conflict.
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import check, facts, record, store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (CUSTOM, ISO4217, LONG_PROSE, UNIT_DECLARATIONS, XBRLI,  # noqa: E402
                              make_corpus, make_filing)

G = "us-gaap:"
DEP, AMORT, INTANG = G + "Depreciation", G + "AdjustmentForAmortization", G + "AmortizationOfIntangibleAssets"
OI, REV = G + "OperatingIncomeLoss", G + "Revenues"
PRETAX = G + "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
INTEREST = G + "InterestExpense"
MRK_K, ABB_K, BAD_K = "0000000041-26-000001", "0000000042-26-000001", "0000000043-26-000001"
REV_K, REVBAD_K = "0000000044-26-000001", "0000000045-26-000001"


def figure(tag, text, scale=6):
    return (f'<ix:nonFraction name="{tag}" contextRef="fy" unitRef="usd" '
            f'scale="{scale}">{text}</ix:nonFraction>')


def filing(accession, ticker, income_rows, cash_rows, prose):
    def table(title, rows):
        body = "".join(f"<tr><td>{label}</td><td>{figure(tag, text)}</td></tr>" for label, tag, text in rows)
        return f"<p>{title}</p><table><tr><th>In millions</th><th>2025</th></tr>{body}</table>"

    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:iso4217="{ISO4217}" xmlns:currency="{ISO4217}"
 xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body>
<ix:header>{UNIT_DECLARATIONS}<xbrli:context id="fy"><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context></ix:header>
<p>{LONG_PROSE}</p>
{table("Consolidated Statements of Income", income_rows)}
{table("Consolidated Statements of Cash Flows", cash_rows)}
<p>{LONG_PROSE} {prose}</p>
<p>End of the exhibit.</p>
</body></html>""".encode()
    return make_filing(accession, extraction=extract(page.decode()), page=page, ticker=ticker,
                       registrant=f"{ticker} Corporation", form="10-K", filed="2026-02-24",
                       period_end="2025-12-31")


def specs():
    return [
        filing(MRK_K, "MRKX",
               [("Sales", REV, "65,000"), ("Interest expense", INTEREST, "1,357"),
                ("Income before taxes", PRETAX, "21,067")],
               [("Depreciation", DEP, "2,104"), ("Amortization", AMORT, "2,793")],
               f"Depreciation expense was {figure(DEP, '2.1', scale=9)} billion in 2025."),
        filing(ABB_K, "ABBX",
               [("Net revenues", REV, "61,000"), ("Amortization of intangible assets", INTANG, "7,377"),
                ("Operating earnings", OI, "15,075")],
               [("Depreciation", DEP, "762")],
               f"Amortization of intangible assets was {figure(INTANG, '7.4', scale=9)} billion."),
        filing(BAD_K, "BADX",
               [("Revenues", REV, "4,000"), ("Operating income", OI, "1,000")],
               [("Depreciation", DEP, "150"), ("Amortization", AMORT, "50")],
               f"Depreciation expense was {figure(DEP, '0.3', scale=9)} billion in 2025."),
        filing(REV_K, "REVX",
               [("Revenues", REV, "40,000"), ("Operating income", OI, "10,000")],
               [("Depreciation", DEP, "2,104"), ("Amortization", AMORT, "500")],
               f"Depreciation expense was ${figure(DEP, '2,104,317', scale=3)} thousand in 2025."),
        filing(REVBAD_K, "REVBADX",
               [("Revenues", REV, "40,000"), ("Operating income", OI, "10,000")],
               [("Depreciation", DEP, "2,104"), ("Amortization", AMORT, "500")],
               f"Depreciation expense was ${figure(DEP, '2,105,600', scale=3)} thousand in 2025."),
    ]


class LoadedStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        filings = specs()
        corpus = make_corpus(Path(folder.name), filings)
        output = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            cls.report = store.load(corpus.extractions, output, [item["accession"] for item in filings])
        cls.db = store.open_store(output)
        cls.addClassCleanup(cls.db.close)

    def fact(self, accession, tag):
        return self.db.execute(
            """SELECT value, conflict, (SELECT COUNT(*) FROM fact_figure WHERE fact_figure.fact_id = fact.fact_id)
               FROM fact WHERE accession = ? AND name = ?""", (accession, tag)).fetchone()

    def ebitda(self, ticker):
        return facts.get_facts(self.db, [ticker], "ebitda", "year", "2025-12-31", ["10-K"])

    def test_merck_depreciation_keeps_the_table_value(self):
        self.assertEqual(self.fact(MRK_K, DEP), ("2104000000", 0, 2))

    def test_abbvie_amortisation_keeps_the_table_value(self):
        self.assertEqual(self.fact(ABB_K, INTANG), ("7377000000", 0, 2))

    def test_prose_that_is_not_a_rounding_stays_a_conflict(self):
        self.assertEqual(self.fact(BAD_K, DEP), (None, 1, 2))
        self.assertEqual(self.report["conflicts"], 2)

    def test_merck_gets_pre_tax_ebitda_that_passes_check(self):
        [item] = self.ebitda("MRKX")
        self.assertEqual((item["kind"], item["value"], item["basis"]), ("evidence", "27321000000", "pretax"))
        self.assertEqual([entry.get("tag") for entry in item["inputs"]], [None, None, DEP, AMORT])
        self.assertTrue(check._calculation_matches(item["handle"], item))

    def test_abbvie_gets_ebitda_that_passes_check(self):
        [item] = self.ebitda("ABBX")
        self.assertEqual((item["kind"], item["value"], item["basis"]), ("evidence", "23214000000", "operating"))
        self.assertEqual([entry.get("tag") for entry in item["inputs"]], [None, DEP, INTANG])
        self.assertTrue(check._calculation_matches(item["handle"], item))

    def test_a_real_disagreement_leaves_no_ebitda(self):
        self.assertEqual(self.ebitda("BADX")[0]["kind"], "status")

    def test_a_table_that_rounds_exact_prose_keeps_the_table_value(self):
        self.assertEqual(self.fact(REV_K, DEP), ("2104000000", 0, 2))
        [item] = self.ebitda("REVX")
        self.assertEqual((item["kind"], item["value"]), ("evidence", "12604000000"))
        self.assertTrue(check._calculation_matches(item["handle"], item))

    def test_exact_prose_the_table_does_not_round_stays_a_conflict(self):
        self.assertEqual(self.fact(REVBAD_K, DEP), (None, 1, 2))
        self.assertEqual(self.ebitda("REVBADX")[0]["kind"], "status")

    def test_the_summed_lines_render_with_their_printed_labels(self):
        expected = {
            "MRKX": [("pretax_income", "Income before taxes", "21,067"), ("interest_expense", "Interest expense", "1,357"),
                     ("depreciation_amortization", "Depreciation", "2,104"),
                     ("depreciation_amortization", "Amortization", "2,793")],
            "ABBX": [("operating_income", "Operating earnings", "15,075"),
                     ("depreciation_amortization", "Depreciation", "762"),
                     ("depreciation_amortization", "Amortization of intangible assets", "7,377")],
        }
        for ticker, lines in expected.items():
            with self.subTest(ticker=ticker):
                [item] = self.ebitda(ticker)
                rendered = record.render_calc(self.db, item)
                self.assertEqual([(entry["metric"], entry["rendered"]["label"], entry["rendered"]["display"])
                                  for entry in rendered["inputs"]], lines)


if __name__ == "__main__":
    unittest.main()
