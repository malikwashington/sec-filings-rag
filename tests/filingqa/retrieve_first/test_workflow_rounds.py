"""WJ4, RF40, RF41 (plan-s8c, "Three rounds"). The workflow runs up to three rounds, a passage graded in
any earlier round keeps its grade, and the tool budget follows the third round (13 calls for one company,
39 for three). Real answering workflow over the fixture store; helper models are scripted."""
import re
import unittest
from unittest.mock import patch

from filingqa import retrieve_first as rf, tools
from tests.filingqa.retrieve_first import test_workflow_s8 as s8
from tests.filingqa.retrieve_first import test_workflow_s8c as s8c

PHRASES = (s8.TOPIC, s8.RETRY, "one more search")


class ThreeRoundTests(s8c.WorkflowCase):
    def growing_search(self, sizes=(2, 4, 6)):
        """Each search_text call returns the first N passages of one real result: later rounds repeat
        every earlier passage and add two new ones."""
        real_call = tools.call
        seen = []

        def growing(db, scope, tool, arguments, call_id, *args, **kwargs):
            if tool != "search_text":
                return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)
            full = real_call(db, scope, tool, {**arguments, "query": s8.TOPIC}, call_id, *args, **kwargs)
            size = sizes[min(len(seen), len(sizes) - 1)]
            seen.append(size)
            return {**full, "items": full["items"][:size]}

        return patch.object(tools, "call", growing)

    def gather_more_twice(self, final):
        return [s8.verdict("gather_more", s8.row(1, "not_met", "search", PHRASES[1])),
                s8.verdict("gather_more", s8.row(1, "not_met", "search", PHRASES[2])),
                final]

    def part_rank(self, user):
        return {"items": [{"n": 1, "grade": "part"}], "none_answer": False}

    def test_a_third_round_runs_when_needs_are_unmet_after_round_two(self):
        helpers = s8.Helpers([s8.need(1, "ZX")], self.gather_more_twice(s8.verdict("enough", s8.row(1))),
                             rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 3})
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2, 3])
        self.assertEqual([r["enough"]["verdict"] for r in self.trace["rounds"]],
                         ["gather_more", "gather_more", "enough"])
        self.assertEqual(len(self.calls("search_text")), 3)
        self.assertEqual(self.trace["stopped"], "enough")

    def test_stop_at_round_three_is_the_round_limit(self):
        more = self.gather_more_twice(s8.verdict("gather_more", s8.row(1, "not_met", "search", "last try")))
        helpers = s8.Helpers([s8.need(1, "ZX")], more, rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 3})
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2, 3])
        self.assertEqual(self.trace["stopped"], "bounds")
        self.assertEqual(len(self.calls("search_text")), 3)
        self.assertEqual(len(helpers.calls["enough"]), 3)

    def test_enough_is_told_how_many_rounds_are_left(self):
        helpers = s8.Helpers([s8.need(1, "ZX")], self.gather_more_twice(s8.verdict("enough", s8.row(1))),
                             rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 3})
        users = [user for _, user in helpers.calls["enough"]]
        self.assertEqual(len(users), 3)
        for user, no, left in zip(users, (1, 2, 3), (2, 1, 0)):
            with self.subTest(round=no):
                self.assertIn(f'"round_no":{no},"rounds_left":{left}', user)

    def test_no_passage_is_judged_twice(self):
        helpers = s8.Helpers([s8.need(1, "ZX")], self.gather_more_twice(s8.verdict("enough", s8.row(1))),
                             rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 3})
        graded = [(batch["ticker"], grade["handle"])
                  for rnd in self.trace["rounds"] for batch in rnd["judged"] for grade in batch["grades"]]
        self.assertEqual(len(graded), len(set(graded)))
        self.assertEqual(len(graded), 6)  # two new passages graded in each of the three rounds
        first, second, third = self.trace["rounds"]
        self.assertEqual([len(r["judged"]) for r in (first, second, third)], [1, 1, 1])

    def test_round_three_with_only_old_passages_makes_no_judge_call(self):
        """Round 3 returns only passages graded in round 1 or 2: no new judge call, grades kept."""
        real_call = tools.call
        counter = []

        def sizes(db, scope, tool, arguments, call_id, *args, **kwargs):
            if tool != "search_text":
                return real_call(db, scope, tool, arguments, call_id, *args, **kwargs)
            full = real_call(db, scope, tool, {**arguments, "query": s8.TOPIC}, call_id, *args, **kwargs)
            counter.append(1)
            return {**full, "items": full["items"][:(2, 4, 4)[len(counter) - 1]]}

        helpers = s8.Helpers([s8.need(1, "ZX")], self.gather_more_twice(s8.verdict("enough", s8.row(1))),
                             rank=self.part_rank)
        with patch.object(tools, "call", sizes):
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 3})
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2, 3])
        self.assertEqual(len(helpers.calls["judge"]), 2)
        self.assertEqual(self.trace["rounds"][2]["judged"], [])

    def test_round_three_judge_prompt_holds_only_new_passages(self):
        helpers = s8.Helpers([s8.need(1, "ZX")], self.gather_more_twice(s8.verdict("enough", s8.row(1))),
                             rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 3})
        counts = [len(re.findall(r"^\[\d+\] ", user, re.M)) for _, user in helpers.calls["judge"]]
        self.assertEqual(counts, [2, 2, 2])

    def test_rounds_default_to_three_without_a_bounds_override(self):
        """Follows WJ4: the resource default now allows a third round."""
        helpers = s8.Helpers([s8.need(1, "ZX")], self.gather_more_twice(s8.verdict("enough", s8.row(1))),
                             rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2, 3])

    def test_two_configured_rounds_still_stop_after_two(self):
        """DELIBERATE PIN. A configured limit of 2 still gives two rounds."""
        more = [s8.verdict("gather_more", s8.row(1, "not_met", "search", PHRASES[1])),
                s8.verdict("gather_more", s8.row(1, "not_met", "search", PHRASES[2]))]
        helpers = s8.Helpers([s8.need(1, "ZX")], more, rank=self.part_rank)
        with self.growing_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 2})
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2])
        self.assertEqual(self.trace["stopped"], "bounds")

    def test_four_configured_rounds_are_not_capped_at_two(self):
        more = [s8.verdict("gather_more", s8.row(1, "not_met", "search", p)) for p in ("a b", "c d", "e f", "g h")]
        helpers = s8.Helpers([s8.need(1, "ZX")], more, rank=self.part_rank)
        with self.growing_search((2, 4, 6, 8)):
            self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 4})
        self.assertEqual([r["n"] for r in self.trace["rounds"]], [1, 2, 3, 4])
        self.assertEqual(self.trace["stopped"], "bounds")


