import dataclasses
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store, tools  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_extraction, make_filing  # noqa: E402

AAPL = "0000000001-26-000001"
FACT_ARGS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
SEARCH_ARGS = {"query": "alpha", "tickers": ["NVDA"]}


class ToolsTestCase(unittest.TestCase):
    def loaded(self, folder, specs, build=True):
        corpus = make_corpus(Path(folder), specs)
        output = Path(folder) / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, output, [spec["accession"] for spec in specs])
        db = sqlite3.connect(output)
        self.addCleanup(db.close)
        if build:
            search.build_passages(db)
        return db

    def error(self, db, tool, arguments, code, scope=None, max_chars=6000):
        with self.assertRaises(tools.ToolError) as caught:
            tools.call(db, scope or tools.Scope(("NVDA",), ("10-K",)), tool, arguments,
                       "call-error", max_chars=max_chars)
        self.assertEqual(caught.exception.code, code)
        self.assertIsInstance(caught.exception.message, str)
        self.assertTrue(caught.exception.message)


class ArgumentSchemaTests(ToolsTestCase):
    def test_get_facts_required_arguments_and_extra_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, hidden=False)])
            for key in ("tickers", "metric", "span"):
                with self.subTest(missing=key):
                    arguments = dict(FACT_ARGS)
                    del arguments[key]
                    self.error(db, "get_facts", arguments, "bad_arguments")
            self.error(db, "get_facts", dict(FACT_ARGS, forms=["10-K"]), "bad_arguments")
            self.error(db, "get_facts", dict(FACT_ARGS, unexpected=1), "bad_arguments")

    def test_get_facts_types_enums_and_date_format(self):
        invalid = [
            ("tickers string", "tickers", "NVDA"),
            ("tickers tuple", "tickers", ("NVDA",)),
            ("ticker item integer", "tickers", [1]),
            ("ticker item null", "tickers", [None]),
            ("metric integer", "metric", 1),
            ("metric null", "metric", None),
            ("span integer", "span", 1),
            ("span outside enum", "span", "month"),
            ("period integer", "period_end", 1),
            ("period nonpadded", "period_end", "2026-1-25"),
            ("period impossible", "period_end", "2026-02-30"),
            ("period timestamp", "period_end", "2026-01-25T00:00:00"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, hidden=False)])
            for name, key, value in invalid:
                with self.subTest(case=name):
                    self.error(db, "get_facts", dict(FACT_ARGS, **{key: value}), "bad_arguments")

    def test_ticker_list_lower_and_upper_bounds(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, hidden=False)])
            for tool, base in (("get_facts", FACT_ARGS), ("search_text", SEARCH_ARGS)):
                for tickers in ([], ["NVDA"] * 21):
                    with self.subTest(tool=tool, count=len(tickers)):
                        self.error(db, tool, dict(base, tickers=tickers), "bad_arguments")
                for tickers in (["NVDA"], ["NVDA"] * 20):
                    with self.subTest(tool=tool, valid_count=len(tickers)):
                        result = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), tool,
                                            dict(base, tickers=tickers), "valid-ticker-bound")
                        self.assertIn("items", result)

    def test_get_facts_period_end_defaults_to_null_and_quarter_is_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, hidden=False)], build=False)
            omitted = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "get_facts", FACT_ARGS, "omitted")
            explicit = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "get_facts",
                                  dict(FACT_ARGS, period_end=None), "explicit")
            self.assertEqual(omitted["items"], explicit["items"])
            self.assertEqual([item["period_end"] for item in omitted["items"]], ["2025-01-26", "2026-01-25"])
            quarter = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "get_facts",
                                 dict(FACT_ARGS, span="quarter"), "quarter")
            self.assertEqual(quarter, {"items": [], "left_out": None})
            self.error(db, "get_facts", dict(FACT_ARGS, metric=""), "unknown_metric")

    def test_search_required_arguments_types_and_extra_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="alpha", hidden=False)])
            for key in ("query", "tickers"):
                with self.subTest(missing=key):
                    arguments = dict(SEARCH_ARGS)
                    del arguments[key]
                    self.error(db, "search_text", arguments, "bad_arguments")
            for key, value in (("query", 1), ("query", None), ("tickers", "NVDA"), ("tickers", [False])):
                with self.subTest(key=key, value=value):
                    self.error(db, "search_text", dict(SEARCH_ARGS, **{key: value}), "bad_arguments")
            self.error(db, "search_text", dict(SEARCH_ARGS, forms=["10-K"]), "bad_arguments")
            self.error(db, "search_text", dict(SEARCH_ARGS, extra=False), "bad_arguments")

    def test_search_query_length_bounds_are_unicode_code_points(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="alpha", hidden=False)])
            for query in ("", "x" * 201, "é" * 201):
                with self.subTest(length=len(query), non_ascii=query.startswith("é")):
                    self.error(db, "search_text", dict(SEARCH_ARGS, query=query), "bad_arguments")
            for query in ("x" * 200, "é" * 200):
                with self.subTest(valid_length=len(query), non_ascii=query.startswith("é")):
                    result = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "search_text",
                                        dict(SEARCH_ARGS, query=query), "query-bound")
                    self.assertEqual(result, {"items": [], "left_out": None})

    def test_search_k_type_bounds_and_default(self):
        # The extractor starts a new prose block only at a table, so each paragraph follows one
        # to become a block, and so a passage, of its own.
        paragraphs = "".join(
            f"<table><tr><td>break</td></tr></table><p>alpha word{index}</p>" for index in range(6)
        )
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="alpha zero", hidden=False,
                                                   extra_body=paragraphs)])
            for value in (0, 11, 1.5, 1.0, "1", True, None):
                with self.subTest(k=value):
                    self.error(db, "search_text", dict(SEARCH_ARGS, k=value), "bad_arguments")
            scope = tools.Scope(("NVDA",), ("10-K",))
            default = tools.call(db, scope, "search_text", SEARCH_ARGS, "default-k")
            self.assertEqual(len(default["items"]), 5)
            # k limits how many results are searched for; it is not a cut, so nothing is left out.
            self.assertIsNone(default["left_out"])
            for value, count in ((1, 1), (10, 7)):
                with self.subTest(valid_k=value):
                    result = tools.call(db, scope, "search_text", dict(SEARCH_ARGS, k=value), f"k-{value}")
                    self.assertEqual(len(result["items"]), count)
                    self.assertIsNone(result["left_out"])


