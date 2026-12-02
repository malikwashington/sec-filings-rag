"""RF28: bound an oversized sector by latest annual revenue, not search hits."""
import copy
import inspect
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from filingqa import retrieve_first as rf, standin


FORMS = ("10-K", "10-Q")
MESSAGE = {"type": "message", "content": [{"type": "output_text", "text": "fixture answer"}]}


def measured(ticker, revenue, period_end="2025-12-31"):
    return {"ticker": ticker, "revenue": revenue, "period_end": period_end}


def sizing_actions(members):
    return [{"need": None, "tool": "get_facts",
             "arguments": {"tickers": [ticker], "metric": "revenue", "span": "year"}}
            for ticker in members]


def recorded(calls):
    return [dict(call, sequence=i) for i, call in enumerate(calls, 1)]


def result(action, items=(), code=None, server_stop=False):
    failed = code is not None
    payload = {"v": 1, "error": {"code": code}} if failed else {
        "v": 1, "call_id": "fixture", "tool": action["tool"],
        "items": list(items), "left_out": None,
    }
    if server_stop:
        payload.update(items=[], note=["No more searches: answer now from what you have."])
    return {
        "type": "mcp_call", "status": "failed" if failed else "completed",
        "name": action["tool"], "arguments": json.dumps(action["arguments"]),
        "output": None if failed else json.dumps(payload),
        "error": payload["error"] if failed else None,
    }


def revenue_items(facts, tickers):
    items = []
    for ticker in tickers:
        for period_end, value in facts.get(ticker, ()):
            if value is None:
                items.append({"kind": "status", "ticker": ticker, "period_end": period_end,
                              "status": "no tag found"})
            else:
                items.append({
                    "kind": "evidence", "ticker": ticker, "period_end": period_end,
                    "value": value, "metric": "revenue", "span": "year",
                })
    return items


class Inner:
    last_error = None

    def __init__(self):
        self.calls = 0

    def create_response(self, request):
        self.calls += 1
        return {"output": [MESSAGE], "usage": {"total_tokens": 1}}


