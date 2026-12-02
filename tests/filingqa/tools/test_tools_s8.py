"""S8 tools contracts TL9, TL10, TL12, TL14 and TL13."""
import inspect
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filingqa import canonical, embed, index, search, store, tools
from tests.support.s1 import make_corpus, make_filing
from tests.support.s1b import build_store, filing


SEARCH_ERROR = 'Arguments must be {"query": 1 to 200 characters, "tickers": optional list of tickers or company names}.'
FACT_ERROR = ('Arguments must be {"tickers": list of tickers or company names, "metric": a metric name, '
              '"span": "year" or "quarter", "period_end": optional YYYY-MM-DD}.')
FACT = {"metric": "revenue", "span": "year", "period_end": "2025-12-31"}
SEARCH = {"query": "widget"}
TOOLS = (("search_text", SEARCH), ("get_facts", FACT))
FORMS = ("10-K",)
STORED = ("GOOGL", "BETA", "COVE", "DUNE", "ELM", "SYCX")
LONG_NAME = "Sycamore " + "International " * 16 + "Inc."
NAMES = ("Alphabet Inc.", "Alphabeta Corp.", "Cove Inc.", "Dune Inc.", "Elm Inc.",
         LONG_NAME, "Raven Inc.", "Highwire " + "Holdings " * 26 + "Inc.")
LONG_TEXT = "needle " + "🪴é" * 650
EMPTY_BYTES = b'{"call_id":"c","items":[],"left_out":null,"tool":"search_text","v":1}'