class ErrorOrderAndScopeTests(ToolsTestCase):
    def test_error_codes_are_checked_in_the_stated_order(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(ACC1, hidden=False),
                     make_filing(AAPL, ticker="AAPL", registrant="Apple Inc.", hidden=False)]
            db = self.loaded(folder, specs)
            self.error(db, "not_a_tool", {"bad": object()}, "unknown_tool", max_chars=0)
            self.error(db, "get_facts", {"tickers": ["MISSING", "AAPL"], "metric": "absent", "span": "month"},
                       "bad_arguments", max_chars=0)
            self.error(db, "get_facts", dict(FACT_ARGS, tickers=["AAPL", "MISSING"], metric="absent"),
                       "unknown_ticker", max_chars=0)
            self.error(db, "get_facts", dict(FACT_ARGS, tickers=["AAPL"], metric="absent"),
                       "out_of_scope", max_chars=0)
            self.error(db, "get_facts", dict(FACT_ARGS, metric="absent"), "unknown_metric", max_chars=0)
            self.error(db, "get_facts", FACT_ARGS, "too_small", max_chars=0)
            self.error(db, "search_text", dict(SEARCH_ARGS, tickers=["AAPL", "MISSING"]),
                       "unknown_ticker", max_chars=0)
            self.error(db, "search_text", dict(SEARCH_ARGS, tickers=["AAPL"]), "out_of_scope", max_chars=0)

    def test_forms_come_from_scope_for_facts_and_search(self):
        with tempfile.TemporaryDirectory() as folder:
            annual = make_filing(ACC1, values=("100",), prior_values=(), hidden=False,
                                 prose_text="shared alpha annual", form="10-K", filed="2025-02-26")
            quarterly = make_filing(ACC2, values=("200",), prior_values=(), hidden=False,
                                    prose_text="shared alpha quarterly", form="10-Q", filed="2026-02-25")
            db = self.loaded(folder, [annual, quarterly])
            scope = tools.Scope(("NVDA",), ("10-K",))
            fact_result = tools.call(db, scope, "get_facts", dict(FACT_ARGS, period_end="2026-01-25"), "scope-fact")
            self.assertEqual([(item["accession"], item["value"]) for item in fact_result["items"]], [(ACC1, "100")])
            search_result = tools.call(db, scope, "search_text", dict(SEARCH_ARGS, query="shared"), "scope-search")
            self.assertEqual([(item["accession"], item["form"]) for item in search_result["items"]], [(ACC1, "10-K")])

    def test_scope_is_frozen(self):
        scope = tools.Scope(("NVDA",), ("10-K",))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            scope.tickers = ("AAPL",)


