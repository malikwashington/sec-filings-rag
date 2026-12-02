"""S4, atom MJ7, the switch: the shipped metrics.json holds the five calculated figures of design
part C2, exactly, and from that moment the facts tool serves a C- handle.

The tagged metrics of the same file (MJ3 to MJ6, and their label rules, MJ10 to MJ13) are pinned
in test_metrics_s4.py and test_metrics_s4b.py by other authors. The second half of this file asks
the shipped definitions for each figure through `facts.get_facts` and the tool, on a small store
built by the real loader, so it also needs MJ3, MJ4, MJ10, MJ11, FA5, FA6, FA8, FA9, FA12 to FA14,
the whole of calc.py (CA1 to CA4) and CK6. By ruling G7 of design-v1-s4b.md the switch waits for
MJ10, MJ11 and CA4.

Every figure of the fixture pages stands on a row whose printed label means its tag, in a table
titled as a statement of income, so the shipped label rules serve it. Three rows print another
label on purpose: Honeywell's segment total, and two parts of depreciation.
"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import check, facts, store, tools  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import (CUSTOM, ISO4217, LONG_PROSE, UNIT_DECLARATIONS, XBRLI,  # noqa: E402
                              make_corpus, make_filing)

SHIPPED = ROOT / "filingqa" / "resources" / "metrics.json"

# Design part C2, key for key.
CALCULATED = {
    "ebitda": {"kind": "calculated", "unit": "USD", "rule": "sum",
               "plus": ["operating_income", "depreciation_amortization"],
               "basis": "operating", "label": "EBITDA",
               "fallback": {"when_missing": "operating_income", "basis": "pretax",
                            "label": "EBITDA (from pre-tax income)",
                            "plus": ["pretax_income", "interest_expense", "depreciation_amortization"]}},
    "free_cash_flow": {"kind": "calculated", "unit": "USD", "rule": "sum",
                       "plus": ["operating_cash_flow"], "minus": ["capex"]},
    "ebitda_margin": {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                      "plus": ["operating_income", "depreciation_amortization"],
                      "over": ["revenue"], "places": 4,
                      "basis": "operating", "label": "EBITDA margin",
                      "fallback": {"when_missing": "operating_income", "basis": "pretax",
                                   "label": "EBITDA margin (from pre-tax income)",
                                   "plus": ["pretax_income", "interest_expense", "depreciation_amortization"],
                                   "over": ["revenue"]}},
    "operating_margin": {"kind": "calculated", "unit": "ratio", "rule": "ratio",
                         "plus": ["operating_income"], "over": ["revenue"], "places": 4},
    "revenue_growth": {"kind": "calculated", "unit": "ratio", "rule": "growth", "of": "revenue",
                       "places": 4},
}
INPUTS = {"revenue", "operating_income", "depreciation_amortization", "operating_cash_flow", "capex"}
# C1 (LATER), A5 and H5: not shipped. `gross_margin` is the unknown metric of a frozen test.
NOT_SHIPPED = ("gross_margin", "gross_profit_margin", "net_debt", "net_debt_to_ebitda",
               "interest_coverage", "total_debt", "gross_profit", "shares_outstanding")

G = "us-gaap:"
REV = G + "Revenues"
OI = G + "OperatingIncomeLoss"
DA_FIRST = G + "DepreciationDepletionAndAmortization"
DA_SECOND = G + "DepreciationAndAmortization"
OCF = G + "NetCashProvidedByUsedInOperatingActivities"
CAPEX = G + "PaymentsToAcquirePropertyPlantAndEquipment"
MCD_K, MCD_K2 = "0000063908-26-000035", "0000063908-27-000031"
MSFT_K = "0001193125-26-323660"
JPM_K = "0000019617-26-000101"
HON_K = "0000773840-26-000013"
PRT_K, GAP_K = "0000000021-26-000001", "0000000022-26-000001"
SPL_K1, SPL_K2 = "0000000023-26-000001", "0000000023-27-000001"
ZRO_K1, ZRO_K2 = "0000000024-26-000001", "0000000024-27-000001"
FY, PY, MS = ("2025-01-01", "2025-12-31"), ("2024-01-01", "2024-12-31"), ("2025-07-01", "2026-06-30")
Y23, MID = ("2023-01-01", "2023-12-31"), ("2024-07-01", "2025-06-30")
CONTEXTS = {"fy": FY, "py": PY, "ms": MS, "y23": Y23, "mid": MID}
# What a statement prints beside each tag. The words pass the label rules of design-v1-s4b.md C2.
LABELS = {REV: "Total revenues", OI: "Operating income", DA_FIRST: "Depreciation and amortization",
          DA_SECOND: "Depreciation and amortization", OCF: "Cash provided by operations",
          CAPEX: "Capital expenditures", G + "Depreciation": "Depreciation",
          G + "AmortizationOfIntangibleAssets": "Amortization of intangible assets"}
CALC_KEYS = {"kind", "handle", "ticker", "metric", "span", "period_start", "period_end", "unit",
             "value", "rule", "version", "places", "accession", "filed", "inputs"}
SCOPE = ("MCD", "MSFT", "JPM", "HON", "PRT", "GAP", "SPL", "ZRO")


def no_duplicate_keys(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise AssertionError(f"a key is written twice: {sorted(k for k in keys if keys.count(k) > 1)}")
    return dict(pairs)


def shipped():
    return json.loads(SHIPPED.read_text(encoding="utf-8"), object_pairs_hook=no_duplicate_keys)


def fig(tag, context, text, *, label=None):
    """A table row: the printed label and the figure, in millions."""
    return (LABELS[tag] if label is None else label,
            f'<ix:nonFraction name="{tag}" contextRef="{context}" unitRef="usd" '
            f'scale="6">{text}</ix:nonFraction>')


def spec(accession, ticker, figures, *, filed, period_end="2025-12-31"):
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
                       registrant=f"{ticker} Corporation", form="10-K", filed=filed, period_end=period_end)


def specs():
    return [
        # McDonald's 2025 report as the whole-corpus store holds it (design F1), with one row
        # more: twelve months of revenue that end in the middle of the year before.
        spec(MCD_K, "MCD", [
            fig(REV, "fy", "26,885"), fig(REV, "py", "25,920"), fig(REV, "mid", "99,999"),
            fig(OI, "fy", "12,393"), fig(OI, "py", "11,712"),
            fig(DA_FIRST, "fy", "457"), fig(DA_SECOND, "fy", "2,199"),
            fig(DA_FIRST, "py", "447"), fig(DA_SECOND, "py", "2,097"),
        ], filed="2026-02-24"),
        # A later report (made up) that restates every input of 2025 and 2024.
        spec(MCD_K2, "MCD", [
            fig(REV, "fy", "27,000"), fig(REV, "py", "26,000"), fig(OI, "fy", "12,500"),
            fig(OI, "py", "11,800"), fig(DA_SECOND, "fy", "2,300"), fig(DA_SECOND, "py", "2,200"),
        ], filed="2027-02-23", period_end="2026-12-31"),
        # Microsoft's fiscal 2026 cash flows (F1, question 4).
        spec(MSFT_K, "MSFT", [fig(OCF, "ms", "182,935"), fig(CAPEX, "ms", "115,948")],
             filed="2026-07-29", period_end="2026-06-30"),
        # A bank: revenue and a depreciation total (an amount made up here), no operating income.
        spec(JPM_K, "JPM", [fig(REV, "fy", "182,447"), fig(DA_FIRST, "fy", "7,000")], filed="2026-02-13"),
        # Honeywell's shape (design-v1-s4b.md part A): the operating income tag on a segment total.
        spec(HON_K, "HON", [fig(REV, "fy", "40,000"), fig(OI, "fy", "8,127", label="Total Segment profit"),
                            fig(DA_FIRST, "fy", "1,300")], filed="2026-02-14"),
        # The companies below are made up, each for one rule.
        # PRT tags depreciation and amortisation as two parts and no total (C5).
        spec(PRT_K, "PRT", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"),
                            fig(G + "Depreciation", "fy", "150"),
                            fig(G + "AmortizationOfIntangibleAssets", "fy", "50")], filed="2026-02-01"),
        # GAP has revenue for 2025 and 2023, none for 2024.
        spec(GAP_K, "GAP", [fig(REV, "fy", "1,500"), fig(REV, "y23", "600")], filed="2026-02-01"),
        # SPL: operating income in one report, depreciation in another.
        spec(SPL_K1, "SPL", [fig(OI, "fy", "1,000")], filed="2026-02-01"),
        spec(SPL_K2, "SPL", [fig(DA_FIRST, "fy", "200")], filed="2027-02-01"),
        # ZRO: revenue of zero in its first complete report, restated above zero later.
        spec(ZRO_K1, "ZRO", [fig(REV, "fy", "0"), fig(OI, "fy", "1,000"), fig(REV, "py", "0")],
             filed="2026-02-01"),
        spec(ZRO_K2, "ZRO", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"), fig(REV, "py", "3,200")],
             filed="2027-02-01"),
    ]


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fact_id(accession, name, period):
    identity = [accession, name, [], [[[ISO4217, "USD"]], []], period[0], period[1]]
    return "F-" + hashlib.sha256(canon(identity)).hexdigest()[:16]


def own_calc_id(item):
    body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + hashlib.sha256(canon(body)).hexdigest()[:16]


def status(text, metric, ticker, *, period_end="2025-12-31", span="year"):
    return {"kind": "status", "status": text, "ticker": ticker, "metric": metric, "span": span,
            "period_end": period_end}


def served(metric, ticker, accession, filed, period, unit, rule, places, value, inputs, **extra):
    """The item of C2, whole: each input with the handle of the fact it was read from."""
    item = {
        "kind": "evidence", "ticker": ticker, "metric": metric, "span": "year",
        "period_start": period[0], "period_end": period[1], "unit": unit, "value": value,
        "rule": rule, "version": 1, "places": places, "accession": accession, "filed": filed,
        "inputs": [{"role": role, "metric": name, "handle": fact_id(accession, tag, span), "value": amount}
                   for role, name, tag, span, amount in inputs],
        **extra,
    }
    item["handle"] = own_calc_id(item)
    return item


def mcd(metric, period=FY):
    """What McDonald's first report gives for each figure; the later report changes none of it."""
    income, total, revenue = (("12393000000", "2199000000", "26885000000") if period == FY
                              else ("11712000000", "2097000000", "25920000000"))
    operating = ("plus", "operating_income", OI, period, income)
    depreciation = ("plus", "depreciation_amortization", DA_SECOND, period, total)
    over = ("over", "revenue", REV, period, revenue)
    rows = {
        "ebitda": ("USD", "sum", None, {FY: "14592000000", PY: "13809000000"}, [operating, depreciation]),
        "ebitda_margin": ("ratio", "ratio", 4, {FY: "0.5428", PY: "0.5328"}, [operating, depreciation, over]),
        "operating_margin": ("ratio", "ratio", 4, {FY: "0.4610", PY: "0.4519"}, [operating, over]),
        "revenue_growth": ("ratio", "growth", 4, {FY: "0.0372"}, [
            ("current", "revenue", REV, FY, "26885000000"), ("prior", "revenue", REV, PY, "25920000000")]),
    }
    unit, rule, places, values, inputs = rows[metric]
    # The EBITDA figures now say which route they were computed by and carry their display label.
    labels = {"ebitda": "EBITDA", "ebitda_margin": "EBITDA margin"}
    extra = {"basis": "operating", "label": labels[metric]} if metric in labels else {}
    return served(metric, "MCD", MCD_K, "2026-02-24", period, unit, rule, places, values[period], inputs, **extra)


