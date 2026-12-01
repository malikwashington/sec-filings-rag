"""S4, group M2: filingqa/calc.py (atoms CA1, CA2, CA3).

Written before calc.py exists, from design-v1-s4.md parts C, D, F and H (H2, H5, H6).

The stores here are written row by row with the schema of store.create_schema, the way
tests/support/s1b.py writes its stores, so that every fact, filing date and conflict is the
test's own. The rows are those store.derive_facts writes (the same fact id, unit columns, span
and conflict marking); tests/filingqa/facts/test_facts_calc_s4.py goes through the real loader.

The companion tagged metrics (operating_income, depreciation_amortization, operating_cash_flow,
capex) are not in the shipped metrics.json yet. METRICS below is built from design part A2 and
C2 and is passed to calc.calculate, which takes the loaded definitions as an argument.
depreciation_amortization is the design's definition (rule largest, positive true), so the
tests that turn on those rules need atoms FA5 and FA6 as well.

RefusedInputTests is atom CA4 of design-v1-s4b.md (part C6 and ruling G2). It needs the meaning
check of another author (filingqa/meaning.py, FA12 to FA14), which it reaches only through
`calc.calculate`: its definitions carry the label rules of that design's part C2, and its stores
are built by the real extractor, checker and loader from pages whose rows print real labels.
"""
import hashlib
import inspect
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (CUSTOM, LONG_PROSE, UNIT_DECLARATIONS, make_corpus,  # noqa: E402
                              make_filing)

try:
    from filingqa import calc  # noqa: E402
except ImportError:  # calc.py is not written yet: every test that uses it then fails
    calc = None

ISO4217 = "http://www.xbrl.org/2003/iso4217"
XBRLI = "http://www.xbrl.org/2003/instance"
USD = [[ISO4217, "USD"]]
EUR = [[ISO4217, "EUR"]]
SHARES = [[XBRLI, "shares"]]

REV = "us-gaap:Revenues"
OI = "us-gaap:OperatingIncomeLoss"
DA_FIRST = "us-gaap:DepreciationDepletionAndAmortization"   # the first D&A candidate
DA_SECOND = "us-gaap:DepreciationAndAmortization"           # the second
OCF = "us-gaap:NetCashProvidedByUsedInOperatingActivities"
CAPEX = "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"

