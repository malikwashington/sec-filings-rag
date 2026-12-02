"""MS11: code derives ENOUGH verdicts, weak-company states, and refetch actions."""
import unittest

from filingqa import model_steps
from tests.filingqa.model_steps import test_model_steps_s8 as s8


TOPIC = "How has revenue and growth outlook changed over the last two years?"
REFETCH = "revenue growth outlook changed over last"


def passage(n, grade, ticker="KEY"):
    return {**s8.graded(n, grade), "ticker": ticker}


def searched(query, need_id="n1"):
    return {"need": need_id, "tool": "search_text", "arguments": {"query": query}}


class EnoughCase(unittest.TestCase):
    def run_enough(self, rows, verdict="enough", needs=None, evidence=None, rounds_left=1, client=None):
        needs = [s8.need(company="KEY", topic=TOPIC)] if needs is None else needs
        evidence_by_need = {need["id"]: [] for need in needs}
        evidence_by_need.update(scope={"tickers": ["KEY"], "forms": list(s8.FORMS)}, actions=[])
        evidence_by_need.update(evidence or {})
        if client is None:
            client = s8.Client({"needs": rows, "verdict": verdict})
        result = model_steps.enough(
            client, s8.MODEL, s8.QUESTION, needs, evidence_by_need, 1, rounds_left, s8.rubric("enough"),
        )
        self.assertEqual((result["usage"], result["cost_usd"]), (s8.USAGE, "0.0055"))
        return result


class DerivedVerdictTests(EnoughCase):
    def test_model_enough_with_a_partly_row_becomes_gather_more(self):
        """DELIBERATE PIN. A partly covered row matters in either position."""
        retry = s8.action("search", "Data Center demand outlook")
        needs = [s8.need(), s8.need("n2", topic=TOPIC)]
        rows = [s8.verdict_row("n1", "met"), s8.verdict_row("n2", "partly", retry)]
        for ordered, ordered_needs in ((rows, needs), (rows[::-1], needs[::-1])):
            with self.subTest(first=ordered[0]["id"]):
                result = self.run_enough(ordered, needs=ordered_needs, evidence={
                    "n2": [passage(1, "answers"), passage(2, "part")],
                })
                self.assertEqual(result["needs"], ordered)
                self.assertEqual(result["verdict"], "gather_more")
                self.assertEqual(result["model_verdict"], "enough")
                self.assertIs(result["overridden"], True)

    def test_all_rows_met_is_enough_and_not_overridden(self):
        proposed = s8.action("search", "another outlook")
        result = self.run_enough([s8.verdict_row("n1", "met", proposed)], rounds_left=0,
                                 evidence={"n1": [passage(1, "answers")]})
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "met")])
        self.assertEqual(result["dropped"], [s8.verdict_row("n1", "met", proposed)])
        self.assertEqual(set(result), {
            "status", "needs", "verdict", "model_verdict", "overridden", "dropped",
            "usage", "cost_usd", "reason",
        })
        self.assertEqual((result["status"], result["reason"]), ("scored", None))
        self.assertEqual((result["verdict"], result["model_verdict"], result["overridden"]),
                         ("enough", "enough", False))

    def test_model_gather_more_with_all_rows_met_becomes_enough(self):
        result = self.run_enough([s8.verdict_row("n1", "met")], verdict="gather_more", rounds_left=0,
                                 evidence={"n1": [passage(1, "part")]})
        self.assertEqual(result["verdict"], "enough")
        self.assertEqual(result["model_verdict"], "gather_more")
        self.assertIs(result["overridden"], True)

    def test_dropped_unknown_and_duplicate_rows_do_not_affect_the_verdict(self):
        accepted = s8.verdict_row("n1", "met")
        duplicate = s8.verdict_row("n1", "partly")
        unknown = s8.verdict_row("n404", "not_met")
        result = self.run_enough([unknown, accepted, duplicate], verdict="gather_more")
        self.assertEqual(result["needs"], [accepted])
        self.assertCountEqual(result["dropped"], [duplicate, unknown])
        self.assertEqual(result["verdict"], "enough")
        self.assertIs(result["overridden"], True)

    def test_model_cannot_answer_stands_unchanged(self):
        """DELIBERATE PIN. The terminal verdict also stands on an all-met final round."""
        retry = s8.action("search", "Data Center demand outlook")
        result = self.run_enough([s8.verdict_row("n1", "partly", retry)], verdict="cannot_answer",
                                 evidence={"n1": [passage(1, "answers"), passage(2, "part")]})
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "partly", retry)])
        self.assertEqual(result["verdict"], "cannot_answer")
        self.assertIn("model_verdict", result)
        self.assertEqual(result["model_verdict"], "cannot_answer")
        self.assertIs(result["overridden"], False)

        met = s8.verdict_row("n1", "met")
        final = self.run_enough([met], verdict="cannot_answer", rounds_left=0)
        self.assertEqual(final["needs"], [met])
        self.assertEqual((final["verdict"], final["model_verdict"]), ("cannot_answer", "cannot_answer"))
        self.assertIs(final["overridden"], False)

    def test_unscored_reply_has_no_model_verdict_and_is_not_overridden(self):
        clients = [
            s8.Client(status="unscored", reason="stop_reason: max_tokens"),
            s8.Client(status="failed", reason="HTTP 503"),
            s8.Client({"needs": [], "verdict": "enough", "extra": True}),
        ]
        for client in clients:
            with self.subTest(status=client.result["status"], value=client.result["value"]):
                result = self.run_enough([], client=client)
                self.assertEqual((result["status"], result["needs"], result["verdict"]),
                                 (client.result["status"] if client.result["status"] != "ok" else "unscored", [], None))
                self.assertEqual(result["reason"], client.result["reason"] or "invalid enough reply")
                self.assertEqual(result["dropped"], [])
                self.assertIn("model_verdict", result)
                self.assertIsNone(result["model_verdict"])
                self.assertIs(result["overridden"], False)


