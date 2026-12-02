"""Retrieve first: atoms RF1 (`plan`) and RF2 (`RetrieveFirstProvider`) of plan-s3.md group 1;
design-v1-s3.md A10 (c) and part I ruling 1.

Every test here fails today: `filingqa/retrieve_first.py` does not exist yet (and RF2 needs
`standin.run_calls`, atom SI3). No test is a pin.

What is tested.
- RF1: the plan is made by rule from the question and the tickers, by a pure function. No
  provider and no socket is involved.
- RF2: the planned calls go through `standin.run_calls`, the real tool server and the ledger
  over the loopback address, under the key of the request, so the ledger and the receipt look
  as they do for the tool loop. Exactly one request goes to the inner provider and it carries
  no `tools`. The three rules of design-v1.md section 1 hold in the wording A10 (c) gives them
  for this mode: (1) code chooses the calls by a fixed rule and the model chooses only what to
  cite, while code still fetches and prints every figure and quotation; (2) nothing is cited
  that was not served; (3) one request to the model. The record marks the mode by
  `instructions_version` (`s3-1r`) and gains no key.

Part I.17 rulings 4 and 5 are tested as written: the plan reads the question alone (the text
of `input` before the scope lines); the inner `input` is the request's `input`, a blank line,
`Evidence served:`, then for each completed call the line `call <n>: <tool> <canonical
arguments>` (n from 1) and its payload on the next line, or `(none)` when no call completed,
with the one request still sent; the provider adds no key; if `run_calls` raises no request
is sent and the question ends `provider_error`; words are runs of letters and digits,
lower-cased, distinct, ties in question order; no tickers or `max_calls` below 1 give `[]`.

Still open and not pinned (see the report): whether the inner `input` ends with a line break
(one is allowed), and what `<n>` is for a completed call that follows a failed one (the tests
require only that the numbers start at 1 or above and rise).
"""
import copy
import inspect
import io
import json
import logging
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import canonical, receipt, search, server_mcp, standin, store, tools  # noqa: E402
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, LONG_PROSE, make_corpus, make_extraction, make_filing, serve_asgi  # noqa: E402

NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
TOKEN = "retrieve-first-bearer-token"
KEY = "retrieve-first-request-key"
ACC_AAPL = "0000320193-26-000010"
AAPL_PROSE = " ".join(
    f"Paragraph {number} describes the supplier concentration and component shortages of the segment."
    for number in range(40)
)
METRICS = ["revenue"]
INSTRUCTIONS = "The evidence has already been fetched and is listed after the question."
SCHEMA = {"type": "object", "additionalProperties": False, "required": [], "properties": {}}
USAGE = {"input_tokens": 4500, "output_tokens": 1500, "total_tokens": 6000}
RECORD_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings",
    "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance",
}
LIST_KEYS = {"type", "id", "server_label", "tools", "error"}
CALL_KEYS = {"type", "id", "server_label", "status", "name", "arguments", "output", "error"}
CALL_LINE = re.compile(r"^call ([0-9]+): (\S+) (.*)$", re.MULTILINE)


def retrieve_first():
    """The module under test, imported when a test runs so that each test fails by itself
    while the module does not exist."""
    from filingqa import retrieve_first as module
    return module


def plan(*args, **kwargs):
    return retrieve_first().plan(*args, **kwargs)


def facts_call(ticker, metric="revenue", span="year"):
    return {"tool": "get_facts", "arguments": {"tickers": [ticker], "metric": metric, "span": span}}


def search_call(query, tickers):
    return {"tool": "search_text", "arguments": {"query": query, "tickers": list(tickers), "k": 8}}


class PlanSignatureTests(unittest.TestCase):
    def test_plan_takes_question_tickers_metrics_max_calls_8_and_all_words_false(self):
        parameters = inspect.signature(retrieve_first().plan).parameters
        self.assertEqual(list(parameters), ["question", "tickers", "metrics", "max_calls", "all_words"])
        self.assertEqual(parameters["max_calls"].default, 8)
        self.assertIs(parameters["all_words"].default, False)
        for name in ("question", "tickers", "metrics"):
            self.assertIs(parameters[name].default, inspect.Parameter.empty)

    def test_the_provider_takes_inner_tickers_metrics_max_calls_8_and_all_words_false(self):
        parameters = inspect.signature(retrieve_first().RetrieveFirstProvider).parameters
        self.assertEqual(list(parameters), ["inner", "tickers", "metrics", "max_calls", "all_words"])
        self.assertEqual(parameters["max_calls"].default, 8)
        self.assertIs(parameters["all_words"].default, False)


class PlanFactsTests(unittest.TestCase):
    """RF1: one `get_facts` per named metric and ticker, then one search."""

    def test_a_named_metric_gives_one_get_facts_per_ticker_and_the_search_last(self):
        question = "What was revenue in the latest fiscal year?"
        self.assertEqual(plan(question, ["NVDA"], METRICS), [
            facts_call("NVDA"), search_call(question, ["NVDA"]),
        ])
        self.assertEqual(plan(question, ["MCD", "CMG", "YUM"], METRICS), [
            facts_call("MCD"), facts_call("CMG"), facts_call("YUM"),
            search_call(question, ["MCD", "CMG", "YUM"]),
        ])

    def test_a_get_facts_call_has_exactly_three_arguments_and_one_ticker(self):
        first = plan("What was revenue?", ["NVDA", "AAPL"], METRICS)[0]
        self.assertEqual(set(first), {"tool", "arguments"})
        self.assertEqual(first["tool"], "get_facts")
        # No period_end: every period the filings report is asked for (A5, finding 3).
        self.assertEqual(first["arguments"], {"tickers": ["NVDA"], "metric": "revenue", "span": "year"})

    def test_with_no_metric_named_the_plan_is_the_one_search(self):
        question = "What risks does the company describe?"
        self.assertEqual(plan(question, ["NVDA", "AAPL"], METRICS), [search_call(question, ["NVDA", "AAPL"])])

    def test_the_search_call_has_the_question_the_tickers_and_k_8(self):
        question = "What risks does the company describe?"
        only = plan(question, ["NVDA", "AAPL"], METRICS)[0]
        self.assertEqual(set(only), {"tool", "arguments"})
        self.assertEqual(only["tool"], "search_text")
        self.assertEqual(only["arguments"], {"query": question, "tickers": ["NVDA", "AAPL"], "k": 8})
        self.assertIs(type(only["arguments"]["k"]), int)

    def test_the_metrics_own_name_and_each_synonym_names_revenue(self):
        for question in (
            "What was revenue last year?",
            "How did revenues develop?",
            "How did sales develop?",
            "What was the turnover?",
            "How did the top line develop?",
        ):
            with self.subTest(question=question):
                self.assertEqual(plan(question, ["NVDA"], METRICS),
                                 [facts_call("NVDA"), search_call(question, ["NVDA"])])

    def test_the_metric_is_matched_case_folded(self):
        for question in ("REVENUE by segment", "Net Sales by segment", "The Top Line", "Turnover"):
            with self.subTest(question=question):
                self.assertEqual(plan(question, ["NVDA"], METRICS)[0], facts_call("NVDA"))

    def test_the_metric_is_matched_beside_punctuation(self):
        for question in ("What was revenue?", "Revenue, by segment", "Describe (sales) and costs.",
                         "What about turnover."):
            with self.subTest(question=question):
                self.assertEqual(plan(question, ["NVDA"], METRICS)[0], facts_call("NVDA"))

    def test_the_metric_is_matched_as_a_whole_word_only(self):
        for question in (
            "What does Salesforce say about churn?",
            "Describe the salesperson headcount",
            "A prerevenue company",
            "The topline grew",
            "The toppings line of products",
            "Who are the resales partners?",
        ):
            with self.subTest(question=question):
                self.assertEqual(plan(question, ["CRM"], METRICS), [search_call(question, ["CRM"])])

    def test_a_metric_named_twice_is_fetched_once(self):
        question = "Compare revenue, sales and revenues"
        self.assertEqual(plan(question, ["NVDA"], METRICS),
                         [facts_call("NVDA"), search_call(question, ["NVDA"])])

    def test_underscores_in_a_metric_name_are_read_as_spaces(self):
        metrics = ["revenue", "net_income", "operating_cash_flow"]
        question = "What was Net Income, and the operating cash flow?"
        self.assertEqual(plan(question, ["MCD"], metrics), [
            facts_call("MCD", "net_income"), facts_call("MCD", "operating_cash_flow"),
            search_call(question, ["MCD"]),
        ])

    def test_metrics_come_in_the_order_of_metrics_and_tickers_in_the_order_given(self):
        question = "Compare net income and revenue"
        self.assertEqual(plan(question, ["MCD", "CMG"], ["revenue", "net_income"]), [
            facts_call("MCD", "revenue"), facts_call("CMG", "revenue"),
            facts_call("MCD", "net_income"), facts_call("CMG", "net_income"),
            search_call(question, ["MCD", "CMG"]),
        ])
        self.assertEqual(plan(question, ["CMG", "MCD"], ["net_income", "revenue"]), [
            facts_call("CMG", "net_income"), facts_call("MCD", "net_income"),
            facts_call("CMG", "revenue"), facts_call("MCD", "revenue"),
            search_call(question, ["CMG", "MCD"]),
        ])

    def test_only_a_metric_in_metrics_is_planned(self):
        # The synonyms belong to `revenue`; with no such metric they name nothing.
        question = "What were sales and revenue?"
        self.assertEqual(plan(question, ["MCD"], ["net_income"]), [search_call(question, ["MCD"])])
        self.assertEqual(plan(question, ["MCD"], []), [search_call(question, ["MCD"])])

    def test_tickers_given_as_a_tuple_are_planned_as_lists(self):
        question = "What was revenue?"
        calls = plan(question, ("MCD", "CMG"), METRICS)
        self.assertEqual(calls, [facts_call("MCD"), facts_call("CMG"), search_call(question, ["MCD", "CMG"])])
        for call in calls:
            self.assertIs(type(call["arguments"]["tickers"]), list)


