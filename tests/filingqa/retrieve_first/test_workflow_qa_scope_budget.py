"""RF38. Size the search budget using the same companies as retrieval."""
import unittest
from dataclasses import replace

from filingqa import companies
from filingqa.retrieve_first import Bounds, workflow_budget


class WorkflowScopeBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = replace(companies.load(), stored=frozenset({"AAPL", "TSLA", "JPM", "MSFT"}))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_disjoint_page_selection_sizes_all_named_companies(self):
        question = "Compare risks at Apple, Tesla, and JPMorgan."
        bounds = Bounds(rounds=2, needs_per_company=4)
        expected = {"companies": 3, "candidate_searches": 0,
                    "max_tool_calls": 27, "max_result_chars": 864000}
        self.assertEqual(workflow_budget(self.table, question, ["MSFT"], bounds), expected)
        self.assertEqual(workflow_budget(self.table, question, [], bounds), expected)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_overlap_counts_distinct_extras_and_respects_configured_cost(self):
        question = "Compare Apple, Tesla and JPMorgan."
        given = ["JPM", "MSFT", "JPM"]
        bounds = Bounds(rounds=3, needs_per_company=2)
        self.assertEqual(workflow_budget(self.table, question, given, bounds, per_call=500),
                         {"companies": 4, "candidate_searches": 0,
                          "max_tool_calls": 28, "max_result_chars": 14000})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_open_and_sector_without_given_tickers(self):
        """DELIBERATE PIN. Open discovery and sector sizing retain their own call allowances."""
        bounds = Bounds(companies=8, rounds=2, needs_per_company=4, candidate_searches=3)
        # Only JPM is stored in the Diversified Banks sub-industry in this table.
        self.assertEqual(workflow_budget(self.table, "Compare diversified banks.", [], bounds),
                         {"companies": 1, "candidate_searches": 0,
                          "max_tool_calls": 9, "max_result_chars": 288000})
        self.assertEqual(workflow_budget(self.table, "Who discusses tariffs?", [], bounds),
                         {"companies": 8, "candidate_searches": 3,
                          "max_tool_calls": 75, "max_result_chars": 2400000})
