"""MS4–MS7: code verdicts, search topics, and the one-refetch rule."""
import inspect
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from filingqa.search import read_period
from tests.filingqa.model_steps import test_model_steps_s8 as s8


def steps():
    return s8.steps()


def row(id, state, next_action=None):
    return s8.verdict_row(id, state, next_action)


def search(value):
    return s8.action("search", value)


class SignatureTests(unittest.TestCase):
    def test_code_entry_points_gain_optional_arguments(self):
        parameters = inspect.signature(steps().code_needs).parameters
        self.assertEqual(list(parameters), ["question", "scope_tickers", "metrics", "resolution"])
        self.assertIsNone(parameters["resolution"].default)
        parameters = inspect.signature(steps().code_enough).parameters
        self.assertEqual(list(parameters), ["needs", "evidence_by_need", "rounds_left"])
        self.assertEqual(parameters["rounds_left"].default, 0)

    def test_pure_topic_entry_points_and_refetch_threshold(self):
        api = steps()
        self.assertEqual(list(inspect.signature(api.topic_text).parameters), ["question", "phrases"])
        self.assertEqual(list(inspect.signature(api.refetch_query).parameters), ["topic"])
        self.assertEqual(api.REFETCH_BELOW, 2)


class TopicTextTests(unittest.TestCase):
    def topic(self, question, phrases):
        return steps().topic_text(question, phrases)

    def test_all_worked_examples(self):
        cases = [
            (
                "What are the primary risk factors facing Apple, Tesla, and JPMorgan, and how do they compare?",
                ["Apple", "Tesla", "JPMorgan"],
                "What are the primary risk factors facing?",
            ),
            (
                "How are Nvidia, AMD, Intel and Micron describing export controls to China?",
                ["Nvidia", "AMD", "Intel", "Micron"],
                "How are describing export controls to China?",
            ),
            (
                "How has NVIDIA's revenue and growth outlook changed over the last two years?",
                ["NVIDIA"],
                "How has revenue and growth outlook changed over the last two years?",
            ),
            (
                "What does Google say about antitrust risk in its latest annual report?",
                ["Google"],
                "What does say about antitrust risk in its latest annual report?",
            ),
            (
                "Which regional banks flag commercial real estate office loans as a risk, and how do they describe it?",
                [],
                "Which regional banks flag commercial real estate office loans as a risk, and how do they describe it?",
            ),
            (
                "What regulatory risks do the major pharmaceutical companies face, and how are they addressing them?",
                [],
                "What regulatory risks do the major pharmaceutical companies face, and how are they addressing them?",
            ),
        ]
        for question, phrases, expected in cases:
            with self.subTest(question=question):
                self.assertEqual(self.topic(question, phrases), expected)

    def test_comparison_and_floor_examples(self):
        cases = [
            ("How do Apple and Microsoft compare on margins?", ["Apple", "Microsoft"], "How do compare on margins?"),
            ("Apple and Tesla revenue?", ["Apple", "Tesla"], "revenue?"),
            ("Apple?", ["Apple"], "Apple?"),
        ]
        for question, phrases, expected in cases:
            with self.subTest(question=question):
                self.assertEqual(self.topic(question, phrases), expected)

    def test_names_are_case_insensitive_whole_words_and_longest_first(self):
        self.assertEqual(self.topic("How is Pineapple different from Apple?", ["apple"]),
                         "How is Pineapple different from?")
        self.assertEqual(self.topic("What did Apple Inc report?", ["Apple", "Apple Inc"]),
                         "What did report?")

    def test_directly_following_ascii_and_curly_possessives_go_with_names(self):
        for possessive in ("'s", "’s", "'"):
            with self.subTest(possessive=possessive):
                self.assertEqual(self.topic(f"How has NVIDIA{possessive} revenue changed?", ["NVIDIA"]),
                                 "How has revenue changed?")

    def test_spaces_in_a_phrase_match_nonword_punctuation(self):
        self.assertEqual(self.topic("What did JPMorgan, Chase report?", ["JPMorgan Chase"]),
                         "What did report?")

    def test_name_punctuation_is_literal_and_multiword_names_are_indivisible(self):
        self.assertEqual(self.topic("Did Amazon.com mention AmazonXcom?", ["Amazon.com"]),
                         "Did mention AmazonXcom?")
        self.assertEqual(self.topic("Capital One capital expenditure?", ["Capital One"]),
                         "capital expenditure?")

    def test_comparison_tail_accepts_every_pronoun_and_comparison_verb(self):
        for pronoun in ("they", "it", "these", "those", "the companies"):
            for verb in ("compare", "differ"):
                with self.subTest(pronoun=pronoun, verb=verb):
                    auxiliary = "does" if pronoun == "it" else "do"
                    question = f"Which banks face risk, and how {auxiliary} {pronoun} {verb} on capital?"
                    self.assertEqual(self.topic(question, []), "Which banks face risk?")
        self.assertEqual(self.topic("Which banks face risk how do they compare?", []),
                         "Which banks face risk?")

    def test_comparison_tails_ignore_case_and_stop_at_sentence_punctuation(self):
        for end in ("?", ".", "!"):
            with self.subTest(end=end):
                question = f"Which risks rose, AND HOW DO THEY COMPARE{end} What drove losses, and how do they differ?"
                self.assertEqual(self.topic(question, []), f"Which risks rose{end} What drove losses?")

    def test_joiner_runs_at_start_and_end_are_removed(self):
        for joiner in (",", "and", "or", "&", "vs", "vs.", "versus"):
            with self.subTest(joiner=joiner, where="start"):
                self.assertEqual(self.topic(f"Apple {joiner} Tesla revenue?", ["Apple", "Tesla"]),
                                 "revenue?")
        self.assertEqual(self.topic("Revenue at Apple and Tesla", ["Apple", "Tesla"]), "Revenue at")

    def test_joiner_run_before_question_period_or_exclamation_is_removed(self):
        for punctuation in ("?", ".", "!"):
            with self.subTest(punctuation=punctuation):
                self.assertEqual(self.topic(f"Revenue at Apple and Tesla{punctuation}", ["Apple", "Tesla"]),
                                 f"Revenue at{punctuation}")

    def test_middle_joiner_run_keeps_only_a_trailing_last_joiner(self):
        self.assertEqual(self.topic("Compare Apple, Tesla, and revenue?", ["Apple", "Tesla"]),
                         "Compare and revenue?")
        self.assertEqual(self.topic("Compare Apple and Tesla revenue?", ["Apple", "Tesla"]),
                         "Compare revenue?")

    def test_single_letters_are_removed_except_a_and_i(self):
        self.assertEqual(self.topic("What did Apple x a A I b report?", ["Apple"]),
                         "What did a A I report?")

    def test_spacing_is_collapsed_without_spaces_before_sentence_punctuation(self):
        for punctuation in (",", "?", ".", "!"):
            with self.subTest(punctuation=punctuation):
                self.assertEqual(self.topic(f"  What   did   Apple   report  {punctuation}  ", ["Apple"]),
                                 f"What did report{punctuation}")

    def test_floor_restores_question_without_a_word_of_three_letters(self):
        for question in ("Apple?", "Apple x?", "Apple AI 2024?"):
            with self.subTest(question=question):
                self.assertEqual(self.topic(question, ["Apple"]), question)
        self.assertEqual(self.topic("Apple AI revenue?", ["Apple"]), "AI revenue?")

    def test_no_name_or_tail_removal_returns_original_bytes(self):
        question = "  What   about x, regional banks ?  "
        self.assertEqual(self.topic(question, ["Apple"]), question)
        self.assertEqual(self.topic(question, []), question)

    def test_topic_text_does_not_read_files(self):
        with mock.patch("pathlib.Path.read_text", side_effect=AssertionError("file read")), \
                mock.patch("pathlib.Path.read_bytes", side_effect=AssertionError("file read")), \
                mock.patch("builtins.open", side_effect=AssertionError("file read")):
            self.assertEqual(self.topic("Apple revenue?", ["Apple"]), "revenue?")