class ValidationTests(unittest.TestCase):
    def bad(self, tool, args, message=None):
        with self.assertRaises(tools.ToolError) as caught:
            tools.validate(tool, args, names=True)
        self.assertEqual(caught.exception.code, "bad_arguments")
        if message is not None:
            self.assertEqual(caught.exception.message, message)

    def test_names_and_ticker_list_bounds_for_both_tools(self):
        for tool, base in TOOLS:
            for tickers in (["é"], ["🪴" * 100], ["Alphabet Inc."] * 20):
                with self.subTest(tool=tool, valid=tickers):
                    self.assertEqual(tools.validate(tool, dict(base, tickers=tickers),
                                                    names=True)["tickers"], tickers)
            for tickers in (None, "GOOG", [], [""], ["🪴" * 101], ["GOOG", 7], ["GOOG"] * 21):
                with self.subTest(tool=tool, invalid=tickers):
                    self.bad(tool, dict(base, tickers=tickers),
                             SEARCH_ERROR if tool == "search_text" else FACT_ERROR)

    def test_optional_tickers_k_chars_and_query_boundaries(self):
        for query, k, chars in (("é", 1, 300), ("🪴" * 200, 20, 1200), ("abc", 11, 731)):
            with self.subTest(k=k, chars=chars):
                result = tools.validate("search_text", dict(query=query, k=k, chars=chars), names=True)
                self.assertEqual((result["query"], result["k"], result["chars"]), (query, k, chars))
        self.assertEqual(tools.validate("search_text", SEARCH, names=True)["chars"], 300)

    def test_search_errors_have_the_exact_shape(self):
        for args in ([], {}, {"typo": 1}, dict(SEARCH, typo=1), {"query": ""}, {"query": "é" * 201},
                     {"query": 1}, *(dict(SEARCH, k=k) for k in (0, 21, True, 2.0, "2", None)),
                     *(dict(SEARCH, chars=n) for n in (299, 1201, True, 300.0, "300", None))):
            with self.subTest(args=args):
                self.bad("search_text", args, SEARCH_ERROR)

    def test_facts_errors_have_the_exact_shape(self):
        base = dict(FACT, tickers=["Alphabet"])
        for args in (None, FACT, {"tickers": ["Alphabet"], "span": "year"},
                     {"tickers": ["Alphabet"], "metric": "revenue"},
                     dict(base, extra=1), dict(base, metric=7), dict(base, metric="x" * 65),
                     dict(base, span="month"), dict(base, period_end="2025-02-29")):
            with self.subTest(args=args):
                self.bad("get_facts", args, FACT_ERROR)

    def test_select_evidence_only_accepts_one_to_six_string_handles(self):
        handles = [f"S-0000000001-25-000001/{i}@0-6" for i in range(6)]
        for valid in (handles[:1], handles):
            with self.subTest(valid=valid):
                args = {"handles": valid}
                self.assertEqual(tools.validate("select_evidence", args, names=True), args)
        for args in ({}, [], {"handles": []}, {"handles": handles + ["seventh"]},
                     {"handles": 1}, {"handles": "S-one"}, {"handles": [handles[0], None]},
                     {"handles": handles, "tickers": ["GOOGL"]}):
            with self.subTest(args=args):
                self.bad("select_evidence", args)

    def test_names_false_keeps_legacy_results_and_messages(self):
        legacy_search = dict(SEARCH, tickers=["GOOGL"])
        legacy_fact = {"tickers": ["GOOGL"], "metric": "revenue", "span": "year"}
        for kwargs in ({}, {"names": False}):
            for tool, args, expected in (
                ("search_text", legacy_search, dict(legacy_search, k=5)),
                ("get_facts", legacy_fact, dict(legacy_fact, period_end=None)),
            ):
                with self.subTest(kwargs=kwargs, tool=tool):
                    self.assertEqual(canonical(tools.validate(tool, args, **kwargs)), canonical(expected))
            for tool, args, code, message in (
                ("search_text", SEARCH, "bad_arguments", "Missing or unexpected arguments for search_text"),
                ("search_text", dict(legacy_search, chars=300), "bad_arguments",
                 "Missing or unexpected arguments for search_text"),
                ("search_text", dict(legacy_search, k=11), "bad_arguments", "k must be an integer from 1 to 10"),
                ("get_facts", dict(legacy_fact, tickers=["Alphabet"]), "bad_arguments",
                 "Each ticker must match [A-Z][A-Z0-9.-]{0,11}"),
                ("select_evidence", {}, "unknown_tool", "Unknown tool select_evidence"),
            ):
                with self.subTest(kwargs=kwargs, tool=tool, args=args):
                    with self.assertRaises(tools.ToolError) as caught:
                        tools.validate(tool, args, **kwargs)
                    self.assertEqual((caught.exception.code, caught.exception.message), (code, message))


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.build_fixture()
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def build_fixture(self):
        filings = []
        for i, ticker in enumerate(STORED, 1):
            # Equal-length widget passages tie by accession and block. A pooled search
            # for two companies takes every one of its first ten hits from the first accession.
            blocks = [f"widget supply {j}" for j in range(22)]
            blocks.extend([LONG_TEXT] * (20 if ticker == "GOOGL" else 1))
            filings.append(filing(f"{i:010d}-25-000001", ticker, "10-K", "2025-02-01", blocks))
        return build_store(self.folder / "store.sqlite", filings)

    def company_table(self, names=NAMES):
        from filingqa import companies

        rows = []
        for cik, (ticker, name) in enumerate(zip((*STORED, "RVN", "HIGH"), names), 1):
            symbols = [ticker, "GOOG"] if ticker == "GOOGL" else [ticker]
            rows.append(dict(cik=cik, name=name, tickers=symbols, ticker_aliases=sorted(symbols),
                             names=[name.split()[0].lower()], former_names=[], sector="Industrials",
                             sub_industry="Industrial Machinery", sic="3500", sic_label="Machinery"))
        catalog = self.folder / "companies.json"
        aliases = self.folder / "company_aliases.json"
        catalog.write_bytes(canonical({"v": 1, "source": {"catalog_sha256": "0" * 64,
                                                          "submissions": len(rows)}, "companies": rows}))
        aliases.write_bytes(canonical({"v": 1, "names": {}, "common_words": [], "ticker_words": [], "sectors": {}}))
        return companies.load(store_path=self.path, companies_path=catalog, aliases_path=aliases)

    def call(self, tool, args, scope=(), **options):
        return tools.call(self.db, tools.Scope(tuple(scope), FORMS), tool, args, "c", **options)

    def trace_search(self, before_search=None):
        real = search.search_text
        signature = inspect.signature(real)
        calls = []

        def traced(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            calls.append(bound.arguments)
            if before_search is not None:
                before_search()
            return real(*args, **kwargs)

        if getattr(tools, "search_text", None) is real:
            self.enterContext(patch.object(tools, "search_text", traced))
        self.enterContext(patch.object(search, "search_text", traced))
        return calls


class CompanyCallTests(StoreCase):
    def test_alias_and_name_serve_the_stored_ticker_with_the_exact_note(self):
        table = self.company_table()
        for tool, base in TOOLS:
            for text in ("GOOG", "Alphabet", "GOOGL"):
                with self.subTest(tool=tool, text=text):
                    scope = ("GOOGL",) if text == "GOOG" else ()
                    result = self.call(tool, dict(base, tickers=[text]), scope, companies=table)
                    self.assertEqual({i["ticker"] for i in result["items"]}, {"GOOGL"})
                    served = json.loads(tools.payload("c", tool, result))
                    if text == "GOOGL":
                        self.assertNotIn("note", served)
                    else:
                        self.assertEqual(served["note"], [f"{text} was read as GOOGL (Alphabet Inc.)."])

    def test_alias_in_the_second_ticker_is_resolved(self):
        table = self.company_table()
        result = self.call("get_facts", dict(FACT, tickers=["BETA", "Alphabet"]), companies=table)
        self.assertEqual({item["ticker"] for item in result["items"]}, {"BETA", "GOOGL"})
        self.assertEqual(result["note"], ["Alphabet was read as GOOGL (Alphabet Inc.)."])

    def test_multiple_names_produce_one_note_each_in_request_order(self):
        table = self.company_table()
        for tool, base in TOOLS:
            with self.subTest(tool=tool):
                result = self.call(tool, dict(base, tickers=["Cove", "BETA", "Alphabet"]), companies=table)
                served = json.loads(tools.payload("c", tool, result))
                self.assertEqual(served["note"], ["Cove was read as COVE (Cove Inc.).",
                                                  "Alphabet was read as GOOGL (Alphabet Inc.)."])

    def test_workflow_can_gather_twenty_full_length_snippets(self):
        ranked = search.search_text(self.db, "needle", ["GOOGL"], FORMS, k=20, snippet_chars=1200)
        result = self.call("search_text", dict(query="needle", tickers=["GOOG"], k=20, chars=1200),
                           companies=self.company_table(), max_items=20, max_chars=32000)
        self.assertEqual(len({item["handle"] for item in result["items"]}), 20)
        self.assertEqual([item["text"] for item in result["items"]], [LONG_TEXT[:1200]] * 20)
        self.assertEqual(result["items"], ranked)
        self.assertIsNone(result["left_out"])
        self.assertLessEqual(len(tools.payload("c", "search_text", result).decode()), 32000)

    def test_company_errors_for_both_tools(self):
        table = self.company_table()
        for tool, base in TOOLS:
            for text, code, message in (
                ("RVN", "not_in_corpus", "Raven Inc. (RVN) is not in the corpus."),
                ("Alphabetx", "unknown_company", 'No company in the corpus matches "Alphabetx". '
                 'Nearest: GOOGL (Alphabet Inc.), BETA (Alphabeta Corp.)'),
                ("zzzzzzzz", "unknown_company", 'No company in the corpus matches "zzzzzzzz". Nearest: none.'),
                ("Alphabet", "out_of_scope", "Ticker GOOGL is outside the scope"),
            ):
                with self.subTest(tool=tool, text=text):
                    with self.assertRaises(tools.ToolError) as caught:
                        self.call(tool, dict(base, tickers=[text]), ("COVE",), companies=table)
                    self.assertEqual((caught.exception.code, caught.exception.message), (code, message))
                    self.assertIsNone(caught.exception.details)

    def test_long_company_error_messages_are_bounded(self):
        table = self.company_table()
        unknown = "q🪴" * 50
        for text, code, message in (
            ("HIGH", "not_in_corpus", f"{NAMES[-1][:60]}… (HIGH) is not in the corpus."),
            ("SYCXR", "unknown_company",
             f'No company in the corpus matches "SYCXR". Nearest: SYCX ({LONG_NAME[:60]}…)'),
            (unknown, "unknown_company", f'No company in the corpus matches "{unknown[:60]}…". Nearest: none.'),
        ):
            with self.subTest(text=text):
                with self.assertRaises(tools.ToolError) as caught:
                    self.call("search_text", dict(SEARCH, tickers=[text]), companies=table)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.message, message)
                self.assertLessEqual(len(caught.exception.message), 200)

        # Even three individually bounded nearest names can exceed the envelope.
        crowded = list(NAMES)
        crowded[2:5] = [stem + " " + "Holdings " * 15 for stem in ("Timberlane", "Timberline", "Timberlake")]
        with self.assertRaises(tools.ToolError) as caught:
            self.call("search_text", dict(SEARCH, tickers=["Timberlanex"]), companies=self.company_table(crowded))
        self.assertEqual(caught.exception.code, "unknown_company")
        self.assertTrue(caught.exception.message.startswith('No company in the corpus matches "Timberlanex". Nearest:'))
        self.assertLessEqual(len(caught.exception.message), 200)

    def test_scope_is_checked_for_the_second_resolved_ticker(self):
        table = self.company_table()
        for tool, base in TOOLS:
            with self.subTest(tool=tool):
                with self.assertRaises(tools.ToolError) as caught:
                    self.call(tool, dict(base, tickers=["BETA", "Alphabet"]), ("BETA",), companies=table)
                self.assertEqual((caught.exception.code, caught.exception.message),
                                 ("out_of_scope", "Ticker GOOGL is outside the scope"))

    def test_omitted_tickers_use_scope_or_search_all_without_period(self):
        table = self.company_table()
        calls = self.trace_search()
        for scope in (("DUNE", "COVE"), ()):
            with self.subTest(scope=scope):
                self.call("search_text", {"query": "widget in 2025"}, scope, companies=table,
                          settings=tools.SearchSettings(read_period=True))
                self.assertEqual(len(calls), 1)
                query = calls.pop()
                if scope:
                    self.assertCountEqual(query["tickers"], scope)
                    self.assertEqual(query["period"], "2025")
                else:
                    self.assertIsNone(query["tickers"])
                    self.assertIsNone(query["period"])
                self.assertEqual(tuple(query["forms"]), FORMS)

    def test_chars_reaches_the_served_snippet_and_handle(self):
        table = self.company_table()
        for options, size in (({}, 300), ({"chars": 731}, 731), ({"chars": 1200}, 1200)):
            with self.subTest(size=size):
                result = self.call("search_text", dict(query="needle", tickers=["GOOGL"], k=1, **options),
                                   companies=table)
                item, = result["items"]
                self.assertEqual(item["text"], LONG_TEXT[:size])
                self.assertTrue(item["handle"].endswith(f"@0-{size}"), item["handle"])

    def test_companies_none_keeps_legacy_bytes_and_errors(self):
        for kwargs in ({}, {"companies": None}):
            with self.subTest(kwargs=kwargs):
                result = self.call("search_text", {"query": "absent", "tickers": ["GOOGL"]}, STORED, **kwargs)
                self.assertEqual(tools.payload("c", "search_text", result), EMPTY_BYTES)
            for args, scope, code, message in (
                (SEARCH, STORED, "bad_arguments", "Missing or unexpected arguments for search_text"),
                (dict(SEARCH, tickers=["GOOG"]), STORED, "unknown_ticker", "No filing for ticker GOOG"),
                (dict(SEARCH, tickers=["GOOGL"]), (), "out_of_scope", "Ticker GOOGL is outside the scope"),
            ):
                with self.subTest(kwargs=kwargs, args=args, scope=scope):
                    with self.assertRaises(tools.ToolError) as caught:
                        self.call("search_text", args, scope, **kwargs)
                    self.assertEqual((caught.exception.code, caught.exception.message), (code, message))


