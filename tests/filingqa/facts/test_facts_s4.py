"""The facts layer for tagged metrics: what is picked, and what is said when nothing is.

Atoms FA5 (`largest`), FA6 (`positive`) and FA7 (instants) of plan-s4.md, and FA12 to FA14 of
design-v1-s4b.md part E (a figure is served only when the label the filing prints beside it
means the metric). FA8 and FA9 (calculated figures) and filingqa/meaning.py are other authors';
the label check is tested here only through `facts.get_facts`.

Sources. design-v1-s4.md: part A3 (the three rule changes), A1 and A5 (what is eligible),
part D (periods), and part H: H2 with rulings H7, H8, H11 and H13. design-v1-s4b.md: part C
(C2 the label rules, C3 how a printed label is read, C4 what the facts layer does when a figure
fails, C5 the statuses) and part G, the rulings, which win.

The most important thing in this file (H2): a metric that cannot be resolved for a period that
was asked by date returns ONE status item that NAMES THE CAUSE, and never a wrong number or an
empty answer. The strings, exact, and their order when several causes hold (G2, then H7):

    label mismatch: "<label>"      an eligible fact whose printed label does not mean the metric
    not in statement: "<label>"    the label passes but the metric must be read in its statement
    no printed label               the fact sits in no table cell, or in an unlabelled row
    conflict                       the filing gives two values for the tag and period
    wrong sign                     not above zero, for a metric that must be positive
    wrong unit                     the tag is there in another currency or unit
    no tag found                   none of the above

and, before any of them, `not available by quarter` for a metric marked `annual_only` (H13).

Most tests read the shipped metrics file through `facts.get_facts`, so they also need MJ3 to
MJ6 and MJ10 to MJ13. Those that say so replace `facts.load_metrics` for the length of a call,
to give a definition the shipped file does not hold. Each store is small and is built by the
real extractor, checker and loader; every figure is printed on a table row whose label means
its tag, under a statement title, unless the test is about a label that does not.
"""
import copy
import hashlib
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
from filingqa import canonical, facts, store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (ACC1, ACC2, CUSTOM, ISO4217, LONG_PROSE, UNIT_DECLARATIONS, XBRLI,  # noqa: E402
                              make_corpus, make_filing)

FIXTURES = ROOT / "tests" / "fixtures" / "s1"
SHIPPED = ROOT / "filingqa" / "resources" / "metrics.json"
EVIDENCE_KEYS = {
    "kind", "handle", "ticker", "metric", "span", "period_start", "period_end",
    "unit", "value", "tag", "rule", "accession", "filed", "restated_in",
}
STATUS_KEYS = {"kind", "status", "ticker", "metric", "span", "period_end"}
CAUSES = ("conflict", "wrong sign", "wrong unit", "no tag found")       # H7, in order
REFUSALS = ("label mismatch: ", "not in statement: ", "no printed label")   # G2, in order, before H7
BY_QUARTER = "not available by quarter"                                   # H13

G = "us-gaap:"
DDA = G + "DepreciationDepletionAndAmortization"      # candidate 1 of depreciation_amortization
DA = G + "DepreciationAndAmortization"                # candidate 2
DAA = G + "DepreciationAmortizationAndAccretionNet"   # candidate 3
MSFT_DA = "msft:DepreciationAmortizationAndOther"     # candidate 4
OI = G + "OperatingIncomeLoss"
NI = G + "NetIncomeLoss"
PL = G + "ProfitLoss"
TAX = G + "IncomeTaxExpenseBenefit"
OCF = G + "NetCashProvidedByUsedInOperatingActivities"
CAPEX = G + "PaymentsToAcquirePropertyPlantAndEquipment"
CAPEX2 = G + "PaymentsToAcquireProductiveAssets"
IE = G + "InterestExpense"
IE2 = G + "InterestExpenseNonoperating"
SBC = G + "ShareBasedCompensation"
CASH = G + "CashAndCashEquivalentsAtCarryingValue"
CASH2 = G + "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
CASH3 = G + "Cash"
ASSETS = G + "Assets"
EQUITY = G + "StockholdersEquity"
EQUITY2 = G + "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
REVENUES = G + "Revenues"
REVENUES2 = G + "RevenueFromContractWithCustomerExcludingAssessedTax"
REVENUES4 = G + "RevenuesNetOfInterestExpense"
EPS = G + "EarningsPerShareDiluted"

# The label a statement prints for each tag: one that means the metric (design-v1-s4b.md B3).
LABELS = {
    REVENUES: "Total revenues", REVENUES2: "Net sales",
    G + "RevenueFromContractWithCustomerIncludingAssessedTax": "Total net sales",
    REVENUES4: "Total net revenue",
    OI: "Operating income", NI: "Net income", PL: "Consolidated net income",
    G + "NetIncomeLossAvailableToCommonStockholdersBasic": "Net income available to common stockholders",
    TAX: "Provision for income taxes",
    DDA: "Depreciation and amortization", DA: "Depreciation and amortization",
    DAA: "Depreciation, amortization and accretion",
    MSFT_DA: "Depreciation, amortization, and other",
    "acn:DepreciationAmortizationAndOther": "Depreciation, amortization and other",
    "csco:DepreciationAmortizationAndOther": "Depreciation, amortization, and other",
    "cinf:DepreciationAmortizationAndOther": "Depreciation, amortization and other",
    OCF: "Net cash provided by operating activities",
    G + "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations":
        "Net cash provided by operating activities of continuing operations",
    CAPEX: "Purchases of property and equipment", CAPEX2: "Capital expenditures",
    IE: "Interest expense", IE2: "Interest expense",
    G + "InterestExpenseDebt": "Interest expense", G + "InterestAndDebtExpense": "Interest and debt expense",
    SBC: "Stock-based compensation",
    G + "AllocatedShareBasedCompensationExpense": "Share-based compensation expense",
    CASH: "Cash and cash equivalents", CASH2: "Cash, cash equivalents and restricted cash",
    CASH3: "Cash",
    ASSETS: "Total assets", EQUITY: "Total stockholders' equity", EQUITY2: "Total equity",
    # Tags that are no metric's candidate, labelled as a filing would label them.
    G + "CostOfRevenue": "Cost of sales", G + "Depreciation": "Depreciation",
    G + "AmortizationOfIntangibleAssets": "Amortization of intangible assets",
    G + "GrossProfit": "Gross profit", G + "LongTermDebt": "Long-term debt", EPS: "Diluted earnings per share",
}
INCOME_TITLE = "CONSOLIDATED STATEMENTS OF INCOME"
BALANCE_TITLE = "CONSOLIDATED BALANCE SHEETS"
CASH_FLOW_TITLE = "CONSOLIDATED STATEMENTS OF CASH FLOWS"
NOTE_TITLE = "The table below gives more detail of the amounts discussed in this note to the financial statements."

# One company year, the calendar year 2025, and the dates around it.
MCD_K25 = "0000063908-26-000035"
MCD_K24 = "0000063908-25-000012"
MCD_K26 = "0000063908-27-000040"
MCD_Q2 = "0000063908-25-000060"
MSFT_K = "0000789019-26-000050"
TXT_K21 = "0000217346-22-000011"
TXT_K22 = "0000217346-23-000013"

MEMBER = ('<xbrli:entity><xbrli:segment><xbrldi:explicitMember dimension="test:Axis">test:Member'
          '</xbrldi:explicitMember></xbrli:segment></xbrli:entity>')
EXTRA_UNITS = '<xbrli:unit id="eur"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>'
CONTEXTS = {
    # id: (start or None for an instant, end, with a member)
    "fy": ("2025-01-01", "2025-12-31", False),
    "py": ("2024-01-01", "2024-12-31", False),
    "ny": ("2026-01-01", "2026-12-31", False),
    "fy_member": ("2025-01-01", "2025-12-31", True),
    "end": (None, "2025-12-31", False),
    "pend": (None, "2024-12-31", False),
    "nend": (None, "2026-12-31", False),
    "end_member": (None, "2025-12-31", True),
    "day_before": (None, "2025-12-30", False),
    "day_after": (None, "2026-01-01", False),
    "q1": ("2025-01-01", "2025-03-31", False),
    "q2": ("2025-04-01", "2025-06-30", False),
    "h1": ("2025-01-01", "2025-06-30", False),
    "m9": ("2025-01-01", "2025-09-30", False),
    "q1end": (None, "2025-03-31", False),
    "q2end": (None, "2025-06-30", False),
    "q3end": (None, "2025-09-30", False),
    # Textron's two fiscal years that both end in the calendar year 2022 (part D).
    "t21": ("2021-01-03", "2022-01-01", False),
    "t22": ("2022-01-02", "2022-12-31", False),
    "t21end": (None, "2022-01-01", False),
    "t22end": (None, "2022-12-31", False),
}


def fig(tag, context, text, unit="usd", scale=0, negative=False):
    """One tagged figure as a filing writes it; a negative one has sign="-" and parentheses."""
    sign = ' sign="-"' if negative else ""
    body = (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="{unit}" '
            f'scale="{scale}"{sign}>{text}</ix:nonFraction>')
    return f"({body})" if negative else body


def row(figure_or_cells):
    """One table row. A string holding a figure is printed beside the label of its tag (LABELS);
    a tuple is printed as it is given, cell by cell: ("Total Segment profit", figure),
    ("", figure) for a row with no label, ("Net revenues:",) for a section heading."""
    if isinstance(figure_or_cells, str):
        tag = re.search(r'name="([^"]+)"', figure_or_cells).group(1)
        cells = (LABELS.get(tag, "Other line"), figure_or_cells)
    else:
        cells = figure_or_cells
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def table(rows, title=INCOME_TITLE, head=None):
    """A table and the prose just before it. The prose ends with `title`: a statement's title
    makes the table that statement (C3 step 5); NOTE_TITLE or any other sentence does not."""
    heading = "" if head is None else "<tr>" + "".join(f"<th>{cell}</th>" for cell in head) + "</tr>"
    return f"<p>{title}</p><table>{heading}{''.join(row(item) for item in rows)}</table>"


def spec(accession, ticker, figures=(), *, form="10-K", filed="2026-02-24", period_end="2025-12-31",
         registrant=None, title=INCOME_TITLE, tables=(), sentences=(), hidden=(), is_amendment=0):
    """A filing. `figures` are the rows of its first table, in the order given (see `row`), under
    `title`; `tables` are further tables made by `table`; `sentences` are figures tagged in a
    sentence and `hidden` are figures in a hidden element, neither in any table cell.
    `period_end` is the catalog's period of report: the report's own period end."""
    contexts = "".join(
        '<xbrli:context id="{}">{}<xbrli:period>{}</xbrli:period></xbrli:context>'.format(
            name, MEMBER if member else "",
            f"<xbrli:instant>{end}</xbrli:instant>" if start is None
            else f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>")
        for name, (start, end, member) in CONTEXTS.items())
    first = table(figures, title) if figures else ""
    prose = "".join(f"<p>For the period the amount recognised was {figure} in total.</p>" for figure in sentences)
    concealed = "".join(f"<span hidden>{figure}</span>" for figure in hidden)
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="{ISO4217}"
 xmlns:currency="{ISO4217}" xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:msft="http://www.microsoft.com/20260630" xmlns:acn="http://www.accenture.com/20250831"
 xmlns:csco="http://www.cisco.com/20250726" xmlns:cinf="http://www.cinfin.com/20251231"
 xmlns:orcl="http://www.oracle.com/20250531" xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{UNIT_DECLARATIONS}{EXTRA_UNITS}{contexts}</ix:header>
<p>{LONG_PROSE}</p>
{first}{''.join(tables)}
{prose}{concealed}<p>End of the exhibit.</p>
</body></html>""".encode()
    return make_filing(accession, extraction=extract(page.decode()), page=page, ticker=ticker,
                       registrant=registrant or f"{ticker} Corporation", form=form, filed=filed,
                       period_end=period_end, is_amendment=is_amendment)


def fact_id(accession, name, start, end, unit=(ISO4217, "USD")):
    identity = [accession, name, [], [[list(unit)], []], start, end]
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "F-" + hashlib.sha256(raw).hexdigest()[:16]


def status(metric, cause, *, ticker="MCD", span="year", end="2025-12-31"):
    return {"kind": "status", "status": cause, "ticker": ticker, "metric": metric, "span": span,
            "period_end": end}


def mismatch(label):
    return f'label mismatch: "{label}"'


def outside(label):
    return f'not in statement: "{label}"'


class S4Case(unittest.TestCase):
    def db(self, specs):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        corpus = make_corpus(Path(folder.name), specs)
        output = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [item["accession"] for item in specs])
        db = store.open_store(output)
        self.addCleanup(db.close)
        return db

    def mcd(self, figures=(), **options):
        """A store holding one McDonald's annual report for 2025 with these figures."""
        return self.db([spec(MCD_K25, "MCD", figures, **options)])

    def year(self, db, metric, end="2025-12-31", ticker="MCD", forms=("10-K",), span="year"):
        return facts.get_facts(db, [ticker], metric, span, end, list(forms))

    def assert_value(self, items, tag, value):
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0]["kind"], "evidence", items)
        self.assertEqual((items[0]["tag"], items[0]["value"]), (tag, value))
        self.assertEqual(set(items[0]), EVIDENCE_KEYS)

    def assert_status(self, items, expected):
        """Exactly one item, a status, equal key for key; never a number, never nothing, and
        never the handle of a fact that was refused (C5: a refused figure must not be citable)."""
        self.assertEqual(items, [expected])
        self.assertEqual(set(items[0]), STATUS_KEYS)
        cause = items[0]["status"]
        self.assertTrue(cause in CAUSES or cause == BY_QUARTER or cause.startswith(REFUSALS), cause)
        self.assertNotIn("value", items[0])
        self.assertNotIn("handle", items[0])
        self.assertNotRegex(cause, r"F-[0-9a-f]{16}")

    def with_metrics(self, changes):
        """The shipped definitions with `changes` laid over them, for the length of the test.
        A value of None for a key removes that key from the definition."""
        metrics = json.loads(SHIPPED.read_text(encoding="utf-8"))
        for name, keys in changes.items():
            definition = metrics.setdefault(name, {})
            for key, value in keys.items():
                if value is None:
                    definition.pop(key, None)
                else:
                    definition[key] = copy.deepcopy(value)
        patch = mock.patch.object(facts, "load_metrics", return_value=metrics)
        patch.start()
        self.addCleanup(patch.stop)
        return metrics


# --------------------------------------------------------------------------------------------
# FA6: load_metrics and the key `positive`
# --------------------------------------------------------------------------------------------

class LoadMetricsPositiveTests(unittest.TestCase):
    BASE = {"kind": "duration", "unit": "USD", "rule": "largest", "candidates": [DDA, DA]}

    def load(self, definition):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_text(json.dumps({"depreciation_amortization": definition}), encoding="utf-8")
            return facts.load_metrics(path)

    def test_a_boolean_positive_is_accepted_and_returned_as_written(self):
        """DELIBERATE PIN: today an unknown key passes through; it must keep doing so."""
        for value in (True, False):
            with self.subTest(positive=value):
                definition = dict(self.BASE, positive=value)
                loaded = self.load(definition)
                self.assertEqual(loaded, {"depreciation_amortization": definition})
                self.assertIs(loaded["depreciation_amortization"]["positive"], value)

    def test_positive_is_optional_and_is_not_written_into_a_definition_without_it(self):
        """DELIBERATE PIN: A3: revenue has no `positive` key and none is added."""
        self.assertEqual(self.load(dict(self.BASE)), {"depreciation_amortization": self.BASE})

    def test_a_positive_that_is_not_a_boolean_raises_value_error_naming_it(self):
        for value in (1, 0, "true", "false", "yes", None, [], [True], {}, 1.0):
            with self.subTest(positive=value):
                with self.assertRaises(ValueError) as caught:
                    self.load(dict(self.BASE, positive=value))
                self.assertIn("positive", str(caught.exception))

    def test_a_bad_positive_is_refused_on_an_instant_and_a_first_metric_too(self):
        for definition in (
            {"kind": "instant", "unit": "USD", "rule": "first", "candidates": [ASSETS], "positive": "no"},
            {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [IE], "positive": 2},
        ):
            with self.subTest(definition=definition):
                with self.assertRaises(ValueError) as caught:
                    self.load(definition)
                self.assertIn("positive", str(caught.exception))

    def test_a_boolean_annual_only_is_accepted_and_returned_as_written(self):
        """DELIBERATE PIN: H13 and H15; today an unknown key passes through."""
        for value in (True, False):
            with self.subTest(annual_only=value):
                definition = dict(self.BASE, annual_only=value, positive=True)
                loaded = self.load(definition)
                self.assertEqual(loaded, {"depreciation_amortization": definition})
                self.assertIs(loaded["depreciation_amortization"]["annual_only"], value)

    def test_an_annual_only_that_is_not_a_boolean_raises_value_error_naming_it(self):
        for value in (1, 0, "true", "year", None, [], [True], {}, 1.0):
            for kind, rule in (("duration", "largest"), ("duration", "first"), ("instant", "first")):
                with self.subTest(annual_only=value, kind=kind, rule=rule):
                    with self.assertRaises(ValueError) as caught:
                        self.load(dict(self.BASE, kind=kind, rule=rule, annual_only=value))
                    self.assertIn("annual_only", str(caught.exception))

    def test_the_faults_refused_today_are_still_refused_beside_a_valid_positive(self):
        """DELIBERATE PIN: the four required fields stay required."""
        for field in ("kind", "unit", "rule", "candidates"):
            with self.subTest(missing=field):
                definition = dict(self.BASE, positive=True)
                del definition[field]
                with self.assertRaises(ValueError) as caught:
                    self.load(definition)
                self.assertIn(field, str(caught.exception))


# --------------------------------------------------------------------------------------------
# FA5: the rule `largest`
# --------------------------------------------------------------------------------------------