class CodeNeedsTests(unittest.TestCase):
    def setUp(self):
        self.api = steps()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.table = s8.company_table(folder)
        self.table.aliases["names"]["keystone"] = "KEY"

    def code_needs(self, question, resolution=None, pass_resolution=True):
        with mock.patch.object(self.api.companies, "load", return_value=self.table):
            if pass_resolution:
                return self.api.code_needs(question, ["KEY", "RF"], s8.METRICS, resolution=resolution)
            return self.api.code_needs(question, ["KEY", "RF"], s8.METRICS)

    def test_resolution_removes_every_scope_companys_matched_text_ticker_and_names(self):
        self.table.companies[0]["names"].append("key bank")
        question = "Keystone KEY KeyCorp Key Bank Regions Financial RF Regions sales and capex in Q1 2024"
        resolution = {
            **s8.RESOLUTION,
            "companies": [
                {"ticker": "KEY", "name": "KeyCorp", "how": "alias", "text": "Keystone"},
                {"ticker": "RF", "name": "Regions", "how": "alias", "text": "Regions Financial"},
            ],
            "table_sha256": self.table.sha256,
        }
        rows = self.code_needs(question, resolution)
        passages = [item for item in rows if item["kind"] == "passage"]
        self.assertEqual([(item["company"], item["topic"]) for item in passages],
                         [("KEY", "sales and capex in Q1 2024"), ("RF", "sales and capex in Q1 2024")])
        self.assertCountEqual(
            [(item["company"], item["kind"], item["metric"]) for item in rows if item["kind"] != "passage"],
            [(company, kind, metric)
             for company in ("KEY", "RF")
             for kind, metric in (("fact", "revenue"), ("fact", "capex"))],
        )
        self.assertEqual([item["period"] for item in rows], [read_period(question)] * len(rows))
        self.assertEqual(len({item["id"] for item in rows}), len(rows))

    def check_topics(self, question, resolution, expected):
        rows = self.code_needs(question, resolution)
        self.assertEqual([(item["company"], item["topic"]) for item in rows if item["kind"] == "passage"],
                         [("KEY", expected), ("RF", expected)])

    def test_sector_match_keeps_the_subject_for_every_scoped_company(self):
        question = ("Which regional banks flag commercial real estate office loans as a risk, "
                    "and how do they describe it?")
        resolution = {**s8.RESOLUTION, "companies": [], "table_sha256": self.table.sha256,
                      "sectors": [{"label": s8.LABEL, "text": "regional banks", "tickers": ["KEY", "RF"]}]}
        self.check_topics(question, resolution, question)

    def test_only_scoped_matches_are_removed_and_unmatched_alias_survives(self):
        self.table = replace(self.table, stored=self.table.stored | {"NP"})
        question = "Did KEY and RF mention North Pine or Keystone?"
        resolution = self.api.companies.resolve(self.table, question)
        self.assertEqual([(entry["ticker"], entry["text"]) for entry in resolution["companies"]],
                         [("KEY", "KEY"), ("RF", "RF"), ("NP", "North Pine")])
        self.check_topics(question, resolution, "Did mention North Pine or Keystone?")

    def test_each_company_gets_the_cleaned_question_after_names_and_comparison_tail(self):
        question = "What are the primary risk factors facing KeyCorp and Regions, and how do they compare?"
        self.check_topics(question, self.api.companies.resolve(self.table, question),
                          "What are the primary risk factors facing?")
        question = "How has KeyCorp's revenue changed?"
        self.check_topics(question, self.api.companies.resolve(self.table, question), "How has revenue changed?")

    def test_without_resolution_only_tickers_and_table_names_are_removed(self):
        question = "Keystone KEY KeyCorp RF Regions credit losses in 2024"
        rows = self.code_needs(question, pass_resolution=False)
        self.assertEqual([(item["kind"], item["company"], item["topic"], item["period"]) for item in rows],
                         [("passage", "KEY", "Keystone credit losses in 2024", read_period(question)),
                          ("passage", "RF", "Keystone credit losses in 2024", read_period(question))])


