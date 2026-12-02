"""A served figure must mean what its metric says: `filingqa/meaning.py`, atoms ME1 to ME4.

Source: design-v1-s4b.md part C (C2 the four keys of a definition, C3 how a printed label is
read, C5 the three causes and how a label is written), part A (Honeywell), part E (the atoms and
the cases every author must cover) and part G (the rulings, which win).

The fault being fixed is a wrong number that looks right. Honeywell puts the standard
operating-income tag, with no members, on a row its segment note labels "Total Segment profit";
the rule believed the tag. So the two shapes this file is built around are

    Honeywell: tagged with the metric's own tag, printed once, in a segment note, on a row
               labelled "Total Segment profit"      ->  label mismatch: "Total Segment profit"
    Deere:     printed under the metric's own words ("Total operating profit*"), but only in a
               note and not in the income statement ->  not in statement: "Total operating profit*"
               (operating income only: the one metric that sets `statement_required`)

`check` returns the cause and the label apart; the status string the reader sees is
`<cause>: "<label>"` (C5), which `status_of` below composes so that the exact string is pinned.

Every store is built by the real extractor, checker and loader from a small page whose rows carry
the labels a filing prints. The definitions are passed to `check` directly, with the patterns of
C2, so no test here needs the shipped metrics file. Nothing here reaches the whole-corpus store.

Every test fails today: the module does not exist.
"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (CUSTOM, ISO4217, UNIT_DECLARATIONS, XBRLI, make_corpus,  # noqa: E402
                              make_filing)

G = "us-gaap:"
OI_TAG = G + "OperatingIncomeLoss"
REV_TAG = G + "RevenueFromContractWithCustomerExcludingAssessedTax"
REVENUES = G + "Revenues"
NI = G + "NetIncomeLoss"
PL = G + "ProfitLoss"
TAX = G + "IncomeTaxExpenseBenefit"
EPS = G + "EarningsPerShareBasic"
EPS_DILUTED = G + "EarningsPerShareDiluted"
ASSETS = G + "Assets"
LIABILITIES = G + "Liabilities"
LIABILITIES_AND_EQUITY = G + "LiabilitiesAndStockholdersEquity"
CF_OPERATING = G + "NetCashProvidedByUsedInOperatingActivities"
CF_INVESTING = G + "NetCashProvidedByUsedInInvestingActivities"
CF_FINANCING = G + "NetCashProvidedByUsedInFinancingActivities"
DDA = G + "DepreciationDepletionAndAmortization"

# The patterns of design-v1-s4b.md C2, as written there.
REVENUE = {
    "kind": "duration", "unit": "USD", "rule": "first", "candidates": [REVENUES, REV_TAG],
    "statements": ["income"],
    "label": {
        "accept": ["\\b(revenues?|sales)\\b"],
        "reject": ["\\bcosts?\\b", "\\bsegments?\\b", "\\b(deferred|unearned|intersegment)\\b",
                   "\\bfrom related part", "\\bpre tax\\b", "\\b(percent|growth|change)\\b",
                   "\\bby (product|geograph|timing|segment)", "\\bcontracts? with customers\\b"]},
}
OPERATING_INCOME = {
    "kind": "duration", "unit": "USD", "rule": "first", "candidates": [OI_TAG],
    "statements": ["income"], "statement_required": True,
    "label": {
        "accept": ["\\b(operating (income|profit|earnings|loss)|(income|earnings|profit|loss)"
                   "( loss| income| earnings)? from operations)\\b"],
        "reject": ["\\bsegments?\\b",
                   "\\b(before|excluding|adjusted|margin|other operating income|non gaap)\\b"]},
}
NET_INCOME = {
    "kind": "duration", "unit": "USD", "rule": "first", "candidates": [NI, PL],
    "statements": ["income"],
    "label": {
        "accept": ["\\bnet (income|earnings|loss|profit)\\b", "^profit\\b", "^earnings$",
                   "\\bearnings attributable to\\b"],
        "reject": ["\\b(before|comprehensive|discontinued|adjusted|margin)\\b",
                   "attributable to (the )?non ?controlling",
                   "\\bper (common |diluted |basic )?share$"]},
}
DEPRECIATION = {
    "kind": "duration", "unit": "USD", "rule": "largest", "positive": True, "candidates": [DDA],
    "statements": ["cash_flow", "income"], "label_strict": True,
    "label": {
        "accept": ["depreciation.*amortization", "amortization.*depreciation", "\\bdd&a\\b",
                   "depreciation( and)? depletion"],
        "reject": ["\\b(excluding|accumulated|impairments?|write offs?)\\b", "\\bsegments?\\b",
                   "amortization of (property|premises)(?!.*(intangib|other|content))"]},
}
TOTAL_ASSETS = {
    "kind": "instant", "unit": "USD", "rule": "first", "candidates": [ASSETS],
    "statements": ["balance_sheet"],
    "label": {
        "accept": ["\\bassets\\b"],
        "reject": ["\\b(current|segments?|net|other|average|intangible|identifiable|liabilities"
                   "|deferred)\\b"]},
}
EQUITY = {
    "kind": "instant", "unit": "USD", "rule": "first", "candidates": [G + "StockholdersEquity"],
    "statements": ["balance_sheet"],
    "label": {
        "accept": ["\\b(equity|deficit|investment|capital)\\b"],
        "reject": ["\\b(liabilities|non ?controlling interests?$|per share|preferred|additional"
                   "|paid in|working)\\b"]},
}
INTEREST = {
    "kind": "duration", "unit": "USD", "rule": "first", "candidates": [G + "InterestExpense"],
    "statements": ["income"],
    "label": {
        "accept": ["\\binterest\\b.*\\b(expense|expenses|charges)\\b"],
        "reject": ["\\b(income|non ?interest|before|after|paid|excluding)\\b",
                   "\\bnet\\b(?! of (the )?(portion )?capitali[sz]ed)"]},
}
STOCK_COMPENSATION = {
    "kind": "duration", "unit": "USD", "rule": "first", "candidates": [G + "ShareBasedCompensation"],
    "statements": ["cash_flow"],
    "label": {
        "accept": ["\\b(stock|share|shared|equity)\\b.*\\bcompensation\\b",
                   "\\bcompensation\\b.*\\b(stock|share|shared|equity)\\b",
                   "\\bshare based (payment|plans)\\b", "\\bnon ?cash compensation\\b",
                   "^(total )?compensation (expense|cost)s?$"],
        "reject": ["\\b(tax benefit|unrecognized|after tax|excluding|capitalized$)\\b"]},
}
# A rule small enough to work every outcome by hand.
WIDGETS = {"accept": ["\\bwidgets?\\b"], "reject": ["\\bbroken\\b"]}

NOTE = "Notes to consolidated financial statements, continued. The table below gives further detail."
MEMBER = ('<xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="test:Axis">test:Member'
          '</xbrldi:explicitMember></xbrli:segment></xbrli:entity>')
CONTEXTS = "".join([
    '<xbrli:context id="fy"><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>'
    '<xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>',
    f'<xbrli:context id="fy_member">{MEMBER}<xbrli:period><xbrli:startDate>2025-01-01'
    '</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>',
    '<xbrli:context id="end"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant>'
    '</xbrli:period></xbrli:context>',
    f'<xbrli:context id="end_member">{MEMBER}<xbrli:period><xbrli:instant>2025-12-31</xbrli:instant>'
    '</xbrli:period></xbrli:context>',
    '<xbrli:context id="py"><xbrli:period><xbrli:startDate>2024-01-01</xbrli:startDate>'
    '<xbrli:endDate>2024-12-31</xbrli:endDate></xbrli:period></xbrli:context>',
])
ACC_HON = "0000773840-26-000013"
ACC_DE = "0000315189-24-000050"
ACC_ONE = "0000000101-26-000001"
ACC_TWO = "0000000102-26-000001"


def fig(tag, text, context="fy", unit="usd", scale=6):
    """One tagged figure as a filing writes it."""
    return (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="{unit}" '
            f'scale="{scale}">{text}</ix:nonFraction>')


def table(*rows):
    """A table: each row a list of cells, a cell a string or (string, colspan)."""
    out = []
    for row in rows:
        cells = []
        for cell in row:
            text, span = cell if isinstance(cell, tuple) else (cell, 1)
            cells.append(f'<td colspan="{span}">{text}</td>' if span != 1 else f"<td>{text}</td>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    return "<table>" + "".join(out) + "</table>"


def filing(accession, ticker, parts):
    """A filing from prose strings and tables in page order. The extractor joins the paragraphs
    between two tables into one prose block, so the block before a table ends with the last
    paragraph written before it."""
    body = "".join(part if part.startswith("<table>") else f"<p>{part}</p>" for part in parts)
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="{ISO4217}"
 xmlns:currency="{ISO4217}" xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{UNIT_DECLARATIONS}{CONTEXTS}</ix:header>
{body}
<p>End of the exhibit.</p>
</body></html>""".encode()
    return make_filing(accession, extraction=extract(page.decode()), page=page, ticker=ticker,
                       registrant=f"{ticker} Corporation", form="10-K", filed="2026-02-17",
                       period_end="2025-12-31")


def status_of(result):
    """The status string of C5, composed from what `check` returns."""
    if result["label"] is None:
        return result["cause"]
    return f'{result["cause"]}: "{result["label"]}"'


