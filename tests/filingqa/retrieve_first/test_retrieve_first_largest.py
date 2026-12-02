"""RF34 and RF35: a "largest" question is ranked by revenue in code, whichever path chose its companies."""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from filingqa import retrieve_first as rf, standin


MESSAGE = {"type": "message", "content": [{"type": "output_text", "text": "fixture answer"}]}
LATEST = "2025-12-31"

# Fifteen members with distinct revenues; REVENUE order is the true ranking.
REVENUE = {
    "JNJ": 880, "MRK": 640, "PFE": 630, "ABBV": 560, "LLY": 450, "BMY": 480, "AMGN": 330,
    "GILD": 290, "ZTS": 95, "VRTX": 110, "REGN": 140, "BIIB": 96, "VTRS": 150, "INCY": 42, "MRNA": 30,
}
PHARMA = sorted(REVENUE)
TOP_EIGHT = sorted(REVENUE, key=REVENUE.get, reverse=True)[:8]
REST = sorted(REVENUE, key=REVENUE.get, reverse=True)[8:]
# Must fail an unranked build: eight proposals that are not the top eight, in an order
# that is neither alphabetical nor by revenue.
PROPOSED = ["MRK", "VTRS", "JNJ", "INCY", "AMGN", "REGN", "PFE", "BMY"]


def measured(ticker):
    return {"ticker": ticker, "revenue": str(REVENUE[ticker]), "period_end": LATEST}


def result(action, items):
    payload = {"v": 1, "call_id": "fixture", "tool": action["tool"], "items": items, "left_out": None}
    return {
        "type": "mcp_call", "status": "completed", "name": action["tool"],
        "arguments": json.dumps(action["arguments"]), "output": json.dumps(payload), "error": None,
    }


class Inner:
    last_error = None
    calls = 0

    def create_response(self, request):
        return {"output": [MESSAGE], "usage": None}


def needs_reply(companies):
    def call(model, system, user, schema):
        value = {"companies": list(companies), "sectors": [], "phrases": [], "period": None,
                 "needs": [], "unknown_metrics": []}
        return {"status": "ok", "reason": None, "value": value, "usage": None, "cost_usd": "0"}
    return call