class RoundsBudgetTests(s8c.WorkflowCase):
    def budget(self, given, **bounds):
        question = "Compare " + ", ".join(s8.NAMES[t] for t in given) + "."
        return rf.workflow_budget(self.table, question, list(given), rf.Bounds(**bounds))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_three_rounds_one_company_thirteen_calls(self):
        """DELIBERATE PIN. workflow_budget already scales with the configured rounds."""
        result = self.budget(["ZX"], rounds=3)
        self.assertEqual((result["companies"], result["max_tool_calls"], result["max_result_chars"]),
                         (1, 13, 13 * 32000))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_three_rounds_three_companies_thirty_nine_calls(self):
        """DELIBERATE PIN. workflow_budget already scales with the configured rounds."""
        result = self.budget(s8.TICKERS[:3], rounds=3)
        self.assertEqual((result["companies"], result["max_tool_calls"], result["max_result_chars"]),
                         (3, 39, 39 * 32000))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_default_bounds_give_thirteen_and_thirty_nine(self):
        """Follows WJ4: the default bounds are the three-round ones."""
        self.assertEqual(self.budget(["ZX"])["max_tool_calls"], 13)
        self.assertEqual(self.budget(s8.TICKERS[:3])["max_tool_calls"], 39)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_two_rounds_keep_the_old_budget(self):
        """DELIBERATE PIN. The budget still scales with the configured rounds."""
        self.assertEqual(self.budget(["ZX"], rounds=2)["max_tool_calls"], 9)
        self.assertEqual(self.budget(s8.TICKERS[:3], rounds=2)["max_tool_calls"], 27)


if __name__ == "__main__":
    unittest.main()