class LargestByRevenueTests(unittest.TestCase):
    def run_largest(self, members, limit, facts=None, code=None, server_stop=False):
        from filingqa.retrieve_first import largest_by_revenue

        state = rf.new_state("Which companies are largest?", [], list(FORMS))
        state["_tool_usage"] = {"calls": 0, "chars": 0}
        calls = []
        results = []

        def run(tool, actions):
            replies = []
            for action in actions:
                calls.append(copy.deepcopy(action))
                replies.append(result(action, revenue_items(facts or {}, action["arguments"]["tickers"]),
                                      code=code, server_stop=server_stop))
            results.extend(replies)
            return [{"type": "mcp_list_tools"}, *replies]

        with patch.object(standin, "run_calls", run):
            largest = largest_by_revenue(state, {"type": "mcp"}, members, limit)
        return largest, state, calls, results

    def test_signature(self):
        from filingqa.retrieve_first import largest_by_revenue

        self.assertEqual(list(inspect.signature(largest_by_revenue).parameters),
                         ["state", "tool", "members", "limit"])

    def test_thirteen_members_per_company_call_shape_and_tool_usage(self):
        members = [f"C{i:02}" for i in range(1, 14)]
        facts = {ticker: [("2025-12-31", str(i * 100))] for i, ticker in enumerate(members, 1)}
        facts["C07"] = facts["C08"] = [("2025-12-31", "700")]
        largest, state, calls, results = self.run_largest(members, 8, facts)
        kept = ["C13", "C12", "C11", "C10", "C09", "C07", "C08", "C06"]
        dropped = ["C05", "C04", "C03", "C02", "C01"]
        self.assertEqual(largest, {
            "measure": "revenue", "of": 13, "missing": [],
            "kept": [measured(ticker, facts[ticker][0][1]) for ticker in kept],
            "dropped": [measured(ticker, facts[ticker][0][1]) for ticker in dropped],
        })
        self.assertEqual(calls, sizing_actions(members))
        self.assertEqual(state["rounds"], [{
            "n": 1, "actions": recorded(calls), "judged": [],
        }])
        self.assertEqual(state["_tool_usage"], {"calls": 13, "chars": sum(len(r["output"]) for r in results)})
        self.assertIsNone(state["stop"])

    def test_member_after_twenty_is_measured(self):
        members = [f"C{i:02}" for i in range(21, 0, -1)]
        facts = {ticker: [("2025-12-31", "1")] for ticker in members}
        largest, _, calls, _ = self.run_largest(members, 8, facts)
        self.assertEqual(calls, sizing_actions(members))
        self.assertEqual(largest["of"], 21)
        self.assertIn(measured(members[20], "1"), largest["kept"])

    def test_latest_period_wins_and_same_period_tie_takes_larger_value(self):
        """Revenue selection is independent of response order."""
        facts = {
            "AAA": [("2025-12-31", "10"), ("2024-12-31", "1000")],
            "BBB": [("2025-12-31", "20"), ("2025-12-31", "30")],
            "CCC": [("2024-12-31", "2000"), ("2025-12-31", "20")],
        }
        largest, _, calls, _ = self.run_largest(["AAA", "BBB", "CCC"], 2, facts)
        self.assertEqual(largest, {
            "measure": "revenue", "of": 3, "missing": [],
            "kept": [measured("BBB", "30"), measured("CCC", "20")],
            "dropped": [measured("AAA", "10")],
        })
        self.assertNotIn("period_end", calls[0]["arguments"])

    def test_missing_and_absent_tickers_come_last_in_ticker_order(self):
        """A measured zero ranks ahead of missing revenue."""
        facts = {"BBB": [("2025-12-31", "0")], "CCC": [("2025-12-31", None)],
                 "DDD": [("2025-12-31", "0")]}
        largest, _, _, _ = self.run_largest(["DDD", "CCC", "BBB", "AAA"], 4, facts)
        self.assertEqual(largest, {
            "measure": "revenue", "of": 4,
            "missing": [{"ticker": t, "why": "no_value"} for t in ("AAA", "CCC")],
            "kept": [measured("BBB", "0"), measured("DDD", "0"),
                     measured("AAA", None, None), measured("CCC", None, None)],
            "dropped": [],
        })

    def test_revenue_comparison_uses_decimal_not_float(self):
        facts = {
            "AAA": [("2025-12-31", "9007199254740992.00")],
            "BBB": [("2025-12-31", "9007199254740992.01")],
        }
        largest, _, _, _ = self.run_largest(["AAA", "BBB"], 1, facts)
        self.assertEqual(largest["kept"], [measured("BBB", "9007199254740992.01")])
        self.assertEqual(largest["dropped"], [measured("AAA", "9007199254740992.00")])

    def test_failed_call_counts_every_value_missing_and_records_stop(self):
        largest, state, calls, _ = self.run_largest(["CCC", "AAA", "BBB"], 2, code="facts_error")
        self.assertEqual(largest, {
            "measure": "revenue", "of": 3,
            "missing": [{"ticker": t, "why": "tool_error"} for t in ("AAA", "BBB", "CCC")],
            "kept": [measured("AAA", None, None), measured("BBB", None, None)],
            "dropped": [measured("CCC", None, None)],
        })
        self.assertEqual(state["rounds"][0]["actions"], recorded(calls))
        self.assertEqual(state["_tool_usage"], {"calls": 3, "chars": 0})
        self.assertEqual(state["stop"], {
            "step": "candidates", "cause": "tool_error", "tool": "get_facts", "sequence": 1,
            "calls": 1, "chars": 0, "limits": {},
            "detail": "The candidate search failed: facts_error.", "answer_sent": False,
        })


    def test_completed_server_stop_records_candidate_stop_and_missing_revenues(self):
        largest, state, _, _ = self.run_largest(["CCC", "AAA", "BBB"], 2, server_stop=True)
        self.assertEqual(largest["kept"], [measured("AAA", None, None), measured("BBB", None, None)])
        self.assertEqual(largest["dropped"], [measured("CCC", None, None)])
        self.assertIsNotNone(state["stop"], "sizing did not record the completed server stop")
        self.assertEqual((state["stop"]["step"], state["stop"]["cause"]), ("candidates", "server_stop"))


