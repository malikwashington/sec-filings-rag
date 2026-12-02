"""EBITDA when a filing tags depreciation and amortisation only as separate lines.

Merck's cash-flow statement prints "Depreciation" (us-gaap:Depreciation) and "Amortization"
(us-gaap:AdjustmentForAmortization) and no total. The shipped `depreciation_amortization`
definition lists those lines under `parts`; a filing period with no total tag gets the sum of
the parts, but only when every part is in that same filing for that period. Each part enters
the calculation as its own input, naming its tag, so the figure is traceable and check.py can
recompute it.

The fixture filings are built with the helpers of the S4 switch tests (one statement of income
per filing, each row printing a label that means its tag).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import check, facts, store  # noqa: E402
from tests.filingqa.resources.test_metrics_calc_s4 import (  # noqa: E402
    DA_FIRST, FY, OI, REV, SHIPPED, fact_id, fig, spec, status)
from tests.support.s1 import make_corpus  # noqa: E402

G = "us-gaap:"
DEP = G + "Depreciation"
AMORT = G + "AdjustmentForAmortization"
INTANG = G + "AmortizationOfIntangibleAssets"
PRETAX = G + "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
INTEREST = G + "InterestExpense"

MRK_K = "0000000031-26-000001"   # both parts, no total: Merck's shape
ONE_K = "0000000032-26-000001"   # depreciation only
TOT_K = "0000000033-26-000001"   # a total and both parts
SPL_K1, SPL_K2 = "0000000034-26-000001", "0000000034-27-000001"  # parts in two filings
PTX_K = "0000000035-26-000001"   # no operating income: the pre-tax route, with parts
INT_K = "0000000036-26-000001"   # depreciation plus amortisation of intangibles


def d(tag, text, label):
    return fig(tag, "fy", text, label=label)


def specs():
    return [
        spec(MRK_K, "MRKX", [fig(REV, "fy", "64,000"), fig(OI, "fy", "20,000"),
                             d(DEP, "2,104", "Depreciation"), d(AMORT, "2,395", "Amortization")],
             filed="2026-02-25"),
        spec(ONE_K, "ONE", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"),
                            d(DEP, "150", "Depreciation")], filed="2026-02-01"),
        spec(TOT_K, "TOT", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"), fig(DA_FIRST, "fy", "300"),
                            d(DEP, "150", "Depreciation"), d(AMORT, "50", "Amortization")],
             filed="2026-02-01"),
        spec(SPL_K1, "SPL", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"),
                             d(DEP, "150", "Depreciation")], filed="2026-02-01"),
        spec(SPL_K2, "SPL", [d(AMORT, "50", "Amortization")], filed="2027-02-01"),
        spec(PTX_K, "PTX", [fig(REV, "fy", "4,000"), d(PRETAX, "800", "Income before income taxes"),
                            d(INTEREST, "100", "Interest expense"),
                            d(DEP, "150", "Depreciation"), d(AMORT, "50", "Amortization")],
             filed="2026-02-01"),
        spec(INT_K, "INT", [fig(REV, "fy", "4,000"), fig(OI, "fy", "1,000"),
                            d(DEP, "150", "Depreciation"), d(INTANG, "70", "Amortization of intangible assets")],
             filed="2026-02-01"),
    ]


def part(accession, tag, value):
    return {"role": "plus", "metric": "depreciation_amortization",
            "handle": fact_id(accession, tag, FY), "value": value, "tag": tag}


class DaPartsCase(unittest.TestCase):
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

    def get(self, metric, ticker):
        return facts.get_facts(self.db, [ticker], metric, "year", "2025-12-31", ["10-K"])


class PartsPresentTests(DaPartsCase):
    def test_both_parts_in_one_filing_give_ebitda_with_each_part_as_an_input(self):
        [item] = self.get("ebitda", "MRKX")
        self.assertEqual(item["kind"], "evidence")
        self.assertEqual(item["value"], "24499000000")
        self.assertEqual(item["accession"], MRK_K)
        self.assertEqual(item["basis"], "operating")
        self.assertEqual(item["label"], "EBITDA")
        self.assertEqual(item["inputs"], [
            {"role": "plus", "metric": "operating_income",
             "handle": fact_id(MRK_K, OI, FY), "value": "20000000000"},
            part(MRK_K, DEP, "2104000000"),
            part(MRK_K, AMORT, "2395000000"),
        ])

    def test_check_accepts_the_summed_figure(self):
        [item] = self.get("ebitda", "MRKX")
        self.assertTrue(check._calculation_matches(item["handle"], item))

    def test_check_refuses_the_summed_figure_once_a_part_is_changed(self):
        [item] = self.get("ebitda", "MRKX")
        tampered = json.loads(json.dumps(item))
        tampered["inputs"][2]["value"] = "2000000000"
        self.assertFalse(check._calculation_matches(item["handle"], tampered))

    def test_the_margin_uses_the_same_parts(self):
        [item] = self.get("ebitda_margin", "MRKX")
        self.assertEqual(item["value"], "0.3828")
        self.assertEqual([entry.get("tag") for entry in item["inputs"]], [None, DEP, AMORT, None])
        self.assertTrue(check._calculation_matches(item["handle"], item))

    def test_amortisation_of_intangibles_also_counts_as_the_amortisation_part(self):
        [item] = self.get("ebitda", "INT")
        self.assertEqual(item["value"], "1220000000")
        self.assertEqual(item["inputs"][1:], [part(INT_K, DEP, "150000000"), part(INT_K, INTANG, "70000000")])

    def test_a_total_in_the_filing_wins_over_its_parts(self):
        [item] = self.get("ebitda", "TOT")
        self.assertEqual(item["value"], "1300000000")
        self.assertEqual(item["inputs"][1], {"role": "plus", "metric": "depreciation_amortization",
                                             "handle": fact_id(TOT_K, DA_FIRST, FY), "value": "300000000"})

    def test_the_pre_tax_route_keeps_its_basis_and_label_with_summed_parts(self):
        [item] = self.get("ebitda", "PTX")
        self.assertEqual(item["value"], "1100000000")
        self.assertEqual(item["basis"], "pretax")
        self.assertEqual(item["label"], "EBITDA (from pre-tax income)")
        self.assertEqual(item["inputs"][2:], [part(PTX_K, DEP, "150000000"), part(PTX_K, AMORT, "50000000")])
        self.assertTrue(check._calculation_matches(item["handle"], item))


class PartMissingTests(DaPartsCase):
    def test_one_part_missing_gives_no_ebitda(self):
        self.assertEqual(self.get("ebitda", "ONE"),
                         [status("inputs missing: depreciation_amortization", "ebitda", "ONE")])

    def test_one_part_missing_gives_no_margin(self):
        self.assertEqual(self.get("ebitda_margin", "ONE"),
                         [status("inputs missing: depreciation_amortization", "ebitda_margin", "ONE")])

    def test_parts_from_two_filings_are_not_added_together(self):
        self.assertEqual(self.get("ebitda", "SPL"),
                         [status("inputs missing: depreciation_amortization", "ebitda", "SPL")])

    def test_the_depreciation_metric_itself_is_unchanged(self):
        # Only calculations sum parts; asked for directly, the figure needs its own tag.
        self.assertEqual(self.get("depreciation_amortization", "MRKX"),
                         [status("no tag found", "depreciation_amortization", "MRKX")])


class ShippedPartsTests(unittest.TestCase):
    def test_the_shipped_parts_are_depreciation_then_amortisation(self):
        definition = json.loads(SHIPPED.read_text(encoding="utf-8"))["depreciation_amortization"]
        self.assertEqual([p["candidates"] for p in definition["parts"]], [[DEP], [AMORT, INTANG]])
        for p in definition["parts"]:
            with self.subTest(part=p["candidates"][0]):
                self.assertIs(p["statement_required"], True)

    def test_the_loader_refuses_a_part_tag_another_metric_owns(self):
        document = json.loads(SHIPPED.read_text(encoding="utf-8"))
        document["depreciation_amortization"]["parts"][0]["candidates"] = [OI]
        self.assertRaisesRegex(ValueError, "duplicate candidate", self.load, document)

    def test_the_loader_refuses_a_single_part(self):
        document = json.loads(SHIPPED.read_text(encoding="utf-8"))
        del document["depreciation_amortization"]["parts"][1]
        self.assertRaisesRegex(ValueError, "at least two parts", self.load, document)

    def test_the_loader_refuses_an_unknown_part_field(self):
        document = json.loads(SHIPPED.read_text(encoding="utf-8"))
        document["depreciation_amortization"]["parts"][0]["rule"] = "largest"
        self.assertRaisesRegex(ValueError, "parts must be objects", self.load, document)

    def load(self, document):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return facts.load_metrics(path)


if __name__ == "__main__":
    unittest.main()