class StoreCase(unittest.TestCase):
    """One store per class, built once by the real loader."""
    SPECS = ()

    @classmethod
    def setUpClass(cls):
        from filingqa import meaning
        cls.meaning = meaning
        cls._folder = tempfile.TemporaryDirectory()
        specs = cls.specs()
        corpus = make_corpus(Path(cls._folder.name), specs)
        cls.path = Path(cls._folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, cls.path, [item["accession"] for item in specs])
        cls.db = store.open_store(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls._folder.cleanup()

    def fact(self, tag, accession=None, period_end="2025-12-31"):
        """The handle of the one fact with this tag, no members and this period end."""
        rows = self.db.execute(
            "SELECT fact_id FROM fact WHERE name = ? AND members = '[]' AND period_end = ?"
            + (" AND accession = ?" if accession else ""),
            (tag, period_end, accession) if accession else (tag, period_end)).fetchall()
        self.assertEqual(len(rows), 1, (tag, rows))
        return rows[0][0]

    def ordinals(self, fact_id):
        return [row[0] for row in self.db.execute(
            "SELECT ordinal FROM fact_figure WHERE fact_id = ? ORDER BY ordinal", (fact_id,))]

    def block_of(self, tag, accession=None, nth=0):
        """The table that holds the nth printed figure of the no-member fact with this tag."""
        fact_id = self.fact(tag, accession)
        ordinal = self.ordinals(fact_id)[nth]
        accession = self.db.execute("SELECT accession FROM fact WHERE fact_id = ?",
                                    (fact_id,)).fetchone()[0]
        return accession, self.db.execute(
            "SELECT block FROM figure WHERE accession = ? AND ordinal = ?",
            (accession, ordinal)).fetchone()[0]

    def check(self, definition, tag, accession=None):
        return self.meaning.check(self.db, definition, self.fact(tag, accession))

    def assert_passes(self, result, label, ordinal=None):
        self.assertEqual(set(result), {"ok", "cause", "label", "ordinal"})
        self.assertIs(result["ok"], True, result)
        self.assertIsNone(result["cause"])
        self.assertEqual(result["label"], label)
        if ordinal is not None:
            self.assertEqual(result["ordinal"], ordinal)

    def assert_refused(self, result, status):
        self.assertEqual(set(result), {"ok", "cause", "label", "ordinal"})
        self.assertIs(result["ok"], False, result)
        self.assertIn(result["cause"], ("label mismatch", "not in statement", "no printed label"))
        self.assertEqual(status_of(result), status)
        # A refused figure must not be citable (C5): no place is accepted.
        self.assertIsNone(result["ordinal"])


# --------------------------------------------------------------------------------------------
# ME1: normalise, is_generic, passes
# --------------------------------------------------------------------------------------------

class PureCase(unittest.TestCase):
    def setUp(self):
        from filingqa import meaning
        self.meaning = meaning


class NormaliseTests(PureCase):
    def test_lower_case_punctuation_and_spacing(self):
        """C3 step 2: lower case; every character that is not a letter, `&`, an apostrophe or a
        space is made a space; spaces are collapsed."""
        cases = {
            "Total Segment profit": "total segment profit",
            "TOTAL REVENUES": "total revenues",
            "  Net   sales  ": "net sales",
            "Selling, general & administrative expenses": "selling general & administrative expenses",
            "INTEREST EXPENSE—NET": "interest expense net",
            "Capital expenditures – excluding equipment leased to others":
                "capital expenditures excluding equipment leased to others",
            "Stock-based compensation": "stock based compensation",
            "Earnings/(loss) from operations": "earnings loss from operations",
            "AT&T Inc.": "at&t inc",
            "DD&A": "dd&a",
            "Balance at December 31, 2025": "balance at december",
            "Interest expense, net of capitalized interest of $5 and $7":
                "interest expense net of capitalized interest of and",
            "": "",
            "   ": "",
            "$ 1,234.5 %": "",
        }
        for printed, expected in cases.items():
            with self.subTest(printed=printed):
                self.assertEqual(self.meaning.normalise(printed), expected)

    def test_a_trailing_colon_and_a_loss_in_brackets(self):
        """A colon is punctuation; "(loss)" is not a note reference, so its word stays."""
        cases = {
            "Net revenues:": "net revenues",
            "Segment Operating Income:": "segment operating income",
            "Operating income (loss)": "operating income loss",
            "Income (loss) from operations": "income loss from operations",
            "Net income (loss) attributable to shareholders:": "net income loss attributable to shareholders",
            "Depreciation and depletion (includes impairments)":
                "depreciation and depletion includes impairments",
            "Compensation expense (after-tax)": "compensation expense after tax",
        }
        for printed, expected in cases.items():
            with self.subTest(printed=printed):
                self.assertEqual(self.meaning.normalise(printed), expected)

    def test_footnote_marks_and_note_references_are_removed(self):
        """A parenthesised note reference such as "(Note 6)", "(1)" or "(a)" is removed, and so
        is a footnote digit glued to a word. The examples are labels of the corpus (B3, D3)."""
        cases = {
            "Total segment operating income(1)": "total segment operating income",
            "Revenue(1)": "revenue",
            "Compensation expense (after-tax)(a)(b)": "compensation expense after tax",
            "Compensation expense (after-tax)(a)": "compensation expense after tax",
            "Depreciation and amortization of property, plant and equipment (Note 6)":
                "depreciation and amortization of property plant and equipment",
            "Interest expense on outstanding debt(1)": "interest expense on outstanding debt",
            "Other segment items1": "other segment items",
            "Revenues2": "revenues",
            "Total operating profit*": "total operating profit",
            "Depreciation and Amortization*": "depreciation and amortization",
        }
        for printed, expected in cases.items():
            with self.subTest(printed=printed):
                self.assertEqual(self.meaning.normalise(printed), expected)

    def test_a_curly_apostrophe_is_made_straight_and_kept(self):
        self.assertEqual(self.meaning.normalise("Total stockholders’ equity"),
                         "total stockholders' equity")
        self.assertEqual(self.meaning.normalise("Total shareholders' equity"),
                         "total shareholders' equity")
        self.assertEqual(self.meaning.normalise("Citigroup’s net income"), "citigroup's net income")

    def test_line_breaks_and_tabs_inside_a_cell_are_spaces(self):
        for printed in ("Total\nSegment\nprofit", "Total\r\nSegment\tprofit",
                        "Total Segment   profit", "\nTotal Segment profit\n"):
            with self.subTest(printed=printed):
                self.assertEqual(self.meaning.normalise(printed), "total segment profit")

    def test_the_result_is_stable_when_normalised_again(self):
        for printed in ("Total Segment profit", "Operating income (loss)", "AT&T Inc.",
                        "Total stockholders’ equity", "Revenue(1)"):
            with self.subTest(printed=printed):
                once = self.meaning.normalise(printed)
                self.assertEqual(self.meaning.normalise(once), once)
                self.assertIsInstance(once, str)


class GenericTests(PureCase):
    WORDS = ("total totals consolidated company companies worldwide combined reported gaap as the "
             "and of for at in amount amounts balance balances end ending period year quarter "
             "unaudited january february march april may june july august september october "
             "november december").split()

    def test_blank_is_generic(self):
        self.assertIs(self.meaning.is_generic(""), True)

    def test_every_word_of_the_list_alone_is_generic(self):
        """C3 step 3, the whole list, word by word."""
        self.assertEqual(len(self.WORDS), 38)
        for word in self.WORDS:
            with self.subTest(word=word):
                self.assertIs(self.meaning.is_generic(word), True)

    def test_labels_made_only_of_those_words_are_generic(self):
        for printed in ("Total", "TOTAL", "Totals", "Consolidated", "Total Company",
                        "Worldwide total", "Total consolidated", "Balance at December 31, 2025",
                        "Balances as of June 30", "End of period", "Total, as reported",
                        "August (unaudited)", "GAAP", "Total:", "Total(1)"):
            with self.subTest(printed=printed):
                self.assertIs(self.meaning.is_generic(self.meaning.normalise(printed)), True)

    def test_one_word_outside_the_list_makes_a_label_not_generic(self):
        for printed in ("Total Segment profit", "Total revenues", "Total assets", "Segment",
                        "Consolidated revenue", "Net", "Other", "AT&T Inc.", "Total net",
                        "Europe", "Totally", "Subtotal", "Total company's"):
            with self.subTest(printed=printed):
                self.assertIs(self.meaning.is_generic(self.meaning.normalise(printed)), False)


class PassesTests(PureCase):
    def passes(self, rule, printed):
        result = self.meaning.passes(rule, self.meaning.normalise(printed))
        self.assertIsInstance(result, bool)
        return result

    def test_accept_alone(self):
        rule = {"accept": ["\\bwidgets?\\b"], "reject": []}
        self.assertIs(self.passes(rule, "Total widgets"), True)
        self.assertIs(self.passes(rule, "Widget"), True)
        self.assertIs(self.passes(rule, "Total gadgets"), False)
        self.assertIs(self.passes(rule, "Widgetry"), False)

    def test_any_one_accept_pattern_is_enough(self):
        rule = {"accept": ["\\bwidgets\\b", "\\bgadgets\\b"], "reject": []}
        self.assertIs(self.passes(rule, "Gadgets"), True)
        self.assertIs(self.passes(rule, "Widgets"), True)
        self.assertIs(self.passes(rule, "Sprockets"), False)

    def test_reject_alone_never_passes_a_label(self):
        """With no accept pattern found a label fails whether or not a reject pattern is."""
        self.assertIs(self.passes(WIDGETS, "Broken things"), False)
        self.assertIs(self.passes(WIDGETS, "Whole things"), False)

    def test_accept_and_reject_together_reject_wins(self):
        self.assertIs(self.passes(WIDGETS, "Widgets"), True)
        self.assertIs(self.passes(WIDGETS, "Broken widgets"), False)
        self.assertIs(self.passes(WIDGETS, "Widgets, broken"), False)

    def test_any_one_reject_pattern_is_enough(self):
        rule = {"accept": ["\\bwidgets\\b"], "reject": ["\\bbroken\\b", "\\breturned\\b"]}
        self.assertIs(self.passes(rule, "Widgets returned"), False)
        self.assertIs(self.passes(rule, "Widgets broken"), False)
        self.assertIs(self.passes(rule, "Widgets sold"), True)

    def test_a_pattern_is_found_anywhere_in_the_label_not_matched_from_its_start(self):
        rule = {"accept": ["widgets"], "reject": ["^total$"]}
        self.assertIs(self.passes(rule, "Net sales of widgets to customers"), True)
        # An anchored pattern is honoured as written.
        rule = {"accept": ["^profit\\b", "^earnings$"], "reject": []}
        self.assertIs(self.passes(rule, "Profit of consolidated and affiliated companies"), True)
        self.assertIs(self.passes(rule, "Gross profit"), False)
        self.assertIs(self.passes(rule, "Earnings"), True)
        self.assertIs(self.passes(rule, "Earnings per share"), False)

    def test_an_empty_text_never_passes(self):
        """Stated in ME1: even a pattern that matches the empty string does not pass it."""
        for rule in ({"accept": [".*"], "reject": []}, {"accept": ["^$"], "reject": []},
                     {"accept": ["x*"], "reject": []}):
            with self.subTest(rule=rule):
                self.assertIs(self.meaning.passes(rule, ""), False)
                self.assertIs(self.passes(rule, "   "), False)
                self.assertIs(self.passes(rule, "(1)"), False)

    def test_normalisation_decides_on_the_accept_side(self):
        """Each label is accepted only because it was normalised first."""
        cases = [
            (OPERATING_INCOME, "INCOME (LOSS) FROM OPERATIONS"),
            (OPERATING_INCOME, "Earnings/(loss) from operations"),
            (OPERATING_INCOME, "Operating\nincome"),
            (OPERATING_INCOME, "Operating   Income (Note 6)"),
            (REVENUE, "Revenues2"),
            (REVENUE, "REVENUE(1)"),
            (STOCK_COMPENSATION, "Stock-based\ncompensation"),
            (STOCK_COMPENSATION, "Non-cash compensation"),
            (EQUITY, "TOTAL STOCKHOLDERS’ EQUITY"),
            (NET_INCOME, "Earnings:"),
            (INTEREST, "Interest expense, net of capitalized interest"),
        ]
        for definition, printed in cases:
            with self.subTest(printed=printed):
                self.assertIs(self.passes(definition["label"], printed), True)

    def test_normalisation_decides_on_the_reject_side(self):
        """Each label holds the metric's words and is refused only because the reject pattern
        is read against the normalised text."""
        cases = [
            (OPERATING_INCOME, "Non-GAAP operating income"),
            (OPERATING_INCOME, "SEGMENT\nOPERATING INCOME"),
            (OPERATING_INCOME, "Total Segment Operating Income(1)"),
            (REVENUE, "Pre-tax revenue"),
            (REVENUE, "Revenue from contracts with customers (b)"),
            (REVENUE, "Total revenue\nfrom related parties"),
            (DEPRECIATION, "Amortization, depreciation and write-offs"),
            (DEPRECIATION, "Depreciation and depletion (includes impairments)"),
            (NET_INCOME, "Net income per share:"),
            (NET_INCOME, "Net income per diluted share (1)"),
            (NET_INCOME, "Net income attributable to non-controlling interests"),
            (STOCK_COMPENSATION, "Compensation expense (after-tax)(a)(b)"),
            (STOCK_COMPENSATION, "Stock-based compensation, net of amounts capitalized."),
            (INTEREST, "INTEREST EXPENSE—NET"),
            (INTEREST, "Interest expense, net (F)"),
        ]
        for definition, printed in cases:
            with self.subTest(printed=printed):
                self.assertIs(self.passes(definition["label"], printed), False)

    def test_the_labels_part_a_and_part_d_name_under_the_patterns_of_c2(self):
        """The corpus labels of A2, B4 and D3 against the shipped patterns: (definition, label,
        passes). A row label that is refused here is never rescued by a heading."""
        cases = [
            (OPERATING_INCOME, "Total Segment profit", False),
            (OPERATING_INCOME, "Segment profit", False),
            (OPERATING_INCOME, "Total segment operating income(1)", False),
            (OPERATING_INCOME, "Operating gain (loss)", False),
            (OPERATING_INCOME, "Operational losses", False),
            (OPERATING_INCOME, "Segment operating earnings", False),
            (OPERATING_INCOME, "Operating expenses", False),
            (OPERATING_INCOME, "Income (loss) from continuing operations", False),
            (OPERATING_INCOME, "Income from continuing operations before taxes", False),
            (OPERATING_INCOME, "Operating income", True),
            (OPERATING_INCOME, "Income from operations", True),
            (OPERATING_INCOME, "Operating income (loss)", True),
            (OPERATING_INCOME, "Total operating profit*", True),   # Deere: the statement rule's
            (OPERATING_INCOME, "Earnings/(loss) from operations", True),
            (REVENUE, "Total Net sales", True),
            (REVENUE, "Total revenue", True),
            (REVENUE, "Total revenues net of interest expense", True),
            (REVENUE, "Total segment revenue", False),
            (REVENUE, "Total revenue from related parties", False),
            (REVENUE, "Noninterest income from contracts with customers", False),
            (REVENUE, "Hybrid Cloud segment net revenues", False),
            (REVENUE, "Investment services fee income", False),
            (REVENUE, "Cost of products and services sold", False),
            (DEPRECIATION, "Depreciation and amortization", True),
            (DEPRECIATION, "Depreciation, amortization, and other", True),
            (DEPRECIATION, "Net Accretion and Amortization", False),
            (DEPRECIATION, "Depreciation and amortization, excluding amortization of intangible assets", False),
            (DEPRECIATION, "Depreciation and amortization of property, plant and equipment", False),
            (DEPRECIATION, "Depreciation and amortization of property, equipment and intangibles", True),
            (DEPRECIATION, "Depreciation, amortization and impairment", False),
            (DEPRECIATION, "Depreciation expense", False),
            (TOTAL_ASSETS, "Total assets", True),
            (TOTAL_ASSETS, "Total current assets", False),
            (TOTAL_ASSETS, "Segment assets", False),
            (TOTAL_ASSETS, "Total liabilities and equity", False),
            (INTEREST, "Interest expense", True),
            (INTEREST, "Interest and other financial charges", True),
            (INTEREST, "Interest expense, net", False),
            (INTEREST, "Net interest expense", False),
            (INTEREST, "Debt", False),
        ]
        for definition, printed, expected in cases:
            with self.subTest(printed=printed):
                self.assertIs(self.passes(definition["label"], printed), expected)


# --------------------------------------------------------------------------------------------
# The Honeywell shape (part A), cut to the rows of A2 and A3
# --------------------------------------------------------------------------------------------

def member(tag, text):
    return fig(tag, text, context="fy_member")


def honeywell():
    statement = table(
        ["", ("Years Ended December 31,", 3)],
        ["", "2025", "2024", "2023"],
        ["", ("(Dollars in millions, except per share amounts)", 3)],
        ["Net sales", "$", fig(REV_TAG, "37,442"), ""],
        ["Total Cost of products and services sold", "", fig(G + "CostOfGoodsAndServicesSold", "23,613"), ""],
        ["Research and development expenses", "", fig(G + "ResearchAndDevelopmentExpense", "1,812"), ""],
        ["Selling, general and administrative expenses", "",
         fig(G + "SellingGeneralAndAdministrativeExpense", "5,450"), ""],
        ["Impairment of goodwill", "", fig(G + "GoodwillImpairmentLoss", "724"), ""],
        ["Interest and other financial charges", "", fig(G + "InterestAndDebtExpense", "1,344"), ""],
        ["Total costs, expenses and other", "", fig("test:CostsAndExpenses", "31,966"), ""],
        ["Income from continuing operations before taxes", "", fig("test:PreTaxIncome", "5,476"), ""],
        ["Tax expense", "", fig(TAX, "1,008"), ""],
        ["Net income", "", fig(PL, "4,772"), ""],
        ["Net income attributable to Honeywell", "$", fig(NI, "4,729"), ""],
        ["Total earnings per share of common stock—basic", "$",
         fig(EPS, "7.40", unit="USD_per_share", scale=0), ""],
    )
    segments = table(
        ["Year Ended December 31, 2025", "Aerospace Technologies", "Industrial Automation",
         "Corporate and All Other", "Total Honeywell"],
        ["Net sales", "", "", "", ""],
        ["Total Net sales", member(REV_TAG, "17,510"), "", "", fig(REV_TAG, "37,442")],
        ["Less", "", "", "", ""],
        ["Cost of products and services sold", member(G + "CostOfGoodsAndServicesSold", "11,282"), "", "", ""],
        ["Selling, general and administrative expenses",
         member(G + "SellingGeneralAndAdministrativeExpense", "737"), "", "", ""],
        ["Other segment items1", member(G + "SegmentReportingOtherItemAmount", "1,207"), "", "", ""],
        ["Total Segment profit", member(OI_TAG, "4,284"), "", "", fig(OI_TAG, "8,127")],
        ["Depreciation and amortization", "", "", "", fig(G + "DepreciationDepletionAndAmortization", "1,388")],
        ["Capital expenditures", "", "", "", fig(G + "SegmentExpenditureAdditionToLongLivedAssets", "986")],
    )
    reconciliation = table(
        ["", "2025"],
        ["Segment profit", fig(G + "SegmentReportingSegmentProfitLoss", "8,127")],
        ["Interest and other financial charges", fig(G + "InterestAndDebtExpense", "1,344")],
        ["Amortization of acquisition-related intangibles", fig("test:AcquisitionAmortization", "570")],
        ["Impairment of goodwill", fig(G + "GoodwillImpairmentLoss", "724")],
        ["Income before taxes", fig("test:PreTaxIncome", "5,476")],
    )
    return filing(ACC_HON, "HON", [
        "The financial statements follow.",
        "HONEYWELL INTERNATIONAL INC. CONSOLIDATED STATEMENT OF OPERATIONS",
        statement,
        "HONEYWELL INTERNATIONAL INC. NOTES TO CONSOLIDATED FINANCIAL STATEMENTS—(Continued) "
        "(Dollars in tables in millions, except per share amounts)",
        segments,
        "A reconciliation of segment profit to consolidated income before taxes are as follows:",
        reconciliation,
    ])


def deere():
    statement = table(
        ["", "2024"],
        ["Net sales", fig(REVENUES, "44,759")],
        ["Total costs and expenses", fig("test:CostsAndExpenses", "42,000")],
        ["Provision for income taxes", fig(TAX, "2,094")],
        ["Net income attributable to Deere & Company", fig(NI, "7,100")],
        ["Basic", fig(EPS, "25.73", unit="USD_per_share", scale=0)],
    )
    segments = table(
        ["", "2024"],
        ["Operating profit", ""],
        ["Production and precision agriculture", member(OI_TAG, "5,099")],
        ["Small agriculture and turf", member(OI_TAG, "1,627")],
        ["Total operating profit*", fig(OI_TAG, "9,039")],
        ["Interest income", fig("test:InterestIncome", "500")],
        ["Income taxes", member(TAX, "2,094")],
        ["Net income attributable to Deere & Company", fig(NI, "7,100")],
    )
    return filing(ACC_DE, "DE", [
        "The financial statements follow.",
        "DEERE & COMPANY STATEMENTS OF CONSOLIDATED INCOME",
        statement,
        "Notes to consolidated financial statements. Information relating to operations by "
        "operating segment follows for the years ended.",
        segments,
    ])


class HoneywellShapeTests(StoreCase):
    @classmethod
    def specs(cls):
        return [honeywell(), deere()]

    def test_the_fact_is_printed_once_in_the_segment_note_on_the_row_total_segment_profit(self):
        """A1 and A2: one printed place, in the segment note; the statement has no such cell."""
        fact_id = self.fact(OI_TAG, ACC_HON)
        places = self.meaning.printed_places(self.db, fact_id)
        self.assertEqual(len(places), 1)
        self.assertEqual(places[0]["row_label"], "Total Segment profit")
        self.assertEqual(self.meaning.statements_of(self.db, ACC_HON, places[0]["block"]), set())
        statement = self.block_of(NI, ACC_HON)[1]
        self.assertNotEqual(places[0]["block"], statement)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM figure WHERE accession = ? AND block = ? AND name = ?",
            (ACC_HON, statement, OI_TAG)).fetchone()[0], 0)

    def test_honeywell_operating_income_is_refused_with_the_exact_status(self):
        """A5: no value, and the status names the printed label."""
        result = self.check(OPERATING_INCOME, OI_TAG, ACC_HON)
        self.assertIs(result["ok"], False)
        self.assertEqual(result["cause"], "label mismatch")
        self.assertEqual(result["label"], "Total Segment profit")
        self.assert_refused(result, 'label mismatch: "Total Segment profit"')

    def test_the_label_rule_alone_refuses_it_without_the_statement_rule(self):
        """The cause is the label, not the place: with `statement_required` taken off the
        definition the answer is the same string."""
        for change in ({"statement_required": False}, None):
            definition = dict(OPERATING_INCOME)
            if change is None:
                del definition["statement_required"]
            else:
                definition.update(change)
            with self.subTest(change=change):
                self.assert_refused(self.check(definition, OI_TAG, ACC_HON),
                                    'label mismatch: "Total Segment profit"')

    def test_the_segment_table_and_the_reconciliation_are_not_statements_and_the_statement_is(self):
        accession, statement = self.block_of(NI, ACC_HON)
        self.assertEqual(self.meaning.statements_of(self.db, accession, statement), {"income"})
        _, segments = self.block_of(OI_TAG, ACC_HON)
        self.assertEqual(self.meaning.statements_of(self.db, accession, segments), set())
        _, reconciliation = self.block_of(G + "SegmentReportingSegmentProfitLoss", ACC_HON)
        self.assertEqual(self.meaning.statements_of(self.db, accession, reconciliation), set())

    def test_the_other_tag_of_the_same_number_is_refused_too(self):
        """A2: 8,127 is printed again as "Segment profit" under another tag. Whatever tag a
        figure carries, the words beside it decide."""
        self.assert_refused(self.check(OPERATING_INCOME, G + "SegmentReportingSegmentProfitLoss", ACC_HON),
                            'label mismatch: "Segment profit"')

    def test_honeywell_revenue_is_served_from_its_statement_row(self):
        """NOTHING ELSE MOVES for a figure whose label means its metric: revenue, printed in
        the statement as "Net sales" and again in the segment note as "Total Net sales", passes
        with the label of its first place, the statement's."""
        fact_id = self.fact(REV_TAG, ACC_HON)
        ordinals = self.ordinals(fact_id)
        self.assertEqual(len(ordinals), 2)
        self.assert_passes(self.meaning.check(self.db, REVENUE, fact_id), "Net sales", ordinals[0])

    def test_honeywell_net_income_and_tax_pass_under_their_printed_labels(self):
        self.assert_passes(self.check(NET_INCOME, NI, ACC_HON), "Net income attributable to Honeywell")
        self.assert_passes(self.check(NET_INCOME, PL, ACC_HON), "Net income")

    def test_deere_is_refused_as_not_in_statement_with_the_label_as_printed(self):
        """The Deere shape: the label reads like the metric and the label rule passes it; it is
        printed only in a note. The footnote mark stays in the status, as D3 has it."""
        fact_id = self.fact(OI_TAG, ACC_DE)
        places = self.meaning.printed_places(self.db, fact_id)
        self.assertEqual([place["row_label"] for place in places], ["Total operating profit*"])
        result = self.meaning.check(self.db, OPERATING_INCOME, fact_id)
        self.assertEqual(result["cause"], "not in statement")
        self.assertEqual(result["label"], "Total operating profit*")
        self.assert_refused(result, 'not in statement: "Total operating profit*"')

    def test_deeres_segment_table_holds_a_net_income_tag_and_is_still_not_an_income_statement(self):
        """C3 step 5: it holds net income with no members, and no income tax, revenue or
        earnings per share with no members."""
        accession, segments = self.block_of(OI_TAG, ACC_DE)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM figure WHERE accession = ? AND block = ? AND name = ? AND members = '[]'",
            (accession, segments, NI)).fetchone()[0], 1)
        self.assertEqual(self.meaning.statements_of(self.db, accession, segments), set())
        statement = self.block_of(REVENUES, ACC_DE)[1]
        self.assertEqual(self.meaning.statements_of(self.db, accession, statement), {"income"})

    def test_the_statement_rule_is_for_operating_income_only(self):
        """The same fact under the same patterns without `statement_required` passes, with its
        label: no other metric is held to its statement (C1, option 4e)."""
        for change in ({"statement_required": False}, None):
            definition = dict(OPERATING_INCOME)
            if change is None:
                del definition["statement_required"]
            else:
                definition.update(change)
            with self.subTest(change=change):
                fact_id = self.fact(OI_TAG, ACC_DE)
                self.assert_passes(self.meaning.check(self.db, definition, fact_id),
                                   "Total operating profit*", self.ordinals(fact_id)[0])

    def test_deeres_net_income_printed_in_statement_and_note_passes_without_the_statement_rule(self):
        fact_id = self.fact(NI, ACC_DE)
        self.assertEqual(len(self.ordinals(fact_id)), 2)
        self.assert_passes(self.meaning.check(self.db, NET_INCOME, fact_id),
                           "Net income attributable to Deere & Company", self.ordinals(fact_id)[0])