class LargestRankingTests(unittest.TestCase):
    def run_question(self, *, sector, proposed, largest, revenue=REVENUE):
        resolution = {
            "v": 1, "companies": [], "not_in_corpus": [], "table_sha256": "fixture",
            "sectors": [{"label": "Pharmaceuticals", "text": "pharmaceutical", "tickers": list(sector)}]
            if sector else [],
        }
        if largest is not None:
            resolution["largest"] = largest
        table = SimpleNamespace(
            companies=[{"sub_industry": "Pharmaceuticals", "tickers": [ticker], "names": [ticker]}
                       for ticker in sorted(set(sector) | set(proposed))],
            stored=frozenset(sector) | frozenset(proposed),
        )
        provider = rf.WorkflowProvider(Inner(), table, needs_reply(proposed), {
            "needs_model": "fixture-needs", "judge_model": "none", "enough_model": "none",
        })
        request = {
            "input": "Which are the largest pharmaceutical companies?\n\nCompanies in scope:  "
                     "(chosen by the workflow from the question).\nForms in scope: 10-K, 10-Q.",
            "tools": [{"type": "mcp"}],
        }
        calls = []

        def run(tool, actions):
            replies = []
            for action in actions:
                calls.append(copy.deepcopy(action))
                items = [
                    {"kind": "evidence", "ticker": ticker, "period_end": LATEST,
                     "value": str(revenue[ticker]), "metric": "revenue", "span": "year"}
                    for ticker in action["arguments"]["tickers"] if ticker in revenue
                ]
                replies.append(result(action, items))
            return [{"type": "mcp_list_tools"}, *replies]

        with patch.object(rf.companies, "resolve", return_value=resolution), \
                patch.object(rf.companies, "lookup", side_effect=lambda _table, ticker: {
                    "status": "found", "ticker": ticker, "name": ticker, "how": "ticker",
                }), \
                patch.object(rf, "_run_workflow_rounds", return_value=[]), \
                patch.object(rf, "_select_calls", return_value=[]), \
                patch.object(standin, "run_calls", run):
            response = provider.create_response(request)
        return response["workflow"], calls

    def test_model_proposal_does_not_replace_the_sector_ranking(self):
        trace, calls = self.run_question(sector=PHARMA, proposed=PROPOSED, largest=True)
        scope = trace["scope"]
        self.assertEqual(scope["how"], "sector_largest")
        self.assertEqual(scope["tickers"], TOP_EIGHT)
        self.assertNotEqual(scope["tickers"], PROPOSED)
        self.assertEqual(scope["largest"], {
            "measure": "revenue", "of": 15, "missing": [],
            "kept": [measured(ticker) for ticker in TOP_EIGHT],
            "dropped": [measured(ticker) for ticker in REST],
        })
        self.assertEqual([call["arguments"]["tickers"] for call in calls], [[ticker] for ticker in PHARMA])

    def test_proposal_only_scope_is_ranked_to_the_asked_count(self):
        trace, _ = self.run_question(sector=(), proposed=PROPOSED, largest=3)
        largest = trace["scope"]["largest"]
        self.assertEqual(trace["scope"]["tickers"], ["JNJ", "MRK", "PFE"])
        self.assertEqual(largest["of"], 8)
        self.assertEqual([row["ticker"] for row in largest["dropped"]], ["BMY", "AMGN", "VTRS", "REGN", "INCY"])

    def test_sector_within_the_bound_is_ranked_with_nothing_dropped(self):
        trace, calls = self.run_question(sector=["PFE", "MRNA", "JNJ"], proposed=(), largest=True)
        self.assertEqual(trace["scope"]["how"], "sector_largest")
        self.assertEqual(trace["scope"]["tickers"], ["JNJ", "PFE", "MRNA"])
        self.assertEqual(trace["scope"]["largest"]["dropped"], [])
        self.assertEqual(len(calls), 3)

    def test_count_above_the_company_bound_is_cut_to_the_bound(self):
        trace, _ = self.run_question(sector=PHARMA, proposed=(), largest=12)
        self.assertEqual(trace["scope"]["tickers"], TOP_EIGHT)
        self.assertEqual(len(trace["scope"]["largest"]["dropped"]), 7)

    def test_company_without_revenue_is_left_out_with_its_reason(self):
        revenue = {ticker: value for ticker, value in REVENUE.items() if ticker != "PFE"}
        trace, _ = self.run_question(sector=["PFE", "MRNA", "JNJ"], proposed=(), largest=2, revenue=revenue)
        largest = trace["scope"]["largest"]
        self.assertEqual(trace["scope"]["tickers"], ["JNJ", "MRNA"])
        self.assertEqual(largest["dropped"], [{"ticker": "PFE", "revenue": None, "period_end": None}])
        self.assertEqual(largest["missing"], [{"ticker": "PFE", "why": "no_value"}])

    def test_without_largest_a_proposal_is_not_ranked(self):
        """DELIBERATE PIN (atom note MS12): only "largest" questions change the proposal path."""
        trace, calls = self.run_question(sector=PHARMA, proposed=PROPOSED, largest=None)
        self.assertEqual(trace["scope"]["how"], "proposed")
        self.assertEqual(trace["scope"]["tickers"], PROPOSED)
        self.assertNotIn("largest", trace["scope"])
        self.assertEqual(calls, [])


class GatherScopeLabelTests(unittest.TestCase):
    def scope(self, *, hint, proposed, sector, largest=True):
        resolution = {"companies": [], "sectors": [{"tickers": list(sector)}] if sector else []}
        if largest is not None:
            resolution["largest"] = largest
        needs = {"proposed": {"companies": list(proposed), "sectors": []}}
        if hint is not None:
            needs["scope_hint"] = hint
        table = SimpleNamespace(companies=[], stored=frozenset(sector) | frozenset(proposed))
        with patch.object(rf.companies, "lookup", side_effect=lambda _table, ticker: {
            "status": "found", "ticker": ticker,
        }):
            return rf._gather_scope({"tickers": [], "how": None}, needs, resolution, table)

    def test_hinted_sector_with_proposal_is_labelled_sector(self):
        self.assertEqual(self.scope(hint=PHARMA, proposed=PROPOSED, sector=PHARMA), (PHARMA, "sector"))

    def test_unhinted_sector_with_proposal_is_labelled_sector(self):
        tickers, how = self.scope(hint=None, proposed=PROPOSED + ["ORCL"], sector=PHARMA)
        self.assertEqual((tickers, how), (PHARMA + ["ORCL"], "sector"))

    def test_proposal_without_sector_stays_proposed(self):
        self.assertEqual(self.scope(hint=PROPOSED, proposed=PROPOSED, sector=()), (PROPOSED, "proposed"))
        self.assertEqual(self.scope(hint=None, proposed=PROPOSED, sector=()), (PROPOSED, "proposed"))

    def test_without_largest_the_proposal_keeps_its_label(self):
        self.assertEqual(self.scope(hint=PROPOSED, proposed=PROPOSED, sector=PHARMA, largest=None),
                         (PROPOSED, "proposed"))
        self.assertEqual(self.scope(hint=None, proposed=PROPOSED, sector=PHARMA, largest=None),
                         (PROPOSED, "proposed"))


if __name__ == "__main__":
    unittest.main()