class WeakCompanyTests(EnoughCase):
    def test_zero_one_and_two_strong_items_straddle_the_refetch_threshold(self):
        """DELIBERATE PIN. Two different passages can have the same strong grade."""
        cases = [
            ([passage(1, "related")], "not_met", s8.action("search", REFETCH), "gather_more"),
            ([passage(1, "part")], "not_met", s8.action("search", REFETCH), "gather_more"),
            ([passage(1, "answers"), passage(2, "part")], "met", None, "enough"),
            ([passage(1, "part"), passage(2, "part")], "met", None, "enough"),
        ]
        for items, state, next_action, verdict in cases:
            with self.subTest(strong=sum(item["grade"] in ("answers", "part") for item in items)):
                result = self.run_enough([s8.verdict_row("n1", "met")], evidence={"n1": items})
                self.assertEqual(result["needs"], [s8.verdict_row("n1", state, next_action)])
                self.assertEqual(result["verdict"], verdict)

    def test_no_items_is_not_a_weak_company_override(self):
        """DELIBERATE PIN. An empty company has no judged items."""
        result = self.run_enough([s8.verdict_row("n1", "met")], evidence={"n1": []})
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "met")])
        self.assertEqual(result["verdict"], "enough")

    def test_an_unscored_item_disables_the_weak_company_override(self):
        """DELIBERATE PIN. An unscored passage exempts its company."""
        result = self.run_enough([s8.verdict_row("n1", "met")], evidence={
            "n1": [passage(1, "part"), passage(2, "unscored")],
        })
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "met")])
        self.assertEqual(result["verdict"], "enough")

    def test_last_round_preserves_model_state_with_one_strong_item(self):
        for rounds_left, state, next_action, verdict in (
            (0, "met", None, "enough"),
            (1, "not_met", s8.action("search", REFETCH), "gather_more"),
        ):
            with self.subTest(rounds_left=rounds_left):
                result = self.run_enough([s8.verdict_row("n1", "met")],
                                         evidence={"n1": [passage(1, "part")]}, rounds_left=rounds_left)
                self.assertEqual(result["needs"], [s8.verdict_row("n1", state, next_action)])
                self.assertEqual(result["verdict"], verdict)

    def test_each_company_need_is_not_met_when_one_of_two_companies_is_weak(self):
        """DELIBERATE PIN. A weak company can appear anywhere in scope."""
        needs = [s8.need(company="each", topic=TOPIC)]
        evidence = {
            "scope": {"tickers": ["KEY", "RF"], "forms": list(s8.FORMS)},
            "n1": [passage(1, "part"), passage(2, "answers", "RF"), passage(3, "part", "RF"),
                   passage(4, "unscored", "RF")],
        }
        for tickers in (["KEY", "RF"], ["RF", "KEY"]):
            with self.subTest(tickers=tickers):
                evidence["scope"]["tickers"] = tickers
                result = self.run_enough([s8.verdict_row("n1", "met")], needs=needs, evidence=evidence)
                self.assertEqual(result["needs"], [s8.verdict_row("n1", "not_met", s8.action("search", REFETCH))])
                self.assertEqual(result["verdict"], "gather_more")

    def test_each_company_only_checks_tickers_in_scope(self):
        """DELIBERATE PIN. Evidence about an out-of-scope ticker cannot downgrade the row."""
        items = [passage(1, "part"), passage(2, "answers"), passage(3, "part", "RF")]
        result = self.run_enough([s8.verdict_row("n1", "met")],
                                 needs=[s8.need(company="each", topic=TOPIC)], evidence={"n1": items})
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "met")])

    def test_named_company_need_ignores_other_scope_companies(self):
        """DELIBERATE PIN. Only covered companies affect this row."""
        needs = [s8.need(company="KEY", topic=TOPIC)]
        evidence = {
            "scope": {"tickers": ["KEY", "RF"], "forms": list(s8.FORMS)},
            "n1": [passage(1, "answers"), passage(2, "part"), passage(3, "related", "RF")],
        }
        result = self.run_enough([s8.verdict_row("n1", "met")], needs=needs, evidence=evidence)
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "met")])
        self.assertEqual(result["verdict"], "enough")