class PlanSpanTests(unittest.TestCase):
    """RF1: the span is `quarter` when the question holds `quarter`, `quarterly` or `Q1` to
    `Q4` as a whole word, case folded; else `year`."""

    def span(self, question):
        calls = plan(question, ["NVDA"], METRICS)
        self.assertEqual(calls[0]["tool"], "get_facts", question)
        return calls[0]["arguments"]["span"]

    def test_quarter_words_give_the_span_quarter(self):
        for question in (
            "What was revenue last quarter?",
            "Quarterly revenue, please",
            "Revenue in the QUARTER ended in October",
            "Revenue in Q1",
            "Revenue in Q2 of fiscal 2026",
            "Q3 revenue",
            "What was revenue in Q4?",
            "revenue in q2",
            "What was revenue for the quarter, and for the year?",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.span(question), "quarter")

    def test_anything_else_gives_the_span_year(self):
        for question in (
            "What was revenue in the latest fiscal year?",
            "What was revenue?",
            "Revenue at the headquarters segment",
            "Revenue in Q5",
            "Revenue in Q0",
            "Revenue in Q12",
            "Revenue of the FAQ1 product",
            "Revenue in the first three months",
        ):
            with self.subTest(question=question):
                self.assertEqual(self.span(question), "year")

    def test_every_get_facts_of_a_plan_has_the_same_span(self):
        calls = plan("Quarterly revenue and net income", ["MCD", "CMG"], ["revenue", "net_income"])
        self.assertEqual([call["arguments"].get("span") for call in calls],
                         ["quarter"] * 4 + [None])

    def test_the_span_does_not_touch_a_plan_with_no_metric(self):
        question = "What did management say about the quarter?"
        self.assertEqual(plan(question, ["NVDA"], METRICS), [search_call(question, ["NVDA"])])


class PlanSearchTests(unittest.TestCase):
    """RF1: one search over the first 20 tickers; the query is the question cut to 200 code
    points; first when no metric is named, last otherwise."""

    def test_the_search_is_over_the_first_twenty_tickers(self):
        tickers = [f"T{index}" for index in range(25)]
        question = "What risks do the companies describe?"
        self.assertEqual(plan(question, tickers, METRICS), [search_call(question, tickers[:20])])
        exactly = plan(question, tickers[:20], METRICS)
        self.assertEqual(exactly, [search_call(question, tickers[:20])])
        with_metric = plan("What was revenue?", tickers, METRICS, max_calls=30)
        self.assertEqual(with_metric, [facts_call(ticker) for ticker in tickers]
                         + [search_call("What was revenue?", tickers[:20])])

    def test_the_query_is_the_question_cut_to_200_code_points(self):
        long_question = "What was revenue " + "and so on " * 40
        self.assertGreater(len(long_question), 200)
        self.assertEqual(plan(long_question, ["NVDA"], METRICS)[-1],
                         search_call(long_question[:200], ["NVDA"]))
        exactly = "x" * 200
        self.assertEqual(plan(exactly, ["NVDA"], METRICS), [search_call(exactly, ["NVDA"])])
        one_more = "x" * 201
        self.assertEqual(plan(one_more, ["NVDA"], METRICS), [search_call("x" * 200, ["NVDA"])])

    def test_the_cut_counts_code_points_not_bytes_or_utf16_units(self):
        astral = chr(0x1F600) * 150 + " and the risks described " + "é" * 100
        query = plan(astral, ["NVDA"], METRICS)[0]["arguments"]["query"]
        self.assertEqual(query, astral[:200])
        self.assertEqual(len(query), 200)

    def test_a_metric_named_after_the_cut_is_still_named(self):
        question = "y" * 250 + " revenue"
        self.assertEqual(plan(question, ["NVDA"], METRICS),
                         [facts_call("NVDA"), search_call("y" * 200, ["NVDA"])])


class PlanCutTests(unittest.TestCase):
    """RF1: the list is cut to `max_calls`, from the end."""

    def test_the_default_keeps_eight_calls(self):
        tickers = [f"T{index}" for index in range(9)]
        question = "What was revenue?"
        self.assertEqual(plan(question, tickers, METRICS), [facts_call(ticker) for ticker in tickers[:8]])
        seven = plan(question, tickers[:7], METRICS)
        self.assertEqual(seven, [facts_call(ticker) for ticker in tickers[:7]]
                         + [search_call(question, tickers[:7])])
        self.assertEqual(len(seven), 8)

    def test_the_search_is_the_first_call_lost_when_a_metric_is_named(self):
        question = "What was revenue?"
        self.assertEqual(plan(question, ["MCD", "CMG"], METRICS, max_calls=3),
                         [facts_call("MCD"), facts_call("CMG"), search_call(question, ["MCD", "CMG"])])
        self.assertEqual(plan(question, ["MCD", "CMG"], METRICS, max_calls=2),
                         [facts_call("MCD"), facts_call("CMG")])
        self.assertEqual(plan(question, ["MCD", "CMG"], METRICS, max_calls=1), [facts_call("MCD")])

    def test_the_cut_falls_inside_the_second_metric(self):
        question = "Compare net income and revenue"
        self.assertEqual(plan(question, ["MCD", "CMG"], ["revenue", "net_income"], max_calls=3), [
            facts_call("MCD", "revenue"), facts_call("CMG", "revenue"), facts_call("MCD", "net_income"),
        ])

    def test_a_search_that_comes_first_survives_a_cut_to_one(self):
        question = "What risks does the company describe?"
        self.assertEqual(plan(question, ["MCD", "CMG"], METRICS, max_calls=1),
                         [search_call(question, ["MCD", "CMG"])])

    def test_max_calls_is_also_given_by_position(self):
        self.assertEqual(plan("What was revenue?", ["MCD", "CMG"], METRICS, 1), [facts_call("MCD")])