def msft_free_cash_flow():
    return served("free_cash_flow", "MSFT", MSFT_K, "2026-07-29", MS, "USD", "sum", None, "66987000000", [
        ("plus", "operating_cash_flow", OCF, MS, "182935000000"), ("minus", "capex", CAPEX, MS, "115948000000")])


class ShippedCalculatedDefinitionTests(unittest.TestCase):
    def test_each_of_the_five_is_in_the_file_exactly_as_c2_writes_it(self):
        document = shipped()
        for name, definition in CALCULATED.items():
            with self.subTest(metric=name):
                self.assertIn(name, document)
                self.assertEqual(document[name], definition)

    def test_the_calculated_figures_are_these_five_and_no_other(self):
        names = {name for name, definition in shipped().items()
                 if isinstance(definition, dict) and definition.get("kind") == "calculated"}
        self.assertEqual(names, set(CALCULATED))

    def test_every_input_is_a_tagged_metric_of_the_same_file(self):
        document = shipped()
        for name in CALCULATED:
            definition = document.get(name, {})
            named = [*definition.get("plus", []), *definition.get("minus", []), *definition.get("over", []),
                     *([definition["of"]] if "of" in definition else [])]
            with self.subTest(metric=name):
                self.assertTrue(named)
                for metric in named:
                    self.assertIn(metric, document)
                    self.assertIn(document[metric]["kind"], ("duration", "instant"))
        self.assertLessEqual(INPUTS, set(document))

    def test_the_loader_accepts_the_file_and_gives_the_definitions_back(self):
        loaded = facts.load_metrics(SHIPPED)
        for name, definition in CALCULATED.items():
            with self.subTest(metric=name):
                self.assertEqual(loaded[name], definition)

    def test_the_three_annual_only_inputs_are_marked(self):
        # H13: the mark that makes EBITDA, its margin and free cash flow `not available by quarter`.
        document = shipped()
        for name in ("operating_cash_flow", "capex", "depreciation_amortization"):
            with self.subTest(metric=name):
                self.assertIs(document.get(name, {}).get("annual_only"), True)
        for name in ("revenue", "operating_income"):
            with self.subTest(metric=name):
                self.assertFalse(document.get(name, {}).get("annual_only", False))
        self.assertIn("operating_income", document)

    def test_no_key_of_the_file_is_written_twice(self):
        """DELIBERATE PIN: a JSON reader keeps the last of two equal keys and says nothing, so a
        definition written twice would hide a second formula."""
        document = shipped()
        self.assertIn("revenue", document)

    def test_later_and_unsound_figures_are_not_in_the_file(self):
        """DELIBERATE PIN: H5 and finding 8."""
        document = shipped()
        for name in NOT_SHIPPED:
            with self.subTest(metric=name):
                self.assertNotIn(name, document)

    def test_revenue_keeps_today_s_tags_kind_unit_and_rule(self):
        """DELIBERATE PIN: MJ10 adds a label rule to revenue; nothing else in it changes."""
        revenue = shipped()["revenue"]
        self.assertEqual({key: revenue[key] for key in ("kind", "unit", "rule", "candidates")}, {
            "kind": "duration", "unit": "USD", "rule": "first",
            "candidates": [REV, G + "RevenueFromContractWithCustomerExcludingAssessedTax",
                           G + "RevenueFromContractWithCustomerIncludingAssessedTax",
                           G + "RevenuesNetOfInterestExpense"],
        })


