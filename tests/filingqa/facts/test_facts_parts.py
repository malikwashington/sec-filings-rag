"""Metric `parts` (a figure that is the sum of separately tagged pieces): what load_metrics
refuses, and that part_sum_picks gives no sum when the parts cover different periods."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts  # noqa: E402

PART_A = {"candidates": ["us-gaap:Depreciation"]}
PART_B = {"candidates": ["us-gaap:AmortizationOfIntangibleAssets"]}


def definition(**changes):
    base = {"kind": "duration", "unit": "USD", "rule": "first",
            "candidates": ["us-gaap:DepreciationDepletionAndAmortization"],
            "parts": [dict(PART_A), dict(PART_B)]}
    base.update(changes)
    return base


def load(metric):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "metrics.json"
        path.write_text(json.dumps({"dda": metric}), encoding="utf-8")
        return facts.load_metrics(path)


class ValidatePartsTests(unittest.TestCase):
    def test_valid_parts_load(self):
        self.assertEqual(load(definition())["dda"]["parts"], [PART_A, PART_B])

    def test_parts_on_a_non_duration_metric_are_refused(self):
        with self.assertRaises(ValueError) as caught:
            load(definition(kind="instant"))
        self.assertIn("parts", str(caught.exception))

    def test_fewer_than_two_parts_or_not_a_list_are_refused(self):
        for parts in ([dict(PART_A)], [], "parts", {"candidates": ["x"]}):
            with self.subTest(parts=parts), self.assertRaises(ValueError):
                load(definition(parts=parts))

    def test_part_candidates_empty_missing_or_not_strings_are_refused(self):
        for candidates in ([], None, "us-gaap:Depreciation", [1], ["us-gaap:Depreciation", None]):
            with self.subTest(candidates=candidates):
                bad = {"candidates": candidates}
                with self.assertRaises(ValueError) as caught:
                    load(definition(parts=[bad, dict(PART_B)]))
                self.assertIn("candidates", str(caught.exception))
        with self.assertRaises(ValueError):
            load(definition(parts=[{}, dict(PART_B)]))

    def test_label_strict_and_statement_required_must_be_booleans(self):
        for flag in ("label_strict", "statement_required"):
            for value in (1, 0, "true", None, []):
                with self.subTest(flag=flag, value=value):
                    bad = dict(PART_A, **{flag: value})
                    with self.assertRaises(ValueError) as caught:
                        load(definition(parts=[bad, dict(PART_B)]))
                    self.assertIn(flag, str(caught.exception))

    def test_an_unknown_part_field_is_refused(self):
        with self.assertRaises(ValueError):
            load(definition(parts=[dict(PART_A, rule="first"), dict(PART_B)]))


def pick(start, value, accession="A1", end="2022-12-31"):
    return {"accession": accession, "period_start": start, "period_end": end, "value": value}


class PartSumPicksTests(unittest.TestCase):
    def sums(self, first, second):
        returns = [(first, None, None), (second, None, None)]
        with mock.patch.object(facts, "_filing_picks_with_refused", side_effect=returns):
            return facts.part_sum_picks(None, ["T"], definition(), "year", None, None, set())

    def test_parts_over_the_same_period_are_summed(self):
        result = self.sums([pick("2022-01-01", "5")], [pick("2022-01-01", "4")])
        self.assertEqual([found["value"] for found in result], ["9"])

    def test_parts_with_different_period_starts_give_no_sum(self):
        self.assertEqual(self.sums([pick("2022-01-01", "5")], [pick("2022-07-01", "4")]), [])


if __name__ == "__main__":
    unittest.main()