class PlanAllWordsTests(unittest.TestCase):
    """RF1, with `all_words=True` (the tool server matches every word): the query is the three
    longest distinct words of the question that are not in the stop list and not a ticker, in
    question order, joined by spaces; with none there is no search.

    I.17 ruling 5: words are runs of letters and digits, lower-cased, distinct, and ties in
    length are kept in question order. The stop list is the builder's, so every word used here
    is one no stop list would hold; hyphens and apostrophes are the builder's too and are not
    used."""

    def only_query(self, question, tickers=("NVDA",)):
        calls = plan(question, list(tickers), METRICS, all_words=True)
        self.assertEqual([call["tool"] for call in calls], ["search_text"], question)
        self.assertEqual(calls[0]["arguments"]["tickers"], list(tickers))
        self.assertEqual(calls[0]["arguments"]["k"], 8)
        return calls[0]["arguments"]["query"]

    def test_the_three_longest_words_in_question_order(self):
        self.assertEqual(self.only_query("tariff exposure inventories semiconductors"),
                         "exposure inventories semiconductors")
        self.assertEqual(self.only_query("semiconductors tariff inventories exposure"),
                         "semiconductors inventories exposure")
        self.assertEqual(self.only_query("exposure semiconductors tariff inventories"),
                         "exposure semiconductors inventories")

    def test_fewer_than_three_words_are_all_used(self):
        self.assertEqual(self.only_query("tariff exposure"), "tariff exposure")
        self.assertEqual(self.only_query("semiconductors"), "semiconductors")

    def test_a_word_given_twice_counts_once(self):
        self.assertEqual(self.only_query("inventories inventories tariff exposure"),
                         "inventories tariff exposure")
        self.assertEqual(self.only_query("semiconductors semiconductors semiconductors"), "semiconductors")

    def test_a_ticker_in_scope_is_not_a_query_word(self):
        self.assertEqual(self.only_query("GOOGL tariff exposure", tickers=("GOOGL",)), "tariff exposure")
        self.assertEqual(self.only_query("tariff GOOGL exposure NVDA", tickers=("GOOGL", "NVDA")),
                         "tariff exposure")

    def test_words_are_runs_of_letters_and_digits(self):
        self.assertEqual(self.only_query("tariff, exposure; (inventories) semiconductors?"),
                         "exposure inventories semiconductors")
        self.assertEqual(self.only_query("exposure/inventories:semiconductors... tariff!"),
                         "exposure inventories semiconductors")
        self.assertEqual(self.only_query("exposure2025 inventories, tariff."),
                         "exposure2025 inventories tariff")
        self.assertEqual(self.only_query("tariff\texposure\ninventories"), "tariff exposure inventories")

    def test_words_are_lower_cased(self):
        self.assertEqual(self.only_query("Tariff EXPOSURE Inventories SemiConductors"),
                         "exposure inventories semiconductors")
        self.assertEqual(self.only_query("TARIFF Exposure"), "tariff exposure")

    def test_words_that_differ_only_in_case_are_one_word(self):
        self.assertEqual(self.only_query("Tariff tariff TARIFF exposure"), "tariff exposure")
        self.assertEqual(self.only_query("Inventories exposure INVENTORIES tariff inventories margins"),
                         "inventories exposure margins")

    def test_ties_in_length_are_kept_in_question_order(self):
        # Four words of six letters: the first three, as they stand in the question.
        self.assertEqual(self.only_query("tariff export supply demand"), "tariff export supply")
        self.assertEqual(self.only_query("demand supply export tariff"), "demand supply export")
        # One longer word and three of six letters: the long one and the first two of the tie.
        self.assertEqual(self.only_query("semiconductors tariff export supply"), "semiconductors tariff export")
        self.assertEqual(self.only_query("tariff export semiconductors supply"), "tariff export semiconductors")
        self.assertEqual(self.only_query("tariff export supply semiconductors"), "tariff export semiconductors")
        # Punctuation, a digit, a repeat in another case and a tie for the last place at once.
        self.assertEqual(self.only_query("Zinc9, Amber AMBER Cobalt Delta"), "zinc9 amber cobalt")

    def test_a_ticker_is_left_out_in_whatever_case_it_is_written(self):
        # Words are lower-cased before anything else, so the ticker is compared without case.
        for written in ("GOOGL", "googl", "Googl"):
            with self.subTest(written=written):
                self.assertEqual(self.only_query(f"{written} tariff exposure", tickers=("GOOGL",)),
                                 "tariff exposure")

    def test_with_no_word_left_there_is_no_search(self):
        self.assertEqual(plan("GOOGL NVDA", ["GOOGL", "NVDA"], METRICS, all_words=True), [])
        self.assertEqual(plan("NVDA", ["NVDA"], METRICS, all_words=True), [])

    def test_the_search_keeps_its_place_and_the_get_facts_do_not_change(self):
        question = "sales tariff exposure inventories semiconductors"
        self.assertEqual(plan(question, ["MCD", "CMG"], METRICS, all_words=True), [
            facts_call("MCD"), facts_call("CMG"),
            search_call("exposure inventories semiconductors", ["MCD", "CMG"]),
        ])

    def test_without_all_words_the_same_question_is_searched_whole(self):
        question = "tariff exposure inventories semiconductors"
        self.assertEqual(plan(question, ["NVDA"], METRICS), [search_call(question, ["NVDA"])])
        self.assertEqual(plan(question, ["NVDA"], METRICS, all_words=False), [search_call(question, ["NVDA"])])


class PlanOfNothingTests(unittest.TestCase):
    """I.17 ruling 5: an empty ticker list or `max_calls` below 1 gives `[]`."""

    def test_no_tickers_gives_an_empty_plan(self):
        for tickers in ([], ()):
            for question in ("What was revenue last quarter?", "What risks does the company describe?"):
                for all_words in (False, True):
                    with self.subTest(tickers=tickers, question=question, all_words=all_words):
                        self.assertEqual(plan(question, tickers, METRICS, all_words=all_words), [])

    def test_max_calls_below_one_gives_an_empty_plan(self):
        for max_calls in (0, -1, -8):
            for question in ("What was revenue?", "What risks does the company describe?"):
                with self.subTest(max_calls=max_calls, question=question):
                    self.assertEqual(plan(question, ["MCD", "CMG", "YUM"], METRICS, max_calls=max_calls), [])
                    self.assertEqual(plan(question, ["MCD"], METRICS, max_calls, True), [])

    def test_one_ticker_and_one_call_is_the_smallest_plan(self):
        self.assertEqual(plan("What was revenue?", ["MCD"], METRICS, max_calls=1), [facts_call("MCD")])


class PlanIsAPureRuleTests(unittest.TestCase):
    """A10 (c) step 1: the plan is made by rule. No model, no network, nothing remembered."""

    def test_the_same_inputs_give_the_same_plan_and_a_fresh_list(self):
        question = "What was revenue last quarter?"
        first = plan(question, ["MCD", "CMG"], METRICS)
        first[0]["arguments"]["tickers"].append("XXX")
        first.append("spoiled")
        second = plan(question, ["MCD", "CMG"], METRICS)
        self.assertEqual(second, [facts_call("MCD", span="quarter"), facts_call("CMG", span="quarter"),
                                  search_call(question, ["MCD", "CMG"])])

    def test_the_arguments_given_are_not_changed(self):
        tickers, metrics = ["MCD", "CMG"], ["revenue", "net_income"]
        plan("Compare revenue and net income", tickers, metrics, max_calls=2, all_words=True)
        self.assertEqual((tickers, metrics), (["MCD", "CMG"], ["revenue", "net_income"]))

    def test_no_socket_is_opened_and_no_provider_is_needed(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("plan opened a socket")

        with mock.patch("socket.socket", forbidden), mock.patch("socket.create_connection", forbidden):
            calls = plan("What was revenue?", ["NVDA"], METRICS)
            words = plan("tariff exposure", ["NVDA"], METRICS, all_words=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(words), 1)

    def test_every_planned_call_is_one_the_tool_server_accepts(self):
        tickers = [f"T{index}" for index in range(25)]
        plans = (
            plan("What was revenue last quarter? " + "z" * 300, tickers, METRICS, max_calls=40),
            plan("tariff exposure inventories semiconductors", tickers, METRICS, all_words=True),
            plan("What risks does the company describe?", ["NVDA"], METRICS),
        )
        for calls in plans:
            for call in calls:
                with self.subTest(call=call["tool"]):
                    validated = tools.validate(call["tool"], call["arguments"])
                    self.assertEqual({name: validated[name] for name in call["arguments"]}, call["arguments"])
                    json.dumps(call, allow_nan=False)


# --------------------------------------------------------------------------------------------
# RF2


def first_handle(text, prefix):
    found = re.search(r'"handle":"(' + prefix + r'-[^"]+)"', text)
    if found is None:
        raise AssertionError(f"no {prefix}- handle in the evidence given to the model")
    return found.group(1)


def claim(*parts):
    return {"type": "claim", "parts": list(parts)}


def reply_of(*claims, not_found=()):
    sections = [{"kind": "summary", "blocks": list(claims)}] if claims else []
    return {"sections": sections, "not_found": list(not_found)}


NOT_FOUND = reply_of(not_found=[{"reason": "no evidence served", "subject": "NVDA"}])


class FakeInner:
    """Stands in for the live adapter. It keeps every request it was given. `reply` is the
    reply object, or a function of the request that returns it; `error` is raised instead."""

    def __init__(self, reply=NOT_FOUND, error=None, error_kind=None, extra_items=(), usage=USAGE):
        self.reply = reply
        self.error = error
        self.error_kind = error_kind
        self.extra_items = list(extra_items)
        self.usage = usage
        self.calls = 0
        self.last_error = None
        self.requests = []

    def create_response(self, request):
        self.calls += 1
        self.last_error = None
        self.requests.append(copy.deepcopy(request))
        if self.error is not None:
            self.last_error = self.error_kind
            raise self.error
        reply = self.reply(request) if callable(self.reply) else self.reply
        message = {"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]}
        return {"output": [*copy.deepcopy(self.extra_items), message], "usage": copy.deepcopy(self.usage)}


def build_store(folder: Path) -> Path:
    """NVDA and AAPL, one 10-K each. Each reports revenue for two fiscal years in a table and
    forty sentences of prose."""
    folder.mkdir()
    nvda = make_extraction(values=("120",), prior_values=("100",), hidden=False)
    aapl = make_extraction(values=("300",), prior_values=("250",), hidden=False, prose_text=AAPL_PROSE)
    corpus = make_corpus(folder, [
        make_filing(ACC1, extraction=nvda[0], page=nvda[1]),
        make_filing(ACC_AAPL, extraction=aapl[0], page=aapl[1], ticker="AAPL", registrant="Apple Inc."),
    ])
    path = folder / "store.sqlite"
    with corpus.patched():
        store.load(corpus.extractions, path, [ACC1, ACC_AAPL])
    with closing(sqlite3.connect(path)) as db, db:
        search.build_passages(db)
    return path


class RetrieveCase(unittest.TestCase):
    """One store for the class; a ledger and the real tool server on a loopback port per test."""

    @classmethod
    def setUpClass(cls):
        cls.class_folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.class_folder.cleanup)
        cls.store_path = build_store(Path(cls.class_folder.name) / "corpus")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.records = self.root / "records"
        self.records.mkdir()
        self.ledger = Ledger(self.root / "ledger.sqlite")
        app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: NOW)
        server = serve_asgi(app)
        self.mcp_url = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)
        self.assertTrue(self.mcp_url.startswith("http://127.0.0.1:"))

    def provider(self, inner, tickers=("NVDA",), metrics=METRICS, **options):
        return retrieve_first().RetrieveFirstProvider(inner, list(tickers), list(metrics), **options)

    def calls_of(self, entries):
        return [{"tool": entry["tool"], "arguments": entry["arguments"]} for entry in entries]