class StoredRevenueTests(StoreCase):
    def build_fixture(self):
        specs = [make_filing("0000000001-26-000001", ticker="GOOGL", registrant=NAMES[0],
                             values=("274",), prior_values=(), hidden=False),
                 make_filing("0000000002-26-000001", ticker="BETA", registrant=NAMES[1],
                             values=("913",), prior_values=(), hidden=False)]
        corpus = make_corpus(self.folder / "corpus", specs)
        path = self.folder / "facts.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, path, corpus.accessions)
        return path

    def test_alias_returns_the_resolved_companys_revenue_evidence(self):
        table = self.company_table()
        for text, ticker, value, accession, handle in (
            ("Alphabet", "GOOGL", "274", "0000000001-26-000001", "F-7b8119c1f37195a6"),
            ("Alphabeta", "BETA", "913", "0000000002-26-000001", "F-f9b369e5399e9fd5"),
        ):
            with self.subTest(text=text):
                result = self.call("get_facts", dict(FACT, tickers=[text], period_end="2026-01-25"), companies=table)
                item, = result["items"]
                self.assertEqual((item["kind"], item["ticker"], item["value"], item["accession"], item["handle"]),
                                 ("evidence", ticker, value, accession, handle))

    def test_populated_fact_keeps_legacy_payload_bytes(self):
        """DELIBERATE PIN: preserve the complete evidence item on the wire."""
        result = self.call("get_facts", dict(FACT, tickers=["GOOGL"], period_end="2026-01-25"), STORED)
        expected = (b'{"call_id":"c","items":[{"accession":"0000000001-26-000001","filed":"2026-02-25",'
                    b'"handle":"F-7b8119c1f37195a6","kind":"evidence","metric":"revenue","period_end":"2026-01-25",'
                    b'"period_start":"2025-01-27","restated_in":[],"rule":"first","span":"year","tag":"us-gaap:Revenues",'
                    b'"ticker":"GOOGL","unit":"USD","value":"274"}],"left_out":null,"tool":"get_facts","v":1}')
        for extra in ({}, {"note": []}):
            with self.subTest(extra=extra):
                self.assertEqual(tools.payload("c", "get_facts", dict(result, **extra)), expected)


