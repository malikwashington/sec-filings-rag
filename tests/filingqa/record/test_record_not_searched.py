"""RD20. The record names the companies in scope that no search reached, without touching the outcome.

The first RD20 build put these companies into not_found. build_record turns an
"answered" outcome into "partial" whenever not_found is non-empty, so every
answered workflow record with a company left unsearched flipped to partial.
The list now lives in its own root key, not_searched, and not_found and the
outcome are computed exactly as before.
"""
import unittest

from filingqa import search
from tests.filingqa.record import test_record_s4 as s4
from tests.filingqa.record import test_record_s8 as s8


def search_call(sequence, tickers, items=()):
    arguments = {"query": "exhibit"}
    if tickers is not None:
        arguments["tickers"] = list(tickers)
    return s4.ledger_entry(list(items), sequence=sequence, tool="search_text", arguments=arguments)


def unsearched(ticker, why, needs=()):
    return {"subject": ticker, "why": why, "wording": f"Not searched: {why}.", "needs": list(needs)}


class AnsweredStaysAnsweredTests(s4.ComputedCase):
    def answered(self, extra_items=()):
        db = self.load(passages=True)
        passage, = search.search_text(db, "exhibit", ["NVDA"], ["10-K"], k=1)
        searched = search_call(1, ["NVDA"], [passage])
        selected = s4.ledger_entry([passage], sequence=2, tool="select_evidence",
                                   arguments={"handles": [passage["handle"]]})
        trace = s8.workflow(items=[s8.passage_need("n1", "NVDA", "exhibit"), *extra_items])
        trace["stopped"] = None
        trace["selected"] = [{"ticker": "NVDA", "sequence": 2, "handles": selected["handles"]}]
        reply = s4.reply_of(s4.claim({"ref": passage["handle"]}))
        return s8.with_trace(trace, [searched, selected], returned=[searched, selected], reply=reply, db=db)

    def test_unsearched_optional_need_keeps_the_answer_answered(self):
        # AMD has a need the workflow never searched and never marked unmet.
        built = self.answered([s8.passage_need("n2", "AMD", "export licenses")])
        self.assertEqual(built["outcome"], "answered")
        self.assertEqual(built["not_found"], [])
        self.assertEqual(built["not_searched"], [
            unsearched("AMD", "no search was planned for it", ["export licenses"])])

    def test_outcome_matches_a_record_where_every_company_was_searched(self):
        with_gap = self.answered([s8.passage_need("n2", "AMD", "export licenses")])
        without = self.answered()
        self.assertEqual(with_gap["outcome"], without["outcome"])
        self.assertEqual(with_gap["not_found"], without["not_found"])


class UnmetGapTests(unittest.TestCase):
    def test_not_found_and_outcome_are_unchanged_for_an_unsearched_unmet_need(self):
        need = s8.passage_need("n1", "AMD", "export licenses")
        built = s8.with_trace(s8.workflow(items=[need], unmet=[s8.gap(need)]))
        self.assertEqual(built["not_found"], [{"reason": "no evidence served", "subject": "AMD",
                                               "wording": s8.NO_EVIDENCE, "need": "export licenses"}])
        self.assertEqual(built["not_searched"], [
            unsearched("NVDA", "the workflow stopped before searching (cannot_answer)"),
            unsearched("AMD", "the workflow stopped before searching (cannot_answer)", ["export licenses"]),
        ])


class WhyTests(unittest.TestCase):
    def test_reasons_in_order_set_aside_dropped_stopped_planned(self):
        trace = s8.workflow()
        trace["scope"].update(tickers=["AAPL", "TSLA"], set_aside=["MSFT"])
        trace["needs"]["dropped"] = [{"field": "needs", "value": dict(
            s8.passage_need("n1", "TSLA", "risk factors"))}]
        resolution = {"companies": [{"ticker": "JPM"}]}
        stopped = s8.with_trace(trace, resolution=resolution)
        self.assertEqual(stopped["not_searched"], [
            unsearched("AAPL", "the workflow stopped before searching (cannot_answer)"),
            unsearched("TSLA", "its evidence needs were dropped (outside the companies chosen)", ["risk factors"]),
            unsearched("JPM", "the workflow stopped before searching (cannot_answer)"),
            unsearched("MSFT", "set aside: the question names other companies"),
        ])
        trace["stopped"] = None
        planned = s8.with_trace(trace, resolution=resolution)
        self.assertEqual(planned["not_searched"][0], unsearched("AAPL", "no search was planned for it"))

    def test_any_disposition_of_either_search_tool_counts_as_reached(self):
        facts = s4.ledger_entry([], sequence=1, arguments={"tickers": ["NVDA"], "metric": "cash", "span": "year"},
                                disposition="error")
        text = search_call(2, ["AMD"])
        built = s8.with_trace(s8.workflow(), [facts, text])
        self.assertEqual(built["not_searched"], [])

    def test_a_search_without_tickers_reaches_every_company(self):
        built = s8.with_trace(s8.workflow(), [search_call(1, None)])
        self.assertEqual(built["not_searched"], [])

    def test_other_tools_do_not_count(self):
        entry = s4.ledger_entry([], sequence=1, tool="select_evidence", arguments={"handles": []})
        built = s8.with_trace(s8.workflow(), [entry])
        self.assertEqual([row["subject"] for row in built["not_searched"]], ["NVDA", "AMD"])


class OutsideAWorkflowTests(unittest.TestCase):
    def test_no_workflow_gives_an_empty_list(self):
        built = s8.build(s4.provider_response(s8.EMPTY_REPLY, []))
        self.assertEqual(built["not_searched"], [])

    def test_empty_workflow_scope_gives_an_empty_list(self):
        trace = s8.workflow()
        trace["scope"]["tickers"] = []
        self.assertEqual(s8.with_trace(trace)["not_searched"], [])

    def test_failed_record_gives_an_empty_list(self):
        response = s4.provider_response(s8.EMPTY_REPLY, [])
        response["workflow"] = s8.workflow()
        self.assertEqual(s8.build(response, failed=True)["not_searched"], [])


if __name__ == "__main__":
    unittest.main()