class ShippedCase(unittest.TestCase):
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

    def get(self, metric, ticker="MCD", period_end="2025-12-31", span="year"):
        return facts.get_facts(self.db, [ticker], metric, span, period_end, ["10-K"])

    def call(self, metric, tickers=("MCD",), period_end="2025-12-31", span="year"):
        arguments = {"tickers": list(tickers), "metric": metric, "span": span}
        if period_end is not None:
            arguments["period_end"] = period_end
        return tools.call(self.db, tools.Scope(SCOPE, ("10-K",)), "get_facts", arguments, "call-switch")


class SwitchedOnTests(ShippedCase):
    def test_the_shipped_file_serves_each_of_the_five_as_the_whole_item_of_c2(self):
        # F1. EBITDA is operating income 12,393 million plus the D&A total of 2,199 million, not
        # the 457 million part that stands under the first candidate. Every input is from the
        # first report, though a later one restates all of them, and growth takes the year that
        # ends the day before 2025 starts, not the twelve months to June.
        for metric in ("ebitda", "ebitda_margin", "operating_margin", "revenue_growth"):
            with self.subTest(metric=metric):
                self.assertEqual(self.get(metric), [mcd(metric)])
        self.assertEqual(self.get("free_cash_flow", "MSFT", "2026-06-30"), [msft_free_cash_flow()])
        self.assertEqual(set(mcd("ebitda")), CALC_KEYS | {"basis", "label"})
        self.assertEqual(set(mcd("operating_margin")), CALC_KEYS)

    def test_with_no_date_every_fiscal_year_is_served_each_from_its_own_inputs(self):
        # F1, question 1: one call, no date. 2024 is 11,712 + 2,097, never paired with 2025's.
        self.assertEqual(self.get("ebitda", period_end=None), [mcd("ebitda", PY), mcd("ebitda", FY)])
        self.assertEqual(self.get("ebitda_margin", period_end=None),
                         [mcd("ebitda_margin", PY), mcd("ebitda_margin", FY)])
        self.assertEqual(self.get("operating_margin", period_end=None),
                         [mcd("operating_margin", PY), mcd("operating_margin", FY)])
        # 2024 has no year before it in the report: growth is listed for 2025 alone.
        self.assertEqual(self.get("revenue_growth", period_end=None), [mcd("revenue_growth")])
        self.assertEqual(self.get("free_cash_flow", "MSFT", None), [msft_free_cash_flow()])

    def test_the_tool_serves_exactly_what_was_asked(self):
        for metric, ticker, end, wanted in (
            ("ebitda", "MCD", None, [mcd("ebitda", PY), mcd("ebitda", FY)]),
            ("ebitda_margin", "MCD", "2025-12-31", [mcd("ebitda_margin")]),
            ("operating_margin", "MCD", "2024-12-31", [mcd("operating_margin", PY)]),
            ("revenue_growth", "MCD", None, [mcd("revenue_growth")]),
            ("free_cash_flow", "MSFT", "2026-06-30", [msft_free_cash_flow()]),
        ):
            with self.subTest(metric=metric):
                result = self.call(metric, (ticker,), end)
                self.assertEqual(result, {"items": wanted, "left_out": None})
                self.assertEqual(tools.handles(result), [item["handle"] for item in wanted])
                for handle in tools.handles(result):
                    self.assertRegex(handle, r"\AC-[0-9a-f]{16}\Z")

    def test_several_companies_in_one_call_each_get_their_own_answer(self):
        result = self.call("ebitda", ("MSFT", "MCD", "JPM"))
        self.assertEqual(result["items"], [
            status("inputs missing: operating_income", "ebitda", "JPM"),
            mcd("ebitda"),
            status("inputs missing: operating_income, depreciation_amortization", "ebitda", "MSFT"),
        ])
        self.assertEqual(tools.handles(result), [mcd("ebitda")["handle"]])

    def test_every_refusal_names_what_is_missing_through_get_facts_and_through_the_tool(self):
        # H2, H12, C2 and C5 of design-v1-s4.md.
        cases = [
            ("ebitda", "JPM", "inputs missing: operating_income"),
            ("ebitda_margin", "JPM", "inputs missing: operating_income"),
            ("operating_margin", "JPM", "inputs missing: operating_income"),
            ("revenue_growth", "JPM", "inputs missing: revenue"),
            ("free_cash_flow", "JPM", "inputs missing: operating_cash_flow, capex"),
            # No total is tagged; the sum of the parts is refused.
            ("ebitda", "PRT", "inputs missing: depreciation_amortization"),
            ("ebitda_margin", "PRT", "inputs missing: depreciation_amortization"),
            # 2023 is not the year before 2025.
            ("revenue_growth", "GAP", "inputs missing: revenue"),
            ("ebitda", "SPL", "inputs not in one filing: operating_income, depreciation_amortization"),
            # The first complete report decides, though a later one restates revenue above zero.
            ("operating_margin", "ZRO", "zero denominator"),
            ("revenue_growth", "ZRO", "zero denominator"),
        ]
        for metric, ticker, text in cases:
            with self.subTest(metric=metric, ticker=ticker):
                wanted = [status(text, metric, ticker)]
                self.assertEqual(self.get(metric, ticker), wanted)
                result = self.call(metric, (ticker,))
                self.assertEqual(result, {"items": wanted, "left_out": None})
                self.assertEqual(tools.handles(result), [])
                # No status item when no date was asked.
                self.assertEqual(self.get(metric, ticker, None), [])
        self.assertEqual(self.get("operating_margin", "PRT")[0]["value"], "0.2500")

    def test_a_refused_input_is_named_with_its_cause(self):
        # CA4, ruling G2 of design-v1-s4b.md: Honeywell's operating income tag sits on a segment
        # total, so nothing is computed from it, and the reader is told which label was refused.
        text = 'inputs missing: operating_income (label mismatch: "Total Segment profit")'
        for metric in ("ebitda", "ebitda_margin", "operating_margin"):
            with self.subTest(metric=metric):
                self.assertEqual(self.get(metric, "HON"), [status(text, metric, "HON")])
                self.assertEqual(self.get(metric, "HON", None), [])
        result = self.call("ebitda", ("HON",))
        self.assertEqual(result, {"items": [status(text, "ebitda", "HON")], "left_out": None})
        self.assertEqual(tools.handles(result), [])

    def test_by_quarter_only_the_operating_margin_can_be_asked(self):
        # H12 and H13: growth is year on year only, and depreciation, operating cash flow and
        # capital expenditure are shipped `annual_only`.
        for metric, ticker, end in (("ebitda", "MCD", "2025-12-31"), ("ebitda_margin", "MCD", "2025-12-31"),
                                    ("revenue_growth", "MCD", "2025-12-31"),
                                    ("free_cash_flow", "MSFT", "2026-06-30")):
            with self.subTest(metric=metric):
                wanted = [status("not available by quarter", metric, ticker, period_end=end, span="quarter")]
                self.assertEqual(self.get(metric, ticker, end, span="quarter"), wanted)
                self.assertEqual(self.call(metric, (ticker,), end, span="quarter"),
                                 {"items": wanted, "left_out": None})
                self.assertEqual(self.get(metric, ticker, None, span="quarter"), [])
        # The store holds fiscal years only, so the margin's inputs are missing for the quarter.
        self.assertEqual(self.get("operating_margin", span="quarter"),
                         [status("inputs missing: operating_income, revenue", "operating_margin", "MCD",
                                 span="quarter")])

    def test_gross_margin_is_still_an_unknown_metric(self):
        """DELIBERATE PIN: finding 8; tests/filingqa/tools/test_tools_wb.py depends on it."""
        with self.assertRaises(ValueError):
            self.get("gross_margin")
        with self.assertRaises(tools.ToolError) as caught:
            self.call("gross_margin")
        self.assertEqual(caught.exception.code, "unknown_metric")

    def test_revenue_is_served_as_first_reported(self):
        """DELIBERATE PIN: the item of design-v1-s1.md section 3.4, with the later report's
        different value listed in `restated_in`."""
        self.assertEqual(self.get("revenue"), [{
            "kind": "evidence", "handle": fact_id(MCD_K, REV, FY), "ticker": "MCD", "metric": "revenue",
            "span": "year", "period_start": "2025-01-01", "period_end": "2025-12-31", "unit": "USD",
            "value": "26885000000", "tag": REV, "rule": "first", "accession": MCD_K,
            "filed": "2026-02-24",
            "restated_in": [{"accession": MCD_K2, "filed": "2027-02-23", "value": "27000000000"}],
        }])


