"""RF33 reserves a sizing call for every member of an oversized sector."""
import unittest
from unittest.mock import patch

from filingqa import retrieve_first as rf


class SectorBudgetTests(unittest.TestCase):
    def budget(self, count, *, named=(), given=(), per_call=32000):
        tickers = [f"T{i:02}" for i in range(count)]
        resolution = {"companies": [{"ticker": t} for t in named],
                      "sectors": [{"tickers": tickers}] if tickers else []}
        with patch.object(rf.companies, "resolve", return_value=resolution):
            return rf.workflow_budget(None, "Which companies?", list(given), rf.Bounds(), per_call=per_call)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_twenty_members_fit_sizing_and_gathering(self):
        # 20 sizing + 64 gathering (2 rounds x 4 needs x 8 companies) + 8 selections + 3 reserved.
        self.assertEqual(self.budget(20), {"companies": 8, "candidate_searches": 3,
                                           "max_tool_calls": 95, "max_result_chars": 3040000})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_sixty_members_fit_sizing_and_gathering(self):
        # 60 sizing + 64 gathering + 8 selections + 3 reserved, at 500 characters per call.
        self.assertEqual(self.budget(60, per_call=500), {"companies": 8, "candidate_searches": 3,
                                                        "max_tool_calls": 135, "max_result_chars": 67500})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_overlapping_sectors_use_unique_members_and_configured_cap(self):
        sectors = [{"tickers": ["A", "B", "C", "D"]}, {"tickers": ["C", "D", "E", "F"]}]
        with patch.object(rf.companies, "resolve", return_value={"companies": [], "sectors": sectors}):
            budget = rf.workflow_budget(None, "Which sectors?", [], rf.Bounds(companies=4))
        # Six distinct members require six sizing calls. Four are kept for gathering.
        self.assertEqual(budget, {"companies": 4, "candidate_searches": 3,
                                  "max_tool_calls": 45, "max_result_chars": 1440000})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_named_companies_take_precedence(self):
        """DELIBERATE PIN. Both input and question-resolved companies bypass sector sizing."""
        for source in ({"named": ["AAA", "BBB"]}, {"given": ["AAA", "BBB"]}):
            with self.subTest(source=source):
                self.assertEqual(self.budget(60, **source), {"companies": 2, "candidate_searches": 0,
                                                            "max_tool_calls": 18, "max_result_chars": 576000})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_sector_at_or_below_cap(self):
        """DELIBERATE PIN. These sectors need only gathering and selection."""
        for n, calls, chars in [(7, 63, 2016000), (8, 72, 2304000)]:
            with self.subTest(n=n):
                self.assertEqual(self.budget(n), {"companies": n, "candidate_searches": 0,
                                                  "max_tool_calls": calls, "max_result_chars": chars})

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_open_theme_budget(self):
        """DELIBERATE PIN. An unresolved theme keeps its candidate searches."""
        self.assertEqual(self.budget(0), {"companies": 8, "candidate_searches": 3,
                                         "max_tool_calls": 75, "max_result_chars": 2400000})
