"""S4, group M2: filingqa/facts.py, atoms FA8 (`load_metrics` accepts kind `calculated`) and
FA9 (`get_facts` hands a calculated metric to `calc.calculate`).

FA5 to FA7 are tested in test_facts_s4.py by another author. Sources: design-v1-s4.md part C2
(the definitions, the served item and its rules), part F1 (the numbers) and part H (H2, H5, H6).

The companion tagged metrics are not in the shipped metrics.json until MJ3 and MJ4, and the
calculated names not until MJ7. So the FA9 tests give `get_facts` their own definitions, built
from design parts A2 and C2, by replacing `facts.load_metrics` for the length of a call: they
rely on `get_facts` reading its definitions through that function, as it does today. The
shipped file itself is tested in tests/filingqa/resources/test_metrics_calc_s4.py.

The stores are built by the real extractor, checker and loader, from pages whose figures are
written in millions (scale 6), so the values served are the store's whole dollars. Every figure
stands on a row whose printed label means its tag, and the table is titled as a statement of
income, so that the shipped definitions' label rules (design-v1-s4b.md part C) serve them; the
one page that prints a wrong label does so on purpose, for the CA4 test at the end.
"""
import copy
import hashlib
import inspect
import json
import sys
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts, store, tools  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (CUSTOM, ISO4217, LONG_PROSE, UNIT_DECLARATIONS, XBRLI,  # noqa: E402
                              make_corpus, make_filing)

G = "us-gaap:"
REV = G + "Revenues"
OI = G + "OperatingIncomeLoss"
DA_FIRST = G + "DepreciationDepletionAndAmortization"
DA_SECOND = G + "DepreciationAndAmortization"
OCF = G + "NetCashProvidedByUsedInOperatingActivities"
CAPEX = G + "PaymentsToAcquirePropertyPlantAndEquipment"
CASH = G + "CashAndCashEquivalentsAtCarryingValue"

REVENUE = {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [
    REV, G + "RevenueFromContractWithCustomerExcludingAssessedTax",
    G + "RevenueFromContractWithCustomerIncludingAssessedTax", G + "RevenuesNetOfInterestExpense"]}
