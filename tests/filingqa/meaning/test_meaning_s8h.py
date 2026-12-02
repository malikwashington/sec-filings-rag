"""ME5 recognizes statement captions and excludes reconciliation and supplemental captions."""
import sqlite3
import tempfile
import unittest
from html import escape
from pathlib import Path

from filingqa import facts, meaning, store
from scripts.extract_filing import extract
from tests.support.s1 import ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus, make_filing

METRICS_FILE = Path(__file__).resolve().parents[3] / "filingqa/resources/metrics.json"
MNST = "0001104659-26-020831"
DE = "0001558370-22-018703"
OI = "us-gaap:OperatingIncomeLoss"
MNST_CAPTION = (
    "MONSTER BEVERAGE CORPORATION AND SUBSIDIARIES CONSOLIDATED STATEMENTS OF INCOME FOR THE "
    "YEARS ENDED DECEMBER 31, 2025, 2024 AND 2023 (In Thousands, Except Per Share Amounts)"
)

# Block 211's nonempty rows, in printed order. The three amounts are FY2025, FY2024 and FY2023.
# Units and scales distinguish the per-share rows from the identically labelled share counts.
MNST_ROWS = (
    (3, "NET SALES", "RevenueFromContractWithCustomerExcludingAssessedTax", "8,294,343", "7,492,709", "7,140,027"),
    (5, "COST OF SALES", "CostOfGoodsAndServicesSold", "3,662,148", "3,443,831", "3,345,821"),
    (7, "GROSS PROFIT", "GrossProfit", "4,632,195", "4,048,878", "3,794,206"),
    (9, "OPERATING EXPENSES", "OperatingExpenses", "2,212,841", "2,118,584", "1,840,851"),
    (11, "OPERATING INCOME", "OperatingIncomeLoss", "2,419,354", "1,930,294", "1,953,355"),
    (13, "INTEREST AND OTHER INCOME, NET", "OtherNonoperatingIncomeExpense", "63,175", "59,165", "115,127"),
    (15, "INCOME BEFORE PROVISION FOR INCOME TAXES",
     "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
     "2,482,529", "1,989,459", "2,068,482"),
    (17, "PROVISION FOR INCOME TAXES", "IncomeTaxExpenseBenefit", "577,097", "480,411", "437,494"),
    (19, "NET INCOME", "NetIncomeLossAvailableToCommonStockholdersBasic", "1,905,432", "1,509,048", "1,630,988"),
    (21, "NET INCOME PER COMMON SHARE:", None),
    (22, "Basic", "IncomeLossFromContinuingOperationsPerBasicShare", "1.95", "1.50", "1.56"),
    (23, "Diluted", "IncomeLossFromContinuingOperationsPerDilutedShare", "1.94", "1.49", "1.54"),
    (25, "WEIGHTED AVERAGE NUMBER OF SHARES OF COMMON STOCK AND COMMON STOCK EQUIVALENTS:", None),
    (26, "Basic", "WeightedAverageNumberOfSharesOutstandingBasic", "975,887", "1,004,566", "1,044,887"),
    (27, "Diluted", "WeightedAverageNumberOfDilutedSharesOutstanding", "984,451", "1,013,107", "1,057,981"),
)


def row(cells):
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def mnst_table():
    years = (2025, 2024, 2023)
    rows = [row([""] * 10)] * 28
    rows[1] = "<tr><td></td>" + "".join(f'<td></td><td colspan="2">{year}</td>' for year in years) + "</tr>"
    for index, label, tag, *values in MNST_ROWS:
        cells = [escape(label)] + [""] * 9
        for col, year, value in zip((3, 6, 9), years, values):
            unit = "USD_per_share" if index in (22, 23) else "shares" if index in (26, 27) else "usd"
            scale = 0 if unit == "USD_per_share" else 3
            cells[col] = (f'<ix:nonFraction name="us-gaap:{tag}" contextRef="fy{year}" '
                          f'unitRef="{unit}" scale="{scale}">{value}</ix:nonFraction>')
            if index in (3, 19, 22, 23):
                cells[col - 1] = "$"
        rows[index] = row(cells)
    return "<table>" + "".join(rows) + "</table>"


def fixture_filing(accession, ticker, filed, periods, caption, table, *, registrant=None):
    contexts = "".join(
        f'<xbrli:context id="fy{end[:4]}"><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>'
        f'<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>'
        for start, end in periods
    )
    shares = '<xbrli:unit id="shares"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>'
    page = (f'<html xmlns:xbrli="{XBRLI}" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
            f'xmlns:iso4217="{ISO4217}" xmlns:currency="{ISO4217}" xmlns:custom="http://example.test/custom" '
            f'xmlns:us-gaap="http://fasb.org/us-gaap/2025"><body><ix:header>'
            f'{contexts}{UNIT_DECLARATIONS}{shares}</ix:header><p>{escape(caption)}</p>{table}</body></html>')
    return make_filing(accession, ticker=ticker, registrant=registrant or ticker, filed=filed, period_end=periods[0][1],
                       page=page.encode(), extraction=extract(page))


class OperatingIncomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.definition = facts.load_metrics(METRICS_FILE)["operating_income"]
        folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        periods = [(f"{year}-01-01", f"{year}-12-31") for year in (2025, 2024, 2023)]
        mnst = fixture_filing(MNST, "MNST", "2026-02-27", periods, MNST_CAPTION, mnst_table(),
                              registrant="Monster Beverage Corporation")
        de = fixture_filing(
            DE, "DE", "2022-12-15", [("2021-11-01", "2022-10-30")],
            "Segment information for the years ended October 30, 2022 and October 31, 2021",
            "<table><tr><td>OPERATING SEGMENTS</td><td>2022</td></tr><tr><td>Operating profit</td></tr>"
            '<tr><td>Total operating profit*</td><td><ix:nonFraction name="us-gaap:OperatingIncomeLoss" '
            'contextRef="fy2022" unitRef="usd" scale="6">9,508</ix:nonFraction></td></tr></table>',
        )
        corpus = make_corpus(folder, [mnst, de])
        path = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, [MNST, DE])
        cls.db = store.open_store(path)
        cls.addClassCleanup(cls.db.close)

    def location(self, accession, end):
        location, = self.db.execute(
            """SELECT fact.fact_id, figure.ordinal, figure.block
               FROM fact JOIN fact_figure USING (fact_id)
               JOIN figure ON figure.accession = fact.accession AND figure.ordinal = fact_figure.ordinal
               WHERE fact.accession = ? AND fact.name = ? AND fact.period_end = ? AND fact.members = '[]'""",
            (accession, OI, end),
        )
        return location

    def writable_fixture(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.db.backup(db)
        return db

    def test_mnst_operating_income(self):
        fact_id, ordinal, block = self.location(MNST, "2025-12-31")
        self.assertEqual(meaning.check(self.db, self.definition, fact_id),
                         {"ok": True, "cause": None, "label": "OPERATING INCOME", "ordinal": ordinal})
        self.assertEqual(meaning.statements_of(self.db, MNST, block), {"income"})

    def test_mnst_tags_without_title(self):
        """DELIBERATE PIN. MNST's continuing-operations EPS tags alone cannot establish the statement."""
        db = self.writable_fixture()
        db.execute("UPDATE block SET text = 'Segment information' WHERE accession = ? AND kind = 'prose'", (MNST,))
        fact_id, _, block = self.location(MNST, "2025-12-31")
        self.assertEqual(meaning.statements_of(db, MNST, block), set())
        self.assertEqual(meaning.check(db, self.definition, fact_id),
                         {"ok": False, "cause": "not in statement", "label": "OPERATING INCOME", "ordinal": None})

    def test_de_segment_profit(self):
        """DELIBERATE PIN. Deere's label passes on its own and the segment table still disqualifies it."""
        fact_id, _, block = self.location(DE, "2022-10-30")
        label = "Total operating profit*"
        self.assertTrue(meaning.passes(self.definition["label"], meaning.normalise(label)))
        self.assertEqual(meaning.statements_of(self.db, DE, block), set())
        self.assertEqual(meaning.check(self.db, self.definition, fact_id),
                         {"ok": False, "cause": "not in statement", "label": label, "ordinal": None})

    def test_other_operating_income_labels(self):
        """DELIBERATE PIN. Even a qualifying statement cannot rescue the DIS, MPC, ELV and RF labels."""
        db = self.writable_fixture()
        fact_id, _, block = self.location(MNST, "2025-12-31")
        db.execute("UPDATE block SET text = 'Consolidated statements of income' WHERE accession = ? AND kind = 'prose'",
                   (MNST,))
        self.assertEqual(meaning.statements_of(db, MNST, block), {"income"})
        for label in ("Total segment operating income(1)", "Income (loss) from continuing operations",
                      "Operating gain", "Operating gain (loss)", "Operational losses"):
            with self.subTest(label=label):
                db.execute("UPDATE cell SET text = ? WHERE accession = ? AND block = ? AND row = 11 AND position = 0",
                           (label, MNST, block))
                self.assertFalse(meaning.passes(self.definition["label"], meaning.normalise(label)))
                self.assertEqual(meaning.check(db, self.definition, fact_id),
                                 {"ok": False, "cause": "label mismatch", "label": label, "ordinal": None})


class StatementCaptionTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        store.create_schema(self.db)
        self.db.execute("INSERT INTO block VALUES (?, 0, 'prose', '')", (MNST,))
        self.db.execute("INSERT INTO block VALUES (?, 1, 'table', NULL)", (MNST,))

    def assert_caption(self, caption, expected):
        with self.subTest(caption=caption):
            self.db.execute("UPDATE block SET text = ? WHERE ordinal = 0", (caption,))
            self.assertEqual(meaning.statements_of(self.db, MNST, 1), expected)

    def test_year_quarter_and_period_endings(self):
        for title, suffix in [
            ("Statement of earnings", "for the fiscal year ended June 30, 2025"),
            ("STATEMENTS OF OPERATIONS", "FOR THE FISCAL YEARS ENDED 2025 AND 2024"),
            ("Statement of income", "for the quarter ended March 31, 2025"),
            ("Statements of profit and loss", "for the quarters ended June 30, 2025 and 2024"),
            ("Statement of income", "for the period ended April 30, 2025"),
            ("Statements of income", "for the periods ended December 31, 2025, 2024 and 2023"),
        ]:
            self.assert_caption(f"Consolidated {title} {suffix}", {"income"})

    def test_month_counts(self):
        for months in ("three", "six", "nine", "twelve", "3", "12"):
            self.assert_caption(f"Statements of income for the {months} months ended September 30, 2025",
                                {"income"})

    def test_other_statement_titles(self):
        self.assert_caption("Consolidated statements of cash flows for the fiscal years ended 2025 and 2024 "
                            "(in millions)", {"cash_flow"})
        self.assert_caption("Balance sheets for the periods ended December 31, 2025 and 2024", {"balance_sheet"})

    def test_title_in_third_table_row(self):
        self.db.execute("INSERT INTO cell (accession, block, row, position, text) VALUES (?, 1, 2, 0, ?)",
                        (MNST, "Statements of operations for the year ended December 31, 2025"))
        self.assertEqual(meaning.statements_of(self.db, MNST, 1), {"income"})

    def test_title_without_period(self):
        """DELIBERATE PIN. The reporting period remains optional."""
        self.assert_caption("Consolidated statements of income (in thousands)", {"income"})

    def test_prose_ending_with_the_statement_title(self):
        """DELIBERATE PIN. A caption can still end with the title after introductory prose."""
        self.assert_caption("The statements follow. Consolidated statements of income", {"income"})

    def test_title_at_start_with_period_and_units(self):
        self.assert_caption("Statements of income for the years ended December 31, 2025 and 2024 "
                            "(in thousands)", {"income"})

    def test_title_inside_a_different_subject(self):
        """DELIBERATE PIN. A segment caption may refer to a statement within its own subject."""
        for caption in (
            "Segment information comparing consolidated statements of income for the years ended December 31, 2025",
            "Segment information from consolidated statements of income of the guarantor "
            "for the year ended June 30, 2025",
            "Selected figures from statements of operations for the year ended June 30, 2025",
        ):
            self.assert_caption(caption, set())

    def test_reconciliation_and_supplemental_captions(self):
        for qualifier in ("ReConCiLiation", "SuPpleMental"):
            for caption in (
                f"{qualifier} schedule for consolidated statements of income",
                f"Consolidated statements of income ({qualifier} in thousands)",
                f"Consolidated statements of income for the years ended December 31, 2025 ({qualifier})",
            ):
                self.assert_caption(caption, set())

    def test_reconciliation_and_supplemental_table_rows(self):
        for qualifier in ("RECONCILIATION", "SUPPLEMENTAL"):
            with self.subTest(qualifier=qualifier):
                self.db.execute("DELETE FROM cell")
                for position, text in enumerate((qualifier, "Consolidated balance sheets")):
                    self.db.execute("INSERT INTO cell (accession, block, row, position, text) VALUES (?, 1, 0, ?, ?)",
                                    (MNST, position, text))
                self.assertEqual(meaning.statements_of(self.db, MNST, 1), set())

    def test_notes_and_incomplete_periods(self):
        """DELIBERATE PIN. Only a title followed by a complete period can end the caption this way."""
        for caption in (
            "Segment information for the years ended December 31, 2025, 2024 and 2023",
            "Condensed statements of income of the guarantor subsidiaries for the year ended December 31, 2025",
            "Reconciliation to consolidated statements of income by segment for the years ended December 31, 2025",
            "Statements of income for the years ended December 31, 2025 and 2024 by segment",
            "Statements of income for the years ended",
            "Statements of income for the years ended in the accompanying notes",
            "Statements of income for the months ended June 30, 2025",
            "Statements of income for the year ending December 31, 2025",
            "Statements of income for the year ended December 31, 2025 (amounts in millions) by segment",
            "Statements of income for the year ended December 31, 2025 (" + "x" * 59 + ")",
        ):
            self.assert_caption(caption, set())