# --------------------------------------------------------------------------------------------
# ME2: the printed places of a fact
# --------------------------------------------------------------------------------------------

def filler(count, start=0):
    """Rows that are not headings: each holds a number."""
    return [[f"Item {chr(65 + (index + start) % 26)}{chr(65 + (index + start) // 26)}", "1"]
            for index in range(count)]


class PrintedPlacesTests(StoreCase):
    @classmethod
    def specs(cls):
        return [filing(ACC_ONE, "AAA", [
            NOTE,
            # 0: a row label after a blank cell, a currency sign and a year
            table(["Region", "Amount", "Share"],
                  ["", "2025", "$", "Net sales", fig("test:RowLabel", "10"), "Europe"]),
            NOTE,
            # 1: no cell of the row holds a letter
            table(["Region", "Amount", "Share"],
                  ["", "$", fig("test:NoRowLabel", "11")]),
            NOTE,
            # 2: a section heading with data rows between it and the figure
            table(["Net revenues:", "", ""],
                  ["Products", "", "100"],
                  ["Services", "", "200"],
                  ["Total", "$", fig("test:Heading", "300")]),
            NOTE,
            # 3: the heading is exactly fifteen rows above
            table(["Fifteen above", ""], *filler(14), ["Total", fig("test:Fifteen", "12")]),
            NOTE,
            # 4: the nearest row of words is sixteen rows above
            table(["Sixteen above", ""], *filler(15), ["Total", fig("test:Sixteen", "13")]),
            NOTE,
            # 5: two cells of words is a heading, and its first cell is the heading
            table(["Net revenues", "by quarter", ""],
                  ["Total", "$", fig("test:TwoCells", "14")]),
            NOTE,
            # 6: three cells of words is not a heading
            table(["Net revenues", "by quarter", "restated"],
                  ["Total", "$", fig("test:ThreeCells", "15")]),
            NOTE,
            # 7: a note of units is not a heading; the search goes on above it
            table(["Net revenues", ""],
                  ["(In millions)", ""],
                  ["Total", fig("test:UnitNote", "16")]),
            NOTE,
            # 8: a row that holds a number is not a heading
            table(["Net revenues", "2025"],
                  ["Cost of sales", "40"],
                  ["Total", fig("test:NumberRow", "17")]),
            NOTE,
            # 9: column headings, from the rows above the first tagged figure. The first heading
            # spans columns 1 and 2, the second columns 7 and 8; columns 3 to 6 are padding.
            table(["Segment", ("Depreciation and Amortization*", 2), ("", 4), ("Capital Expenditures", 2)],
                  ["Total", "$", fig("test:ColumnA", "90"), "", "", "", "", "$", fig("test:ColumnB", "160")],
                  ["Next to", "", "", fig("test:ColumnRight", "92"), "", "", fig("test:ColumnLeft", "93"), "", ""],
                  ["Far from", "", "", "", fig("test:ColumnFarFromSecond", "94"),
                   fig("test:ColumnFarFromFirst", "95"), "", "", ""],
                  ["", ("Later heading", 2), "", "", "", "", "", ""],
                  ["Total", "$", fig("test:ColumnC", "91"), "", "", "", "", "$", "1"]),
            NOTE,
            # two cells of words before the figure: the first is the row label
            table(["Line", "Detail", "Amount"],
                  ["Total segment revenue", "Net sales", fig("test:TwoLabels", "19")]),
            NOTE,
            # a note of dates is not a heading either
            table(["Net revenues", ""],
                  ["Years ended December", ""],
                  ["Total", fig("test:DateNote", "20")]),
            NOTE,
            # two facts of one tag: this year's on a refused row, last year's on a passing one
            table(["Line", "2025", "2024"],
                  ["Total segment revenue", fig("test:TwoYears", "21"), ""],
                  ["Total revenues", "", fig("test:TwoYears", "22", context="py")]),
            NOTE,
            # 10: a figure in the first row has no column heading
            table(["Total", fig("test:FirstRow", "18")]),
            NOTE,
            # 11 and 12: one fact printed in two tables and tagged in a sentence between them
            table(["Line", "Amount"], ["First place", fig("test:Twice", "500")]),
            f"The same figure, {fig('test:Twice', '500')} million, is discussed in this sentence.",
            table(["Line", "Amount"], ["", ""], ["Second place", "$", fig("test:Twice", "500")]),
            f"A figure tagged only in a sentence: {fig('test:Sentence', '77')} million.",
            f'<span style="display:none">{fig("test:Hidden", "78")}</span>',
        ])]

    KEYS = {"ordinal", "block", "row", "position", "row_label", "heading", "column_headings"}

    def places(self, tag):
        result = self.meaning.printed_places(self.db, self.fact(tag))
        self.assertIsInstance(result, list)
        return result

    def one(self, tag):
        result = self.places(tag)
        self.assertEqual(len(result), 1, result)
        return result[0]

    def test_an_entry_carries_the_seven_names_and_the_figures_own_cell(self):
        place = self.one("test:RowLabel")
        self.assertLessEqual(self.KEYS, set(place))
        fact_id = self.fact("test:RowLabel")
        ordinal = self.ordinals(fact_id)[0]
        self.assertEqual(
            (place["ordinal"], place["block"], place["row"], place["position"]),
            (ordinal, *self.db.execute(
                "SELECT block, row, position FROM figure WHERE accession = ? AND ordinal = ?",
                (ACC_ONE, ordinal)).fetchone()))
        self.assertEqual((place["row"], place["position"]), (1, 4))

    def test_the_row_label_is_the_first_cell_of_the_row_that_holds_a_letter_as_printed(self):
        """Not the blank cell, the year or the currency sign before it, and not a later cell."""
        self.assertEqual(self.one("test:RowLabel")["row_label"], "Net sales")
        self.assertEqual(self.one("test:Heading")["row_label"], "Total")
        self.assertEqual(self.one("test:ColumnA")["row_label"], "Total")

    def test_of_two_cells_of_words_before_the_figure_the_first_is_the_row_label(self):
        self.assertEqual(self.one("test:TwoLabels")["row_label"], "Total segment revenue")
        result = self.meaning.check(self.db, REVENUE, self.fact("test:TwoLabels"))
        self.assertEqual(status_of(result), 'label mismatch: "Total segment revenue"')

    def test_a_fact_has_only_its_own_figures_as_places_not_those_of_another_period(self):
        """Two facts of one company and tag. Last year's sits on a row that passes; this
        year's keeps its own place and its own refusal."""
        current = self.fact("test:TwoYears")
        prior = self.fact("test:TwoYears", period_end="2024-12-31")
        self.assertNotEqual(current, prior)
        places = self.meaning.printed_places(self.db, current)
        self.assertEqual([(place["ordinal"], place["row_label"]) for place in places],
                         [(self.ordinals(current)[0], "Total segment revenue")])
        self.assertEqual([place["row_label"] for place in self.meaning.printed_places(self.db, prior)],
                         ["Total revenues"])
        self.assertEqual(status_of(self.meaning.check(self.db, REVENUE, current)),
                         'label mismatch: "Total segment revenue"')
        self.assertIs(self.meaning.check(self.db, REVENUE, prior)["ok"], True)

    def test_a_row_with_no_letter_has_no_row_label(self):
        place = self.one("test:NoRowLabel")
        self.assertFalse(place["row_label"])
        self.assertEqual(self.meaning.normalise(place["row_label"] or ""), "")

    def test_the_heading_is_the_nearest_row_of_words_above_past_rows_of_figures(self):
        self.assertEqual(self.one("test:Heading")["heading"], "Net revenues:")

    def test_a_heading_fifteen_rows_above_is_found_and_sixteen_is_not(self):
        fifteen = self.one("test:Fifteen")
        self.assertEqual(fifteen["row"], 15)
        self.assertEqual(fifteen["heading"], "Fifteen above")
        sixteen = self.one("test:Sixteen")
        self.assertEqual(sixteen["row"], 16)
        self.assertFalse(sixteen["heading"])

    def test_a_heading_has_at_most_two_cells_of_words(self):
        self.assertEqual(self.one("test:TwoCells")["heading"], "Net revenues")
        self.assertFalse(self.one("test:ThreeCells")["heading"])

    def test_a_note_of_units_or_of_dates_is_not_a_heading(self):
        self.assertEqual(self.one("test:UnitNote")["heading"], "Net revenues")
        self.assertEqual(self.one("test:DateNote")["heading"], "Net revenues")

    def test_a_row_that_holds_a_number_is_not_a_heading(self):
        self.assertFalse(self.one("test:NumberRow")["heading"])

    def test_a_column_heading_one_column_beside_the_figure_covers_it_too(self):
        """Ruling G8 (a): a heading covers a figure when their column spans overlap or are one
        column apart, because filings pad tables with `$` and empty cells. Here the figure
        stands in the column next to the heading's span, on either side."""
        right = self.one("test:ColumnRight")
        self.assertEqual(right["position"], 3)
        self.assertIn("Depreciation and Amortization*", right["column_headings"])
        self.assertNotIn("Capital Expenditures", right["column_headings"])
        left = self.one("test:ColumnLeft")
        self.assertEqual(left["position"], 6)
        self.assertIn("Capital Expenditures", left["column_headings"])
        self.assertNotIn("Depreciation and Amortization*", left["column_headings"])

    def test_a_column_heading_with_two_columns_between_does_not_cover_the_figure(self):
        """Columns 4 and 5 lie between the two headings. Column 5 has two columns between it
        and the first heading; column 4 has two between it and the second."""
        self.assertNotIn("Depreciation and Amortization*",
                         self.one("test:ColumnFarFromFirst")["column_headings"])
        self.assertNotIn("Capital Expenditures",
                         self.one("test:ColumnFarFromSecond")["column_headings"])

    def test_a_column_heading_with_one_column_between_does_not_cover_the_figure(self):
        """Ruling G9 (a): "one column apart" means directly beside. Column 4 has column 3
        between it and the first heading; column 5 has column 6 between it and the second."""
        self.assertEqual(self.one("test:ColumnFarFromSecond")["position"], 4)
        self.assertNotIn("Depreciation and Amortization*",
                         self.one("test:ColumnFarFromSecond")["column_headings"])
        self.assertEqual(self.one("test:ColumnFarFromFirst")["position"], 5)
        self.assertNotIn("Capital Expenditures",
                         self.one("test:ColumnFarFromFirst")["column_headings"])

    def test_the_column_headings_are_those_whose_span_covers_the_figures_cell(self):
        first = self.one("test:ColumnA")
        self.assertIsInstance(first["column_headings"], list)
        self.assertIn("Depreciation and Amortization*", first["column_headings"])
        self.assertNotIn("Capital Expenditures", first["column_headings"])
        second = self.one("test:ColumnB")
        self.assertIn("Capital Expenditures", second["column_headings"])
        self.assertNotIn("Depreciation and Amortization*", second["column_headings"])

    def test_column_headings_come_only_from_rows_above_the_tables_first_tagged_figure(self):
        third = self.one("test:ColumnC")
        self.assertIn("Depreciation and Amortization*", third["column_headings"])
        self.assertNotIn("Later heading", third["column_headings"])
        self.assertNotIn("Total", third["column_headings"])
        self.assertEqual(third["heading"], "Later heading")
        self.assertEqual(self.one("test:FirstRow")["column_headings"], [])

    def test_one_entry_per_table_cell_in_figure_order_and_none_for_a_sentence(self):
        """The fact has three figures; the one in the sentence is not a printed place."""
        fact_id = self.fact("test:Twice")
        ordinals = self.ordinals(fact_id)
        self.assertEqual(len(ordinals), 3)
        places = self.places("test:Twice")
        self.assertEqual([place["ordinal"] for place in places], [ordinals[0], ordinals[2]])
        self.assertEqual([place["row_label"] for place in places], ["First place", "Second place"])
        self.assertLess(places[0]["block"], places[1]["block"])
        self.assertEqual((places[1]["row"], places[1]["position"]), (2, 2))

    def test_a_fact_with_no_table_cell_has_no_printed_place(self):
        self.assertEqual(self.places("test:Sentence"), [])
        self.assertEqual(self.places("test:Hidden"), [])

    def test_reading_the_places_changes_nothing_in_the_store(self):
        before = self.db.total_changes
        self.places("test:Twice")
        self.assertEqual(self.db.total_changes, before)