class CodeEnoughChecks(unittest.TestCase):
    def check_code(self, needs, evidence, expected_rows, verdict, rounds_left=None):
        arguments = {} if rounds_left is None else {"rounds_left": rounds_left}
        result = steps().code_enough(needs, evidence, **arguments)
        self.assertEqual(result["status"], "code")
        self.assertEqual(result["needs"], expected_rows)
        self.assertEqual(result["verdict"], verdict)
        self.assertEqual(result["dropped"], [])
        return result


class CodeEnoughTests(CodeEnoughChecks):
    def test_unscored_only_passage_is_not_judged_and_can_be_enough(self):
        self.check_code(
            [s8.need(), s8.need("n2")],
            {"n2": [s8.graded(2, "answers")], "n1": [s8.graded(1, "unscored")]},
            [row("n1", "not_judged"), row("n2", "met")],
            "enough",
        )

    def test_passage_precedence_is_answers_or_part_then_related_then_unscored(self):
        needs = [s8.need(f"n{i}") for i in range(1, 5)]
        evidence = {
            "n1": [s8.graded(1, "unscored"), s8.graded(2, "related"), s8.graded(3, "part")],
            "n2": [s8.graded(4, "unscored"), s8.graded(5, "related")],
            "n3": [s8.graded(6, "not relevant"), s8.graded(7, "unscored")],
            "n4": [s8.graded(8, "answers")],
        }
        self.check_code(needs, evidence,
                        [row("n1", "met"), row("n2", "partly"), row("n3", "not_judged"), row("n4", "met")],
                        "enough")

    def test_empty_passage_need_is_not_met_and_forces_gather_more(self):
        needs = [s8.need(f"n{i}") for i in range(1, 5)]
        evidence = {
            "n1": [],
            "n2": [s8.graded(1, "unscored")],
            "n3": [s8.graded(2, "part")],
            "n4": [s8.graded(3, "related")],
        }
        self.check_code(needs, evidence,
                        [row("n1", "not_met"), row("n2", "not_judged"), row("n3", "met"), row("n4", "partly")],
                        "gather_more")

    def test_fact_needs_are_unchanged_beside_a_not_judged_passage(self):
        fact_need = s8.need("n2", kind="fact", company="KEY", topic=None, metric="cash")
        for items, state, verdict in (
            ([], "not_met", "gather_more"),
            ([s8.unavailable()], "not_met", "gather_more"),
            ([s8.fact()], "met", "enough"),
            ([s8.unavailable(), s8.fact()], "met", "enough"),
        ):
            with self.subTest(items=items):
                self.check_code([s8.need(), fact_need],
                                {"n1": [s8.graded(1, "unscored")], "n2": items},
                                [row("n1", "not_judged"), row("n2", state)], verdict)


