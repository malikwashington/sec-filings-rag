"""Summed depreciation and amortisation lines render with a label.

When EBITDA sums depreciation and amortisation (see tests/filingqa/calc/test_calc_da_parts.py),
each line is rendered from its own fact. The line is read by its part's label rule, so it shows
the label the filing prints beside it; if none passes, a label made from the tag's words.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import record  # noqa: E402
from tests.filingqa.calc.test_calc_da_parts import AMORT, DEP, INTANG, DaPartsCase  # noqa: E402


class PartLabelTests(DaPartsCase):
    def labels(self, ticker):
        [item] = self.get("ebitda", ticker)
        rendered = record.render_calc(self.db, item)
        return [(entry["metric"], entry["rendered"]["label"]) for entry in rendered["inputs"]]

    def test_each_summed_line_shows_its_printed_label(self):
        self.assertEqual(self.labels("MRKX"), [
            ("operating_income", "Operating income"),
            ("depreciation_amortization", "Depreciation"),
            ("depreciation_amortization", "Amortization"),
        ])

    def test_amortisation_of_intangibles_shows_its_printed_label(self):
        self.assertEqual(self.labels("INT")[1:], [
            ("depreciation_amortization", "Depreciation"),
            ("depreciation_amortization", "Amortization of intangible assets"),
        ])

    def test_a_summed_line_never_renders_without_a_label(self):
        for ticker in ("MRKX", "INT", "PTX"):
            with self.subTest(ticker=ticker):
                self.assertTrue(all(label for _, label in self.labels(ticker)))

    def test_a_total_keeps_the_total_s_label_rule(self):
        self.assertEqual(self.labels("TOT")[1], ("depreciation_amortization", "Depreciation and amortization"))


class TagWordsTests(unittest.TestCase):
    def test_the_fallback_label_is_the_tag_in_words(self):
        self.assertEqual(record._tag_words(DEP), "Depreciation")
        self.assertEqual(record._tag_words(INTANG), "Amortization of intangible assets")
        self.assertEqual(record._tag_words(AMORT), "Adjustment for amortization")


if __name__ == "__main__":
    unittest.main()