class SparseCellPositionTests(StoreCase):
    @classmethod
    def specs(cls):
        return [filing(ACC_ONE, "AAA", [NOTE, table(
            ["", "Prior year", ("", 2), "Current year"],
            ["Widgets", "", "", "", fig("test:Single", "10")],
            ["Widgets", "", "", "", fig("test:Missing", "20")],
            ["Widgets", "", "", "", (fig("test:Prior", "30"), 2),
             "", "", (fig("test:Current", "40"), 2)],
        )])]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with sqlite3.connect(cls.path) as writable:
            # Keep the loader's stored positions while removing the padding cells.
            writable.execute("DELETE FROM cell WHERE row > 0 AND text = ''")
            writable.execute("DELETE FROM cell WHERE row = 2 AND position = 4")
        writable.close()

    def test_printed_place_uses_the_stored_position(self):
        places = self.meaning.printed_places(self.db, self.fact("test:Single"))
        self.assertEqual([(p["row_label"], p["row"], p["position"]) for p in places],
                         [("Widgets", 1, 4)])

    def test_check_accepts_the_sparse_rows_label(self):
        self.assert_passes(self.check({"label": WIDGETS}, "test:Single"), "Widgets")

    def test_figure_without_its_cell_has_no_printed_label(self):
        fact_id = self.fact("test:Missing")
        with self.subTest("printed_places"):
            self.assertEqual(self.meaning.printed_places(self.db, fact_id), [])
        with self.subTest("check"):
            self.assert_refused(self.meaning.check(self.db, {"label": WIDGETS}, fact_id),
                                "no printed label")

    def test_two_figures_each_use_their_own_cell(self):
        for tag, position, heading in (("test:Prior", 4, "Prior year"),
                                       ("test:Current", 7, "Current year")):
            with self.subTest(position=position):
                places = self.meaning.printed_places(self.db, self.fact(tag))
                self.assertEqual([(p["row"], p["position"], p["column_headings"]) for p in places],
                                 [(3, position, [heading])])


