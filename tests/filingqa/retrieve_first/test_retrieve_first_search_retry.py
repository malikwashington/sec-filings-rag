"""RF36: a failed multi-company search is retried once as one call per company."""
import copy
import json
import unittest
from unittest.mock import patch

from filingqa import retrieve_first as rf, standin


TICKERS = ["NVDA", "AVGO", "AMD", "QCOM", "TXN", "INTC", "MU", "ADI"]
NEED = {"id": "n1", "kind": "passage", "company": "each", "topic": "supply risk",
        "metric": None, "period": None}
SEARCH = {"need": "n1", "tool": "search_text", "arguments": {"tickers": TICKERS, "query": "supply risk"}}


def passage(ticker):
    return {"kind": "evidence", "ticker": ticker, "handle": f"H-{ticker}", "text": "fixture",
            "form": "10-K", "filed": "2026-01-01"}


def reply(action, code=None):
    if code is not None:
        return {"type": "mcp_call", "status": "failed", "name": action["tool"],
                "arguments": json.dumps(action["arguments"]), "output": None,
                "error": {"code": code, "message": code}}
    payload = {"v": 1, "call_id": "fixture", "tool": action["tool"], "left_out": None,
               "items": [passage(ticker) for ticker in action["arguments"]["tickers"]]}
    return {"type": "mcp_call", "status": "completed", "name": action["tool"],
            "arguments": json.dumps(action["arguments"]), "output": json.dumps(payload), "error": None}


class SearchRetryTests(unittest.TestCase):
    def gather(self, action=SEARCH, fail=lambda tickers: "timeout" if len(tickers) > 1 else None):
        state = rf.new_state("How do chip makers describe supply risk?", [], ["10-K", "10-Q"])
        state["needs"]["items"] = [dict(NEED)]
        state["scope"]["tickers"] = list(action["arguments"]["tickers"])
        round_state = {"n": 1, "actions": [], "judged": []}
        state["rounds"].append(round_state)
        calls = []

        def run(tool, actions):
            replies = []
            for item in actions:
                calls.append(copy.deepcopy(item))
                replies.append(reply(item, fail(item["arguments"]["tickers"])))
            return [{"type": "mcp_list_tools"}, *replies]

        with patch.object(standin, "run_calls", run):
            batches = rf._gather_batches(state, round_state, [copy.deepcopy(action)], {"type": "mcp"}, rf.Bounds())
        return state, round_state, batches, calls

    def singles(self, tickers=TICKERS):
        return [{**SEARCH, "arguments": {**SEARCH["arguments"], "tickers": [ticker]}} for ticker in tickers]

    def test_timeout_is_retried_per_company_and_serves_all_eight(self):
        for code in ("timeout", "embedding_unavailable"):
            with self.subTest(code=code):
                state, round_state, batches, calls = self.gather(
                    fail=lambda tickers, code=code: code if len(tickers) > 1 else None,
                )
                self.assertEqual(calls, [SEARCH, *self.singles()])
                self.assertEqual(round_state["actions"],
                                 [dict(action, sequence=n) for n, action in enumerate(calls, 1)])
                self.assertIsNone(state["stop"])
                self.assertEqual(batches, [(ticker, n, "supply risk", [passage(ticker)])
                                           for n, ticker in enumerate(TICKERS, 2)])

    def test_a_second_failure_stays_a_failure(self):
        state, round_state, batches, calls = self.gather(
            fail=lambda tickers: "timeout" if len(tickers) > 1 or tickers == ["AMD"] else None,
        )
        self.assertEqual(len(calls), 9)
        self.assertEqual([ticker for ticker, *_ in batches], [t for t in TICKERS if t != "AMD"])
        self.assertEqual(state["stop"]["cause"], "tool_error")
        self.assertEqual(state["stop"]["sequence"], 4)
        self.assertEqual(state["stop"]["detail"], "search_text failed: timeout.")

    def test_every_retry_failing_records_a_stop_and_no_third_attempt(self):
        state, _, batches, calls = self.gather(fail=lambda tickers: "timeout")
        self.assertEqual(calls, [SEARCH, *self.singles()])
        self.assertEqual(batches, [])
        self.assertEqual(state["stop"]["cause"], "tool_error")
        self.assertEqual(state["stop"]["sequence"], 2)

    def test_single_company_timeout_is_not_retried(self):
        action = self.singles(["NVDA"])[0]
        state, _, batches, calls = self.gather(action, fail=lambda tickers: "timeout")
        self.assertEqual(calls, [action])
        self.assertEqual(batches, [])
        self.assertEqual(state["stop"]["detail"], "search_text failed: timeout.")

    def test_other_errors_are_not_split(self):
        state, _, batches, calls = self.gather(fail=lambda tickers: "out_of_scope")
        self.assertEqual(calls, [SEARCH])
        self.assertEqual(batches, [])
        self.assertEqual(state["stop"]["detail"], "search_text failed: out_of_scope.")


if __name__ == "__main__":
    unittest.main()