class LargestRuleTests(S4Case):
    """A3.1: within a filing, the eligible candidate fact with the largest decimal value; equal
    values are settled by candidate order; across filings nothing changes."""

    METRIC = "depreciation_amortization"

    def test_mcdonalds_the_total_wins_over_the_partial_line_under_the_first_candidate(self):
        # The filing as it is in the corpus: 457 million on the income statement under the
        # first candidate, 2,199 million on the cash-flow statement under the second (B5).
        db = self.mcd([fig(DDA, "fy", "457", scale=6), fig(DA, "fy", "2,199", scale=6)])
        self.assertEqual(self.year(db, self.METRIC), [{
            "kind": "evidence", "handle": fact_id(MCD_K25, DA, "2025-01-01", "2025-12-31"),
            "ticker": "MCD", "metric": "depreciation_amortization", "span": "year",
            "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "2199000000", "tag": DA, "rule": "largest",
            "accession": MCD_K25, "filed": "2026-02-24", "restated_in": [],
        }])

    def test_the_larger_value_wins_whatever_its_rank_and_wherever_it_is_on_the_page(self):
        pairs = [(DDA, DA), (DA, DAA), (DDA, DAA), (DAA, MSFT_DA), (DDA, MSFT_DA)]
        for high_rank, low_rank in pairs:
            for big_tag, small_tag in ((high_rank, low_rank), (low_rank, high_rank)):
                for big_first_on_page in (True, False):
                    with self.subTest(big=big_tag, small=small_tag, big_first=big_first_on_page):
                        figures = [fig(big_tag, "fy", "2199"), fig(small_tag, "fy", "457")]
                        db = self.mcd(figures if big_first_on_page else figures[::-1])
                        self.assert_value(self.year(db, self.METRIC), big_tag, "2199")

    def test_equal_values_are_settled_by_candidate_order(self):
        for first, second in ((DDA, DA), (DA, DAA), (DAA, MSFT_DA), (DDA, MSFT_DA)):
            for order in (1, -1):
                with self.subTest(first=first, second=second, page_order=order):
                    db = self.mcd([fig(first, "fy", "2199"), fig(second, "fy", "2199")][::order])
                    self.assert_value(self.year(db, self.METRIC), first, "2199")

    def test_values_equal_as_decimals_but_written_differently_are_a_tie(self):
        # 2,199 in millions and 2199000000.00 in ones are one number: candidate order decides.
        for order in (1, -1):
            with self.subTest(page_order=order):
                db = self.mcd([fig(DA, "fy", "2,199", scale=6), fig(DDA, "fy", "2199000000.00")][::order])
                items = self.year(db, self.METRIC)
                self.assertEqual([item["tag"] for item in items], [DDA])
                self.assertEqual(Decimal(items[0]["value"]), Decimal(2199000000))

    def test_the_comparison_is_of_decimals_not_of_text_and_not_of_floats(self):
        cases = [
            ("999", "1000", "1000"),                              # as text "999" is the larger
            ("9", "10", "10"),
            ("9007199254740992", "9007199254740993", "9007199254740993"),   # one binary float
            ("0.1", "0.1000000000000000000001", "0.1000000000000000000001"),
        ]
        for small, big, expected in cases:
            for big_tag, small_tag in ((DA, DDA), (DDA, DA)):
                with self.subTest(small=small, big=big, big_tag=big_tag):
                    db = self.mcd([fig(small_tag, "fy", small), fig(big_tag, "fy", big)])
                    self.assert_value(self.year(db, self.METRIC), big_tag, expected)

    def test_the_largest_of_three_candidates(self):
        values = {DDA: "300", DA: "900", DAA: "600"}
        for winner in (DDA, DA, DAA):
            with self.subTest(winner=winner):
                amounts = dict(values)
                amounts[winner] = "1200"
                db = self.mcd([fig(tag, "fy", amount) for tag, amount in amounts.items()])
                self.assert_value(self.year(db, self.METRIC), winner, "1200")

    def test_a_single_candidate_is_served_whichever_it_is(self):
        for tag in (DDA, DA, DAA):
            with self.subTest(tag=tag):
                db = self.mcd([fig(tag, "fy", "457")])
                self.assert_value(self.year(db, self.METRIC), tag, "457")

    def test_a_part_tag_is_never_picked_however_large_and_parts_are_never_summed(self):
        # A5: no part tag, no sum of parts. With a total beside them the total is served; with
        # no total there is no value, and the cause is that no tag of the metric is there.
        parts = [fig(G + "Depreciation", "fy", "5000"), fig(G + "AmortizationOfIntangibleAssets", "fy", "4000")]
        db = self.mcd([*parts, fig(DDA, "fy", "457")])
        self.assert_value(self.year(db, self.METRIC), DDA, "457")
        db = self.mcd(parts)
        self.assert_status(self.year(db, self.METRIC), status(self.METRIC, "no tag found"))

    def test_only_eligible_facts_compete(self):
        cases = {
            "a larger fact with a member": fig(DA, "fy_member", "9000"),
            "a larger fact in another unit": fig(DA, "fy", "9000", unit="customUSD"),
            "a larger fact per share": fig(DA, "fy", "9000", unit="USD_per_share"),
            "a larger fact of another period": fig(DA, "py", "9000"),
            "a larger fact of another span": fig(DA, "h1", "9000"),
            "a larger fact in conflict": fig(DA, "fy", "9000") + fig(DA, "fy", "9001"),
        }
        for name, other in cases.items():
            with self.subTest(case=name):
                db = self.mcd([other, fig(DDA, "fy", "457")])
                self.assert_value(self.year(db, self.METRIC), DDA, "457")

    def test_largest_is_within_a_filing_and_the_earliest_filing_still_wins(self):
        # The first report gives 457 and 2,199; a later one restates the year at 2,300 and 3,000.
        first = spec(MCD_K25, "MCD", [fig(DDA, "fy", "457"), fig(DA, "fy", "2199")])
        later = spec(MCD_K26, "MCD", [fig(DDA, "fy", "3000"), fig(DA, "fy", "2300")],
                     filed="2027-02-23", period_end="2026-12-31")
        for order in (1, -1):
            with self.subTest(load_order=order):
                db = self.db([first, later][::order])
                items = self.year(db, self.METRIC)
                self.assert_value(items, DA, "2199")
                self.assertEqual(items[0]["accession"], MCD_K25)
                # Each filing's own pick is compared: the later filing's largest is 3,000.
                self.assertEqual(items[0]["restated_in"],
                                 [{"accession": MCD_K26, "filed": "2027-02-23", "value": "3000"}])

    def test_the_earliest_filing_is_by_filing_date_then_accession_not_by_accession_alone(self):
        # The report filed first has the LARGER accession; then two filed the same day.
        rows = lambda small, large: [fig(DDA, "fy", small), fig(DA, "fy", large)]  # noqa: E731
        early = spec("0000063908-28-000099", "MCD", rows("457", "2199"), filed="2026-02-24")
        late = spec("0000063908-26-000001", "MCD", rows("3000", "2300"), filed="2026-03-30")
        for order in (1, -1):
            with self.subTest(case="filed first, larger accession", load_order=order):
                item = self.year(self.db([early, late][::order]), self.METRIC)[0]
                self.assertEqual((item["accession"], item["tag"], item["value"]), ("0000063908-28-000099", DA, "2199"))
                self.assertEqual(item["restated_in"],
                                 [{"accession": "0000063908-26-000001", "filed": "2026-03-30", "value": "3000"}])
        first = spec("0000063908-26-000001", "MCD", rows("457", "2199"))
        second = spec("0000063908-26-000002", "MCD", rows("3000", "2300"))
        for order in (1, -1):
            with self.subTest(case="filed the same day", load_order=order):
                item = self.year(self.db([first, second][::order]), self.METRIC)[0]
                self.assertEqual((item["accession"], item["value"]), ("0000063908-26-000001", "2199"))
                self.assertEqual(item["restated_in"],
                                 [{"accession": "0000063908-26-000002", "filed": "2026-02-24", "value": "3000"}])

    def test_each_company_has_its_own_largest(self):
        specs = [spec(MCD_K25, "MCD", [fig(DDA, "fy", "457"), fig(DA, "fy", "2199")]),
                 spec(MSFT_K, "MSFT", [fig(MSFT_DA, "fy", "38534", unit="U_MS_USD"), fig(DDA, "fy", "100"),
                                       fig(DA, "fy", "90")], filed="2026-07-30"),
                 spec(TXT_K22, "TXT", [fig(DAA, "fy", "5"), fig(DDA, "fy", "397")], filed="2026-02-10")]
        for order in (1, -1):
            with self.subTest(load_order=order):
                db = self.db(specs[::order])
                items = facts.get_facts(db, ["TXT", "MCD", "MSFT"], self.METRIC, "year", "2025-12-31", ["10-K"])
                self.assertEqual([(item["ticker"], item["tag"], item["value"], item["accession"]) for item in items],
                                 [("MCD", DA, "2199", MCD_K25), ("MSFT", MSFT_DA, "38534", MSFT_K),
                                  ("TXT", DDA, "397", TXT_K22)])
                undated = facts.get_facts(db, ["TXT", "MCD", "MSFT"], self.METRIC, "year", None, ["10-K"])
                self.assertEqual(undated, items)

    def test_a_later_filing_whose_largest_equals_the_first_pick_is_not_a_restatement(self):
        first = spec(MCD_K25, "MCD", [fig(DDA, "fy", "457"), fig(DA, "fy", "2199")])
        later = spec(MCD_K26, "MCD", [fig(DDA, "fy", "2,199.0"), fig(DA, "fy", "460")],
                     filed="2027-02-23", period_end="2026-12-31")
        item = self.year(self.db([first, later]), self.METRIC)[0]
        self.assertEqual((item["value"], item["tag"], item["restated_in"]), ("2199", DA, []))

    def test_each_period_has_its_own_largest(self):
        db = self.mcd([fig(DDA, "fy", "457"), fig(DA, "fy", "2199"),
                       fig(DDA, "py", "1900"), fig(DA, "py", "400")])
        items = facts.get_facts(db, ["MCD"], self.METRIC, "year", None, ["10-K"])
        self.assertEqual([(item["period_end"], item["tag"], item["value"], item["rule"]) for item in items],
                         [("2024-12-31", DDA, "1900", "largest"), ("2025-12-31", DA, "2199", "largest")])
        for item in items:
            self.assertEqual(set(item), EVIDENCE_KEYS)

    def test_a_metric_whose_rule_is_first_still_takes_the_first_candidate_when_it_is_smaller(self):
        for metric, first, second in (("net_income", NI, PL), ("cash", CASH, CASH2),
                                      ("interest_expense", IE, IE2)):
            context = "end" if metric == "cash" else "fy"
            for order in (1, -1):
                with self.subTest(metric=metric, page_order=order):
                    db = self.mcd([fig(first, context, "100"), fig(second, context, "999")][::order])
                    items = self.year(db, metric)
                    self.assert_value(items, first, "100")
                    self.assertEqual(items[0]["rule"], "first")


# --------------------------------------------------------------------------------------------
# FA6: `positive`
# --------------------------------------------------------------------------------------------

class PositiveTests(S4Case):
    """A3.2: a candidate fact whose value is not above zero is not eligible, before the rule
    picks. H2: the period then returns a status that says so."""

    POSITIVE = (("depreciation_amortization", DDA), ("interest_expense", IE), ("stock_compensation", SBC))

    def test_a_negative_figure_is_a_wrong_sign_status_and_never_a_number(self):
        # KKR and W. R. Berkley: net accretion under the third D&A tag. Disney: interest
        # expense tagged with a minus sign, 1,906 million.
        cases = [("depreciation_amortization", DAA, "37", 6), ("interest_expense", IE, "1,906", 6),
                 ("stock_compensation", SBC, "5", 0)]
        for metric, tag, text, scale in cases:
            with self.subTest(metric=metric):
                db = self.mcd([fig(tag, "fy", text, scale=scale, negative=True)])
                self.assert_status(self.year(db, metric), status(metric, "wrong sign"))

    def test_the_boundary_is_zero_and_zero_is_a_wrong_sign(self):
        """A3.2: not above zero is not eligible. H11: a zero under `positive` is `wrong sign`."""
        for metric, tag in self.POSITIVE:
            with self.subTest(metric=metric, value="0.01"):
                self.assert_value(self.year(self.mcd([fig(tag, "fy", "0.01")]), metric), tag, "0.01")
            with self.subTest(metric=metric, value="-0.01"):
                db = self.mcd([fig(tag, "fy", "0.01", negative=True)])
                self.assert_status(self.year(db, metric), status(metric, "wrong sign"))
            for zero in ("0", "0.00", "0.0"):
                with self.subTest(metric=metric, value=zero):
                    self.assert_status(self.year(self.mcd([fig(tag, "fy", zero)]), metric),
                                       status(metric, "wrong sign"))

    def test_positive_written_as_false_filters_nothing(self):
        """With a definition the shipped file does not hold (`facts.load_metrics` replaced):
        the key's value decides, not its presence."""
        db = self.mcd([fig(OI, "fy", "773", negative=True), fig(IE, "fy", "1906", negative=True),
                       fig(NI, "fy", "0")])
        self.with_metrics({"operating_income": {"positive": False}, "interest_expense": {"positive": False},
                           "net_income": {"positive": True}})
        self.assert_value(self.year(db, "operating_income"), OI, "-773")
        self.assert_value(self.year(db, "interest_expense"), IE, "-1906")
        self.assert_status(self.year(db, "net_income"), status("net_income", "wrong sign"))

    def test_a_negative_candidate_is_set_aside_before_the_rule_picks(self):
        # `first`: the first candidate is negative, so the second is the pick.
        db = self.mcd([fig(IE, "fy", "1906", negative=True), fig(IE2, "fy", "50")])
        self.assert_value(self.year(db, "interest_expense"), IE2, "50")
        # `largest`: the negative one never competes, at any rank.
        for negative_tag, positive_tag in ((DDA, DAA), (DAA, DDA)):
            with self.subTest(negative=negative_tag):
                db = self.mcd([fig(negative_tag, "fy", "500", negative=True), fig(positive_tag, "fy", "3")])
                self.assert_value(self.year(db, "depreciation_amortization"), positive_tag, "3")

    def test_a_filing_with_only_a_negative_figure_gives_no_pick_so_a_later_filing_is_first(self):
        first = spec(MCD_K25, "MCD", [fig(IE, "fy", "1906", negative=True)])
        later = spec(MCD_K26, "MCD", [fig(IE, "fy", "1906")], filed="2027-02-23", period_end="2026-12-31")
        items = self.year(self.db([first, later]), "interest_expense")
        self.assert_value(items, IE, "1906")
        self.assertEqual((items[0]["accession"], items[0]["restated_in"]), (MCD_K26, []))

    def test_a_negative_later_pick_is_not_listed_as_a_restatement(self):
        first = spec(MCD_K25, "MCD", [fig(IE, "fy", "1906")])
        later = spec(MCD_K26, "MCD", [fig(IE, "fy", "1906", negative=True)], filed="2027-02-23",
                     period_end="2026-12-31")
        item = self.year(self.db([first, later]), "interest_expense")[0]
        self.assertEqual((item["accession"], item["value"], item["restated_in"]), (MCD_K25, "1906", []))

    def test_metrics_without_positive_serve_a_negative_figure_as_it_is(self):
        # Boeing's operating loss, a net loss, a tax benefit, cash used in operations (B2).
        cases = [("operating_income", OI, "fy"), ("net_income", NI, "fy"),
                 ("income_tax", G + "IncomeTaxExpenseBenefit", "fy"), ("operating_cash_flow", OCF, "fy"),
                 ("capex", CAPEX, "fy"), ("revenue", REVENUES, "fy"), ("equity", EQUITY, "end")]
        for metric, tag, context in cases:
            with self.subTest(metric=metric):
                db = self.mcd([fig(tag, context, "773", scale=6, negative=True)])
                self.assert_value(self.year(db, metric), tag, "-773000000")
            with self.subTest(metric=metric, value="0"):
                self.assert_value(self.year(self.mcd([fig(tag, context, "0")]), metric), tag, "0")

    def test_with_no_date_asked_a_wrong_sign_period_is_not_served_as_a_figure(self):
        db = self.mcd([fig(DAA, "fy", "37", negative=True), fig(DAA, "py", "12")])
        items = facts.get_facts(db, ["MCD"], "depreciation_amortization", "year", None, ["10-K"])
        self.assertEqual([(item["kind"], item["period_end"], item["value"]) for item in items],
                         [("evidence", "2024-12-31", "12")])


# --------------------------------------------------------------------------------------------
# FA7: instants
# --------------------------------------------------------------------------------------------

