"""RF27: partly and weakly met needs drive the bounded second workflow round."""
import unittest

from tests.filingqa.retrieve_first import test_workflow_s8 as s8
from tests.filingqa.retrieve_first import test_workflow_s8c as s8c


def two_passages(_prompt):
    return {"items": [{"n": 1, "grade": "answers"}, {"n": 2, "grade": "part"}], "none_answer": False}


class ModelRetryTests(s8c.WorkflowCase):
    def model_facts(self):
        """The get_facts calls for the needs the test supplied, not the key-figure lookups
        (needs k1...) that the workflow adds for every in-scope company."""
        standard = {action["sequence"] for round_state in self.trace["rounds"]
                    for action in round_state["actions"] if action["need"].startswith("k")}
        return [entry for entry in self.calls("get_facts") if entry["sequence"] not in standard]

    def test_run_five_partly_row_and_model_search_now_run_round_two(self):
        model_search = "Data Center demand outlook"
        replies = [
            s8.verdict("enough", s8.row(1, "partly", "search", model_search)),
            s8.verdict("enough", s8.row(1)),
        ]
        helpers = s8.Helpers([s8.need(1, "ZX")], replies)
        # Two rounds: with the default three, round two still has a round left and a thin
        # passage set keeps asking for more.
        self.workflow("How has Zinnia's revenue and growth outlook changed?", ["ZX"], helpers,
                      bounds={"rounds": 2})
        self.assertEqual(len(self.trace["rounds"]), 2)
        first, second = self.trace["rounds"]
        self.assertEqual(len(first["judged"][0]["forward"]), 1)
        self.assertEqual([entry["arguments"]["query"] for entry in self.calls("search_text")],
                         [s8.TOPIC, model_search])
        self.assertEqual(first["enough"]["needs"], [s8.row(1, "not_met", "search", model_search)])
        self.assertEqual((first["enough"]["verdict"], first["enough"]["model_verdict"],
                          first["enough"]["overridden"]), ("gather_more", "enough", True))
        self.assertEqual((second["enough"]["verdict"], second["enough"]["model_verdict"],
                          second["enough"]["overridden"]), ("enough", "enough", False))
        self.assertEqual(self.trace["stopped"], "enough")
        self.assertEqual(self.trace["settings"]["budget"]["derived"], {
            "companies": 1, "candidate_searches": 0, "max_tool_calls": 14, "max_result_chars": 448000,
        })
        self.assertLessEqual(len(self.entries), 14)

    def test_partly_rows_never_stop_enough_and_the_round_limit_still_bounds(self):
        replies = [
            s8.verdict("enough", s8.row(1, "partly", "search", s8.RETRY)),
            s8.verdict("enough", s8.row(1, "partly", "search", "one more search")),
            s8.verdict("enough", s8.row(1)),
        ]
        helpers = s8.Helpers([s8.need(1, "ZX")], replies)
        self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 2})
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual(len(self.helpers.calls["enough"]), 2)
        self.assertEqual(self.trace["stopped"], "bounds")
        self.assertEqual([entry["arguments"]["query"] for entry in self.calls("search_text")],
                         [s8.TOPIC, s8.RETRY])
        last = self.trace["rounds"][1]["enough"]
        self.assertEqual(last["needs"][0]["state"], "partly")
        self.assertEqual((last["verdict"], last["model_verdict"], last["overridden"]),
                         ("gather_more", "enough", True))
        self.assertEqual(self.trace["settings"]["bounds"]["rounds"], 2)
        self.assertEqual(self.trace["settings"]["budget"]["derived"], {
            "companies": 1, "candidate_searches": 0, "max_tool_calls": 14, "max_result_chars": 448000,
        })
        self.assertLessEqual(len(self.entries), 14)

    def test_no_different_query_stops_nothing_new_not_enough(self):
        helpers = s8.Helpers([s8.need(1, "ZX")], [s8.verdict("enough", s8.row(1, "partly"))])
        self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        only_round, = self.trace["rounds"]
        self.assertEqual(only_round["enough"]["needs"], [s8.row(1, "not_met")])
        self.assertEqual((only_round["enough"]["verdict"], only_round["enough"]["model_verdict"],
                          only_round["enough"]["overridden"]), ("gather_more", "enough", True))
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(len(self.calls("search_text")), 1)

    def test_one_forwarded_passage_retries_even_when_model_rated_need_met(self):
        replies = [s8.verdict("enough", s8.row(1)), s8.verdict("enough", s8.row(1))]
        helpers = s8.Helpers(
            [s8.need(1, "ZX", s8c.REFETCH_TOPIC)], replies,
            rank=lambda _: {"items": [{"n": 1, "grade": "part"}], "none_answer": False},
        )
        with self.force_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual(len(self.trace["rounds"][0]["judged"][0]["forward"]), 1)
        first = self.trace["rounds"][0]["enough"]
        self.assertEqual(first["needs"], [s8.row(1, "not_met", "search", s8c.REFETCH_QUERY)])
        self.assertEqual((first["verdict"], first["model_verdict"], first["overridden"]),
                         ("gather_more", "enough", True))
        self.assertEqual([entry["arguments"]["query"] for entry in self.calls("search_text")],
                         [s8c.REFETCH_TOPIC, s8c.REFETCH_QUERY])

    def test_all_judged_passages_rejected_retries_a_model_met_need(self):
        # The fact adds a relevant handle, so W8's nothing_new stop does not apply.
        met = s8.verdict("enough", s8.row(1), s8.row(2))
        helpers = s8.Helpers(
            [s8.need(1, "ZX", s8c.REFETCH_TOPIC), s8.need(2, "ZX", None, "fact", "revenue")],
            [met, met],
            rank=lambda _: {"items": [], "none_answer": True},
        )
        with self.force_search():
            self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        first = self.trace["rounds"][0]
        batch, = first["judged"]
        self.assertEqual({g["grade"] for g in batch["grades"]}, {"not relevant"})
        self.assertEqual(batch["forward"], [])
        fact, = self.model_facts()
        self.assertTrue(fact["handles"])
        row = next(row for row in first["enough"]["needs"] if row["id"] == "n1")
        self.assertEqual(row["state"], "not_met")
        self.assertEqual(row["next"], {"action": "search", "value": s8c.REFETCH_QUERY})
        self.assertEqual((first["enough"]["verdict"], first["enough"]["model_verdict"],
                          first["enough"]["overridden"]), ("gather_more", "enough", True))
        self.assertEqual([e["arguments"]["query"] for e in self.calls("search_text")],
                         [s8c.REFETCH_TOPIC, s8c.REFETCH_QUERY])

    def test_partly_fact_need_retries_its_valid_other_period_action(self):
        needs = [
            s8.need(1, "ZX"),
            s8.need(2, "ZX", None, "fact", "revenue", "2024-01-25"),
        ]
        replies = [
            s8.verdict("gather_more", s8.row(1), s8.row(2, "partly", "other_period", "2026-01-25")),
            s8.verdict("enough", s8.row(1), s8.row(2)),
        ]
        helpers = s8.Helpers(
            needs, replies,
            rank=two_passages,
        )
        self.workflow("Compare Zinnia filing periods.", ["ZX"], helpers)
        self.assertEqual(len(self.trace["rounds"]), 2)
        first, second = self.model_facts()
        self.assertEqual(first["arguments"]["period_end"], "2024-01-25")
        self.assertEqual(second["arguments"]["period_end"], "2026-01-25")
        self.assertEqual(self.trace["rounds"][1]["actions"][0]["need"], "n2")
        self.assertEqual(self.trace["stopped"], "enough")

    def test_partly_search_retries_after_two_strong_passages(self):
        replies = [s8.verdict("gather_more", s8.row(1, "partly", "search", s8.RETRY)),
                   s8.verdict("enough", s8.row(1))]
        helpers = s8.Helpers([s8.need(1, "ZX")], replies, rank=two_passages)
        self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        first = self.trace["rounds"][0]
        self.assertEqual(len(first["judged"][0]["forward"]), 2)
        self.assertEqual(first["enough"]["needs"], [s8.row(1, "partly", "search", s8.RETRY)])
        self.assertEqual([e["arguments"]["query"] for e in self.calls("search_text")], [s8.TOPIC, s8.RETRY])
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual(self.trace["stopped"], "enough")

    def test_partly_other_form_runs_a_second_gather_for_the_same_need(self):
        """DELIBERATE PIN. The ledger records a new search targeting the requested form."""
        retry = s8.row(1, "partly", "other_form", "10-Q")
        helpers = s8.Helpers([s8.need(1, "ZX")], [
            s8.verdict("gather_more", retry), s8.verdict("enough", s8.row(1)),
        ], rank=two_passages)
        self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        self.assertEqual(self.trace["rounds"][0]["enough"]["needs"], [retry])
        self.assertEqual(len(self.trace["rounds"]), 2)
        action, = self.trace["rounds"][1]["actions"]
        self.assertEqual(action["need"], "n1")
        self.assert_logged_actions()
        first, retry_search = self.calls("search_text")
        self.assertEqual(retry_search["arguments"]["tickers"], ["ZX"])
        query = retry_search["arguments"]["query"]
        self.assertNotEqual(query, first["arguments"]["query"])
        self.assertRegex(query.lower(), r"\b(?:10-q|quarterly)\b")

    def test_give_up_never_retries_even_with_a_fresh_refetch_query(self):
        """DELIBERATE PIN. give_up remains a valid terminal action for this need."""
        for state in ("partly", "not_met"):
            with self.subTest(state=state):
                row = s8.row(1, state, "give_up")
                helpers = s8.Helpers([s8.need(1, "ZX", s8c.REFETCH_TOPIC)],
                                     [s8.verdict("gather_more", row)], rank=two_passages)
                with self.force_search():
                    self.workflow("Zinnia office exposure.", ["ZX"], helpers)
                only_round, = self.trace["rounds"]
                self.assertEqual(only_round["enough"]["needs"], [row])
                self.assertEqual(len(self.calls("search_text")), 1)
                self.assertEqual(self.trace["stopped"], "nothing_new")

    def test_one_configured_round_stops_at_bounds_with_a_valid_retry(self):
        for state in ("partly", "not_met"):
            with self.subTest(state=state):
                row = s8.row(1, state, "search", s8.RETRY)
                helpers = s8.Helpers([s8.need(1, "ZX")], [s8.verdict("enough", row)], rank=two_passages)
                self.workflow("Zinnia office exposure.", ["ZX"], helpers, bounds={"rounds": 1})
                only_round, = self.trace["rounds"]
                # Stopped for want of a round, the row says which search it would have run.
                self.assertEqual(only_round["enough"]["needs"], [{**row, "would_search": {
                    "action": "search", "query": s8.RETRY, "source": "model",
                    "tickers": ["ZX"], "value": s8.RETRY}}])
                self.assertEqual(self.trace["stopped"], "bounds")
                self.assertEqual(len(self.calls("search_text")), 1)

    def test_model_retry_respects_the_reserved_selection_slot(self):
        row = s8.row(1, "partly", "search", s8.RETRY)
        helpers = s8.Helpers([s8.need(1, "ZX")], [s8.verdict("gather_more", row)], rank=two_passages)
        self.workflow("Zinnia office exposure.", ["ZX"], helpers, budget={"max_tool_calls": 7})
        # One search, the five key-figure lookups and the reserved selection fill the budget,
        # so the model's retry search has no slot.
        self.assertEqual(self.trace["stopped"], "bounds")
        self.assertEqual(self.trace["stop"]["cause"], "max_tool_calls")
        self.assertEqual([e["tool"] for e in self.entries],
                         ["search_text", *["get_facts"] * 5, "select_evidence"])
        self.assertEqual(len(helpers.calls["enough"]), 1)

    def test_two_forwarded_passages_and_all_met_stop_after_round_one(self):
        """DELIBERATE PIN. Two strong passages meet the need without a retry."""
        helpers = s8.Helpers(
            [s8.need(1, "ZX")], [s8.verdict("enough", s8.row(1))],
            rank=two_passages,
        )
        self.workflow("Zinnia office exposure.", ["ZX"], helpers)
        only_round, = self.trace["rounds"]
        self.assertEqual(len(only_round["judged"][0]["forward"]), 2)
        self.assertEqual(only_round["enough"]["needs"], [s8.row(1)])
        self.assertEqual(len(self.calls("search_text")), 1)
        self.assertEqual(self.trace["stopped"], "enough")
        self.assertEqual(self.trace["settings"]["budget"]["derived"], {
            "companies": 1, "candidate_searches": 0, "max_tool_calls": 18, "max_result_chars": 576000,
        })
        self.assertLessEqual(len(self.entries), 18)


if __name__ == "__main__":
    unittest.main()