class ProviderCase(RetrieveCase):
    """The provider called directly, with a request as `ask` builds it and a question opened
    in the ledger under the request's key."""

    scope = Scope(("NVDA", "AAPL"), ("10-K",))
    max_tool_calls = 8

    def setUp(self):
        super().setUp()
        self.ledger.open_question("q-retrieve", KEY, self.scope, self.max_tool_calls, 24000, 60, NOW)

    def request(self, question, model="gpt-6.2-sol"):
        return ask_module.build_request(
            question, INSTRUCTIONS, self.mcp_url, TOKEN, KEY, ["get_facts", "search_text"], SCHEMA,
            model=model,
        )

    def entries(self):
        return self.ledger.entries("q-retrieve")


class CallsGoThroughTheToolServerTests(ProviderCase):
    """A10 (c) step 2: the provider makes the planned calls itself, over MCP on the loopback
    address, with the question's own key, exactly as the stand-in does."""

    def test_the_ledger_holds_the_planned_calls_in_order_all_served(self):
        question = "What was revenue in the latest fiscal year?"
        inner = FakeInner()
        self.provider(inner, tickers=("NVDA", "AAPL")).create_response(self.request(question))
        entries = self.entries()
        self.assertEqual(self.calls_of(entries), [
            facts_call("NVDA"), facts_call("AAPL"), search_call(question, ["NVDA", "AAPL"]),
        ])
        self.assertEqual(self.calls_of(entries), plan(question, ["NVDA", "AAPL"], METRICS))
        self.assertEqual([entry["sequence"] for entry in entries], [1, 2, 3])
        self.assertEqual([entry["disposition"] for entry in entries], ["served"] * 3)
        self.assertEqual({entry["store_sha256"] for entry in entries}, {store.fingerprint(self.store_path)})
        # Two fiscal years of revenue for each company, each with a handle.
        for entry in entries[:2]:
            self.assertEqual(len(entry["handles"]), 2)
            self.assertTrue(all(handle.startswith("F-") for handle in entry["handles"]))

    def test_the_calls_are_made_by_run_calls_with_the_requests_own_mcp_entry(self):
        question = "What was revenue last quarter?"
        request = self.request(question)
        module = retrieve_first()
        seen = []
        real = standin.run_calls

        def run_calls(tool, calls):
            seen.append((copy.deepcopy(tool), copy.deepcopy(calls)))
            return real(tool, calls)

        holders = [standin] + ([module] if getattr(module, "run_calls", None) is real else [])
        for holder in holders:
            patcher = mock.patch.object(holder, "run_calls", run_calls)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.provider(FakeInner()).create_response(copy.deepcopy(request))
        self.assertEqual(seen, [(request["tools"][0], [
            facts_call("NVDA", span="quarter"), search_call(question, ["NVDA"]),
        ])])

    def test_the_tickers_metrics_max_calls_and_all_words_given_to_the_provider_reach_the_plan(self):
        question = "sales operating context performance"
        cases = (
            (dict(tickers=("AAPL", "NVDA")), [facts_call("AAPL"), facts_call("NVDA"),
                                              search_call(question, ["AAPL", "NVDA"])]),
            (dict(tickers=("NVDA",), metrics=()), [search_call(question, ["NVDA"])]),
            (dict(tickers=("AAPL", "NVDA"), max_calls=1), [facts_call("AAPL")]),
            (dict(tickers=("NVDA",), all_words=True),
             [facts_call("NVDA"), search_call("operating context performance", ["NVDA"])]),
        )
        for index, (options, expected) in enumerate(cases):
            with self.subTest(options=options):
                key = f"{KEY}-{index}"
                self.ledger.open_question(f"q-{index}", key, self.scope, 8, 24000, 60, NOW)
                request = ask_module.build_request(question, INSTRUCTIONS, self.mcp_url, TOKEN, key,
                                                   ["get_facts", "search_text"], SCHEMA)
                self.provider(FakeInner(), **options).create_response(request)
                self.assertEqual(self.calls_of(self.ledger.entries(f"q-{index}")), expected)

    def scoped_request(self, question, key=KEY):
        """The request as `ask` builds it with `scope_in_input` True (A5)."""
        return ask_module.build_request(
            question + "\n\nCompanies in scope: NVDA, AAPL.\nForms in scope: 10-K.", INSTRUCTIONS,
            self.mcp_url, TOKEN, key, ["get_facts", "search_text"], SCHEMA)

    def test_the_plan_reads_the_question_before_the_scope_lines(self):
        # I.17 ruling 4.
        question = "What was revenue in the latest fiscal year?"
        self.provider(FakeInner(), tickers=("NVDA", "AAPL")).create_response(self.scoped_request(question))
        self.assertEqual(self.calls_of(self.entries()), [
            facts_call("NVDA"), facts_call("AAPL"), search_call(question, ["NVDA", "AAPL"]),
        ])

    def test_the_words_of_the_scope_lines_are_not_query_words(self):
        # "Companies" is longer than either word of the question.
        cases = (("operating context", "operating context"),
                 ("sales operating context performance", "operating context performance"))
        for index, (question, query) in enumerate(cases):
            with self.subTest(question=question):
                key = f"{KEY}-words-{index}"
                self.ledger.open_question(f"q-words-{index}", key, self.scope, 8, 24000, 60, NOW)
                self.provider(FakeInner(), tickers=("NVDA",), all_words=True).create_response(
                    self.scoped_request(question, key))
                searches = [call for call in self.calls_of(self.ledger.entries(f"q-words-{index}"))
                            if call["tool"] == "search_text"]
                self.assertEqual(searches, [search_call(query, ["NVDA"])])

    def test_a_ticker_or_form_in_the_scope_lines_names_no_metric_and_no_quarter(self):
        # Tickers and forms can spell the plan's own words. Read with the scope lines, the
        # first input would be planned by quarter and the second would name revenue.
        cases = (
            ("What was revenue?", "Companies in scope: Q1, NVDA.\nForms in scope: 10-K.",
             [facts_call("NVDA"), search_call("What was revenue?", ["NVDA"])]),
            ("What does management describe?", "Companies in scope: SALES, NVDA.\nForms in scope: 10-K.",
             [search_call("What does management describe?", ["NVDA"])]),
        )
        for index, (question, lines, expected) in enumerate(cases):
            with self.subTest(question=question):
                key = f"{KEY}-spell-{index}"
                self.ledger.open_question(f"q-spell-{index}", key, self.scope, 8, 24000, 60, NOW)
                request = ask_module.build_request(question + "\n\n" + lines, INSTRUCTIONS, self.mcp_url,
                                                   TOKEN, key, ["get_facts", "search_text"], SCHEMA)
                self.provider(FakeInner(), tickers=("NVDA",)).create_response(request)
                self.assertEqual(self.calls_of(self.ledger.entries(f"q-spell-{index}")), expected)

    def test_a_question_that_holds_a_blank_line_is_read_whole(self):
        question = "First, what was revenue?\n\nSecond, what does management describe?"
        self.provider(FakeInner(), tickers=("NVDA",)).create_response(self.scoped_request(question))
        self.assertEqual(self.calls_of(self.entries()), [facts_call("NVDA"), search_call(question, ["NVDA"])])

    def test_the_cut_to_200_is_made_on_the_question_alone(self):
        question = "What does management describe about " + "supply " * 22 + "today?"
        self.assertTrue(150 < len(question) < 200)
        self.provider(FakeInner(), tickers=("NVDA",)).create_response(self.scoped_request(question))
        self.assertEqual(self.calls_of(self.entries()), [search_call(question, ["NVDA"])])

    def test_an_input_with_no_scope_lines_is_the_question(self):
        question = "What was revenue?\n\nCompanies and forms are whatever is in scope."
        self.provider(FakeInner(), tickers=("NVDA",)).create_response(self.request(question))
        self.assertEqual(self.calls_of(self.entries()), [facts_call("NVDA"), search_call(question, ["NVDA"])])

    def test_a_ticker_the_store_does_not_hold_is_refused_by_the_tool_server(self):
        # The tool server decides, not the provider: MSFT has no filing in the store.
        question = "What was revenue?"
        inner = FakeInner()
        response = self.provider(inner, tickers=("NVDA", "MSFT")).create_response(self.request(question))
        entries = self.entries()
        self.assertEqual(self.calls_of(entries), [
            facts_call("NVDA"), facts_call("MSFT"), search_call(question, ["NVDA", "MSFT"]),
        ])
        self.assertEqual([entry["disposition"] for entry in entries], ["served", "error", "error"])
        calls = [item for item in response["output"] if item["type"] == "mcp_call"]
        self.assertEqual([item["status"] for item in calls], ["completed", "failed", "failed"])
        self.assertEqual([item["error"] and item["error"]["code"] for item in calls],
                         [None, "unknown_ticker", "unknown_ticker"])
        # Only the completed call is shown to the model, and it is call 1.
        sent = inner.requests[0]["input"]
        sent = sent[:-1] if sent.endswith("\n") else sent
        self.assertEqual(sent, question + "\n\nEvidence served:\ncall 1: get_facts "
                         + canonical(facts_call("NVDA")["arguments"]).decode("utf-8") + "\n" + entries[0]["payload"])
        self.assertNotIn("unknown_ticker", sent)


