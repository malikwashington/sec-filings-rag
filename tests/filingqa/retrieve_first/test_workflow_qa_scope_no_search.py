"""RF39. Only an attempted gather search can justify sending the answer request."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from filingqa import companies, record, retrieve_first, standin
from tests.filingqa.retrieve_first import test_workflow_s8 as scripted
from tests.filingqa.retrieve_first.test_workflow_s8c import mcp_result


class NoSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = replace(companies.load(), stored=frozenset({"AAPL", "MSFT"}))

    def gather(self, needs, *, budget=None, error=None):
        self.inner = scripted.Inner()
        self.calls = []
        helpers = scripted.Helpers(needs, verdicts=[scripted.verdict("cannot_answer")])
        settings = {"needs_model": scripted.MODEL, "judge_model": "none", "enough_model": scripted.MODEL}
        if budget is not None:
            settings["budget"] = budget
        provider = retrieve_first.WorkflowProvider(self.inner, self.table, helpers, settings)

        def run_calls(tool, actions):
            action, = actions
            self.calls.append(action["tool"])
            return [{"type": "mcp_list_tools"}, mcp_result(action, code=error)]

        request = {"input": "What risks does Apple report?\n\nCompanies in scope: AAPL.\nForms in scope: 10-K, 10-Q.",
                   "tools": [{"type": "mcp"}]}
        with patch.object(standin, "run_calls", side_effect=run_calls):
            return provider.create_response(request)

    def assert_no_search(self, response, limits):
        self.assertEqual(self.calls, [])
        self.assertEqual(self.inner.requests, [])
        self.assertEqual(self.inner.calls, 0)
        state = response["workflow"]
        self.assertEqual(state["stopped"], "no_search")
        self.assertEqual(state["stop"], {
            "step": "gather", "cause": "no_search", "tool": None, "sequence": None,
            "calls": 0, "chars": 0, "limits": limits,
            "detail": "No search was run, so no answer was asked for.", "answer_sent": False,
        })
        self.assertIs(state["stop"]["answer_sent"], False)
        self.assertEqual(record.extract_reply(response), {"not_found": [], "sections": []})
        self.assertIn("usage", response)
        self.assertIsNone(response["usage"])

    def test_all_needs_dropped_without_budget(self):
        # The model's need names MSFT, who is out of scope, so it is dropped. The key figures
        # that every in-scope company gets (standard needs) remain, so fact lookups for AAPL
        # run and no search_text does.
        response = self.gather([scripted.need(company="MSFT")])
        items = response["workflow"]["needs"]["items"]
        self.assertTrue(response["workflow"]["needs"]["dropped"])
        self.assertEqual([need["metric"] for need in items], list(retrieve_first.KEY_METRICS))
        self.assertTrue(all(need["standard"] is True and need["company"] == "each" for need in items))
        self.assertEqual(self.calls, ["get_facts"] * len(retrieve_first.KEY_METRICS))
        self.assertEqual(response["workflow"]["rounds"][0]["enough"]["verdict"], "cannot_answer")
        self.assertNotEqual(response["workflow"]["stopped"], "no_search")

    def test_empty_gather_reports_only_the_two_budget_limits(self):
        # With no model need, the key-figure lookups are still planned; this budget cannot
        # admit even one, so nothing is dispatched.
        limits = {"max_tool_calls": 1, "max_result_chars": 505123}
        response = self.gather([], budget={**limits, "per_call": 31415})
        self.assert_no_search(response, limits)

    def test_planned_but_never_dispatched_search(self):
        limits = {"max_tool_calls": 1, "max_result_chars": 64000}
        response = self.gather([scripted.need(company="AAPL")], budget=limits)
        self.assertTrue(response["workflow"]["needs"]["items"])
        self.assert_no_search(response, limits)

    def test_empty_results_from_either_search_still_allow_the_answer(self):
        """DELIBERATE PIN. A completed passage or fact lookup can return zero items."""
        for need, tool in [(scripted.need(), "search_text"),
                           (scripted.need(kind="fact", topic=None, metric="revenue"), "get_facts")]:
            with self.subTest(tool=tool):
                response = self.gather([need])
                self.assertIn(tool, self.calls)
                self.assertEqual(self.inner.calls, 1)
                self.assertNotEqual(response["workflow"]["stopped"], "no_search")
                self.assertEqual(response["usage"], scripted.USAGE)

    def test_failed_search_from_either_tool_keeps_tool_error(self):
        """DELIBERATE PIN. An all-error gather attempted a search and keeps its original stop."""
        for need, tool in [(scripted.need(), "search_text"),
                           (scripted.need(kind="fact", topic=None, metric="revenue"), "get_facts")]:
            with self.subTest(tool=tool):
                response = self.gather([need], error="search_error")
                self.assertIn(tool, self.calls)
                stop = response["workflow"]["stop"]
                self.assertEqual((stop["cause"], stop["tool"]), ("tool_error", tool))
                self.assertIs(stop["answer_sent"], True)
                self.assertEqual(self.inner.calls, 1)