# --------------------------------------------------------------------------------------------
# ME3: the statement a table belongs to
# --------------------------------------------------------------------------------------------

EPS_FIG = fig(EPS, "1.10", unit="USD_per_share", scale=0)
UNIT_NOTE = "(in millions, except per share amounts)"
NOTE_60 = "(In millions of dollars, except share and per share amounts)"
NOTE_61 = "(In millions of dollars, except shares and per share amounts)"
NEUTRAL = "The following table is presented for the information of the reader only."


class StatementTests(StoreCase):
    """Each table is found by a marker figure that only it holds."""

    TABLES = {
        # marker: (prose before the table, rows after the marker row)
        "IncomeRevenue": (NEUTRAL, [["Net sales", fig(REVENUES, "900")], ["Net income", fig(NI, "90")],
                                    ["Basic", EPS_FIG]]),
        "IncomeTax": (NEUTRAL, [["Income taxes", fig(TAX, "30")], ["Net earnings", fig(PL, "91")],
                                ["Diluted", fig(EPS_DILUTED, "1.05", unit="USD_per_share", scale=0)]]),
        "NoEps": (NEUTRAL, [["Net sales", fig(REVENUES, "900")], ["Income taxes", fig(TAX, "30")],
                            ["Net income", fig(NI, "90")]]),
        "NoSecond": (NEUTRAL, [["Net income", fig(NI, "90")], ["Basic", EPS_FIG]]),
        "NoNetIncome": (NEUTRAL, [["Net sales", fig(REVENUES, "900")], ["Income taxes", fig(TAX, "30")],
                                  ["Basic", EPS_FIG]]),
        "MembersOnly": (NEUTRAL, [["Net sales", member(REVENUES, "400")], ["Income taxes", member(TAX, "13")],
                                  ["Net income", member(NI, "40")], ["Basic", EPS_FIG]]),
        "NetIncomeMember": (NEUTRAL, [["Net sales", fig(REVENUES, "900")], ["Net income", member(NI, "40")],
                                      ["Basic", EPS_FIG]]),
        "Quarterly": ("Selected quarterly financial data (unaudited) follow.",
                      [["Net sales", fig(REVENUES, "900")], ["Gross profit", fig(G + "GrossProfit", "300")],
                       ["Net income", fig(NI, "90")]]),
        "BalanceBoth": (NEUTRAL, [["Total assets", fig(ASSETS, "700", "end")],
                                  ["Total liabilities and equity", fig(LIABILITIES_AND_EQUITY, "700", "end")]]),
        "BalanceLiabilities": (NEUTRAL, [["Total assets", fig(ASSETS, "700", "end")],
                                         ["Total liabilities", fig(LIABILITIES, "400", "end")]]),
        "AssetsOnly": (NEUTRAL, [["Total assets", fig(ASSETS, "700", "end")],
                                 ["Total equity", fig(G + "StockholdersEquity", "300", "end")]]),
        "LiabilitiesOnly": (NEUTRAL, [["Total liabilities", fig(LIABILITIES, "400", "end")],
                                      ["Total liabilities and equity", fig(LIABILITIES_AND_EQUITY, "700", "end")]]),
        "IncomeOtherRevenueTag": (NEUTRAL, [["Net sales", fig(REV_TAG, "900")], ["Net income", fig(NI, "90")],
                                            ["Basic", EPS_FIG]]),
        "SecondWithMemberOnly": (NEUTRAL, [["Segment sales", member(REVENUES, "400")],
                                           ["Segment taxes", member(TAX, "13")],
                                           ["Net income", fig(NI, "90")], ["Basic", EPS_FIG]]),
        "AssetsMember": (NEUTRAL, [["Segment assets", fig(ASSETS, "300", "end_member")],
                                   ["Total liabilities", fig(LIABILITIES, "400", "end")]]),
        "CashOpInv": (NEUTRAL, [["Operating", fig(CF_OPERATING, "50")], ["Investing", fig(CF_INVESTING, "20")]]),
        "CashOpFin": (NEUTRAL, [["Operating", fig(CF_OPERATING, "50")], ["Financing", fig(CF_FINANCING, "10")]]),
        "CashInvFin": (NEUTRAL, [["Investing", fig(CF_INVESTING, "20")], ["Financing", fig(CF_FINANCING, "10")]]),
        "CashAll": (NEUTRAL, [["Operating", fig(CF_OPERATING, "50")], ["Investing", fig(CF_INVESTING, "20")],
                              ["Financing", fig(CF_FINANCING, "10")]]),
        "CashOne": (NEUTRAL, [["Operating", fig(CF_OPERATING, "50")],
                              ["Capital expenditures", fig("test:Capex", "5")]]),
        "CashMember": (NEUTRAL, [["Operating", fig(CF_OPERATING, "50")],
                                 ["Investing", member(CF_INVESTING, "20")]]),
        "TitleIncome": ("The statements follow. Consolidated Statements of Income", []),
        "TitleOperations": ("EXAMPLE CORPORATION CONSOLIDATED STATEMENT OF OPERATIONS", []),
        "TitleBalance": ("Example Corporation Consolidated Balance Sheets", []),
        "TitleCash": ("Example Corporation Consolidated Statements of Cash Flows", []),
        "TitleMidProse": (
            "The Consolidated Statements of Income, the Consolidated Balance Sheets and the "
            "Consolidated Statements of Cash Flows should be read with the notes that accompany "
            "them, which describe the significant accounting policies that the company applied "
            "in each of the periods presented and the estimates on which those policies rest, "
            "together with the supplementary schedules that are set out in the pages below.", []),
        "TitleNone": (NOTE, []),
    }

    @classmethod
    def specs(cls):
        parts = []
        for marker, (prose, rows) in cls.TABLES.items():
            parts += [prose, table(["", "2025"], ["Marker", fig("test:" + marker, "1")], *rows)]
        # The title in the table's own first rows, and in its fourth row.
        parts += [NEUTRAL, table(["", ""], ["", ""], ["CONSOLIDATED BALANCE SHEETS", ""],
                                 ["Marker", fig("test:TitleRowTwo", "1")])]
        parts += [NEUTRAL, table(["", ""], ["", ""], ["", ""], ["CONSOLIDATED BALANCE SHEETS", ""],
                                 ["Marker", fig("test:TitleRowThree", "1")])]
        # A title, then four tables with no prose between them: the title's prose is one, two,
        # three and four blocks before them.
        parts += ["Example Corporation Consolidated Statements of Cash Flows"]
        parts += [table(["", "2025"], ["Marker", fig("test:Back" + name, "1")])
                  for name in ("One", "Two", "Three", "Four")]
        # A title followed by a note of units, of 60 and of 61 characters.
        for name, note in (("NoteReal", UNIT_NOTE), ("Note60", NOTE_60), ("Note61", NOTE_61)):
            parts += [f"Example Corporation Consolidated Balance Sheets {note}",
                      table(["", "2025"], ["Marker", fig("test:" + name, "1")])]
        # A title, then another table, then other prose, then the table asked about.
        parts += ["Example Corporation Consolidated Statements of Cash Flows",
                  table(["", "2025"], ["Marker", fig("test:TitleDirectlyBefore", "1")]),
                  NEUTRAL,
                  table(["", "2025"], ["Marker", fig("test:TitleOneTableBack", "1")])]
        return [filing(ACC_ONE, "AAA", parts)]

    def statements(self, marker):
        accession, block = self.block_of("test:" + marker)
        result = self.meaning.statements_of(self.db, accession, block)
        self.assertIsInstance(result, set)
        self.assertLessEqual(result, {"income", "balance_sheet", "cash_flow"})
        return result

    def test_an_income_statement_by_its_tags(self):
        """Net income, and one of income tax or a revenue candidate, each with no members, and
        an earnings-per-share figure."""
        self.assertEqual(self.statements("IncomeRevenue"), {"income"})
        self.assertEqual(self.statements("IncomeTax"), {"income"})
        self.assertEqual(self.statements("IncomeOtherRevenueTag"), {"income"})

    def test_each_of_the_three_conditions_is_needed(self):
        self.assertEqual(self.statements("NoEps"), set())
        self.assertEqual(self.statements("NoSecond"), set())
        self.assertEqual(self.statements("NoNetIncome"), set())

    def test_tags_with_members_do_not_make_an_income_statement(self):
        self.assertEqual(self.statements("MembersOnly"), set())
        self.assertEqual(self.statements("NetIncomeMember"), set())
        # Net income and earnings per share with no members; revenue and tax for a segment only.
        self.assertEqual(self.statements("SecondWithMemberOnly"), set())

    def test_a_quarterly_data_table_without_earnings_per_share_is_not_an_income_statement(self):
        self.assertEqual(self.statements("Quarterly"), set())

    def test_a_balance_sheet_by_its_tags(self):
        """`Assets` and total liabilities and equity, or total liabilities."""
        self.assertEqual(self.statements("BalanceBoth"), {"balance_sheet"})
        self.assertEqual(self.statements("BalanceLiabilities"), {"balance_sheet"})

    def test_assets_alone_or_liabilities_alone_is_not_a_balance_sheet(self):
        self.assertEqual(self.statements("AssetsOnly"), set())
        self.assertEqual(self.statements("LiabilitiesOnly"), set())
        self.assertEqual(self.statements("AssetsMember"), set())

    def test_a_cash_flow_statement_holds_at_least_two_of_the_three_totals(self):
        for marker in ("CashOpInv", "CashOpFin", "CashInvFin", "CashAll"):
            with self.subTest(marker=marker):
                self.assertEqual(self.statements(marker), {"cash_flow"})
        self.assertEqual(self.statements("CashOne"), set())
        self.assertEqual(self.statements("CashMember"), set())

    def test_the_prose_just_before_the_table_ends_with_the_statements_title(self):
        """A table with no telling tag is a statement when the prose before it ends with the
        title, in any case."""
        self.assertEqual(self.statements("TitleIncome"), {"income"})
        self.assertEqual(self.statements("TitleOperations"), {"income"})
        self.assertEqual(self.statements("TitleBalance"), {"balance_sheet"})
        self.assertEqual(self.statements("TitleCash"), {"cash_flow"})

    def test_a_title_inside_the_prose_and_not_at_its_end_does_not_count(self):
        self.assertEqual(self.statements("TitleMidProse"), set())
        self.assertEqual(self.statements("TitleNone"), set())

    def test_the_title_in_the_tables_first_three_rows_counts_and_in_its_fourth_does_not(self):
        self.assertEqual(self.statements("TitleRowTwo"), {"balance_sheet"})
        self.assertEqual(self.statements("TitleRowThree"), set())

    def test_the_title_is_looked_for_in_the_nearest_prose_within_three_blocks_before_the_table(self):
        """Ruling G8 (b). Four tables follow the title with no prose between them: its prose is
        one, two and three blocks before the first three, and four before the last."""
        blocks = [self.block_of("test:Back" + name)[1] for name in ("One", "Two", "Three", "Four")]
        self.assertEqual([block - blocks[0] for block in blocks], [0, 1, 2, 3])
        self.assertEqual(self.db.execute(
            "SELECT kind FROM block WHERE accession = ? AND ordinal = ?", (ACC_ONE, blocks[0] - 1)
        ).fetchone(), ("prose",))
        self.assertEqual(self.statements("BackOne"), {"cash_flow"})
        self.assertEqual(self.statements("BackTwo"), {"cash_flow"})
        self.assertEqual(self.statements("BackThree"), {"cash_flow"})
        self.assertEqual(self.statements("BackFour"), set())

    def test_the_title_belongs_to_the_nearest_following_table_only_when_other_prose_follows_it(self):
        """The nearest prose before the second table is not the title's."""
        self.assertEqual(self.statements("TitleDirectlyBefore"), {"cash_flow"})
        self.assertEqual(self.statements("TitleOneTableBack"), set())

    def test_a_trailing_unit_note_of_at_most_sixty_characters_may_follow_the_title(self):
        """Ruling G8 (b). The note is counted without the space that parts it from the title."""
        self.assertEqual((len(NOTE_60), len(NOTE_61)), (60, 61))
        for name, note in (("NoteReal", UNIT_NOTE), ("Note60", NOTE_60), ("Note61", NOTE_61)):
            accession, block = self.block_of("test:" + name)
            prose, = self.db.execute("SELECT text FROM block WHERE accession = ? AND ordinal = ?",
                                     (accession, block - 1)).fetchone()
            self.assertTrue(prose.endswith("Consolidated Balance Sheets " + note), prose)
        self.assertEqual(self.statements("NoteReal"), {"balance_sheet"})
        self.assertEqual(self.statements("Note60"), {"balance_sheet"})
        self.assertEqual(self.statements("Note61"), set())