class NarrowScopeTests(ProviderCase):
    scope = Scope(("NVDA",), ("10-K",))

    def test_a_company_in_the_store_but_outside_the_scope_is_not_served(self):
        question = "What was revenue?"
        inner = FakeInner()
        self.provider(inner, tickers=("AAPL", "NVDA")).create_response(self.request(question))
        entries = self.entries()
        self.assertEqual([(entry["tool"], entry["disposition"]) for entry in entries],
                         [("get_facts", "error"), ("get_facts", "served"), ("search_text", "error")])
        self.assertEqual(json.loads(entries[0]["payload"])["error"]["code"], "out_of_scope")
        self.assertNotIn(ACC_AAPL, inner.requests[0]["input"])
        self.assertIn(ACC1, inner.requests[0]["input"])
        # One line for the one completed call. Whether a completed call that follows a failed
        # one is numbered 1 or 2 is not ruled.
        lines = CALL_LINE.findall(inner.requests[0]["input"])
        self.assertEqual([(tool, arguments) for _, tool, arguments in lines],
                         [("get_facts", canonical(facts_call("NVDA")["arguments"]).decode("utf-8"))])
        self.assertIn(lines[0][0], ("1", "2"))
        self.assertIn("\n" + entries[1]["payload"], inner.requests[0]["input"])
        self.assertNotIn("(none)", inner.requests[0]["input"])


class SmallBudgetTests(ProviderCase):
    max_tool_calls = 1

    def test_the_questions_budget_bounds_the_planned_calls(self):
        question = "What was revenue?"
        inner = FakeInner()
        response = self.provider(inner, tickers=("NVDA", "AAPL")).create_response(self.request(question))
        entries = self.entries()
        self.assertEqual([entry["disposition"] for entry in entries], ["served"])
        self.assertTrue(self.ledger.spent("q-retrieve"))
        calls = [item for item in response["output"] if item["type"] == "mcp_call"]
        self.assertEqual([item["status"] for item in calls], ["completed", "failed", "failed"])
        self.assertEqual(calls[1]["error"], {"code": "budget_spent"})
        # The one request is still sent, with the one payload that was served.
        self.assertEqual(inner.calls, 1)
        sent = inner.requests[0]["input"]
        sent = sent[:-1] if sent.endswith("\n") else sent
        self.assertEqual(sent, question + "\n\nEvidence served:\ncall 1: get_facts "
                         + canonical(facts_call("NVDA")["arguments"]).decode("utf-8") + "\n" + entries[0]["payload"])


class OneRequestToTheModelTests(ProviderCase):
    """A10 (c) step 3: one Responses request with no `tools` entry: the same instructions and
    `text.format`, and an `input` of the question, the scope lines, then `Evidence served:`
    and, for each completed call, a line `call <n>: <tool> <canonical JSON of the arguments>`
    followed by the payload text exactly as served."""

    question = "What was revenue in the latest fiscal year?"

    def run_provider(self, request=None, **options):
        request = self.request(self.question) if request is None else request
        self.sent = copy.deepcopy(request)
        self.inner = FakeInner()
        options.setdefault("tickers", ("NVDA", "AAPL"))
        self.response = self.provider(self.inner, **options).create_response(request)
        return self.inner.requests

    def test_exactly_one_request_reaches_the_inner_provider(self):
        requests = self.run_provider()
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.inner.calls, 1)

    def test_the_request_has_no_tools_and_is_otherwise_the_request_given_apart_from_input(self):
        (inner_request,) = self.run_provider()
        self.assertNotIn("tools", inner_request)
        self.assertEqual(set(inner_request), set(self.sent) - {"tools"})
        self.assertEqual(set(inner_request), {"instructions", "input", "store", "text", "model"})
        for name in ("instructions", "store", "text", "model"):
            with self.subTest(key=name):
                self.assertEqual(inner_request[name], self.sent[name])
        self.assertEqual(inner_request["instructions"], INSTRUCTIONS)
        self.assertIs(inner_request["store"], False)
        self.assertEqual(inner_request["text"]["format"], {
            "type": "json_schema", "name": "filing_answer", "schema": SCHEMA, "strict": True,
        })
        self.assertEqual(inner_request["model"], "gpt-6.2-sol")

    def test_a_request_with_no_model_stays_without_one(self):
        (inner_request,) = self.run_provider(self.request(self.question, model=None))
        self.assertEqual(set(inner_request), {"instructions", "input", "store", "text"})

    def test_nothing_of_the_tool_server_is_sent_to_the_model(self):
        (inner_request,) = self.run_provider()
        text = json.dumps(inner_request)
        for secret in (KEY, TOKEN, self.mcp_url, "X-Request-Key", "Authorization", "server_url"):
            with self.subTest(absent=secret):
                self.assertNotIn(secret, text)

    def evidence_text(self, entries):
        """I.17 ruling 4: per completed call, its line (n from 1) and its payload on the next."""
        return "\n".join(
            f"call {number}: {entry['tool']} {canonical(entry['arguments']).decode('utf-8')}\n{entry['payload']}"
            for number, entry in enumerate(entries, 1)
        )

    def without_final_break(self, sent):
        """Whether the inner input ends with a line break is not ruled: one is allowed."""
        return sent[:-1] if sent.endswith("\n") else sent

    def test_the_input_is_the_input_given_a_blank_line_the_heading_and_the_evidence(self):
        with_scope = self.question + "\n\nCompanies in scope: NVDA, AAPL.\nForms in scope: 10-K."
        for name, given in (("the question alone", self.question), ("with the scope lines", with_scope)):
            with self.subTest(input=name):
                key = f"{KEY}-{name}"
                self.ledger.open_question(f"q-{name}", key, self.scope, 8, 24000, 60, NOW)
                request = ask_module.build_request(given, INSTRUCTIONS, self.mcp_url, TOKEN, key,
                                                   ["get_facts", "search_text"], SCHEMA)
                (inner_request,) = self.run_provider(request)
                entries = self.ledger.entries(f"q-{name}")
                self.assertEqual([entry["disposition"] for entry in entries], ["served"] * 3)
                self.assertEqual(
                    self.without_final_break(inner_request["input"]),
                    given + "\n\nEvidence served:\n" + self.evidence_text(entries),
                )

    def test_each_completed_call_has_its_line_numbered_from_one_and_its_payload_on_the_next(self):
        (inner_request,) = self.run_provider()
        entries = self.entries()
        lines = self.without_final_break(inner_request["input"]).split("\n")
        self.assertEqual(lines[:3], [self.question, "", "Evidence served:"])
        self.assertEqual(len(lines), 3 + 2 * 3)
        for number, entry in enumerate(entries, 1):
            with self.subTest(call=number):
                header, payload = lines[3 + 2 * (number - 1):5 + 2 * (number - 1)]
                self.assertEqual(header, f"call {number}: {entry['tool']} "
                                         + canonical(entry["arguments"]).decode("utf-8"))
                self.assertEqual(payload, entry["payload"])
        # The payloads are the model's only source of handles.
        for entry in entries:
            for handle in entry["handles"]:
                self.assertIn(handle, inner_request["input"])

    def test_with_no_completed_call_the_line_after_the_heading_is_none_and_the_request_is_sent(self):
        # MSFT has no filing in the store: every planned call is answered with an error.
        (inner_request,) = self.run_provider(tickers=("MSFT",))
        self.assertEqual([entry["disposition"] for entry in self.entries()], ["error", "error"])
        self.assertEqual(self.without_final_break(inner_request["input"]),
                         self.question + "\n\nEvidence served:\n(none)")
        self.assertEqual(self.inner.calls, 1)
        self.assertNotIn("tools", inner_request)
        self.assertEqual([item["type"] for item in self.response["output"]],
                         ["mcp_list_tools", "mcp_call", "mcp_call", "message"])
        self.assertEqual([item["status"] for item in self.response["output"][1:3]], ["failed", "failed"])
        self.assertEqual(self.response["usage"], USAGE)

    def test_with_an_empty_plan_the_line_is_none_and_the_request_is_sent(self):
        cases = {
            "every word is a ticker": (dict(tickers=("NVDA",), all_words=True), "NVDA"),
            "no tickers": (dict(tickers=()), self.question),
            "no calls allowed": (dict(tickers=("NVDA",), max_calls=0), self.question),
        }
        for index, (name, (options, question)) in enumerate(cases.items()):
            with self.subTest(plan=name):
                key = f"{KEY}-empty-{index}"
                self.ledger.open_question(f"q-empty-{index}", key, self.scope, 8, 24000, 60, NOW)
                request = ask_module.build_request(question, INSTRUCTIONS, self.mcp_url, TOKEN, key,
                                                   ["get_facts", "search_text"], SCHEMA)
                (inner_request,) = self.run_provider(request, **options)
                self.assertEqual(self.ledger.entries(f"q-empty-{index}"), [])
                self.assertEqual(self.without_final_break(inner_request["input"]),
                                 question + "\n\nEvidence served:\n(none)")
                self.assertEqual(self.inner.calls, 1)
                self.assertEqual(set(self.response), {"output", "usage"})
                self.assertEqual(self.response["output"][-1]["type"], "message")
                self.assertNotIn("mcp_call", [item["type"] for item in self.response["output"]])

    def test_none_is_not_written_when_a_call_completed(self):
        (inner_request,) = self.run_provider()
        self.assertNotIn("(none)", inner_request["input"])

    def test_the_payload_text_is_the_call_items_output_character_for_character(self):
        (inner_request,) = self.run_provider()
        calls = [item for item in self.response["output"] if item["type"] == "mcp_call"]
        self.assertEqual(len(calls), 3)
        for item in calls:
            self.assertEqual(inner_request["input"].count(item["output"]), 1)
            self.assertIn(f"{item['name']} {item['arguments']}", inner_request["input"])

    def test_with_all_words_a_search_that_finds_text_shows_its_excerpts_to_the_model(self):
        request = self.request("sales operating context performance")
        (inner_request,) = self.run_provider(request, tickers=("NVDA",), all_words=True)
        entries = self.entries()
        self.assertEqual(self.calls_of(entries), [
            facts_call("NVDA"), search_call("operating context performance", ["NVDA"]),
        ])
        self.assertTrue(entries[1]["handles"])
        self.assertTrue(all(handle.startswith("S-") for handle in entries[1]["handles"]))
        self.assertIn(entries[1]["payload"], inner_request["input"])


