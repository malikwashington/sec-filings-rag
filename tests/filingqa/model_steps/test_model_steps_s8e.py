"""MS8: the question's period controls scored needs and their drop trace."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from filingqa.search import read_period
from tests.filingqa.model_steps import test_model_steps_s8 as s8


YEAR_QUESTION = "What does Google say about antitrust risk in its 2023 annual report?"
FISCAL_QUESTION = "How did Apple's revenue grow in fiscal 2024?"


def result_item(id, kind="passage", topic="reserve changes", metric=None, period=None):
    return s8.need(id, kind, "KEY", topic, metric, period)


class NeedsPeriodTests(s8.StepCase):
    def setUp(self):
        self.api = s8.steps()
        self.table = s8.company_table(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.resolution = {**s8.RESOLUTION, "table_sha256": self.table.sha256}

    def run_needs(self, value, question):
        client = s8.Client(value)
        result = self.api.needs(client, s8.MODEL, question, self.resolution, s8.METRICS,
                                [s8.LABEL], s8.FORMS, s8.rubric("needs"), self.table)
        self.check_call(client, "needs")
        self.check_result(result, "items dropped proposed unknown_metrics scope_hint", "scored")
        return result

    def test_missing_period_is_filled_for_every_need_kind_without_a_trace(self):
        value = s8.proposal(needs=[
            s8.need("model-p", "passage", "KeyCorp", "antitrust risk", None, None),
            s8.need("model-f", "fact", "KeyCorp", None, "revenue", None),
            s8.need("model-c", "calculated", "KeyCorp", None, "revenue_growth", None),
        ])
        result = self.run_needs(value, YEAR_QUESTION)
        self.assertEqual(read_period(YEAR_QUESTION), "2023")
        self.assertEqual(result["items"], [
            result_item("n1", topic="antitrust risk", period="2023"),
            result_item("n2", "fact", None, "revenue", "2023"),
            result_item("n3", "calculated", None, "revenue_growth", "2023"),
        ])
        self.assertEqual(result["dropped"], [])
        self.assertEqual([item["id"] for item in result["items"]], ["n1", "n2", "n3"])
        for item in result["items"]:
            self.assertEqual(set(item), {"id", "kind", "company", "topic", "metric", "period"})

    def test_unreadable_model_period_is_filled_without_an_override_trace(self):
        value = s8.proposal(needs=[s8.need(company="KeyCorp", period="latest annual report")])
        result = self.run_needs(value, YEAR_QUESTION)
        self.assertEqual(result["items"], [result_item("n1", period="2023")])
        self.assertEqual(result["dropped"], [
            {"field": "needs.period", "value": "latest annual report"},
        ])

    def test_different_periods_keep_question_and_append_parsed_overrides_in_need_order(self):
        value = s8.proposal(period="latest annual report", needs=[
            s8.need("model-p", "passage", "KeyCorp", "first topic", None, "fiscal 2022"),
            s8.need("model-f", "fact", "KeyCorp", None, "revenue", None),
            s8.need("model-c", "calculated", "KeyCorp", None, "revenue_growth", "2023"),
            s8.need("model-equal", "passage", "KeyCorp", "equal topic", None, "fiscal 2024"),
            s8.need("model-bad", "fact", "KeyCorp", None, "capex", "not a period"),
        ])
        original = copy.deepcopy(value)
        result = self.run_needs(value, FISCAL_QUESTION)
        self.assertEqual(read_period(FISCAL_QUESTION), "FY2024")
        self.assertEqual(result["items"], [
            result_item("n1", topic="first topic", period="FY2024"),
            result_item("n2", "fact", None, "revenue", "FY2024"),
            result_item("n3", "calculated", None, "revenue_growth", "FY2024"),
            result_item("n4", topic="equal topic", period="FY2024"),
            result_item("n5", "fact", None, "capex", "FY2024"),
        ])
        self.assertEqual(result["dropped"], [
            {"field": "period", "value": "latest annual report"},
            {"field": "needs.period", "value": "not a period"},
            {"field": "needs.period", "value": "FY2022", "kept": "FY2024"},
            {"field": "needs.period", "value": "2023", "kept": "FY2024"},
        ])
        self.assertEqual(value, original)

    def test_equal_parsed_periods_are_unchanged_and_record_nothing(self):
        """DELIBERATE PIN: equal parsed model periods already need no repair or trace."""
        value = s8.proposal(needs=[
            s8.need("n1", company="KeyCorp", period="FY2024"),
            s8.need("n2", company="KeyCorp", period="fiscal 2024"),
        ])
        result = self.run_needs(value, FISCAL_QUESTION)
        self.assertEqual(result["items"], [
            result_item("n1", period="FY2024"),
            result_item("n2", period="FY2024"),
        ])
        self.assertEqual(result["dropped"], [])

    def test_period_less_question_leaves_the_entire_scored_result_unchanged(self):
        """DELIBERATE PIN: MS8 changes nothing when read_period(question) is None."""
        value = s8.proposal(period="fiscal 2023", needs=[
            s8.need("model-none", company="KeyCorp", period=None),
            s8.need("model-stated", company="KeyCorp", period="fiscal 2022"),
            s8.need("model-bad", company="KeyCorp", period="latest annual report"),
        ])
        result = self.run_needs(value, s8.QUESTION)
        self.assertIsNone(read_period(s8.QUESTION))
        self.assertEqual(result, {
            "status": "scored",
            "items": [
                result_item("n1"),
                result_item("n2", period="FY2022"),
                result_item("n3"),
            ],
            "dropped": [{"field": "needs.period", "value": "latest annual report"}],
            "proposed": {
                "companies": [], "sectors": [], "phrases": ["reserve changes"],
                "period": "FY2023", "not_in_corpus": [],
            },
            "unknown_metrics": [],
            "scope_hint": ["KEY"],
            "usage": s8.USAGE,
            "cost_usd": "0.0055",
            "reason": None,
        })

    def test_code_fallback_keeps_question_period_for_every_item(self):
        """DELIBERATE PIN: every unscored or failed fallback item already has the question period."""
        question = "How did KeyCorp's sales and capex change in fiscal 2024?"
        with mock.patch.object(self.api.companies, "load", return_value=self.table):
            expected = self.api.code_needs(question, ["KEY"], s8.METRICS)
            for status, reason in (("unscored", "invalid JSON"), ("failed", "HTTP 503")):
                with self.subTest(status=status):
                    client = s8.Client(status=status, reason=reason)
                    result = self.api.needs(client, s8.MODEL, question, self.resolution, s8.METRICS,
                                            [s8.LABEL], s8.FORMS, s8.rubric("needs"), self.table)
                    self.check_call(client, "needs")
                    self.check_result(result, "items dropped proposed unknown_metrics scope_hint", status)
                    self.assertEqual(result["items"], expected)
                    self.assertCountEqual([(item["kind"], item["metric"], item["period"])
                                           for item in result["items"]], [
                        ("passage", None, "FY2024"), ("fact", "revenue", "FY2024"),
                        ("fact", "capex", "FY2024"),
                    ])
                    self.assertEqual(result["dropped"], [])


if __name__ == "__main__":
    unittest.main()