class CapTests(ToolsTestCase):
    def test_max_items_cuts_whole_items_from_the_end_and_reports_left_out(self):
        with tempfile.TemporaryDirectory() as folder:
            # make_filing's period_end is the catalog's period of report only; the figures'
            # own period is set on the extraction.
            first_extraction, first_page = make_extraction(
                values=("120",), prior_values=("100",), hidden=False,
                period_start="2024-01-29", period_end="2025-01-26",
                prior_period_start="2023-01-30", prior_period_end="2024-01-28",
            )
            first = make_filing(ACC1, extraction=first_extraction, page=first_page,
                                filed="2025-02-26", period_end="2025-01-26")
            second = make_filing(ACC2, values=("220",), prior_values=("121",), hidden=False)
            db = self.loaded(folder, [first, second], build=False)
            full = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "get_facts", FACT_ARGS, "items-full")
            capped = tools.call(db, tools.Scope(("NVDA",), ("10-K",)), "get_facts", FACT_ARGS,
                                "items-capped", max_items=2)
            self.assertEqual(len(full["items"]), 3)
            self.assertEqual(capped["items"], full["items"][:2])
            self.assertEqual([item["period_end"] for item in capped["items"]], ["2024-01-28", "2025-01-26"])
            self.assertEqual(set(capped["left_out"]), {"items", "how"})
            self.assertEqual(capped["left_out"]["items"], 1)
            self.assertIsInstance(capped["left_out"]["how"], str)
            self.assertTrue(capped["left_out"]["how"])
            self.assertEqual(tools.handles(capped), [item["handle"] for item in full["items"][:2]])
            self.assertNotIn(full["items"][2]["handle"], tools.payload("items-capped", "get_facts", capped).decode())

    def test_max_chars_counts_the_complete_payload_in_code_points(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(accession, prose_text="é🙂 alpha", hidden=False) for accession in (ACC1, ACC2)]
            db = self.loaded(folder, specs)
            scope = tools.Scope(("NVDA",), ("10-K",))
            full = tools.call(db, scope, "search_text", SEARCH_ARGS, "c-é🙂", max_chars=10000)
            self.assertEqual(len(full["items"]), 2)
            full_payload = tools.payload("c-é🙂", "search_text", full)
            allowance = len(full_payload.decode("utf-8"))
            self.assertLess(allowance, len(full_payload))

            exact = tools.call(db, scope, "search_text", SEARCH_ARGS, "c-é🙂", max_chars=allowance)
            self.assertEqual(exact, full)
            one_less = tools.call(db, scope, "search_text", SEARCH_ARGS, "c-é🙂", max_chars=allowance - 1)
            self.assertEqual(one_less["items"], full["items"][:1])
            self.assertEqual(one_less["left_out"]["items"], 1)
            capped_payload = tools.payload("c-é🙂", "search_text", one_less)
            self.assertLessEqual(len(capped_payload.decode("utf-8")), allowance - 1)
            self.assertNotIn(full["items"][1]["handle"], capped_payload.decode())

    def test_item_and_character_caps_accumulate_left_out(self):
        with tempfile.TemporaryDirectory() as folder:
            # make_filing's period_end is the catalog's period of report only; the figures'
            # own period is set on the extraction.
            first_extraction, first_page = make_extraction(
                values=("120",), prior_values=("100",), hidden=False,
                period_start="2024-01-29", period_end="2025-01-26",
                prior_period_start="2023-01-30", prior_period_end="2024-01-28",
            )
            first = make_filing(ACC1, extraction=first_extraction, page=first_page,
                                filed="2025-02-26", period_end="2025-01-26")
            second = make_filing(ACC2, values=("220",), prior_values=("121",), hidden=False)
            db = self.loaded(folder, [first, second], build=False)
            scope = tools.Scope(("NVDA",), ("10-K",))
            one = tools.call(db, scope, "get_facts", FACT_ARGS, "both-caps", max_items=1)
            one_size = len(tools.payload("both-caps", "get_facts", one).decode())
            none = tools.call(db, scope, "get_facts", FACT_ARGS, "both-caps", max_items=1,
                              max_chars=one_size - 1)
            self.assertEqual(none["items"], [])
            self.assertEqual(none["left_out"]["items"], 3)
            self.assertLessEqual(len(tools.payload("both-caps", "get_facts", none).decode()), one_size - 1)

    def test_empty_envelope_exactly_fits_and_one_character_less_is_too_small(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, prose_text="alpha", hidden=False)])
            scope = tools.Scope(("NVDA",), ("10-K",))
            arguments = dict(SEARCH_ARGS, query="absent")
            empty = tools.call(db, scope, "search_text", arguments, "empty-é", max_chars=10000)
            self.assertEqual(empty, {"items": [], "left_out": None})
            size = len(tools.payload("empty-é", "search_text", empty).decode())
            exact = tools.call(db, scope, "search_text", arguments, "empty-é", max_chars=size)
            self.assertEqual(exact, empty)
            self.error(db, "search_text", arguments, "too_small", max_chars=size - 1)


