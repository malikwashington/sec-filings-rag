"""MS10 need restrictions and the owner's MS8 period-refinement rule."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.filingqa.model_steps import test_model_steps_s8 as s8


ANNUAL = "What does KeyCorp say about antitrust risk in its latest annual report?"
CODE_QUESTION = "What were KeyCorp's cash and revenue growth in its latest annual report?"
CODE_TOPIC = "What were cash and revenue growth in its latest annual report?"


class NeedsCase(s8.StepCase):
    def setUp(self):
        self.api = s8.steps()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.table = s8.company_table(folder)
        self.resolution = {**s8.RESOLUTION, "table_sha256": self.table.sha256}
        self.enterContext(mock.patch.object(self.api.companies, "load", return_value=self.table))

    def call_needs(self, question, client):
        result = self.api.needs(client, s8.MODEL, question, self.resolution, s8.METRICS,
                                [s8.LABEL], s8.FORMS, s8.rubric("needs"), self.table)
        self.check_call(client, "needs")
        return result

    def scored(self, question, rows, *, proposal_period=None):
        value = s8.proposal(needs=rows, period=proposal_period)
        result = self.call_needs(question, s8.Client(value))
        self.check_result(result, "items dropped proposed unknown_metrics scope_hint", "scored")
        self.assertEqual(result["scope_hint"], ["KEY"])
        self.assertEqual(result["unknown_metrics"], [])
        self.assertIsNone(result["reason"])
        return result


class NeedsRestrictionTests(NeedsCase):
    def check_restrictions(self, items, expected, form):
        restriction = {"form": form, "which": "latest"}
        self.assertEqual(items, [dict(item, restriction=restriction) for item in expected])
        # Change each one in turn, so sharing between any pair is observable.
        for i, item in enumerate(items):
            item["restriction"]["form"] = "changed"
            for sibling in items[i + 1:]:
                self.assertEqual(sibling["restriction"], restriction)

    def test_scored_annual_attaches_independent_restrictions_to_all_kinds(self):
        rows = [
            s8.need("model-p", company="KeyCorp", topic="antitrust risk"),
            s8.need("model-f", "fact", "KeyCorp", None, "cash"),
            s8.need("model-c", "calculated", "each", None, "revenue_growth"),
        ]
        result = self.scored(ANNUAL, rows)
        self.check_restrictions(result["items"], [
            s8.need("n1", company="KEY", topic="antitrust risk"),
            s8.need("n2", "fact", "KEY", None, "cash"),
            s8.need("n3", "calculated", "each", None, "revenue_growth"),
        ], "10-K")
        self.assertEqual(result["dropped"], [])

    def test_model_year_coexists_with_annual_or_quarterly_restriction(self):
        for question, form in (
            (ANNUAL, "10-K"), ("What changed in the most recent quarterly report?", "10-Q"),
        ):
            with self.subTest(form=form):
                result = self.scored(question, [s8.need(period="2023")])
                self.check_restrictions(result["items"], [s8.need(period="2023")], form)
                self.assertEqual(result["dropped"], [])

    def test_even_a_single_need_has_its_own_copy_of_the_read_restriction(self):
        """DELIBERATE PIN. Scored and generated needs own independent restrictions."""
        from filingqa import search

        parsed = {"form": "10-Q", "which": "latest"}
        reader = self.enterContext(mock.patch.object(search, "read_latest", create=True, return_value=parsed))
        if hasattr(self.api, "read_latest"):
            self.enterContext(mock.patch.object(self.api, "read_latest", reader))
        question = "What changed in the last quarter?"
        scored = self.scored(question, [s8.need()])
        code = self.api.code_needs(question, ["KEY"], s8.METRICS)
        for items in (scored["items"], code):
            item, = items
            self.assertEqual(item.get("restriction"), parsed)
            self.assertIsNot(item["restriction"], parsed)
        scored["items"][0]["restriction"]["form"] = "changed"
        self.assertEqual(code[0]["restriction"]["form"], "10-Q")

    def test_unreadable_model_period_keeps_existing_drops_and_question_restriction(self):
        phrase = "latest annual report"
        result = self.scored(ANNUAL, [s8.need(period=phrase)], proposal_period=phrase)
        self.check_restrictions(result["items"], [s8.need()], "10-K")
        self.assertIsNone(result["proposed"]["period"])
        self.assertEqual(result["dropped"], [
            {"field": "period", "value": phrase},
            {"field": "needs.period", "value": phrase},
        ])

    def test_code_needs_restricts_every_kind_for_each_ticker(self):
        items = self.api.code_needs(CODE_QUESTION, ["KEY", "RF"], s8.METRICS,
                                    resolution=self.resolution)
        self.check_restrictions(items, [
            s8.need("n1", "passage", "KEY", CODE_TOPIC),
            s8.need("n2", "fact", "KEY", None, "cash"),
            s8.need("n3", "calculated", "KEY", None, "revenue_growth"),
            s8.need("n4", "passage", "RF", CODE_TOPIC),
            s8.need("n5", "fact", "RF", None, "cash"),
            s8.need("n6", "calculated", "RF", None, "revenue_growth"),
        ], "10-K")

    def test_failed_or_unscored_reply_keeps_restriction_on_every_fallback_item(self):
        for status, reason in (("failed", "HTTP 503"), ("unscored", "invalid JSON")):
            with self.subTest(status=status):
                result = self.call_needs(CODE_QUESTION, s8.Client(status=status, reason=reason))
                self.check_result(result, "items dropped proposed unknown_metrics scope_hint", status)
                self.check_restrictions(result["items"], [
                    s8.need("n1", "passage", "KEY", CODE_TOPIC),
                    s8.need("n2", "fact", "KEY", None, "cash"),
                    s8.need("n3", "calculated", "KEY", None, "revenue_growth"),
                ], "10-K")
                self.assertEqual(result["dropped"], [])
                self.assertEqual(result["reason"], reason)

    def test_model_supplied_restriction_is_invalid_and_cannot_replace_question_form(self):
        row = dict(s8.need(), restriction={"form": "10-Q", "which": "latest"})
        question = "What changed in the latest annual report?"
        result = self.call_needs(question, s8.Client(s8.proposal(needs=[row])))
        self.check_result(result, "items dropped proposed unknown_metrics scope_hint", "unscored")
        self.check_restrictions(result["items"], [s8.need(company="KEY", topic=question)], "10-K")
        self.assertEqual(result["dropped"], [])

    def check_unrestricted(self, question, period):
        # A reply may mention a latest filing even when the question imposes no restriction.
        phrase = "latest quarterly report"
        result = self.scored(question, [s8.need(period=period)], proposal_period=phrase)
        self.assertEqual(result["items"], [s8.need(period=period)])
        self.assertEqual(result["proposed"], {
            "companies": [], "sectors": [], "phrases": ["reserve changes"],
            "period": None, "not_in_corpus": [],
        })
        self.assertEqual(result["dropped"], [{"field": "period", "value": phrase}])
        self.assertEqual(self.api.code_needs(question, ["KEY"], s8.METRICS),
                         [s8.need(company="KEY", topic=question, period=period)])

    def test_explicit_year_suppresses_latest_restriction(self):
        """DELIBERATE PIN. A stated year retains the existing scored and code item shapes."""
        self.check_unrestricted("What changed in the latest annual report for 2023?", "2023")

    def test_neither_period_nor_latest_keeps_the_existing_results(self):
        """DELIBERATE PIN. Model wording alone leaves both paths unrestricted."""
        question = "What changed in the annual report?"
        self.check_unrestricted(question, None)
        phrase = "latest quarterly report"
        result = self.scored(question, [s8.need(period=phrase)])
        self.assertEqual(result["items"], [s8.need()])
        self.assertEqual(result["dropped"], [{"field": "needs.period", "value": phrase}])


class RefiningPeriodTests(NeedsCase):
    def check_period(self, question, model, expected, dropped):
        result = self.scored(question, [s8.need(period=model)])
        self.assertEqual(result["items"], [s8.need(period=expected)])
        self.assertEqual(result["dropped"], dropped)

    def test_day_refines_question_month(self):
        """DELIBERATE PIN. The exact ISO date already survives on the exported head."""
        self.check_period("What changed as of January 2026?", "2026-01-25", "2026-01-25", [])

    def test_quarter_refines_year_ignoring_fy_on_either_side(self):
        """DELIBERATE PIN. The parsed quarter and its own FY spelling already survive."""
        for year, model, expected in (
            ("2023", "second quarter of 2023", "2023-Q2"),
            ("2023", "second quarter of fiscal 2023", "FY2023-Q2"),
            ("fiscal 2023", "second quarter of 2023", "2023-Q2"),
        ):
            with self.subTest(year=year, model=model):
                self.check_period(f"What changed in {year}?", model, expected, [])

    def test_month_in_another_year_is_overridden_with_parsed_trace(self):
        self.check_period("What changed in 2023?", "as of December 2022", "2023", [
            {"field": "needs.period", "value": "2022-12", "kept": "2023"},
        ])

    def test_less_precise_year_is_overridden_with_question_month(self):
        self.check_period("What changed as of January 2026?", "2026", "2026-01", [
            {"field": "needs.period", "value": "2026", "kept": "2026-01"},
        ])

    def test_day_in_different_month_of_same_year_is_overridden(self):
        self.check_period("What changed as of January 2026?", "2026-02-25", "2026-01", [
            {"field": "needs.period", "value": "2026-02-25", "kept": "2026-01"},
        ])


if __name__ == "__main__":
    unittest.main()