class ServedThenCitedTests(ShippedCase):
    """The switch is safe only with CK6 behind it: what the tool serves is what the reply check
    recomputes and admits, and nothing else."""

    def reply(self, handle):
        return {"sections": [{"kind": "figures", "blocks": [
            {"type": "claim", "parts": [{"text": "Computed by us: "}, {"ref": handle}]}]}], "not_found": []}

    def assert_mismatch(self, item):
        checked = check.check(self.reply(item["handle"]), {item["handle"]: item})
        self.assertEqual([entry["reason"] for entry in checked["rejected"]], ["calculation_mismatch"])
        self.assertEqual(checked["outcome"], "not_found")

    def test_every_figure_the_tool_serves_is_admitted_by_the_reply_check(self):
        for metric, ticker in (("ebitda", "MCD"), ("ebitda_margin", "MCD"), ("operating_margin", "MCD"),
                               ("revenue_growth", "MCD"), ("free_cash_flow", "MSFT")):
            result = self.call(metric, (ticker,), None)
            evidence = {item["handle"]: item for item in result["items"]}
            self.assertTrue(evidence)
            for handle in evidence:
                with self.subTest(metric=metric, handle=handle):
                    checked = check.check(self.reply(handle), evidence)
                    self.assertEqual((checked["outcome"], checked["rejected"]), ("answered", []))

    def test_a_served_figure_altered_on_the_way_is_refused(self):
        (item,) = self.call("ebitda")["items"]
        # The value changed, the old handle kept: neither the digest nor the arithmetic holds.
        self.assert_mismatch(dict(item, value="14592000001"))

    def test_a_wrong_value_under_a_handle_made_for_it_is_refused_by_the_arithmetic(self):
        (item,) = self.call("ebitda_margin")["items"]
        for value in ("0.5429", "0.9999", "0.542756"):
            with self.subTest(value=value):
                altered = dict(item, value=value)
                altered["handle"] = own_calc_id(altered)
                self.assert_mismatch(altered)
        without = {key: value for key, value in item.items() if key != "inputs"}
        without["handle"] = own_calc_id(without)
        self.assert_mismatch(without)

    def test_the_right_arithmetic_under_a_handle_that_is_not_its_digest_is_refused(self):
        (item,) = self.call("ebitda")["items"]
        # The inputs changed so that the sum still holds, the handle left as served.
        inputs = [dict(item["inputs"][0], value="12393000001"), dict(item["inputs"][1], value="2198999999")]
        self.assert_mismatch(dict(item, inputs=inputs))
        self.assert_mismatch(dict(item, ticker="YUM"))


if __name__ == "__main__":
    unittest.main()
