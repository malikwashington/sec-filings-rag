"""RF38. Size the search budget using the same companies as retrieval."""
import unittest
from dataclasses import replace

from filingqa import companies
from filingqa.retrieve_first import Bounds, workflow_budget


class WorkflowScopeBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = replace(companies.load(), stored=frozenset({"AAPL", "TSLA", "JPM", "MSFT"}))

    def test_disjoint_page_selection_sizes_all_named_companies(self):
        question = "Compare risks at Apple, Tesla, and JPMorgan."
        bounds = Bounds(rounds=2, needs_per_company=4)
        expected = {"companies": 3, "candidate_searches": 0,
                    "max_tool_calls": 42, "max_result_chars": 1344000}
        self.assertEqual(workflow_budget(self.table, question, ["MSFT"], bounds), expected)
        self.assertEqual(workflow_budget(self.table, question, [], bounds), expected)

    def test_overlap_counts_distinct_extras_and_respects_configured_cost(self):
        question = "Compare Apple, Tesla and JPMorgan."
        given = ["JPM", "MSFT", "JPM"]
        bounds = Bounds(rounds=3, needs_per_company=2)
        self.assertEqual(workflow_budget(self.table, question, given, bounds, per_call=500),
                         {"companies": 4, "candidate_searches": 0,
                          "max_tool_calls": 48, "max_result_chars": 24000})

    def test_open_and_sector_without_given_tickers(self):
        """DELIBERATE PIN. Open discovery and sector sizing retain their own call allowances."""
        bounds = Bounds(companies=8, rounds=2, needs_per_company=4, candidate_searches=3)
        # Only JPM is stored in the Diversified Banks sub-industry in this table.
        self.assertEqual(workflow_budget(self.table, "Compare diversified banks.", [], bounds),
                         {"companies": 1, "candidate_searches": 0,
                          "max_tool_calls": 14, "max_result_chars": 448000})
        self.assertEqual(workflow_budget(self.table, "Who discusses tariffs?", [], bounds),
                         {"companies": 8, "candidate_searches": 3,
                          "max_tool_calls": 115, "max_result_chars": 3680000})
