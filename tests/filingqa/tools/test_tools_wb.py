"""Whole-build additions for filingqa/tools.py: design section 9.2 as ruled on in 9.8 and 9.12,
tools side (review 08, finding 2).

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until 9.2, 9.8 and 9.12 are built.
"""
import inspect
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts, search, store, tools  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing  # noqa: E402

AAPL = "0000000001-26-000001"
FACT_ARGS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
SEARCH_ARGS = {"query": "alpha", "tickers": ["NVDA"]}
BASES = (("get_facts", FACT_ARGS), ("search_text", SEARCH_ARGS))
ELLIPSIS = "…"

# Each breaks ^[A-Z][A-Z0-9.-]{0,11}$ in one way.
MALFORMED_TICKERS = [
    ("empty", ""),
    ("13 characters", "ABCDEFGHIJKLM"),
    ("13 characters with every allowed class", "A.-0123456789"),
    ("lower case", "nvda"),
    ("lower case first letter", "nVDA"),
    ("lower case later letter", "NVDa"),
    ("leading digit", "1NVDA"),
    ("leading dot", ".NVDA"),
    ("leading hyphen", "-NVDA"),
    ("embedded space", "NV DA"),
    ("leading space", " NVDA"),
    ("trailing space", "NVDA "),
    ("single quote", "NV'DA"),
    ("double quote", 'NV"DA'),
    ("underscore", "NV_DA"),
    ("slash", "NV/DA"),
    ("tab", "NV\tDA"),
    ("embedded newline", "NV\nDA"),
    ("non-ASCII upper-case letter", "NVDÉ"),
    ("non-ASCII first letter", "ÉNVD"),
    ("full-width letters", "ＮＶＤＡ"),
    ("non-ASCII digit", "A١"),
    ("100,000 characters", "A" * 100_000),
]
WELL_FORMED_TICKERS = ["A", "NVDA", "BRK.B", "BF-B", "A1", "A-", "ABCDEFGHIJKL", "A.-012345678", "Z99999999999"]
UNKNOWN_12 = "ZZZZZZZZZZZZ"