class SectorScopeTests(unittest.TestCase):
    def run_scope(self, members, facts=None, *, named=(), sector=True, search_order=None, code=None,
                  bounds=None):
        question = "Compare named companies and Semiconductors" if named else (
            "Which Semiconductors are largest?" if sector else "Who discusses the theme?"
        )
        resolution = {
            "v": 1, "companies": [
                {"ticker": ticker, "name": ticker, "how": "ticker", "text": ticker}
                for ticker in named
            ],
            "sectors": [{"label": "Semiconductors", "text": "Semiconductors", "tickers": members}]
            if sector else [],
            "not_in_corpus": [], "table_sha256": "fixture",
        }
        table = SimpleNamespace(companies=[], stored=frozenset(members))
        provider = rf.WorkflowProvider(Inner(), table, object(), {
            "needs_model": "none", "judge_model": "none", "enough_model": "none",
            **({"bounds": bounds} if bounds is not None else {}),
        })
        request = {
            "input": question + "\n\nCompanies in scope:  (chosen by the workflow from the question).\n"
                             "Forms in scope: 10-K, 10-Q.",
            "tools": [{"type": "mcp"}],
        }
        calls = []
        search_order = list(reversed(members)) if search_order is None else search_order

        def run(tool, actions):
            replies = []
            for action in actions:
                calls.append(copy.deepcopy(action))
                if action["tool"] == "get_facts":
                    items = revenue_items(facts or {}, action["arguments"]["tickers"])
                else:
                    items = [{
                        "kind": "evidence", "ticker": ticker, "handle": f"S-{ticker}-{index}",
                        "text": "fixture", "form": "10-K", "filed": "2026-01-01",
                    } for index, ticker in enumerate(search_order, 1)]
                replies.append(result(action, items, code=code))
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

    def test_thirteen_member_sector_keeps_eight_largest_and_records_action(self):
        members = [f"C{i:02}" for i in range(1, 14)]
        facts = {ticker: [("2025-12-31", str(i * 100))] for i, ticker in enumerate(members, 1)}
        facts["C07"] = facts["C08"] = [("2025-12-31", "700")]
        trace, calls = self.run_scope(members, facts)
        kept = ["C13", "C12", "C11", "C10", "C09", "C07", "C08", "C06"]
        dropped = ["C05", "C04", "C03", "C02", "C01"]
        self.assertEqual(trace["scope"]["tickers"], kept)
        self.assertEqual(trace["scope"]["how"], "sector_largest")
        self.assertEqual(trace["scope"]["candidates"], [])
        self.assertEqual(trace["scope"]["largest"], {
            "measure": "revenue", "of": 13, "missing": [],
            "kept": [measured(ticker, facts[ticker][0][1]) for ticker in kept],
            "dropped": [measured(ticker, facts[ticker][0][1]) for ticker in dropped],
        })
        self.assertEqual(calls, sizing_actions(members))
        self.assertEqual(trace["rounds"][0]["actions"], recorded(calls))

    def test_sector_is_cut_to_the_configured_company_bound(self):
        """DELIBERATE PIN. The provider passes its configured company bound to the ranker."""
        members = ["AAA", "BBB", "CCC"]
        facts = {t: [("2025-12-31", str(i))] for i, t in enumerate(members, 1)}
        trace, _ = self.run_scope(members, facts, bounds={"companies": 2})
        self.assertEqual(trace["scope"]["tickers"], ["CCC", "BBB"])
        self.assertEqual(trace["scope"]["largest"]["kept"], [measured("CCC", "3"), measured("BBB", "2")])

    def test_exactly_nine_members_cuts_only_the_smallest(self):
        members = [f"C{i:02}" for i in range(1, 10)]
        facts = {ticker: [("2025-12-31", str(i * 100))] for i, ticker in enumerate(members, 1)}
        trace, calls = self.run_scope(members, facts)
        kept = [f"C{i:02}" for i in range(9, 1, -1)]
        self.assertEqual(trace["scope"]["tickers"], kept)
        self.assertEqual(trace["scope"]["how"], "sector_largest")
        self.assertEqual(trace["scope"]["largest"]["of"], 9)
        self.assertEqual(trace["scope"]["largest"]["dropped"], [measured("C01", "100")])
        self.assertEqual(len(calls), 9)

    def test_exactly_eight_members_is_unchanged(self):
        """DELIBERATE PIN: a sector at the cap makes no sizing or candidate call."""
        members = [f"C{i:02}" for i in range(1, 9)]
        trace, calls = self.run_scope(members)
        self.assertEqual(trace["scope"]["tickers"], members)
        self.assertEqual(trace["scope"]["how"], "sector")
        self.assertEqual(trace["scope"]["candidates"], [])
        self.assertNotIn("largest", trace["scope"])
        self.assertEqual(calls, [])

    def test_failed_facts_call_uses_ticker_order_and_candidate_stop(self):
        members = ["CCC", "AAA", "BBB", "DDD", "EEE", "FFF", "GGG", "HHH", "III"]
        trace, calls = self.run_scope(members, code="facts_error")
        ordered = sorted(members)
        self.assertEqual(trace["scope"]["tickers"], ordered[:8])
        self.assertEqual(trace["scope"]["how"], "sector_largest")
        self.assertEqual(trace["scope"]["largest"], {
            "measure": "revenue", "of": 9,
            "missing": [{"ticker": t, "why": "tool_error"} for t in ordered],
            "kept": [measured(ticker, None, None) for ticker in ordered[:8]],
            "dropped": [measured("III", None, None)],
        })
        self.assertEqual(len(calls), 9)
        self.assertEqual(trace["stop"], {
            "step": "candidates", "cause": "tool_error", "tool": "get_facts", "sequence": 1,
            "calls": 1, "chars": 0, "limits": {},
            "detail": "The candidate search failed: facts_error.", "answer_sent": True,
        })

    def test_named_companies_with_sector_phrase_stay_resolved(self):
        """DELIBERATE PIN: named companies take precedence and are never size-cut."""
        trace, calls = self.run_scope([f"C{i:02}" for i in range(1, 10)], named=["ZX", "YX"])
        self.assertEqual(trace["scope"]["tickers"], ["ZX", "YX"])
        self.assertEqual(trace["scope"]["how"], "resolved")
        self.assertNotIn("largest", trace["scope"])
        self.assertEqual(calls, [])

    def test_theme_without_sector_keeps_hit_ranking(self):
        """DELIBERATE PIN: a no-ticker theme still uses candidate_search."""
        trace, calls = self.run_scope([], sector=False, search_order=["CCC", "BBB", "AAA", "BBB", "BBB", "AAA"])
        self.assertEqual(trace["scope"]["tickers"], ["BBB", "AAA", "CCC"])
        self.assertEqual(trace["scope"]["how"], "candidate_search")
        self.assertEqual(trace["scope"]["candidates"], [
            {"ticker": "BBB", "hits": 3, "best_rank": 2, "pass": 1},
            {"ticker": "AAA", "hits": 2, "best_rank": 3, "pass": 1},
            {"ticker": "CCC", "hits": 1, "best_rank": 1, "pass": 1},
        ])
        self.assertNotIn("largest", trace["scope"])
        self.assertEqual([(call["tool"], call["need"]) for call in calls], [("search_text", None)])

    def test_large_sector_budget_includes_thirteen_sizing_calls(self):
        members = [f"C{i:02}" for i in range(1, 14)]
        resolution = {"companies": [], "sectors": [{"tickers": members}]}
        with patch.object(rf.companies, "resolve", return_value=resolution):
            budget = rf.workflow_budget(SimpleNamespace(), "Which Semiconductors?", [], rf.Bounds())
        # 13 sizing + 3 candidate searches + 8 companies x (3 rounds x 4 needs + 1 selection + 5 key metrics).
        bounds = rf.Bounds()
        per_company = bounds.rounds * bounds.needs_per_company + 1 + len(rf.KEY_METRICS)
        self.assertEqual(per_company, 18)
        self.assertEqual(budget, {
            "companies": 8, "candidate_searches": 3,
            "max_tool_calls": 13 + 3 + 8 * 18, "max_result_chars": (13 + 3 + 8 * 18) * 32000,
        })

    def test_pharma_example_keeps_large_companies_over_viatris_and_incyte(self):
        members = ["ABBV", "AMGN", "BIIB", "BMY", "GILD", "INCY", "JNJ", "LLY",
                   "MRK", "MRNA", "PFE", "REGN", "VTRS"]
        values = {
            "JNJ": "90000", "BMY": "80000", "ABBV": "70000", "AMGN": "60000", "GILD": "50000",
            "LLY": "45000", "MRK": "40000", "PFE": "35000", "VTRS": "30000", "INCY": "20000",
            "BIIB": "10000", "MRNA": "9000", "REGN": "8000",
        }
        facts = {ticker: [("2025-12-31", value)] for ticker, value in values.items()}
        old_hit_winners = ["VTRS", "INCY", "LLY", "MRK", "PFE", "BIIB", "MRNA", "REGN"]
        trace, _ = self.run_scope(members, facts, search_order=old_hit_winners)
        self.assertEqual(trace["scope"]["tickers"],
                         ["JNJ", "BMY", "ABBV", "AMGN", "GILD", "LLY", "MRK", "PFE"])
        self.assertEqual(trace["scope"]["how"], "sector_largest")
        dropped = [row["ticker"] for row in trace["scope"]["largest"]["dropped"]]
        self.assertEqual(dropped, ["VTRS", "INCY", "BIIB", "MRNA", "REGN"])
        for ticker in ("JNJ", "BMY", "ABBV", "AMGN", "GILD"):
            self.assertIn(ticker, trace["scope"]["tickers"])
        self.assertNotIn("VTRS", trace["scope"]["tickers"])
        self.assertNotIn("INCY", trace["scope"]["tickers"])


if __name__ == "__main__":
    unittest.main()