class PayloadTests(unittest.TestCase):
    def test_payload_is_exact_canonical_utf8_json(self):
        result = {"items": [{"z": 1, "text": "é🙂", "kind": "evidence", "handle": "F-1", "a": "separator\u2028"}],
                  "left_out": None}
        expected = ('{"call_id":"cé🙂","items":[{"a":"separator\u2028","handle":"F-1",'
                    '"kind":"evidence","text":"é🙂","z":1}],"left_out":null,"tool":"get_facts","v":1}').encode()
        self.assertEqual(tools.payload("cé🙂", "get_facts", result), expected)

    def test_handles_lists_only_evidence_handles_in_item_order(self):
        result = {"items": [
            {"kind": "status", "status": "no tag found"},
            {"kind": "navigation", "handle": "N-not-citable"},
            {"kind": "evidence", "handle": "F-2"},
            {"kind": "evidence", "handle": "S-0001045810-26-000021/0@1-4"},
        ], "left_out": None}
        self.assertEqual(tools.handles(result), ["F-2", "S-0001045810-26-000021/0@1-4"])


class NamedErrorTests(ToolsTestCase):
    """T1: an unknown ticker, metric or tool is an error that names it."""

    def message(self, db, tool, arguments, code):
        with self.assertRaises(tools.ToolError) as caught:
            tools.call(db, tools.Scope(("NVDA",), ("10-K",)), tool, arguments, "call-named")
        self.assertEqual(caught.exception.code, code)
        return caught.exception.message

    def test_the_message_names_what_was_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(ACC1, hidden=False),
                     make_filing(AAPL, ticker="AAPL", registrant="Apple Inc.", hidden=False)]
            db = self.loaded(folder, specs)
            for ticker in ("MISSING", "ZZZQ"):
                with self.subTest(unknown_ticker=ticker):
                    self.assertIn(ticker, self.message(
                        db, "get_facts", dict(FACT_ARGS, tickers=["NVDA", ticker]), "unknown_ticker"))
                    self.assertIn(ticker, self.message(
                        db, "search_text", dict(SEARCH_ARGS, tickers=[ticker]), "unknown_ticker"))
            for metric in ("absent", "gross_margin_zz"):
                with self.subTest(unknown_metric=metric):
                    self.assertIn(metric, self.message(
                        db, "get_facts", dict(FACT_ARGS, metric=metric), "unknown_metric"))
            for tool in ("not_a_tool", "read_passage_zz"):
                with self.subTest(unknown_tool=tool):
                    self.assertIn(tool, self.message(db, tool, {}, "unknown_tool"))
            self.assertIn("AAPL", self.message(
                db, "get_facts", dict(FACT_ARGS, tickers=["NVDA", "AAPL"]), "out_of_scope"))