class InstantRuleTests(S4Case):
    """A3.3: for a metric of kind `instant`, `span` `year` means the fact has span `instant`,
    sits in a 10-K and is dated that filing's own period end; `quarter` the same in a 10-Q."""

    def test_the_complete_item_for_a_year_end_balance(self):
        db = self.mcd([fig(ASSETS, "end", "59,555", scale=6)])
        self.assertEqual(self.year(db, "total_assets"), [{
            "kind": "evidence", "handle": fact_id(MCD_K25, ASSETS, None, "2025-12-31"),
            "ticker": "MCD", "metric": "total_assets", "span": "year",
            "period_start": None, "period_end": "2025-12-31", "unit": "USD",
            "value": "59555000000", "tag": ASSETS, "rule": "first",
            "accession": MCD_K25, "filed": "2026-02-24", "restated_in": [],
        }])

    def test_the_complete_item_for_a_quarter_end_balance(self):
        db = self.db([spec(MCD_Q2, "MCD", [fig(CASH, "q2end", "1,877", scale=6)], form="10-Q",
                           filed="2025-08-05", period_end="2025-06-30")])
        self.assertEqual(facts.get_facts(db, ["MCD"], "cash", "quarter", "2025-06-30", ["10-Q"]), [{
            "kind": "evidence", "handle": fact_id(MCD_Q2, CASH, None, "2025-06-30"),
            "ticker": "MCD", "metric": "cash", "span": "quarter",
            "period_start": None, "period_end": "2025-06-30", "unit": "USD",
            "value": "1877000000", "tag": CASH, "rule": "first",
            "accession": MCD_Q2, "filed": "2025-08-05", "restated_in": [],
        }])

    def test_each_instant_metric_reads_its_own_tags_in_order(self):
        cases = [("cash", [CASH, CASH2, CASH3]), ("total_assets", [ASSETS]), ("equity", [EQUITY, EQUITY2])]
        for metric, tags in cases:
            for index, tag in enumerate(tags):
                with self.subTest(metric=metric, tag=tag):
                    # This tag at 100 and every later candidate at 999: `first` takes this one.
                    figures = [fig(tag, "end", "100")] + [fig(other, "end", "999") for other in tags[index + 1:]]
                    self.assert_value(self.year(self.mcd(figures[::-1]), metric), tag, "100")

    def test_only_the_reports_own_period_end_is_read_not_another_date_in_it(self):
        # The balance sheet's comparative column and two dates a day either side.
        db = self.mcd([fig(ASSETS, "end", "500"), fig(ASSETS, "pend", "400"),
                       fig(ASSETS, "day_before", "499"), fig(ASSETS, "day_after", "501")])
        self.assert_value(self.year(db, "total_assets"), ASSETS, "500")
        for other in ("2024-12-31", "2025-12-30", "2026-01-01"):
            with self.subTest(asked=other):
                self.assert_status(self.year(db, "total_assets", end=other),
                                   status("total_assets", "no tag found", end=other))
        items = facts.get_facts(db, ["MCD"], "total_assets", "year", None, ["10-K"])
        self.assertEqual([(item["period_end"], item["value"]) for item in items], [("2025-12-31", "500")])

    def test_a_report_with_the_figure_only_at_another_date_gives_a_status_not_that_figure(self):
        for context in ("pend", "day_before", "day_after", "q3end"):
            with self.subTest(context=context):
                db = self.mcd([fig(ASSETS, context, "400")])
                self.assert_status(self.year(db, "total_assets"), status("total_assets", "no tag found"))
                self.assertEqual(facts.get_facts(db, ["MCD"], "total_assets", "year", None, ["10-K"]), [])

    def test_a_later_reports_comparative_is_not_eligible_and_is_not_a_restatement(self):
        # A3: with comparatives eligible, restated_in was a false signal for 400 cash values.
        k24 = spec(MCD_K24, "MCD", [fig(CASH, "pend", "1085")], filed="2025-02-25", period_end="2024-12-31")
        k25 = spec(MCD_K25, "MCD", [fig(CASH, "end", "774"), fig(CASH2, "pend", "1198")])
        db = self.db([k24, k25])
        items = facts.get_facts(db, ["MCD"], "cash", "year", None, ["10-K"])
        self.assertEqual(
            [(item["period_end"], item["accession"], item["tag"], item["value"], item["restated_in"])
             for item in items],
            [("2024-12-31", MCD_K24, CASH, "1085", []), ("2025-12-31", MCD_K25, CASH, "774", [])])

    def test_a_comparative_does_not_fill_a_year_whose_own_report_lacks_the_tag(self):
        # 2024-12-31 IS a report period end of this company, and the 2025 report carries a
        # figure dated that day, but it is the 2025 report's comparative, not its own date.
        k24 = spec(MCD_K24, "MCD", [fig(OI, "py", "11712")], filed="2025-02-25", period_end="2024-12-31")
        k25 = spec(MCD_K25, "MCD", [fig(ASSETS, "end", "500"), fig(ASSETS, "pend", "400")])
        for order in (1, -1):
            with self.subTest(load_order=order):
                db = self.db([k24, k25][::order])
                self.assert_status(self.year(db, "total_assets", end="2024-12-31"),
                                   status("total_assets", "no tag found", end="2024-12-31"))
                items = facts.get_facts(db, ["MCD"], "total_assets", "year", None, ["10-K"])
                self.assertEqual([(item["period_end"], item["value"]) for item in items],
                                 [("2025-12-31", "500")])

    def test_two_reports_dated_the_same_day_are_first_reported_and_restated_as_always(self):
        # An original and a second filing for the same period of report: across filings
        # nothing changes, the earliest by (filed, accession) is the value.
        first = spec(MCD_K25, "MCD", [fig(ASSETS, "end", "500")])
        second = spec(MCD_K26, "MCD", [fig(ASSETS, "end", "505")], filed="2026-03-30")
        for order in (1, -1):
            with self.subTest(load_order=order):
                item = self.year(self.db([first, second][::order]), "total_assets")[0]
                self.assertEqual((item["accession"], item["value"]), (MCD_K25, "500"))
                self.assertEqual(item["restated_in"],
                                 [{"accession": MCD_K26, "filed": "2026-03-30", "value": "505"}])

    def test_the_earlier_of_two_reports_is_by_filing_date_then_accession(self):
        early = spec("0000063908-28-000099", "MCD", [fig(ASSETS, "end", "500")], filed="2026-02-24")
        late = spec("0000063908-26-000001", "MCD", [fig(ASSETS, "end", "505")], filed="2026-03-30")
        item = self.year(self.db([late, early]), "total_assets")[0]
        self.assertEqual((item["accession"], item["value"]), ("0000063908-28-000099", "500"))
        first = spec("0000063908-26-000001", "MCD", [fig(ASSETS, "end", "500")])
        second = spec("0000063908-26-000002", "MCD", [fig(ASSETS, "end", "505")])
        item = self.year(self.db([second, first]), "total_assets")[0]
        self.assertEqual((item["accession"], item["value"]), ("0000063908-26-000001", "500"))

    def test_an_amendments_balance_sheet_is_not_eligible(self):
        """H11. The amendment is not the value, and it is not a restatement either."""
        original = spec(MCD_K25, "MCD", [fig(ASSETS, "end", "500"), fig(OI, "fy", "100")])
        amendment = spec(MCD_K26, "MCD", [fig(ASSETS, "end", "505"), fig(CASH, "end", "70"), fig(OI, "fy", "120")],
                         filed="2026-03-30", is_amendment=1)
        for order in (1, -1):
            with self.subTest(load_order=order):
                db = self.db([original, amendment][::order])
                items = self.year(db, "total_assets")
                self.assert_value(items, ASSETS, "500")
                self.assertEqual((items[0]["accession"], items[0]["restated_in"]), (MCD_K25, []))
                # Only the amendment tags cash: a status, never the amendment's figure.
                self.assert_status(self.year(db, "cash"), status("cash", "no tag found"))
                self.assertEqual(facts.get_facts(db, ["MCD"], "cash", "year", None, ["10-K"]), [])
                self.assertEqual([item["value"] for item in
                                  facts.get_facts(db, ["MCD"], "total_assets", "year", None, ["10-K"])], ["500"])

    def test_an_amendment_that_is_filed_first_is_still_not_eligible(self):
        amendment = spec(MCD_K25, "MCD", [fig(EQUITY, "end", "505")], is_amendment=1)
        original = spec(MCD_K26, "MCD", [fig(EQUITY, "end", "500")], filed="2026-03-30")
        items = self.year(self.db([amendment, original]), "equity")
        self.assert_value(items, EQUITY, "500")
        self.assertEqual((items[0]["accession"], items[0]["restated_in"]), (MCD_K26, []))

    def test_a_cause_in_an_amendment_is_not_a_cause_for_an_instant(self):
        amendment = spec(MCD_K26, "MCD", [conflict(ASSETS, "end"), fig(EQUITY, "end", "5", unit="customUSD")],
                         filed="2026-03-30", is_amendment=1)
        db = self.db([spec(MCD_K25, "MCD", [fig(OI, "fy", "100")]), amendment])
        for metric in ("total_assets", "equity"):
            with self.subTest(metric=metric):
                self.assert_status(self.year(db, metric), status(metric, "no tag found"))

    def test_duration_metrics_still_read_an_amendment(self):
        """DELIBERATE PIN for revenue; H11 changes the rule for instants only."""
        original = spec(MCD_K25, "MCD", [fig(REVENUES, "fy", "100")])
        amendment = spec(MCD_K26, "MCD", [fig(REVENUES, "fy", "120")], filed="2026-03-30", is_amendment=1)
        item = self.year(self.db([original, amendment]), "revenue")[0]
        self.assertEqual((item["value"], item["restated_in"]),
                         ("100", [{"accession": MCD_K26, "filed": "2026-03-30", "value": "120"}]))
        self.assert_value(self.year(self.db([amendment]), "revenue"), REVENUES, "120")

    def test_a_cause_in_a_comparative_column_is_not_a_cause_for_that_date(self):
        # 2024-12-31 is the 2024 report's own date and that report lacks the tag. What the
        # 2025 report says about that day, value or fault, was never eligible.
        k24 = spec(MCD_K24, "MCD", [fig(OI, "py", "11712")], filed="2025-02-25", period_end="2024-12-31")
        faults = {"a conflict": conflict(ASSETS, "pend"), "another unit": fig(ASSETS, "pend", "5", unit="customUSD"),
                  "a label that is refused": ("Total current assets", fig(ASSETS, "pend", "400"))}
        for name, fault in faults.items():
            with self.subTest(comparative=name):
                db = self.db([k24, spec(MCD_K25, "MCD", [fig(ASSETS, "end", "500"), fault])])
                self.assert_status(self.year(db, "total_assets", end="2024-12-31"),
                                   status("total_assets", "no tag found", end="2024-12-31"))
                self.assert_value(self.year(db, "total_assets"), ASSETS, "500")

    def test_span_year_reads_annual_reports_and_span_quarter_reads_quarterly_reports(self):
        annual = spec(MCD_K25, "MCD", [fig(EQUITY, "end", "700"), fig(EQUITY, "q2end", "650")])
        quarterly = spec(MCD_Q2, "MCD", [fig(EQUITY, "q2end", "600"), fig(EQUITY, "pend", "550")],
                         form="10-Q", filed="2025-08-05", period_end="2025-06-30")
        db = self.db([annual, quarterly])
        both = ["10-K", "10-Q"]
        self.assertEqual([(item["span"], item["period_end"], item["value"], item["accession"])
                          for item in facts.get_facts(db, ["MCD"], "equity", "year", None, both)],
                         [("year", "2025-12-31", "700", MCD_K25)])
        self.assertEqual([(item["span"], item["period_end"], item["value"], item["accession"])
                          for item in facts.get_facts(db, ["MCD"], "equity", "quarter", None, both)],
                         [("quarter", "2025-06-30", "600", MCD_Q2)])
        # Asked the other way round, each date is a status: the quarter end is not a year end.
        self.assert_status(facts.get_facts(db, ["MCD"], "equity", "year", "2025-06-30", both),
                           status("equity", "no tag found", end="2025-06-30"))
        self.assert_status(facts.get_facts(db, ["MCD"], "equity", "quarter", "2025-12-31", both),
                           status("equity", "no tag found", span="quarter"))

    def test_the_scope_of_forms_still_applies(self):
        annual = spec(MCD_K25, "MCD", [fig(EQUITY, "end", "700")])
        quarterly = spec(MCD_Q2, "MCD", [fig(EQUITY, "q2end", "600")], form="10-Q",
                         filed="2025-08-05", period_end="2025-06-30")
        db = self.db([annual, quarterly])
        self.assert_status(facts.get_facts(db, ["MCD"], "equity", "year", "2025-12-31", ["10-Q"]),
                           status("equity", "no tag found"))
        self.assert_status(facts.get_facts(db, ["MCD"], "equity", "quarter", "2025-06-30", ["10-K"]),
                           status("equity", "no tag found", span="quarter", end="2025-06-30"))
        self.assertEqual(facts.get_facts(db, ["MCD"], "equity", "year", None, ["10-Q"]), [])
        self.assertEqual(facts.get_facts(db, ["MCD"], "equity", "quarter", None, ["10-K"]), [])
        self.assert_value(facts.get_facts(db, ["MCD"], "equity", "year", "2025-12-31", ["10-K"]), EQUITY, "700")
        self.assert_value(facts.get_facts(db, ["MCD"], "equity", "quarter", "2025-06-30", ["10-Q"]),
                          EQUITY, "600")

    def test_a_duration_fact_under_a_balance_sheet_tag_is_not_an_instant(self):
        db = self.mcd([fig(ASSETS, "fy", "500")])
        self.assert_status(self.year(db, "total_assets"), status("total_assets", "no tag found"))

    def test_an_instant_fact_under_a_duration_metrics_tag_is_not_served(self):
        db = self.mcd([fig(OI, "end", "500")])
        self.assert_status(self.year(db, "operating_income"), status("operating_income", "no tag found"))

    def test_duration_metrics_still_take_comparatives_from_a_later_report(self):
        # F2 is unchanged for durations: the prior year in a later report is eligible.
        for metric, tag in (("operating_income", OI), ("net_income", NI), ("operating_cash_flow", OCF),
                            ("depreciation_amortization", DDA)):
            with self.subTest(metric=metric):
                db = self.mcd([fig(tag, "fy", "200"), fig(tag, "py", "100")])
                items = facts.get_facts(db, ["MCD"], metric, "year", None, ["10-K"])
                self.assertEqual([(item["period_start"], item["period_end"], item["value"]) for item in items],
                                 [("2024-01-01", "2024-12-31", "100"), ("2025-01-01", "2025-12-31", "200")])

    def test_instant_items_are_ordered_by_ticker_then_date_with_the_frozen_key_set(self):
        specs = [
            spec(MCD_K24, "MCD", [fig(ASSETS, "pend", "400")], filed="2025-02-25", period_end="2024-12-31"),
            spec(MCD_K25, "MCD", [fig(ASSETS, "end", "500"), fig(ASSETS, "pend", "400")]),
            spec(MSFT_K, "MSFT", [fig(ASSETS, "end", "900", unit="U_MS_USD")], filed="2026-01-30"),
        ]
        db = self.db(specs)
        items = facts.get_facts(db, ["MSFT", "MCD"], "total_assets", "year", None, ["10-K"])
        self.assertEqual([(item["ticker"], item["period_end"], item["value"]) for item in items],
                         [("MCD", "2024-12-31", "400"), ("MCD", "2025-12-31", "500"),
                          ("MSFT", "2025-12-31", "900")])
        for item in items:
            self.assertEqual(set(item), EVIDENCE_KEYS)
            self.assertEqual((item["kind"], item["metric"], item["span"], item["unit"], item["rule"],
                              item["period_start"]), ("evidence", "total_assets", "year", "USD", "first", None))
        asked = facts.get_facts(db, ["MSFT", "MCD"], "total_assets", "year", "2024-12-31", ["10-K"])
        self.assertEqual(asked[0]["value"], "400")
        self.assertEqual(asked[1], status("total_assets", "no tag found", ticker="MSFT", end="2024-12-31"))


class QueryBoundTests(unittest.TestCase):
    """The tool's query deadline is five seconds (tools.py). Two things must stay far inside it.

    design-v1-s4.md finding 6 and A3.3: unbounded, a balance-sheet query took 4 to 5 seconds on
    the corpus store; bounded to the scoped companies' own report dates it took 0.01 s.
    design-v1-s4b.md C8: the label check reads a fact's figures, its row, the rows above it and
    the head of its table by primary key, and adds milliseconds.

    The work of a call is counted in SQLite's own instructions, so no clock is read. It must not
    grow with rows the call has no business reading. The store is written row by row, with the
    schema of store.create_schema and named columns, because the growth needs thousands of rows."""

    OWN = [("0000000001-23-000001", "2023-06-27"), ("0000000001-24-000001", "2024-06-25"),
           ("0000000001-25-000001", "2025-06-24")]
    OTHERS = [(f"{company:010d}-25-000001", f"N{company:02d}", f"2025-{1 + company % 12:02d}-{company:02d}")
              for company in range(2, 22)]

    def build(self, path, noise_facts=0, noise_rows=0):
        usd = canonical([[ISO4217, "USD"]]).decode("utf-8")
        with closing(sqlite3.connect(path)) as db, db:
            store.create_schema(db)
            counter = iter(range(1, 10 ** 9))
            ordinals = {}

            def filing(accession, ticker, period_end):
                db.execute(
                    "INSERT INTO filing (accession, ticker, form, filed, period_end, is_amendment, sec_url, "
                    "page_sha256, extraction_sha256) VALUES (?, ?, '10-K', ?, ?, 0, NULL, ?, ?)",
                    (accession, ticker, period_end, period_end, "0" * 64, "0" * 64))
                db.execute("INSERT INTO unit (accession, unit_id, numerator, denominator, label, conflict) "
                           "VALUES (?, 'usd', ?, '[]', 'USD', 0)", (accession, usd))

            def statement(accession, block, title):
                # The title is the prose block just before the table.
                db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'prose', ?)",
                           (accession, block - 1, title))
                db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, ?, 'table', NULL)",
                           (accession, block))

            def fact(accession, name, start, end, value, members="[]", printed=None):
                """A fact; `printed` is (block, row, label) for a figure in a labelled table row."""
                fact_id = f"F-{next(counter):016x}"
                span = "instant" if start is None else "year"
                db.execute(
                    "INSERT INTO fact (fact_id, accession, name, numerator, denominator, unit_label, period_start, "
                    "period_end, span, members, value, conflict) VALUES (?, ?, ?, ?, '[]', 'USD', ?, ?, ?, ?, ?, 0)",
                    (fact_id, accession, name, usd, start, end, span, members, value))
                if printed is not None:
                    block, table_row, label = printed
                    ordinal = ordinals[accession] = ordinals.get(accession, -1) + 1
                    db.execute("INSERT INTO row (accession, block, row) VALUES (?, ?, ?)", (accession, block, table_row))
                    db.execute("INSERT INTO cell (accession, block, row, position, colspan, rowspan, text) "
                               "VALUES (?, ?, ?, 0, 1, 1, ?)", (accession, block, table_row, label))
                    db.execute("INSERT INTO cell (accession, block, row, position, colspan, rowspan, text) "
                               "VALUES (?, ?, ?, 1, 1, 1, ?)", (accession, block, table_row, value))
                    db.execute(
                        "INSERT INTO figure (accession, ordinal, block, row, position, list_position, name, unit_id, "
                        "visible, value, skip, period_start, period_end, members) "
                        "VALUES (?, ?, ?, ?, 1, 0, ?, 'usd', 1, ?, NULL, ?, ?, ?)",
                        (accession, ordinal, block, table_row, name, value, start, end, members))
                    db.execute("INSERT INTO fact_figure (fact_id, ordinal) VALUES (?, ?)", (fact_id, ordinal))

            for index, (accession, period_end) in enumerate(self.OWN):
                filing(accession, "AAA", period_end)
                statement(accession, 1, INCOME_TITLE)
                statement(accession, 3, BALANCE_TITLE)
                start = f"{int(period_end[:4]) - 1}{period_end[4:]}"
                fact(accession, REVENUES, start, period_end, str(900 + index), printed=(1, 0, "Total revenues"))
                fact(accession, OI, start, period_end, str(300 + index), printed=(1, 1, "Operating income"))
                fact(accession, ASSETS, None, period_end, str(100 + index), printed=(3, 0, "Total assets"))
            for accession, ticker, period_end in self.OTHERS:
                filing(accession, ticker, period_end)
                statement(accession, 1, NOTE_TITLE)

            # Balance-sheet facts the call must never visit. Half sit in this company's own
            # reports on other days (comparatives, and rows of a statement of equity, which
            # carry members). Half sit in other companies' reports ON THOSE COMPANIES' OWN
            # REPORT DATES, with members: a query bounded by every company's report dates, and
            # not by the scoped companies', has to walk them.
            for index in range(noise_facts):
                member = canonical([["http://example.test/taxonomy", "Axis",
                                     "http://example.test/taxonomy", f"M{index}"]]).decode("utf-8")
                if index % 2:
                    accession, _, period_end = self.OTHERS[index % len(self.OTHERS)]
                    fact(accession, ASSETS, None, period_end, str(index), members=member)
                else:
                    day = f"20{10 + index % 9:02d}-{1 + index % 12:02d}-{1 + index % 27:02d}"
                    fact(self.OWN[index % 3][0], ASSETS, None, day, str(index), member if index % 4 else "[]")
            # Printed rows the label check must never visit: other companies' tables, under
            # tags that are no candidate of the metrics asked.
            for index in range(noise_rows):
                accession, _, period_end = self.OTHERS[index % len(self.OTHERS)]
                fact(accession, G + "CostOfRevenue", None, f"20{10 + index % 9:02d}-01-{1 + index % 27:02d}",
                     str(index), printed=(1, index, "Cost of sales"))
        return path

    def work(self, metric, period_end, **noise):
        with tempfile.TemporaryDirectory() as folder:
            db = store.open_store(self.build(Path(folder) / "store.sqlite", **noise))
            try:
                steps = [0]

                def count():
                    steps[0] += 1
                    return 0

                db.set_progress_handler(count, 10)
                items = facts.get_facts(db, ["AAA"], metric, "year", period_end, ["10-K"])
                db.set_progress_handler(None, 0)
                return steps[0], items
            finally:
                db.close()

    def test_the_answers_are_right_on_the_crowded_store(self):
        expected = {"total_assets": 100, "operating_income": 300, "revenue": 900}
        for metric, first in expected.items():
            with self.subTest(metric=metric):
                _, items = self.work(metric, None, noise_facts=600, noise_rows=600)
                self.assertEqual([(item["kind"], item["period_end"], item["value"], item["accession"])
                                  for item in items],
                                 [("evidence", period_end, str(first + index), accession)
                                  for index, (accession, period_end) in enumerate(self.OWN)])
                _, items = self.work(metric, "2024-06-25", noise_facts=600, noise_rows=600)
                self.assertEqual([(item["kind"], item["period_end"], item["value"]) for item in items],
                                 [("evidence", "2024-06-25", str(first + 1))])

    def test_a_balance_sheet_query_does_not_grow_with_facts_dated_on_other_days(self):
        for period_end in (None, "2024-06-25"):
            with self.subTest(period_end=period_end):
                small, items = self.work("total_assets", period_end, noise_facts=300)
                large, more = self.work("total_assets", period_end, noise_facts=12000)
                # A build that finds nothing does no work either: the answer is checked too.
                self.assertEqual(items, more)
                self.assertEqual([item["value"] for item in items],
                                 ["100", "101", "102"] if period_end is None else ["101"])
                # Forty times the rows. A scan of the tag's instants grows about forty-fold.
                self.assertLess(large, small * 2 + 200, (small, large))

    def test_the_label_check_does_not_grow_with_what_other_filings_print(self):
        for metric in ("operating_income", "revenue", "total_assets"):
            for period_end in (None, "2024-06-25"):
                with self.subTest(metric=metric, period_end=period_end):
                    small, items = self.work(metric, period_end, noise_rows=300)
                    large, more = self.work(metric, period_end, noise_rows=12000)
                    self.assertEqual(items, more)
                    self.assertEqual([item["kind"] for item in items],
                                     ["evidence"] * (3 if period_end is None else 1))
                    self.assertLess(large, small * 2 + 200, (small, large))


# --------------------------------------------------------------------------------------------
# H2, H7, H8: a status that names the cause
# --------------------------------------------------------------------------------------------

def conflict(tag, context):
    """Two different values for one tag and period: the store marks the fact a conflict."""
    return fig(tag, context, "120") + fig(tag, context, "121")


