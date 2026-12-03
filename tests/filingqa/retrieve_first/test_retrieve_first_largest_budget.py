"""A "largest" question's budget holds one revenue lookup per company it may rank."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from filingqa import model_steps, retrieve_first as rf


def budget(sector=(), largest=None):
    resolution = {"companies": [], "sectors": [{"tickers": list(sector)}] if sector else []}
    if largest is not None:
        resolution["largest"] = largest
    with patch.object(rf.companies, "resolve", return_value=resolution):
        return rf.workflow_budget(SimpleNamespace(), "Which are the largest?", [], rf.Bounds())


class LargestBudgetTests(unittest.TestCase):
    def setUp(self):
        bounds = rf.Bounds()
        self.per_company = bounds.rounds * bounds.needs_per_company + 1 + len(rf.KEY_METRICS)
        self.searches = bounds.candidate_searches
        self.assertEqual(model_steps.PROPOSED_COMPANIES, 8)

    def test_small_sector_gets_a_lookup_per_member_and_per_possible_proposal(self):
        members = ["PFE", "JNJ", "MRK"]
        plain = budget(members)
        ranked = budget(members, largest=True)
        self.assertEqual(plain["max_tool_calls"], 3 * self.per_company)
        self.assertEqual(ranked["max_tool_calls"], 3 + 8 + 3 * self.per_company)
        self.assertEqual(ranked["max_result_chars"], ranked["max_tool_calls"] * 32000)
        self.assertEqual(ranked["companies"], 3)

    def test_large_sector_adds_proposals_outside_it(self):
        members = [f"C{i:02}" for i in range(1, 14)]
        self.assertEqual(budget(members)["max_tool_calls"], 13 + self.searches + 8 * self.per_company)
        self.assertEqual(budget(members, largest=3)["max_tool_calls"],
                         13 + 8 + self.searches + 8 * self.per_company)

    def test_proposal_only_question_gets_a_lookup_per_proposed_company(self):
        self.assertEqual(budget()["max_tool_calls"], self.searches + 8 * self.per_company)
        self.assertEqual(budget(largest=True)["max_tool_calls"], 8 + self.searches + 8 * self.per_company)

    def test_given_tickers_are_not_ranked_and_get_no_lookups(self):
        resolution = {"companies": [], "sectors": [], "largest": True}
        with patch.object(rf.companies, "resolve", return_value=resolution):
            given = rf.workflow_budget(SimpleNamespace(), "Which are the largest?", ["AAPL"], rf.Bounds())
        self.assertEqual(given["max_tool_calls"], self.per_company)


if __name__ == "__main__":
    unittest.main()