def varied(length, alphabet):
    """A string whose prefixes of 60 and 61 code points differ visibly from any shorter cut."""
    return "".join(alphabet[(index * 7 + index // len(alphabet)) % len(alphabet)] for index in range(length))


ASCII_NAME = "abcdefghijklmnopqrstuvwxyz_0123456789"
MIXED_NAME = "aé漢🙂жbñ_ü9"

# How much of a long value's start counts as "the value is echoed" when a message may leave it out.
ECHO_SIGN = 8

# Characters that repr() or an escaping formatter would change, and an ellipsis of the value's own.
RAW_SHORT = [
    ("backslash", "a\\b"),
    ("single quote", "it's"),
    ("double quote", 'say "x"'),
    ("both quotes", "a'b\"c"),
    ("tab", "tab\there"),
    ("newline", "line\nbreak"),
    ("carriage return", "cr\rhere"),
    ("ellipsis inside", "dots…inside"),
    ("ellipsis at the end", "dots…"),
    ("60 with every kind", "a\\b'c\"d\te\nf…g" + varied(47, ASCII_NAME)),
]
RAW_LONG = [
    ("61 with every kind", "a\\b'c\"d\te\nf…g" + varied(48, ASCII_NAME)),
    ("64 with every kind", "a\\b'c\"d\te\nf…g" + varied(51, MIXED_NAME)),
    ("64 with a newline at 59", varied(58, ASCII_NAME) + "\n\\" + varied(4, ASCII_NAME)),
]


class WbCase(unittest.TestCase):
    """One store built per class; each test works on its own copy of the file."""

    @classmethod
    def setUpClass(cls):
        cls._folder = tempfile.TemporaryDirectory()
        folder = Path(cls._folder.name)
        specs = [make_filing(ACC1, prose_text="alpha growth story", hidden=False),
                 make_filing(AAPL, ticker="AAPL", registrant="Apple Inc.",
                             prose_text="alpha orchard story", hidden=False)]
        corpus = make_corpus(folder, specs)
        cls._built = folder / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, cls._built, [spec["accession"] for spec in specs])
        db = sqlite3.connect(cls._built)
        try:
            search.build_passages(db)
            db.commit()
        finally:
            db.close()

    @classmethod
    def tearDownClass(cls):
        cls._folder.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.sqlite"
        shutil.copyfile(self._built, self.path)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.scope = tools.Scope(("NVDA",), ("10-K",))

    def validate_error(self, tool, arguments):
        with self.assertRaises(tools.ToolError) as caught:
            tools.validate(tool, arguments)
        return caught.exception

    def call_error(self, tool, arguments, **options):
        with self.assertRaises(tools.ToolError) as caught:
            tools.call(self.db, self.scope, tool, arguments, "wb-error", **options)
        return caught.exception

    def refused_without_a_query(self, tool, arguments, code="bad_arguments", **options):
        """tools.call raises `code` and the connection runs no SQL statement at all."""
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            error = self.call_error(tool, arguments, **options)
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual(error.code, code)
        self.assertEqual(statements, [])
        return error

    def check(self, condition, what, error):
        # Failure text stays short even when the argument was 100,000 characters long.
        shown = error.message if len(error.message) <= 240 else error.message[:240] + " [and more]"
        self.assertTrue(condition, f"{what}; message of {len(error.message)} code points: {shown!r}")

    def assert_within_200(self, error):
        # The bound is on `message` (9.2); the design says nothing about str(error). A message is
        # never empty, as the frozen suite already requires of every code it raises.
        self.assertIsInstance(error.message, str)
        self.assertTrue(error.message)
        self.check(len(error.message) <= 200, "the message is longer than 200 code points", error)

    def assert_bounded(self, error, *values):
        """9.2 and 9.8 for a message that may leave the value out: it is at most 200 code points,
        and a long value, if any of its start is echoed, appears as exactly its first 60 code
        points followed by the ellipsis."""
        self.assert_within_200(error)
        for value in values:
            if len(value) > 60:
                self.assertNotEqual(value[60], ELLIPSIS, "the test value must not have an ellipsis at 60")
                self.check(value[:61] not in error.message, "more than 60 code points of a value are echoed", error)
                if value[:ECHO_SIGN] in error.message:
                    self.check(value[:60] + ELLIPSIS in error.message,
                               "a long value is echoed, but not as its first 60 code points and an ellipsis",
                               error)

    def assert_echo_cut(self, error, value):
        """The value's own characters are echoed raw, so an ellipsis inside its first 60 code
        points stays; exactly one more follows the cut."""
        self.assertGreater(len(value), 60)
        self.assertNotEqual(value[60], ELLIPSIS, "the test value must not have an ellipsis at 60")
        self.check(value[:60] + ELLIPSIS in error.message,
                   "the value's first 60 code points followed by the ellipsis are not in the message", error)
        self.check(value[:61] not in error.message, "more than 60 code points of the value are echoed", error)
        self.check(value[:60] + ELLIPSIS * 2 not in error.message,
                   "more than one ellipsis follows the cut value", error)
        self.assert_within_200(error)

    def assert_echo_whole(self, error, value):
        self.assertLessEqual(len(value), 60)
        self.check(value in error.message, f"the value {value!r} is not echoed whole", error)
        self.check(value + ELLIPSIS not in error.message, "an ellipsis follows a value that was not cut", error)
        self.assert_within_200(error)


class TickerBoundTests(WbCase):
    def test_validate_rejects_every_malformed_ticker_for_both_tools(self):
        for tool, base in BASES:
            for name, ticker in MALFORMED_TICKERS:
                with self.subTest(tool=tool, case=name):
                    error = self.validate_error(tool, dict(base, tickers=[ticker]))
                    self.assertEqual(error.code, "bad_arguments")
                    self.assert_bounded(error, ticker)

    def test_validate_rejects_a_ticker_with_a_trailing_newline(self):
        # Python's `$` also matches before a final newline; the bound is on the whole string.
        for tool, base in BASES:
            for ticker in ("NVDA\n", "A\n", "ABCDEFGHIJK\n"):
                with self.subTest(tool=tool, ticker=ticker):
                    error = self.validate_error(tool, dict(base, tickers=[ticker]))
                    self.assertEqual(error.code, "bad_arguments")

    def test_validate_accepts_tickers_on_the_allowed_side_of_each_boundary(self):
        # DELIBERATE PIN: these match the pattern (1 and 12 characters, dot, hyphen, digits after
        # the first letter); the new bound must not refuse them or change what validate returns.
        for ticker in WELL_FORMED_TICKERS:
            with self.subTest(ticker=ticker):
                self.assertEqual(tools.validate("get_facts", dict(FACT_ARGS, tickers=[ticker])),
                                 {"tickers": [ticker], "metric": "revenue", "span": "year", "period_end": None})
                self.assertEqual(tools.validate("search_text", dict(SEARCH_ARGS, tickers=[ticker])),
                                 {"query": "alpha", "tickers": [ticker], "k": 5})

    def test_the_bound_applies_to_every_ticker_in_the_list(self):
        for tool, base in BASES:
            for name, bad in (("13 characters", "ABCDEFGHIJKLM"), ("lower case", "nvda"), ("empty", "")):
                for position in (0, 1, 10, 19):
                    tickers = ["NVDA"] * 20
                    tickers[position] = bad
                    with self.subTest(tool=tool, case=name, position=position):
                        self.assertEqual(self.validate_error(tool, dict(base, tickers=tickers)).code,
                                         "bad_arguments")
                        self.refused_without_a_query(tool, dict(base, tickers=tickers))
            with self.subTest(tool=tool, case="second of two"):
                self.assertEqual(self.validate_error(tool, dict(base, tickers=["NVDA", "NV DA"])).code,
                                 "bad_arguments")

    def test_a_malformed_ticker_is_refused_by_call_before_any_query_runs(self):
        for tool, base in BASES:
            for name, ticker in MALFORMED_TICKERS:
                with self.subTest(tool=tool, case=name):
                    error = self.refused_without_a_query(tool, dict(base, tickers=[ticker]))
                    self.assert_bounded(error, ticker)

    def test_a_well_formed_ticker_absent_from_the_store_is_still_unknown_ticker(self):
        # DELIBERATE PIN: a ticker inside the bound that has no filing stays unknown_ticker and is
        # named whole; the bound must not turn it into bad_arguments.
        for tool, base in BASES:
            for ticker in ("A", UNKNOWN_12, "BRK.B", "A.-012345678"):
                with self.subTest(tool=tool, ticker=ticker):
                    error = self.call_error(tool, dict(base, tickers=["NVDA", ticker]))
                    self.assertEqual(error.code, "unknown_ticker")
                    self.assert_echo_whole(error, ticker)


class MetricAndQueryBoundTests(WbCase):
    def test_an_empty_metric_passes_validation_and_is_unknown_metric(self):
        # DELIBERATE PIN: 9.8 corrects 9.2. An empty metric is not a bounds violation; it passes
        # validate and is unknown_metric, as the frozen suite requires.
        self.assertEqual(tools.validate("get_facts", dict(FACT_ARGS, metric="")),
                         {"tickers": ["NVDA"], "metric": "", "span": "year", "period_end": None})
        for span, period_end in (("year", None), ("quarter", None), ("year", "2026-01-25")):
            with self.subTest(span=span, period_end=period_end):
                error = self.call_error("get_facts", dict(FACT_ARGS, metric="", span=span, period_end=period_end))
                self.assertEqual(error.code, "unknown_metric")
                self.assert_within_200(error)

    def test_a_metric_of_65_code_points_or_more_is_bad_arguments(self):
        for name, metric in (("65 ASCII", "m" * 65), ("65 varied", varied(65, ASCII_NAME)),
                             ("65 two-byte", "é" * 65), ("65 astral", "🙂" * 65),
                             ("66", "m" * 66), ("200", varied(200, ASCII_NAME)),
                             ("100,000", varied(100_000, ASCII_NAME)),
                             ("100,000 mixed", varied(100_000, MIXED_NAME))):
            with self.subTest(case=name):
                error = self.validate_error("get_facts", dict(FACT_ARGS, metric=metric))
                self.assertEqual(error.code, "bad_arguments")
                self.assert_bounded(error, metric)
                error = self.refused_without_a_query("get_facts", dict(FACT_ARGS, metric=metric))
                self.assert_bounded(error, metric)

    def test_a_metric_of_up_to_64_code_points_passes_validation(self):
        # DELIBERATE PIN: the allowed side of the metric bound (9.8: at most 64, empty included).
        # Length is counted in code points, so 64 astral characters (128 UTF-16 units, 256 bytes)
        # are inside it; an unlisted metric inside the bound stays unknown_metric.
        for name, metric in (("empty", ""), ("1", "x"), ("64 ASCII", "m" * 64), ("64 two-byte", "é" * 64),
                             ("64 astral", "🙂" * 64), ("known", "revenue")):
            with self.subTest(case=name):
                self.assertEqual(tools.validate("get_facts", dict(FACT_ARGS, metric=metric)),
                                 {"tickers": ["NVDA"], "metric": metric, "span": "year", "period_end": None})
                if metric != "revenue":
                    self.assertEqual(self.call_error("get_facts", dict(FACT_ARGS, metric=metric)).code,
                                     "unknown_metric")

    def test_query_stays_1_to_200_code_points(self):
        # DELIBERATE PIN: 9.2 says the query bound is "as now".
        for query in ("", "x" * 201, "é" * 201, "x" * 100_000):
            with self.subTest(refused=len(query)):
                error = self.validate_error("search_text", dict(SEARCH_ARGS, query=query))
                self.assertEqual(error.code, "bad_arguments")
                self.assert_bounded(error, query)
                self.refused_without_a_query("search_text", dict(SEARCH_ARGS, query=query))
        for query in ("x", "x" * 200, "🙂" * 200):
            with self.subTest(accepted=len(query)):
                self.assertEqual(tools.validate("search_text", dict(SEARCH_ARGS, query=query)),
                                 {"query": query, "tickers": ["NVDA"], "k": 5})


class MessageBoundTests(WbCase):
    def test_an_unknown_tool_name_longer_than_60_is_cut_to_60_and_an_ellipsis(self):
        for name, tool in (("61 ASCII", varied(61, ASCII_NAME)), ("61 mixed", varied(61, MIXED_NAME)),
                           ("61 astral", "🙂" * 60 + "é"), ("62 ASCII", varied(62, ASCII_NAME)),
                           ("200 ASCII", varied(200, ASCII_NAME)),
                           ("500 ASCII", varied(500, ASCII_NAME)), ("500 mixed", varied(500, MIXED_NAME)),
                           ("100,000 ASCII", varied(100_000, ASCII_NAME)),
                           ("100,000 mixed", varied(100_000, MIXED_NAME))):
            with self.subTest(case=name, through="validate"):
                error = self.validate_error(tool, {})
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_cut(error, tool)
            with self.subTest(case=name, through="call"):
                error = self.call_error(tool, dict(FACT_ARGS))
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_cut(error, tool)

    def test_an_unknown_tool_name_of_60_or_fewer_is_echoed_whole(self):
        # DELIBERATE PIN: nothing is cut from a value of 60 code points or fewer, so no ellipsis
        # is added. Guards the boundary from the short side (a cut at 59, or an ellipsis always).
        for name, tool in (("60 ASCII", varied(60, ASCII_NAME)), ("60 mixed", varied(60, MIXED_NAME)),
                           ("60 astral", "🙂" * 60), ("59 ASCII", varied(59, ASCII_NAME)),
                           ("short", "read_passage")):
            with self.subTest(case=name):
                error = self.call_error(tool, dict(FACT_ARGS))
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_whole(error, tool)

    def test_an_unknown_metric_of_61_to_64_is_cut_to_60_and_an_ellipsis(self):
        for name, metric in (("61 ASCII", varied(61, ASCII_NAME)), ("61 mixed", varied(61, MIXED_NAME)),
                             ("61 astral", "🙂" * 60 + "é"), ("64 ASCII", varied(64, ASCII_NAME)),
                             ("64 mixed", varied(64, MIXED_NAME))):
            with self.subTest(case=name):
                error = self.call_error("get_facts", dict(FACT_ARGS, metric=metric))
                self.assertEqual(error.code, "unknown_metric")
                self.assert_echo_cut(error, metric)

    def test_an_unknown_metric_of_60_or_fewer_is_echoed_whole(self):
        # DELIBERATE PIN: as for the tool name, the short side of the 60 boundary.
        for name, metric in (("60 ASCII", varied(60, ASCII_NAME)), ("60 mixed", varied(60, MIXED_NAME)),
                             ("60 astral", "🙂" * 60), ("short", "gross_margin")):
            with self.subTest(case=name):
                error = self.call_error("get_facts", dict(FACT_ARGS, metric=metric))
                self.assertEqual(error.code, "unknown_metric")
                self.assert_echo_whole(error, metric)

    def test_an_echoed_value_is_raw_not_escaped(self):
        # 9.8: the value is echoed raw. Quotes, a backslash, a tab and a newline reach the message
        # as they are, and an ellipsis of the value's own is kept beside the one the cut adds.
        for name, value in RAW_SHORT:
            with self.subTest(case=name, echoed="tool", through="validate"):
                error = self.validate_error(value, {})
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_whole(error, value)
            with self.subTest(case=name, echoed="tool", through="call"):
                error = self.call_error(value, dict(FACT_ARGS))
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_whole(error, value)
            with self.subTest(case=name, echoed="metric"):
                error = self.call_error("get_facts", dict(FACT_ARGS, metric=value))
                self.assertEqual(error.code, "unknown_metric")
                self.assert_echo_whole(error, value)
        for name, value in RAW_LONG:
            with self.subTest(case=name, echoed="tool", through="validate"):
                error = self.validate_error(value, {})
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_cut(error, value)
            with self.subTest(case=name, echoed="tool", through="call"):
                error = self.call_error(value, dict(FACT_ARGS))
                self.assertEqual(error.code, "unknown_tool")
                self.assert_echo_cut(error, value)
            with self.subTest(case=name, echoed="metric"):
                error = self.call_error("get_facts", dict(FACT_ARGS, metric=value))
                self.assertEqual(error.code, "unknown_metric")
                self.assert_echo_cut(error, value)

    def test_ticker_errors_inside_the_bound_stay_within_200_code_points(self):
        # DELIBERATE PIN: 20 unknown tickers of the longest allowed length give a message inside
        # the bound that names the first of them whole (9.12: the first unknown ticker in the
        # order given; the design does not say how many more, so a list cut by ToolError's own
        # backstop is allowed). The one out-of-scope ticker is named whole.
        twenty = [f"ZZZZZZZZZZ{index:02d}" for index in range(20)]
        for tool, base in BASES:
            with self.subTest(tool=tool):
                error = self.call_error(tool, dict(base, tickers=twenty))
                self.assertEqual(error.code, "unknown_ticker")
                self.assert_within_200(error)
                self.check(twenty[0] in error.message, "the first unknown ticker is not named whole", error)
                # First in the order given, not in sorted order, and not the first of the list
                # when that one is known.
                for tickers, first in ((["NVDA", "ZZZB", "ZZZA", "AAPL"], "ZZZB"),
                                       (["AAPL", "NVDA", UNKNOWN_12, "A"], UNKNOWN_12),
                                       (["ZZ9", "ZZ1", "NVDA"], "ZZ9")):
                    error = self.call_error(tool, dict(base, tickers=tickers))
                    self.assertEqual(error.code, "unknown_ticker")
                    self.assert_echo_whole(error, first)
                error = self.call_error(tool, dict(base, tickers=["NVDA", "AAPL"]))
                self.assertEqual(error.code, "out_of_scope")
                self.assert_echo_whole(error, "AAPL")

    def test_no_argument_however_large_makes_a_message_longer_than_200(self):
        huge = varied(100_000, MIXED_NAME)
        cases = [
            ("metric", "get_facts", dict(FACT_ARGS, metric=huge), "bad_arguments"),
            ("ticker", "get_facts", dict(FACT_ARGS, tickers=[huge]), "bad_arguments"),
            ("ticker upper case", "get_facts", dict(FACT_ARGS, tickers=["A" * 100_000]), "bad_arguments"),
            ("ticker in search", "search_text", dict(SEARCH_ARGS, tickers=["NVDA", huge]), "bad_arguments"),
            ("twenty tickers", "search_text", dict(SEARCH_ARGS, tickers=[huge] * 20), "bad_arguments"),
            ("tool", huge, dict(FACT_ARGS), "unknown_tool"),
        ]
        for name, tool, arguments, code in cases:
            with self.subTest(case=name):
                error = self.call_error(tool, arguments)
                self.assertEqual(error.code, code)
                self.assert_bounded(error, huge, "A" * 100_000)

    def test_large_arguments_refused_today_already_have_short_messages(self):
        # DELIBERATE PIN: the refusals that exist today (span, period_end, query, an extra key,
        # a non-dict) do not echo and stay inside the bound.
        huge = varied(100_000, MIXED_NAME)
        cases = [
            ("span", "get_facts", dict(FACT_ARGS, span=huge)),
            ("period_end", "get_facts", dict(FACT_ARGS, period_end=huge)),
            ("query", "search_text", dict(SEARCH_ARGS, query=huge)),
            ("extra key", "get_facts", {**FACT_ARGS, huge: 1}),
            ("not a dict", "get_facts", huge),
        ]
        for name, tool, arguments in cases:
            with self.subTest(case=name):
                error = self.refused_without_a_query(tool, arguments)
                self.assert_bounded(error, huge)


class ToolErrorBoundTests(unittest.TestCase):
    """9.8 and 9.12: ToolError cuts its own message, whoever raises it, to its first 199 code
    points and an ellipsis."""

    def test_tool_error_cuts_a_message_longer_than_200_code_points(self):
        for name, message in (("201 ASCII", varied(201, ASCII_NAME)), ("201 mixed", varied(201, MIXED_NAME)),
                              ("201 astral", "🙂" * 201), ("1,000", varied(1000, ASCII_NAME)),
                              ("100,000 mixed", varied(100_000, MIXED_NAME))):
            for code in ("bad_arguments", "timeout", "a_code_of_the_caller"):
                with self.subTest(case=name, code=code):
                    error = tools.ToolError(code, message)
                    self.assertEqual(error.code, code)
                    self.assertIsInstance(error.message, str)
                    self.assertEqual(len(error.message), 200)
                    # 9.12: the first 199 code points and one ellipsis, so a cut message is
                    # visibly cut. (Compared in two steps so a failure does not print 100,000.)
                    self.assertTrue(error.message.startswith(message[:199]),
                                    f"the cut message does not start as the caller's did: {error.message[:80]!r}")
                    self.assertEqual(error.message[199:], ELLIPSIS)

    def test_tool_error_keeps_a_message_of_200_code_points_or_fewer_whole(self):
        # DELIBERATE PIN: the backstop counts code points and changes nothing inside the bound.
        for name, message in (("1", "x"), ("199", varied(199, ASCII_NAME)), ("200 ASCII", varied(200, ASCII_NAME)),
                              ("200 mixed", varied(200, MIXED_NAME)), ("200 astral", "🙂" * 200),
                              ("200 ending in an ellipsis", varied(199, ASCII_NAME) + ELLIPSIS)):
            with self.subTest(case=name):
                error = tools.ToolError("bad_arguments", message)
                self.assertEqual((error.code, error.message), ("bad_arguments", message))
                self.assertIsInstance(error, Exception)


class ErrorOrderTests(WbCase):
    def test_the_new_bounds_are_bad_arguments_ahead_of_every_later_code(self):
        # Each call also carries a fault that a later code of 3.6 would report.
        cases = [
            ("long ticker before unknown ticker, scope and metric", "get_facts",
             {"tickers": ["AAPL", "MISSING", "ABCDEFGHIJKLM"], "metric": "absent", "span": "year"}),
            ("lower-case ticker before unknown ticker", "search_text",
             {"query": "alpha", "tickers": ["MISSING", "nvda"]}),
            ("long metric before unknown ticker", "get_facts",
             {"tickers": ["AAPL", "MISSING"], "metric": "m" * 65, "span": "year"}),
            ("long metric before out of scope", "get_facts",
             {"tickers": ["AAPL"], "metric": "m" * 65, "span": "year"}),
            ("malformed ticker before an empty metric", "get_facts",
             {"tickers": ["nvda"], "metric": "", "span": "year"}),
            ("long metric before too small", "get_facts",
             {"tickers": ["NVDA"], "metric": "m" * 65, "span": "year"}),
            ("malformed ticker before too small", "search_text",
             {"query": "alpha", "tickers": ["NV DA"]}),
        ]
        for name, tool, arguments in cases:
            with self.subTest(case=name):
                self.refused_without_a_query(tool, arguments, max_chars=0)

    def test_validation_errors_are_never_a_timeout(self):
        # 9.8: validation comes before the time bound, so with no time at all an unknown tool is
        # still unknown_tool and a bad argument still bad_arguments, and no query is started.
        huge = varied(100_000, MIXED_NAME)
        bad = [
            ("malformed ticker", "get_facts", dict(FACT_ARGS, tickers=["nvda"])),
            ("ticker with a trailing newline", "search_text", dict(SEARCH_ARGS, tickers=["NVDA\n"])),
            ("13-character ticker", "search_text", dict(SEARCH_ARGS, tickers=["NVDA", "ABCDEFGHIJKLM"])),
            ("65-character metric", "get_facts", dict(FACT_ARGS, metric="m" * 65)),
            ("huge metric", "get_facts", dict(FACT_ARGS, metric=huge)),
            ("span outside the enum", "get_facts", dict(FACT_ARGS, span="month")),
            ("missing argument", "get_facts", {"tickers": ["NVDA"], "span": "year"}),
            ("extra argument", "search_text", dict(SEARCH_ARGS, forms=["10-K"])),
            ("empty query", "search_text", dict(SEARCH_ARGS, query="")),
            ("201-character query", "search_text", dict(SEARCH_ARGS, query="x" * 201)),
            ("k of zero", "search_text", dict(SEARCH_ARGS, k=0)),
            ("no tickers", "get_facts", dict(FACT_ARGS, tickers=[])),
            ("not a dict", "get_facts", "not a dict"),
        ]
        unknown = [
            ("valid arguments", "not_a_tool", dict(FACT_ARGS)),
            ("bad arguments", "not_a_tool", {"tickers": ["nvda"], "metric": "m" * 65}),
            ("not a dict", "read_passage", "not a dict"),
            ("huge name", huge, dict(SEARCH_ARGS)),
        ]
        for zero in (0, 0.0):
            for name, tool, arguments in bad:
                with self.subTest(case=name, max_seconds=zero):
                    self.refused_without_a_query(tool, arguments, max_seconds=zero)
                with self.subTest(case=name, max_seconds=zero, max_chars=0):
                    self.refused_without_a_query(tool, arguments, max_seconds=zero, max_chars=0)
            for name, tool, arguments in unknown:
                with self.subTest(unknown_tool=name, max_seconds=zero):
                    self.refused_without_a_query(tool, arguments, code="unknown_tool", max_seconds=zero)

    def test_too_small_is_decided_before_any_query_and_is_never_a_timeout(self):
        # 9.12: too_small needs no query. With no time at all (or less) and an allowance the
        # empty envelope does not fit, the call is too_small, not timeout, and runs no query.
        for tool, base in BASES:
            size = len(tools.payload("wb-error", tool, {"items": [], "left_out": None}).decode("utf-8"))
            for seconds in (0, 0.0, -1):
                for max_chars in (0, size - 1):
                    with self.subTest(tool=tool, max_seconds=seconds, max_chars=max_chars):
                        self.refused_without_a_query(tool, dict(base), code="too_small",
                                                     max_chars=max_chars, max_seconds=seconds)
                # The boundary: an allowance the empty envelope fits is not too small, so with
                # no time the call is a timeout.
                with self.subTest(tool=tool, max_seconds=seconds, max_chars=size):
                    self.refused_without_a_query(tool, dict(base), code="timeout",
                                                 max_chars=size, max_seconds=seconds)

    def test_unknown_tool_still_comes_first(self):
        # DELIBERATE PIN: 3.6 puts unknown_tool ahead of bad_arguments; out-of-bound arguments
        # do not change that.
        for arguments in ({"tickers": ["nvda"], "metric": "", "span": "year"},
                          {"tickers": ["A" * 13], "metric": "m" * 65}, "not a dict"):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.call_error("not_a_tool", arguments, max_chars=0).code, "unknown_tool")
                self.assertEqual(self.validate_error("not_a_tool", arguments).code, "unknown_tool")

    def test_the_order_of_3_6_is_unchanged_for_arguments_inside_the_bounds(self):
        # DELIBERATE PIN: with the longest allowed ticker and metric, the codes after
        # bad_arguments keep their order: unknown_ticker, out_of_scope, unknown_metric, too_small.
        absent = "m" * 64
        steps = [
            ("get_facts", {"tickers": ["MISSING", "AAPL"], "metric": absent, "span": "month"}, "bad_arguments"),
            ("get_facts", dict(FACT_ARGS, tickers=["AAPL", UNKNOWN_12], metric=absent), "unknown_ticker"),
            ("get_facts", dict(FACT_ARGS, tickers=["AAPL"], metric=absent), "out_of_scope"),
            ("get_facts", dict(FACT_ARGS, metric=absent), "unknown_metric"),
            ("get_facts", dict(FACT_ARGS), "too_small"),
            # 9.8: an empty metric takes its place as an unknown metric, after the ticker codes.
            ("get_facts", dict(FACT_ARGS, tickers=["AAPL", UNKNOWN_12], metric=""), "unknown_ticker"),
            ("get_facts", dict(FACT_ARGS, tickers=["AAPL"], metric=""), "out_of_scope"),
            ("get_facts", dict(FACT_ARGS, metric=""), "unknown_metric"),
            ("search_text", dict(SEARCH_ARGS, tickers=["AAPL", UNKNOWN_12]), "unknown_ticker"),
            ("search_text", dict(SEARCH_ARGS, tickers=["AAPL"]), "out_of_scope"),
            ("search_text", dict(SEARCH_ARGS), "too_small"),
        ]
        for tool, arguments, code in steps:
            with self.subTest(tool=tool, code=code, metric=arguments.get("metric")):
                self.assertEqual(self.call_error(tool, arguments, max_chars=0).code, code)

    def test_a_valid_call_returns_what_it_returned_before(self):
        # DELIBERATE PIN: the result of a valid call is the items of 3.4 and 3.5, uncut.
        fact_result = tools.call(self.db, self.scope, "get_facts", dict(FACT_ARGS), "wb-valid")
        self.assertEqual(fact_result, {
            "items": facts.get_facts(self.db, ["NVDA"], "revenue", "year", None, ("10-K",)),
            "left_out": None,
        })
        self.assertEqual(
            [{key: value for key, value in item.items() if key != "handle"} for item in fact_result["items"]],
            [{"kind": "evidence", "ticker": "NVDA", "metric": "revenue", "span": "year",
              "period_start": start, "period_end": end, "unit": "USD", "value": value,
              "tag": "us-gaap:Revenues", "rule": "first", "accession": ACC1, "filed": "2026-02-25",
              "restated_in": []}
             for start, end, value in (("2024-01-29", "2025-01-26", "100"), ("2025-01-27", "2026-01-25", "120"))])
        self.assertRegex(fact_result["items"][0]["handle"], r"\AF-[0-9a-f]{16}\Z")

        search_result = tools.call(self.db, self.scope, "search_text", dict(SEARCH_ARGS), "wb-valid")
        self.assertEqual(search_result, {
            "items": search.search_text(self.db, "alpha", ["NVDA"], ("10-K",), k=5),
            "left_out": None,
        })
        self.assertEqual([(item["kind"], item["text"], item["ticker"], item["accession"], item["handle"])
                          for item in search_result["items"]],
                         [("evidence", "alpha growth story", "NVDA", ACC1, f"S-{ACC1}/0@0-18")])


WATCHDOG_SECONDS = 8.0
RETURN_WITHIN_SECONDS = 4.0


class RecordingConnection(sqlite3.Connection):
    """Remembers every progress handler set on it; sqlite3 cannot read the current one back."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.handlers = []

    def set_progress_handler(self, *args, **kwargs):
        self.handlers.append(args[0] if args else kwargs.get("progress_handler"))
        return super().set_progress_handler(*args, **kwargs)


class TimeBoundTests(WbCase):
    def control(self):
        connection = sqlite3.connect(self.path)
        self.addCleanup(connection.close)
        return connection

    def gate(self, *tables, first="1"):
        """Put a gate in front of store tables: each becomes a view over itself whose every read
        first counts `wb_gate.rows` rows of a recursive query. 0 rows costs nothing, -1 never
        ends, so how long a tool's own query runs is set by data, not by machine speed."""
        control = self.control()
        control.executescript("CREATE TABLE wb_gate (rows INTEGER NOT NULL); INSERT INTO wb_gate VALUES (0);")
        for table in tables:
            control.executescript(f"""
                ALTER TABLE {table} RENAME TO wb_{table};
                CREATE VIEW {table} AS SELECT * FROM wb_{table} WHERE (
                    WITH RECURSIVE counter(x) AS (
                        SELECT {first} UNION ALL SELECT x + 1 FROM counter LIMIT (SELECT rows FROM wb_gate)
                    ) SELECT count(*) FROM counter
                ) >= 0;
            """)
        control.commit()

        def set_rows(rows):
            control.execute("UPDATE wb_gate SET rows = ?", (rows,))
            control.commit()
        return set_rows

    def held_gate(self, *tables):
        """A gate of 200,000 rows whose reads can also be held on the clock. hold(seconds, count)
        makes each of the next `count` statements that read a gated table last `seconds` longer:
        the statement waits, while it is running, inside an SQL function of the test's own, and
        then counts its rows, which is far more steps than any interrupt check waits for.

        This is the one place the file waits on the clock. A bound in seconds can only be told
        from another bound, or from a bound per query, by statements of a known length, and work
        measured in rows has no known length. The wait is to a deadline, so a slow machine makes
        a held statement longer and never shorter. Returns (hold, used): used() is how many
        statements have been held since the last hold()."""
        state = {"statement": 0, "held": set(), "seconds": 0.0, "left": 0}

        def began(_statement):
            state["statement"] += 1

        def wb_hold():
            if state["left"] > 0 and state["statement"] not in state["held"]:
                state["held"].add(state["statement"])
                state["left"] -= 1
                until = time.monotonic() + state["seconds"]
                waiting = threading.Event()
                while (remaining := until - time.monotonic()) > 0:
                    waiting.wait(remaining)
            return 1

        def hold(seconds, count):
            state.update(seconds=seconds, left=count, held=set())

        self.db.create_function("wb_hold", 0, wb_hold)
        self.db.set_trace_callback(began)
        self.addCleanup(self.db.set_trace_callback, None)
        self.gate(*tables, first="wb_hold()")(200_000)
        return hold, lambda: len(state["held"])

    def call_under_watch(self, tool, arguments, max_seconds, db=None, **options):
        """Run tools.call with the test's own watchdog, which interrupts the connection after
        WATCHDOG_SECONDS so that an implementation that never interrupts fails instead of hanging.
        Returns (the ToolError or None, the result or None, seconds taken)."""
        db = self.db if db is None else db
        fired = threading.Event()

        def stop():
            fired.set()
            db.interrupt()

        watchdog = threading.Timer(WATCHDOG_SECONDS, stop)
        watchdog.daemon = True
        error = result = None
        started = time.monotonic()
        watchdog.start()
        try:
            result = tools.call(db, self.scope, tool, arguments, "wb-timed", max_seconds=max_seconds,
                                **options)
        except tools.ToolError as caught:
            error = caught
        except sqlite3.Error:
            if not fired.is_set():
                raise
        finally:
            elapsed = time.monotonic() - started
            watchdog.cancel()
            watchdog.join()
        self.assertFalse(fired.is_set(), "tools.call did not interrupt its query; the test's watchdog "
                                         f"had to stop it after {WATCHDOG_SECONDS} seconds")
        return error, result, elapsed

    def assert_interrupted(self, tool, arguments, max_seconds=0.1, db=None):
        error, result, elapsed = self.call_under_watch(tool, arguments, max_seconds=max_seconds, db=db)
        self.assertIsNone(result)
        self.assertIsNotNone(error)
        self.assertEqual(error.code, "timeout")
        self.assert_bounded(error)
        self.assertLess(elapsed, RETURN_WITHIN_SECONDS)

    def test_max_seconds_is_a_parameter_of_call_with_default_five(self):
        parameters = inspect.signature(tools.call).parameters
        self.assertIn("max_seconds", parameters)
        default = parameters["max_seconds"].default
        self.assertIsInstance(default, float)
        self.assertEqual(default, 5.0)
        # The parameters of 3.6 keep their places and defaults.
        self.assertEqual(list(parameters)[:7],
                         ["db", "scope", "tool", "arguments", "call_id", "max_items", "max_chars"])
        self.assertEqual((parameters["max_items"].default, parameters["max_chars"].default), (10, 6000))

    def test_zero_seconds_times_out_at_once_for_both_tools(self):
        for tool, base in BASES:
            before = tools.call(self.db, self.scope, tool, dict(base), "wb-zero")
            for zero in (0, 0.0):
                with self.subTest(tool=tool, max_seconds=zero):
                    error = self.call_error(tool, dict(base), max_seconds=zero)
                    self.assertEqual(error.code, "timeout")
                    self.assert_bounded(error)
            with self.subTest(tool=tool, after="timeout"):
                self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-zero"), before)

    def test_a_negative_max_seconds_is_treated_as_zero(self):
        # 9.12. It times out at once, does not wait for a query that never ends, and validation
        # still comes first.
        before = {tool: tools.call(self.db, self.scope, tool, dict(base), "wb-before") for tool, base in BASES}
        negatives = (-1, -0.001, -3600.0)
        for tool, base in BASES:
            for negative in negatives:
                with self.subTest(tool=tool, max_seconds=negative):
                    error = self.refused_without_a_query(tool, dict(base), code="timeout",
                                                         max_seconds=negative)
                    self.assert_bounded(error)
                    self.refused_without_a_query(tool, dict(base, tickers=["nvda"]), max_seconds=negative)
                    self.refused_without_a_query("not_a_tool", dict(base), code="unknown_tool",
                                                 max_seconds=negative)
        set_rows = self.gate("filing", "fact", "passage")
        for tool, base in BASES:
            for negative in negatives:
                with self.subTest(tool=tool, max_seconds=negative, query="never ends"):
                    set_rows(-1)
                    self.assert_interrupted(tool, dict(base), max_seconds=negative)
                    set_rows(0)
                    self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-before"),
                                     before[tool])

    def test_a_timeout_never_hides_too_small_even_when_a_query_is_interrupted(self):
        # 9.12: too_small is never pre-empted by timeout. The allowance fits no envelope and
        # the first query never ends: the call still stops inside its bound, and what it
        # reports is too_small.
        before = {tool: tools.call(self.db, self.scope, tool, dict(base), "wb-before") for tool, base in BASES}
        set_rows = self.gate("filing", "fact", "passage")
        for tool, base in BASES:
            with self.subTest(tool=tool):
                set_rows(-1)
                error, result, elapsed = self.call_under_watch(tool, dict(base), max_seconds=0.1, max_chars=0)
                set_rows(0)
                self.assertIsNone(result)
                self.assertIsNotNone(error)
                self.assertEqual(error.code, "too_small")
                self.assertLess(elapsed, RETURN_WITHIN_SECONDS)
                self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-before"), before[tool])

    def test_a_call_whose_last_query_finished_is_a_result_though_the_deadline_passed(self):
        # 9.12: the bound interrupts queries; it does not discard results. Every query of the
        # call has finished by the time its result is sized with tools.payload; that step is
        # made to outlast the bound (a wait to a deadline, as in held_gate). A call that looks
        # at the clock once more before returning would raise timeout here.
        real_payload = tools.payload
        for tool, base in BASES:
            with self.subTest(tool=tool):
                expected = tools.call(self.db, self.scope, tool, dict(base), "wb-timed")
                self.assertTrue(expected["items"])
                waited = []

                def slow_payload(call_id, tool_name, result):
                    if result["items"] and not waited:
                        waited.append(tool_name)
                        until = time.monotonic() + 0.6
                        waiting = threading.Event()
                        while (remaining := until - time.monotonic()) > 0:
                            waiting.wait(remaining)
                    return real_payload(call_id, tool_name, result)

                with mock.patch.object(tools, "payload", slow_payload):
                    error, result, elapsed = self.call_under_watch(tool, dict(base), max_seconds=0.2)
                self.assertEqual(waited, [tool], "this test needs tools.call to size its result with tools.payload")
                self.assertGreater(elapsed, 0.2)
                self.assertIsNone(error, "a finished result was discarded because the deadline had passed")
                self.assertEqual(result, expected)

    def test_zero_seconds_does_not_wait_for_a_query_that_never_ends(self):
        # "At once": an implementation that runs its queries and only then reports the timeout
        # would never return here.
        before = {tool: tools.call(self.db, self.scope, tool, dict(base), "wb-before") for tool, base in BASES}
        set_rows = self.gate("filing", "fact", "passage")
        for tool, base in BASES:
            for zero in (0, 0.0):
                with self.subTest(tool=tool, max_seconds=zero):
                    set_rows(-1)
                    self.assert_interrupted(tool, dict(base), max_seconds=zero)
                    set_rows(0)
                    self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-before"),
                                     before[tool])

    def test_max_seconds_bounds_the_whole_call_not_each_query(self):
        # 9.8: one bound from the first query to the last. Two statements of the call each last
        # 0.3 seconds, inside a bound of 0.5 that the two together pass.
        before = {tool: tools.call(self.db, self.scope, tool, dict(base), "wb-timed") for tool, base in BASES}
        hold, used = self.held_gate("filing", "fact", "passage")
        for tool, base in BASES:
            with self.subTest(tool=tool):
                hold(0.3, 2)
                error, result, _ = self.call_under_watch(tool, dict(base), max_seconds=0.5)
                self.assertEqual(used(), 2, "this test needs a call that reads the store in two statements")
                hold(0, 0)
                self.assertIsNone(result, "each query was given the whole bound to itself")
                self.assertIsNotNone(error)
                self.assertEqual(error.code, "timeout")
                self.assert_bounded(error)
                self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-timed"), before[tool])

    def test_the_whole_call_test_holds_two_statements_of_each_tool(self):
        # DELIBERATE PIN: what the test above stands on. A call reads the store in at least two
        # statements, so two can be held; a call made of one statement would need another test.
        expected = {tool: tools.call(self.db, self.scope, tool, dict(base), "wb-held") for tool, base in BASES}
        hold, used = self.held_gate("filing", "fact", "passage")
        for tool, base in BASES:
            with self.subTest(tool=tool):
                hold(0.01, 2)
                self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-held"), expected[tool])
                self.assertEqual(used(), 2)

    def test_the_bound_is_the_number_of_seconds_asked_for(self):
        # The same call, made 0.4 seconds long, is past a bound of 0.2; made 1.2 seconds long it
        # is inside a bound of 600. A bound rounded up to a second, or fixed whatever is asked,
        # gets one of the two wrong.
        expected = tools.call(self.db, self.scope, "get_facts", dict(FACT_ARGS), "wb-timed")
        hold, used = self.held_gate("filing", "fact")
        with self.subTest(lasts=0.4, max_seconds=0.2):
            hold(0.4, 1)
            error, result, _ = self.call_under_watch("get_facts", dict(FACT_ARGS), max_seconds=0.2)
            self.assertEqual(used(), 1)
            self.assertIsNone(result, "a call of 0.4 seconds finished under a bound of 0.2")
            self.assertIsNotNone(error)
            self.assertEqual(error.code, "timeout")
        with self.subTest(lasts=1.2, max_seconds=600.0):
            hold(1.2, 1)
            error, result, _ = self.call_under_watch("get_facts", dict(FACT_ARGS), max_seconds=600.0)
            self.assertEqual(used(), 1)
            self.assertIsNone(error, "a call of 1.2 seconds was stopped under a bound of 600")
            self.assertEqual(result, expected)

    def test_a_normal_call_does_not_time_out_under_the_default_or_a_larger_bound(self):
        for tool, base in BASES:
            with self.subTest(tool=tool):
                default = tools.call(self.db, self.scope, tool, dict(base), "wb-normal")
                self.assertTrue(default["items"])
                self.assertIsNone(default["left_out"])
                for bound in (5.0, 5, 600.0):
                    self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-normal",
                                                max_seconds=bound), default)

    def test_a_long_ticker_lookup_is_interrupted_and_the_connection_stays_usable(self):
        before = {tool: tools.call(self.db, self.scope, tool, dict(base), "wb-before") for tool, base in BASES}
        set_rows = self.gate("filing")
        for tool, base in BASES:
            with self.subTest(tool=tool):
                set_rows(-1)
                self.assert_interrupted(tool, dict(base))
                set_rows(0)
                self.assertEqual(tools.call(self.db, self.scope, tool, dict(base), "wb-before"), before[tool])

    def test_a_long_fact_query_is_interrupted_and_the_connection_stays_usable(self):
        before = tools.call(self.db, self.scope, "get_facts", dict(FACT_ARGS), "wb-before")
        set_rows = self.gate("fact")
        set_rows(-1)
        self.assert_interrupted("get_facts", dict(FACT_ARGS))
        self.assert_interrupted("get_facts", dict(FACT_ARGS, period_end="2026-01-25"))
        set_rows(0)
        self.assertEqual(tools.call(self.db, self.scope, "get_facts", dict(FACT_ARGS), "wb-before"), before)

    def test_a_long_search_query_is_interrupted_and_the_connection_stays_usable(self):
        before = tools.call(self.db, self.scope, "search_text", dict(SEARCH_ARGS), "wb-before")
        set_rows = self.gate("passage")
        set_rows(-1)
        self.assert_interrupted("search_text", dict(SEARCH_ARGS))
        set_rows(0)
        self.assertEqual(tools.call(self.db, self.scope, "search_text", dict(SEARCH_ARGS), "wb-before"), before)

    def test_after_a_timeout_the_connection_runs_an_ordinary_long_query(self):
        # Nothing that stops queries is left on the connection once the call has returned.
        self.gate("fact")(-1)
        self.assert_interrupted("get_facts", dict(FACT_ARGS))
        counted = self.db.execute(
            "WITH RECURSIVE counter(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM counter LIMIT 200000) "
            "SELECT count(*) FROM counter").fetchone()
        self.assertEqual(counted, (200_000,))

    def test_after_a_timeout_no_progress_handler_is_left_on_the_connection(self):
        # 9.8 and 9.12: "no handler left". A handler left in place that merely answers "go on" would pass
        # the test above, so the connection here records what is set on it. An implementation
        # that interrupts by other means sets none, which is as good.
        self.gate("filing", "fact", "passage")(-1)
        for tool, base in BASES:
            for bound in (0.1, 0):
                with self.subTest(tool=tool, max_seconds=bound):
                    db = sqlite3.connect(self.path, factory=RecordingConnection)
                    self.addCleanup(db.close)
                    self.assert_interrupted(tool, dict(base), max_seconds=bound, db=db)
                    self.assertTrue(not db.handlers or db.handlers[-1] is None,
                                    "the last progress handler set on the connection was not removed")

    def test_no_progress_handler_is_left_on_the_connection_after_any_call(self):
        # DELIBERATE PIN: 9.12 widens "no handler left" from a timeout to every outcome. No
        # handler is set today, so none is left; a call that sets one must remove it whether
        # it returns a result or raises any code of 3.6. (The timeout is in the test above.)
        outcomes = [
            ("result", "get_facts", dict(FACT_ARGS), {}, None),
            ("result", "search_text", dict(SEARCH_ARGS), {}, None),
            ("cut result", "get_facts", dict(FACT_ARGS), {"max_items": 1}, None),
            ("unknown tool", "not_a_tool", dict(FACT_ARGS), {}, "unknown_tool"),
            ("bad arguments", "get_facts", dict(FACT_ARGS, span="month"), {}, "bad_arguments"),
            ("unknown ticker", "search_text", dict(SEARCH_ARGS, tickers=[UNKNOWN_12]), {}, "unknown_ticker"),
            ("out of scope", "get_facts", dict(FACT_ARGS, tickers=["AAPL"]), {}, "out_of_scope"),
            ("unknown metric", "get_facts", dict(FACT_ARGS, metric="absent"), {}, "unknown_metric"),
            ("too small", "search_text", dict(SEARCH_ARGS), {"max_chars": 0}, "too_small"),
        ]
        for name, tool, arguments, options, code in outcomes:
            with self.subTest(outcome=name, tool=tool):
                db = sqlite3.connect(self.path, factory=RecordingConnection)
                self.addCleanup(db.close)
                if code is None:
                    result = tools.call(db, self.scope, tool, arguments, "wb-handler", **options)
                    self.assertTrue(result["items"])
                else:
                    with self.assertRaises(tools.ToolError) as caught:
                        tools.call(db, self.scope, tool, arguments, "wb-handler", **options)
                    self.assertEqual(caught.exception.code, code)
                self.assertTrue(not db.handlers or db.handlers[-1] is None,
                                "the last progress handler set on the connection was not removed")
                # And the connection is as usable as before the call.
                self.assertEqual(db.execute(
                    "WITH RECURSIVE counter(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM counter LIMIT 200000) "
                    "SELECT count(*) FROM counter").fetchone(), (200_000,))

    def real_work_completes(self, table, tool, base):
        # 200,000 gate rows are hundreds of thousands of SQLite steps, far more than any step
        # interval an interrupt check would use, and far less than ten minutes on any machine.
        expected = tools.call(self.db, self.scope, tool, dict(base), "wb-work")
        self.gate(table)(200_000)
        error, result, _ = self.call_under_watch(tool, dict(base), max_seconds=600.0)
        self.assertIsNone(error)
        self.assertEqual(result, expected)

    def test_a_fact_call_that_does_real_work_inside_the_bound_is_not_interrupted(self):
        self.real_work_completes("filing", "get_facts", FACT_ARGS)

    def test_a_search_call_that_does_real_work_inside_the_bound_is_not_interrupted(self):
        self.real_work_completes("passage", "search_text", SEARCH_ARGS)


if __name__ == "__main__":
    unittest.main()