class PayloadTests(unittest.TestCase):
    def test_absent_and_empty_notes_keep_legacy_bytes(self):
        """DELIBERATE PIN: both cases already emit this exact wire payload."""
        for extra in ({}, {"note": []}):
            with self.subTest(extra=extra):
                self.assertEqual(tools.payload("c", "search_text", dict(items=[], left_out=None, **extra)),
                                 EMPTY_BYTES)

    def test_nonempty_note_is_in_the_canonical_bytes(self):
        result = {"items": [{"text": "é"}], "left_out": {"items": 2, "how": "Narrow the request."},
                  "note": ["Alphabet was read as GOOGL (Alphabet Inc.).", "1 tool call left for this question."]}
        expected = ('{"call_id":"c","items":[{"text":"é"}],"left_out":{"how":"Narrow the request.","items":2},'
                    '"note":["Alphabet was read as GOOGL (Alphabet Inc.).","1 tool call left for this question."],'
                    '"tool":"search_text","v":1}').encode()
        self.assertEqual(tools.payload("c", "search_text", result), expected)


class ErrorDetailsTests(StoreCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_unknown_metric_has_its_old_message_and_available_names_in_file_order(self):
        path = Path(tools.__file__).parent / "resources" / "metrics.json"
        available = list(json.loads(path.read_bytes()))
        self.assertEqual(len(available), 17)
        for ticker, options in (("GOOGL", {}), ("Alphabet", {"companies": self.company_table()})):
            for metric, echo in (("data_center_revenue", "data_center_revenue"), ("é" * 64, "é" * 60 + "…")):
                with self.subTest(ticker=ticker, metric=metric):
                    with self.assertRaises(tools.ToolError) as caught:
                        self.call("get_facts", dict(FACT, tickers=[ticker], metric=metric), STORED, **options)
                    self.assertEqual((caught.exception.code, caught.exception.message),
                                     ("unknown_metric", f"Unknown metric {echo}"))
                    self.assertEqual(caught.exception.details, {"available": available})

    def test_available_follows_a_reordered_metric_file(self):
        # The shipped file happens to be alphabetical. Change only the order in
        # an isolated package, then use a fresh interpreter so import-time caches are valid.
        package = self.folder / "filingqa"
        source = Path(tools.__file__).parent
        shutil.copytree(source, package, ignore=shutil.ignore_patterns("__pycache__", ".env*"))
        (self.folder / "scripts").symlink_to(source.parent / "scripts", target_is_directory=True)
        path = package / "resources" / "metrics.json"
        metrics = json.loads(path.read_bytes())
        first = next(iter(metrics))
        metrics[first] = metrics.pop(first)
        path.write_text(json.dumps(metrics), encoding="utf-8")
        script = """
import json, sqlite3, sys
from filingqa import tools
with sqlite3.connect(sys.argv[1]) as db:
    try:
        tools.call(db, tools.Scope(("GOOGL",), ("10-K",)), "get_facts",
                   {"tickers": ["GOOGL"], "metric": "absent", "span": "year"}, "c")
    except tools.ToolError as error:
        print(json.dumps(error.details))
"""
        run = subprocess.run([sys.executable, "-B", "-c", script, str(self.path)], cwd=self.folder,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), {"available": list(metrics)})

    def test_tool_error_accepts_details_and_defaults_to_none(self):
        details = {"available": ["revenue"]}
        self.assertEqual(tools.ToolError("unknown_metric", "Unknown metric m", details=details).details, details)
        self.assertIsNone(tools.ToolError("bad_arguments", "bad input").details)
        with self.assertRaises(tools.ToolError) as caught:
            self.call("get_facts", {}, STORED)
        self.assertEqual(caught.exception.code, "bad_arguments")
        self.assertIsNone(caught.exception.details)