METRICS = {
    "revenue": {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [
        REV, "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
        "us-gaap:RevenuesNetOfInterestExpense"]},
    "operating_income": {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [OI]},
    "depreciation_amortization": {
        "kind": "duration", "unit": "USD", "rule": "largest", "positive": True, "annual_only": True,
        "candidates": [
            DA_FIRST, DA_SECOND, "us-gaap:DepreciationAmortizationAndAccretionNet",
            "msft:DepreciationAmortizationAndOther", "acn:DepreciationAmortizationAndOther",
            "csco:DepreciationAmortizationAndOther", "cinf:DepreciationAmortizationAndOther"]},
    "operating_cash_flow": {"kind": "duration", "unit": "USD", "rule": "first", "annual_only": True, "candidates": [
        OCF, "us-gaap:NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]},
    "capex": {"kind": "duration", "unit": "USD", "rule": "first", "annual_only": True, "candidates": [
        CAPEX, "us-gaap:PaymentsToAcquireProductiveAssets"]},
    # C2, exactly.
    "ebitda": {"kind": "calculated", "unit": "USD", "rule": "sum",
               "plus": ["operating_income", "depreciation_amortization"]},
    "free_cash_flow": {"kind": "calculated", "unit": "USD", "rule": "sum",
                       "plus": ["operating_cash_flow"], "minus": ["capex"]},
    "ebitda_margin": {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                      "plus": ["operating_income", "depreciation_amortization"],
                      "over": ["revenue"], "places": 4},
    "operating_margin": {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                         "plus": ["operating_income"], "over": ["revenue"], "places": 4},
    "revenue_growth": {"kind": "calculated", "unit": "ratio", "rule": "growth", "of": "revenue",
                       "places": 4},
}
TAG_OF = {"revenue": REV, "operating_income": OI, "depreciation_amortization": DA_FIRST,
          "operating_cash_flow": OCF, "capex": CAPEX}
EVIDENCE_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end", "unit",
                 "value", "rule", "version", "places", "accession", "filed", "inputs"}
INPUT_KEYS = {"role", "metric", "handle", "value"}
PLAIN_DECIMAL = re.compile(r"-?[0-9]+(\.[0-9]+)?\Z")


def written(value, places):
    """How a value is served: as given for a sum, to `places` decimals for a ratio or growth."""
    if places is None:
        return value
    exact = Decimal(value).quantize(Decimal(1).scaleb(-places))
    return format(abs(exact) if exact == 0 else exact, "f")


Y23 = ("2023-01-01", "2023-12-31")
Y24 = ("2024-01-01", "2024-12-31")
Y25 = ("2025-01-01", "2025-12-31")
K1, K2, K3, K4 = ("0000000001-24-000001", "0000000001-25-000001", "0000000001-26-000001",
                  "0000000001-27-000001")


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fact_id(accession, name, start, end, numerator=USD, denominator=(), members=()):
    """The id store.derive_facts gives a fact."""
    identity = [accession, name, list(members), [list(numerator), list(denominator)], start, end]
    return "F-" + hashlib.sha256(canon(identity)).hexdigest()[:16]


def own_calc_id(item):
    """C2: C- and the first 16 hexadecimal digits of the SHA-256 of the canonical JSON of the
    item without handle, kind and filed."""
    body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + hashlib.sha256(canon(body)).hexdigest()[:16]


def fact(name, period, value, *, conflict=False, numerator=USD, denominator=(), members=()):
    start, end = period
    return {"name": name, "start": start, "end": end, "value": value, "conflict": conflict,
            "numerator": list(numerator), "denominator": list(denominator), "members": list(members)}


def filing(accession, filed, facts, *, ticker="MCD", form="10-K"):
    return {"accession": accession, "ticker": ticker, "form": form, "filed": filed, "facts": list(facts)}


def build_store(path: Path, filings) -> Path:
    with closing(sqlite3.connect(path)) as db, db:
        store.create_schema(db)
        for item in filings:
            accession = item["accession"]
            ends = [row["end"] for row in item["facts"]] or [item["filed"]]
            db.execute(
                """INSERT INTO filing (accession, ticker, form, filed, period_end, is_amendment,
                                       sec_url, page_sha256, extraction_sha256)
                   VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)""",
                (accession, item["ticker"], item["form"], item["filed"], max(ends),
                 f"https://www.sec.gov/Archives/edgar/data/1/{accession.replace('-', '')}/f.htm",
                 "0" * 64, "0" * 64),
            )
            for row in item["facts"]:
                start, end = row["start"], row["end"]
                if start is None:
                    span = "instant"
                else:
                    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
                    span = "quarter" if 80 <= days <= 100 else "year" if 350 <= days <= 380 else "other"
                db.execute(
                    """INSERT INTO fact (fact_id, accession, name, numerator, denominator, unit_label,
                                         period_start, period_end, span, members, value, conflict)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (fact_id(accession, row["name"], start, end, row["numerator"], row["denominator"],
                             row["members"]),
                     accession, row["name"], canon(row["numerator"]).decode(),
                     canon(row["denominator"]).decode(), "USD", start, end, span,
                     canon(row["members"]).decode(),
                     None if row["conflict"] else row["value"], int(row["conflict"])),
                )
        db.execute("INSERT INTO meta (key, value) VALUES ('store_version', '1')")
    return path


def used(role, metric, accession, period, value, tag=None):
    """One input of an expected item."""
    return {"role": role, "metric": metric, "value": value,
            "handle": fact_id(accession, tag or TAG_OF[metric], *period)}


def expected(metric, period, value, accession, filed, inputs, *, ticker="MCD", span="year"):
    definition = METRICS[metric]
    return {"kind": "evidence", "ticker": ticker, "metric": metric, "span": span,
            "period_start": period[0], "period_end": period[1], "unit": definition["unit"],
            "value": value, "rule": definition["rule"], "version": 1,
            "places": definition.get("places"), "accession": accession, "filed": filed,
            "inputs": inputs}


def status(text, metric, period_end, *, ticker="MCD", span="year"):
    return {"kind": "status", "status": text, "ticker": ticker, "metric": metric, "span": span,
            "period_end": period_end}


def item_of(rule, inputs, places=None, **extra):
    """A calculation item as recompute reads it: rule, places and inputs."""
    return {"rule": rule, "places": places,
            "inputs": [{"role": role, "metric": "m", "handle": f"F-{index:016x}", "value": value}
                       for index, (role, value) in enumerate(inputs)], **extra}


def mcd_filings():
    """McDonald's as the whole-corpus store holds it (design F1, question 1): three annual
    reports, each with three fiscal years, the D&A total under the second candidate (2,199
    million for 2025) beside a part under the first (457 million), and 2023 restated to whole
    millions by the two later reports."""
    return [
        filing("0000063908-24-000072", "2024-02-22", [
            fact(OI, Y23, "11646700000"), fact(DA_SECOND, Y23, "1978200000"),
            fact(DA_FIRST, Y23, "381700000"), fact(REV, Y23, "25493700000"),
        ]),
        filing("0000063908-25-000012", "2025-02-25", [
            fact(OI, Y23, "11647000000"), fact(DA_SECOND, Y23, "1978000000"),
            fact(DA_FIRST, Y23, "382000000"), fact(REV, Y23, "25494000000"),
            fact(OI, Y24, "11712000000"), fact(DA_SECOND, Y24, "2097000000"),
            fact(DA_FIRST, Y24, "447000000"), fact(REV, Y24, "25920000000"),
        ]),
        filing("0000063908-26-000035", "2026-02-24", [
            fact(OI, Y23, "11647000000"), fact(DA_SECOND, Y23, "1978000000"),
            fact(DA_FIRST, Y23, "382000000"), fact(REV, Y23, "25494000000"),
            fact(OI, Y24, "11712000000"), fact(DA_SECOND, Y24, "2097000000"),
            fact(DA_FIRST, Y24, "447000000"), fact(REV, Y24, "25920000000"),
            fact(OI, Y25, "12393000000"), fact(DA_SECOND, Y25, "2199000000"),
            fact(DA_FIRST, Y25, "457000000"), fact(REV, Y25, "26885000000"),
        ]),
    ]


class CalcTestCase(unittest.TestCase):
    def setUp(self):
        if calc is None:
            self.fail("filingqa/calc.py does not exist")

    def db(self, filings):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = store.open_store(build_store(Path(folder.name) / "store.sqlite", filings))
        self.addCleanup(db.close)
        return db

    def calculate(self, filings, name, period_end, *, tickers=("MCD",), span="year", forms=("10-K",)):
        return calc.calculate(self.db(filings), METRICS, name, list(tickers), span, period_end,
                              list(forms))

    def assert_evidence(self, actual, wanted):
        """The item is the wanted one key for key. The value is compared as a decimal written
        without an exponent, since the design fixes the arithmetic and gives the writing of a
        whole-dollar sum only; the handle is recomputed here from the served item."""
        self.assertEqual(set(actual), EVIDENCE_KEYS)
        for key in EVIDENCE_KEYS - {"handle", "value"}:
            self.assertEqual(actual[key], wanted[key], key)
        self.assertIsInstance(actual["value"], str)
        # The value is the exact string: a sum as its plain decimal, a ratio or growth with its
        # trailing zeros to `places` (H12), and a zero without a sign (H13).
        self.assertEqual(actual["value"], written(wanted["value"], wanted["places"]))
        for entry in actual["inputs"]:
            self.assertEqual(set(entry), INPUT_KEYS)
        self.assertEqual(actual["handle"], own_calc_id(actual))
        self.assertRegex(actual["handle"], r"\AC-[0-9a-f]{16}\Z")
        # What marks the figure as computed by us at this layer: a C- handle, its operation
        # and inputs, and no tag of its own.
        self.assertNotIn("tag", actual)

    def assert_items(self, actual, wanted):
        self.assertEqual(len(actual), len(wanted), actual)
        for got, want in zip(actual, wanted):
            if want["kind"] == "status":
                self.assertEqual(got, want)
            else:
                self.assert_evidence(got, want)


class InterfaceTests(CalcTestCase):
    """The parameters the plan names, one test for each atom. The plan gives `filing_values` no
    shape for its `picks` argument or its result, so CA2 has only this test of its own; what it
    decides (the earliest complete filing, the prior year of the same filing) is tested through
    `calculate` in OneFilingTests and GrowthTests."""

    def parameters(self, name):
        self.assertTrue(hasattr(calc, name), f"calc.{name} does not exist")
        return list(inspect.signature(getattr(calc, name)).parameters)

    def test_ca1_recompute_and_calc_id_take_the_item(self):
        self.assertEqual(self.parameters("recompute"), ["item"])
        self.assertEqual(self.parameters("calc_id"), ["item"])

    def test_ca2_filing_values_takes_the_picks_and_the_definition(self):
        self.assertEqual(self.parameters("filing_values"), ["picks", "definition"])

    def test_ca3_calculate_takes_the_store_the_definitions_and_the_question(self):
        self.assertEqual(self.parameters("calculate"),
                         ["db", "metrics", "name", "tickers", "span", "period_end", "forms"])


class RecomputeSumTests(CalcTestCase):
    """CA1: sum adds plus and subtracts minus, in exact decimal."""

    def assert_value(self, item, wanted):
        value = calc.recompute(item)
        self.assertIsInstance(value, str)
        self.assertRegex(value, PLAIN_DECIMAL)
        self.assertEqual(Decimal(value), Decimal(wanted))

    def test_ebitda_is_operating_income_plus_depreciation_and_amortisation(self):
        self.assert_value(item_of("sum", [("plus", "12393000000"), ("plus", "2199000000")]), "14592000000")
        self.assert_value(item_of("sum", [("plus", "11646700000"), ("plus", "1978200000")]), "13624900000")

    def test_a_whole_dollar_sum_is_written_as_the_design_writes_it(self):
        # C2's example item: "value": "14592000000".
        self.assertEqual(calc.recompute(item_of("sum", [("plus", "12393000000"), ("plus", "2199000000")])),
                         "14592000000")
        self.assertEqual(calc.recompute(item_of("sum", [("plus", "182935000000"), ("minus", "115948000000")])),
                         "66987000000")

    def test_free_cash_flow_subtracts_the_minus_inputs(self):
        self.assert_value(item_of("sum", [("plus", "182935000000"), ("minus", "115948000000")]), "66987000000")
        self.assert_value(item_of("sum", [("plus", "10"), ("plus", "5"), ("minus", "3"), ("minus", "4")]), "8")

    def test_a_sum_may_be_negative_or_zero_and_is_never_refused(self):
        # Boeing in part B2: an operating loss and negative free cash flow.
        self.assert_value(item_of("sum", [("plus", "-10707000000"), ("plus", "1836000000")]), "-8871000000")
        self.assert_value(item_of("sum", [("plus", "100"), ("minus", "250")]), "-150")
        self.assert_value(item_of("sum", [("plus", "100"), ("minus", "100")]), "0")
        self.assert_value(item_of("sum", [("plus", "0"), ("plus", "0")]), "0")

    def test_the_arithmetic_is_decimal_not_binary_floating_point(self):
        self.assert_value(item_of("sum", [("plus", "0.1"), ("plus", "0.2")]), "0.3")
        self.assert_value(item_of("sum", [("plus", "9007199254740993"), ("plus", "0")]), "9007199254740993")
        self.assert_value(item_of("sum", [("plus", "9007199254740993"), ("minus", "9007199254740992")]), "1")
        self.assert_value(item_of("sum", [("plus", "1" + "0" * 40), ("plus", "0.0000000001")]),
                          "1" + "0" * 40 + ".0000000001")
        self.assert_value(item_of("sum", [("plus", "1" + "0" * 39 + "1"), ("minus", "1" + "0" * 40)]), "1")

    def test_the_value_comes_from_rule_places_and_inputs_alone(self):
        inputs = [("plus", "12393000000"), ("plus", "2199000000")]
        self.assert_value({"rule": "sum", "places": None, "inputs": item_of("sum", inputs)["inputs"]},
                          "14592000000")
        # A value, handle or unit already on the item does not steer the result.
        self.assert_value(item_of("sum", inputs, value="1", handle="C-0000000000000000", unit="ratio",
                                  kind="evidence", metric="ebitda"), "14592000000")

    def test_recompute_does_not_change_the_item(self):
        item = item_of("sum", [("plus", "5"), ("minus", "3")], value="2")
        before = json.loads(json.dumps(item))
        calc.recompute(item)
        self.assertEqual(item, before)


class RecomputeRatioTests(CalcTestCase):
    """CA1: ratio is (plus less minus) over the same sum of the over inputs, rounded once,
    half-even, to places; a zero or negative denominator gives None."""

    def ratio(self, top, bottom, places=4):
        return calc.recompute(item_of("ratio", [("plus", top), ("over", bottom)], places))

    def assert_ratio(self, top, bottom, wanted, places=4):
        value = self.ratio(top, bottom, places)
        self.assertIsInstance(value, str, (top, bottom))
        self.assertEqual(value, written(wanted, places), (top, bottom))

    def test_the_value_keeps_its_trailing_zeros_to_places(self):
        # H12: 0.5430, not 0.543.
        for top, bottom, places, wanted in (("543", "1000", 4, "0.5430"), ("1", "4", 4, "0.2500"),
                                            ("1", "1", 4, "1.0000"), ("0", "7", 4, "0.0000"),
                                            ("-1", "2", 4, "-0.5000"), ("3", "2", 0, "2"),
                                            ("1", "2", 1, "0.5"), ("1", "2", 6, "0.500000"),
                                            ("12393000000", "26885000000", 4, "0.4610")):
            with self.subTest(top=top, bottom=bottom, places=places):
                self.assertEqual(self.ratio(top, bottom, places), wanted)

    def test_the_margins_of_design_part_f(self):
        # McDonald's 2025 EBITDA margin (54.3% in F1) and NVIDIA's operating margin (60.4%).
        value = calc.recompute(item_of("ratio", [("plus", "12393000000"), ("plus", "2199000000"),
                                                 ("over", "26885000000")], 4))
        self.assertEqual(value, "0.5428")
        self.assert_ratio("130387000000", "215938000000", "0.6038")

    def test_minus_inputs_reduce_the_numerator_and_over_inputs_are_added(self):
        value = calc.recompute(item_of("ratio", [("plus", "70"), ("plus", "20"), ("minus", "40"),
                                                 ("over", "150"), ("over", "50")], 4))
        self.assertEqual(value, "0.2500")

    def test_a_tie_is_rounded_to_the_even_digit(self):
        for top, wanted in (("12345", "0.1234"), ("12355", "0.1236"), ("12365", "0.1236"),
                            ("12375", "0.1238"), ("5", "0.0000"), ("15", "0.0002"),
                            ("-12345", "-0.1234"), ("-12355", "-0.1236"), ("-5", "0"), ("-15", "-0.0002")):
            with self.subTest(top=top):
                self.assert_ratio(top, "100000", wanted)

    def test_either_side_of_a_tie_is_rounded_to_the_nearest(self):
        for top, wanted in (("123449", "0.1234"), ("123451", "0.1235"), ("123549", "0.1235"),
                            ("123551", "0.1236"), ("-123451", "-0.1235"), ("-123449", "-0.1234")):
            with self.subTest(top=top):
                self.assert_ratio(top, "1000000", wanted)

    def test_the_division_is_exact_and_rounded_once(self):
        # Forty digits: a quotient cut to a fixed working precision and then rounded lands on
        # the wrong side of each of these.
        scale = "1" + "0" * 40
        self.assert_ratio("12345" + "0" * 34 + "1", scale, "0.1235")     # a hair above a tie
        self.assert_ratio("12354" + "9" * 35, scale, "0.1235")           # a hair below a tie
        self.assert_ratio("12344" + "9" * 35, scale, "0.1234")
        self.assert_ratio("-12345" + "0" * 34 + "1", scale, "-0.1235")
        # Two roundings in a row (to five places, then to four) would give 0.1235 here.
        self.assert_ratio("1234449", "10000000", "0.1234")
        self.assert_ratio("1", "3", "0.3333")
        self.assert_ratio("2", "3", "0.6667")

    def test_places_is_the_item_s_own(self):
        for places, wanted in ((0, "0"), (1, "0.1"), (2, "0.12"), (3, "0.123"), (5, "0.12346"),
                               (6, "0.123457"), (8, "0.12345679")):
            with self.subTest(places=places):
                self.assert_ratio("12345679", "100000000", wanted, places)
        self.assert_ratio("5", "10", "0", 0)      # 0.5 to no places: the even digit
        self.assert_ratio("15", "10", "2", 0)
        self.assert_ratio("25", "10", "2", 0)

    def test_a_zero_denominator_gives_none(self):
        for bottom in ("0", "0.0", "-0", "0.000"):
            with self.subTest(bottom=bottom):
                self.assertIsNone(self.ratio("100", bottom))
        self.assertIsNone(calc.recompute(item_of("ratio", [("plus", "100"), ("over", "5"), ("over", "-5")], 4)))

    def test_a_negative_denominator_gives_none(self):
        for bottom in ("-1", "-0.0001", "-26885000000"):
            with self.subTest(bottom=bottom):
                self.assertIsNone(self.ratio("100", bottom))
                self.assertIsNone(self.ratio("-100", bottom))
        self.assertIsNone(calc.recompute(item_of("ratio", [("plus", "100"), ("over", "5"), ("over", "-6")], 4)))

    def test_the_smallest_positive_denominator_gives_a_value(self):
        self.assert_ratio("1", "0.0001", "10000")
        self.assert_ratio("0.00005", "1", "0")

    def test_a_ratio_that_rounds_to_zero_is_written_without_a_sign(self):
        # H13: `0.0000`, never `-0.0000`.
        for top, bottom, places in (("-5", "100000", 4), ("-0.00004", "1", 4), ("-1", "3", 0),
                                    ("0", "7", 4), ("-0", "7", 4), ("5", "100000", 4)):
            with self.subTest(top=top, bottom=bottom):
                self.assertEqual(self.ratio(top, bottom, places), "0.0000" if places else "0")
        self.assertEqual(calc.recompute(item_of("growth", [("current", "99999"), ("prior", "100000")], 4)),
                         "0.0000")
        self.assertEqual(calc.recompute(item_of("growth", [("current", "100"), ("prior", "100")], 4)), "0.0000")
        self.assert_ratio("0.00015", "1", "0.0002")

    def test_a_zero_or_negative_numerator_over_a_positive_denominator_is_a_value(self):
        self.assert_ratio("0", "26885000000", "0")
        self.assert_ratio("-500", "1000", "-0.5")


class RecomputeGrowthTests(CalcTestCase):
    """CA1: growth is current over prior less one, rounded as a ratio is."""

    def growth(self, current, prior, places=4):
        return calc.recompute(item_of("growth", [("current", current), ("prior", prior)], places))

    def assert_growth(self, current, prior, wanted, places=4):
        value = self.growth(current, prior, places)
        self.assertIsInstance(value, str, (current, prior))
        self.assertEqual(value, written(wanted, places), (current, prior))

    def test_the_value_keeps_its_trailing_zeros_to_places(self):
        for current, prior, places, wanted in (("130497000000", "60922000000", 4, "1.1420"),
                                               ("80", "100", 4, "-0.2000"), ("100", "100", 4, "0.0000"),
                                               ("0", "100", 4, "-1.0000"), ("150", "100", 2, "0.50"),
                                               ("215938000000", "130497000000", 4, "0.6547")):
            with self.subTest(current=current, prior=prior, places=places):
                self.assertEqual(self.growth(current, prior, places), wanted)

    def test_nvidia_s_three_years_of_design_part_f(self):
        # 65.5%, 114.2% and 125.9% in F1, question 3.
        self.assert_growth("215938000000", "130497000000", "0.6547")
        self.assert_growth("130497000000", "60922000000", "1.1420")
        self.assert_growth("60922000000", "26974000000", "1.2585")

    def test_growth_may_be_negative_or_zero(self):
        self.assert_growth("80", "100", "-0.2")
        self.assert_growth("100", "100", "0")
        self.assert_growth("0", "100", "-1")
        self.assert_growth("-50", "100", "-1.5")

    def test_a_tie_is_rounded_to_the_even_digit_once(self):
        for current, wanted in (("112345", "0.1234"), ("112355", "0.1236"), ("87655", "-0.1234"),
                                ("87645", "-0.1236"), ("100005", "0"), ("100015", "0.0002")):
            with self.subTest(current=current):
                self.assert_growth(current, "100000", wanted)
        scale = "1" + "0" * 40
        self.assert_growth("112345" + "0" * 34 + "1", scale, "0.1235")
        self.assert_growth("112354" + "9" * 35, scale, "0.1235")

    def test_places_is_the_item_s_own(self):
        self.assert_growth("215938000000", "130497000000", "0.65", 2)
        self.assert_growth("215938000000", "130497000000", "0.654735", 6)

    def test_a_zero_or_negative_prior_gives_none(self):
        for prior in ("0", "0.0", "-1", "-130497000000"):
            with self.subTest(prior=prior):
                self.assertIsNone(self.growth("215938000000", prior))
                self.assertIsNone(self.growth("-5", prior))

    def test_the_roles_are_read_by_name_not_by_position(self):
        value = calc.recompute(item_of("growth", [("prior", "100"), ("current", "150")], 4))
        self.assertEqual(value, "0.5000")


class RecomputeMalformedTests(CalcTestCase):
    """H12: recompute on a malformed item returns None; it does not raise."""

    def test_an_item_that_cannot_be_computed_gives_none(self):
        plus, over = ("plus", "100"), ("over", "400")
        cases = {
            "no inputs key": {"rule": "sum", "places": None},
            "inputs null": {"rule": "sum", "places": None, "inputs": None},
            "ratio with no inputs key": {"rule": "ratio", "places": 4},
            "unknown rule": item_of("product", [plus, plus]),
            "a tagged rule": item_of("first", [plus]),
            "rule null": item_of(None, [plus]),
            "no rule key": {"places": None, "inputs": item_of("sum", [plus])["inputs"]},
            "ratio with no over input": item_of("ratio", [plus, plus], 4),
            "ratio with no input at all": item_of("ratio", [], 4),
            "growth with no prior input": item_of("growth", [("current", "100")], 4),
            "growth with no input at all": item_of("growth", [], 4),
            "growth with no current input": item_of("growth", [("prior", "100")], 4),
            "sum with no inputs": item_of("sum", []),                               # H13
            "inputs not a list": {"rule": "sum", "places": None, "inputs": "100"},
        }
        for rule, inputs in (("ratio", [plus, over]), ("growth", [("current", "150"), ("prior", "100")])):
            sound = item_of(rule, inputs, 4)
            self.assertIsNotNone(calc.recompute(sound))
            # H12: `places` is required for a ratio and for growth; none is assumed.
            cases[f"{rule} with places null"] = dict(sound, places=None)
            cases[f"{rule} with no places key"] = {key: value for key, value in sound.items() if key != "places"}
            cases[f"{rule} with places as text"] = dict(sound, places="4")
            cases[f"{rule} with a fraction for places"] = dict(sound, places=4.5)
        for rule, inputs, places in (("sum", [plus, ("plus", "50")], None), ("ratio", [plus, over], 4),
                                     ("growth", [("current", "150"), ("prior", "100")], 4)):
            for index in range(len(inputs)):
                for bad in ("n/a", "", "1,000", None):
                    item = item_of(rule, inputs, places)
                    item["inputs"][index]["value"] = bad
                    cases[f"{rule} input {index} valued {bad!r}"] = item
                item = item_of(rule, inputs, places)
                del item["inputs"][index]["value"]
                cases[f"{rule} input {index} with no value"] = item
        for name, item in cases.items():
            with self.subTest(case=name):
                self.assertIsNone(calc.recompute(item))
        # The well-formed neighbours of those cases have a value.
        self.assertEqual(calc.recompute(item_of("sum", [plus, plus])), "200")
        self.assertEqual(calc.recompute(item_of("sum", [plus])), "100")
        self.assertEqual(calc.recompute(item_of("sum", [("minus", "100")])), "-100")
        self.assertEqual(calc.recompute(item_of("ratio", [plus, over], 4)), "0.2500")


class CalcIdTests(CalcTestCase):
    """CA1 and C2: the handle is a function of the item without handle, kind and filed."""

    def item(self):
        return {
            "kind": "evidence", "handle": "C-0000000000000000", "ticker": "MCD", "metric": "ebitda",
            "span": "year", "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "14592000000", "rule": "sum", "version": 1, "places": None,
            "accession": "0000063908-26-000035", "filed": "2026-02-24",
            "inputs": [
                {"role": "plus", "metric": "operating_income", "handle": "F-1111111111111111",
                 "value": "12393000000"},
                {"role": "plus", "metric": "depreciation_amortization", "handle": "F-2222222222222222",
                 "value": "2199000000"},
            ],
        }

    def test_it_is_c_and_sixteen_hexadecimal_digits_of_the_stated_digest(self):
        item = self.item()
        body = {key: item[key] for key in ("ticker", "metric", "span", "period_start", "period_end",
                                           "unit", "value", "rule", "version", "places", "accession",
                                           "inputs")}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                           separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertEqual(calc.calc_id(item), "C-" + digest[:16])
        self.assertRegex(calc.calc_id(item), r"\AC-[0-9a-f]{16}\Z")

    def test_the_same_inputs_give_the_same_handle(self):
        first = calc.calc_id(self.item())
        self.assertEqual(calc.calc_id(self.item()), first)
        self.assertEqual(calc.calc_id(dict(reversed(list(self.item().items())))), first)
        reordered = self.item()
        reordered["inputs"] = [dict(reversed(list(entry.items()))) for entry in reordered["inputs"]]
        self.assertEqual(calc.calc_id(reordered), first)

    def test_handle_kind_and_filed_are_left_out_of_it(self):
        first = calc.calc_id(self.item())
        for key, value in (("handle", "C-ffffffffffffffff"), ("kind", "status"), ("filed", "2027-01-01")):
            with self.subTest(key=key):
                self.assertEqual(calc.calc_id(dict(self.item(), **{key: value})), first)
                without = self.item()
                del without[key]
                self.assertEqual(calc.calc_id(without), first)
        bare = {key: value for key, value in self.item().items() if key not in ("handle", "kind", "filed")}
        self.assertEqual(calc.calc_id(bare), first)

    def test_any_other_difference_gives_another_handle(self):
        first = calc.calc_id(self.item())
        changes = [
            ("ticker", "MCDX"), ("metric", "ebitda_margin"), ("span", "quarter"),
            ("period_start", "2025-01-02"), ("period_end", "2025-12-30"), ("unit", "ratio"),
            ("value", "14592000001"), ("value", "14592000000.0"), ("rule", "ratio"), ("version", 2),
            ("places", 4), ("places", 0), ("accession", "0000063908-26-000036"),
        ]
        seen = {first}
        for key, value in changes:
            with self.subTest(key=key, value=value):
                handle = calc.calc_id(dict(self.item(), **{key: value}))
                self.assertNotIn(handle, seen)
                seen.add(handle)
        for index in (0, 1):
            for key, value in (("role", "minus"), ("metric", "capex"), ("handle", "F-3333333333333333"),
                               ("value", "1")):
                with self.subTest(input=index, key=key):
                    item = self.item()
                    item["inputs"][index][key] = value
                    handle = calc.calc_id(item)
                    self.assertNotIn(handle, seen)
                    seen.add(handle)
        swapped = self.item()
        swapped["inputs"].reverse()
        fewer = self.item()
        fewer["inputs"].pop()
        more = self.item()
        more["inputs"].append({"role": "minus", "metric": "capex", "handle": "F-4444444444444444",
                               "value": "0"})
        for name, item in (("order", swapped), ("fewer", fewer), ("more", more)):
            with self.subTest(inputs=name):
                handle = calc.calc_id(item)
                self.assertNotIn(handle, seen)
                seen.add(handle)

    def test_calc_id_does_not_change_the_item(self):
        item = self.item()
        calc.calc_id(item)
        self.assertEqual(item, self.item())


class FiveFiguresTests(CalcTestCase):
    """CA3 and C1: each figure of today, its arithmetic, unit, inputs and source filing."""

    def test_mcdonald_s_ebitda_for_three_fiscal_years_from_one_call(self):
        # F1, question 1: 13,624,900,000 (2023), 13,809,000,000 (2024), 14,592,000,000 (2025).
        # Each year comes from the report that first held it, and the D&A is the total under
        # the second candidate, not the part under the first (needs FA5, rule largest).
        items = self.calculate(mcd_filings(), "ebitda", None)
        rows = [("0000063908-24-000072", "2024-02-22", Y23, "11646700000", "1978200000", "13624900000"),
                ("0000063908-25-000012", "2025-02-25", Y24, "11712000000", "2097000000", "13809000000"),
                ("0000063908-26-000035", "2026-02-24", Y25, "12393000000", "2199000000", "14592000000")]
        self.assert_items(items, [
            expected("ebitda", period, value, accession, filed, [
                used("plus", "operating_income", accession, period, income),
                used("plus", "depreciation_amortization", accession, period, total, DA_SECOND),
            ]) for accession, filed, period, income, total, value in rows
        ])
        self.assertEqual([item["value"] for item in items], ["13624900000", "13809000000", "14592000000"])

    def test_ebitda_asked_by_date(self):
        accession, filed = "0000063908-26-000035", "2026-02-24"
        items = self.calculate(mcd_filings(), "ebitda", "2025-12-31")
        self.assert_items(items, [expected("ebitda", Y25, "14592000000", accession, filed, [
            used("plus", "operating_income", accession, Y25, "12393000000"),
            used("plus", "depreciation_amortization", accession, Y25, "2199000000", DA_SECOND),
        ])])
        self.assertEqual((items[0]["unit"], items[0]["rule"], items[0]["version"], items[0]["places"]),
                         ("USD", "sum", 1, None))

    def test_ebitda_margin(self):
        accession, filed = "0000063908-26-000035", "2026-02-24"
        items = self.calculate(mcd_filings(), "ebitda_margin", "2025-12-31")
        self.assert_items(items, [expected("ebitda_margin", Y25, "0.5428", accession, filed, [
            used("plus", "operating_income", accession, Y25, "12393000000"),
            used("plus", "depreciation_amortization", accession, Y25, "2199000000", DA_SECOND),
            used("over", "revenue", accession, Y25, "26885000000"),
        ])])
        self.assertEqual((items[0]["unit"], items[0]["rule"], items[0]["version"], items[0]["places"]),
                         ("ratio", "ratio", 1, 4))

    def test_operating_margin(self):
        period = ("2025-01-27", "2026-01-25")
        filings = [filing(K3, "2026-02-25", [fact(OI, period, "130387000000"),
                                             fact(REV, period, "215938000000")], ticker="NVDA")]
        items = self.calculate(filings, "operating_margin", "2026-01-25", tickers=("NVDA",))
        self.assert_items(items, [expected("operating_margin", period, "0.6038", K3, "2026-02-25", [
            used("plus", "operating_income", K3, period, "130387000000"),
            used("over", "revenue", K3, period, "215938000000"),
        ], ticker="NVDA")])
        self.assertEqual((items[0]["unit"], items[0]["rule"], items[0]["places"]), ("ratio", "ratio", 4))

    def test_revenue_growth(self):
        current, prior = ("2025-01-27", "2026-01-25"), ("2024-01-29", "2025-01-26")
        filings = [filing(K3, "2026-02-25", [fact(REV, current, "215938000000"),
                                             fact(REV, prior, "130497000000")], ticker="NVDA")]
        items = self.calculate(filings, "revenue_growth", "2026-01-25", tickers=("NVDA",))
        self.assert_items(items, [expected("revenue_growth", current, "0.6547", K3, "2026-02-25", [
            used("current", "revenue", K3, current, "215938000000"),
            used("prior", "revenue", K3, prior, "130497000000"),
        ], ticker="NVDA")])
        self.assertEqual((items[0]["unit"], items[0]["rule"], items[0]["places"]), ("ratio", "growth", 4))

    def test_free_cash_flow(self):
        # F1, question 4: 182,935,000,000 less 115,948,000,000.
        period = ("2025-07-01", "2026-06-30")
        accession = "0001193125-26-323660"
        filings = [filing(accession, "2026-07-29", [fact(OCF, period, "182935000000"),
                                                    fact(CAPEX, period, "115948000000")], ticker="MSFT")]
        items = self.calculate(filings, "free_cash_flow", "2026-06-30", tickers=("MSFT",))
        self.assert_items(items, [expected("free_cash_flow", period, "66987000000", accession, "2026-07-29", [
            used("plus", "operating_cash_flow", accession, period, "182935000000"),
            used("minus", "capex", accession, period, "115948000000"),
        ], ticker="MSFT")])
        self.assertEqual(items[0]["value"], "66987000000")
        self.assertEqual((items[0]["unit"], items[0]["rule"], items[0]["places"]), ("USD", "sum", None))

    def test_a_negative_sum_is_served_as_it_is(self):
        filings = [filing(K3, "2026-02-01", [fact(OCF, Y25, "-3450000000"), fact(CAPEX, Y25, "2230000000"),
                                             fact(OI, Y25, "-10707000000"), fact(DA_FIRST, Y25, "1836000000")])]
        self.assert_items(self.calculate(filings, "free_cash_flow", "2025-12-31"), [
            expected("free_cash_flow", Y25, "-5680000000", K3, "2026-02-01", [
                used("plus", "operating_cash_flow", K3, Y25, "-3450000000"),
                used("minus", "capex", K3, Y25, "2230000000")])])
        self.assert_items(self.calculate(filings, "ebitda", "2025-12-31"), [
            expected("ebitda", Y25, "-8871000000", K3, "2026-02-01", [
                used("plus", "operating_income", K3, Y25, "-10707000000"),
                used("plus", "depreciation_amortization", K3, Y25, "1836000000")])])

    def test_a_margin_is_rounded_once_half_even_to_four_places(self):
        for income, revenue, wanted in (("12345", "100000", "0.1234"), ("12355", "100000", "0.1236"),
                                        ("-12345", "100000", "-0.1234"), ("0", "100000", "0"),
                                        ("12345" + "0" * 34 + "1", "1" + "0" * 40, "0.1235")):
            with self.subTest(income=income):
                filings = [filing(K3, "2026-02-01", [fact(OI, Y25, income), fact(REV, Y25, revenue)])]
                self.assert_items(self.calculate(filings, "operating_margin", "2025-12-31"), [
                    expected("operating_margin", Y25, wanted, K3, "2026-02-01", [
                        used("plus", "operating_income", K3, Y25, income),
                        used("over", "revenue", K3, Y25, revenue)])])

    def test_every_served_item_recomputes_to_its_own_value_and_handle(self):
        store_filings = mcd_filings()
        for name in ("ebitda", "ebitda_margin", "operating_margin", "revenue_growth"):
            with self.subTest(metric=name):
                items = self.calculate(store_filings, name, None)
                self.assertTrue(items)
                for item in items:
                    self.assertEqual(item["kind"], "evidence")
                    self.assertEqual(calc.recompute(item), item["value"])
                    self.assertEqual(calc.calc_id(item), item["handle"])

    def test_the_span_asked_is_the_span_served(self):
        quarter = ("2025-10-01", "2025-12-31")
        filings = [filing(K3, "2026-01-30", [fact(OI, quarter, "250"), fact(REV, quarter, "1000"),
                                             fact(OI, Y25, "900"), fact(REV, Y25, "4000")], form="10-Q")]
        self.assert_items(
            self.calculate(filings, "operating_margin", "2025-12-31", span="quarter", forms=("10-Q",)),
            [expected("operating_margin", quarter, "0.25", K3, "2026-01-30", [
                used("plus", "operating_income", K3, quarter, "250"),
                used("over", "revenue", K3, quarter, "1000")], span="quarter")])
        self.assert_items(
            self.calculate(filings, "operating_margin", "2025-12-31", span="year", forms=("10-Q",)),
            [expected("operating_margin", Y25, "0.225", K3, "2026-01-30", [
                used("plus", "operating_income", K3, Y25, "900"),
                used("over", "revenue", K3, Y25, "4000")])])


class OneFilingTests(CalcTestCase):
    """C2: all inputs come from one filing, the first by (filed, accession) in which every
    input resolves."""

    def test_the_earliest_complete_filing_gives_every_input(self):
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000")]),                                # no D&A
            filing(K2, "2026-03-01", [fact(OI, Y25, "1100"), fact(DA_FIRST, Y25, "200")]),     # complete
            filing(K3, "2026-04-01", [fact(OI, Y25, "1300"), fact(DA_FIRST, Y25, "400")]),     # later
        ]
        self.assert_items(self.calculate(filings, "ebitda", "2025-12-31"), [
            expected("ebitda", Y25, "1300", K2, "2026-03-01", [
                used("plus", "operating_income", K2, Y25, "1100"),
                used("plus", "depreciation_amortization", K2, Y25, "200")])])

    def test_a_first_reported_input_is_never_mixed_with_another_filing_s(self):
        # The first report has revenue alone; operating income first appears in the second,
        # which restates revenue. The margin is the second report's two figures.
        filings = [
            filing(K1, "2026-02-01", [fact(REV, Y25, "1000")]),
            filing(K2, "2026-03-01", [fact(REV, Y25, "2000"), fact(OI, Y25, "500")]),
        ]
        self.assert_items(self.calculate(filings, "operating_margin", "2025-12-31"), [
            expected("operating_margin", Y25, "0.25", K2, "2026-03-01", [
                used("plus", "operating_income", K2, Y25, "500"),
                used("over", "revenue", K2, Y25, "2000")])])

    def test_inputs_that_never_meet_in_one_filing_are_refused_in_those_words(self):
        # H12: every input resolves in some filing, no single filing holds them all. The status
        # names every input of the figure in definition order.
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000")]),
            filing(K2, "2026-03-01", [fact(DA_FIRST, Y25, "200")]),
        ]
        self.assertEqual(self.calculate(filings, "ebitda", "2025-12-31"), [
            status("inputs not in one filing: operating_income, depreciation_amortization", "ebitda",
                   "2025-12-31")])
        self.assertEqual(self.calculate(filings, "ebitda", None), [])
        self.assertEqual(self.calculate(list(reversed(filings)), "ebitda", "2025-12-31"), [
            status("inputs not in one filing: operating_income, depreciation_amortization", "ebitda",
                   "2025-12-31")])

    def test_every_input_is_named_even_when_two_of_three_share_a_filing(self):
        pairs = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200")]),
            filing(K2, "2026-03-01", [fact(DA_FIRST, Y25, "200"), fact(REV, Y25, "4000")]),
            filing(K3, "2026-04-01", [fact(REV, Y25, "4000"), fact(OI, Y25, "1000")]),
        ]
        wanted = [status("inputs not in one filing: operating_income, depreciation_amortization, revenue",
                         "ebitda_margin", "2025-12-31")]
        self.assertEqual(self.calculate(pairs[1:], "ebitda_margin", "2025-12-31"), wanted)
        self.assertEqual(self.calculate([pairs[0], filing(K4, "2026-05-01", [fact(REV, Y25, "4000")])],
                                        "ebitda_margin", "2025-12-31"), wanted)
        self.assertEqual(self.calculate(pairs[1:], "ebitda_margin", None), [])
        # The figures whose inputs do meet are served from the first filing that holds them.
        self.assertEqual(self.calculate(pairs, "ebitda", "2025-12-31")[0]["accession"], K1)
        self.assertEqual(self.calculate(pairs, "operating_margin", "2025-12-31")[0]["accession"], K3)

    def test_an_input_found_in_no_filing_is_missing_though_the_others_are_apart(self):
        # Revenue is nowhere: that is what is missing, and it is named alone.
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000")]),
            filing(K2, "2026-03-01", [fact(DA_FIRST, Y25, "200")]),
        ]
        self.assertEqual(self.calculate(filings, "ebitda_margin", "2025-12-31"),
                         [status("inputs missing: revenue", "ebitda_margin", "2025-12-31")])

    def test_filing_date_decides_before_accession_and_accession_breaks_a_tie(self):
        def complete(accession, filed, income):
            return filing(accession, filed, [fact(OI, Y25, income), fact(DA_FIRST, Y25, "1")])

        cases = [
            # The higher accession was filed first.
            ([complete(K1, "2026-03-01", "100"), complete(K4, "2026-02-01", "400")], K4, "401"),
            ([complete(K4, "2026-02-01", "400"), complete(K1, "2026-03-01", "100")], K4, "401"),
            # The same day: the lower accession.
            ([complete(K3, "2026-02-01", "300"), complete(K2, "2026-02-01", "200")], K2, "201"),
            ([complete(K2, "2026-02-01", "200"), complete(K3, "2026-02-01", "300")], K2, "201"),
        ]
        for index, (filings, accession, value) in enumerate(cases):
            with self.subTest(case=index):
                item = self.calculate(filings, "ebitda", "2025-12-31")[0]
                self.assertEqual((item["kind"], item["accession"], item["value"]),
                                 ("evidence", accession, value))

    def test_a_later_restatement_does_not_change_the_figure(self):
        # C6, row 10: 13,624,900,000 as first reported, where the 2026 report prints whole millions.
        item = self.calculate(mcd_filings(), "ebitda", "2023-12-31")[0]
        self.assertEqual((item["value"], item["accession"], item["filed"]),
                         ("13624900000", "0000063908-24-000072", "2024-02-22"))
        self.assertEqual([entry["value"] for entry in item["inputs"]], ["11646700000", "1978200000"])

    def test_only_filings_of_the_forms_in_scope_are_tried(self):
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200")], form="10-Q"),
            filing(K2, "2026-03-01", [fact(OI, Y25, "1100")], form="10-K"),
            filing(K3, "2026-04-01", [fact(OI, Y25, "1300"), fact(DA_FIRST, Y25, "400")], form="10-K"),
        ]
        cases = [(("10-K",), K3, "1700"), (("10-Q",), K1, "1200"), (("10-K", "10-Q"), K1, "1200")]
        for forms, accession, value in cases:
            with self.subTest(forms=forms):
                item = self.calculate(filings, "ebitda", "2025-12-31", forms=forms)[0]
                self.assertEqual((item["kind"], item["accession"], item["value"]),
                                 ("evidence", accession, value))
        only_income = [filings[1], filings[0]]
        self.assertEqual(self.calculate(only_income, "ebitda", "2025-12-31", forms=("10-K",)),
                         [status("inputs missing: depreciation_amortization", "ebitda", "2025-12-31")])

    def test_another_company_s_filing_never_supplies_an_input(self):
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000")], ticker="AAA"),
            filing(K2, "2026-02-01", [fact(DA_FIRST, Y25, "200")], ticker="BBB"),
        ]
        self.assertEqual(self.calculate(filings, "ebitda", "2025-12-31", tickers=("AAA", "BBB")), [
            status("inputs missing: depreciation_amortization", "ebitda", "2025-12-31", ticker="AAA"),
            status("inputs missing: operating_income", "ebitda", "2025-12-31", ticker="BBB"),
        ])
        self.assertEqual(self.calculate(filings, "ebitda", None, tickers=("AAA", "BBB")), [])

    def test_within_the_filing_each_input_is_picked_by_its_own_metric_s_rule(self):
        # Revenue is rule first: the first candidate, though the lower one is larger.
        second = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
        filings = [filing(K3, "2026-02-01", [fact(second, Y25, "8000"), fact(REV, Y25, "4000"),
                                             fact(OI, Y25, "1000")])]
        self.assert_items(self.calculate(filings, "operating_margin", "2025-12-31"), [
            expected("operating_margin", Y25, "0.25", K3, "2026-02-01", [
                used("plus", "operating_income", K3, Y25, "1000"),
                used("over", "revenue", K3, Y25, "4000")])])

    def test_depreciation_is_the_largest_candidate_of_the_filing(self):
        # D78's McDonald's trap, needs FA5: 457 under the first candidate, 2,199 under the second.
        filings = [filing(K3, "2026-02-24", [fact(DA_FIRST, Y25, "457000000"), fact(OI, Y25, "12393000000"),
                                             fact(DA_SECOND, Y25, "2199000000")])]
        self.assert_items(self.calculate(filings, "ebitda", "2025-12-31"), [
            expected("ebitda", Y25, "14592000000", K3, "2026-02-24", [
                used("plus", "operating_income", K3, Y25, "12393000000"),
                used("plus", "depreciation_amortization", K3, Y25, "2199000000", DA_SECOND)])])


    def test_the_largest_candidate_wins_whichever_tag_it_stands_under(self):
        # The amounts the other way round: now the first candidate is the total.
        filings = [filing(K3, "2026-02-24", [fact(DA_SECOND, Y25, "457000000"), fact(OI, Y25, "12393000000"),
                                             fact(DA_FIRST, Y25, "2199000000")])]
        self.assert_items(self.calculate(filings, "ebitda", "2025-12-31"), [
            expected("ebitda", Y25, "14592000000", K3, "2026-02-24", [
                used("plus", "operating_income", K3, Y25, "12393000000"),
                used("plus", "depreciation_amortization", K3, Y25, "2199000000", DA_FIRST)])])


class DefinitionDrivenTests(CalcTestCase):
    """H6: the formulas are the definitions given to `calculate`, not names known to the code."""

    FACTS = [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200"), fact(REV, Y25, "4000"),
             fact(OCF, Y25, "900"), fact(CAPEX, Y25, "300"), fact(REV, Y24, "3000")]

    def run_with(self, metrics, name, period_end="2025-12-31"):
        db = self.db([filing(K3, "2026-02-01", self.FACTS)])
        return calc.calculate(db, metrics, name, ["MCD"], "year", period_end, ["10-K"])

    def test_a_figure_under_a_new_name_is_computed_from_its_own_definition(self):
        metrics = json.loads(json.dumps(METRICS))
        metrics["cash_margin"] = {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                                  "plus": ["operating_cash_flow"], "minus": ["capex"], "over": ["revenue"],
                                  "places": 2}
        metrics["outlay"] = {"kind": "calculated", "unit": "USD", "rule": "sum",
                             "plus": ["capex", "depreciation_amortization"], "minus": ["operating_income"]}
        metrics["income_growth"] = {"kind": "calculated", "unit": "ratio", "rule": "growth",
                                    "of": "operating_income", "places": 1}
        (margin,) = self.run_with(metrics, "cash_margin")
        self.assertEqual((margin["value"], margin["unit"], margin["rule"], margin["places"], margin["metric"]),
                         ("0.15", "ratio", "ratio", 2, "cash_margin"))
        self.assertEqual([(entry["role"], entry["metric"], entry["value"]) for entry in margin["inputs"]],
                         [("plus", "operating_cash_flow", "900"), ("minus", "capex", "300"),
                          ("over", "revenue", "4000")])
        self.assertEqual(margin["handle"], own_calc_id(margin))
        (outlay,) = self.run_with(metrics, "outlay")
        self.assertEqual((outlay["value"], outlay["places"]), ("-500", None))
        self.assertEqual([(entry["role"], entry["metric"]) for entry in outlay["inputs"]],
                         [("plus", "capex"), ("plus", "depreciation_amortization"), ("minus", "operating_income")])
        self.assertEqual(self.run_with(metrics, "income_growth"),
                         [status("inputs missing: operating_income", "income_growth", "2025-12-31")])

    def test_a_changed_definition_of_a_known_name_changes_the_figure(self):
        metrics = json.loads(json.dumps(METRICS))
        metrics["ebitda_margin"]["places"] = 2
        metrics["ebitda"]["plus"] = ["operating_income"]
        metrics["ebitda"]["minus"] = ["depreciation_amortization"]
        metrics["operating_margin"]["unit"] = "share"
        metrics["revenue_growth"]["places"] = 1
        self.assertEqual(self.run_with(metrics, "ebitda_margin")[0]["value"], "0.30")
        self.assertEqual(self.run_with(metrics, "ebitda")[0]["value"], "800")
        self.assertEqual(self.run_with(metrics, "operating_margin")[0]["unit"], "share")
        self.assertEqual(self.run_with(metrics, "revenue_growth")[0]["value"], "0.3")
        # The definitions given are not changed by the call.
        before = json.loads(json.dumps(metrics))
        self.run_with(metrics, "ebitda_margin")
        self.assertEqual(metrics, before)

    def test_a_missing_input_is_named_by_the_definition_s_own_order(self):
        metrics = json.loads(json.dumps(METRICS))
        metrics["ebitda"]["plus"] = ["depreciation_amortization", "operating_income"]
        db = self.db([filing(K3, "2026-02-01", [fact(REV, Y25, "4000")])])
        self.assertEqual(calc.calculate(db, metrics, "ebitda", ["MCD"], "year", "2025-12-31", ["10-K"]),
                         [status("inputs missing: depreciation_amortization, operating_income", "ebitda",
                                 "2025-12-31")])


class MissingInputTests(CalcTestCase):
    """H2, the owner's ruling: a figure with any input missing is refused with a status that
    names each missing input, `inputs missing: <metric>, ...`, and is never estimated."""

    FACTS = {
        "operating_income": fact(OI, Y25, "12393000000"),
        "depreciation_amortization": fact(DA_FIRST, Y25, "2199000000"),
        "revenue": fact(REV, Y25, "26885000000"),
        "operating_cash_flow": fact(OCF, Y25, "9000000000"),
        "capex": fact(CAPEX, Y25, "3000000000"),
    }
    INPUTS = {
        "ebitda": ["operating_income", "depreciation_amortization"],
        "ebitda_margin": ["operating_income", "depreciation_amortization", "revenue"],
        "operating_margin": ["operating_income", "revenue"],
        "free_cash_flow": ["operating_cash_flow", "capex"],
    }

    def test_every_combination_of_missing_inputs_is_named_in_definition_order(self):
        for name, inputs in self.INPUTS.items():
            for mask in range(1, 2 ** len(inputs)):
                missing = [metric for index, metric in enumerate(inputs) if mask >> index & 1]
                present = [metric for metric in self.FACTS if metric not in missing]
                with self.subTest(metric=name, missing=missing):
                    filings = [filing(K3, "2026-02-24", [self.FACTS[metric] for metric in present])]
                    self.assertEqual(self.calculate(filings, name, "2025-12-31"),
                                     [status("inputs missing: " + ", ".join(missing), name, "2025-12-31")])

    def test_the_exact_words_for_each_figure_with_nothing_reported(self):
        # A company in the store with no fact for the period asked.
        filings = [filing(K3, "2026-02-24", [fact(REV, Y23, "1"), fact(OI, Y23, "1")])]
        wanted = {
            "ebitda": "inputs missing: operating_income, depreciation_amortization",
            "ebitda_margin": "inputs missing: operating_income, depreciation_amortization, revenue",
            "operating_margin": "inputs missing: operating_income, revenue",
            "free_cash_flow": "inputs missing: operating_cash_flow, capex",
            "revenue_growth": "inputs missing: revenue",
        }
        for name, text in wanted.items():
            with self.subTest(metric=name):
                self.assertEqual(self.calculate(filings, name, "2025-12-31"),
                                 [status(text, name, "2025-12-31")])

    def test_a_bank_with_no_operating_income_is_told_so(self):
        # F1, question 5, and C2: `inputs missing: operating_income`.
        filings = [filing(K3, "2026-02-20", [fact(DA_FIRST, Y25, "7000000000"),
                                             fact(REV, Y25, "182447000000")], ticker="JPM")]
        for name in ("ebitda", "ebitda_margin", "operating_margin"):
            with self.subTest(metric=name):
                self.assertEqual(self.calculate(filings, name, "2025-12-31", tickers=("JPM",)),
                                 [status("inputs missing: operating_income", name, "2025-12-31", ticker="JPM")])

    def test_a_company_that_tags_no_total_for_depreciation_is_told_so(self):
        # C5: Alphabet and others tag the parts only; the sum of parts is refused.
        filings = [filing(K3, "2026-02-01", [
            fact(OI, Y25, "1000"), fact(REV, Y25, "4000"), fact("us-gaap:Depreciation", Y25, "150"),
            fact("us-gaap:AmortizationOfIntangibleAssets", Y25, "50")])]
        for name in ("ebitda", "ebitda_margin"):
            with self.subTest(metric=name):
                self.assertEqual(self.calculate(filings, name, "2025-12-31"),
                                 [status("inputs missing: depreciation_amortization", name, "2025-12-31")])

    def test_an_input_that_cannot_be_picked_is_missing_whatever_the_cause(self):
        member = [["us-gaap:StatementBusinessSegmentsAxis", "us-gaap:OperatingSegmentsMember"]]
        causes = [
            ("conflicting values", fact(DA_FIRST, Y25, "200", conflict=True)),
            ("a member only", fact(DA_FIRST, Y25, "200", members=member)),
            ("another currency", fact(DA_FIRST, Y25, "200", numerator=EUR)),
            ("a unit with a denominator", fact(DA_FIRST, Y25, "200", denominator=SHARES)),
            ("another period end", fact(DA_FIRST, ("2025-01-01", "2025-12-30"), "200")),
            ("the year before", fact(DA_FIRST, Y24, "200")),
            ("a quarter ending that day", fact(DA_FIRST, ("2025-10-01", "2025-12-31"), "200")),
            ("nine months ending that day", fact(DA_FIRST, ("2025-04-01", "2025-12-31"), "200")),
            ("an instant that day", fact(DA_FIRST, (None, "2025-12-31"), "200")),
            ("a tag that is not a candidate", fact("us-gaap:Depreciation", Y25, "200")),
        ]
        for cause, row in causes:
            with self.subTest(cause=cause):
                filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000"), fact(REV, Y25, "4000"), row])]
                self.assertEqual(self.calculate(filings, "ebitda", "2025-12-31"),
                                 [status("inputs missing: depreciation_amortization", "ebitda", "2025-12-31")])
                self.assertEqual(self.calculate(filings, "ebitda_margin", "2025-12-31"),
                                 [status("inputs missing: depreciation_amortization", "ebitda_margin",
                                         "2025-12-31")])
                self.assertEqual(self.calculate(filings, "ebitda", None), [])

    def test_a_depreciation_figure_that_is_not_above_zero_is_missing(self):
        # A3 and part B2 (KKR), needs FA6: `positive` makes the fact ineligible.
        for value in ("-1906000000", "0"):
            with self.subTest(value=value):
                filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, value)])]
                self.assertEqual(self.calculate(filings, "ebitda", "2025-12-31"),
                                 [status("inputs missing: depreciation_amortization", "ebitda", "2025-12-31")])

    def test_a_refusal_carries_no_value_and_no_handle(self):
        filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000"), fact(REV, Y25, "4000")])]
        for name in ("ebitda", "ebitda_margin", "free_cash_flow"):
            with self.subTest(metric=name):
                (item,) = self.calculate(filings, name, "2025-12-31")
                self.assertEqual(set(item), {"kind", "status", "ticker", "metric", "span", "period_end"})
                self.assertEqual(item["kind"], "status")

    def test_the_period_asked_is_exact(self):
        filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200")])]
        for asked in ("2025-12-30", "2026-01-01", "2024-12-31", "2026-12-31", "2026-02-01"):
            with self.subTest(asked=asked):
                self.assertEqual(self.calculate(filings, "ebitda", asked), [
                    status("inputs missing: operating_income, depreciation_amortization", "ebitda", asked)])
        self.assertEqual(self.calculate(filings, "ebitda", "2025-12-31")[0]["kind"], "evidence")

    def test_the_span_asked_is_matched(self):
        filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200")])]
        filings[0]["facts"].append(fact(REV, Y25, "4000"))
        self.assertEqual(self.calculate(filings, "operating_margin", "2025-12-31", span="quarter"), [
            status("inputs missing: operating_income, revenue", "operating_margin", "2025-12-31",
                   span="quarter")])

    def test_with_no_date_only_the_periods_with_a_value_are_listed(self):
        filings = [filing(K3, "2026-02-01", [
            fact(OI, Y23, "900"), fact(DA_FIRST, Y23, "100"),
            fact(OI, Y24, "950"),                                   # 2024: no D&A
            fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200"),
        ])]
        items = self.calculate(filings, "ebitda", None)
        self.assertEqual([(item["kind"], item["period_end"], item["value"]) for item in items],
                         [("evidence", "2023-12-31", "1000"),
                          ("evidence", "2025-12-31", "1200")])
        self.assertEqual(self.calculate(filings, "ebitda", "2024-12-31"),
                         [status("inputs missing: depreciation_amortization", "ebitda", "2024-12-31")])

    def test_each_company_asked_by_date_gets_its_own_answer(self):
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200")], ticker="AAA"),
            filing(K2, "2026-02-01", [fact(DA_FIRST, Y25, "200")], ticker="BBB"),
            filing(K3, "2026-02-01", [fact(REV, Y25, "200")], ticker="CCC"),
        ]
        items = self.calculate(filings, "ebitda", "2025-12-31", tickers=("CCC", "AAA", "BBB"))
        self.assertEqual([(item["ticker"], item["kind"]) for item in items],
                         [("AAA", "evidence"), ("BBB", "status"), ("CCC", "status")])
        self.assertEqual(items[1:], [
            status("inputs missing: operating_income", "ebitda", "2025-12-31", ticker="BBB"),
            status("inputs missing: operating_income, depreciation_amortization", "ebitda", "2025-12-31",
                   ticker="CCC"),
        ])


class DenominatorTests(CalcTestCase):
    """C2: a zero or negative denominator gives the status `zero denominator`."""

    def test_a_zero_or_negative_revenue_refuses_both_margins(self):
        for revenue in ("0", "0.00", "-1", "-26885000000"):
            filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200"),
                                                 fact(REV, Y25, revenue)])]
            for name in ("operating_margin", "ebitda_margin"):
                with self.subTest(revenue=revenue, metric=name):
                    self.assertEqual(self.calculate(filings, name, "2025-12-31"),
                                     [status("zero denominator", name, "2025-12-31")])
                    self.assertEqual(self.calculate(filings, name, None), [])
            # The sum that needs no division is still served.
            self.assertEqual(self.calculate(filings, "ebitda", "2025-12-31")[0]["kind"], "evidence")

    def test_a_zero_or_negative_prior_year_refuses_growth(self):
        for prior in ("0", "-500"):
            with self.subTest(prior=prior):
                filings = [filing(K3, "2026-02-01", [fact(REV, Y25, "1000"), fact(REV, Y24, prior)])]
                self.assertEqual(self.calculate(filings, "revenue_growth", "2025-12-31"),
                                 [status("zero denominator", "revenue_growth", "2025-12-31")])
                self.assertEqual(self.calculate(filings, "revenue_growth", None), [])

    def test_the_first_complete_filing_decides_even_when_its_denominator_is_zero(self):
        # "The first filing in which every input resolves gives the value": a later filing is
        # not searched for a denominator that works.
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1000"), fact(REV, Y25, "0")]),
            filing(K2, "2026-03-01", [fact(OI, Y25, "1000"), fact(REV, Y25, "4000")]),
        ]
        self.assertEqual(self.calculate(filings, "operating_margin", "2025-12-31"),
                         [status("zero denominator", "operating_margin", "2025-12-31")])
        # With no date the period is not listed at all: the later filing's margin is not served.
        self.assertEqual(self.calculate(filings, "operating_margin", None), [])
        self.assertEqual(self.calculate(list(reversed(filings)), "operating_margin", None), [])

    def test_a_missing_denominator_is_named_as_missing_not_as_zero(self):
        filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "1000")])]
        self.assertEqual(self.calculate(filings, "operating_margin", "2025-12-31"),
                         [status("inputs missing: revenue", "operating_margin", "2025-12-31")])

    def test_a_zero_numerator_is_a_value(self):
        filings = [filing(K3, "2026-02-01", [fact(OI, Y25, "0"), fact(REV, Y25, "4000")])]
        self.assert_items(self.calculate(filings, "operating_margin", "2025-12-31"), [
            expected("operating_margin", Y25, "0", K3, "2026-02-01", [
                used("plus", "operating_income", K3, Y25, "0"),
                used("over", "revenue", K3, Y25, "4000")])])


class GrowthTests(CalcTestCase):
    """C2 and CA2: the prior year is the revenue fact of the same filing whose period ends the
    day before the current period starts; by date range, never by position or calendar year."""

    N24 = ("2023-01-30", "2024-01-28")
    N25 = ("2024-01-29", "2025-01-26")
    N26 = ("2025-01-27", "2026-01-25")

    def nvidia(self):
        return [
            filing(K1, "2024-02-21", [fact(REV, self.N24, "60922000000"),
                                      fact(REV, ("2022-01-31", "2023-01-29"), "26974000000")], ticker="NVDA"),
            filing(K2, "2025-02-26", [fact(REV, self.N25, "130497000000"),
                                      fact(REV, self.N24, "60922000000")], ticker="NVDA"),
            filing(K3, "2026-02-25", [fact(REV, self.N26, "215938000000"), fact(REV, self.N25, "130497000000"),
                                      fact(REV, self.N24, "60922000000")], ticker="NVDA"),
        ]

    def test_three_years_each_from_the_report_that_first_held_the_year(self):
        # F1, question 3: 65.5% for the year ended 2026-01-25, 114.2% and 125.9% before it. The
        # oldest year in the store has no year before it in any filing and is not listed.
        items = self.calculate(self.nvidia(), "revenue_growth", None, tickers=("NVDA",))
        self.assertEqual(
            [(item["kind"], item["period_end"], item["value"], item["accession"]) for item in items],
            [("evidence", "2024-01-28", "1.2585", K1),
             ("evidence", "2025-01-26", "1.1420", K2),
             ("evidence", "2026-01-25", "0.6547", K3)])
        self.assert_evidence(items[1], expected("revenue_growth", self.N25, "1.1420", K2, "2025-02-26", [
            used("current", "revenue", K2, self.N25, "130497000000"),
            used("prior", "revenue", K2, self.N24, "60922000000")], ticker="NVDA"))
        self.assertEqual(self.calculate(self.nvidia(), "revenue_growth", "2023-01-29", tickers=("NVDA",)),
                         [status("inputs missing: revenue", "revenue_growth", "2023-01-29", ticker="NVDA")])

    def test_the_prior_year_is_never_taken_from_another_filing(self):
        filings = [
            filing(K1, "2025-02-01", [fact(REV, Y24, "800")]),
            filing(K2, "2026-02-01", [fact(REV, Y25, "1000")]),              # no comparative
        ]
        # H13: the year before is held by another filing only. Refused, never mixed.
        self.assertEqual(self.calculate(filings, "revenue_growth", "2025-12-31"),
                         [status("inputs not in one filing: revenue", "revenue_growth", "2025-12-31")])
        self.assertEqual(self.calculate(list(reversed(filings)), "revenue_growth", "2025-12-31"),
                         [status("inputs not in one filing: revenue", "revenue_growth", "2025-12-31")])
        self.assertEqual(self.calculate(filings, "revenue_growth", None), [])
        # A later report holding both years is the first complete one.
        filings.append(filing(K3, "2027-02-01", [fact(REV, Y25, "1200"), fact(REV, Y24, "1000")]))
        self.assert_items(self.calculate(filings, "revenue_growth", "2025-12-31"), [
            expected("revenue_growth", Y25, "0.2", K3, "2027-02-01", [
                used("current", "revenue", K3, Y25, "1200"),
                used("prior", "revenue", K3, Y24, "1000")])])

    def test_the_prior_year_must_end_the_day_before_the_current_one_starts(self):
        current = ("2025-01-27", "2026-01-25")
        for name, prior in (("two days before", ("2024-01-28", "2025-01-25")),
                            ("the same day", ("2024-01-30", "2025-01-27")),
                            ("a week before", ("2024-01-22", "2025-01-19")),
                            ("two years back", ("2023-01-30", "2024-01-28"))):
            with self.subTest(prior=name):
                filings = [filing(K3, "2026-02-25", [fact(REV, current, "1000"), fact(REV, prior, "800")])]
                self.assertEqual(self.calculate(filings, "revenue_growth", "2026-01-25"),
                                 [status("inputs missing: revenue", "revenue_growth", "2026-01-25")])
        filings = [filing(K3, "2026-02-25", [fact(REV, current, "1000"),
                                             fact(REV, ("2024-01-29", "2025-01-26"), "800")])]
        self.assertEqual(self.calculate(filings, "revenue_growth", "2026-01-25")[0]["value"],
                         "0.2500")

    def test_the_year_before_is_a_fiscal_year_not_any_period_ending_that_day(self):
        # The prior input is revenue's pick for the span asked. A quarter or nine months that
        # end the day before the current year starts are not a year before.
        for name, prior in (("a quarter", ("2024-10-01", "2024-12-31")),
                            ("nine months", ("2024-04-01", "2024-12-31")),
                            ("an instant", (None, "2024-12-31"))):
            with self.subTest(prior=name):
                filings = [filing(K3, "2026-02-01", [fact(REV, Y25, "1000"), fact(REV, prior, "250")])]
                self.assertEqual(self.calculate(filings, "revenue_growth", "2025-12-31"),
                                 [status("inputs missing: revenue", "revenue_growth", "2025-12-31")])
                self.assertEqual(self.calculate(filings, "revenue_growth", None), [])

    def test_the_year_before_is_picked_by_revenue_s_own_rule(self):
        # Rule first: the first candidate, though a lower candidate for that year is larger and
        # stands earlier in the filing.
        second = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
        filings = [filing(K3, "2026-02-01", [fact(second, Y24, "900"), fact(REV, Y25, "1000"),
                                             fact(REV, Y24, "800"), fact(second, Y25, "1500")])]
        self.assert_items(self.calculate(filings, "revenue_growth", "2025-12-31"), [
            expected("revenue_growth", Y25, "0.2500", K3, "2026-02-01", [
                used("current", "revenue", K3, Y25, "1000"),
                used("prior", "revenue", K3, Y24, "800")])])

    def test_a_gap_of_a_year_is_not_bridged(self):
        # 2023 and 2025 in one filing, no 2024: the year before 2025 is missing, not 2023.
        filings = [filing(K3, "2026-02-01", [fact(REV, Y25, "1500"), fact(REV, Y23, "600")])]
        self.assertEqual(self.calculate(filings, "revenue_growth", "2025-12-31"),
                         [status("inputs missing: revenue", "revenue_growth", "2025-12-31")])
        self.assertEqual(self.calculate(filings, "revenue_growth", None), [])

    def test_the_year_before_is_found_by_its_dates_among_several_years(self):
        # Three years in one filing, stored oldest last: the middle one is the prior year.
        filings = [filing(K3, "2026-02-01", [fact(REV, Y25, "1500"), fact(REV, Y23, "600"),
                                             fact(REV, Y24, "1000")])]
        self.assert_items(self.calculate(filings, "revenue_growth", "2025-12-31"), [
            expected("revenue_growth", Y25, "0.5", K3, "2026-02-01", [
                used("current", "revenue", K3, Y25, "1500"),
                used("prior", "revenue", K3, Y24, "1000")])])
        items = self.calculate(filings, "revenue_growth", None)
        self.assertEqual([(item["period_end"], item["value"]) for item in items],
                         [("2024-12-31", "0.6667"), ("2025-12-31", "0.5000")])

    def test_two_fiscal_years_ending_in_one_calendar_year(self):
        # Part D: Textron's years ended 2022-01-01 and 2022-12-31.
        first, second = ("2021-01-03", "2022-01-01"), ("2022-01-02", "2022-12-31")
        before = ("2019-12-29", "2021-01-02")
        filings = [filing(K3, "2023-02-01", [fact(REV, second, "1100"), fact(REV, first, "1000"),
                                             fact(REV, before, "800")], ticker="TXT")]
        items = self.calculate(filings, "revenue_growth", None, tickers=("TXT",))
        self.assertEqual([(item["period_start"], item["period_end"], item["value"]) for item in items],
                         [("2021-01-03", "2022-01-01", "0.2500"),
                          ("2022-01-02", "2022-12-31", "0.1000")])

    def test_a_prior_year_that_cannot_be_picked_is_missing(self):
        cases = [("conflict", fact(REV, Y24, "800", conflict=True)),
                 ("another currency", fact(REV, Y24, "800", numerator=EUR)),
                 ("a member only", fact(REV, Y24, "800", members=[["a:Axis", "a:Member"]]))]
        for name, prior in cases:
            with self.subTest(prior=name):
                filings = [filing(K3, "2026-02-01", [fact(REV, Y25, "1000"), prior])]
                self.assertEqual(self.calculate(filings, "revenue_growth", "2025-12-31"),
                                 [status("inputs missing: revenue", "revenue_growth", "2025-12-31")])


class QuarterTests(CalcTestCase):
    """H12, H13 and part D: growth is year on year only, and a tagged metric marked
    `annual_only` (operating cash flow, capital expenditure, depreciation and amortisation) makes
    every figure built on it `not available by quarter` when asked by quarter with a date."""

    Q4, Q3 = ("2025-10-01", "2025-12-31"), ("2025-07-01", "2025-09-30")
    Q4_BEFORE = ("2024-10-01", "2024-12-31")
    REFUSED = ("revenue_growth", "free_cash_flow", "ebitda", "ebitda_margin")

    def filings(self):
        # Quarter-long facts for every input, so nothing is missing: the refusal is the rule's.
        return [filing(K3, "2026-01-30", [
            fact(REV, self.Q4, "1100"), fact(REV, self.Q3, "1000"), fact(REV, self.Q4_BEFORE, "800"),
            fact(OCF, self.Q4, "500"), fact(CAPEX, self.Q4, "200"), fact(DA_FIRST, self.Q4, "55"),
            fact(OI, self.Q4, "275"), fact(REV, Y25, "4000"), fact(REV, Y24, "3200"),
            fact(OCF, Y25, "1800"), fact(CAPEX, Y25, "700"), fact(OI, Y25, "1000"), fact(DA_FIRST, Y25, "200"),
        ], form="10-Q")]

    def ask(self, name, period_end, span="quarter", metrics=METRICS, tickers=("MCD",)):
        return calc.calculate(self.db(self.filings()), metrics, name, list(tickers), span, period_end,
                              ["10-Q"])

    def test_the_four_figures_are_refused_by_quarter_though_every_input_is_there(self):
        for name in self.REFUSED:
            with self.subTest(metric=name):
                self.assertEqual(self.ask(name, "2025-12-31"),
                                 [status("not available by quarter", name, "2025-12-31", span="quarter")])
                # No status item when no date was asked (H12).
                self.assertEqual(self.ask(name, None), [])
                # Also for a date on which the store holds nothing.
                self.assertEqual(self.ask(name, "2026-03-31"),
                                 [status("not available by quarter", name, "2026-03-31", span="quarter")])

    def test_the_refusal_has_the_six_status_keys_for_each_company_asked(self):
        items = self.ask("ebitda", "2025-12-31", tickers=("ZZZ", "MCD"))
        self.assertEqual(items, [
            status("not available by quarter", "ebitda", "2025-12-31", span="quarter", ticker="MCD"),
            status("not available by quarter", "ebitda", "2025-12-31", span="quarter", ticker="ZZZ")])
        self.assertEqual(set(items[0]), {"kind", "status", "ticker", "metric", "span", "period_end"})

    def test_the_same_figures_by_year_and_a_margin_by_quarter_are_served(self):
        for name, value in (("revenue_growth", "0.2500"), ("free_cash_flow", "1100"), ("ebitda", "1200"),
                            ("ebitda_margin", "0.3000")):
            with self.subTest(metric=name):
                self.assertEqual(self.ask(name, "2025-12-31", span="year")[0]["value"], value)
        self.assertEqual(self.ask("operating_margin", "2025-12-31")[0]["value"], "0.2500")

    def test_the_mark_on_the_input_decides_not_the_name_of_the_figure(self):
        # Without the mark on depreciation, EBITDA by quarter is computed from the quarter's facts.
        unmarked = json.loads(json.dumps(METRICS))
        del unmarked["depreciation_amortization"]["annual_only"]
        (item,) = self.ask("ebitda", "2025-12-31", metrics=unmarked)
        self.assertEqual((item["kind"], item["value"], item["span"]), ("evidence", "330", "quarter"))
        unmarked["depreciation_amortization"]["annual_only"] = False
        self.assertEqual(self.ask("ebitda", "2025-12-31", metrics=unmarked)[0]["value"], "330")
        # With the mark on operating income, the operating margin by quarter is refused.
        marked = json.loads(json.dumps(METRICS))
        marked["operating_income"]["annual_only"] = True
        self.assertEqual(self.ask("operating_margin", "2025-12-31", metrics=marked),
                         [status("not available by quarter", "operating_margin", "2025-12-31", span="quarter")])
        self.assertEqual(self.ask("operating_margin", "2025-12-31", span="year", metrics=marked)[0]["value"],
                         "0.2500")
        # A mark on the denominator or on a minus input counts as well.
        marked = json.loads(json.dumps(METRICS))
        marked["revenue"]["annual_only"] = True
        self.assertEqual(self.ask("operating_margin", "2025-12-31", metrics=marked),
                         [status("not available by quarter", "operating_margin", "2025-12-31", span="quarter")])
        # Growth is refused by quarter whatever its metric is marked.
        self.assertEqual(self.ask("revenue_growth", "2025-12-31", metrics=unmarked),
                         [status("not available by quarter", "revenue_growth", "2025-12-31", span="quarter")])


# ---------------------------------------------------------------------------------------------
# CA4: a refused input is named with its cause
# ---------------------------------------------------------------------------------------------

SECOND_REV = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
# design-v1-s4b.md part C2, exactly, for the three inputs these tests refuse.
LABELLED = json.loads(json.dumps(METRICS))
LABELLED["revenue"].update({"statements": ["income"], "label": {
    "accept": [r"\b(revenues?|sales)\b"],
    "reject": [r"\bcosts?\b", r"\bsegments?\b", r"\b(deferred|unearned|intersegment)\b",
               r"\bfrom related part", r"\bpre tax\b", r"\b(percent|growth|change)\b",
               r"\bby (product|geograph|timing|segment)", r"\bcontracts? with customers\b"]}})
LABELLED["operating_income"].update({"statements": ["income"], "statement_required": True, "label": {
    "accept": [r"\b(operating (income|profit|earnings|loss)|(income|earnings|profit|loss)"
               r"( loss| income| earnings)? from operations)\b"],
    "reject": [r"\bsegments?\b",
               r"\b(before|excluding|adjusted|margin|other operating income|non gaap)\b"]}})
LABELLED["depreciation_amortization"].update({
    "statements": ["cash_flow", "income"], "label_strict": True, "label": {
        "accept": [r"depreciation.*amortization", r"amortization.*depreciation", r"\bdd&a\b",
                   r"depreciation( and)? depletion"],
        "reject": [r"\b(excluding|accumulated|impairments?|write offs?)\b", r"\bsegments?\b",
                   r"amortization of (property|premises)(?!.*(intangib|other|content))"]}})

INCOME_TITLE = "Consolidated Statements of Income"
P25 = "2025-12-31"
H1, H2, H3 = "0000773840-26-000013", "0000773840-27-000011", "0000773840-28-000009"


def tagged(tag, text, context="fy", unit="usd"):
    """A figure in millions, as a statement prints it."""
    return (f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="{unit}" '
            f'scale="6">{text}</ix:nonFraction>')


def page(accession, rows, *, filed="2026-02-14", title=INCOME_TITLE, sentence="", ticker="HON"):
    """A filing with one table. Each row is (the label printed in its first cell, a figure).
    `title` is the prose just before the table: with a statement's title the table is that
    statement, with None it is a table of a note. `sentence` is prose after the table, for a
    figure tagged in running text."""
    contexts = "".join(
        f'<xbrli:context id="{name}"><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>'
        f'<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>'
        for name, (start, end) in (("fy", Y25), ("py", Y24), ("q4", ("2025-10-01", "2025-12-31"))))
    body = "".join(f"<tr><td>{label}</td><td>{figure}</td></tr>" for label, figure in rows)
    heading = f"<p>{title}</p>" if title else ""
    text = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:iso4217="{ISO4217}" xmlns:currency="{ISO4217}"
 xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{UNIT_DECLARATIONS}{contexts}</ix:header>
<p>{LONG_PROSE}</p>{heading}
<table><tr><th>In millions</th><th>Amount</th></tr>{body}</table>
<p>End of the statement. {sentence}</p>
</body></html>"""
    return make_filing(accession, extraction=extract(text), page=text.encode(), ticker=ticker,
                       registrant=f"{ticker} Corporation", form="10-K", filed=filed, period_end=P25)


SALES = ("Net sales", tagged(REV, "40,000"))
OPERATING = ("Operating income", tagged(OI, "6,000"))
SEGMENT = ("Total Segment profit", tagged(OI, "8,127"))
DEPRECIATION = ("Depreciation and amortization", tagged(DA_FIRST, "1,300"))
EX_INTANGIBLES = "Depreciation and amortization, excluding amortization of intangible assets"


class RefusedInputTests(CalcTestCase):
    """C6 of design-v1-s4b.md and ruling G2: an input whose figure was refused because its printed
    label does not mean the metric is named with that cause in brackets; the older causes are
    written as before; and a refused figure is never computed with."""

    def loaded(self, specs):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        corpus = make_corpus(Path(folder.name), specs)
        output = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [item["accession"] for item in specs])
        db = store.open_store(output)
        self.addCleanup(db.close)
        return db

    def ask(self, specs, name, period_end=P25, metrics=None):
        return calc.calculate(self.loaded(specs), LABELLED if metrics is None else metrics, name, ["HON"],
                              "year", period_end, ["10-K"])

    def refusal(self, text, name):
        return [status(text, name, P25, ticker="HON")]

    def test_figures_whose_labels_mean_their_metrics_are_computed_as_before(self):
        specs = [page(H1, [SALES, OPERATING, DEPRECIATION])]
        wanted = expected("ebitda_margin", Y25, "0.1825", H1, "2026-02-14", [
            used("plus", "operating_income", H1, Y25, "6000000000"),
            used("plus", "depreciation_amortization", H1, Y25, "1300000000"),
            used("over", "revenue", H1, Y25, "40000000000")], ticker="HON")
        self.assert_items(self.ask(specs, "ebitda_margin"), [wanted])
        self.assertEqual(self.ask(specs, "ebitda")[0]["value"], "7300000000")

    def test_one_refused_input_is_named_with_its_cause(self):
        # Honeywell (part A): the operating income tag sits on "Total Segment profit".
        specs = [page(H1, [SALES, SEGMENT, DEPRECIATION])]
        text = 'inputs missing: operating_income (label mismatch: "Total Segment profit")'
        for name in ("ebitda", "ebitda_margin", "operating_margin"):
            with self.subTest(metric=name):
                items = self.ask(specs, name)
                self.assertEqual(items, self.refusal(text, name))
                self.assertEqual(set(items[0]), {"kind", "status", "ticker", "metric", "span", "period_end"})
                # No status item when no date was asked.
                self.assertEqual(self.ask(specs, name, None), [])

    def test_the_check_is_what_refuses_the_figure(self):
        # The same store read with definitions that carry no label rule serves 8,127 + 1,300:
        # the number the fix exists to stop.
        specs = [page(H1, [SALES, SEGMENT, DEPRECIATION])]
        self.assertEqual(self.ask(specs, "ebitda", metrics=METRICS)[0]["value"], "9427000000")
        self.assertEqual(self.ask(specs, "ebitda")[0]["kind"], "status")

    def test_each_of_the_three_causes_is_written_in_the_brackets(self):
        cases = [
            # The label passes but the table is not the income statement (Deere).
            ([page(H1, [SALES, ("Total operating profit", tagged(OI, "6,000")), DEPRECIATION], title=None)],
             "ebitda", 'inputs missing: operating_income (not in statement: "Total operating profit")'),
            # Tagged only in a sentence (eBay's depreciation).
            ([page(H1, [SALES, OPERATING],
                   sentence=f"Depreciation and amortization was {tagged(DA_FIRST, '1,300')} million.")],
             "ebitda", "inputs missing: depreciation_amortization (no printed label)"),
            ([page(H1, [("Total revenue from related parties", tagged(REV, "12,794")), OPERATING])],
             "operating_margin",
             'inputs missing: revenue (label mismatch: "Total revenue from related parties")'),
            ([page(H1, [SALES, OPERATING, (EX_INTANGIBLES, tagged(DA_FIRST, "1,300"))])],
             "ebitda", f'inputs missing: depreciation_amortization (label mismatch: "{EX_INTANGIBLES}")'),
        ]
        for specs, name, text in cases:
            with self.subTest(status=text):
                self.assertEqual(self.ask(specs, name), self.refusal(text, name))
                self.assertEqual(self.ask(specs, name, None), [])

    def test_two_refused_inputs_each_carry_their_own_cause_in_definition_order(self):
        specs = [page(H1, [SALES, ("Total operating profit", tagged(OI, "6,000")),
                           (EX_INTANGIBLES, tagged(DA_FIRST, "1,300"))], title=None)]
        both = ('inputs missing: operating_income (not in statement: "Total operating profit"), '
                f'depreciation_amortization (label mismatch: "{EX_INTANGIBLES}")')
        self.assertEqual(self.ask(specs, "ebitda"), self.refusal(both, "ebitda"))
        self.assertEqual(self.ask(specs, "ebitda_margin"), self.refusal(both, "ebitda_margin"))
        self.assertEqual(self.ask(specs, "operating_margin"), self.refusal(
            'inputs missing: operating_income (not in statement: "Total operating profit")', "operating_margin"))
        # All three inputs of the margin refused, three causes.
        specs = [page(H1, [("Segment revenues", tagged(REV, "40,000")), SEGMENT],
                      sentence=f"Depreciation and amortization was {tagged(DA_FIRST, '1,300')} million.")]
        self.assertEqual(self.ask(specs, "ebitda_margin"), self.refusal(
            'inputs missing: operating_income (label mismatch: "Total Segment profit"), '
            'depreciation_amortization (no printed label), '
            'revenue (label mismatch: "Segment revenues")', "ebitda_margin"))

    def test_a_refused_input_beside_a_plainly_missing_one(self):
        # C6: the input that is simply not tagged is written as before, with no brackets.
        specs = [page(H1, [SALES, SEGMENT])]
        self.assertEqual(self.ask(specs, "ebitda"), self.refusal(
            'inputs missing: operating_income (label mismatch: "Total Segment profit"), '
            'depreciation_amortization', "ebitda"))
        specs = [page(H1, [SEGMENT])]
        self.assertEqual(self.ask(specs, "ebitda_margin"), self.refusal(
            'inputs missing: operating_income (label mismatch: "Total Segment profit"), '
            'depreciation_amortization, revenue', "ebitda_margin"))
        specs = [page(H1, [SALES, (EX_INTANGIBLES, tagged(DA_FIRST, "1,300"))])]
        self.assertEqual(self.ask(specs, "ebitda"), self.refusal(
            f'inputs missing: operating_income, depreciation_amortization (label mismatch: "{EX_INTANGIBLES}")',
            "ebitda"))

    def test_the_older_causes_are_written_as_before(self):
        # A conflict, another unit and a figure not above zero are no label refusals: no brackets.
        conflict = [page(H1, [SALES, OPERATING, DEPRECIATION,
                              ("Depreciation and amortization", tagged(DA_FIRST, "1,301"))])]
        other_unit = [page(H1, [SALES, OPERATING,
                                ("Depreciation and amortization", tagged(DA_FIRST, "1,300", unit="customUSD"))])]
        not_tagged = [page(H1, [SALES, OPERATING])]
        zero = [page(H1, [SALES, OPERATING, ("Depreciation and amortization", tagged(DA_FIRST, "0"))])]
        for name, specs in (("conflict", conflict), ("another unit", other_unit), ("no tag", not_tagged),
                            ("not above zero", zero)):
            with self.subTest(cause=name):
                self.assertEqual(self.ask(specs, "ebitda"),
                                 self.refusal("inputs missing: depreciation_amortization", "ebitda"))

    def test_a_refused_figure_is_not_replaced_by_a_lower_candidate_that_fails_too(self):
        # Rule first: both revenue candidates fail the check. The status is that of the
        # highest-ranked refused candidate, and no margin is served.
        specs = [page(H1, [("Segment revenues", tagged(SECOND_REV, "30,000")),
                           ("Total revenue from related parties", tagged(REV, "12,794")), OPERATING])]
        self.assertEqual(self.ask(specs, "operating_margin"), self.refusal(
            'inputs missing: revenue (label mismatch: "Total revenue from related parties")',
            "operating_margin"))
        self.assertEqual(self.ask(specs, "operating_margin", None), [])

    def test_a_lower_candidate_that_passes_is_the_input(self):
        # C4, BlackRock: under rule first the next candidate is tried, and it is the statement's total.
        specs = [page(H1, [("Total revenue from related parties", tagged(REV, "12,794")),
                           ("Total revenue", tagged(SECOND_REV, "20,407")),
                           ("Operating income", tagged(OI, "7,574"))])]
        (item,) = self.ask(specs, "operating_margin")
        self.assertEqual((item["kind"], item["value"]), ("evidence", "0.3711"))
        self.assertEqual(item["inputs"][1], {"role": "over", "metric": "revenue", "value": "20407000000",
                                             "handle": fact_id(H1, SECOND_REV, *Y25)})

    def test_under_largest_a_smaller_candidate_never_stands_in_for_a_refused_total(self):
        # C4: every smaller candidate is a part. The largest is refused, so the filing has no pick.
        label = "Depreciation, amortization and impairments"
        specs = [page(H1, [SALES, OPERATING, (label, tagged(DA_SECOND, "2,199")),
                           ("Depreciation and amortization", tagged(DA_FIRST, "457"))])]
        text = f'inputs missing: depreciation_amortization (label mismatch: "{label}")'
        self.assertEqual(self.ask(specs, "ebitda"), self.refusal(text, "ebitda"))
        self.assertEqual(self.ask(specs, "ebitda_margin"), self.refusal(text, "ebitda_margin"))
        self.assertEqual(self.ask(specs, "ebitda", None), [])

    def test_a_refused_figure_is_not_replaced_by_another_filing_s_that_fails_too(self):
        # Two reports print operating income on a segment row. The status is that of the
        # earliest filing by (filed, accession).
        specs = [
            page(H2, [SALES, ("Segment profit", tagged(OI, "8,200")), DEPRECIATION], filed="2027-02-12"),
            page(H1, [SALES, SEGMENT, DEPRECIATION], filed="2026-02-14"),
        ]
        text = 'inputs missing: operating_income (label mismatch: "Total Segment profit")'
        self.assertEqual(self.ask(specs, "ebitda"), self.refusal(text, "ebitda"))
        self.assertEqual(self.ask(specs, "operating_margin"), self.refusal(text, "operating_margin"))
        self.assertEqual(self.ask(specs, "ebitda", None), [])

    def test_a_later_filing_whose_figures_all_pass_gives_the_figure(self):
        # C4: a filing whose pick was refused has no pick. The first filing in which every
        # input passes gives every input; the refused 8,127 is nowhere in the item.
        specs = [
            page(H1, [SALES, SEGMENT, DEPRECIATION], filed="2026-02-14"),
            page(H2, [("Net sales", tagged(REV, "40,100")), ("Operating income", tagged(OI, "6,050")),
                      ("Depreciation and amortization", tagged(DA_FIRST, "1,310"))], filed="2027-02-12"),
        ]
        self.assert_items(self.ask(specs, "ebitda"), [
            expected("ebitda", Y25, "7360000000", H2, "2027-02-12", [
                used("plus", "operating_income", H2, Y25, "6050000000"),
                used("plus", "depreciation_amortization", H2, Y25, "1310000000")], ticker="HON")])
        (margin,) = self.ask(specs, "operating_margin")
        self.assertEqual((margin["accession"], margin["value"]), (H2, "0.1509"))
        self.assertEqual([item["period_end"] for item in self.ask(specs, "ebitda", None)], [P25])

    def test_a_passing_figure_in_one_filing_and_the_rest_in_another_are_not_in_one_filing(self):
        # Operating income is refused in the first report and passes in the second, which has
        # no depreciation. Every input resolves somewhere; no filing holds them together (H12).
        specs = [
            page(H1, [SALES, SEGMENT, DEPRECIATION], filed="2026-02-14"),
            page(H2, [("Net sales", tagged(REV, "40,100")), ("Operating income", tagged(OI, "6,050"))],
                 filed="2027-02-12"),
        ]
        self.assertEqual(self.ask(specs, "ebitda"), self.refusal(
            "inputs not in one filing: operating_income, depreciation_amortization", "ebitda"))
        (margin,) = self.ask(specs, "operating_margin")
        self.assertEqual((margin["accession"], margin["value"]), (H2, "0.1509"))

    def test_growth_names_a_refused_revenue(self):
        specs = [page(H1, [("Segment revenues", tagged(REV, "40,000")),
                           ("Net sales", tagged(REV, "38,000", context="py"))])]
        self.assertEqual(self.ask(specs, "revenue_growth"), self.refusal(
            'inputs missing: revenue (label mismatch: "Segment revenues")', "revenue_growth"))

    def test_growth_names_a_refused_prior_year_like_any_refused_input(self):
        # H15 (d): this year's revenue passes; the year before is printed on a segment row.
        specs = [page(H1, [SALES, ("Segment revenues of the prior year", tagged(REV, "38,000", context="py"))])]
        text = 'inputs missing: revenue (label mismatch: "Segment revenues of the prior year")'
        self.assertEqual(self.ask(specs, "revenue_growth"), self.refusal(text, "revenue_growth"))
        self.assertEqual(self.ask(specs, "revenue_growth", None), [])
        # The same two figures read without a label rule give 40,000 over 38,000.
        self.assertEqual(self.ask(specs, "revenue_growth", metrics=METRICS)[0]["value"], "0.0526")
        # A prior year that is simply not tagged is written as before.
        self.assertEqual(self.ask([page(H1, [SALES])], "revenue_growth"),
                         self.refusal("inputs missing: revenue", "revenue_growth"))
        # The refused year before, tagged in a sentence only.
        specs = [page(H1, [SALES], sentence=f"Sales were {tagged(REV, '38,000', context='py')} a year ago.")]
        self.assertEqual(self.ask(specs, "revenue_growth"),
                         self.refusal("inputs missing: revenue (no printed label)", "revenue_growth"))

    def test_by_quarter_comes_before_a_refused_input(self):
        # H15 (c): asked by quarter, a figure that is not available by quarter says so, though one
        # of its inputs for that quarter is printed under a label that would be refused.
        q4 = "q4"
        specs = [page(H1, [("Net sales", tagged(REV, "10,000", context=q4)),
                           ("Total Segment profit", tagged(OI, "2,000", context=q4)),
                           ("Segment revenues", tagged(REV, "9,000", context="py")),
                           ("Depreciation and amortization", tagged(DA_FIRST, "300", context=q4))])]
        db = self.loaded(specs)

        def quarter(name, period_end=P25):
            return calc.calculate(db, LABELLED, name, ["HON"], "quarter", period_end, ["10-K"])

        for name in ("ebitda", "ebitda_margin", "revenue_growth", "free_cash_flow"):
            with self.subTest(metric=name):
                self.assertEqual(quarter(name),
                                 [status("not available by quarter", name, P25, ticker="HON", span="quarter")])
                self.assertEqual(quarter(name, None), [])
        # The refusal is there for a figure that can be asked by quarter.
        self.assertEqual(quarter("operating_margin"), [status(
            'inputs missing: operating_income (label mismatch: "Total Segment profit")', "operating_margin",
            P25, ticker="HON", span="quarter")])


class OrderTests(CalcTestCase):
    def test_items_are_ordered_by_ticker_then_period_end_one_per_company_and_period(self):
        def company(ticker, first, second, base):
            return [
                filing(first, "2025-02-01", [fact(OI, Y24, str(base)), fact(DA_FIRST, Y24, "1")], ticker=ticker),
                filing(second, "2026-02-01", [fact(OI, Y24, str(base + 5)), fact(DA_FIRST, Y24, "1"),
                                              fact(OI, Y25, str(base + 10)), fact(DA_FIRST, Y25, "1")],
                       ticker=ticker),
            ]

        filings = company("ZZZ", K1, K2, 100) + company("AAA", K3, K4, 200)
        items = self.calculate(filings, "ebitda", None, tickers=("ZZZ", "AAA"))
        self.assertEqual([(item["ticker"], item["period_end"], item["value"]) for item in items], [
            ("AAA", "2024-12-31", "201"), ("AAA", "2025-12-31", "211"),
            ("ZZZ", "2024-12-31", "101"), ("ZZZ", "2025-12-31", "111"),
        ])
        handles = [item["handle"] for item in items]
        self.assertEqual(len(set(handles)), 4)

    def test_only_the_tickers_asked_are_answered(self):
        filings = [
            filing(K1, "2026-02-01", [fact(OI, Y25, "1"), fact(DA_FIRST, Y25, "1")], ticker="AAA"),
            filing(K2, "2026-02-01", [fact(OI, Y25, "2"), fact(DA_FIRST, Y25, "2")], ticker="BBB"),
        ]
        items = self.calculate(filings, "ebitda", None, tickers=("BBB",))
        self.assertEqual([(item["ticker"], item["value"]) for item in items], [("BBB", "4")])


class HandleTests(CalcTestCase):
    """The handle of a served figure is stable for the same inputs and differs with any of them."""

    def served(self, income="1000", total="200", accession=K3, filed="2026-02-01", ticker="MCD",
               period=Y25, metric="ebitda"):
        filings = [filing(accession, filed, [fact(OI, period, income), fact(DA_FIRST, period, total),
                                             fact(REV, period, "4000")], ticker=ticker)]
        (item,) = self.calculate(filings, metric, period[1], tickers=(ticker,))
        self.assertEqual(item["kind"], "evidence")
        return item

    def test_the_same_store_gives_the_same_handle_on_every_call(self):
        first = self.served()
        self.assertEqual(self.served(), first)
        self.assertEqual(self.served()["handle"], first["handle"])

    def test_the_handle_does_not_depend_on_what_else_was_asked(self):
        filings = mcd_filings()
        by_date = self.calculate(filings, "ebitda", "2024-12-31")[0]
        among_all = self.calculate(filings, "ebitda", None)[1]
        self.assertEqual(by_date, among_all)

    def test_the_handle_differs_when_any_input_differs(self):
        handles = {
            "base": self.served()["handle"],
            "operating income": self.served(income="1001")["handle"],
            "depreciation": self.served(total="201")["handle"],
            "offsetting values": self.served(income="1001", total="199")["handle"],
            "filing": self.served(accession=K4)["handle"],
            "company": self.served(ticker="YUM")["handle"],
            "period": self.served(period=Y24)["handle"],
            "figure": self.served(metric="ebitda_margin")["handle"],
            "other figure": self.served(metric="operating_margin")["handle"],
        }
        self.assertEqual(len(set(handles.values())), len(handles), handles)

    def test_the_filing_date_alone_does_not_change_the_handle(self):
        # `filed` is left out of the digest (C2); the accession names the filing.
        self.assertEqual(self.served(filed="2026-02-01")["handle"], self.served(filed="2026-03-15")["handle"])


if __name__ == "__main__":
    unittest.main()