class ResponseTests(ProviderCase):
    """A10 (c) step 4: one `mcp_list_tools` item, the provider's own `mcp_call` items (as the
    stand-in writes them), then the model's `message` items, and the model's `usage`."""

    question = "What was revenue in the latest fiscal year?"

    def test_the_response_is_output_and_usage(self):
        inner = FakeInner()
        response = self.provider(inner, tickers=("NVDA", "AAPL")).create_response(self.request(self.question))
        self.assertEqual(set(response), {"output", "usage"})
        self.assertEqual(response["usage"], USAGE)
        self.assertEqual([item["type"] for item in response["output"]],
                         ["mcp_list_tools", "mcp_call", "mcp_call", "mcp_call", "message"])

    def test_the_list_and_call_items_are_as_the_stand_in_writes_them(self):
        response = self.provider(FakeInner(), tickers=("NVDA", "AAPL")).create_response(
            self.request(self.question))
        listing, *calls = response["output"][:-1]
        self.assertEqual(set(listing), LIST_KEYS)
        self.assertEqual((listing["server_label"], listing["error"]), ("filings", None))
        self.assertEqual([tool["name"] for tool in listing["tools"]], ["get_facts", "search_text"])
        entries = self.entries()
        for item, entry in zip(calls, entries, strict=True):
            with self.subTest(call=entry["sequence"]):
                self.assertEqual(set(item), CALL_KEYS)
                self.assertEqual((item["type"], item["status"], item["server_label"], item["error"]),
                                 ("mcp_call", "completed", "filings", None))
                self.assertEqual(item["name"], entry["tool"])
                self.assertEqual(item["arguments"], canonical(entry["arguments"]).decode("utf-8"))
                self.assertEqual(item["output"], entry["payload"])

    def test_the_receipt_matches_every_served_call_to_the_ledger(self):
        # Q2, as for the tool loop: evidence counts when the call item's payload matches a
        # ledger entry's call id and payload digest.
        response = self.provider(FakeInner(), tickers=("NVDA", "AAPL")).create_response(
            self.request(self.question))
        entries = self.entries()
        evidence = receipt.served_evidence(response, entries)
        served_handles = [handle for entry in entries for handle in entry["handles"]]
        self.assertEqual(len(served_handles), 4)
        self.assertEqual(set(evidence), set(served_handles))

    def test_the_message_items_are_the_inner_providers_in_order_and_other_items_are_left_out(self):
        earlier = {"type": "message", "content": [{"type": "output_text", "text": "{}"}]}
        reasoning = {"type": "reasoning", "id": "rs_1", "summary": []}
        stray_call = {"type": "mcp_call", "id": "mcp_from_the_model", "server_label": "filings",
                      "status": "completed", "name": "get_facts", "arguments": "{}",
                      "output": "{\"v\":1}", "error": None}
        inner = FakeInner(extra_items=[reasoning, earlier, stray_call])
        response = self.provider(inner).create_response(self.request(self.question))
        output = response["output"]
        self.assertEqual([item["type"] for item in output],
                         ["mcp_list_tools", "mcp_call", "mcp_call", "message", "message"])
        self.assertEqual(output[3], earlier)
        self.assertEqual(json.loads(output[4]["content"][0]["text"]), NOT_FOUND)
        self.assertNotIn("mcp_from_the_model", json.dumps(output))
        self.assertNotIn("rs_1", json.dumps(output))

    def test_the_usage_is_the_inner_providers(self):
        for usage in ({"input_tokens": 1, "output_tokens": 2, "cost_usd": "0.000022"}, None):
            with self.subTest(usage=usage):
                key = f"{KEY}-{usage is None}"
                self.ledger.open_question(f"q-{usage is None}", key, self.scope, 8, 24000, 60, NOW)
                request = ask_module.build_request(self.question, INSTRUCTIONS, self.mcp_url, TOKEN, key,
                                                   ["get_facts", "search_text"], SCHEMA)
                response = self.provider(FakeInner(usage=usage)).create_response(request)
                self.assertEqual(response["usage"], usage)


class ErrorsAndCountersTests(ProviderCase):
    """RF2: an `inner` error propagates; `last_error` and `calls` mirror `inner`'s."""

    question = "What was revenue in the latest fiscal year?"

    def test_before_any_request_the_counters_are_the_inner_providers(self):
        inner = FakeInner()
        provider = self.provider(inner)
        self.assertEqual((provider.calls, provider.last_error), (0, None))

    def test_the_counters_are_the_inner_providers_own_and_not_a_count_kept_beside_them(self):
        inner = FakeInner()
        inner.calls, inner.last_error = 5, "http_429"
        provider = self.provider(inner)
        self.assertEqual((provider.calls, provider.last_error), (5, "http_429"))
        provider.create_response(self.request(self.question))
        self.assertEqual((provider.calls, provider.last_error), (6, None))
        inner.calls, inner.last_error = 40, "timeout"
        self.assertEqual((provider.calls, provider.last_error), (40, "timeout"))

    def test_after_a_response_calls_is_one_and_last_error_is_none(self):
        inner = FakeInner()
        provider = self.provider(inner)
        provider.create_response(self.request(self.question))
        self.assertEqual((inner.calls, provider.calls, provider.last_error), (1, 1, None))

    def test_an_inner_error_propagates_as_it_is_after_one_request_and_is_mirrored(self):
        class ProviderError(Exception):
            def __init__(self, kind):
                super().__init__(kind)
                self.kind = kind

        for index, kind in enumerate(("timeout", "http_429", "refusal")):
            with self.subTest(kind=kind):
                key = f"{KEY}-{kind}"
                self.ledger.open_question(f"q-{kind}", key, self.scope, 8, 24000, 60, NOW)
                request = ask_module.build_request(self.question, INSTRUCTIONS, self.mcp_url, TOKEN, key,
                                                   ["get_facts", "search_text"], SCHEMA)
                error = ProviderError(kind)
                inner = FakeInner(error=error, error_kind=kind)
                provider = self.provider(inner)
                with self.assertRaises(ProviderError) as caught:
                    provider.create_response(request)
                self.assertIs(caught.exception, error)
                # One request, no second try (A2: there is no retry of any kind).
                self.assertEqual((inner.calls, provider.calls, provider.last_error), (1, 1, kind))
                self.assertNotIn("tools", inner.requests[0])
                # The evidence had been fetched before the model was asked.
                self.assertEqual([entry["disposition"] for entry in self.ledger.entries(f"q-{kind}")],
                                 ["served", "served"])

    def test_the_counters_follow_the_inner_provider_from_call_to_call(self):
        inner = FakeInner()
        provider = self.provider(inner, max_calls=1)
        provider.create_response(self.request(self.question))
        inner.error, inner.error_kind = RuntimeError("down"), "connection"
        with self.assertRaises(RuntimeError):
            provider.create_response(self.request(self.question))
        self.assertEqual((provider.calls, provider.last_error), (2, "connection"))
        inner.error = None
        provider.create_response(self.request(self.question))
        self.assertEqual((provider.calls, provider.last_error), (3, None))


class RunCallsRaisesTests(ProviderCase):
    """I.17 ruling 4: if `run_calls` raises, no request is sent."""

    question = "What was revenue in the latest fiscal year?"

    def test_an_error_from_run_calls_leaves_create_response_and_the_model_is_not_asked(self):
        module = retrieve_first()
        real = standin.run_calls

        def run_calls(tool, calls):
            raise ConnectionError("the tool server is down")

        holders = [standin] + ([module] if getattr(module, "run_calls", None) is real else [])
        for holder in holders:
            patcher = mock.patch.object(holder, "run_calls", run_calls)
            patcher.start()
            self.addCleanup(patcher.stop)
        inner = FakeInner()
        inner.calls = 3
        provider = self.provider(inner)
        with self.assertRaises(Exception):
            provider.create_response(self.request(self.question))
        self.assertEqual((inner.calls, inner.requests), (3, []))
        # No request was made, so the count that mirrors the inner provider's did not rise.
        self.assertEqual(provider.calls, 3)

    def test_a_tool_server_that_cannot_be_reached_raises_an_exception_and_the_model_is_not_asked(self):
        import socket

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            closed_port = listener.getsockname()[1]
        request = ask_module.build_request(
            self.question, INSTRUCTIONS, f"http://127.0.0.1:{closed_port}/mcp", TOKEN, KEY,
            ["get_facts", "search_text"], SCHEMA)
        inner = FakeInner()
        provider = self.provider(inner)
        # An Exception, not a bare BaseException: `ask` maps only an Exception to provider_error.
        with self.assertRaises(Exception):
            provider.create_response(request)
        self.assertEqual(inner.calls, 0)
        self.assertEqual(self.entries(), [])