class RefetchCodeEnoughTests(CodeEnoughChecks):
    def test_default_and_zero_rounds_left_keep_ms4_exactly(self):
        cases = [
            ([s8.graded(1, "part")], "met"),
            ([s8.graded(1, "related")], "partly"),
            ([s8.graded(1, "unscored")], "not_judged"),
            ([s8.graded(1, "not relevant")], "not_met"),
            ([], "not_met"),
        ]
        for items, state in cases:
            with self.subTest(items=items):
                expected = [row("n1", state)]
                verdict = "gather_more" if state == "not_met" else "enough"
                implicit = self.check_code([s8.need()], {"n1": items}, expected, verdict)
                explicit = self.check_code([s8.need()], {"n1": items}, expected, verdict, rounds_left=0)
                self.assertEqual(explicit, implicit)

    def test_zero_or_one_strong_judged_items_refetch_in_a_remaining_round(self):
        topic = "What are the primary risk factors facing?"
        expected_query = "primary risk factors"
        cases = [[s8.graded(1, "not relevant")], [s8.graded(1, "related")], [s8.graded(1, "part")],
                 [s8.graded(1, "answers"), s8.graded(2, "related"), s8.graded(3, "not relevant")]]
        for rounds_left in (1, 2):
            for items in cases:
                with self.subTest(rounds_left=rounds_left, items=items):
                    self.check_code([s8.need(topic=topic)], {"n1": items},
                                    [row("n1", "not_met", search(expected_query))],
                                    "gather_more", rounds_left=rounds_left)

    def test_empty_evidence_stays_unmet_without_a_refetch(self):
        """R3/L reading: an empty list supplies no judged passage."""
        self.check_code([s8.need()], {"n1": []}, [row("n1", "not_met")], "gather_more", rounds_left=1)

    def test_refetch_uses_each_need_id_count_and_topic(self):
        needs = [
            s8.need("n1", company="KEY", topic="What drove deposit growth?"),
            s8.need("n2", company="RF", topic="What are the primary risk factors facing?"),
            s8.need("n3", company="KEY", topic="How are credit losses?"),
        ]
        evidence = {
            "n3": [s8.graded(4, "related")],
            "n2": [{**s8.graded(3, "part"), "ticker": "RF"}],
            "n1": [s8.graded(1, "answers"), s8.graded(2, "part")],
        }
        self.check_code(needs, evidence,
                        [row("n1", "met"), row("n2", "not_met", search("primary risk factors")),
                         row("n3", "not_met", search("credit losses"))],
                        "gather_more", rounds_left=1)

    def test_one_content_word_keeps_original_topic_in_the_search_action(self):
        topic = "Revenue, what?"
        self.check_code([s8.need(topic=topic)], {"n1": [s8.graded(1, "related")]},
                        [row("n1", "not_met", search(topic))], "gather_more", rounds_left=1)

    def test_two_or_more_strong_judged_items_are_met_without_a_next_action(self):
        for items in (
            [s8.graded(1, "answers"), s8.graded(2, "answers")],
            [s8.graded(1, "part"), s8.graded(2, "part")],
            [s8.graded(1, "answers"), s8.graded(2, "part")],
            [s8.graded(1, "answers"), s8.graded(2, "part"), s8.graded(3, "answers")],
        ):
            with self.subTest(items=items):
                self.check_code([s8.need()], {"n1": items}, [row("n1", "met")], "enough", rounds_left=1)

    def test_any_unscored_item_disables_refetch_and_preserves_ms4_precedence(self):
        cases = [
            ([s8.graded(1, "unscored")], "not_judged"),
            ([s8.graded(1, "unscored"), s8.graded(2, "related")], "partly"),
            ([s8.graded(1, "unscored"), s8.graded(2, "part")], "met"),
            ([s8.graded(1, "part"), s8.graded(2, "unscored")], "met"),
        ]
        for items, state in cases:
            with self.subTest(items=items):
                self.check_code([s8.need()], {"n1": items}, [row("n1", state)], "enough", rounds_left=1)

    def test_fact_and_calculated_needs_never_gain_a_refetch_action(self):
        for kind, metric in (("fact", "cash"), ("calculated", "free_cash_flow")):
            need = s8.need(kind=kind, company="KEY", topic=None, metric=metric)
            served = {**s8.fact(), "metric": metric}
            for items, state, verdict in (([], "not_met", "gather_more"), ([served], "met", "enough")):
                with self.subTest(kind=kind, state=state):
                    self.check_code([need], {"n1": items}, [row("n1", state)], verdict, rounds_left=1)