class StatusCauseTests(S4Case):
    """H2: every metric states that something is missing and what it is. H7: the four older
    strings and their order. H8: revenue too. H11: a fact in another unit that is also in
    conflict is `conflict`. The three statuses of design-v1-s4b.md are in RefusalStatusTests."""

    # metric, a candidate tag, the context of its period, whether `positive` is set
    METRICS = [
        ("revenue", REVENUES, "fy", False),
        ("operating_income", OI, "fy", False),
        ("net_income", PL, "fy", False),
        ("operating_cash_flow", OCF, "fy", False),
        ("capex", CAPEX, "fy", False),
        ("income_tax", G + "IncomeTaxExpenseBenefit", "fy", False),
        ("depreciation_amortization", DA, "fy", True),
        ("interest_expense", IE2, "fy", True),
        ("stock_compensation", SBC, "fy", True),
        ("cash", CASH2, "end", False),
        ("total_assets", ASSETS, "end", False),
        ("equity", EQUITY2, "end", False),
    ]

    def test_no_tag_found_when_the_filing_has_nothing_for_the_metric(self):
        db = self.mcd([fig(G + "CostOfRevenue", "fy", "5")])
        for metric, _, _, _ in self.METRICS:
            with self.subTest(metric=metric):
                self.assert_status(self.year(db, metric), status(metric, "no tag found"))

    def test_no_tag_found_when_the_line_is_tagged_only_with_members(self):
        for metric, tag, context, _ in self.METRICS:
            with self.subTest(metric=metric):
                db = self.mcd([fig(tag, context + "_member", "120")])
                self.assert_status(self.year(db, metric), status(metric, "no tag found"))

    def test_conflict_when_the_filing_gives_two_values_for_the_tag_and_period(self):
        for metric, tag, context, _ in self.METRICS:
            with self.subTest(metric=metric):
                db = self.mcd([conflict(tag, context)])
                self.assert_status(self.year(db, metric), status(metric, "conflict"))

    def test_wrong_unit_when_the_tag_is_there_in_another_unit(self):
        for metric, tag, context, _ in self.METRICS:
            for unit in ("customUSD", "USD_per_share"):
                with self.subTest(metric=metric, unit=unit):
                    db = self.mcd([fig(tag, context, "120", unit=unit)])
                    self.assert_status(self.year(db, metric), status(metric, "wrong unit"))

    def test_wrong_unit_for_another_iso_currency(self):
        # A figure in euros is not a figure in dollars, though both are ISO 4217 currencies.
        for metric, tag, context, _ in self.METRICS:
            with self.subTest(metric=metric):
                db = self.mcd([fig(tag, context, "120", unit="eur")])
                self.assert_status(self.year(db, metric), status(metric, "wrong unit"))

    def test_a_fact_in_another_unit_that_is_also_in_conflict_is_a_conflict(self):
        """H11, by the precedence of H7."""
        for metric, tag, context, _ in self.METRICS:
            for unit in ("customUSD", "eur", "USD_per_share"):
                with self.subTest(metric=metric, unit=unit):
                    db = self.mcd([fig(tag, context, "120", unit=unit) + fig(tag, context, "121", unit=unit)])
                    self.assert_status(self.year(db, metric), status(metric, "conflict"))

    def test_wrong_sign_only_for_metrics_that_must_be_positive(self):
        for metric, tag, context, positive in self.METRICS:
            with self.subTest(metric=metric):
                items = self.year(self.mcd([fig(tag, context, "120", negative=True)]), metric)
                if positive:
                    self.assert_status(items, status(metric, "wrong sign"))
                else:
                    self.assert_value(items, tag, "-120")

    def test_every_status_has_the_frozen_key_set_and_the_asked_span_and_date(self):
        quarterly = spec(MCD_Q2, "MCD", [conflict(OI, "q2"), fig(ASSETS, "q2end", "5", unit="customUSD"),
                                         fig(IE, "q2", "7", negative=True)],
                         form="10-Q", filed="2025-08-05", period_end="2025-06-30")
        db = self.db([quarterly])
        for metric, cause in (("operating_income", "conflict"), ("total_assets", "wrong unit"),
                              ("interest_expense", "wrong sign"), ("net_income", "no tag found")):
            with self.subTest(metric=metric):
                items = facts.get_facts(db, ["MCD"], metric, "quarter", "2025-06-30", ["10-Q"])
                self.assertEqual(items, [{"kind": "status", "status": cause, "ticker": "MCD",
                                          "metric": metric, "span": "quarter", "period_end": "2025-06-30"}])
                self.assertEqual(set(items[0]), STATUS_KEYS)

    # H7: conflict, then wrong sign, then wrong unit, then no tag found.

    def test_the_first_cause_in_order_is_reported_when_several_hold_in_one_filing(self):
        causes = {
            "conflict": conflict(DDA, "fy"),
            "wrong sign": fig(DA, "fy", "37", negative=True),
            "wrong unit": fig(DAA, "fy", "5", unit="customUSD"),
            "no tag found": fig(MSFT_DA, "fy_member", "9"),
        }
        combinations = [
            (("conflict", "wrong sign", "wrong unit", "no tag found"), "conflict"),
            (("conflict", "wrong sign"), "conflict"),
            (("conflict", "wrong unit"), "conflict"),
            (("conflict", "no tag found"), "conflict"),
            (("wrong sign", "wrong unit", "no tag found"), "wrong sign"),
            (("wrong sign", "wrong unit"), "wrong sign"),
            (("wrong sign", "no tag found"), "wrong sign"),
            (("wrong unit", "no tag found"), "wrong unit"),
        ]
        for present, expected in combinations:
            for order in (1, -1):
                with self.subTest(present=present, page_order=order):
                    db = self.mcd([causes[name] for name in present][::order])
                    self.assert_status(self.year(db, "depreciation_amortization"),
                                       status("depreciation_amortization", expected))

    def test_the_order_does_not_depend_on_which_candidate_carries_which_cause(self):
        # The same three causes, each moved to another candidate tag.
        db = self.mcd([conflict(DAA, "fy"), fig(DDA, "fy", "5", unit="customUSD"),
                       fig(MSFT_DA, "fy", "37", negative=True)])
        self.assert_status(self.year(db, "depreciation_amortization"),
                           status("depreciation_amortization", "conflict"))
        db = self.mcd([fig(DDA, "fy", "5", unit="customUSD"), fig(MSFT_DA, "fy", "37", negative=True)])
        self.assert_status(self.year(db, "depreciation_amortization"),
                           status("depreciation_amortization", "wrong sign"))

    def test_the_first_cause_in_order_is_reported_when_they_are_in_different_filings(self):
        figures = {"conflict": conflict(IE, "fy"), "wrong sign": fig(IE, "fy", "37", negative=True),
                   "wrong unit": fig(IE, "fy", "5", unit="customUSD")}
        pairs = [("conflict", "wrong sign"), ("conflict", "wrong unit"), ("wrong sign", "wrong unit")]
        for winner, loser in pairs:
            for earlier, later in ((winner, loser), (loser, winner)):
                with self.subTest(earlier=earlier, later=later):
                    db = self.db([
                        spec(MCD_K25, "MCD", [figures[earlier]]),
                        spec(MCD_K26, "MCD", [figures[later]], filed="2027-02-23", period_end="2026-12-31"),
                    ])
                    self.assert_status(self.year(db, "interest_expense"), status("interest_expense", winner))

    def test_for_a_metric_without_positive_the_order_is_conflict_then_wrong_unit(self):
        for metric, first, second, context in (("net_income", NI, PL, "fy"), ("revenue", REVENUES,
                                               G + "RevenuesNetOfInterestExpense", "fy"),
                                               ("cash", CASH, CASH3, "end")):
            for conflict_tag, unit_tag in ((first, second), (second, first)):
                with self.subTest(metric=metric, conflict_tag=conflict_tag):
                    db = self.mcd([fig(unit_tag, context, "5", unit="USD_per_share"),
                                   conflict(conflict_tag, context)])
                    self.assert_status(self.year(db, metric), status(metric, "conflict"))

    # A cause is a cause only for the company, period, span and forms that were asked.

    def test_a_cause_in_another_period_span_form_or_company_is_not_reported(self):
        annual = spec(MCD_K25, "MCD", [
            conflict(OI, "py"),                                   # another year
            conflict(OI, "h1"),                                   # another span
            fig(OI, "ny", "5", unit="customUSD"),                 # another year
            fig(IE, "py", "37", negative=True),                   # another year
            conflict(ASSETS, "pend"),                             # not this report's own date
            fig(EQUITY, "day_before", "5", unit="customUSD"),     # not this report's own date
        ])
        quarterly = spec(MCD_Q2, "MCD", [conflict(OI, "fy"), conflict(ASSETS, "end"),
                                         fig(IE, "fy", "37", negative=True)],
                         form="10-Q", filed="2025-08-05", period_end="2025-06-30")
        other = spec(MSFT_K, "MSFT", [conflict(OI, "fy"), conflict(ASSETS, "end"),
                                      fig(IE, "fy", "37", negative=True), fig(EQUITY, "end", "5", unit="customUSD")],
                     filed="2026-01-30")
        db = self.db([annual, quarterly, other])
        for metric in ("operating_income", "interest_expense", "total_assets", "equity"):
            with self.subTest(metric=metric):
                self.assert_status(self.year(db, metric), status(metric, "no tag found"))
        # The other company's causes are its own.
        both = facts.get_facts(db, ["MSFT", "MCD"], "operating_income", "year", "2025-12-31", ["10-K"])
        self.assertEqual(both, [status("operating_income", "no tag found"),
                                status("operating_income", "conflict", ticker="MSFT")])
        # And the quarterly report's causes are reported once its form is in scope.
        self.assert_status(self.year(db, "operating_income", forms=("10-K", "10-Q")),
                           status("operating_income", "conflict"))
        self.assert_status(self.year(db, "interest_expense", forms=("10-Q",)),
                           status("interest_expense", "wrong sign"))

    def test_a_conflict_in_an_annual_report_is_not_a_cause_for_a_quarter_end_balance(self):
        annual = spec(MCD_K25, "MCD", [conflict(ASSETS, "end")])
        db = self.db([annual])
        self.assert_status(self.year(db, "total_assets", span="quarter", forms=("10-K", "10-Q")),
                           status("total_assets", "no tag found", span="quarter"))
        self.assert_status(self.year(db, "total_assets", forms=("10-K", "10-Q")),
                           status("total_assets", "conflict"))

    def test_a_value_in_any_filing_is_served_whatever_is_wrong_in_another(self):
        bad = [conflict(OI, "fy"), fig(OI, "fy", "5", unit="customUSD")]
        for bad_figure in bad:
            for bad_first in (True, False):
                with self.subTest(bad=bad_figure[:60], bad_first=bad_first):
                    good = spec(MCD_K26 if bad_first else MCD_K25, "MCD", [fig(OI, "fy", "12393")],
                                filed="2027-02-23" if bad_first else "2026-02-24",
                                period_end="2026-12-31" if bad_first else "2025-12-31")
                    wrong = spec(MCD_K25 if bad_first else MCD_K26, "MCD", [bad_figure],
                                 filed="2026-02-24" if bad_first else "2027-02-23",
                                 period_end="2025-12-31" if bad_first else "2026-12-31")
                    items = self.year(self.db([good, wrong]), "operating_income")
                    self.assert_value(items, OI, "12393")
                    self.assertEqual(items[0]["restated_in"], [])

    def test_a_lower_candidate_is_served_beside_a_candidate_in_conflict(self):
        # A5, accepted for today: thirteen annual periods fall through a conflicting tag to a
        # lower candidate; the item's `tag` says which was used. (FA10 is LATER.)
        cases = [("cash", CASH, CASH2, "end"), ("net_income", NI, PL, "fy"),
                 ("depreciation_amortization", DDA, DAA, "fy")]
        for metric, preferred, lower, context in cases:
            with self.subTest(metric=metric):
                db = self.mcd([conflict(preferred, context), fig(lower, context, "88")])
                self.assert_value(self.year(db, metric), lower, "88")

    def test_statuses_are_given_per_company_in_ticker_order(self):
        specs = [
            spec(MCD_K25, "MCD", [conflict(OI, "fy")]),
            spec(MSFT_K, "MSFT", [fig(OI, "fy", "155,237", scale=6, unit="U_MS_USD")], filed="2026-01-30"),
            spec(TXT_K22, "TXT", [fig(OI, "fy", "5", unit="customUSD")], filed="2026-02-10"),
            spec("0000019617-26-000010", "JPM", [fig(NI, "fy", "57,048", scale=6)], filed="2026-02-13"),
        ]
        db = self.db(specs)
        items = facts.get_facts(db, ["TXT", "MSFT", "JPM", "MCD"], "operating_income", "year",
                                "2025-12-31", ["10-K"])
        self.assertEqual([item["ticker"] for item in items], ["JPM", "MCD", "MSFT", "TXT"])
        self.assertEqual(items[0], status("operating_income", "no tag found", ticker="JPM"))
        self.assertEqual(items[1], status("operating_income", "conflict"))
        self.assertEqual((items[2]["kind"], items[2]["value"]), ("evidence", "155237000000"))
        self.assertEqual(items[3], status("operating_income", "wrong unit", ticker="TXT"))

    def test_revenue_names_the_cause_too(self):
        """H8. The two revised subtests of test_facts.py say the same on their own fixtures."""
        cases = [
            ("conflict", dict(values=("120", "121"), prior_values=(), hidden=False)),
            ("wrong unit", dict(unit_id="customUSD", prior_values=(), hidden=False)),
            ("wrong unit", dict(unit_id="USD_per_share", prior_values=(), hidden=False)),
            ("no tag found", dict(name=G + "CostOfRevenue", prior_values=(), hidden=False)),
        ]
        for cause, options in cases:
            with self.subTest(cause=cause, options=sorted(options)):
                db = self.db([make_filing(ACC1, **options)])
                self.assertEqual(facts.get_facts(db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"]),
                                 [status("revenue", cause, ticker="NVDA", end="2026-01-25")])

    def test_with_no_date_asked_a_period_without_a_pick_has_no_item(self):
        # design-v1-s1.md 3.4, unchanged: a status item is given only when `period_end` was
        # given. (The frozen suite pins this for revenue with a wrong-unit fact.)
        db = self.mcd([conflict(OI, "fy"), fig(NI, "fy", "5", unit="customUSD"),
                       fig(IE, "fy", "37", negative=True), conflict(ASSETS, "end"),
                       fig(CASH, "end", "5", unit="USD_per_share"), fig(OCF, "py", "9")])
        for metric in ("operating_income", "net_income", "interest_expense", "total_assets", "cash",
                       "revenue"):
            with self.subTest(metric=metric):
                self.assertEqual(facts.get_facts(db, ["MCD"], metric, "year", None, ["10-K"]), [])
        items = facts.get_facts(db, ["MCD"], "operating_cash_flow", "year", None, ["10-K"])
        self.assertEqual([(item["kind"], item["period_end"], item["value"]) for item in items],
                         [("evidence", "2024-12-31", "9")])

    def test_a_date_no_report_covers_is_no_tag_found_for_every_metric(self):
        """The s1 case C, for the new metrics: a period the store does not hold."""
        db = self.mcd([fig(OI, "fy", "1"), fig(ASSETS, "end", "2"), conflict(DDA, "fy")])
        for metric, _, _, _ in self.METRICS:
            with self.subTest(metric=metric):
                self.assert_status(self.year(db, metric, end="2015-12-31"),
                                   status(metric, "no tag found", end="2015-12-31"))


# --------------------------------------------------------------------------------------------
# Finding 7, A5 and H13: a cash-flow metric by quarter
# --------------------------------------------------------------------------------------------

class AnnualOnlyTests(S4Case):
    """Cash-flow lines in a 10-Q are year to date (finding 7). H13 and H15 (with FA7): a metric marked
    `annual_only` (operating cash flow, capital expenditure, depreciation and amortisation)
    returns `not available by quarter` when asked by quarter with a date. It never returns the
    six- or nine-month figure, and no longer the first quarter's three months either."""

    ANNUAL_ONLY = [("operating_cash_flow", OCF), ("capex", CAPEX), ("depreciation_amortization", DDA)]

    def quarterly(self, figures, period_end="2025-06-30", accession=MCD_Q2, filed="2025-08-05"):
        return spec(accession, "MCD", figures, form="10-Q", filed=filed, period_end=period_end,
                    title=CASH_FLOW_TITLE)

    def test_asked_by_quarter_with_a_date_the_status_says_so_whatever_the_filing_holds(self):
        holdings = {"a six-month figure": ("h1", "2025-06-30"), "a nine-month figure": ("m9", "2025-09-30"),
                    "a three-month figure": ("q1", "2025-03-31"), "the second quarter alone": ("q2", "2025-06-30")}
        for metric, tag in self.ANNUAL_ONLY:
            for name, (context, end) in holdings.items():
                with self.subTest(metric=metric, holding=name):
                    db = self.db([self.quarterly([fig(tag, context, "4,321", scale=6)], period_end=end)])
                    self.assert_status(facts.get_facts(db, ["MCD"], metric, "quarter", end, ["10-Q"]),
                                       status(metric, BY_QUARTER, span="quarter", end=end))
            with self.subTest(metric=metric, holding="nothing"):
                db = self.db([self.quarterly([fig(NI, "q2", "1")])])
                self.assert_status(facts.get_facts(db, ["MCD"], metric, "quarter", "2025-06-30", ["10-Q"]),
                                   status(metric, BY_QUARTER, span="quarter", end="2025-06-30"))

    def test_it_comes_before_every_other_cause(self):
        figures = {
            "a refused label": ("Depreciation, amortization and impairment", fig(DDA, "q2", "5")),
            "a conflict": conflict(DDA, "q2"),
            "a wrong sign": fig(DDA, "q2", "5", negative=True),
            "a wrong unit": fig(DDA, "q2", "5", unit="customUSD"),
        }
        for name, figure in figures.items():
            with self.subTest(beside=name):
                db = self.db([self.quarterly([figure])])
                self.assert_status(
                    facts.get_facts(db, ["MCD"], "depreciation_amortization", "quarter", "2025-06-30", ["10-Q"]),
                    status("depreciation_amortization", BY_QUARTER, span="quarter", end="2025-06-30"))

    def test_asked_by_quarter_with_no_date_there_is_no_item(self):
        # H11: a call with no date keeps the earlier rule, no status item.
        for metric, tag in self.ANNUAL_ONLY:
            with self.subTest(metric=metric):
                db = self.db([self.quarterly([fig(tag, "q1", "2,000", scale=6)], period_end="2025-03-31",
                                             accession="0000063908-25-000030", filed="2025-05-06"),
                              self.quarterly([fig(tag, "h1", "4,321", scale=6), fig(tag, "q2", "2,321", scale=6)])])
                self.assertEqual(facts.get_facts(db, ["MCD"], metric, "quarter", None, ["10-Q"]), [])
                self.assertEqual(facts.get_facts(db, ["MCD"], metric, "quarter", None, ["10-K", "10-Q"]), [])

    def test_one_status_per_company_asked_in_ticker_order(self):
        db = self.db([self.quarterly([fig(OCF, "h1", "4,321", scale=6)]),
                      spec(MSFT_K, "MSFT", [fig(NI, "q2", "1")], form="10-Q", filed="2025-07-30",
                           period_end="2025-06-30")])
        self.assertEqual(
            facts.get_facts(db, ["MSFT", "MCD"], "operating_cash_flow", "quarter", "2025-06-30", ["10-Q"]),
            [status("operating_cash_flow", BY_QUARTER, span="quarter", end="2025-06-30"),
             status("operating_cash_flow", BY_QUARTER, ticker="MSFT", span="quarter", end="2025-06-30")])

    def test_by_year_they_are_served_as_any_metric_is(self):
        for metric, tag in self.ANNUAL_ONLY:
            with self.subTest(metric=metric):
                db = self.db([self.quarterly([fig(tag, "h1", "4,321", scale=6)]),
                              spec(MCD_K25, "MCD", [fig(tag, "fy", "9,876", scale=6)], title=CASH_FLOW_TITLE)])
                self.assert_value(self.year(db, metric, forms=("10-K", "10-Q")), tag, "9876000000")
                # A year-to-date figure is not a year either: asked by year at the quarter's
                # end, the cause is that no fact of that span is there.
                self.assert_status(self.year(db, metric, end="2025-06-30", forms=("10-K", "10-Q")),
                                   status(metric, "no tag found", end="2025-06-30"))
                self.assert_status(
                    facts.get_facts(db, ["MCD"], metric, "quarter", "2025-12-31", ["10-K", "10-Q"]),
                    status(metric, BY_QUARTER, span="quarter"))

    def test_metrics_not_marked_are_served_by_quarter_and_never_as_a_year_to_date_figure(self):
        # An income-statement line: the 10-Q tags the quarter and the half year; the quarter
        # is served and the half year is not.
        db = self.db([spec(MCD_Q2, "MCD", [fig(OI, "q2", "3,000", scale=6), fig(OI, "h1", "5,900", scale=6),
                                           fig(NI, "h1", "4,100", scale=6), fig(SBC, "h1", "80", scale=6)],
                           form="10-Q", filed="2025-08-05", period_end="2025-06-30")])
        items = facts.get_facts(db, ["MCD"], "operating_income", "quarter", "2025-06-30", ["10-Q"])
        self.assertEqual([(item["period_start"], item["value"]) for item in items], [("2025-04-01", "3000000000")])
        # Only the half year is tagged: a status, and the cause is the missing three-month fact.
        for metric in ("net_income", "stock_compensation"):
            with self.subTest(metric=metric):
                self.assert_status(facts.get_facts(db, ["MCD"], metric, "quarter", "2025-06-30", ["10-Q"]),
                                   status(metric, "no tag found", span="quarter", end="2025-06-30"))
                self.assertEqual(facts.get_facts(db, ["MCD"], metric, "quarter", None, ["10-Q"]), [])

    def test_the_flag_decides_and_not_the_metrics_name(self):
        """With definitions the shipped file does not hold (`facts.load_metrics` replaced)."""
        specs = [spec(MCD_Q2, "MCD", [fig(OI, "q2", "3,000", scale=6), fig(CAPEX, "q2", "700", scale=6)],
                      form="10-Q", filed="2025-08-05", period_end="2025-06-30")]
        db = self.db(specs)
        self.with_metrics({"operating_income": {"annual_only": True}, "capex": {"annual_only": False}})
        self.assert_status(facts.get_facts(db, ["MCD"], "operating_income", "quarter", "2025-06-30", ["10-Q"]),
                           status("operating_income", BY_QUARTER, span="quarter", end="2025-06-30"))
        self.assert_value(facts.get_facts(db, ["MCD"], "capex", "quarter", "2025-06-30", ["10-Q"]),
                          CAPEX, "700000000")


# --------------------------------------------------------------------------------------------
# The traps the design records
# --------------------------------------------------------------------------------------------

class CompanyTagTests(S4Case):
    """F8 and A2: Microsoft's depreciation is under its own tag and its unit ids are its own.
    Company tags are listed one by one, never matched by pattern."""

    METRIC = "depreciation_amortization"

    def test_microsoft_is_read_from_its_own_tag_with_its_own_unit_id(self):
        db = self.db([spec(MSFT_K, "MSFT", [fig(MSFT_DA, "fy", "38,534", scale=6, unit="U_MS_USD")],
                           filed="2026-07-30")])
        self.assertEqual(self.year(db, self.METRIC, ticker="MSFT"), [{
            "kind": "evidence", "handle": fact_id(MSFT_K, MSFT_DA, "2025-01-01", "2025-12-31"),
            "ticker": "MSFT", "metric": "depreciation_amortization", "span": "year",
            "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "38534000000", "tag": MSFT_DA, "rule": "largest",
            "accession": MSFT_K, "filed": "2026-07-30", "restated_in": [],
        }])

    def test_each_of_the_four_listed_company_tags_is_read(self):
        for prefix in ("msft", "acn", "csco", "cinf"):
            with self.subTest(prefix=prefix):
                tag = f"{prefix}:DepreciationAmortizationAndOther"
                db = self.mcd([fig(tag, "fy", "88")])
                self.assert_value(self.year(db, self.METRIC), tag, "88")

    def test_a_company_tag_that_is_not_listed_is_not_read_however_alike_its_name(self):
        unlisted = ["orcl:DepreciationAmortizationAndOther", "us-gaap:DepreciationAmortizationAndOther",
                    "msft:DepreciationAndAmortizationAndOther", "msft:DepreciationAmortizationAndOtherNet",
                    "msft:DepreciationAmortization", "orcl:DepreciationAndAmortization",
                    "orcl:DepreciationDepletionAndAmortization"]
        for tag in unlisted:
            with self.subTest(tag=tag):
                db = self.mcd([fig(tag, "fy", "88")])
                self.assert_status(self.year(db, self.METRIC), status(self.METRIC, "no tag found"))
                # And it does not compete with a listed total beside it.
                db = self.mcd([fig(tag, "fy", "8800"), fig(DDA, "fy", "88")])
                self.assert_value(self.year(db, self.METRIC), DDA, "88")

    def test_a_company_tag_competes_by_value_like_any_other_candidate(self):
        db = self.mcd([fig(MSFT_DA, "fy", "38534"), fig(DDA, "fy", "100")])
        self.assert_value(self.year(db, self.METRIC), MSFT_DA, "38534")
        db = self.mcd([fig(MSFT_DA, "fy", "100"), fig(DDA, "fy", "38534")])
        self.assert_value(self.year(db, self.METRIC), DDA, "38534")


class TwoYearsInOneCalendarYearTests(S4Case):
    """Part D: seven companies have two fiscal years ending in one calendar year (Textron's
    ended 2022-01-01 and 2022-12-31). A period is its dates, never a year's name."""

    def store_(self):
        return self.db([
            spec(TXT_K21, "TXT", [fig(OI, "t21", "1,100", scale=6), fig(DDA, "t21", "380", scale=6),
                                  fig(ASSETS, "t21end", "15,827", scale=6)],
                 filed="2022-02-17", period_end="2022-01-01"),
            spec(TXT_K22, "TXT", [fig(OI, "t22", "1,200", scale=6), fig(OI, "t21", "1,100", scale=6),
                                  fig(DDA, "t22", "397", scale=6), fig(ASSETS, "t22end", "16,293", scale=6),
                                  fig(ASSETS, "t21end", "15,827", scale=6)],
                 filed="2023-02-16", period_end="2022-12-31"),
        ])

    def test_both_years_are_returned_each_with_its_own_dates(self):
        db = self.store_()
        expected = {
            "operating_income": [("2021-01-03", "2022-01-01", "1100000000", TXT_K21),
                                 ("2022-01-02", "2022-12-31", "1200000000", TXT_K22)],
            "depreciation_amortization": [("2021-01-03", "2022-01-01", "380000000", TXT_K21),
                                          ("2022-01-02", "2022-12-31", "397000000", TXT_K22)],
            "total_assets": [(None, "2022-01-01", "15827000000", TXT_K21),
                             (None, "2022-12-31", "16293000000", TXT_K22)],
        }
        for metric, rows in expected.items():
            with self.subTest(metric=metric):
                items = facts.get_facts(db, ["TXT"], metric, "year", None, ["10-K"])
                self.assertEqual([(item["period_start"], item["period_end"], item["value"], item["accession"])
                                  for item in items], rows)
                self.assertEqual([item["restated_in"] for item in items], [[], []])

    def test_each_date_asked_returns_its_own_year_and_no_other_date_in_2022_returns_either(self):
        db = self.store_()
        for metric, first, second in (("operating_income", "1100000000", "1200000000"),
                                      ("total_assets", "15827000000", "16293000000")):
            with self.subTest(metric=metric):
                for end, value in (("2022-01-01", first), ("2022-12-31", second)):
                    items = facts.get_facts(db, ["TXT"], metric, "year", end, ["10-K"])
                    self.assertEqual([(item["period_end"], item["value"]) for item in items], [(end, value)])
                for end in ("2022-06-30", "2021-12-31", "2022-01-02", "2022-12-30", "2023-01-01"):
                    self.assertEqual(facts.get_facts(db, ["TXT"], metric, "year", end, ["10-K"]),
                                     [status(metric, "no tag found", ticker="TXT", end=end)])


# --------------------------------------------------------------------------------------------
# FA12: load_metrics and the four keys of the label rule
# --------------------------------------------------------------------------------------------

class LoadMetricsMeaningTests(unittest.TestCase):
    """design-v1-s4b.md C2 and FA12. All four keys are optional; each fault is a `ValueError`
    naming the metric and the key."""

    BASE = {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [OI]}
    LABEL = {"accept": [r"\boperating income\b"], "reject": [r"\bsegments?\b"]}

    def load(self, definition, name="operating_income"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_text(json.dumps({name: definition}), encoding="utf-8")
            return facts.load_metrics(path)

    def assert_fault(self, definition, key):
        with self.assertRaises(ValueError) as caught:
            self.load(definition)
        self.assertIn("operating_income", str(caught.exception))
        self.assertIn(key, str(caught.exception))

    def test_valid_keys_are_accepted_and_returned_as_written(self):
        """DELIBERATE PIN: today an unknown key passes through; it must keep doing so."""
        cases = {
            "all four": dict(self.BASE, label=self.LABEL, statements=["income"], statement_required=True,
                             label_strict=True),
            "label alone": dict(self.BASE, label=self.LABEL),
            "an empty reject list": dict(self.BASE, label={"accept": ["x"], "reject": []}),
            "statements alone": dict(self.BASE, statements=["cash_flow", "income", "balance_sheet"]),
            "both flags false with nothing else": dict(self.BASE, statement_required=False, label_strict=False),
            "on an instant": dict(self.BASE, kind="instant", label=self.LABEL, statements=["balance_sheet"]),
            "with positive and annual_only": dict(self.BASE, label=self.LABEL, statements=["income"],
                                                  positive=True, annual_only=True),
        }
        for name, definition in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.load(definition), {"operating_income": definition})

    def test_a_definition_without_them_loads_as_before(self):
        """DELIBERATE PIN."""
        self.assertEqual(self.load(dict(self.BASE)), {"operating_income": self.BASE})
        self.assertEqual(set(self.load(dict(self.BASE))["operating_income"]), set(self.BASE))

    def test_a_label_that_is_not_an_object_with_accept_and_reject_is_refused(self):
        faults = {
            "a string": r"\boperating income\b", "a list": [r"\boperating income\b"], "null": None, "a number": 1,
            "no accept": {"reject": []}, "no reject": {"accept": ["x"]}, "an empty object": {},
            "an empty accept": {"accept": [], "reject": []},
            "accept is a string": {"accept": "x", "reject": []},
            "reject is a string": {"accept": ["x"], "reject": "y"},
            "reject is null": {"accept": ["x"], "reject": None},
            "a number in accept": {"accept": ["x", 1], "reject": []},
            "a number in reject": {"accept": ["x"], "reject": [1]},
            "null in accept": {"accept": [None], "reject": []},
        }
        for name, label in faults.items():
            with self.subTest(fault=name):
                self.assert_fault(dict(self.BASE, label=label, statements=["income"]), "label")

    def test_a_pattern_that_does_not_compile_is_refused(self):
        for bad in ("(", "[a-", r"\b(operating", "(?P<n", "*x"):
            for side in ("accept", "reject"):
                with self.subTest(pattern=bad, side=side):
                    label = {"accept": [r"\boperating income\b"], "reject": [r"\bsegments?\b"]}
                    label[side] = [*label[side], bad]
                    self.assert_fault(dict(self.BASE, label=label), "label")

    def test_statements_must_be_a_non_empty_list_of_the_three_names(self):
        for bad in ([], "income", None, ["notes"], ["income", "equity"], [1], ["Income"], {"income": True},
                    ["income", None]):
            with self.subTest(statements=bad):
                self.assert_fault(dict(self.BASE, label=self.LABEL, statements=bad), "statements")

    def test_the_two_flags_must_be_booleans(self):
        for key in ("statement_required", "label_strict"):
            for bad in (1, 0, "true", None, [], [True], {}, 1.0):
                with self.subTest(key=key, value=bad):
                    self.assert_fault(dict(self.BASE, label=self.LABEL, statements=["income"], **{key: bad}), key)

    def test_statement_required_without_statements_is_a_fault(self):
        with self.assertRaises(ValueError) as caught:
            self.load(dict(self.BASE, label=self.LABEL, statement_required=True))
        self.assertIn("operating_income", str(caught.exception))
        self.assertRegex(str(caught.exception), "statement_required|statements")
        # The other side: with the list, or with the flag false, it loads.
        self.load(dict(self.BASE, label=self.LABEL, statement_required=True, statements=["income"]))
        self.load(dict(self.BASE, label=self.LABEL, statement_required=False))

    def test_the_faults_of_before_are_still_faults_beside_valid_new_keys(self):
        """DELIBERATE PIN."""
        for field in ("kind", "unit", "rule", "candidates"):
            with self.subTest(missing=field):
                definition = dict(self.BASE, label=self.LABEL, statements=["income"])
                del definition[field]
                with self.assertRaises(ValueError) as caught:
                    self.load(definition)
                self.assertIn(field, str(caught.exception))

    def test_the_shipped_file_loads_with_its_label_rules(self):
        loaded = facts.load_metrics(SHIPPED)
        for name in ("revenue", "operating_income", "net_income", "depreciation_amortization",
                     "operating_cash_flow", "capex", "cash", "income_tax", "total_assets", "equity",
                     "interest_expense", "stock_compensation"):
            with self.subTest(metric=name):
                self.assertIn("label", loaded[name])
                self.assertIn("statements", loaded[name])


# --------------------------------------------------------------------------------------------
# FA13, FA14, MJ10 to MJ13: a figure is served only when its printed label means the metric
# --------------------------------------------------------------------------------------------

# For each metric: labels as a filing prints them, taken from design-v1-s4b.md B3 (served),
# B4 and D3 (refused), and one label either side of each pattern of C2 with ruling G3.
LABEL_CASES = {
    "revenue": (REVENUES, "fy", [
        "Total revenues", "Net sales", "Revenue", "Total net revenue", "Revenues",
        "Sales and other operating revenues", "Total revenues and other income",
    ], [
        "Total segment revenue", "Total revenue from related parties",
        "Revenue from contracts with customers (b)", "Noninterest income from contracts with customers",
        "Investment services fee income", "Trust, Investment and Other Servicing Fees", "External Customers",
        "Cost of revenue", "Deferred revenue", "Unearned revenue", "Intersegment revenues",
        "Revenue growth", "Percent of revenue", "Revenue by product", "Hybrid Cloud segment net revenues",
    ]),
    "operating_income": (OI, "fy", [
        "Operating income", "Income from operations", "Operating income (loss)", "Operating profit",
        "Total operating income", "Earnings from operations", "Loss from operations",
        "Earnings/(loss) from operations", "Operating earnings", "Operating loss",
    ], [
        "Total Segment profit", "Total segment operating income(1)", "Total segment operating income",
        "Operating gain (loss)", "Operating gain", "Operational losses", "Segment operating earnings",
        "Income (loss) from continuing operations", "Operating expenses",
        "Operating income before depreciation and amortization", "Adjusted operating income",
        "Operating income margin", "Other operating income", "Non-GAAP operating income",
        "Operating income excluding restructuring",
    ]),
    "net_income": (NI, "fy", [
        "Net income", "Net income (loss)", "Net earnings", "Net loss", "Consolidated net income",
        "Net income attributable to common stockholders", "Profit of consolidated and affiliated companies",
        "Net income attributable to BlackRock, Inc.", "Earnings", "Earnings (b)", "Net earnings (Note 3)",
    ], [
        "Net income per share (a)", "Net income per share (1)", "Net income per share (Note 12)",
        "Income before income taxes", "Net income before taxes", "Net income and comprehensive income",
        "Net income from discontinued operations", "Adjusted net income", "Net income margin",
        "Net income attributable to noncontrolling interests",
        "Net income attributable to the non-controlling interests", "Net income per share",
        "Net income per diluted share", "Total",
    ]),
    "depreciation_amortization": (DDA, "fy", [
        "Depreciation and amortization", "Depreciation, amortization, and other",
        "Amortization and depreciation", "Depreciation, depletion and amortization",
        "Total depreciation and amortization", "Depreciation and depletion",
        "Depreciation and amortization of property and intangibles",
        "Depreciation and amortization of property, equipment and intangibles",
        "Depreciation and amortization of property and equipment and capitalized content costs",
    ], [
        "Depreciation and amortization, excluding amortization of intangible assets",
        "Depreciation and depletion (includes impairments)", "Depreciation, amortization and impairment",
        "Amortization, depreciation and write-offs", "Net Accretion and Amortization",
        "Depreciation and amortization of property, plant and equipment (Note 6)",
        "Depreciation and amortization of property, plant and equipment",
        "Depreciation and amortization of property, equipment and leasehold improvements",
        "Depreciation and amortization of premises and equipment",
        "Depreciation expense", "Accumulated depreciation and amortization",
        "Segment depreciation and amortization", "Amortization of intangible assets",
    ]),
    "operating_cash_flow": (OCF, "fy", [
        "Net cash provided by operating activities", "Net cash provided by (used in) operating activities",
        "Net cash from operating activities", "Cash provided by operations", "Total operating activities",
        "Net cash provided by operating activities of continuing operations",
    ], [
        "Cash flows from operating activities before changes in working capital",
        "Adjustments to reconcile net income to net cash provided by operating activities",
        "Changes in operating activities", "Net cash provided by discontinued operations",
        "Income from operations", "Net cash used in investing activities",
    ]),
    "capex": (CAPEX, "fy", [
        "Capital expenditures", "Purchases of property and equipment",
        "Additions to property, plant and equipment",
        "Payments for acquisition of property, plant and equipment", "Purchases of fixed assets",
        "Capital spending", "Total capital expenditures", "Investment in buildings and equipment",
    ], [
        # G3: printed as "net", refused.
        "Purchases of property and equipment, net", "Additions to property, plant and equipment, net",
        "Net additions to property and equipment", "Net purchases of premises and equipment",
        "Purchases of property and equipment excluding finance leases, net of sales",
        "Net cash paid for premises and equipment",
        "Proceeds from sale of property and equipment",
        "Capital expenditures – excluding equipment leased to others", "Segment capital expenditures",
        "Purchases of investments", "Total Assets", "Changes in premises and equipment",
    ]),
    "cash": (CASH, "end", [
        "Cash and cash equivalents", "Cash and cash equivalents at end of period",
        "Cash, cash equivalents and restricted cash", "Cash and due from banks at end of period",
        "Total cash and cash equivalents", "Cash", "Cash and equivalents",
    ], [
        "Cash and marketable securities", "Cash and short-term investments", "Cash paid for interest",
        "Net cash provided by operating activities", "Net cash used in investing activities",
        "Net increase in cash and cash equivalents", "Net decrease in cash", "Change in cash",
        "Cash and cash equivalents at beginning of period", "Total current assets",
    ]),
    "income_tax": (TAX, "fy", [
        "Provision for income taxes", "Income tax expense", "Income tax expense (benefit)", "Income taxes",
        "Provision for (benefit from) income taxes", "Total provision for income taxes", "Taxes on income",
    ], [
        "Income before income taxes", "Income after income taxes", "Effective tax rate",
        "Deferred income taxes", "Income taxes paid", "Income taxes payable", "Income taxes receivable",
        "Other comprehensive income, net of tax", "Income taxes excluding discrete items", "Net income",
    ]),
    "total_assets": (ASSETS, "end", [
        "Total assets", "Consolidated total assets", "Total GAAP assets", "Total consolidated assets", "Assets",
    ], [
        "Total current assets", "Segment assets", "Total segment assets", "Net assets", "Other assets",
        "Average total assets", "Intangible assets", "Identifiable assets at period end",
        "Total liabilities and equity", "Deferred tax assets", "Total liabilities and net assets",
    ]),
    "equity": (EQUITY, "end", [
        "Total stockholders' equity", "Total shareholders' equity", "Total equity",
        "Total shareholders' deficit", "Total stockholders’ equity", "Total stockholders' equity (deficit)",
        "Total shareholders' investment", "Total partners' capital",
    ], [
        "Total liabilities and stockholders' equity", "Total liabilities and equity",
        "Additional paid-in capital", "Noncontrolling interests", "Equity attributable to noncontrolling interests",
        "Book value per share", "Preferred equity", "Working capital", "Retained earnings",
    ]),
    "interest_expense": (IE, "fy", [
        "Interest expense", "Total interest expense", "Interest and debt expense",
        "Interest expense, net of capitalized interest", "Interest expense, net of portion capitalized",
        "Interest and other financial charges", "Interest expense on borrowings",
    ], [
        # G3 and C2 judgement 2: printed as "net", refused.
        "Interest expense, net", "Net interest expense", "INTEREST EXPENSE—NET",
        "Net interest expense and other", "Interest expense, net (F)",
        "Interest income", "Interest income and expense", "Total non-interest expense", "Interest paid",
        "Income before interest expense", "Interest expense excluding Ford Credit", "Debt", "Total interest cost",
    ]),
    "stock_compensation": (SBC, "fy", [
        "Stock-based compensation", "Stock-based compensation expense", "Share-based compensation",
        "Equity-based compensation expense", "Non-cash compensation expense", "Total compensation expense",
        "Compensation expense", "Share-based plans expense", "Noncash share-based compensation",
        "Compensation expense (Note 14)", "Total compensation cost (a)",
    ], [
        "Compensation expense (after-tax)(a)(b)", "Tax benefit from stock-based compensation",
        "Unrecognized stock-based compensation expense", "Stock-based compensation, excluding restructuring",
        "Stock-based compensation expense, after tax", "Salaries and employee benefits",
        "Stock-based compensation capitalized",
    ]),
}


class PrintedLabelTests(S4Case):
    """C2 with G3, through the shipped file: the label beside a figure, either side of every
    pattern. Each label is one company's annual report whose statement prints one figure of the
    metric's first candidate tag on a row with that label."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.cases, specs = [], []
        for metric, (tag, context, served, refused) in LABEL_CASES.items():
            for label, ok in [(label, True) for label in served] + [(label, False) for label in refused]:
                number = len(specs) + 1
                ticker = f"L{number:03d}"
                title = {"income": INCOME_TITLE, "balance_sheet": BALANCE_TITLE, "cash_flow": CASH_FLOW_TITLE}[
                    "balance_sheet" if context == "end" else "income"]
                specs.append(spec(f"{900000 + number:010d}-26-000001", ticker,
                                  [(label, fig(tag, context, str(1000 + number)))], title=title))
                cls.cases.append((metric, tag, label, ok, ticker, str(1000 + number)))
        corpus = make_corpus(Path(cls.folder.name), specs)
        output = Path(cls.folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [item["accession"] for item in specs])
        cls.store = store.open_store(output)
        cls.addClassCleanup(cls.store.close)

    def check(self, only):
        seen = 0
        for metric, tag, label, ok, ticker, value in self.cases:
            if metric != only:
                continue
            seen += 1
            with self.subTest(metric=metric, label=label, served=ok):
                items = facts.get_facts(self.store, [ticker], metric, "year", "2025-12-31", ["10-K"])
                if ok:
                    self.assert_value(items, tag, value)
                else:
                    # The label is quoted as printed (a curly apostrophe and a dash stay as they are).
                    self.assert_status(items, status(metric, mismatch(label), ticker=ticker))
                    self.assertEqual(facts.get_facts(self.store, [ticker], metric, "year", None, ["10-K"]), [])
        self.assertGreater(seen, 10)

    def test_revenue(self):
        self.check("revenue")

    def test_operating_income(self):
        self.check("operating_income")

    def test_net_income(self):
        self.check("net_income")

    def test_depreciation_amortization(self):
        self.check("depreciation_amortization")

    def test_operating_cash_flow(self):
        self.check("operating_cash_flow")

    def test_capex_and_a_label_that_says_net_is_refused(self):
        self.check("capex")

    def test_cash(self):
        self.check("cash")

    def test_income_tax(self):
        self.check("income_tax")

    def test_total_assets(self):
        self.check("total_assets")

    def test_equity(self):
        self.check("equity")

    def test_interest_expense_and_a_label_that_says_net_is_refused(self):
        self.check("interest_expense")

    def test_stock_compensation(self):
        self.check("stock_compensation")


SEGMENT_NOTE = ("HONEYWELL INTERNATIONAL INC. NOTES TO CONSOLIDATED FINANCIAL STATEMENTS—(Continued) "
                "(Dollars in tables in millions, except per share amounts)")
OPERATIONS_TITLE = "HONEYWELL INTERNATIONAL INC. CONSOLIDATED STATEMENT OF OPERATIONS"
HON_K = "0000773840-26-000013"


def honeywell(year="fy", profit="8,127"):
    """Honeywell's 10-K for 2025, cut to the rows of design-v1-s4b.md A2 and A3: an income
    statement with no operating income line, and the segment note whose total of segment
    profit carries the operating income tag with no members."""
    statement = table([
        ("Net sales", fig(REVENUES2, year, "37,442", scale=6)),
        ("Total costs, expenses and other", "31,966"),
        ("Income from continuing operations before taxes", "5,476"),
        ("Tax expense", fig(TAX, year, "1,008", scale=6)),
        ("Net income", fig(PL, year, "4,772", scale=6)),
        ("Net income attributable to Honeywell", fig(NI, year, "4,729", scale=6)),
    ], title=OPERATIONS_TITLE)
    segments = table([
        ("Total Net sales", fig(REVENUES2, year, "37,442", scale=6)),
        ("Aerospace Technologies segment profit", fig(OI, "fy_member", "4,284", scale=6)),
        ("Total Segment profit", fig(OI, year, profit, scale=6)),
        ("Depreciation and amortization", fig(DDA, year, "1,388", scale=6)),
    ], title=SEGMENT_NOTE)
    return [statement, segments]


class WrongMeaningTests(S4Case):
    """design-v1-s4b.md part A: the tag says operating income and the page says segment profit.
    The product gives no value and says why, quoting the label."""

    def test_honeywell_has_no_operating_income_and_the_status_quotes_the_label(self):
        for order in (1, -1):
            with self.subTest(table_order=order):
                db = self.db([spec(HON_K, "HON", tables=honeywell()[::order], filed="2026-02-17")])
                self.assert_status(self.year(db, "operating_income", ticker="HON"),
                                   status("operating_income", mismatch("Total Segment profit"), ticker="HON"))
                self.assertEqual(facts.get_facts(db, ["HON"], "operating_income", "year", None, ["10-K"]), [])

    def test_the_rest_of_honeywells_report_is_served(self):
        db = self.db([spec(HON_K, "HON", tables=honeywell(), filed="2026-02-17")])
        self.assert_value(self.year(db, "revenue", ticker="HON"), REVENUES2, "37442000000")
        self.assert_value(self.year(db, "net_income", ticker="HON"), NI, "4729000000")
        self.assert_value(self.year(db, "income_tax", ticker="HON"), TAX, "1008000000")
        self.assert_value(self.year(db, "depreciation_amortization", ticker="HON"), DDA, "1388000000")

    def test_every_year_and_every_filing_that_prints_it_so_is_refused(self):
        # A4: four annual values were served wrongly, the later report restating an earlier one.
        first = spec("0000773840-25-000010", "HON", tables=honeywell("py", "8,699"), filed="2025-02-14",
                     period_end="2024-12-31")
        later = spec(HON_K, "HON", filed="2026-02-17", tables=honeywell() + [table([
            ("Total Segment profit", fig(OI, "py", "7,667", scale=6))], title=SEGMENT_NOTE)])
        db = self.db([first, later])
        for end in ("2024-12-31", "2025-12-31"):
            with self.subTest(period_end=end):
                self.assert_status(self.year(db, "operating_income", ticker="HON", end=end),
                                   status("operating_income", mismatch("Total Segment profit"), ticker="HON", end=end))

    def test_the_refused_figure_is_not_served_under_another_span_form_or_company(self):
        db = self.db([spec(HON_K, "HON", tables=honeywell(), filed="2026-02-17"),
                      spec(MCD_K25, "MCD", [fig(OI, "fy", "12,393", scale=6)])])
        both = facts.get_facts(db, ["MCD", "HON"], "operating_income", "year", "2025-12-31", ["10-K"])
        self.assertEqual(both[0], status("operating_income", mismatch("Total Segment profit"), ticker="HON"))
        self.assertEqual((both[1]["ticker"], both[1]["value"]), ("MCD", "12393000000"))
        self.assertEqual(len(both), 2)
        undated = facts.get_facts(db, ["MCD", "HON"], "operating_income", "year", None, ["10-K"])
        self.assertEqual([(item["ticker"], item["value"]) for item in undated], [("MCD", "12393000000")])


class StatementRequiredTests(S4Case):
    """C2 and C3 step 5: operating income is served only from the income statement. A note can
    print another measure under the metric's own words (Deere's "Total operating profit")."""

    SEGMENT_ROWS = [
        ("Net sales and revenues of the segments", fig(REVENUES, "fy_member", "44,000", scale=6)),
        ("Total operating profit*", fig(OI, "fy", "9,039", scale=6)),
        ("Interest and corporate expenses, net", "1,200"),
        ("Net income attributable to Deere &amp; Company", fig(NI, "fy", "7,100", scale=6)),
    ]
    STATEMENT_ROWS = [
        ("Total net sales and revenues", fig(REVENUES, "fy", "51,716", scale=6)),
        ("Provision for income taxes", fig(TAX, "fy", "2,094", scale=6)),
        ("Net income attributable to Deere &amp; Company", fig(NI, "fy", "7,100", scale=6)),
        ("Diluted earnings per share", fig(EPS, "fy", "25.62", unit="USD_per_share")),
    ]

    def test_deere_the_label_reads_right_but_the_figure_is_not_in_the_statement(self):
        tables = [table(self.STATEMENT_ROWS, title="DEERE &amp; COMPANY STATEMENTS OF CONSOLIDATED INCOME"),
                  table(self.SEGMENT_ROWS, title=NOTE_TITLE)]
        for order in (1, -1):
            with self.subTest(table_order=order):
                db = self.db([spec("0000315189-24-000050", "DE", tables=tables[::order], filed="2024-12-12")])
                self.assert_status(self.year(db, "operating_income", ticker="DE"),
                                   status("operating_income", outside("Total operating profit*"), ticker="DE"))
                self.assertEqual(facts.get_facts(db, ["DE"], "operating_income", "year", None, ["10-K"]), [])
                # The statement's own lines are served.
                self.assert_value(self.year(db, "revenue", ticker="DE"), REVENUES, "51716000000")
                self.assert_value(self.year(db, "net_income", ticker="DE"), NI, "7100000000")

    def test_the_same_row_under_a_statement_title_is_served(self):
        titles = ["CONSOLIDATED STATEMENTS OF INCOME", "Consolidated Statements of Operations",
                  "CONSOLIDATED STATEMENT OF OPERATIONS", "Consolidated Statements of Earnings",
                  "MCDONALD'S CORPORATION CONSOLIDATED STATEMENT OF INCOME"]
        for title in titles:
            with self.subTest(title=title):
                db = self.mcd([("Total operating profit", fig(OI, "fy", "9,039", scale=6))], title=title)
                self.assert_value(self.year(db, "operating_income"), OI, "9039000000")

    def test_a_table_that_is_no_income_statement_does_not_count(self):
        prose = {
            "a note's lead-in": NOTE_TITLE,
            "the notes' running head": SEGMENT_NOTE,
            "another statement's title": "CONSOLIDATED BALANCE SHEETS",
            "the cash flow statement's title": "CONSOLIDATED STATEMENTS OF CASH FLOWS",
            "a sentence that goes on after the statement's name": (
                "Amounts in the Consolidated Statements of Income compared with the segment measures of profit "
                "reported by each of the company's reportable segments"),
            "a sentence that names the statement long before its end": (
                "The consolidated statements of income for the three years presented should be read together "
                "with the reconciliation of each reportable segment's measure of profit to consolidated "
                "amounts, which the following table sets out for every segment of the company."),
        }
        for name, title in prose.items():
            with self.subTest(before_the_table=name):
                db = self.mcd([fig(OI, "fy", "9,039", scale=6)], title=title)
                self.assert_status(self.year(db, "operating_income"),
                                   status("operating_income", outside("Operating income")))

    def test_a_table_is_an_income_statement_by_its_tags_too(self):
        # C3 step 5: with no members, a net income tag, and one of income tax, a revenue
        # candidate or pre-tax income, and an earnings-per-share figure.
        operating = fig(OI, "fy", "9,039", scale=6)
        net, tax, revenue = fig(NI, "fy", "7,100", scale=6), fig(TAX, "fy", "2,094", scale=6), fig(REVENUES, "fy", "51,716", scale=6)
        per_share = ("Diluted earnings per share", fig(EPS, "fy", "25.62", unit="USD_per_share"))
        statements = {"net income, income tax and earnings per share": [operating, tax, net, per_share],
                      "net income, revenue and earnings per share": [revenue, operating, net, per_share]}
        for name, rows in statements.items():
            with self.subTest(holds=name):
                self.assert_value(self.year(self.mcd(rows, title=NOTE_TITLE), "operating_income"), OI, "9039000000")
        others = {
            "no earnings per share": [revenue, operating, tax, net],
            "no net income": [revenue, operating, tax, per_share],
            "net income and earnings per share alone (Deere's segment table)": [operating, net, per_share],
            "the three only with members": [
                operating, ("Segment revenue", fig(REVENUES, "fy_member", "9")),
                ("Segment net income", fig(NI, "fy_member", "9")), per_share],
        }
        for name, rows in others.items():
            with self.subTest(holds=name):
                self.assert_status(self.year(self.mcd(rows, title=NOTE_TITLE), "operating_income"),
                                   status("operating_income", outside("Operating income")))

    def test_a_figure_printed_in_the_statement_and_in_a_note_is_served(self):
        tables = [table([fig(OI, "fy", "12,393", scale=6)]),
                  table([("Operating income", fig(OI, "fy", "12,393", scale=6))], title=NOTE_TITLE)]
        for order in (1, -1):
            with self.subTest(table_order=order):
                db = self.mcd(tables=tables[::order])
                self.assert_value(self.year(db, "operating_income"), OI, "12393000000")

    def test_a_refused_label_in_the_statement_is_a_label_mismatch_not_a_statement_fault(self):
        db = self.mcd([("Total Segment profit", fig(OI, "fy", "8,127", scale=6))])
        self.assert_status(self.year(db, "operating_income"),
                           status("operating_income", mismatch("Total Segment profit")))
        # In the statement under a refused label and in a note under a passing one: the
        # passing place is not in the statement.
        db = self.mcd([("Total Segment profit", fig(OI, "fy", "8,127", scale=6))],
                      tables=[table([("Operating income", fig(OI, "fy", "8,127", scale=6))], title=NOTE_TITLE)])
        self.assert_status(self.year(db, "operating_income"), status("operating_income", outside("Operating income")))

    def test_only_operating_income_needs_its_statement(self):
        cases = [("revenue", REVENUES), ("net_income", NI), ("income_tax", TAX), ("depreciation_amortization", DDA),
                 ("operating_cash_flow", OCF), ("capex", CAPEX), ("interest_expense", IE),
                 ("stock_compensation", SBC), ("cash", CASH), ("total_assets", ASSETS), ("equity", EQUITY)]
        for metric, tag in cases:
            with self.subTest(metric=metric):
                context = "end" if metric in ("cash", "total_assets", "equity") else "fy"
                db = self.mcd([fig(tag, context, "77")], title=NOTE_TITLE)
                self.assert_value(self.year(db, metric), tag, "77")

    def test_the_flag_decides_and_not_the_metrics_name(self):
        """With definitions the shipped file does not hold (`facts.load_metrics` replaced)."""
        db = self.mcd([fig(OI, "fy", "9,039", scale=6), fig(REVENUES, "fy", "51,716", scale=6)], title=NOTE_TITLE)
        self.with_metrics({"operating_income": {"statement_required": False},
                           "revenue": {"statement_required": True}})
        self.assert_value(self.year(db, "operating_income"), OI, "9039000000")
        self.assert_status(self.year(db, "revenue"), status("revenue", outside("Total revenues")))


class GenericLabelTests(S4Case):
    """C3 steps 3 and 4: a row labelled only "Total", or not at all, is read with its section
    heading, then with its column headings. A label that says something is never rescued."""

    def test_a_total_row_under_the_heading_net_revenues_is_revenue(self):
        """DELIBERATE PIN: served today because nothing is checked; it must stay served."""
        # The heading is a row of the table's body, below its first figure: a section heading,
        # not a column heading.
        rows = [fig(G + "CostOfRevenue", "fy", "90"), ("Net revenues:",),
                ("Products", fig(REVENUES, "fy_member", "300")), ("Total", fig(REVENUES, "fy", "500"))]
        self.assert_value(self.year(self.mcd(rows, title=NOTE_TITLE), "revenue"), REVENUES, "500")

    def test_a_total_row_with_no_heading_that_means_the_metric_is_refused(self):
        cases = {
            "no heading at all": [("Total", fig(REVENUES, "fy", "500"))],
            "a heading that means something else": [fig(G + "CostOfRevenue", "fy", "90"), ("Operating expenses:",),
                                                    ("Total", fig(REVENUES, "fy", "500"))],
            "a heading the rule rejects": [fig(G + "CostOfRevenue", "fy", "90"), ("Segment revenues:",),
                                           ("Total", fig(REVENUES, "fy", "500"))],
            "the passing heading is above another heading": [
                fig(G + "CostOfRevenue", "fy", "90"), ("Net revenues:",), ("Products", "300"),
                ("Operating expenses:",), ("Total", fig(REVENUES, "fy", "500"))],
        }
        for name, rows in cases.items():
            with self.subTest(case=name):
                self.assert_status(self.year(self.mcd(rows, title=NOTE_TITLE), "revenue"),
                                   status("revenue", mismatch("Total")))

    def test_each_generic_wording_is_read_with_its_heading(self):
        """DELIBERATE PIN: served today because nothing is checked; each must stay served."""
        for label in ("Total", "Consolidated", "Totals", "Total consolidated", "Worldwide total",
                      "Balance at December 31", "Total company", "Year end"):
            with self.subTest(row_label=label):
                rows = [fig(G + "CostOfRevenue", "fy", "90"), ("Net revenues:",), (label, fig(REVENUES, "fy", "500"))]
                self.assert_value(self.year(self.mcd(rows, title=NOTE_TITLE), "revenue"), REVENUES, "500")

    def test_a_total_row_under_a_column_headed_depreciation_and_amortization(self):
        # General Dynamics' segment table (D2): columns of figures with spacer columns between
        # them, the last row "Total".
        head = ["", "Revenues", "", "", "Depreciation and Amortization"]
        rows = [("Aerospace", fig(REVENUES, "fy_member", "100"), "", "", fig(DDA, "fy_member", "7")),
                ("Marine Systems", fig(REVENUES, "fy_member", "800"), "", "", fig(DDA, "fy_member", "54")),
                ("Total", fig(REVENUES, "fy", "900"), "", "", fig(DDA, "fy", "61"))]
        db = self.mcd(tables=[table(rows, title=NOTE_TITLE, head=head)])
        self.assert_value(self.year(db, "depreciation_amortization"), DDA, "61")
        self.assert_value(self.year(db, "revenue"), REVENUES, "900")

    def test_a_total_row_under_a_column_headed_segment_profit_is_not_operating_income(self):
        head = ["", "Segment profit"]
        rows = [("Aerospace", fig(OI, "fy_member", "20")), ("Total", fig(OI, "fy", "150"))]
        for title in (NOTE_TITLE, INCOME_TITLE):
            with self.subTest(title=title):
                db = self.mcd(tables=[table(rows, title=title, head=head)])
                self.assert_status(self.year(db, "operating_income"), status("operating_income", mismatch("Total")))

    def test_the_row_label_is_the_first_cell_of_the_row_that_holds_a_letter(self):
        # C3 step 2. A leading cell with a number, a mark or nothing is not the label.
        for lead in ("", "1.", "(1)", "$", "—"):
            with self.subTest(leading_cell=lead):
                db = self.mcd([(lead, "Operating income", fig(OI, "fy", "12,393", scale=6))])
                self.assert_value(self.year(db, "operating_income"), OI, "12393000000")
                db = self.mcd([(lead, "Total Segment profit", fig(OI, "fy", "8,127", scale=6))])
                self.assert_status(self.year(db, "operating_income"),
                                   status("operating_income", mismatch("Total Segment profit")))
        # And a later cell with words is not the label when the first has them.
        db = self.mcd([("Total Segment profit", "Operating income", fig(OI, "fy", "8,127", scale=6))])
        self.assert_status(self.year(db, "operating_income"),
                           status("operating_income", mismatch("Total Segment profit")))

    def test_a_label_that_says_something_is_never_rescued_by_a_heading(self):
        rows = [("Operating income:",), ("Total Segment profit", fig(OI, "fy", "8,127", scale=6))]
        self.assert_status(self.year(self.mcd(rows), "operating_income"),
                           status("operating_income", mismatch("Total Segment profit")))
        head = ["", "Operating income"]
        db = self.mcd(tables=[table([("Total Segment profit", fig(OI, "fy", "8,127", scale=6))], head=head)])
        self.assert_status(self.year(db, "operating_income"),
                           status("operating_income", mismatch("Total Segment profit")))

    def test_an_unlabelled_total_in_the_balance_sheet_is_total_assets(self):
        # Merck, Abbott and six more print the balance sheet's total on a row with no label.
        rows = [("Total current assets", "1,000"), ("Goodwill", "2,000"), ("", fig(ASSETS, "end", "59,555", scale=6))]
        db = self.mcd(rows, title=BALANCE_TITLE)
        self.assert_value(self.year(db, "total_assets"), ASSETS, "59555000000")

    def test_an_unlabelled_row_outside_the_metrics_statement_has_no_printed_label(self):
        rows = [("Total current assets", "1,000"), ("", fig(ASSETS, "end", "59,555", scale=6))]
        for name, title in (("a note", NOTE_TITLE), ("the income statement", INCOME_TITLE),
                            ("the cash flow statement", CASH_FLOW_TITLE)):
            with self.subTest(table=name):
                self.assert_status(self.year(self.mcd(rows, title=title), "total_assets"),
                                   status("total_assets", "no printed label"))

    def test_an_unlabelled_total_under_a_heading_the_rule_rejects_has_no_printed_label(self):
        # L3Harris, 2021 and 2022: an unlabelled total under "Segment Operating Income:".
        rows = [("Segment Operating Income:",), ("Space Systems", fig(OI, "fy_member", "700")),
                ("", fig(OI, "fy", "1,826", scale=6))]
        self.assert_status(self.year(self.mcd(rows, title=NOTE_TITLE), "operating_income"),
                           status("operating_income", "no printed label"))


class NoPrintedLabelTests(S4Case):
    """C3 step 1 and C5: a figure tagged in a sentence or hidden sits in no table cell and has
    no printed label (eBay's depreciation)."""

    METRICS = [("depreciation_amortization", DDA, "fy"), ("revenue", REVENUES, "fy"), ("operating_income", OI, "fy"),
               ("interest_expense", IE, "fy"), ("stock_compensation", SBC, "fy"), ("cash", CASH, "end"),
               ("total_assets", ASSETS, "end"), ("equity", EQUITY, "end"), ("net_income", NI, "fy")]

    def test_a_figure_tagged_only_in_a_sentence(self):
        for metric, tag, context in self.METRICS:
            with self.subTest(metric=metric):
                db = self.mcd(sentences=[fig(tag, context, "421", scale=6)])
                self.assert_status(self.year(db, metric), status(metric, "no printed label"))
                self.assertEqual(facts.get_facts(db, ["MCD"], metric, "year", None, ["10-K"]), [])

    def test_a_figure_tagged_only_in_a_hidden_element(self):
        for metric, tag, context in self.METRICS[:4]:
            with self.subTest(metric=metric):
                db = self.mcd(hidden=[fig(tag, context, "421", scale=6)])
                self.assert_status(self.year(db, metric), status(metric, "no printed label"))

    def test_a_figure_also_printed_on_a_labelled_row_is_served(self):
        for metric, tag, context in self.METRICS:
            for sentence_first in (True, False):
                with self.subTest(metric=metric, also_in_a_sentence=sentence_first):
                    figure = fig(tag, context, "421", scale=6)
                    page = {"sentences": [figure]} if sentence_first else {"hidden": [figure]}
                    db = self.mcd([figure], **page)
                    self.assert_value(self.year(db, metric), tag, "421000000")


class LabelStrictTests(S4Case):
    """C2 and C3 step 6: for depreciation and amortisation, a part is known to be printed
    beside the total (D78), so the fact is refused when ANY place it is printed carries a row
    label a `reject` pattern matches. For every other metric one passing place is enough."""

    GOOD = ("Depreciation and amortization", fig(DDA, "fy", "834", scale=6))
    BAD = ("Depreciation and amortization of property, plant and equipment (Note 6)", fig(DDA, "fy", "834", scale=6))

    def general_electric(self, order):
        # One fact, printed in the cash flow statement and again in a note.
        tables = [table([self.GOOD], title=CASH_FLOW_TITLE), table([self.BAD], title=NOTE_TITLE)]
        return self.mcd(tables=tables[::order])

    def test_general_electric_one_fact_in_two_places_one_of_them_a_part(self):
        for order in (1, -1):
            with self.subTest(table_order=order):
                self.assert_status(
                    self.year(self.general_electric(order), "depreciation_amortization"),
                    status("depreciation_amortization", mismatch(
                        "Depreciation and amortization of property, plant and equipment (Note 6)")))

    def test_two_places_that_both_pass_are_served(self):
        tables = [table([self.GOOD], title=CASH_FLOW_TITLE),
                  table([("Total depreciation and amortization", fig(DDA, "fy", "834", scale=6))], title=NOTE_TITLE)]
        self.assert_value(self.year(self.mcd(tables=tables), "depreciation_amortization"), DDA, "834000000")

    def test_a_second_place_whose_label_merely_does_not_pass_does_not_refuse_the_fact(self):
        # "Total" and "Consolidated" match no `reject` pattern: strict is about rejected labels.
        tables = [table([self.GOOD], title=CASH_FLOW_TITLE),
                  table([("Total", fig(DDA, "fy", "834", scale=6))], title=NOTE_TITLE)]
        for order in (1, -1):
            with self.subTest(table_order=order):
                self.assert_value(self.year(self.mcd(tables=tables[::order]), "depreciation_amortization"),
                                  DDA, "834000000")

    def test_another_facts_rejected_label_does_not_refuse_this_one(self):
        # The part is another fact (another tag, or the same tag with a member).
        rows = [self.GOOD, ("Depreciation and amortization of property, plant and equipment",
                            fig(DA, "fy_member", "500", scale=6)),
                ("Accumulated depreciation and amortization", fig(G + "Depreciation", "fy", "9,000", scale=6))]
        self.assert_value(self.year(self.mcd(rows, title=CASH_FLOW_TITLE), "depreciation_amortization"),
                          DDA, "834000000")

    def test_without_the_flag_one_passing_place_is_enough(self):
        """With a definition the shipped file does not hold (`facts.load_metrics` replaced)."""
        for order in (1, -1):
            with self.subTest(table_order=order):
                db = self.general_electric(order)
                self.with_metrics({"depreciation_amortization": {"label_strict": False}})
                self.assert_value(self.year(db, "depreciation_amortization"), DDA, "834000000")

    def test_the_metrics_that_are_not_strict_serve_a_figure_one_of_whose_places_passes(self):
        cases = [("revenue", REVENUES, "fy", "Total revenues", "Total segment revenue"),
                 ("net_income", NI, "fy", "Net income", "Net income per share"),
                 ("capex", CAPEX, "fy", "Capital expenditures", "Segment capital expenditures"),
                 ("income_tax", TAX, "fy", "Income tax expense", "Effective tax rate"),
                 ("total_assets", ASSETS, "end", "Total assets", "Segment assets")]
        for metric, tag, context, good, bad in cases:
            for order in (1, -1):
                with self.subTest(metric=metric, table_order=order):
                    figure = fig(tag, context, "55")
                    tables = [table([(good, figure)]), table([(bad, figure)], title=NOTE_TITLE)]
                    self.assert_value(self.year(self.mcd(tables=tables[::order]), metric), tag, "55")


class NextCandidateTests(S4Case):
    """C4: under `first` a fact that fails the check is set aside, as a negative fact is under
    `positive`, and the next candidate tag is tried. Under `largest` only the largest eligible
    fact is checked, and a smaller candidate is never served in its place."""

    def blackrock(self, order=1):
        # 2024: the first candidate tag sits on revenue from related parties, in a note; the
        # income statement's total carries the next tag.
        tables = [table([("Total revenue", fig(REVENUES2, "fy", "20,407", scale=6))]),
                  table([("Total revenue from related parties", fig(REVENUES, "fy", "12,794", scale=6))],
                        title=NOTE_TITLE)]
        return spec("0002012383-25-000005", "BLK", tables=tables[::order], filed="2025-02-25")

    def test_blackrock_revenue_is_the_statements_total_under_the_next_tag(self):
        for order in (1, -1):
            with self.subTest(table_order=order):
                db = self.db([self.blackrock(order)])
                self.assertEqual(self.year(db, "revenue", ticker="BLK"), [{
                    "kind": "evidence",
                    "handle": fact_id("0002012383-25-000005", REVENUES2, "2025-01-01", "2025-12-31"),
                    "ticker": "BLK", "metric": "revenue", "span": "year",
                    "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
                    "value": "20407000000", "tag": REVENUES2, "rule": "first",
                    "accession": "0002012383-25-000005", "filed": "2025-02-25", "restated_in": [],
                }])
                undated = facts.get_facts(db, ["BLK"], "revenue", "year", None, ["10-K"])
                self.assertEqual([item["value"] for item in undated], ["20407000000"])

    def test_each_candidate_in_turn_is_tried_until_one_passes(self):
        tags = [REVENUES, REVENUES2, G + "RevenueFromContractWithCustomerIncludingAssessedTax", REVENUES4]
        for passing in range(4):
            with self.subTest(first_passing_candidate=passing):
                rows = [("Total segment revenue" if rank < passing else "Total revenues", fig(tag, "fy", str(100 + rank)))
                        for rank, tag in enumerate(tags)]
                self.assert_value(self.year(self.mcd(rows[::-1]), "revenue"), tags[passing], str(100 + passing))

    def test_the_other_first_metrics_fall_to_the_next_candidate_too(self):
        cases = [("net_income", NI, PL, "fy", "Net income per share", "Net income"),
                 ("cash", CASH, CASH2, "end", "Cash and marketable securities", "Cash, cash equivalents and restricted cash"),
                 ("equity", EQUITY, EQUITY2, "end", "Total liabilities and stockholders' equity", "Total equity"),
                 ("interest_expense", IE, IE2, "fy", "Interest expense, net", "Interest expense"),
                 ("capex", CAPEX, CAPEX2, "fy", "Purchases of property and equipment, net", "Capital expenditures")]
        for metric, first, second, context, bad, good in cases:
            with self.subTest(metric=metric):
                db = self.mcd([(bad, fig(first, context, "100")), (good, fig(second, context, "999"))])
                self.assert_value(self.year(db, metric), second, "999")

    def test_when_every_candidate_fails_the_status_names_the_highest_ranked_one(self):
        rows = [("Hybrid Cloud segment net revenues", fig(REVENUES2, "fy", "6,237")),
                ("Total revenue from related parties", fig(REVENUES, "fy", "12,794")),
                ("Revenue growth", fig(REVENUES4, "fy", "5"))]
        for order in (1, -1):
            with self.subTest(page_order=order):
                self.assert_status(self.year(self.mcd(rows[::order]), "revenue"),
                                   status("revenue", mismatch("Total revenue from related parties")))

    def test_a_candidate_that_is_not_eligible_is_passed_over_before_the_label_is_read(self):
        # The first candidate is in conflict, the second is refused for its label, the third
        # passes: the third is served.
        rows = [conflict(REVENUES, "fy"), ("Total segment revenue", fig(REVENUES2, "fy", "7")),
                ("Total net revenue", fig(REVENUES4, "fy", "9"))]
        self.assert_value(self.year(self.mcd(rows), "revenue"), REVENUES4, "9")

    def test_mcdonalds_with_the_largest_refused_there_is_no_fall_to_the_smaller_one(self):
        # 457 beside 2,199: if the 2,199 line said it included impairments, the 457 line,
        # which is a part, must not be served in its place.
        rows = [("Depreciation and amortization", fig(DDA, "fy", "457", scale=6)),
                ("Depreciation, amortization and impairment", fig(DA, "fy", "2,199", scale=6))]
        for order in (1, -1):
            with self.subTest(page_order=order):
                db = self.mcd(rows[::order], title=CASH_FLOW_TITLE)
                self.assert_status(self.year(db, "depreciation_amortization"),
                                   status("depreciation_amortization",
                                          mismatch("Depreciation, amortization and impairment")))
                self.assertEqual(facts.get_facts(db, ["MCD"], "depreciation_amortization", "year", None, ["10-K"]), [])

    def test_under_largest_only_the_largest_is_checked(self):
        # The smaller candidate's label is refused and it does not matter: it is not the pick.
        rows = [("Depreciation expense", fig(DDA, "fy", "457", scale=6)),
                ("Depreciation and amortization", fig(DA, "fy", "2,199", scale=6))]
        for order in (1, -1):
            with self.subTest(page_order=order):
                self.assert_value(self.year(self.mcd(rows[::order], title=CASH_FLOW_TITLE), "depreciation_amortization"),
                                  DA, "2199000000")

    def test_under_largest_a_larger_fact_that_is_not_eligible_is_still_not_in_the_choice(self):
        # A larger negative, conflicting or other-unit candidate under a refused label: the
        # largest ELIGIBLE fact is the one checked, and it passes.
        others = {"negative": ("Net Accretion and Amortization", fig(DAA, "fy", "9,000", negative=True)),
                  "in another unit": ("Depreciation, amortization and impairment", fig(DAA, "fy", "9,000", unit="customUSD")),
                  "with a member": ("Segment depreciation and amortization", fig(DAA, "fy_member", "9,000"))}
        for name, other in others.items():
            with self.subTest(other=name):
                db = self.mcd([other, fig(DDA, "fy", "457")], title=CASH_FLOW_TITLE)
                self.assert_value(self.year(db, "depreciation_amortization"), DDA, "457")


class EarliestPassingFilingTests(S4Case):
    """C4: across filings nothing changes: the earliest filing, by (filed, accession), that has
    a pick gives the value. A filing whose pick was refused has no pick, as a filing with only
    a negative figure has none."""

    def l3harris(self):
        # The first report prints the year's figure as an unlabelled total under "Segment
        # Operating Income:"; the next annual report prints the year again, on its income
        # statement, as "Operating income".
        first = spec(MCD_K25, "LHX", tables=[table([
            ("Segment Operating Income:",), ("Space Systems", fig(OI, "fy_member", "700")),
            ("", fig(OI, "fy", "1,826", scale=6))], title=NOTE_TITLE)])
        later = spec(MCD_K26, "LHX", [fig(OI, "ny", "1,400", scale=6), fig(OI, "fy", "1,127", scale=6)],
                     filed="2027-02-23", period_end="2026-12-31")
        return first, later

    def test_l3harris_the_value_comes_from_the_first_filing_whose_pick_passes(self):
        first, later = self.l3harris()
        for order in (1, -1):
            with self.subTest(load_order=order):
                db = self.db([first, later][::order])
                self.assertEqual(self.year(db, "operating_income", ticker="LHX"), [{
                    "kind": "evidence", "handle": fact_id(MCD_K26, OI, "2025-01-01", "2025-12-31"),
                    "ticker": "LHX", "metric": "operating_income", "span": "year",
                    "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
                    "value": "1127000000", "tag": OI, "rule": "first",
                    "accession": MCD_K26, "filed": "2027-02-23", "restated_in": [],
                }])

    def test_alone_the_first_filing_gives_a_status(self):
        first, _ = self.l3harris()
        self.assert_status(self.year(self.db([first]), "operating_income", ticker="LHX"),
                           status("operating_income", "no printed label", ticker="LHX"))

    def test_a_refused_later_pick_is_not_a_restatement(self):
        first = spec(MCD_K25, "MCD", [fig(OI, "fy", "12,393", scale=6)])
        later = spec(MCD_K26, "MCD", [("Total Segment profit", fig(OI, "fy", "13,000", scale=6))],
                     filed="2027-02-23", period_end="2026-12-31")
        for order in (1, -1):
            with self.subTest(load_order=order):
                item = self.year(self.db([first, later][::order]), "operating_income")[0]
                self.assertEqual((item["accession"], item["value"], item["restated_in"]),
                                 (MCD_K25, "12393000000", []))

    def test_a_passing_later_pick_with_another_value_is_a_restatement_as_always(self):
        first = spec(MCD_K25, "MCD", [fig(OI, "fy", "12,393", scale=6)])
        later = spec(MCD_K26, "MCD", [fig(OI, "fy", "12,400", scale=6)], filed="2027-02-23", period_end="2026-12-31")
        item = self.year(self.db([first, later]), "operating_income")[0]
        self.assertEqual((item["accession"], item["value"]), (MCD_K25, "12393000000"))
        self.assertEqual(item["restated_in"], [{"accession": MCD_K26, "filed": "2027-02-23", "value": "12400000000"}])

    def test_the_filings_are_taken_by_filing_date_then_accession_whatever_passes(self):
        # Three filings print the year: the first two are refused, in different words.
        specs = [
            spec("0000063908-28-000001", "MCD", [("Total Segment profit", fig(OI, "fy", "1"))], filed="2026-02-24"),
            spec("0000063908-27-000002", "MCD", [("Segment operating earnings", fig(OI, "fy", "2"))], filed="2026-03-24"),
            spec("0000063908-26-000003", "MCD", [fig(OI, "fy", "3")], filed="2026-04-24"),
            spec("0000063908-26-000004", "MCD", [fig(OI, "fy", "4")], filed="2026-04-24"),
        ]
        for order in (1, -1):
            with self.subTest(load_order=order):
                item = self.year(self.db(specs[::order]), "operating_income")[0]
                self.assertEqual((item["accession"], item["value"]), ("0000063908-26-000003", "3"))
                self.assertEqual(item["restated_in"],
                                 [{"accession": "0000063908-26-000004", "filed": "2026-04-24", "value": "4"}])
                # With no passing filing the status is the earliest filing's, by filing date.
                self.assert_status(self.year(self.db(specs[:2][::order]), "operating_income"),
                                   status("operating_income", mismatch("Total Segment profit")))

    def test_a_filing_date_tie_between_two_refused_filings_is_settled_by_accession(self):
        specs = [spec("0000063908-26-000009", "MCD", [("Segment operating earnings", fig(OI, "fy", "2"))]),
                 spec("0000063908-26-000001", "MCD", [("Total Segment profit", fig(OI, "fy", "1"))])]
        for order in (1, -1):
            with self.subTest(load_order=order):
                self.assert_status(self.year(self.db(specs[::order]), "operating_income"),
                                   status("operating_income", mismatch("Total Segment profit")))


class RefusalStatusTests(S4Case):
    """C5 with rulings G2 and FA14: the three new statuses, how the label is quoted, and their
    place before `conflict`, `wrong sign`, `wrong unit` and `no tag found` (H7)."""

    def test_a_status_keeps_its_six_keys_and_serves_no_handle(self):
        db = self.db([spec(HON_K, "HON", tables=honeywell(), filed="2026-02-17")])
        items = self.year(db, "operating_income", ticker="HON")
        self.assertEqual(items, [{"kind": "status", "status": 'label mismatch: "Total Segment profit"',
                                  "ticker": "HON", "metric": "operating_income", "span": "year",
                                  "period_end": "2025-12-31"}])
        self.assertEqual(set(items[0]), STATUS_KEYS)
        refused = fact_id(HON_K, OI, "2025-01-01", "2025-12-31")
        self.assertNotIn(refused, json.dumps(items))

    def test_the_label_is_quoted_as_printed_with_white_space_runs_made_one_space(self):
        cases = {
            "Total   Segment\n  profit": "Total Segment profit",
            "Total&nbsp;Segment profit": "Total Segment profit",
            "  Total Segment profit  ": "Total Segment profit",
            "Total Segment profit (1)": "Total Segment profit (1)",          # as printed, not normalised
            "TOTAL SEGMENT PROFIT": "TOTAL SEGMENT PROFIT",
            "Total Segment profit*": "Total Segment profit*",
        }
        for printed, quoted in cases.items():
            with self.subTest(printed=printed):
                db = self.mcd([(printed, fig(OI, "fy", "8,127", scale=6))])
                self.assert_status(self.year(db, "operating_income"), status("operating_income", mismatch(quoted)))

    def test_a_double_quote_in_the_label_is_made_a_single_quote(self):
        db = self.mcd([('Total &quot;core&quot; segment profit', fig(OI, "fy", "8,127", scale=6))])
        self.assert_status(self.year(db, "operating_income"),
                           status("operating_income", "label mismatch: \"Total 'core' segment profit\""))

    def test_a_label_of_eighty_characters_is_quoted_whole(self):
        # American Express, D4: exactly eighty characters, refused because it says "net" (G3).
        label = "Purchase of premises and equipment, net of sales: 2021, $88; 2020, $1; 2019, $43"
        self.assertEqual(len(label), 80)
        db = self.mcd([(label, fig(CAPEX, "fy", "1,550", scale=6))], title=CASH_FLOW_TITLE)
        self.assert_status(self.year(db, "capex"), status("capex", mismatch(label)))

    def test_a_longer_label_is_cut_and_ends_with_an_ellipsis(self):
        label = ("Total segment operating income of the reportable segments before the allocation of corporate "
                 "expenses, restructuring charges and other items described in the notes")
        db = self.mcd([(label, fig(OI, "fy", "8,127", scale=6))])
        items = self.year(db, "operating_income")
        self.assertEqual(len(items), 1)
        self.assertEqual({**items[0], "status": ""}, status("operating_income", ""))
        # C5: "cut to 80 characters with …". Whether the ellipsis is the eightieth character or
        # follows it is the builder's; nothing else is.
        self.assertIn(items[0]["status"], (mismatch(label[:80] + "…"), mismatch(label[:79] + "…")))

    def test_not_in_statement_quotes_the_passing_label_and_no_printed_label_quotes_nothing(self):
        db = self.mcd([("Total operating profit*", fig(OI, "fy", "9,039", scale=6))], title=NOTE_TITLE,
                      sentences=[fig(DDA, "fy", "421", scale=6)])
        self.assert_status(self.year(db, "operating_income"),
                           status("operating_income", 'not in statement: "Total operating profit*"'))
        self.assert_status(self.year(db, "depreciation_amortization"),
                           status("depreciation_amortization", "no printed label"))

    def test_a_generic_row_label_is_quoted_as_the_row_prints_it(self):
        rows = [("Operating expenses:",), ("Total", fig(REVENUES, "fy", "500"))]
        self.assert_status(self.year(self.mcd(rows, title=NOTE_TITLE), "revenue"),
                           status("revenue", 'label mismatch: "Total"'))

    def test_with_no_date_asked_a_refused_period_has_no_item_and_others_are_served(self):
        db = self.mcd([("Total Segment profit", fig(OI, "fy", "8,127", scale=6)), fig(OI, "py", "11,712", scale=6)],
                      sentences=[fig(DDA, "fy", "421", scale=6)])
        items = facts.get_facts(db, ["MCD"], "operating_income", "year", None, ["10-K"])
        self.assertEqual([(item["kind"], item["period_end"], item["value"]) for item in items],
                         [("evidence", "2024-12-31", "11712000000")])
        self.assertEqual(facts.get_facts(db, ["MCD"], "depreciation_amortization", "year", None, ["10-K"]), [])

    # Only a fact that is otherwise eligible is refused for its label (C5).

    def test_a_fact_that_is_not_eligible_keeps_its_own_cause_whatever_its_label(self):
        bad = "Net Accretion and Amortization"
        cases = {
            "wrong sign": (bad, fig(DAA, "fy", "68", negative=True)),          # KKR, 2025
            "conflict": (bad, conflict(DAA, "fy")),
            "wrong unit": (bad, fig(DAA, "fy", "68", unit="customUSD")),
            "no tag found": (bad, fig(DAA, "fy_member", "68")),
        }
        for cause, figure_row in cases.items():
            with self.subTest(cause=cause):
                self.assert_status(self.year(self.mcd([figure_row], title=CASH_FLOW_TITLE), "depreciation_amortization"),
                                   status("depreciation_amortization", cause))
        # Positive, with that label, it is refused for the label (KKR, 2021 to 2023).
        db = self.mcd([(bad, fig(DAA, "fy", "68", scale=6))], title=CASH_FLOW_TITLE)
        self.assert_status(self.year(db, "depreciation_amortization"), status("depreciation_amortization", mismatch(bad)))

    # G2: label mismatch, not in statement, no printed label, then H7's four.

    OLD = {"conflict": conflict(IE2, "fy"),
           "wrong sign": fig(G + "InterestExpenseDebt", "fy", "37", negative=True),
           "wrong unit": fig(G + "InterestAndDebtExpense", "fy", "5", unit="customUSD"),
           "no tag found": fig(IE2, "fy_member", "9")}

    def test_a_refused_label_comes_before_each_older_cause_in_one_filing(self):
        refused = {'label mismatch: "Interest expense, net"': {"figures": [("Interest expense, net", fig(IE, "fy", "400"))]},
                   "no printed label": {"sentences": [fig(IE, "fy", "400")]}}
        for expected, page in refused.items():
            for cause, old in self.OLD.items():
                for order in (1, -1):
                    with self.subTest(refusal=expected, beside=cause, page_order=order):
                        figures = [*page.get("figures", []), old][::order]
                        db = self.mcd(figures, sentences=page.get("sentences", ()))
                        self.assert_status(self.year(db, "interest_expense"), status("interest_expense", expected))
            with self.subTest(refusal=expected, beside="all four"):
                db = self.mcd([*page.get("figures", []), *self.OLD.values()], sentences=page.get("sentences", ()))
                self.assert_status(self.year(db, "interest_expense"), status("interest_expense", expected))

    def test_a_refused_label_comes_before_each_older_cause_in_another_filing(self):
        refusals = {
            'label mismatch: "Total Segment profit"': dict(figures=[("Total Segment profit", fig(OI, "fy", "8,127"))]),
            'not in statement: "Operating income"': dict(figures=[fig(OI, "fy", "8,127")], title=NOTE_TITLE),
            "no printed label": dict(sentences=[fig(OI, "fy", "8,127")]),
        }
        older = {"conflict": conflict(OI, "fy"), "wrong unit": fig(OI, "fy", "5", unit="customUSD"),
                 "no tag found": fig(OI, "fy_member", "5")}
        for expected, page in refusals.items():
            for cause, old in older.items():
                for refused_first in (True, False):
                    with self.subTest(refusal=expected, other_filing=cause, refused_first=refused_first):
                        early = dict(filed="2026-02-24", period_end="2025-12-31")
                        late = dict(filed="2027-02-23", period_end="2026-12-31")
                        specs = [spec(MCD_K25 if refused_first else MCD_K26, "MCD", page.get("figures", ()),
                                      title=page.get("title", INCOME_TITLE), sentences=page.get("sentences", ()),
                                      **(early if refused_first else late)),
                                 spec(MCD_K26 if refused_first else MCD_K25, "MCD", [old],
                                      **(late if refused_first else early))]
                        self.assert_status(self.year(self.db(specs), "operating_income"),
                                           status("operating_income", expected))

    def test_not_in_statement_comes_before_wrong_sign_too(self):
        """With a definition the shipped file does not hold (`facts.load_metrics` replaced):
        operating income has one tag and no sign rule, so the pair cannot be made with it."""
        db = self.mcd([fig(IE, "fy", "400"), fig(IE2, "fy", "37", negative=True)], title=NOTE_TITLE)
        self.with_metrics({"interest_expense": {"statement_required": True}})
        self.assert_status(self.year(db, "interest_expense"), status("interest_expense", outside("Interest expense")))

    def test_among_refused_facts_the_earliest_filing_and_in_it_the_highest_ranked_candidate(self):
        early = spec(MCD_K25, "MCD", [("Interest expense, net", fig(IE2, "fy", "1")),
                                      ("Net interest expense", fig(IE, "fy", "2"))])
        late = spec(MCD_K26, "MCD", [("Interest income and expense", fig(IE, "fy", "3"))],
                    filed="2027-02-23", period_end="2026-12-31")
        for order in (1, -1):
            with self.subTest(load_order=order):
                self.assert_status(self.year(self.db([early, late][::order]), "interest_expense"),
                                   status("interest_expense", mismatch("Net interest expense")))
        self.assert_status(self.year(self.db([late]), "interest_expense"),
                           status("interest_expense", mismatch("Interest income and expense")))

    def test_a_label_mismatch_in_the_earliest_filing_comes_before_a_later_filings_other_refusal(self):
        # Here the order of G2 and the rule "the earliest filing's" say the same.
        early = spec(MCD_K25, "MCD", [("Total Segment profit", fig(OI, "fy", "8,127"))])
        for name, page in (("not in statement", dict(figures=[fig(OI, "fy", "9")], title=NOTE_TITLE)),
                           ("no printed label", dict(sentences=[fig(OI, "fy", "9")]))):
            with self.subTest(later=name):
                late = spec(MCD_K26, "MCD", page.get("figures", ()), title=page.get("title", INCOME_TITLE),
                            sentences=page.get("sentences", ()), filed="2027-02-23", period_end="2026-12-31")
                self.assert_status(self.year(self.db([late, early]), "operating_income"),
                                   status("operating_income", mismatch("Total Segment profit")))

    def test_a_cause_in_another_period_form_or_company_is_not_reported(self):
        annual = spec(MCD_K25, "MCD", [("Total Segment profit", fig(OI, "py", "8,699")),
                                       ("Interest expense, net", fig(IE, "py", "5"))],
                      sentences=[fig(DDA, "py", "421")])
        quarterly = spec(MCD_Q2, "MCD", [("Total Segment profit", fig(OI, "fy", "8,127"))], form="10-Q",
                         filed="2025-08-05", period_end="2025-06-30")
        other = spec(HON_K, "HON", tables=honeywell(), filed="2026-02-17")
        db = self.db([annual, quarterly, other])
        for metric in ("operating_income", "interest_expense", "depreciation_amortization"):
            with self.subTest(metric=metric):
                self.assert_status(self.year(db, metric), status(metric, "no tag found"))
        self.assert_status(self.year(db, "operating_income", forms=("10-K", "10-Q")),
                           status("operating_income", mismatch("Total Segment profit")))


class NoLabelRuleTests(S4Case):
    """C2: "A definition with no `label` is not checked", and picks exactly as before (FA13).
    With definitions the shipped file does not hold (`facts.load_metrics` replaced)."""

    def test_without_a_label_rule_the_tag_alone_decides_as_before(self):
        db = self.db([spec(HON_K, "HON", tables=honeywell(), filed="2026-02-17")])
        self.with_metrics({"operating_income": {"label": None, "statements": None, "statement_required": None}})
        self.assert_value(self.year(db, "operating_income", ticker="HON"), OI, "8127000000")

    def test_without_a_label_rule_a_figure_in_a_sentence_is_served_and_the_first_candidate_wins(self):
        """DELIBERATE PIN: this is today's revenue rule."""
        db = self.mcd([("Line 1", fig(REVENUES2, "fy", "20,407"))], sentences=[fig(REVENUES, "fy", "12,794")])
        self.with_metrics({"revenue": {"label": None, "statements": None}})
        self.assert_value(self.year(db, "revenue"), REVENUES, "12794")

    def test_statements_without_a_label_rule_check_nothing(self):
        db = self.mcd([("Line 1", fig(NI, "fy", "88"))], title=NOTE_TITLE)
        self.with_metrics({"net_income": {"label": None}})
        self.assert_value(self.year(db, "net_income"), NI, "88")


class SuppliedRuleTests(S4Case):
    """FA13 and FA14 with label rules the test supplies (`facts.load_metrics` replaced), so the
    two atoms can go green before MJ10 puts the rules into the shipped file."""

    RULES = {
        "revenue": {"statements": ["income"], "label": {
            "accept": [r"\b(revenues?|sales)\b"], "reject": [r"\bsegments?\b", r"\bfrom related part"]}},
        "operating_income": {"statements": ["income"], "statement_required": True, "label": {
            "accept": [r"\boperating (income|profit)\b"], "reject": [r"\bsegments?\b"]}},
        "depreciation_amortization": {"statements": ["cash_flow", "income"], "label_strict": True, "label": {
            "accept": ["depreciation.*amortization"], "reject": [r"\b(excluding|impairments?)\b"]}},
        "interest_expense": {"statements": ["income"], "label": {
            "accept": [r"\binterest\b.*\bexpense\b"], "reject": [r"\bnet\b"]}},
    }

    # FA13: what is picked.

    def test_fa13_under_first_a_refused_fact_is_set_aside_and_the_next_candidate_is_served(self):
        db = self.mcd(tables=[table([("Total revenue", fig(REVENUES2, "fy", "20,407", scale=6))]),
                              table([("Total revenue from related parties", fig(REVENUES, "fy", "12,794", scale=6))],
                                    title=NOTE_TITLE)])
        self.with_metrics(self.RULES)
        self.assert_value(self.year(db, "revenue"), REVENUES2, "20407000000")

    def test_fa13_under_largest_a_refused_largest_leaves_no_pick_and_no_smaller_figure(self):
        db = self.mcd([("Depreciation and amortization", fig(DDA, "fy", "457", scale=6)),
                       ("Depreciation, amortization and impairment", fig(DA, "fy", "2,199", scale=6))],
                      title=CASH_FLOW_TITLE)
        self.with_metrics(self.RULES)
        items = self.year(db, "depreciation_amortization")
        self.assertEqual(len(items), 1)
        self.assertEqual({**items[0], "status": ""}, status("depreciation_amortization", ""))
        self.assertEqual(facts.get_facts(db, ["MCD"], "depreciation_amortization", "year", None, ["10-K"]), [])

    def test_fa13_a_filing_whose_pick_was_refused_has_no_pick_and_the_next_filing_gives_the_value(self):
        first = spec(MCD_K25, "MCD", [("Total Segment profit", fig(OI, "fy", "1,826", scale=6))])
        later = spec(MCD_K26, "MCD", [fig(OI, "fy", "1,127", scale=6)], filed="2027-02-23", period_end="2026-12-31")
        db = self.db([first, later])
        self.with_metrics(self.RULES)
        items = self.year(db, "operating_income")
        self.assert_value(items, OI, "1127000000")
        self.assertEqual((items[0]["accession"], items[0]["restated_in"]), (MCD_K26, []))

    def test_fa13_a_fact_that_passes_is_picked_as_before(self):
        db = self.mcd([fig(OI, "fy", "12,393", scale=6), fig(REVENUES, "fy", "26,885", scale=6),
                       fig(DDA, "fy", "457", scale=6), fig(DA, "fy", "2,199", scale=6)])
        self.with_metrics(self.RULES)
        self.assert_value(self.year(db, "operating_income"), OI, "12393000000")
        self.assert_value(self.year(db, "revenue"), REVENUES, "26885000000")
        self.assert_value(self.year(db, "depreciation_amortization"), DA, "2199000000")

    # FA14: what is said.

    def test_fa14_the_three_statuses_with_the_label_quoted(self):
        db = self.db([spec(HON_K, "HON", tables=honeywell(), filed="2026-02-17"),
                      spec(MCD_K25, "MCD", [("Total operating profit*", fig(OI, "fy", "9,039", scale=6))],
                           title=NOTE_TITLE, sentences=[fig(REVENUES, "fy", "421", scale=6)])])
        self.with_metrics(self.RULES)
        self.assert_status(self.year(db, "operating_income", ticker="HON"),
                           status("operating_income", 'label mismatch: "Total Segment profit"', ticker="HON"))
        self.assert_status(self.year(db, "operating_income"),
                           status("operating_income", 'not in statement: "Total operating profit*"'))
        self.assert_status(self.year(db, "revenue"), status("revenue", "no printed label"))

    def test_fa14_a_refusal_comes_before_the_four_older_causes(self):
        older = {"conflict": conflict(IE2, "fy"),
                 "wrong sign": fig(G + "InterestExpenseDebt", "fy", "37", negative=True),
                 "wrong unit": fig(G + "InterestAndDebtExpense", "fy", "5", unit="customUSD")}
        for cause, figure in older.items():
            with self.subTest(beside=cause):
                db = self.mcd([figure, ("Interest expense, net", fig(IE, "fy", "400"))])
                self.with_metrics(self.RULES)
                self.assert_status(self.year(db, "interest_expense"),
                                   status("interest_expense", 'label mismatch: "Interest expense, net"'))

    def test_fa14_the_earliest_filing_and_its_highest_ranked_refused_candidate(self):
        early = spec(MCD_K25, "MCD", [("Total segment revenue", fig(REVENUES2, "fy", "1")),
                                      ("Total revenue from related parties", fig(REVENUES, "fy", "2"))])
        late = spec(MCD_K26, "MCD", [("Segment revenues", fig(REVENUES, "fy", "3"))], filed="2027-02-23",
                    period_end="2026-12-31")
        db = self.db([late, early])
        self.with_metrics(self.RULES)
        self.assert_status(self.year(db, "revenue"),
                           status("revenue", 'label mismatch: "Total revenue from related parties"'))


# --------------------------------------------------------------------------------------------
# Revenue is what it is today, and the checked values of part B5 on the S1 fixture
# --------------------------------------------------------------------------------------------

class S1FixtureTests(unittest.TestCase):
    """The two NVIDIA annual reports of tests/fixtures/s1, loaded by the real loader."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        path = Path(cls.folder.name) / "store.sqlite"
        with mock.patch.multiple(ce, ROOT=FIXTURES, CATALOG=FIXTURES / "catalog.sqlite",
                                 PINS=FIXTURES / "page_readings.jsonl", PIN_LOG=FIXTURES / "pins.jsonl",
                                 AUDIT=FIXTURES / "check_extraction"):
            store.load(FIXTURES / "extractions", path, [ACC1, ACC2])
        cls.store = store.open_store(path)
        cls.addClassCleanup(cls.store.close)

    def test_revenue_for_every_span_form_and_date_is_byte_for_byte_todays(self):
        """DELIBERATE PIN: A3: none of the three rule changes touches the revenue path, and
        NVIDIA's reports print revenue on a row labelled "Revenue" in the income statement,
        so the label rule changes nothing here either (G5: revenue is otherwise unchanged).
        The digest was taken from the code before S4, over the canonical JSON of all 36
        results."""
        results = {}
        for span in ("year", "quarter"):
            for forms in (["10-K"], ["10-Q"], ["10-K", "10-Q"]):
                for end in (None, "2026-01-25", "2025-01-26", "2024-01-28", "2025-10-26", "2015-01-25"):
                    results[f"{span}|{','.join(forms)}|{end}"] = facts.get_facts(
                        self.store, ["NVDA"], "revenue", span, end, forms)
        raw = json.dumps(results, sort_keys=True, separators=(",", ":"))
        self.assertEqual(len(results), 36)
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(),
                         "9fbc48b2dabc5779f78d9db8e0151b753dd9326acda465514be60fadbf8e60cb")

    def test_revenue_by_year_is_these_four_items_exactly(self):
        """DELIBERATE PIN: the same, written out, so a difference can be read."""
        def item(handle, start, end, value, accession, filed):
            return {"kind": "evidence", "handle": handle, "ticker": "NVDA", "metric": "revenue",
                    "span": "year", "period_start": start, "period_end": end, "unit": "USD",
                    "value": value, "tag": "us-gaap:Revenues", "rule": "first", "accession": accession,
                    "filed": filed, "restated_in": []}
        self.assertEqual(facts.get_facts(self.store, ["NVDA"], "revenue", "year", None, ["10-K"]), [
            item("F-e902393b87d3e732", "2022-01-31", "2023-01-29", "26974000000", ACC1, "2025-02-26"),
            item("F-6db672a4b3a73090", "2023-01-30", "2024-01-28", "60922000000", ACC1, "2025-02-26"),
            item("F-71d54475c506678d", "2024-01-29", "2025-01-26", "130497000000", ACC1, "2025-02-26"),
            item("F-ae489bc72e80a651", "2025-01-27", "2026-01-25", "215938000000", ACC2, "2026-02-25"),
        ])
        self.assertEqual(facts.get_facts(self.store, ["NVDA"], "revenue", "year", "2015-01-25", ["10-K"]),
                         [status("revenue", "no tag found", ticker="NVDA", end="2015-01-25")])

    def test_nvidia_operating_income_and_depreciation_are_the_values_read_in_part_b5(self):
        # B5: NVDA, 2026-01-25: operating income 130,387 and D&A 2,843, in millions.
        for metric, value, tag in (("operating_income", "130387000000", OI),
                                   ("depreciation_amortization", "2843000000", DDA)):
            with self.subTest(metric=metric):
                items = facts.get_facts(self.store, ["NVDA"], metric, "year", "2026-01-25", ["10-K"])
                self.assertEqual(len(items), 1)
                self.assertEqual(set(items[0]), EVIDENCE_KEYS)
                self.assertEqual((items[0]["value"], items[0]["tag"], items[0]["accession"],
                                  items[0]["period_start"], items[0]["restated_in"]),
                                 (value, tag, ACC2, "2025-01-27", []))

    def test_the_balance_sheet_is_read_once_per_report_at_its_own_date(self):
        # Two annual reports, so two year ends, whatever comparatives and notes they carry
        # (without the rule a company has a median of 26 balance-sheet dates: part D). The
        # values are the balance sheets' own rows, read from the two extractions: "Cash and
        # cash equivalents" 8,589 and 10,605; "Total assets" 111,601 and 206,803; "Total
        # shareholders' equity" 79,327 and 157,293, in millions.
        expected = {"cash": (CASH, "8589000000", "10605000000"),
                    "total_assets": (ASSETS, "111601000000", "206803000000"),
                    "equity": (EQUITY, "79327000000", "157293000000")}
        for metric, (tag, first, second) in expected.items():
            with self.subTest(metric=metric):
                items = facts.get_facts(self.store, ["NVDA"], metric, "year", None, ["10-K"])
                self.assertEqual([(item["period_end"], item["accession"], item["period_start"], item["span"],
                                   item["tag"], item["value"], item["restated_in"]) for item in items],
                                 [("2025-01-26", ACC1, None, "year", tag, first, []),
                                  ("2026-01-25", ACC2, None, "year", tag, second, [])])
                for item in items:
                    self.assertEqual(set(item), EVIDENCE_KEYS)
                self.assertEqual(facts.get_facts(self.store, ["NVDA"], metric, "quarter", None,
                                                 ["10-K", "10-Q"]), [])

    def test_every_new_metric_keeps_the_frozen_item_key_sets(self):
        for metric in ("operating_income", "net_income", "operating_cash_flow", "capex", "income_tax",
                       "depreciation_amortization", "cash", "total_assets", "equity",
                       "interest_expense", "stock_compensation"):
            with self.subTest(metric=metric):
                items = facts.get_facts(self.store, ["NVDA"], metric, "year", None, ["10-K"])
                # NVIDIA's two reports print every one of these on a labelled row.
                self.assertGreaterEqual(len(items), 2)
                self.assertEqual(items[-1]["period_end"], "2026-01-25")
                for item in items:
                    self.assertEqual(set(item), EVIDENCE_KEYS)
                    self.assertEqual((item["kind"], item["metric"], item["span"], item["unit"]),
                                     ("evidence", metric, "year", "USD"))
                    self.assertTrue(item["handle"].startswith("F-"))
                missing = facts.get_facts(self.store, ["NVDA"], metric, "year", "2015-01-25", ["10-K"])
                self.assertEqual(missing, [status(metric, "no tag found", ticker="NVDA", end="2015-01-25")])
                self.assertEqual(set(missing[0]), STATUS_KEYS)


class UnknownMetricTests(S4Case):
    def test_metrics_that_are_not_shipped_are_unknown(self):
        """DELIBERATE PIN: A5 and H5; `gross_margin` is the unknown metric of a frozen test."""
        db = self.mcd([fig(G + "GrossProfit", "fy", "5"), fig(G + "LongTermDebt", "end", "7")])
        for metric in ("total_debt", "gross_profit", "shares_outstanding", "eps_diluted", "gross_margin"):
            with self.subTest(metric=metric):
                with self.assertRaises(ValueError) as caught:
                    self.year(db, metric)
                self.assertIn(metric, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