class QuotaTests(StoreCase):
    def test_quota_by_company_count_and_model_k_only_lowers_it(self):
        table = self.company_table()
        calls = self.trace_search()
        for n, limit in ((1, 8), (2, 5), (3, 3), (4, 2), (5, 2), (6, 10), (0, 10)):
            tickers = list(reversed(STORED[:n]))
            groups = [[ticker] for ticker in tickers] if 2 <= n <= 5 else [tickers or None]
            for requested in (None, 1, 20):
                with self.subTest(n=n, requested=requested):
                    args = dict(SEARCH)
                    if requested is not None:
                        args["k"] = requested
                    if tickers:
                        args["tickers"] = tickers
                    result = self.call("search_text", args, companies=table, quota=True, max_chars=32000,
                                       max_items=50)
                    got = [(list(c["tickers"]) if c["tickers"] is not None else None, c["k"]) for c in calls]
                    expected_k = limit if requested is None else min(limit, requested)
                    if n >= 6:
                        (searched, actual_k), = got
                        self.assertCountEqual(searched, tickers)
                        self.assertEqual(actual_k, expected_k)
                    else:
                        self.assertEqual(got, [(group, expected_k) for group in groups])
                    self.assertEqual(len(result["items"]), len(groups) * expected_k)
                    calls.clear()

    def test_two_matching_companies_keep_both_shares_and_each_ranking(self):
        table = self.company_table()
        order = ("BETA", "GOOGL")
        pooled = search.search_text(self.db, "widget", order, FORMS, k=10)
        self.assertEqual({i["ticker"] for i in pooled}, {"GOOGL"})
        expected = [i for ticker in order for i in search.search_text(self.db, "widget", [ticker], FORMS, k=5)]
        # The count is the effective scope even when the model omits tickers.
        result = self.call("search_text", dict(SEARCH, k=20), order, companies=table, quota=True)
        self.assertEqual([i["ticker"] for i in result["items"]], ["BETA"] * 5 + ["GOOGL"] * 5)
        self.assertEqual(result["items"], expected)

    def test_quota_applies_to_plain_tickers_without_a_company_table(self):
        order = ["BETA", "GOOGL"]
        expected = [i for ticker in order for i in search.search_text(self.db, "widget", [ticker], FORMS, k=5)]
        result = self.call("search_text", dict(SEARCH, tickers=order, k=10), order, companies=None, quota=True)
        self.assertEqual(result["items"], expected)
        self.assertIsNone(result["left_out"])

    def test_quota_groups_distinct_resolved_tickers_and_keeps_alias_notes(self):
        table = self.company_table()
        calls = self.trace_search()
        for texts, order, notes in (
            (["BETA", "Alphabet"], ["BETA", "GOOGL"], ["Alphabet was read as GOOGL (Alphabet Inc.)."]),
            (["GOOG", "Alphabet", "BETA"], ["GOOGL", "BETA"],
             ["GOOG was read as GOOGL (Alphabet Inc.).", "Alphabet was read as GOOGL (Alphabet Inc.)."]),
        ):
            with self.subTest(texts=texts):
                calls.clear()
                result = self.call("search_text", dict(SEARCH, tickers=texts, k=10), companies=table, quota=True)
                self.assertEqual([(list(c["tickers"]), c["k"]) for c in calls], [([t], 5) for t in order])
                self.assertEqual([i["ticker"] for i in result["items"]], [t for t in order for _ in range(5)])
                self.assertEqual(json.loads(tools.payload("c", "search_text", result))["note"], notes)

    def test_character_allowance_applies_to_the_combined_ranked_result(self):
        args = dict(SEARCH, tickers=["BETA", "Alphabet"], k=10)
        table = self.company_table()
        ranked = [i for t in ("BETA", "GOOGL") for i in search.search_text(self.db, "widget", [t], FORMS, k=5)]
        note = ["Alphabet was read as GOOGL (Alphabet Inc.)."]
        six = dict(v=1, call_id="c", tool="search_text", items=ranked[:6],
                   left_out={"items": 4, "how": "Narrow the request."})
        for allowance, kept in ((len(canonical(dict(six, note=note)).decode()), 6),
                                (len(canonical(six).decode()), 5)):
            with self.subTest(allowance=allowance):
                result = self.call("search_text", args, companies=table, quota=True, max_chars=allowance)
                wire = tools.payload("c", "search_text", result).decode()
                expected = dict(six, note=note, items=ranked[:kept],
                                left_out={"items": 10 - kept, "how": "Narrow the request."})
                self.assertEqual(json.loads(wire), expected)
                self.assertLessEqual(len(wire), allowance)

    def test_max_items_cuts_the_concatenated_company_rankings(self):
        order = ["BETA", "GOOGL"]
        ranked = [i for ticker in order for i in search.search_text(self.db, "widget", [ticker], FORMS, k=5)]
        result = self.call("search_text", dict(SEARCH, tickers=order, k=10), companies=self.company_table(),
                           quota=True, max_items=6)
        self.assertEqual(result["items"], ranked[:6])
        self.assertEqual(result["left_out"], {"items": 4, "how": "Narrow the request."})

    def test_company_searches_share_one_query_deadline(self):
        table = self.company_table()
        elapsed = 0

        def spend_three_seconds():
            nonlocal elapsed
            elapsed += 3
            # Let SQLite's progress handler observe the clock during an unfinished query.
            self.db.execute("WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<10000) "
                            "SELECT sum(i) FROM n").fetchone()

        self.trace_search(before_search=spend_three_seconds)
        with patch.object(tools, "monotonic", side_effect=lambda: elapsed):
            for ticker in ("BETA", "GOOGL"):
                single = self.call("search_text", dict(SEARCH, tickers=[ticker]), companies=table,
                                   quota=True, max_seconds=5)
                self.assertTrue(single["items"])
            with self.assertRaises(tools.ToolError) as caught:
                self.call("search_text", dict(SEARCH, tickers=["BETA", "GOOGL"]), companies=table,
                          quota=True, max_seconds=5)
        self.assertEqual(caught.exception.code, "timeout")

    def test_vector_query_is_embedded_once_per_call(self):
        table = self.company_table()
        fake = embed.FakeEmbedder(dims=16)
        path = self.folder / "index.bin"
        index.build(self.path, path, fake)
        opened = index.open_index(path)
        self.addCleanup(opened.close)
        order = ["BETA", "GOOGL"]
        query_text = "widget supply 19"
        ranked = [i for ticker in order for i in search.search_text(
            self.db, query_text, [ticker], FORMS, k=5, mode="vector", index=opened, embedder=fake)]
        # The fixture stores widget blocks 0 through 21 in ascending order.
        blocks = [int(i["handle"].split("/")[1].split("@")[0]) for i in ranked]
        self.assertNotEqual(blocks, list(range(5)) * 2)
        calls = self.trace_search()
        with patch.object(fake, "embed", wraps=fake.embed) as asked:
            for query, drop_names in ((query_text, False), (query_text, False), ("GOOGL BETA widget", True)):
                with self.subTest(query=query, drop_names=drop_names):
                    settings = tools.SearchSettings(mode="vector", index=opened, embedder=fake, drop_names=drop_names)
                    result = self.call("search_text", dict(query=query, tickers=["BETA", "GOOGL"], k=10),
                                       companies=table, settings=settings, quota=True)
                    self.assertEqual([i["ticker"] for i in result["items"]], ["BETA"] * 5 + ["GOOGL"] * 5)
                    self.assertEqual([(c["embedder"].name, c["embedder"].dims) for c in calls],
                                     [(fake.name, fake.dims)] * 2)
                    calls.clear()
                    self.assertEqual(asked.call_count, 1)
                    bound = inspect.signature(embed.FakeEmbedder.embed).bind(
                        fake, *asked.call_args.args, **asked.call_args.kwargs)
                    self.assertEqual(bound.arguments["kind"], "query")
                    texts = list(bound.arguments["texts"])
                    self.assertEqual(len(texts), 1)
                    if not drop_names:
                        self.assertEqual(texts, [query])
                        self.assertEqual(result["items"], ranked)
                    asked.reset_mock()

    def test_quota_false_preserves_a_single_global_ranking(self):
        tickers = ["BETA", "GOOGL"]
        for opts, k in (({}, 10), ({"companies": self.company_table()}, 20)):
            expected = search.search_text(self.db, "widget", tickers, FORMS, k=k)
            for flags in ({}, {"quota": False}):
                with self.subTest(k=k, flags=flags):
                    result = self.call("search_text", dict(SEARCH, tickers=tickers, k=k), tickers,
                                       max_items=22, max_chars=32000, **opts, **flags)
                    self.assertEqual(result["items"], expected)
                    self.assertIsNone(result["left_out"])