class RefetchQueryTests(unittest.TestCase):
    def test_all_three_design_examples(self):
        cases = {
            "What are the primary risk factors facing?": "primary risk factors",
            "How has revenue and growth outlook changed over the last two years?":
                "revenue growth outlook changed over last",
            "What regulatory risks do the major pharmaceutical companies face, and how are they addressing them?":
                "regulatory risks major pharmaceutical companies addressing",
        }
        for topic, expected in cases.items():
            with self.subTest(topic=topic):
                self.assertEqual(steps().refetch_query(topic), expected)

    def test_content_words_keep_order_lowercase_and_six_word_cap(self):
        self.assertEqual(steps().refetch_query("Alpha beta gamma delta epsilon zeta eta theta"),
                         "alpha beta gamma delta epsilon zeta")
        self.assertEqual(steps().refetch_query("AI ox Revenue GROWTH"), "revenue growth")
        self.assertEqual(steps().refetch_query("sales and capex in Q1 2024"), "sales capex")

    def test_all_additional_excluded_words_and_base_stop_words_are_removed(self):
        excluded = ("they them these those say says said describe describes describing "
                    "face faces facing latest annual report")
        topic = f"What are the {excluded} primary risk factors?"
        self.assertEqual(steps().refetch_query(topic), "primary risk factors")

    def test_fewer_than_two_content_words_returns_topic_unchanged(self):
        for topic in ("What?", "Revenue, what?", "AI ox", ""):
            with self.subTest(topic=topic):
                self.assertEqual(steps().refetch_query(topic), topic)


if __name__ == "__main__":
    unittest.main()
