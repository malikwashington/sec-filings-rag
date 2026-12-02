"""RD18. Account for the answer and the helper calls recorded in the workflow."""
import unittest
from copy import deepcopy
from datetime import UTC, datetime

from filingqa.record import build_record
from filingqa.tools import Scope


ANSWER = "gpt-6.2-sol"
HELPER = "claude-opus-5-5"
NO_EMBEDDINGS = {"provider": "voyage", "model": "voyage-4-large", "calls": 0, "tokens": 0, "cost_usd": "0"}
NO_HELPERS = {
    "provider": "anthropic", "models": [], "calls": 0, "cost_usd": "0", "by_step": {},
}


def build(response, *, model=ANSWER, failure=None, **request_fields):
    return build_record(
        "What did the companies report?", "q-cost", Scope(("AAPL", "TSLA", "JPM"), ("10-K",)),
        {"model": model, **request_fields}, response, "failed" if failure else "ok", failure,
        [], {}, None, None, datetime(2026, 12, 2, tzinfo=UTC),
    )


def step(cost):
    return {"usage": {"input_tokens": 12, "output_tokens": 3}, "cost_usd": cost, "status": "scored"}


def saved_response():
    # Cost-bearing fields of recQ3/q-fcc9ec7185fd, with shortened usage dictionaries.
    rounds = []
    for n, batches, enough_cost in (
        (1, [("AAPL", 1, "0.0295"), ("TSLA", 2, "0.0268"), ("JPM", 3, "0.0317")], "0.0226"),
        (2, [("TSLA", 4, "0.0307")], "0.0311"),
    ):
        judged = [
            {**step(cost), "ticker": ticker, "sequence": seq, "batch": 1, "model": HELPER}
            for ticker, seq, cost in batches
        ]
        rounds.append({"n": n, "actions": [], "judged": judged, "enough": step(enough_cost)})
    return {
        "usage": {"input_tokens": 6822, "output_tokens": 1611, "cost_usd": "0.029754"},
        "workflow": {
            "settings": {"needs_model": HELPER, "judge_model": HELPER, "enough_model": HELPER},
            "needs": step("0.0150"), "rounds": rounds, "cost_usd": "0.1874",
        },
    }