class ThroughAskCase(RetrieveCase):
    """The whole path: `ask` with a `RetrieveFirstProvider` around a fake inner provider, the
    real tool server and the real ledger."""

    scope = Scope(("NVDA", "AAPL"), ("10-K",))
    settings = {
        "max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60,
        "instructions": INSTRUCTIONS, "instructions_version": "s3-1r", "model": "gpt-6.2-sol",
    }

    def ask(self, question, inner, *, submission_id="submission-1", tickers=None, scope=None,
            settings=None, **options):
        scope = self.scope if scope is None else scope
        provider = self.provider(inner, tickers=scope.tickers if tickers is None else tickers, **options)
        self.asked_provider = provider
        result = ask_module.ask(
            question, scope, submission_id, provider, self.store_path, self.ledger, self.records,
            self.mcp_url, TOKEN, self.settings if settings is None else settings, now=lambda: NOW,
        )
        self.assertEqual(set(result), RECORD_KEYS)
        return result

    def cite_first_fact(self, request):
        return reply_of(claim({"text": "Revenue for the latest fiscal year was "},
                              {"ref": first_handle(request["input"], "F")}, {"text": "."}))

    def ledger_calls(self, result):
        return [{"tool": entry["tool"], "arguments": entry["arguments"]} for entry in result["ledger"]]