class RefetchActionTests(EnoughCase):
    def test_partly_row_without_a_valid_next_gets_the_code_refetch_query(self):
        """DELIBERATE PIN. The generated search follows the topic of the need."""
        invalid = s8.verdict_row("n1", "partly", s8.action("search", "x"))
        result = self.run_enough([invalid], verdict="gather_more", evidence={
            "n1": [passage(1, "answers"), passage(2, "part")],
        })
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "partly", s8.action("search", REFETCH))])
        self.assertEqual(result["dropped"], [invalid])

        needs = [s8.need(company="KEY", topic="What are the primary risk factors facing?")]
        other = self.run_enough([invalid], needs=needs,
                                evidence={"n1": [passage(1, "answers"), passage(2, "part")]})
        self.assertEqual(other["needs"], [
            s8.verdict_row("n1", "partly", s8.action("search", "primary risk factors")),
        ])

    def test_valid_model_next_is_kept_verbatim(self):
        """DELIBERATE PIN. Keep a valid model search."""
        retry = s8.action("search", "Data Center demand outlook")
        result = self.run_enough([s8.verdict_row("n1", "not_met", retry)], verdict="gather_more",
                                 evidence={"n1": [passage(1, "answers"), passage(2, "part")]})
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "not_met", retry)])

    def test_refetch_next_stays_null_when_that_exact_query_was_already_searched(self):
        """DELIBERATE PIN. Do not repeat the same search for the same need."""
        result = self.run_enough([s8.verdict_row("n1", "partly")], verdict="gather_more", evidence={
            "n1": [passage(1, "answers"), passage(2, "part")],
            "actions": [searched(REFETCH)],
        })
        self.assertEqual(result["needs"], [s8.verdict_row("n1", "partly")])

    def test_refetch_history_is_exact_and_belongs_to_the_need(self):
        needs = [s8.need(topic=TOPIC), s8.need("n2")]
        rows = [s8.verdict_row("n1", "not_met"), s8.verdict_row("n2", "met")]
        result = self.run_enough(rows, verdict="gather_more", needs=needs, evidence={
            "actions": [searched(REFETCH, "n2"), searched(REFETCH.upper())],
        })
        self.assertEqual(result["needs"], [
            s8.verdict_row("n1", "not_met", s8.action("search", REFETCH)), rows[1],
        ])
        self.assertEqual(result["dropped"], [])

    def test_last_round_leaves_missing_next_null(self):
        """DELIBERATE PIN. A final partly or not_met row gets no generated search."""
        for state in ("partly", "not_met"):
            with self.subTest(state=state):
                row = s8.verdict_row("n1", state)
                result = self.run_enough([row], verdict="gather_more", rounds_left=0)
                self.assertEqual(result["needs"], [row])

    def test_fact_needs_never_get_a_code_refetch_query(self):
        """DELIBERATE PIN. Fact values and fact shortfalls never trigger a passage refetch."""
        fact_need = s8.need(kind="fact", company="KEY", topic=None, metric="cash")
        for state in ("met", "partly", "not_met"):
            with self.subTest(state=state):
                result = self.run_enough([s8.verdict_row("n1", state)],
                                         verdict="enough" if state == "met" else "gather_more",
                                         needs=[fact_need], evidence={"n1": [s8.fact()]})
                self.assertEqual(result["needs"], [s8.verdict_row("n1", state)])
                self.assertEqual(result["verdict"], "enough" if state == "met" else "gather_more")


if __name__ == "__main__":
    unittest.main()
