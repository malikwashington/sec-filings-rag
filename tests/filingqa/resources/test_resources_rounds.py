"""WJ4 and WJ5. `defaults.bounds` of workflow.json: rounds 3, seconds 90 (WJ4) and the per-question helper cost bound 5.00 (WJ5, owner ruling: was 1.10); nothing else changes."""
import json
import unittest
from pathlib import Path

from filingqa import canonical, retrieve_first as rf

RESOURCE = Path(rf.__file__).with_name("resources") / "workflow.json"
OPUS = "claude-opus-5-5"


class WorkflowRoundsDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.raw = RESOURCE.read_bytes()
        self.data = json.loads(self.raw)

    def test_bounds_are_three_rounds_5_dollars_90_seconds(self):
        self.assertEqual(self.data["defaults"]["bounds"], {
            "rounds": 3, "companies": 8, "cost_usd": "5.00", "seconds": 90,
            "needs_per_company": 4, "candidate_searches": 3})

    def test_cost_bound_is_the_string_not_a_number(self):
        self.assertEqual(self.data["defaults"]["bounds"]["cost_usd"], "5.00")

    def test_bounds_class_reads_the_new_defaults(self):
        bounds = rf.Bounds()
        self.assertEqual((bounds.rounds, bounds.cost_usd, bounds.seconds), (3, "5.00", 90))

    def test_new_state_carries_the_new_bounds(self):
        state = rf.new_state("What changed?", ["ZX"], ["10-K"])
        bounds = state["settings"]["bounds"]
        self.assertEqual((bounds["rounds"], bounds["cost_usd"], bounds["seconds"]), (3, "5.00", 90))

    def test_everything_else_in_defaults_is_unchanged(self):
        """DELIBERATE PIN."""
        defaults = self.data["defaults"]
        self.assertEqual((defaults["candidates"], defaults["chars"], defaults["effort"], defaults["per_company"]),
                         (20, 1200, "low", 6))
        for key in ("enough_model", "judge_model", "needs_model"):
            self.assertEqual(defaults[key], OPUS)
        self.assertEqual(self.data["prices"], {OPUS: {"input": "4.00", "output": "20.00"}})

    def test_rubrics_are_unchanged(self):
        """DELIBERATE PIN. The rubric digests do not change: names and texts stay as they are."""
        self.assertEqual(set(self.data["rubrics"]), {"enough-1", "judge-1", "needs-1"})
        for rubric in self.data["rubrics"].values():
            self.assertEqual(set(rubric), {"text", "schema"})

    def test_file_stays_canonical(self):
        """DELIBERATE PIN."""
        self.assertEqual(self.raw, canonical(self.data))


if __name__ == "__main__":
    unittest.main()