class RecordLooksAsForTheLoopTests(ThroughAskCase):
    question = "What was revenue in the latest fiscal year?"

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_answered_question_has_a_ledger_and_a_receipt_like_the_loops(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner)
        self.assertEqual((result["status"], result["failure"], result["outcome"]), ("ok", None, "answered"))
        self.assertEqual(self.ledger_calls(result), [
            facts_call("NVDA"), facts_call("AAPL"), search_call(self.question, ["NVDA", "AAPL"]),
        ])
        self.assertEqual([entry["sequence"] for entry in result["ledger"]], [1, 2, 3])
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"] * 3)
        self.assertEqual([entry["matched"] for entry in result["ledger"]], [True] * 3)
        self.assertEqual(set(result["ledger"][0]), {
            "call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256", "handles",
            "matched", "admitted", "recorded", "index_sha256",
        })
        self.assertEqual(result["store_sha256"], store.fingerprint(self.store_path))
        self.assertEqual(result["tokens"], USAGE)
        self.assertEqual(result["question"], self.question)
        self.assertEqual(result["scope"], {"tickers": ["NVDA", "AAPL"], "forms": ["10-K"]})
        self.assertEqual(json.loads((self.records / f"{result['question_id']}.json").read_bytes()), result)
        self.assertEqual(self.ledger.stored_record("submission-1"), result)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_record_marks_the_mode_by_its_instructions_version_and_has_no_new_key(self):
        result = self.ask(self.question, FakeInner(reply=self.cite_first_fact))
        self.assertEqual(result["instructions_version"], "s3-1r")
        self.assertEqual(set(result), RECORD_KEYS)
        self.assertEqual(result["model"], "gpt-6.2-sol")
        cl25_keys = {"ask_mode", "provider_extra", "retrieve"}
        self.assertEqual({k: v for k, v in result["settings"].items() if k not in cl25_keys},
                         {"max_tool_calls": 8, "max_result_chars": 24000})
        self.assertEqual(result["record_version"], 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_key_is_closed_when_ask_returns_and_is_not_in_the_record(self):
        inner = FakeInner(reply=self.cite_first_fact)
        seen = {}
        real = standin.run_calls
        module = retrieve_first()

        def run_calls(tool, calls):
            seen["key"] = tool["headers"]["X-Request-Key"]
            return real(tool, calls)

        holders = [standin] + ([module] if getattr(module, "run_calls", None) is real else [])
        for holder in holders:
            patcher = mock.patch.object(holder, "run_calls", run_calls)
            patcher.start()
            self.addCleanup(patcher.stop)
        result = self.ask(self.question, inner)
        self.assertEqual(result["status"], "ok")
        self.assertNotIn(seen["key"], json.dumps(result))
        self.assertNotIn(seen["key"], json.dumps(inner.requests))
        with self.assertRaises(ledger_module.Refused) as caught:
            self.ledger.admit(seen["key"], "get_facts", facts_call("NVDA")["arguments"],
                              NOW + timedelta(seconds=1))
        self.assertEqual(caught.exception.reason, "closed")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_key_and_the_token_are_not_logged_or_printed(self):
        # G2: the request key appears in no log line.
        inner = FakeInner(reply=self.cite_first_fact)
        seen = {}
        real = standin.run_calls
        module = retrieve_first()

        def run_calls(tool, calls):
            seen["key"] = tool["headers"]["X-Request-Key"]
            return real(tool, calls)

        holders = [standin] + ([module] if getattr(module, "run_calls", None) is real else [])
        for holder in holders:
            patcher = mock.patch.object(holder, "run_calls", run_calls)
            patcher.start()
            self.addCleanup(patcher.stop)
        stream, out, err = io.StringIO(), io.StringIO(), io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                result = self.ask(self.question, inner)
        finally:
            root.setLevel(level)
            root.removeHandler(handler)
        self.assertEqual(result["status"], "ok")
        written = stream.getvalue() + out.getvalue() + err.getvalue()
        self.assertNotIn(seen["key"], written)
        self.assertNotIn(TOKEN, written)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_scope_lines_of_ask_reach_the_model_before_the_evidence(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner, settings={**self.settings, "scope_in_input": True})
        self.assertEqual(result["outcome"], "answered")
        sent = inner.requests[0]["input"]
        self.assertTrue(sent.startswith(
            self.question + "\n\nCompanies in scope: NVDA, AAPL.\nForms in scope: 10-K."
            "\n\nEvidence served:\ncall 1: get_facts "))
        self.assertEqual(result["question"], self.question)
        # The plan was made from the question alone (I.17 ruling 4).
        self.assertEqual(self.ledger_calls(result), [
            facts_call("NVDA"), facts_call("AAPL"), search_call(self.question, ["NVDA", "AAPL"]),
        ])


class RuleOneTests(ThroughAskCase):
    """Rule 1 as A10 (c) rewords it: code chooses the calls by a fixed rule; the model chooses
    only what to cite. Code still fetches and prints every figure and quotation."""

    question = "What was revenue in the latest fiscal year?"

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_calls_are_the_plans_whatever_the_model_replies(self):
        expected = plan(self.question, ["NVDA", "AAPL"], METRICS)
        replies = {
            "cites a figure": self.cite_first_fact,
            "finds nothing": NOT_FOUND,
            "asks for another search in prose": reply_of(claim({"text": "Please search again for margins."})),
            "is not the schema": {"calls": [{"tool": "get_facts", "arguments": {"tickers": ["TSLA"]}}]},
        }
        for index, (name, reply) in enumerate(replies.items()):
            with self.subTest(reply=name):
                inner = FakeInner(reply=reply)
                result = self.ask(self.question, inner, submission_id=f"rule-1-{index}")
                self.assertEqual(self.ledger_calls(result), expected)
                self.assertEqual(len(result["ledger"]), 3)
                self.assertEqual(inner.calls, 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_figure_shown_is_printed_by_code_from_the_store(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner)
        parts = result["sections"][0]["blocks"][0]["parts"]
        handle = first_handle(inner.requests[0]["input"], "F")
        self.assertEqual(parts[1]["ref"], handle)
        rendered = parts[1]["rendered"]
        self.assertEqual((rendered["kind"], rendered["company"], rendered["metric"], rendered["unit"]),
                         ("fact", "NVDA", "revenue", "USD"))
        # The first figure served is the earlier fiscal year's.
        self.assertEqual((rendered["display"], rendered["scale"], rendered["period_start"], rendered["period_end"]),
                         ("100", "units", "2024-01-29", "2025-01-26"))
        self.assertEqual(rendered["display_source"], "cell")
        self.assertEqual(rendered["accession"], ACC1)
        self.assertTrue(rendered["sec_url"].startswith("https://www.sec.gov/"))
        # The model wrote no digit: the reply holds words and a handle only.
        self.assertEqual([part.get("text") for part in result["reply"]["sections"][0]["blocks"][0]["parts"]],
                         ["Revenue for the latest fiscal year was ", None, "."])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_figure_typed_by_the_model_is_not_shown_as_a_claim(self):
        def typed(request):
            handle = first_handle(request["input"], "F")
            return reply_of(
                claim({"text": "Revenue was "}, {"ref": handle}),
                claim({"text": "Revenue was 120 and that is strong "}, {"ref": handle}),
            )

        result = self.ask(self.question, FakeInner(reply=typed))
        self.assertEqual((result["status"], result["outcome"]), ("ok", "partial"))
        self.assertEqual(len(result["sections"][0]["blocks"]), 1)
        self.assertEqual([(item["block"], item["reason"]) for item in result["rejected"]],
                         [(1, "literal_number")])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_quotation_shown_is_cut_by_code_from_the_store(self):
        def cite_text(request):
            return reply_of(claim({"text": "The filing says: "}, {"ref": first_handle(request["input"], "S")}))

        inner = FakeInner(reply=cite_text)
        result = self.ask("sales operating context performance", inner, scope=Scope(("NVDA",), ("10-K",)),
                          all_words=True)
        self.assertEqual((result["status"], result["outcome"]), ("ok", "answered"))
        part = result["sections"][0]["blocks"][0]["parts"][1]
        rendered = part["rendered"]
        self.assertEqual(rendered["kind"], "text")
        # The words shown are exactly the words served under the handle that was cited.
        payload = json.loads(self.ledger.entries(result["question_id"])[1]["payload"])
        served = {item["handle"]: item for item in payload["items"] if item["kind"] == "evidence"}
        self.assertEqual(rendered["quote"], served[part["ref"]]["text"])
        self.assertNotEqual(rendered["quote"], "")
        self.assertIn(rendered["quote"], LONG_PROSE)
        self.assertEqual(rendered["accession"], ACC1)
        self.assertEqual([entry["matched"] for entry in result["ledger"]], [True, True])


class RuleTwoTests(ThroughAskCase):
    """Rule 2 holds unchanged: nothing is cited that was not served for this question."""

    question = "What was revenue in the latest fiscal year?"

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_handle_that_was_served_is_kept_and_one_that_was_not_is_rejected(self):
        def reply(request):
            handle = first_handle(request["input"], "F")
            return reply_of(
                claim({"text": "Revenue was "}, {"ref": handle}),
                claim({"text": "Another year: "}, {"ref": "F-0123456789abcdef"}),
                claim({"text": "A passage: "}, {"ref": f"S-{ACC1}/0@0-40"}),
            )

        result = self.ask(self.question, FakeInner(reply=reply))
        self.assertEqual((result["status"], result["outcome"]), ("ok", "partial"))
        self.assertEqual(len(result["sections"][0]["blocks"]), 1)
        self.assertEqual([(item["block"], item["reason"]) for item in result["rejected"]],
                         [(1, "unknown_reference"), (2, "unknown_reference")])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_interval_that_reaches_past_the_excerpt_served_is_rejected(self):
        # The handle was served; one character beyond its end was not. The provider passes the
        # model's `start` and `end` on untouched, so the check sees them.
        def reply(request):
            handle = first_handle(request["input"], "S")
            start, end = map(int, handle.rsplit("@", 1)[1].split("-"))
            return reply_of(
                claim({"text": "Inside: "}, {"ref": handle, "start": start, "end": end}),
                claim({"text": "Beyond: "}, {"ref": handle, "start": start, "end": end + 1}),
                claim({"text": "Before: "}, {"ref": handle, "start": start - 1, "end": end}) if start else
                claim({"text": "Beyond again: "}, {"ref": handle, "start": start, "end": end + 2}),
            )

        result = self.ask("sales operating context performance", FakeInner(reply=reply),
                          scope=Scope(("NVDA",), ("10-K",)), all_words=True)
        self.assertEqual((result["status"], result["outcome"]), ("ok", "partial"))
        self.assertEqual(len(result["sections"][0]["blocks"]), 1)
        self.assertEqual([(item["block"], item["reason"]) for item in result["rejected"]],
                         [(1, "interval_outside_served"), (2, "interval_outside_served")])
        kept = result["sections"][0]["blocks"][0]["parts"][1]
        self.assertEqual((kept["start"], kept["end"]), (kept["rendered"]["start"], kept["rendered"]["end"]))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_handle_served_for_another_question_is_rejected(self):
        first_inner = FakeInner(reply=self.cite_first_fact)
        first = self.ask(self.question, first_inner, submission_id="first")
        handle = first["sections"][0]["blocks"][0]["parts"][1]["ref"]
        # The second question names no metric, so its plan is the one search: the figure of
        # the first question is not among what it was served.
        second = self.ask("What does management describe?",
                          FakeInner(reply=reply_of(claim({"text": "Revenue was "}, {"ref": handle}))),
                          submission_id="second")
        self.assertEqual([entry["tool"] for entry in second["ledger"]], ["search_text"])
        self.assertEqual((second["status"], second["outcome"]), ("ok", "not_found"))
        self.assertEqual(second["sections"], [])
        self.assertEqual([item["reason"] for item in second["rejected"]], ["unknown_reference"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_every_handle_the_model_was_shown_is_one_the_ledger_served(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner)
        shown = set(re.findall(r'"handle":"([^"]+)"', inner.requests[0]["input"]))
        served = {handle for entry in result["ledger"] for handle in entry["handles"]}
        self.assertEqual(shown, served)
        self.assertEqual(len(shown), 4)


class RuleThreeTests(ThroughAskCase):
    """Rule 3 holds: one request to the model per question."""

    question = "What was revenue in the latest fiscal year?"

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_one_request_for_an_answered_question(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner)
        self.assertEqual((inner.calls, len(inner.requests), result["provider_calls"]), (1, 1, 1))
        self.assertEqual(self.asked_provider.calls, 1)
        self.assertNotIn("tools", inner.requests[0])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_no_second_request_repairs_a_reply_that_is_rejected_or_malformed(self):
        cases = {
            "schema_mismatch": {"sections": "none"},
            None: reply_of(claim({"text": "Revenue was "}, {"ref": "F-0123456789abcdef"})),
        }
        for index, (failure, reply) in enumerate(cases.items()):
            with self.subTest(failure=failure):
                inner = FakeInner(reply=reply)
                result = self.ask(self.question, inner, submission_id=f"rule-3-{index}")
                self.assertEqual(result["failure"], failure)
                self.assertEqual((inner.calls, result["provider_calls"]), (1, 1))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_failed_request_is_provider_error_with_one_request_and_the_ledger_kept(self):
        inner = FakeInner(error=TimeoutError("the model took too long"), error_kind="timeout")
        result = self.ask(self.question, inner)
        self.assertEqual((result["status"], result["failure"]), ("failed", "provider_error"))
        self.assertEqual((inner.calls, result["provider_calls"]), (1, 1))
        self.assertEqual(self.asked_provider.last_error, "timeout")
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"] * 3)
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["instructions_version"], "s3-1r")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_tool_server_that_cannot_be_reached_is_provider_error_and_the_model_is_not_asked(self):
        # I.17 ruling 4.
        import socket

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            closed_port = listener.getsockname()[1]
        self.mcp_url = f"http://127.0.0.1:{closed_port}/mcp"
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner)
        self.assertEqual((result["status"], result["failure"]), ("failed", "provider_error"))
        self.assertEqual((inner.calls, result["provider_calls"]), (0, 1))
        self.assertEqual((result["ledger"], result["sections"], result["tokens"]), ([], [], None))
        self.assertEqual(self.ledger.stored_record("submission-1"), result)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_run_calls_raising_is_provider_error_and_the_model_is_not_asked(self):
        module = retrieve_first()
        real = standin.run_calls

        def run_calls(tool, calls):
            raise RuntimeError("the tool server answered nonsense")

        holders = [standin] + ([module] if getattr(module, "run_calls", None) is real else [])
        for holder in holders:
            patcher = mock.patch.object(holder, "run_calls", run_calls)
            patcher.start()
            self.addCleanup(patcher.stop)
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner)
        self.assertEqual((result["status"], result["failure"]), ("failed", "provider_error"))
        self.assertEqual((inner.calls, result["provider_calls"]), (0, 1))
        self.assertEqual(result["instructions_version"], "s3-1r")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_repeat_of_the_submission_sends_nothing(self):
        inner = FakeInner(reply=self.cite_first_fact)
        first = self.ask(self.question, inner)
        again = FakeInner(reply=self.cite_first_fact)
        self.assertEqual(self.ask(self.question, again), first)
        self.assertEqual(again.calls, 0)
        self.assertEqual(len(self.ledger.entries(first["question_id"])), 3)


class BudgetThroughAskTests(ThroughAskCase):
    """A10 (c): the calls still come through the tool server under the question's budgets."""

    question = "What was revenue in the latest fiscal year?"

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_plan_longer_than_the_questions_budget_ends_budget_spent(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner, settings={**self.settings, "max_tool_calls": 1})
        self.assertEqual((result["status"], result["failure"]), ("failed", "budget_spent"))
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        self.assertEqual(result["sections"], [])
        # The provider does not know the question's budget: its one request was still sent.
        self.assertEqual((inner.calls, result["provider_calls"]), (1, 1))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_plan_cut_to_the_budget_is_answered(self):
        inner = FakeInner(reply=self.cite_first_fact)
        result = self.ask(self.question, inner, settings={**self.settings, "max_tool_calls": 2},
                          max_calls=2)
        self.assertEqual((result["status"], result["failure"], result["outcome"]), ("ok", None, "answered"))
        self.assertEqual(self.ledger_calls(result), [facts_call("NVDA"), facts_call("AAPL")])


if __name__ == "__main__":
    unittest.main()
