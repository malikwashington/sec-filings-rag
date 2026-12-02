"""The metrics loader refuses a malformed `fallback` on a calculated metric (D119)."""
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts  # noqa: E402

SHIPPED = ROOT / "filingqa" / "resources" / "metrics.json"


class FallbackLoaderTests(unittest.TestCase):
    def load(self, metric="ebitda", change=None):
        document = json.loads(SHIPPED.read_text(encoding="utf-8"))
        if change is not None:
            change(document[metric].get("fallback") or document["ebitda"]["fallback"], document[metric])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "metrics.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return facts.load_metrics(path)

    def refused(self, pattern, change, metric="ebitda"):
        with self.assertRaisesRegex(ValueError, pattern):
            self.load(metric, change)

    def test_the_shipped_file_loads(self):
        loaded = self.load()
        self.assertEqual(loaded["ebitda"]["fallback"]["basis"], "pretax")
        self.assertIn("fallback", loaded["ebitda_margin"])

    def test_a_fallback_that_is_not_an_object(self):
        for value in ("pretax", ["pretax_income"], None, 3):
            with self.subTest(value=value):
                self.refused("fallback must be an object", lambda fb, metric, v=value: metric.update(fallback=v))

    def test_a_fallback_on_a_growth_metric(self):
        self.refused("fallback must be an object on a sum or ratio",
                     lambda fb, metric: metric.update(fallback=deepcopy(fb)), metric="revenue_growth")

    def test_basis_label_and_when_missing_must_be_strings(self):
        for field in ("basis", "label", "when_missing"):
            for value in (None, 1, ["x"]):
                with self.subTest(field=field, value=value):
                    self.refused(f"fallback.{field} must be a string",
                                 lambda fb, metric, f=field, v=value: fb.update({f: v}))
        self.refused("fallback.label must be a string", lambda fb, metric: fb.pop("label"))

    def test_when_missing_must_be_an_input_of_the_main_route(self):
        self.refused("when_missing must be an input", lambda fb, metric: fb.update(when_missing="revenue"))

    def test_inputs_must_be_a_list_of_known_metrics(self):
        self.refused("fallback.plus must name", lambda fb, metric: fb.update(plus="pretax_income"))
        self.refused("fallback.plus must name", lambda fb, metric: fb.update(plus=["pretax_income", "nope"]))
        self.refused("fallback.minus must name", lambda fb, metric: fb.update(minus=["nope"]))

    def test_a_fallback_with_no_inputs(self):
        self.refused("needs the inputs its rule needs", lambda fb, metric: fb.update(plus=[]))

    def test_a_ratio_fallback_needs_over_and_a_sum_fallback_must_not_have_it(self):
        self.refused("needs the inputs its rule needs", lambda fb, metric: fb.pop("over"), metric="ebitda_margin")
        self.refused("needs the inputs its rule needs", lambda fb, metric: fb.update(over=["revenue"]))


if __name__ == "__main__":
    unittest.main()