# --------------------------------------------------------------------------------------------
# ME4: check
# --------------------------------------------------------------------------------------------

LONG_80 = "Revenues " + "x" * 71          # exactly 80 characters
LONG_81 = "Revenues " + "x" * 72          # 81 characters
LONG_REJECTED = "Revenues " + "x" * 80 + " from related parties"   # the refusing words lie past 80
INCOME_TITLE = "Example Corporation Consolidated Statements of Income"
BALANCE_TITLE = "Example Corporation Consolidated Balance Sheets"
CASH_TITLE = "Example Corporation Consolidated Statements of Cash Flows"


class CheckTests(StoreCase):
    @classmethod
    def specs(cls):
        one = filing(ACC_ONE, "AAA", [
            NOTE,
            table(["Line", "Amount"],
                  ["Total revenues", fig("test:Plain", "100")],
                  ["Total segment revenue", fig("test:Both", "101")],
                  ["Cost of revenues", fig("test:Cost", "102")],
                  ["Gross margin", fig("test:Neither", "103")],
                  ["Total revenue—related (a)", fig("test:Marks", "104")],
                  ["Total segment operating income(1)", fig("test:Disney", "105")],
                  ["Revenue from \"related\" parties", fig("test:Quote", "106")],
                  [LONG_80, fig("test:Long80", "107")],
                  [LONG_81, fig("test:Long81", "108")],
                  [LONG_REJECTED, fig("test:LongRejected", "111")],
                  ["Line of breaks", fig("test:Breaks", "109")],
                  ["Europe", fig("test:Europe", "110")]),
            NOTE,
            # "Total" under the heading "Net revenues"
            table(["Net revenues", "", ""],
                  ["Products", "$", "100"],
                  ["Services", "", "200"],
                  ["Total", "$", fig("test:TotalUnderHeading", "300")]),
            NOTE,
            table(["Net revenues:", "", ""],
                  ["Total", "$", fig("test:HeadingColon", "301")],
                  ["", "$", fig("test:BlankUnderHeading", "302")]),
            NOTE,
            # a non-generic row label is never rescued by a heading or a column heading
            table(["Item", "Operating income", "Other"],
                  ["Operating income", "", ""],
                  ["Total Segment profit", fig("test:NotRescued", "303"), "1"],
                  ["Europe", fig("test:EuropeUnderHeading", "304"), "1"]),
            NOTE,
            # a column headed "Depreciation and Amortization" with a "Total" row
            table(["Segment", "Depreciation and Amortization*", "", "", "Capital Expenditures"],
                  ["Aerospace", "40", "", "", "70"],
                  ["Total", fig("test:ColumnTotal", "90"), "", "", fig("test:WrongColumn", "160")],
                  ["Consolidated", fig("test:ColumnConsolidated", "91"), "", "", "1"]),
            NOTE,
            # the heading is tried before the column heading
            table(["Item", "Revenues", "", "", "Costs"],
                  ["Net sales", "", "", "", ""],
                  ["Total", fig("test:HeadingFirst", "305"), "", "", "1"],
                  ["Other information", "", "", "", ""],
                  ["Total", fig("test:HeadingFailsColumnPasses", "306"), "", "", fig("test:BothFail", "307")],
                  ["Segment revenue", "", "", "", ""],
                  ["Total", "1", "", "", fig("test:RejectedHeading", "308")]),
            NOTE,
            # an unlabelled row outside a statement
            table(["Item", "Amount"],
                  ["Other noncurrent items", ""],
                  ["Deferred items", "5"],
                  ["", fig("test:BlankInNote", "400", "end")],
                  ["Total", fig("test:TotalInNote", "401", "end")]),
            BALANCE_TITLE,
            # an unlabelled total-assets row in a balance sheet
            table(["", "2025"],
                  ["Other noncurrent items", ""],
                  ["Deferred items", "5"],
                  ["", fig("test:BlankInBalanceSheet", "402", "end")],
                  ["Total", fig("test:TotalInBalanceSheet", "403", "end")],
                  ["Total liabilities and equity", fig("test:Liabilities", "404", "end")]),
            f"A figure tagged only in a sentence: {fig('test:Sentence', '77')} million.",
            f'<span style="display:none">{fig("test:Hidden", "78")}</span>',
            # several places
            f"Discussed first in a sentence, {fig('test:SentenceThenCell', '500')} million.",
            table(["Line", "Amount"],
                  ["Total segment revenue", fig("test:FailThenPass", "501")],
                  ["Total revenues", fig("test:PassThenPass", "502")],
                  ["Gross margin", fig("test:FailFail", "503")],
                  ["Total revenues", fig("test:SentenceThenCell", "500")]),
            NOTE,
            table(["Line", "Amount"],
                  ["Net sales", fig("test:FailThenPass", "501")],
                  ["Net sales", fig("test:PassThenPass", "502")],
                  ["Operating expenses", fig("test:FailFail", "503")]),
        ])
        two = filing(ACC_TWO, "BBB", [
            CASH_TITLE,
            # General Electric's two places for one fact
            table(["", "2025"],
                  ["Depreciation and amortization of property, plant and equipment",
                   fig("test:GeneralElectric", "834")],
                  ["Depreciation and amortization", fig("test:CleanThenPart", "835")],
                  ["Depreciation and amortization", fig("test:CleanThenUnrelated", "836")],
                  ["Depreciation and amortization", fig("test:CleanThenGeneric", "837")],
                  ["Depreciation and amortization", fig("test:CleanThenRejectOnly", "838")],
                  ["Operating income", fig("test:InCashFlowStatement", "608")]),
            NOTE,
            table(["Segment", "Depreciation and amortization", "", "", "Capital expenditures"],
                  ["Aerospace", "400", "", "", "70"],
                  ["Total", fig("test:GeneralElectric", "834"), "", "", "1"]),
            NOTE,
            table(["Line", "Amount"],
                  ["Depreciation and amortization, excluding amortization of intangible assets",
                   fig("test:CleanThenPart", "835")],
                  ["Europe", fig("test:CleanThenUnrelated", "836")],
                  ["Accumulated depreciation", fig("test:CleanThenRejectOnly", "838")]),
            NOTE,
            table(["Line", "Amount"],
                  ["Accumulated depreciation and amortization", ""],
                  ["Total", fig("test:CleanThenGeneric", "837")]),
            NOTE,
            # the statement rule
            table(["Line", "Amount"],
                  ["Total operating income", fig("test:NoteThenStatement", "600")],
                  ["Operating income", fig("test:NoteOnly", "601")],
                  ["Operating income", fig("test:StatementFailsNotePasses", "602")],
                  ["Operating income", ""],
                  ["Total", fig("test:GenericInNote", "603")]),
            INCOME_TITLE,
            table(["", "2025"],
                  ["Operating income", fig("test:NoteThenStatement", "600")],
                  ["Operating income before special items", fig("test:StatementFailsNotePasses", "602")],
                  ["Income from operations", fig("test:StatementOnly", "604")],
                  ["Total Segment profit", fig("test:WrongLabelInStatement", "605")],
                  ["Operating income", ""],
                  ["Total", fig("test:GenericInStatement", "606")],
                  ["", fig("test:BlankInIncomeStatement", "607")]),
        ])
        return [one, two]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A filing page never reaches the store with a line break inside a cell: the extractor
        # joins white space. The store's own column can hold one, so it is written here.
        cls.db.close()
        with sqlite3.connect(cls.path) as writable:
            changed = writable.execute(
                "UPDATE cell SET text = 'Total\n  Segment\tprofit ' WHERE text = 'Line of breaks'").rowcount
        writable.close()
        assert changed == 1, changed
        cls.db = store.open_store(cls.path)

    # ---- one place: accept, reject, both --------------------------------------------------

    def test_a_label_that_means_the_metric_passes_with_the_label_as_printed(self):
        fact_id = self.fact("test:Plain")
        self.assert_passes(self.meaning.check(self.db, REVENUE, fact_id), "Total revenues",
                           self.ordinals(fact_id)[0])

    def test_a_label_with_the_metrics_words_and_a_rejected_word_is_refused(self):
        self.assert_refused(self.check(REVENUE, "test:Both"), 'label mismatch: "Total segment revenue"')
        self.assert_refused(self.check(REVENUE, "test:Cost"), 'label mismatch: "Cost of revenues"')

    def test_a_label_with_none_of_the_metrics_words_is_refused(self):
        self.assert_refused(self.check(REVENUE, "test:Neither"), 'label mismatch: "Gross margin"')

    def test_a_refused_figure_serves_no_ordinal(self):
        """A refused figure must not be citable (C5): no accepted place is named."""
        self.assertIsNone(self.check(REVENUE, "test:Both")["ordinal"])
        self.assertIsNone(self.check(REVENUE, "test:Sentence")["ordinal"])

    def test_the_label_is_written_as_printed_with_its_marks(self):
        """The check reads the normalised label; the status quotes the printed one (D3)."""
        self.assert_passes(self.check(REVENUE, "test:Marks"), "Total revenue—related (a)")
        self.assert_refused(self.check(OPERATING_INCOME, "test:Disney"),
                            'label mismatch: "Total segment operating income(1)"')

    def test_a_double_quote_in_a_label_is_written_as_a_single_quote(self):
        """C5, so that the status string keeps one pair of double quotes."""
        result = self.check(REVENUE, "test:Quote")
        self.assert_refused(result, "label mismatch: \"Revenue from 'related' parties\"")
        self.assertNotIn('"', result["label"])

    def test_runs_of_white_space_and_line_breaks_inside_a_cell_become_one_space(self):
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM cell WHERE text LIKE 'Total%Segment%profit%' AND text LIKE '%\n%'"
        ).fetchone()[0], 1)
        self.assert_refused(self.check(OPERATING_INCOME, "test:Breaks"),
                            'label mismatch: "Total Segment profit"')

    def test_a_label_of_eighty_characters_is_whole_and_a_longer_one_is_cut_with_an_ellipsis(self):
        self.assertEqual((len(LONG_80), len(LONG_81)), (80, 81))
        self.assert_passes(self.check(REVENUE, "test:Long80"), LONG_80)
        cut = self.check(REVENUE, "test:Long81")["label"]
        self.assertTrue(cut.endswith("…"), cut)
        self.assertTrue(cut.startswith(LONG_81[:79]), cut)
        self.assertLessEqual(len(cut), 81)
        self.assertNotEqual(cut, LONG_81)

    def test_the_whole_label_is_judged_not_the_part_that_is_shown(self):
        """The words that refuse it lie beyond the eightieth character."""
        result = self.check(REVENUE, "test:LongRejected")
        self.assertIs(result["ok"], False)
        self.assertEqual(result["cause"], "label mismatch")
        self.assertTrue(result["label"].startswith(LONG_REJECTED[:79]), result["label"])
        self.assertIsNone(result["ordinal"])

    # ---- generic row labels ---------------------------------------------------------------

    def test_total_under_the_heading_net_revenues_passes_as_heading_and_row_label(self):
        self.assert_passes(self.check(REVENUE, "test:TotalUnderHeading"), "Net revenues: Total")

    def test_a_heading_with_a_trailing_colon_rescues_a_generic_and_a_blank_row_label(self):
        """The exact text for a heading that already ends in a colon, and for a blank row
        label, is the builder's; the words are pinned."""
        total = self.check(REVENUE, "test:HeadingColon")
        self.assertIs(total["ok"], True, total)
        self.assertEqual(self.meaning.normalise(total["label"]), "net revenues total")
        blank = self.check(REVENUE, "test:BlankUnderHeading")
        self.assertIs(blank["ok"], True, blank)
        self.assertEqual(self.meaning.normalise(blank["label"]), "net revenues")

    def test_a_row_label_that_is_not_generic_is_never_rescued(self):
        """C3 step 3: "Total Segment profit" under the heading "Operating income", in a column
        headed "Operating income", stays refused. So does a plain name such as "Europe"."""
        definition = dict(OPERATING_INCOME, statement_required=False)
        self.assert_refused(self.check(definition, "test:NotRescued"),
                            'label mismatch: "Total Segment profit"')
        self.assert_refused(self.check(definition, "test:EuropeUnderHeading"), 'label mismatch: "Europe"')
        self.assert_refused(self.check(REVENUE, "test:Europe"), 'label mismatch: "Europe"')

    def test_a_total_row_in_a_column_headed_depreciation_and_amortization(self):
        """E2's case, General Dynamics' shape: no heading above, so the column heading is
        read, and the label is "<column heading>: <row label>" as printed (D2)."""
        self.assert_passes(self.check(DEPRECIATION, "test:ColumnTotal"),
                           "Depreciation and Amortization*: Total")
        self.assert_passes(self.check(DEPRECIATION, "test:ColumnConsolidated"),
                           "Depreciation and Amortization*: Consolidated")

    def test_a_generic_row_in_another_column_is_refused_and_names_the_row_label(self):
        """D3 writes these `label mismatch: "Total"`."""
        self.assert_refused(self.check(DEPRECIATION, "test:WrongColumn"), 'label mismatch: "Total"')

    def test_the_heading_is_tried_before_the_column_heading(self):
        self.assert_passes(self.check(REVENUE, "test:HeadingFirst"), "Net sales: Total")

    def test_when_the_heading_fails_the_column_heading_is_tried(self):
        self.assert_passes(self.check(REVENUE, "test:HeadingFailsColumnPasses"), "Revenues: Total")

    def test_when_heading_and_column_heading_both_fail_the_figure_is_refused(self):
        self.assert_refused(self.check(REVENUE, "test:BothFail"), 'label mismatch: "Total"')
        self.assert_refused(self.check(REVENUE, "test:RejectedHeading"), 'label mismatch: "Total"')

    # ---- unlabelled rows and facts with no printed place ----------------------------------

    def test_an_unlabelled_total_assets_row_in_the_balance_sheet_passes(self):
        """C3 step 4: no label, no heading that passes, and the table is the metric's primary
        statement. The label reported is `(no row label)`."""
        accession, block = self.block_of("test:BlankInBalanceSheet")
        self.assertEqual(self.meaning.statements_of(self.db, accession, block), {"balance_sheet"})
        fact_id = self.fact("test:BlankInBalanceSheet")
        self.assert_passes(self.meaning.check(self.db, TOTAL_ASSETS, fact_id), "(no row label)",
                           self.ordinals(fact_id)[0])

    def test_an_unlabelled_row_outside_the_primary_statement_has_no_printed_label(self):
        result = self.check(TOTAL_ASSETS, "test:BlankInNote")
        self.assert_refused(result, "no printed label")
        self.assertIsNone(result["label"])

    def test_an_unlabelled_row_in_a_statement_that_is_not_the_metrics_own_has_no_printed_label(self):
        """The balance sheet is not revenue's statement, nor the income statement total assets'."""
        self.assert_refused(self.check(REVENUE, "test:BlankInBalanceSheet"), "no printed label")
        self.assert_refused(self.check(TOTAL_ASSETS, "test:BlankInIncomeStatement"), "no printed label")
        self.assert_passes(self.check(REVENUE, "test:BlankInIncomeStatement"), "(no row label)")

    def test_a_row_labelled_total_is_not_an_unlabelled_row_even_in_the_statement(self):
        """Step 4 is for a row with no label. "Total" with no heading that passes is refused
        in the balance sheet as it is in a note."""
        self.assert_refused(self.check(TOTAL_ASSETS, "test:TotalInBalanceSheet"), 'label mismatch: "Total"')
        self.assert_refused(self.check(TOTAL_ASSETS, "test:TotalInNote"), 'label mismatch: "Total"')

    def test_a_fact_tagged_only_in_a_sentence_or_hidden_has_no_printed_label(self):
        for tag in ("test:Sentence", "test:Hidden"):
            with self.subTest(tag=tag):
                result = self.check(REVENUE, tag)
                self.assert_refused(result, "no printed label")
                self.assertEqual(result["cause"], "no printed label")
                self.assertIsNone(result["label"])

    # ---- several places -------------------------------------------------------------------

    def test_the_first_passing_place_decides_the_label_and_the_ordinal(self):
        fact_id = self.fact("test:PassThenPass")
        first, second = self.ordinals(fact_id)
        self.assert_passes(self.meaning.check(self.db, REVENUE, fact_id), "Total revenues", first)

    def test_a_refused_first_place_does_not_refuse_a_fact_that_passes_in_a_later_place(self):
        """Without `label_strict`: the accepted place is the second, and it is the one named."""
        fact_id = self.fact("test:FailThenPass")
        first, second = self.ordinals(fact_id)
        self.assert_passes(self.meaning.check(self.db, REVENUE, fact_id), "Net sales", second)

    def test_a_sentence_before_the_cell_does_not_count_as_a_place(self):
        fact_id = self.fact("test:SentenceThenCell")
        sentence, cell = self.ordinals(fact_id)
        self.assert_passes(self.meaning.check(self.db, REVENUE, fact_id), "Total revenues", cell)

    def test_a_fact_refused_in_every_place_names_one_of_its_printed_labels(self):
        """Which of several refused labels is named is the builder's; it is one of them."""
        result = self.check(REVENUE, "test:FailFail")
        self.assertIs(result["ok"], False)
        self.assertEqual(result["cause"], "label mismatch")
        self.assertIn(result["label"], ("Gross margin", "Operating expenses"))

    # ---- label_strict ---------------------------------------------------------------------

    def test_general_electrics_two_places_are_refused_under_label_strict(self):
        """E2's case. Depreciation of property only is printed again as the "Total" of a column
        headed "Depreciation and amortization". With `label_strict` no printed place may carry
        a rejected row label, and the status names that label."""
        fact_id = self.fact("test:GeneralElectric")
        self.assertEqual(len(self.meaning.printed_places(self.db, fact_id)), 2)
        self.assert_refused(
            self.meaning.check(self.db, DEPRECIATION, fact_id),
            'label mismatch: "Depreciation and amortization of property, plant and equipment"')

    def test_without_label_strict_the_same_fact_passes_by_its_second_place(self):
        """What `label_strict` is there to stop (C1, option 1b)."""
        fact_id = self.fact("test:GeneralElectric")
        second = self.ordinals(fact_id)[1]
        for change in ({"label_strict": False}, None):
            definition = dict(DEPRECIATION)
            if change is None:
                del definition["label_strict"]
            else:
                definition.update(change)
            with self.subTest(change=change):
                self.assert_passes(self.meaning.check(self.db, definition, fact_id),
                                   "Depreciation and amortization: Total", second)

    def test_label_strict_refuses_when_the_rejected_label_comes_after_a_clean_one(self):
        self.assert_refused(
            self.check(DEPRECIATION, "test:CleanThenPart"),
            'label mismatch: "Depreciation and amortization, excluding amortization of intangible assets"')
        loose = dict(DEPRECIATION, label_strict=False)
        self.assert_passes(self.check(loose, "test:CleanThenPart"), "Depreciation and amortization")

    def test_label_strict_refuses_for_a_row_label_that_a_reject_pattern_alone_matches(self):
        """C2: a reject match is enough. "Accumulated depreciation" matches no accept pattern."""
        self.assertIs(self.meaning.passes({"accept": DEPRECIATION["label"]["accept"], "reject": []},
                                          self.meaning.normalise("Accumulated depreciation")), False)
        self.assert_refused(self.check(DEPRECIATION, "test:CleanThenRejectOnly"),
                            'label mismatch: "Accumulated depreciation"')
        loose = dict(DEPRECIATION, label_strict=False)
        self.assert_passes(self.check(loose, "test:CleanThenRejectOnly"), "Depreciation and amortization")

    def test_label_strict_looks_for_rejected_row_labels_not_for_labels_that_merely_do_not_pass(self):
        """A second place whose row label is unrelated ("Europe"), or generic under a rejected
        heading, carries no rejected row label: the fact passes by its clean place."""
        self.assert_passes(self.check(DEPRECIATION, "test:CleanThenUnrelated"), "Depreciation and amortization")
        self.assert_passes(self.check(DEPRECIATION, "test:CleanThenGeneric"), "Depreciation and amortization")

    # ---- statement_required ---------------------------------------------------------------

    def test_the_income_statement_of_this_store_is_one_and_the_note_is_not(self):
        accession, block = self.block_of("test:StatementOnly")
        self.assertEqual(self.meaning.statements_of(self.db, accession, block), {"income"})
        accession, block = self.block_of("test:NoteOnly")
        self.assertEqual(self.meaning.statements_of(self.db, accession, block), set())

    def test_a_passing_label_in_the_income_statement_passes(self):
        fact_id = self.fact("test:StatementOnly")
        self.assert_passes(self.meaning.check(self.db, OPERATING_INCOME, fact_id),
                           "Income from operations", self.ordinals(fact_id)[0])

    def test_a_passing_label_printed_only_in_a_note_is_not_in_statement(self):
        self.assert_refused(self.check(OPERATING_INCOME, "test:NoteOnly"), 'not in statement: "Operating income"')

    def test_a_passing_label_in_a_statement_that_is_not_the_metrics_own_is_not_in_statement(self):
        """C2: the table must be one of the definition's `statements`. A cash-flow statement
        is a statement, and not operating income's."""
        accession, block = self.block_of("test:InCashFlowStatement")
        self.assertEqual(self.meaning.statements_of(self.db, accession, block), {"cash_flow"})
        self.assert_refused(self.check(OPERATING_INCOME, "test:InCashFlowStatement"),
                            'not in statement: "Operating income"')
        elsewhere = dict(OPERATING_INCOME, statements=["cash_flow"])
        self.assert_passes(self.check(elsewhere, "test:InCashFlowStatement"), "Operating income")

    def test_the_place_in_the_statement_is_the_accepted_one_though_a_note_prints_it_first(self):
        """C7: the place the check accepted is the statement row, not the lower-numbered figure
        in a discussion table."""
        fact_id = self.fact("test:NoteThenStatement")
        note, statement = self.ordinals(fact_id)
        self.assert_passes(self.meaning.check(self.db, OPERATING_INCOME, fact_id), "Operating income", statement)

    def test_a_refused_label_in_the_statement_and_a_passing_one_in_a_note_is_not_in_statement(self):
        """The label passes somewhere, and no passing place is in the statement (C5)."""
        self.assert_refused(self.check(OPERATING_INCOME, "test:StatementFailsNotePasses"),
                            'not in statement: "Operating income"')

    def test_a_wrong_label_inside_the_statement_is_a_label_mismatch(self):
        self.assert_refused(self.check(OPERATING_INCOME, "test:WrongLabelInStatement"),
                            'label mismatch: "Total Segment profit"')

    def test_a_generic_row_under_a_passing_heading_is_held_to_the_statement_too(self):
        self.assert_passes(self.check(OPERATING_INCOME, "test:GenericInStatement"), "Operating income: Total")
        self.assert_refused(self.check(OPERATING_INCOME, "test:GenericInNote"),
                            'not in statement: "Operating income: Total"')

    # ---- a definition with no label -------------------------------------------------------

    def test_a_definition_with_no_label_is_not_checked(self):
        """C2: `ok` true with a null label, whatever is printed and wherever."""
        bare = {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [REVENUES]}
        for tag in ("test:Plain", "test:Both", "test:Neither", "test:Sentence", "test:Hidden",
                    "test:BlankInNote", "test:NoteOnly"):
            with self.subTest(tag=tag):
                result = self.check(bare, tag)
                self.assertIs(result["ok"], True)
                self.assertIsNone(result["cause"])
                self.assertIsNone(result["label"])

    def test_statements_alone_without_label_do_not_make_a_check(self):
        bare = {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [OI_TAG],
                "statements": ["income"]}
        result = self.check(bare, "test:WrongLabelInStatement")
        self.assertIs(result["ok"], True)
        self.assertIsNone(result["label"])

    def test_checking_changes_nothing_in_the_store_and_gives_the_same_answer_twice(self):
        before = self.db.total_changes
        first = self.check(DEPRECIATION, "test:GeneralElectric")
        second = self.check(DEPRECIATION, "test:GeneralElectric")
        self.assertEqual(first, second)
        self.assertEqual(self.db.total_changes, before)


if __name__ == "__main__":
    unittest.main()