TAGGED = {
    "revenue": REVENUE,
    "operating_income": {"kind": "duration", "unit": "USD", "rule": "first", "candidates": [OI]},
    "depreciation_amortization": {
        "kind": "duration", "unit": "USD", "rule": "largest", "positive": True, "annual_only": True,
        "candidates": [
            DA_FIRST, DA_SECOND, G + "DepreciationAmortizationAndAccretionNet",
            "msft:DepreciationAmortizationAndOther", "acn:DepreciationAmortizationAndOther",
            "csco:DepreciationAmortizationAndOther", "cinf:DepreciationAmortizationAndOther"]},
    "operating_cash_flow": {"kind": "duration", "unit": "USD", "rule": "first", "annual_only": True, "candidates": [
        OCF, G + "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]},
    "capex": {"kind": "duration", "unit": "USD", "rule": "first", "annual_only": True, "candidates": [
        CAPEX, G + "PaymentsToAcquireProductiveAssets"]},
}
# Design part C2, exactly.
CALCULATED = {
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
METRICS = {**TAGGED, **CALCULATED}

TAGGED_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end", "unit",
               "value", "tag", "rule", "accession", "filed", "restated_in"}
CALC_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end", "unit",
             "value", "rule", "version", "places", "accession", "filed", "inputs"}
STATUS_KEYS = {"kind", "status", "ticker", "metric", "span", "period_end"}

MCD_K = "0000063908-26-000035"
MSFT_K = "0001193125-26-323660"
JPM_K = "0000019617-26-000101"
RST_K1, RST_K2 = "0000000011-26-000001", "0000000011-27-000001"
LTR_K1, LTR_K2 = "0000000012-26-000001", "0000000012-27-000001"
SPL_K1, SPL_K2 = "0000000013-26-000001", "0000000013-27-000001"
ZRO_K1, ZRO_K2 = "0000000014-26-000001", "0000000014-27-000001"
GAP_K, UNT_K, HON_K = "0000000015-26-000001", "0000000016-26-000001", "0000773840-26-000013"
FY, PY, MS = ("2025-01-01", "2025-12-31"), ("2024-01-01", "2024-12-31"), ("2025-07-01", "2026-06-30")
Y23, MID = ("2023-01-01", "2023-12-31"), ("2024-07-01", "2025-06-30")
CONTEXTS = {"fy": FY, "py": PY, "ms": MS, "y23": Y23, "mid": MID}
# What a statement prints beside each tag. The words pass the label rules of design-v1-s4b.md C2.
LABELS = {REV: "Total revenues", OI: "Operating income", DA_FIRST: "Depreciation and amortization",
          DA_SECOND: "Depreciation and amortization", OCF: "Cash provided by operations",
          CAPEX: "Capital expenditures"}


def fig(tag, context, text, *, unit="usd", label=None):
    """A table row: the printed label and the figure, in millions."""
    return (LABELS[tag] if label is None else label,
            f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="{unit}" '
            f'scale="6">{text}</ix:nonFraction>')


def spec(accession, ticker, figures, *, filed, period_end="2025-12-31", form="10-K"):
    contexts = "".join(
        f'<xbrli:context id="{name}"><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>'
        f'<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>'
        for name, (start, end) in CONTEXTS.items())
    rows = "".join(f"<tr><td>{label}</td><td>{figure}</td></tr>" for label, figure in figures)
    page = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:xbrli="{XBRLI}" xmlns:iso4217="{ISO4217}" xmlns:currency="{ISO4217}"
 xmlns:custom="{CUSTOM}" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
 xmlns:test="http://example.test/taxonomy"><body>
<ix:header>{UNIT_DECLARATIONS}{contexts}</ix:header>
<p>{LONG_PROSE}</p><p>Consolidated Statements of Income</p>
<table><tr><th>In millions</th><th>Amount</th></tr>{rows}</table>
<p>End of the exhibit.</p>
</body></html>""".encode()
    return make_filing(accession, extraction=extract(page.decode()), page=page, ticker=ticker,
                       registrant=f"{ticker} Corporation", form=form, filed=filed, period_end=period_end)


def specs():
    return [
        # McDonald's 2025 annual report as the whole-corpus store holds it (design F1): the D&A
        # total, 2,199 million, under the second candidate beside a part under the first.
        spec(MCD_K, "MCD", [
            fig(REV, "fy", "26,885"), fig(REV, "py", "25,920"),
            fig(OI, "fy", "12,393"), fig(OI, "py", "11,712"),
            fig(DA_FIRST, "fy", "457"), fig(DA_SECOND, "fy", "2,199"),
            fig(DA_FIRST, "py", "447"), fig(DA_SECOND, "py", "2,097"),
        ], filed="2026-02-24"),
        # Microsoft's fiscal 2026 cash flows (F1, question 4).
        spec(MSFT_K, "MSFT", [fig(OCF, "ms", "182,935"), fig(CAPEX, "ms", "115,948")],
             filed="2026-07-29", period_end="2026-06-30"),
        # A bank: revenue and a depreciation total (an amount made up for this test), no
        # operating income (F1, question 5).
        spec(JPM_K, "JPM", [fig(REV, "fy", "182,447"), fig(DA_FIRST, "fy", "7,000")], filed="2026-02-13"),
        # The companies below are made up, each for one rule of C2.
        # RST: complete in its first report; the next report restates every input. Its first
        # report also holds a twelve-month revenue that ends in the middle of the year before.
        spec(RST_K1, "RST", [fig(REV, "fy", "4,000"), fig(REV, "py", "3,200"), fig(REV, "mid", "9,999"),
                             fig(OI, "fy", "1,000"), fig(DA_FIRST, "fy", "200")], filed="2026-02-01"),
        spec(RST_K2, "RST", [fig(REV, "fy", "4,400"), fig(REV, "py", "3,300"),
                             fig(OI, "fy", "1,300"), fig(DA_FIRST, "fy", "400")], filed="2027-02-01"),
        # LTR: the first report lacks depreciation; the later one is the first complete filing.
        spec(LTR_K1, "LTR", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000")], filed="2026-02-01"),
        spec(LTR_K2, "LTR", [fig(REV, "fy", "4,400"), fig(OI, "fy", "1,300"), fig(DA_FIRST, "fy", "400")],
             filed="2027-02-01"),
        # SPL: operating income in one report, depreciation in another, never together.
        spec(SPL_K1, "SPL", [fig(OI, "fy", "1,000")], filed="2026-02-01"),
        spec(SPL_K2, "SPL", [fig(DA_FIRST, "fy", "200")], filed="2027-02-01"),
        # ZRO: revenue of zero in the first complete report, restated above zero later.
        spec(ZRO_K1, "ZRO", [fig(REV, "fy", "0"), fig(OI, "fy", "1,000"), fig(REV, "py", "0")],
             filed="2026-02-01"),
        spec(ZRO_K2, "ZRO", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"), fig(REV, "py", "3,200")],
             filed="2027-02-01"),
        # GAP: revenue for 2025 and 2023, none for 2024.
        spec(GAP_K, "GAP", [fig(REV, "fy", "1,500"), fig(REV, "y23", "600")], filed="2026-02-01"),
        # UNT: revenue tagged in a unit that is not US dollars.
        spec(UNT_K, "UNT", [fig(REV, "fy", "4,000", unit="customUSD"), fig(OI, "fy", "1,000")],
             filed="2026-02-01"),
        # Honeywell's shape (design-v1-s4b.md part A): the operating income tag on a segment total.
        spec(HON_K, "HON", [fig(REV, "fy", "40,000"), fig(OI, "fy", "8,127", label="Total Segment profit"),
                            fig(DA_FIRST, "fy", "1,300")], filed="2026-02-14"),
    ]


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fact_id(accession, name, period):
    identity = [accession, name, [], [[[ISO4217, "USD"]], []], period[0], period[1]]
    return "F-" + hashlib.sha256(canon(identity)).hexdigest()[:16]


def own_calc_id(item):
    body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + hashlib.sha256(canon(body)).hexdigest()[:16]


def status(text, metric, *, ticker="MCD", period_end="2025-12-31", span="year"):
    return {"kind": "status", "status": text, "ticker": ticker, "metric": metric, "span": span,
            "period_end": period_end}


# --------------------------------------------------------------------------------------------
# FA8
# --------------------------------------------------------------------------------------------

class LoadMetricsCalculatedTests(unittest.TestCase):
    def load(self, document):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return facts.load_metrics(path)

    def assert_fault(self, document, *named):
        with self.assertRaises(ValueError) as caught:
            self.load(document)
        for word in named:
            self.assertIn(word, str(caught.exception))

    def with_calc(self, name, definition):
        return {**copy.deepcopy(TAGGED), name: definition}

    def test_the_five_definitions_of_c2_load_beside_their_inputs(self):
        loaded = self.load(copy.deepcopy(METRICS))
        self.assertEqual(set(loaded), set(METRICS))
        for name, definition in CALCULATED.items():
            with self.subTest(metric=name):
                self.assertEqual(loaded[name]["kind"], "calculated")
                for key, value in definition.items():
                    self.assertEqual(loaded[name][key], value, key)
        for name, definition in TAGGED.items():
            with self.subTest(metric=name):
                self.assertEqual(loaded[name], definition)

    def test_a_calculated_definition_may_stand_before_its_inputs_in_the_file(self):
        # A file with sorted keys has `ebitda` before `operating_income`.
        for order in (sorted(METRICS), sorted(METRICS, reverse=True), [*CALCULATED, *TAGGED]):
            with self.subTest(first=order[0]):
                loaded = self.load({name: copy.deepcopy(METRICS[name]) for name in order})
                self.assertEqual(set(loaded), set(METRICS))

    def test_each_calculated_definition_loads_alone_with_its_inputs(self):
        for name, definition in CALCULATED.items():
            with self.subTest(metric=name):
                self.assertEqual(self.load(self.with_calc(name, copy.deepcopy(definition)))[name]["rule"],
                                 definition["rule"])

    def test_a_calculated_definition_needs_no_candidates(self):
        loaded = self.load(self.with_calc("ebitda", copy.deepcopy(CALCULATED["ebitda"])))
        self.assertNotIn("candidates", loaded["ebitda"])
        self.assertEqual(loaded["ebitda"]["plus"], ["operating_income", "depreciation_amortization"])

    def test_an_instant_metric_may_be_an_input(self):
        # FA8: every named input is a metric of kind duration or instant in the same file.
        document = self.with_calc("cash_less_capex", {"kind": "calculated", "unit": "USD", "rule": "sum",
                                                      "plus": ["cash"], "minus": ["capex"]})
        document["cash"] = {"kind": "instant", "unit": "USD", "rule": "first", "candidates": [CASH]}
        self.assertEqual(self.load(document)["cash_less_capex"]["kind"], "calculated")

    def test_unit_and_rule_are_required(self):
        """DELIBERATE PIN: today's loader names a missing unit or rule before it looks for candidates,
        so this passes already; it must keep naming them once candidates are not required."""
        for name, definition in CALCULATED.items():
            for key in ("unit", "rule"):
                with self.subTest(metric=name, missing=key):
                    changed = copy.deepcopy(definition)
                    del changed[key]
                    self.assert_fault(self.with_calc(name, changed), key)

    def test_the_rule_is_sum_ratio_or_growth(self):
        for rule in ("first", "largest", "product", "difference", "", "SUM", None, 1, ["sum"]):
            with self.subTest(rule=rule):
                self.assert_fault(self.with_calc("ebitda", dict(CALCULATED["ebitda"], rule=rule)), "rule")

    def test_the_unit_is_a_non_empty_string(self):
        for unit in ("", None, 1, ["USD"], True):
            with self.subTest(unit=unit):
                self.assert_fault(self.with_calc("ebitda", dict(CALCULATED["ebitda"], unit=unit)), "unit")

    def test_an_input_that_is_not_a_metric_of_the_file_is_refused_by_name(self):
        cases = [
            ("ebitda", "plus", ["operating_income", "depreciation"], "depreciation"),
            ("ebitda", "plus", ["gross_margin"], "gross_margin"),
            ("free_cash_flow", "minus", ["capital_expenditure"], "capital_expenditure"),
            ("ebitda_margin", "over", ["sales"], "sales"),
            ("operating_margin", "plus", ["us-gaap:OperatingIncomeLoss"], "us-gaap:OperatingIncomeLoss"),
            ("revenue_growth", "of", "sales", "sales"),
        ]
        for name, key, value, fault in cases:
            with self.subTest(metric=name, key=key):
                self.assert_fault(self.with_calc(name, dict(CALCULATED[name], **{key: value})), fault)

    def test_an_input_whose_definition_is_absent_from_the_file_is_refused_by_name(self):
        for name, definition in CALCULATED.items():
            inputs = [*definition.get("plus", []), *definition.get("minus", []), *definition.get("over", []),
                      *([definition["of"]] if "of" in definition else [])]
            for absent in dict.fromkeys(inputs):
                with self.subTest(metric=name, absent=absent):
                    document = self.with_calc(name, copy.deepcopy(definition))
                    del document[absent]
                    self.assert_fault(document, absent)

    def test_a_calculated_figure_is_not_an_input_of_another(self):
        core = {"kind": "calculated", "unit": "USD", "rule": "sum",
                "plus": ["operating_income", "depreciation_amortization"]}
        for dependent in (
            {"kind": "calculated", "unit": "ratio", "rule": "ratio", "plus": ["core"], "over": ["revenue"],
             "places": 4},
            {"kind": "calculated", "unit": "ratio", "rule": "ratio", "plus": ["operating_income"],
             "over": ["core"], "places": 4},
            {"kind": "calculated", "unit": "USD", "rule": "sum", "plus": ["revenue"], "minus": ["core"]},
            {"kind": "calculated", "unit": "ratio", "rule": "growth", "of": "core", "places": 4},
        ):
            with self.subTest(rule=dependent["rule"], keys=sorted(dependent)):
                # The dependent figure stands first, so the fault named is its input.
                self.assert_fault({**copy.deepcopy(TAGGED), "wider": dependent, "core": copy.deepcopy(core)},
                                  "core")
        own = self.with_calc("ebitda", {"kind": "calculated", "unit": "USD", "rule": "sum",
                                        "plus": ["operating_income", "ebitda"]})
        self.assert_fault(own)

    def test_a_ratio_needs_its_denominator_and_growth_its_metric(self):
        ratio = copy.deepcopy(CALCULATED["operating_margin"])
        del ratio["over"]
        with self.assertRaises(ValueError) as caught:
            self.load(self.with_calc("operating_margin", ratio))
        self.assertRegex(str(caught.exception), r"\bover\b")
        self.assertIn("operating_margin", str(caught.exception))
        growth = copy.deepcopy(CALCULATED["revenue_growth"])
        del growth["of"]
        with self.assertRaises(ValueError) as caught:
            self.load(self.with_calc("revenue_growth", growth))
        # The key is named, not merely the word used in a sentence such as "one of sum, ratio".
        message = re.sub(r"\b(one|any|none|each|all|list|kind|metric|input) of\b", "", str(caught.exception))
        self.assertRegex(message, r"\bof\b")
        self.assertIn("revenue_growth", str(caught.exception))
        # With the key back the same definition loads: the fault was the key.
        self.assertEqual(self.load(self.with_calc("revenue_growth", CALCULATED["revenue_growth"]))
                         ["revenue_growth"]["of"], "revenue")

    def test_a_malformed_key_of_c2_is_refused(self):
        # FA8, the keys of C2: `plus`, `minus` and `over` are lists of metric names, `of` is one
        # name, `places` a whole number; a ratio has a denominator and a sum has inputs (H13).
        # The fault names the metric and the key, as every fault of the loader does.
        cases = [
            ("plus is one name, not a list", "ebitda", {"plus": "operating_income"}, "plus"),
            ("plus holds a number", "ebitda", {"plus": ["operating_income", 1]}, "plus"),
            ("plus is null", "ebitda", {"plus": None}, "plus"),
            ("minus is one name", "free_cash_flow", {"minus": "capex"}, "minus"),
            ("over is one name", "operating_margin", {"over": "revenue"}, "over"),
            ("over is empty", "operating_margin", {"over": []}, "over"),
            ("of is a list", "revenue_growth", {"of": ["revenue"]}, "of"),
            ("of is null", "revenue_growth", {"of": None}, "of"),
            ("places is text", "operating_margin", {"places": "4"}, "places"),
            ("places is a fraction", "operating_margin", {"places": 4.5}, "places"),
            ("places is null", "revenue_growth", {"places": None}, "places"),
            ("a sum with empty plus", "ebitda", {"plus": []}, "plus"),
        ]
        for name, metric, fields, key in cases:
            with self.subTest(case=name):
                with self.assertRaises(ValueError) as caught:
                    self.load(self.with_calc(metric, dict(CALCULATED[metric], **fields)))
                self.assertRegex(str(caught.exception), rf"\b{key}\b")
                self.assertIn(metric, str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            self.load(self.with_calc("ebitda", {"kind": "calculated", "unit": "USD", "rule": "sum"}))
        self.assertRegex(str(caught.exception), r"\bplus\b")

    def test_a_ratio_and_growth_need_their_places(self):
        # H12: `places` is required for `ratio` and `growth`; a sum has none.
        for name in ("ebitda_margin", "operating_margin", "revenue_growth"):
            with self.subTest(metric=name):
                definition = copy.deepcopy(CALCULATED[name])
                del definition["places"]
                self.assert_fault(self.with_calc(name, definition), "places")
        for name in ("ebitda", "free_cash_flow"):
            self.assertNotIn("places", CALCULATED[name])
            self.assertEqual(self.load(self.with_calc(name, copy.deepcopy(CALCULATED[name])))[name]["kind"],
                             "calculated")

    def test_a_calculated_rule_is_no_rule_for_a_tagged_metric(self):
        """DELIBERATE PIN: the rules of a duration or instant metric stay `first` and `largest`."""
        for rule in ("sum", "ratio", "growth"):
            with self.subTest(rule=rule):
                self.assert_fault({"revenue": dict(REVENUE, rule=rule)}, "rule")

    def test_tagged_definitions_are_validated_as_before_in_a_file_with_calculated_ones(self):
        """DELIBERATE PIN: the four required fields stay required for duration and instant."""
        for key in ("kind", "unit", "rule", "candidates"):
            with self.subTest(missing=key):
                document = copy.deepcopy(METRICS)
                del document["operating_income"][key]
                self.assert_fault(document, key)
        document = copy.deepcopy(METRICS)
        document["operating_income"]["candidates"] = []
        self.assert_fault(document)
        document = copy.deepcopy(METRICS)
        document["capex"]["candidates"].append(OCF)                 # one tag under two metrics
        self.assert_fault(document)

    def test_a_tagged_file_loads_exactly_as_before(self):
        """DELIBERATE PIN."""
        document = {"revenue": REVENUE,
                    "cash": {"kind": "instant", "unit": "USD", "rule": "largest",
                             "candidates": [G + "Cash", G + "CashAndCashEquivalents"]}}
        self.assertEqual(self.load(copy.deepcopy(document)), document)


# --------------------------------------------------------------------------------------------
# FA9
# --------------------------------------------------------------------------------------------

class DispatchCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        filings = specs()
        corpus = make_corpus(Path(folder.name), filings)
        output = Path(folder.name) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [item["accession"] for item in filings])
        cls.db = store.open_store(output)
        cls.addClassCleanup(cls.db.close)

    def get(self, metric, tickers=("MCD",), period_end="2025-12-31", span="year", forms=("10-K",),
            metrics=METRICS):
        with mock.patch.object(facts, "load_metrics", return_value=copy.deepcopy(metrics)):
            return facts.get_facts(self.db, list(tickers), metric, span, period_end, list(forms))

    def call(self, arguments, scope=("MCD", "MSFT", "JPM"), metrics=METRICS, **options):
        with mock.patch.object(facts, "load_metrics", return_value=copy.deepcopy(metrics)):
            return tools.call(self.db, tools.Scope(tuple(scope), ("10-K",)), "get_facts", arguments,
                              "call-s4", **options)

    def one(self, metric, **options):
        items = self.get(metric, **options)
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0]["kind"], "evidence", items)
        return items[0]


class CalculatedThroughGetFactsTests(DispatchCase):
    def test_ebitda_is_served_by_get_facts_as_the_item_of_c2(self):
        item = self.one("ebitda")
        wanted = {
            "kind": "evidence", "ticker": "MCD", "metric": "ebitda", "span": "year",
            "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "14592000000", "rule": "sum", "version": 1, "places": None,
            "accession": MCD_K, "filed": "2026-02-24",
            "inputs": [
                {"role": "plus", "metric": "operating_income", "handle": fact_id(MCD_K, OI, FY),
                 "value": "12393000000"},
                {"role": "plus", "metric": "depreciation_amortization",
                 "handle": fact_id(MCD_K, DA_SECOND, FY), "value": "2199000000"},
            ],
        }
        wanted["handle"] = own_calc_id(wanted)
        self.assertEqual(item, wanted)
        self.assertRegex(item["handle"], r"\AC-[0-9a-f]{16}\Z")

    def test_each_of_the_five_figures_with_its_unit_rounding_and_inputs(self):
        rows = [
            ("ebitda", "MCD", MCD_K, FY, "USD", "sum", None, "14592000000",
             [("plus", "operating_income", OI, FY, "12393000000"),
              ("plus", "depreciation_amortization", DA_SECOND, FY, "2199000000")]),
            ("ebitda_margin", "MCD", MCD_K, FY, "ratio", "ratio", 4, "0.5428",
             [("plus", "operating_income", OI, FY, "12393000000"),
              ("plus", "depreciation_amortization", DA_SECOND, FY, "2199000000"),
              ("over", "revenue", REV, FY, "26885000000")]),
            ("operating_margin", "MCD", MCD_K, FY, "ratio", "ratio", 4, "0.4610",
             [("plus", "operating_income", OI, FY, "12393000000"), ("over", "revenue", REV, FY, "26885000000")]),
            ("revenue_growth", "MCD", MCD_K, FY, "ratio", "growth", 4, "0.0372",
             [("current", "revenue", REV, FY, "26885000000"), ("prior", "revenue", REV, PY, "25920000000")]),
            ("free_cash_flow", "MSFT", MSFT_K, MS, "USD", "sum", None, "66987000000",
             [("plus", "operating_cash_flow", OCF, MS, "182935000000"),
              ("minus", "capex", CAPEX, MS, "115948000000")]),
        ]
        for metric, ticker, accession, period, unit, rule, places, value, inputs in rows:
            with self.subTest(metric=metric):
                item = self.one(metric, tickers=(ticker,), period_end=period[1])
                wanted = {
                    "kind": "evidence", "ticker": ticker, "metric": metric, "span": "year",
                    "period_start": period[0], "period_end": period[1], "unit": unit,
                    "value": value,                      # H12: trailing zeros kept to `places`
                    "rule": rule, "version": 1, "places": places, "accession": accession,
                    "filed": "2026-07-29" if ticker == "MSFT" else "2026-02-24",
                    # Each input with the handle of its own fact: the tag and period it was read from.
                    "inputs": [{"role": role, "metric": name, "handle": fact_id(accession, tag, span),
                                "value": amount} for role, name, tag, span, amount in inputs],
                }
                wanted["handle"] = own_calc_id(wanted)
                self.assertEqual(item, wanted)
                self.assertEqual(set(item), CALC_KEYS)

    def test_every_input_is_a_fact_get_facts_serves_under_the_same_handle_and_value(self):
        # Each input can be asked for by its own metric name and is the same fact of the same filing.
        for metric in ("ebitda", "ebitda_margin", "operating_margin"):
            item = self.one(metric)
            for entry in item["inputs"]:
                with self.subTest(metric=metric, input=entry["metric"]):
                    served = self.one(entry["metric"])
                    self.assertEqual((served["handle"], served["value"], served["accession"]),
                                     (entry["handle"], entry["value"], item["accession"]))
        growth = self.one("revenue_growth")
        for index, end in ((0, "2025-12-31"), (1, "2024-12-31")):
            served = self.one("revenue", period_end=end)
            self.assertEqual((growth["inputs"][index]["handle"], growth["inputs"][index]["value"]),
                             (served["handle"], served["value"]))
        cash = self.one("free_cash_flow", tickers=("MSFT",), period_end="2026-06-30")
        for entry in cash["inputs"]:
            served = self.one(entry["metric"], tickers=("MSFT",), period_end="2026-06-30")
            self.assertEqual((served["handle"], served["value"]), (entry["handle"], entry["value"]))

    def test_get_facts_returns_what_calc_calculate_returns(self):
        from filingqa import calc

        for metric in CALCULATED:
            for tickers, end in ((["MCD"], "2025-12-31"), (["MCD"], None), (["MSFT", "JPM", "MCD"], None),
                                 (["JPM", "MCD"], "2025-12-31"), (["MSFT"], "2026-06-30"),
                                 (["RST", "LTR", "SPL", "ZRO", "GAP", "UNT"], "2025-12-31"),
                                 (["RST", "LTR", "SPL", "ZRO", "GAP", "UNT"], None)):
                with self.subTest(metric=metric, tickers=tickers, period_end=end):
                    direct = calc.calculate(self.db, copy.deepcopy(METRICS), metric, tickers, "year", end,
                                            ["10-K"])
                    self.assertEqual(self.get(metric, tickers=tickers, period_end=end), direct)

    def test_with_no_date_every_period_with_a_value_is_listed_oldest_first(self):
        items = self.get("ebitda", period_end=None)
        self.assertEqual([(item["kind"], item["period_end"], item["value"]) for item in items],
                         [("evidence", "2024-12-31", "13809000000"), ("evidence", "2025-12-31", "14592000000")])
        # Growth for 2024 has no year before it in the filing: nothing, and no status without a date.
        self.assertEqual([item["period_end"] for item in self.get("revenue_growth", period_end=None)],
                         ["2025-12-31"])

    def test_a_missing_input_is_named_and_nothing_is_estimated(self):
        # H2. The bank has revenue and depreciation, no operating income.
        for metric in ("ebitda", "ebitda_margin", "operating_margin"):
            with self.subTest(metric=metric):
                items = self.get(metric, tickers=("JPM",))
                self.assertEqual(items, [status("inputs missing: operating_income", metric, ticker="JPM")])
                self.assertEqual(set(items[0]), STATUS_KEYS)
                self.assertEqual(self.get(metric, tickers=("JPM",), period_end=None), [])
        self.assertEqual(self.get("free_cash_flow", tickers=("JPM",)),
                         [status("inputs missing: operating_cash_flow, capex", "free_cash_flow", ticker="JPM")])
        self.assertEqual(self.get("ebitda", tickers=("MSFT",), period_end="2026-06-30"),
                         [status("inputs missing: operating_income, depreciation_amortization", "ebitda",
                                 ticker="MSFT", period_end="2026-06-30")])
        self.assertEqual(self.get("revenue_growth", period_end="2024-12-31"),
                         [status("inputs missing: revenue", "revenue_growth", period_end="2024-12-31")])

    def test_companies_asked_together_each_get_a_figure_or_a_named_refusal(self):
        items = self.get("ebitda", tickers=("MSFT", "MCD", "JPM"))
        self.assertEqual([(item["ticker"], item["kind"]) for item in items],
                         [("JPM", "status"), ("MCD", "evidence"), ("MSFT", "status")])
        self.assertEqual(items[0], status("inputs missing: operating_income", "ebitda", ticker="JPM"))
        self.assertEqual(items[2], status("inputs missing: operating_income, depreciation_amortization",
                                          "ebitda", ticker="MSFT"))

    def test_the_forms_in_scope_bound_the_calculation(self):
        self.assertEqual(self.get("ebitda", forms=("10-Q",)),
                         [status("inputs missing: operating_income, depreciation_amortization", "ebitda")])
        self.assertEqual(self.get("ebitda", forms=("10-Q",), period_end=None), [])

    def test_the_span_asked_reaches_the_calculation(self):
        # The store holds fiscal years only: asked by quarter, nothing resolves, and the refusal
        # is for the quarter.
        self.assertEqual(self.get("operating_margin", span="quarter"),
                         [status("inputs missing: operating_income, revenue", "operating_margin",
                                 span="quarter")])
        self.assertEqual(self.get("operating_margin", span="quarter", period_end=None), [])

    def test_four_of_the_five_are_not_available_by_quarter(self):
        # H12 and H13: growth is year on year only; depreciation, operating cash flow and capital
        # expenditure are marked `annual_only`, so every figure built on one of them is refused.
        for metric, ticker, end in (("revenue_growth", "MCD", "2025-12-31"), ("ebitda", "MCD", "2025-12-31"),
                                    ("ebitda_margin", "MCD", "2025-12-31"),
                                    ("free_cash_flow", "MSFT", "2026-06-30")):
            with self.subTest(metric=metric):
                self.assertEqual(self.get(metric, tickers=(ticker,), period_end=end, span="quarter"),
                                 [status("not available by quarter", metric, ticker=ticker, period_end=end,
                                         span="quarter")])
                self.assertEqual(self.get(metric, tickers=(ticker,), period_end=None, span="quarter"), [])
        result = self.call({"tickers": ["MCD"], "metric": "ebitda", "span": "quarter",
                            "period_end": "2025-12-31"})
        self.assertEqual(result, {"items": [status("not available by quarter", "ebitda", span="quarter")],
                                  "left_out": None})

    def test_the_earliest_complete_filing_gives_every_input_through_get_facts(self):
        # C2. RST is complete in its first report and restated in its second; LTR is first
        # complete in its second. A dispatcher that asked for each input by itself, or took the
        # newest filing, would give 1,400 for RST and mix 1,000 with 400 for LTR.
        for ticker, accession, filed, income, total in (("RST", RST_K1, "2026-02-01", "1000000000", "200000000"),
                                                        ("LTR", LTR_K2, "2027-02-01", "1300000000", "400000000")):
            with self.subTest(ticker=ticker):
                item = self.one("ebitda", tickers=(ticker,))
                self.assertEqual((item["accession"], item["filed"], item["value"]),
                                 (accession, filed, str(int(income) + int(total))))
                self.assertEqual(item["inputs"], [
                    {"role": "plus", "metric": "operating_income", "handle": fact_id(accession, OI, FY),
                     "value": income},
                    {"role": "plus", "metric": "depreciation_amortization",
                     "handle": fact_id(accession, DA_FIRST, FY), "value": total}])
        margin = self.one("ebitda_margin", tickers=("LTR",))
        self.assertEqual((margin["accession"], margin["value"], margin["inputs"][2]["value"]),
                         (LTR_K2, "0.3864", "4400000000"))
        # The tagged metric by itself is still the first reported figure of the first report.
        self.assertEqual(self.one("operating_income", tickers=("LTR",))["accession"], LTR_K1)

    def test_inputs_held_by_different_filings_are_refused_in_those_words(self):
        # H12.
        self.assertEqual(self.get("ebitda", tickers=("SPL",)),
                         [status("inputs not in one filing: operating_income, depreciation_amortization",
                                 "ebitda", ticker="SPL")])
        self.assertEqual(self.get("ebitda", tickers=("SPL",), period_end=None), [])
        self.assertEqual(self.get("ebitda_margin", tickers=("SPL",)),
                         [status("inputs missing: revenue", "ebitda_margin", ticker="SPL")])

    def test_a_zero_denominator_in_the_first_complete_filing_is_the_answer(self):
        # C2 and H12: the later report's revenue is not used to get a margin or a growth rate.
        for metric in ("operating_margin", "revenue_growth"):
            with self.subTest(metric=metric):
                self.assertEqual(self.get(metric, tickers=("ZRO",)),
                                 [status("zero denominator", metric, ticker="ZRO")])
                self.assertEqual(self.get(metric, tickers=("ZRO",), period_end=None), [])

    def test_growth_does_not_bridge_a_missing_year_or_use_a_period_that_ends_elsewhere(self):
        # C2: the year before ends the day before the current year starts.
        self.assertEqual(self.get("revenue_growth", tickers=("GAP",)),
                         [status("inputs missing: revenue", "revenue_growth", ticker="GAP")])
        self.assertEqual(self.get("revenue_growth", tickers=("GAP",), period_end=None), [])
        # RST also holds twelve months of revenue ending 2025-06-30: not the year before 2025.
        item = self.one("revenue_growth", tickers=("RST",))
        self.assertEqual((item["value"], item["accession"]), ("0.2500", RST_K1))
        self.assertEqual(item["inputs"][1], {"role": "prior", "metric": "revenue", "value": "3200000000",
                                             "handle": fact_id(RST_K1, REV, PY)})
        self.assertEqual([entry["period_end"] for entry in self.get("revenue_growth", tickers=("RST",),
                                                                    period_end=None)], ["2025-12-31"])

    def test_an_input_in_another_unit_is_missing(self):
        self.assertEqual(self.get("operating_margin", tickers=("UNT",)),
                         [status("inputs missing: revenue", "operating_margin", ticker="UNT")])
        self.assertEqual(self.get("operating_margin", tickers=("UNT",), period_end=None), [])

    def test_a_calculated_metric_is_known_by_its_kind_not_by_its_name(self):
        # FA9 dispatches on kind `calculated`: a figure under a new name, with its own formula.
        metrics = copy.deepcopy(METRICS)
        metrics["income_less_depreciation"] = {"kind": "calculated", "unit": "USD", "rule": "sum",
                                               "plus": ["operating_income"],
                                               "minus": ["depreciation_amortization"]}
        metrics["ebitda"] = {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                             "plus": ["depreciation_amortization"], "over": ["operating_income"], "places": 2}
        (item,) = self.get("income_less_depreciation", metrics=metrics)
        self.assertEqual((item["kind"], item["metric"], item["value"], item["rule"]),
                         ("evidence", "income_less_depreciation", "10194000000", "sum"))
        self.assertEqual([entry["role"] for entry in item["inputs"]], ["plus", "minus"])
        (item,) = self.get("ebitda", metrics=metrics)
        self.assertEqual((item["value"], item["unit"], item["places"]), ("0.18", "ratio", 2))
        # And a tagged metric under a calculated figure's usual name is read as a tagged metric.
        metrics = {"ebitda": copy.deepcopy(TAGGED["operating_income"])}
        (item,) = self.get("ebitda", metrics=metrics)
        self.assertEqual((item["handle"], item["tag"], item["value"]),
                         (fact_id(MCD_K, OI, FY), OI, "12393000000"))

    def test_the_same_question_gives_the_same_handle(self):
        first = self.one("ebitda_margin")
        self.assertEqual(self.one("ebitda_margin"), first)
        handles = {metric: self.one(metric)["handle"] for metric in ("ebitda", "ebitda_margin",
                                                                     "operating_margin", "revenue_growth")}
        self.assertEqual(len(set(handles.values())), 4)


class TaggedUnchangedTests(DispatchCase):
    """FA9: any metric that is not calculated goes the way it does today."""

    def revenue_item(self):
        return {
            "kind": "evidence", "handle": fact_id(MCD_K, REV, FY), "ticker": "MCD", "metric": "revenue",
            "span": "year", "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "26885000000", "tag": REV, "rule": "first", "accession": MCD_K,
            "filed": "2026-02-24", "restated_in": [],
        }

    def test_revenue_is_served_exactly_as_before_beside_calculated_definitions(self):
        """DELIBERATE PIN: the item of design-v1-s1.md section 3.4, key for key."""
        self.assertEqual(self.get("revenue"), [self.revenue_item()])
        self.assertEqual(set(self.get("revenue")[0]), TAGGED_KEYS)
        self.assertEqual([(item["period_end"], item["value"]) for item in self.get("revenue", period_end=None)],
                         [("2024-12-31", "25920000000"), ("2025-12-31", "26885000000")])
        self.assertEqual(self.get("revenue", period_end="2023-12-31"),
                         [status("no tag found", "revenue", period_end="2023-12-31")])

    def test_revenue_is_the_same_whichever_definitions_stand_beside_it(self):
        """DELIBERATE PIN: with the shipped file, with tagged metrics only, and with all of them."""
        shipped = facts.get_facts(self.db, ["MCD", "JPM"], "revenue", "year", None, ["10-K"])
        self.assertEqual(self.get("revenue", tickers=("MCD", "JPM"), period_end=None, metrics=TAGGED), shipped)
        self.assertEqual(self.get("revenue", tickers=("MCD", "JPM"), period_end=None, metrics=METRICS), shipped)
        self.assertEqual(shipped[-1], self.revenue_item())

    def test_a_tagged_input_metric_is_served_with_the_tagged_key_set(self):
        """DELIBERATE PIN: an input asked for by its own name is a reported figure: an F- handle,
        its tag, no inputs."""
        item = self.one("operating_income")
        self.assertEqual(item, {
            "kind": "evidence", "handle": fact_id(MCD_K, OI, FY), "ticker": "MCD",
            "metric": "operating_income", "span": "year", "period_start": "2025-01-01",
            "period_end": "2025-12-31", "unit": "USD", "value": "12393000000", "tag": OI, "rule": "first",
            "accession": MCD_K, "filed": "2026-02-24", "restated_in": [],
        })
        for key in ("inputs", "version", "places"):
            self.assertNotIn(key, item)

    def test_a_tagged_lookup_makes_the_same_statements_whatever_stands_beside_it(self):
        """DELIBERATE PIN: FA9, "the same statements against the store". The statements a revenue
        lookup runs are the same with calculated definitions in the file as without them."""
        def statements(metrics):
            seen = []
            self.db.set_trace_callback(seen.append)
            try:
                self.get("revenue", tickers=("MCD", "RST"), period_end=None, metrics=metrics)
                self.get("operating_income", tickers=("MCD",), metrics=metrics)
            finally:
                self.db.set_trace_callback(None)
            return seen

        alone = statements(TAGGED)
        self.assertTrue(alone)
        self.assertEqual(statements(METRICS), alone)

    def test_a_name_that_is_no_metric_is_still_unknown(self):
        """DELIBERATE PIN: `gross_margin` is the unknown metric of a frozen test (finding 8) and
        stays unknown; so does a later figure (H5) and a tag."""
        for name in ("gross_margin", "gross_profit_margin", "net_debt", "net_debt_to_ebitda",
                     "interest_coverage", "total_debt", "gross_profit", "EBITDA", "ebitda ", "plus", OI):
            with self.subTest(metric=name):
                with self.assertRaises(ValueError):
                    self.get(name)

    def test_the_signature_of_get_facts_is_unchanged(self):
        """DELIBERATE PIN."""
        self.assertEqual(list(inspect.signature(facts.get_facts).parameters),
                         ["db", "tickers", "metric", "span", "period_end", "forms"])
        self.assertEqual(list(inspect.signature(facts.load_metrics).parameters), ["path"])


class ThroughTheToolTests(DispatchCase):
    """C2: the model calls the tool it already has, with the arguments it already has."""

    def test_the_tool_serves_the_calculated_item_and_lists_its_handle(self):
        arguments = {"tickers": ["MCD"], "metric": "ebitda", "span": "year", "period_end": "2025-12-31"}
        result = self.call(arguments)
        self.assertEqual(result, {"items": self.get("ebitda"), "left_out": None})
        (item,) = result["items"]
        self.assertEqual(tools.handles(result), [item["handle"]])
        self.assertTrue(item["handle"].startswith("C-"))
        # The inputs travel inside the served item; their handles are not citable by themselves.
        self.assertNotIn(item["inputs"][0]["handle"], tools.handles(result))
        payload = json.loads(tools.payload("call-s4", "get_facts", result))
        self.assertEqual(set(payload), {"v", "call_id", "tool", "items", "left_out"})
        self.assertEqual(payload["items"], [item])
        self.assertLessEqual(len(tools.payload("call-s4", "get_facts", result).decode("utf-8")), 6000)

    def test_the_tool_serves_every_kind_of_refusal_as_a_status_item(self):
        # H2: the refusal reaches the model through the serving path, never as an empty answer.
        scope = ("MCD", "JPM", "SPL", "ZRO", "GAP")
        for metric, ticker, text in (
            ("ebitda_margin", "JPM", "inputs missing: operating_income"),
            ("operating_margin", "JPM", "inputs missing: operating_income"),
            ("revenue_growth", "JPM", "inputs missing: revenue"),
            ("revenue_growth", "GAP", "inputs missing: revenue"),
            ("ebitda", "SPL", "inputs not in one filing: operating_income, depreciation_amortization"),
            ("operating_margin", "ZRO", "zero denominator"),
        ):
            with self.subTest(metric=metric, ticker=ticker):
                result = self.call({"tickers": [ticker], "metric": metric, "span": "year",
                                    "period_end": "2025-12-31"}, scope=scope)
                self.assertEqual(result, {"items": [status(text, metric, ticker=ticker)], "left_out": None})
                self.assertEqual(tools.handles(result), [])

    def test_the_tool_serves_a_named_refusal_and_no_handle_for_it(self):
        arguments = {"tickers": ["JPM", "MCD"], "metric": "ebitda", "span": "year",
                     "period_end": "2025-12-31"}
        result = self.call(arguments)
        self.assertEqual([item["kind"] for item in result["items"]], ["status", "evidence"])
        self.assertEqual(result["items"][0], status("inputs missing: operating_income", "ebitda", ticker="JPM"))
        self.assertEqual(tools.handles(result), [result["items"][1]["handle"]])
        self.assertIsNone(result["left_out"])

    def test_the_arguments_of_the_tool_are_those_of_today(self):
        """DELIBERATE PIN: no new argument, and the same refusals."""
        base = {"tickers": ["MCD"], "metric": "ebitda", "span": "year"}
        self.assertEqual(tools.validate("get_facts", dict(base)), dict(base, period_end=None))
        for arguments in (dict(base, inputs=["operating_income"]), dict(base, operation="sum"),
                          dict(base, span="instant"), dict(base, span="ttm")):
            with self.subTest(arguments=arguments), self.assertRaises(tools.ToolError) as caught:
                tools.validate("get_facts", arguments)
            self.assertEqual(caught.exception.code, "bad_arguments")

    def test_gross_margin_is_an_unknown_metric_to_the_tool(self):
        """DELIBERATE PIN: tests/filingqa/tools/test_tools_wb.py uses this name as its unknown metric."""
        for name in ("gross_margin", "net_debt", "interest_coverage"):
            with self.subTest(metric=name), self.assertRaises(tools.ToolError) as caught:
                self.call({"tickers": ["MCD"], "metric": name, "span": "year"})
            self.assertEqual(caught.exception.code, "unknown_metric")

    def test_a_company_outside_the_scope_gets_no_calculation(self):
        """DELIBERATE PIN."""
        with self.assertRaises(tools.ToolError) as caught:
            self.call({"tickers": ["MCD"], "metric": "ebitda", "span": "year"}, scope=("JPM",))
        self.assertEqual(caught.exception.code, "out_of_scope")


class RefusedInputThroughGetFactsTests(DispatchCase):
    """CA4 (design-v1-s4b.md C6, ruling G2) through `get_facts`: needs the meaning check of
    another author behind `facts` and `calc` (FA12 to FA14). HON prints its operating income tag
    on a row labelled "Total Segment profit"."""

    # design-v1-s4b.md part C2, exactly, for operating income.
    LABELLED = copy.deepcopy(METRICS)
    LABELLED["operating_income"].update({"statements": ["income"], "statement_required": True, "label": {
        "accept": [r"\b(operating (income|profit|earnings|loss)|(income|earnings|profit|loss)"
                   r"( loss| income| earnings)? from operations)\b"],
        "reject": [r"\bsegments?\b",
                   r"\b(before|excluding|adjusted|margin|other operating income|non gaap)\b"]}})
    TEXT = 'inputs missing: operating_income (label mismatch: "Total Segment profit")'

    def test_the_refused_input_is_named_with_its_cause(self):
        for metric in ("ebitda", "ebitda_margin", "operating_margin"):
            with self.subTest(metric=metric):
                items = self.get(metric, tickers=("HON",), metrics=self.LABELLED)
                self.assertEqual(items, [status(self.TEXT, metric, ticker="HON")])
                self.assertEqual(set(items[0]), STATUS_KEYS)
                self.assertEqual(self.get(metric, tickers=("HON",), period_end=None, metrics=self.LABELLED), [])

    def test_the_tool_serves_the_cause_and_no_handle(self):
        result = self.call({"tickers": ["HON", "MCD"], "metric": "ebitda", "span": "year",
                            "period_end": "2025-12-31"}, scope=("HON", "MCD"), metrics=self.LABELLED)
        self.assertEqual(result["items"][0], status(self.TEXT, "ebitda", ticker="HON"))
        # McDonald's rows print "Operating income" in a statement of income: served as before.
        self.assertEqual((result["items"][1]["kind"], result["items"][1]["value"]), ("evidence", "14592000000"))
        self.assertEqual(tools.handles(result), [result["items"][1]["handle"]])

    def test_without_a_label_rule_the_same_store_serves_the_figure(self):
        # A definition with no `label` is not checked, so the segment total is computed with.
        # This is the number the label rule exists to stop.
        self.assertEqual(self.one("ebitda", tickers=("HON",))["value"], "9427000000")


if __name__ == "__main__":
    unittest.main()
