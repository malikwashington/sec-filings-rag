"""Key figures are background lookups: they never drive rounds, the stop verdict, unmet or the missing list.

Every company in scope gets lookups for the five key metrics, whatever the question. While
they counted as the question's needs, their facts were "new relevant handles" (so round 1
could never stop as nothing_new), a missing EBITDA made the verdict "gather_more", and the
answer model was told to report missing key figures. The record's key_figures[].missing
reports them instead.
"""
from tests.filingqa.retrieve_first import test_workflow_s8 as s8
from tests.filingqa.retrieve_first.test_workflow_s8 import MISSING, RETRY, need, row, verdict


def nothing_relevant(_prompt):
    return {"items": [], "none_answer": True}


class StopRuleTests(s8.WorkflowCase):
    def test_a_question_need_unmet_after_round_one_still_gets_round_two(self):
        helpers = s8.Helpers(verdicts=[verdict("gather_more", row(1, "not_met", "search", RETRY)),
                                       verdict("enough", row(1))])
        self.workflow(helpers=helpers)
        self.assertEqual(len(self.trace["rounds"]), 2)
        self.assertEqual([e["arguments"]["query"] for e in self.calls("search_text")], [s8.TOPIC, RETRY])
        self.assertEqual(self.trace["stopped"], "enough")

    def test_served_key_figures_alone_do_not_buy_a_second_round(self):
        helpers = s8.Helpers(verdicts=[verdict("gather_more", row(1, "not_met", "search", RETRY))],
                             rank=nothing_relevant)
        self.workflow(helpers=helpers)
        self.assertTrue(any(entry["handles"] for entry in self.key_figure_calls()))
        self.assertEqual(len(self.trace["rounds"]), 1)
        self.assertEqual(self.trace["stopped"], "nothing_new")
        self.assertEqual(len(helpers.calls["enough"]), 1)


class VerdictTests(s8.WorkflowCase):
    def test_code_verdict_is_enough_when_only_key_figures_are_missing(self):
        # The fixture store has revenue and none of the other four key figures. With the judge
        # off, the question's passage need is "not_judged", which code counts as enough.
        self.workflow(s8.TOPIC, ["ZX"], needs_model="none", judge_model="none", enough_model="none")
        only_round, = self.trace["rounds"]
        enough = only_round["enough"]
        self.assertEqual((enough["status"], enough["verdict"]), ("code", "enough"))
        self.assertEqual([r["id"] for r in enough["needs"]], ["n1"])
        self.assertEqual(self.trace["stopped"], "enough")

    def test_the_enough_model_sees_only_the_question_needs(self):
        self.workflow(helpers=s8.Helpers())
        (_, message), = self.helpers.calls["enough"]
        self.assertIn('"n1"', message)
        for need_id in ("k1", "k2", "k3", "k4", "k5"):
            self.assertNotIn(f'"{need_id}"', message)


class MissingListTests(s8.WorkflowCase):
    def test_missing_key_figures_are_neither_unmet_nor_in_the_answer_input(self):
        for enough_model in (s8.MODEL, "none"):
            with self.subTest(enough_model=enough_model):
                self.workflow(s8.TOPIC, ["ZX"], s8.Helpers(), needs_model="none", judge_model="none",
                              enough_model=enough_model)
                self.assertEqual(self.trace["unmet"], [])
                self.assertEqual(self.sent.split(MISSING)[1].strip(), "(none)")

    def test_an_unmet_question_need_is_still_listed(self):
        capex = need(kind="fact", metric="capex", topic=None, period="2026-01-25")
        self.workflow(helpers=s8.Helpers([capex]), enough_model="none")
        self.assertEqual(self.trace["unmet"], [dict(need="n1", ticker="ZX", topic=None, metric="capex")])
        self.assertEqual(self.sent.split(MISSING)[1].strip(), "ZX: capex")


class BackgroundLookupTests(s8.WorkflowCase):
    def test_key_figures_are_still_looked_up_and_sent_to_the_answer(self):
        self.workflow(helpers=s8.Helpers())
        lookups = self.key_figure_calls()
        self.assertEqual(len(lookups), 5)
        served = [entry for entry in lookups if entry["handles"]]
        self.assertTrue(served)
        for entry in served:
            self.assertIn(entry["payload"], self.sent)