class TickerFilterTests(ToolsTestCase):
    """X3 and section 3.5: search returns passages of the asked tickers only."""

    def test_search_returns_only_the_asked_companys_passages(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(ACC1, prose_text="shared alpha nvidia", hidden=False),
                     make_filing(AAPL, ticker="AAPL", registrant="Apple Inc.",
                                 prose_text="shared alpha apple", hidden=False)]
            db = self.loaded(folder, specs)
            scope = tools.Scope(("NVDA", "AAPL"), ("10-K",))
            for tickers, expected in ((["NVDA"], [("NVDA", ACC1)]), (["AAPL"], [("AAPL", AAPL)]),
                                      (["AAPL", "NVDA"], [("AAPL", AAPL), ("NVDA", ACC1)])):
                with self.subTest(tickers=tickers):
                    result = tools.call(db, scope, "search_text",
                                        {"query": "shared alpha", "tickers": tickers, "k": 10}, "call-tickers")
                    self.assertEqual(sorted((item["ticker"], item["accession"]) for item in result["items"]),
                                     expected)
                    direct = search.search_text(db, "shared alpha", tickers, ["10-K"], k=10)
                    self.assertEqual(sorted((item["ticker"], item["accession"]) for item in direct), expected)

    def test_facts_return_only_the_asked_companys_figures(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [make_filing(ACC1, values=("220",), prior_values=(), hidden=False),
                     make_filing(AAPL, ticker="AAPL", registrant="Apple Inc.", values=("210",),
                                 prior_values=(), hidden=False)]
            db = self.loaded(folder, specs, build=False)
            scope = tools.Scope(("NVDA", "AAPL"), ("10-K",))
            for ticker, value in (("NVDA", "220"), ("AAPL", "210")):
                with self.subTest(ticker=ticker):
                    result = tools.call(db, scope, "get_facts", dict(FACT_ARGS, tickers=[ticker]), "call-facts")
                    self.assertEqual([(item["ticker"], item["value"]) for item in result["items"]],
                                     [(ticker, value)])


class LeftOutGuidanceTests(ToolsTestCase):
    """T3: a capped result says what was left out and how to ask for it."""

    def test_how_is_a_sentence_and_the_count_is_what_was_cut(self):
        with tempfile.TemporaryDirectory() as folder:
            db = self.loaded(folder, [make_filing(ACC1, values=("220",), prior_values=("120",), hidden=False)],
                             build=False)
            scope = tools.Scope(("NVDA",), ("10-K",))
            full = tools.call(db, scope, "get_facts", FACT_ARGS, "how-full")
            self.assertEqual((len(full["items"]), full["left_out"]), (2, None))
            capped = tools.call(db, scope, "get_facts", FACT_ARGS, "how-capped", max_items=1)
            self.assertEqual(capped["items"], full["items"][:1])
            self.assertEqual(capped["left_out"]["items"], 1)
            how = capped["left_out"]["how"]
            self.assertGreaterEqual(len([word for word in how.split() if word.strip(".,;:").isalpha()]), 2, how)


if __name__ == "__main__":
    unittest.main()