class RecordCostTests(unittest.TestCase):
    def test_saved_two_round_cost_block(self):
        cost = build(saved_response())["cost"]
        self.assertEqual(cost, {
            "answer": {"provider": "openai", "model": ANSWER, "calls": 1, "cost_usd": "0.029754"},
            "helpers": {
                "provider": "anthropic", "models": [HELPER], "calls": 7, "cost_usd": "0.1874",
                "by_step": {
                    "needs": {"calls": 1, "cost_usd": "0.0150"},
                    "judge": {"calls": 4, "cost_usd": "0.1187"},
                    "enough": {"calls": 2, "cost_usd": "0.0537"},
                },
            },
            "embeddings": NO_EMBEDDINGS, "total_usd": "0.217154", "total_excludes": [], "mismatch": None,
        })
        for row in (cost["answer"], cost["helpers"], *cost["helpers"]["by_step"].values()):
            self.assertIs(type(row["calls"]), int)

    def test_no_workflow(self):
        response = {"usage": {"cost_usd": "0.001200"}}
        self.assertEqual(build(response, model="another-answer-model")["cost"], {
            "answer": {"provider": "openai", "model": "another-answer-model",
                       "calls": 1, "cost_usd": "0.001200"},
            "helpers": NO_HELPERS, "embeddings": NO_EMBEDDINGS, "total_usd": "0.001200",
            "total_excludes": [], "mismatch": None,
        })

    def test_workflow_with_only_placeholders(self):
        response = saved_response()
        trace = response["workflow"]
        trace["needs"] = {"status": "code", "usage": None}
        trace["rounds"] = [{
            "n": 1, "actions": [],
            "judged": [{"model": HELPER, "status": "unscored", "usage": None, "cost_usd": None}],
            "enough": {"status": "code", "usage": None},
        }]
        trace["cost_usd"] = "0"
        cost = build(response)["cost"]
        self.assertEqual(cost["helpers"], NO_HELPERS)
        self.assertEqual(cost["total_usd"], "0.029754")
        self.assertIsNone(cost["mismatch"])

    def test_unknown_step_cost(self):
        for name in ("needs", "judge", "enough"):
            with self.subTest(name=name):
                response = saved_response()
                trace = response["workflow"]
                first = trace["rounds"][0]
                row = {"needs": trace["needs"], "judge": first["judged"][1], "enough": first["enough"]}[name]
                row.update(status="unscored", usage={}, cost_usd=None)
                cost = build(response)["cost"]
                expected = {"needs": {"calls": 1, "cost_usd": "0.0150"},
                            "judge": {"calls": 4, "cost_usd": "0.1187"},
                            "enough": {"calls": 2, "cost_usd": "0.0537"}}
                expected[name]["cost_usd"] = None
                self.assertEqual(cost["helpers"], {"provider": "anthropic", "models": [HELPER],
                                                  "calls": 7, "cost_usd": None, "by_step": expected})
                self.assertEqual(cost["answer"]["cost_usd"], "0.029754")
                self.assertIsNone(cost["total_usd"])
                self.assertIsNone(cost["mismatch"])

    def test_unknown_answer_cost(self):
        for usage in (None, {"input_tokens": 6822}, {"cost_usd": None}):
            with self.subTest(usage=usage):
                response = saved_response()
                response["usage"] = usage
                cost = build(response)["cost"]
                self.assertEqual(cost["answer"], {"provider": "openai", "model": ANSWER,
                                                  "calls": 1, "cost_usd": None})
                self.assertEqual(cost["helpers"]["cost_usd"], "0.1874")
                self.assertIsNone(cost["total_usd"])

    def test_failed_record_without_response(self):
        self.assertEqual(build(None, failure="store_unavailable", provider_calls=0)["cost"], {
            "answer": {"provider": "openai", "model": ANSWER, "calls": 1, "cost_usd": None},
            "helpers": NO_HELPERS, "embeddings": NO_EMBEDDINGS, "total_usd": None,
            "total_excludes": [], "mismatch": None,
        })

    def test_failed_record_with_costs_already_incurred(self):
        cost = build(saved_response(), failure="schema_mismatch")["cost"]
        self.assertEqual(cost["answer"]["cost_usd"], "0.029754")
        self.assertEqual(cost["helpers"]["calls"], 7)
        self.assertEqual(cost["total_usd"], "0.217154")

    def test_workflow_mismatch_uses_step_sum_for_total(self):
        response = saved_response()
        response["workflow"]["cost_usd"] = "0.2000"
        cost = build(response)["cost"]
        self.assertEqual(cost["mismatch"], {"workflow_cost_usd": "0.2000", "steps_sum_usd": "0.1874"})
        self.assertEqual(cost["helpers"]["cost_usd"], "0.1874")
        self.assertEqual(cost["total_usd"], "0.217154")

    def test_equal_amounts_with_different_scale(self):
        response = saved_response()
        response["workflow"]["cost_usd"] = "0.18740"
        self.assertIsNone(build(response)["cost"]["mismatch"])

    def test_step_sum_without_reported_workflow_cost(self):
        response = saved_response()
        del response["workflow"]["cost_usd"]
        cost = build(response)["cost"]
        self.assertEqual(cost["helpers"]["cost_usd"], "0.1874")
        self.assertEqual(cost["total_usd"], "0.217154")
        # Nothing was reported to compare the step sum with, so there is no mismatch.
        self.assertIsNone(cost["mismatch"])

    def test_null_workflow_cost_is_not_a_mismatch(self):
        response = saved_response()
        response["workflow"]["cost_usd"] = None
        cost = build(response)["cost"]
        self.assertIsNone(cost["mismatch"])
        self.assertEqual(cost["helpers"]["cost_usd"], "0.1874")

    def test_answer_model_chosen_only_in_the_provider_adapter(self):
        """The request never names a model, so the record cannot either; the cost is still counted."""
        built = build_record(
            "What did the companies report?", "q-cost", Scope(("AAPL",), ("10-K",)),
            {}, saved_response(), "ok", None, [], {}, None, None, datetime(2026, 12, 2, tzinfo=UTC),
        )
        self.assertIsNone(built["model"])
        self.assertEqual(built["cost"]["answer"],
                         {"provider": "openai", "model": None, "calls": 1, "cost_usd": "0.029754"})
        self.assertEqual(built["cost"]["total_usd"], "0.217154")

    def test_models_follow_calls_across_rounds(self):
        response = saved_response()
        trace = response["workflow"]
        trace["settings"].update(needs_model="none", enough_model="second-helper")
        trace["needs"] = {"usage": None, "status": "code"}
        trace["rounds"][0]["judged"] = []
        # Enough runs before the first counted judge, then runs again after it.
        self.assertEqual(build(response)["cost"]["helpers"]["models"], ["second-helper", HELPER])

    def test_zero_cost_unscored_call_and_skipped_enough(self):
        response = saved_response()
        trace = response["workflow"]
        trace["settings"].update(needs_model="needs-helper", enough_model="unused-helper")
        trace["rounds"] = [{
            "n": 1, "actions": [],
            "judged": [{"model": HELPER, "status": "unscored", "usage": {"input_tokens": 0, "output_tokens": 0},
                        "cost_usd": "0.0000"}],
            "enough": {"status": "unscored", "reason": "bounds", "usage": None, "cost_usd": None},
        }]
        trace["cost_usd"] = "0.0150"
        self.assertEqual(build(response)["cost"]["helpers"], {
            "provider": "anthropic", "models": ["needs-helper", HELPER], "calls": 2, "cost_usd": "0.0150",
            "by_step": {"needs": {"calls": 1, "cost_usd": "0.0150"}, "judge": {"calls": 1, "cost_usd": "0.0000"}},
        })

    def test_decimal_addition(self):
        response = saved_response()
        trace = response["workflow"]
        first = trace["rounds"][0]
        trace["needs"] = {"usage": None}
        trace["rounds"] = [first]
        first["judged"] = [{**step("0.1"), "model": HELPER}, {**step("0.2"), "model": HELPER}]
        first["enough"] = {"usage": None, "status": "code"}
        trace["cost_usd"] = "0.3"
        response["usage"]["cost_usd"] = "0.6"
        cost = build(response)["cost"]
        self.assertEqual(cost["helpers"]["by_step"], {"judge": {"calls": 2, "cost_usd": "0.3"}})
        self.assertEqual(cost["helpers"]["cost_usd"], "0.3")
        self.assertEqual(cost["total_usd"], "0.9")
        self.assertIsNone(cost["mismatch"])

    def test_reported_amounts_are_preserved(self):
        """DELIBERATE PIN. The original usage and workflow remain available for reconciliation."""
        response = saved_response()
        response["workflow"]["cost_usd"] = "0.2000"
        original = deepcopy(response)
        built = build(response)
        self.assertEqual(built["tokens"], original["usage"])
        self.assertEqual(built["workflow"], original["workflow"])
