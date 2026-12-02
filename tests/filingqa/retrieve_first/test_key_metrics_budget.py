"""RF44. Budget one annual get_facts call per standard metric and kept company."""
import unittest
from unittest.mock import patch

from filingqa import retrieve_first as rf


class KeyMetricsBudgetTests(unittest.TestCase):
    def assert_budget(self, tickers, bounds, calls, per_call, *, resolved=None):
        with patch.object(rf.companies, "resolve", return_value=resolved):
            budget = rf.workflow_budget(None, "Which companies face supply risks?", tickers,
                                        bounds, per_call=per_call)
        self.assertEqual((budget["max_tool_calls"], budget["max_result_chars"]),
                         (calls, calls * per_call))

    def test_one_explicit_company_three_rounds(self):
        self.assert_budget(["AAPL"], rf.Bounds(rounds=3), 18, 32000)

    def test_three_named_companies_three_rounds(self):
        resolution = {"companies": [{"ticker": t} for t in ("AAPL", "MSFT", "JPM")], "sectors": []}
        self.assert_budget([], rf.Bounds(rounds=3), 54, 709, resolved=resolution)

    def test_large_sector_adds_metrics_only_for_kept_companies(self):
        resolution = {"companies": [], "sectors": [{"tickers": ["A", "B", "C", "D", "E"]}]}
        bounds = rf.Bounds(companies=2, candidate_searches=3, rounds=1, needs_per_company=2)
        # Five sizing calls, three candidate searches, then (2 ordinary + 1 selection + 5 metrics) x 2.
        self.assert_budget([], bounds, 24, 101, resolved=resolution)

    def test_unresolved_theme_reserves_metrics_for_the_bounded_scope(self):
        bounds = rf.Bounds(companies=3, candidate_searches=2, rounds=2, needs_per_company=1)
        self.assert_budget([], bounds, 2 + 3 * (2 + 1 + 5), 512,
                           resolved={"companies": [], "sectors": []})

    def test_reservation_tracks_the_standard_metric_list(self):
        with patch.object(rf, "KEY_METRICS", ("revenue", "ebitda"), create=True):
            self.assert_budget(["AAPL"], rf.Bounds(rounds=3), 13 + 2, 1000)
