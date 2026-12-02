"""TL7 (design-v1-s2.md, part C, group R): SearchSettings and tools.call(…, settings=None).

The model's arguments stay query, tickers and k (B1.2, B8, ruling F7). What changes a search
is the settings the server was started with; the period is read from the query text by code.
Where the tool must pass something on, search.search_text is replaced by a recorder that has
the full signature of B8, so a test states the value each argument ends up with and not how
it was passed. It also keeps the names of the arguments it was really given: ruling F43 says
the tool passes every field of the settings but `read_period` and never `vector_query`.
Ruling F42: a ValueError of the search propagates and is not a ToolError. The end-to-end tests
use only what needs no new table or column of the store.

Ruling F66: once call has `max_seconds` (the whole-build repairs), `settings` comes after it.
TL7 is built after those repairs are merged into the branch; the test that the search made
with settings runs inside the timed section is written then, not here.

The period examples are SE11's own; none holds two years or a `Q1` to `Q4` form, so ruling
F60 changes no reading used here.
"""
import dataclasses
import inspect
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import search, store, tools  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing  # noqa: E402
from tests.support.s1b import build_store, canonical_text, filing, passage_id  # noqa: E402

NVDA_K = "0001045810-26-000021"
NVDA_Q = "0001045810-26-000030"
AMD_K = "0000002488-26-000010"
FILINGS = (
    filing(NVDA_K, "NVDA", "10-K", "2026-02-25", ["alpha beta joint", "alpha lone words", "gamma only"]),
    filing(NVDA_Q, "NVDA", "10-Q", "2026-05-20", ["beta quarterly words"]),
    filing(AMD_K, "AMD", "10-K", "2026-02-04", ["alpha beta rival"]),
)
SCOPE = tools.Scope(("NVDA",), ("10-K",))
# The eight fields of TL7, in order, with their defaults.
FIELDS = (("mode", "all"), ("collapse", "none"), ("keep", "latest"), ("drop_names", False),
          ("read_period", False), ("depth", 100), ("period_window", 50), ("near_share", 0.6))
# What search_text is given when nothing asks for anything new (its own defaults, B8). TL7's
# settings have no field for the last four, so they stay at the search's defaults.
PLAIN = {"mode": "all", "collapse": "none", "keep": "latest", "drop_names": False, "period": None,
         "depth": 100, "period_window": 50, "near_share": 0.6, "snippet_chars": 300,
         "vector_query": None, "index": None, "embedder": None, "rrf_k": 10}
# F43: with settings, each of these is passed, at its default too. `read_period` is the tool's own.
PASSED_FIELDS = {"mode", "collapse", "keep", "drop_names", "depth", "period_window", "near_share"}
REPEATS = {"filings": 7, "first_filed": "2022-03-18", "last_filed": "2026-02-25", "same_as_previous": True}
SIMILAR = {"filings": 3, "first_filed": "2023-05-26", "last_filed": "2025-11-19"}


def served(block, **more):
    """An item as search_text makes it: one served copy with its handle, plus what is given."""
    return {"kind": "evidence", "handle": f"S-{NVDA_K}/{block}@0-11", "text": "needlé here",
            "ticker": "NVDA", "accession": NVDA_K, "form": "10-K", "filed": "2026-02-25",
            "passage_id": passage_id(NVDA_K, block, 0, 11), **more}


def search_text_of_b8(db, query, tickers, forms, k=5, snippet_chars=300, mode="all",
                      drop_names=False, period=None, period_window=50, depth=100,
                      collapse="none", keep="latest", near_share=0.6,
                      index=None, embedder=None, vector_query=None, rrf_k=10, **unknown):
    """The arguments of search_text as B8 states them; never run."""


class Recorder:
    """Stands in for search.search_text. Its arguments are those of B8, so `calls` holds the
    value of every argument whether it was passed by position, by name or left to default.
    An argument B8 does not have is kept in "unknown" and fails the test that looks.
    "supplied" holds the names of the arguments the caller really gave."""

    def __init__(self, items=(), error=None):
        self.items = list(items)
        self.error = error
        self.calls = []

    def __call__(self, *args, **kwargs):
        bound = inspect.signature(search_text_of_b8).bind(*args, **kwargs)
        supplied = set(bound.arguments) - {"unknown"}
        bound.apply_defaults()
        self.calls.append({**bound.arguments, "supplied": supplied})
        if self.error is not None:
            raise self.error
        return [dict(item) for item in self.items]


def replace_in_search(case, name, replacement):
    """Put `replacement` where tools finds search.<name>: on the search module and, when tools
    holds a name of its own for it (`from .search import <name>`), there too. The design does
    not say which of the two tools uses."""
    for module in (search, tools):
        if module is search or hasattr(module, name):
            patch = mock.patch.object(module, name, replacement, create=module is search)
            patch.start()
            case.addCleanup(patch.stop)
    return replacement


class SettingsTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = sqlite3.connect(build_store(Path(self.temporary.name) / "store.sqlite", FILINGS))
        self.addCleanup(self.db.close)

    def recorder(self, items=(), error=None):
        return replace_in_search(self, "search_text", Recorder(items, error))

    def reader(self, period):
        """Replace search.read_period (it does not exist before SE11) by one that returns
        the given value and records what it was asked."""
        return replace_in_search(self, "read_period", mock.Mock(return_value=period))

    def one_call(self, recorder):
        self.assertEqual(len(recorder.calls), 1)
        given = recorder.calls[0]
        self.assertEqual(given["unknown"], {}, "an argument search_text does not have")
        # F43: the tool never passes vector_query, not even as None.
        self.assertNotIn("vector_query", given["supplied"])
        return given

    def assert_searched(self, given, **expected):
        for name, value in {**PLAIN, **expected}.items():
            self.assertEqual(given[name], value, name)
            self.assertIs(type(given[name]), type(value), name)


class SearchSettingsTests(unittest.TestCase):
    def test_the_eight_fields_in_order_with_their_defaults(self):
        self.assertTrue(dataclasses.is_dataclass(tools.SearchSettings))
        # TL8 adds fields after these, so only the first eight are stated here.
        fields = dataclasses.fields(tools.SearchSettings)[:8]
        self.assertEqual([field.name for field in fields], [name for name, _ in FIELDS])
        settings = tools.SearchSettings()
        for name, default in FIELDS:
            with self.subTest(field=name):
                self.assertEqual(getattr(settings, name), default)
                self.assertIs(type(getattr(settings, name)), type(default))

    def test_fields_are_given_by_name_or_in_order(self):
        by_name = tools.SearchSettings(mode="any", collapse="near", keep="earliest", drop_names=True,
                                       read_period=True, depth=40, period_window=20, near_share=0.75)
        in_order = tools.SearchSettings("any", "near", "earliest", True, True, 40, 20, 0.75)
        self.assertEqual(by_name, in_order)
        self.assertEqual((in_order.mode, in_order.collapse, in_order.keep, in_order.drop_names,
                          in_order.read_period, in_order.depth, in_order.period_window, in_order.near_share),
                         ("any", "near", "earliest", True, True, 40, 20, 0.75))
        self.assertNotEqual(by_name, tools.SearchSettings())

    def test_settings_are_frozen(self):
        settings = tools.SearchSettings()
        for name, _ in FIELDS:
            with self.subTest(field=name):
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(settings, name, "changed")
        self.assertEqual(settings, tools.SearchSettings())


class CallSignatureTests(unittest.TestCase):
    def test_call_takes_settings_after_its_present_arguments_and_it_defaults_to_none(self):
        """TL7 and ruling F66. The seven present arguments come first, in order, with their
        defaults. `settings` is the next one, or, once call has the `max_seconds` of
        design-v1-s1.md 9.2, the one after `max_seconds`:
        `(..., max_items=10, max_chars=6000, max_seconds=5.0, settings=None)`.
        It may be given by name and defaults to None."""
        parameters = inspect.signature(tools.call).parameters
        present = ["db", "scope", "tool", "arguments", "call_id", "max_items", "max_chars"]
        self.assertEqual(list(parameters)[:7], present)
        self.assertIn("settings", parameters)
        if "max_seconds" in parameters:
            self.assertEqual(list(parameters)[7:9], ["max_seconds", "settings"])
            self.assertEqual(parameters["max_seconds"].default, 5.0)
            self.assertIs(parameters["max_seconds"].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        else:
            self.assertEqual(list(parameters)[7], "settings")
        self.assertIsNone(parameters["settings"].default)
        self.assertEqual((parameters["max_items"].default, parameters["max_chars"].default), (10, 6000))
        for name in ("db", "scope", "tool", "arguments", "call_id"):
            self.assertIs(parameters[name].default, inspect.Parameter.empty, name)
        for name in present + ["settings"]:
            self.assertIs(parameters[name].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD, name)


class NoSettingsTests(SettingsTestCase):
    """settings=None behaves as today in every case."""

    QUERY = "Alpha in the first quarter of 2024"

    def test_none_searches_as_today_and_reads_no_period(self):
        recorder = self.recorder([served(0)])
        reader = self.reader("2024-Q1")
        result = tools.call(self.db, SCOPE, "search_text", {"query": self.QUERY, "tickers": ["NVDA"]},
                            "call-none", settings=None)
        given = self.one_call(recorder)
        self.assert_searched(given, query=self.QUERY, k=5)
        self.assertEqual((list(given["tickers"]), list(given["forms"])), (["NVDA"], ["10-K"]))
        self.assertEqual(result, {"items": [served(0)], "left_out": None})
        reader.assert_not_called()

    def test_without_the_argument_the_search_is_todays(self):
        """DELIBERATE PIN: a call that names no settings searches with every new argument at
        its default. It passes today and must keep passing once call takes settings."""
        recorder = self.recorder([served(0)])
        reader = self.reader("2024-Q1")
        result = tools.call(self.db, SCOPE, "search_text",
                            {"query": self.QUERY, "tickers": ["NVDA"], "k": 3}, "call-plain")
        given = self.one_call(recorder)
        self.assert_searched(given, query=self.QUERY, k=3)
        self.assertEqual((list(given["tickers"]), list(given["forms"])), (["NVDA"], ["10-K"]))
        self.assertEqual(result, {"items": [served(0)], "left_out": None})
        reader.assert_not_called()

    def test_without_settings_a_value_error_of_the_search_propagates(self):
        """DELIBERATE PIN. F42 holds without settings too, as it does today."""
        error = ValueError("the search refused this")
        self.recorder(error=error)
        with self.assertRaises(ValueError) as caught:
            tools.call(self.db, SCOPE, "search_text", {"query": "alpha", "tickers": ["NVDA"]}, "call-fault")
        self.assertIs(caught.exception, error)

    def test_none_gives_todays_result_from_a_real_store(self):
        for arguments in ({"query": "alpha", "tickers": ["NVDA"]},
                          {"query": "alpha beta", "tickers": ["NVDA"], "k": 1},
                          {"query": "absentword", "tickers": ["NVDA"]}):
            with self.subTest(arguments=arguments):
                today = tools.call(self.db, SCOPE, "search_text", arguments, "call-same")
                explicit = tools.call(self.db, SCOPE, "search_text", arguments, "call-same", settings=None)
                self.assertEqual(explicit, today)
        # A query that finds nothing serves nothing.
        self.assertEqual(explicit, {"items": [], "left_out": None})
        both = tools.call(self.db, SCOPE, "search_text", {"query": "alpha beta", "tickers": ["NVDA"]},
                          "call-same", settings=None)
        # All-word search, as today: the one 10-K passage of NVDA that has both words.
        self.assertEqual([item["handle"] for item in both["items"]], [f"S-{NVDA_K}/0@0-16"])


class SettingsReachSearchTests(SettingsTestCase):
    """With settings, search_text gets the validated query, tickers and k, the scope's forms
    and every field of the settings under its own name."""

    ARGUMENTS = {"query": "Alpha, BETA?", "tickers": ["NVDA"], "k": 7}

    def searched(self, settings, arguments=None, scope=SCOPE):
        recorder = self.recorder([served(0)])
        result = tools.call(self.db, scope, "search_text", arguments or self.ARGUMENTS,
                            "call-settings", settings=settings)
        self.assertEqual(result, {"items": [served(0)], "left_out": None})
        return self.one_call(recorder)

    def test_default_settings_pass_each_field_at_its_default(self):
        self.assert_searched(self.searched(tools.SearchSettings()), query="Alpha, BETA?", k=7)

    def test_every_field_but_read_period_is_passed_even_at_its_default(self):
        """F43: the tool does not leave a field out because it has the search's default."""
        for settings in (tools.SearchSettings(), tools.SearchSettings(read_period=True),
                         tools.SearchSettings(mode="any", depth=37)):
            with self.subTest(settings=settings):
                self.reader(None)
                supplied = self.searched(settings)["supplied"]
                self.assertLessEqual(PASSED_FIELDS, supplied)
                self.assertNotIn("read_period", supplied)
                self.assertNotIn("vector_query", supplied)

    def test_each_field_reaches_search_under_its_own_name(self):
        changed = {"mode": "any", "collapse": "exact", "keep": "earliest", "drop_names": True,
                   "depth": 37, "period_window": 9, "near_share": 0.85}
        for name, value in changed.items():
            with self.subTest(field=name):
                given = self.searched(tools.SearchSettings(**{name: value}))
                # The one field is changed and every other argument is as before.
                self.assert_searched(given, query="Alpha, BETA?", k=7, **{name: value})

    def test_every_field_at_once(self):
        settings = tools.SearchSettings(mode="any", collapse="near", keep="earliest", drop_names=True,
                                        read_period=False, depth=250, period_window=120, near_share=0.5)
        self.assert_searched(self.searched(settings), query="Alpha, BETA?", k=7, mode="any",
                             collapse="near", keep="earliest", drop_names=True, depth=250,
                             period_window=120, near_share=0.5)

    def test_the_query_tickers_and_k_are_the_validated_arguments(self):
        scope = tools.Scope(("NVDA", "AMD"), ("10-K",))
        query = "  What did NVIDIA say, in 2025?  "
        given = self.searched(tools.SearchSettings(mode="any"),
                              {"query": query, "tickers": ["AMD", "NVDA"]}, scope)
        # The query is passed as typed; k, left out, is the validated default.
        self.assert_searched(given, query=query, k=5, mode="any")
        self.assertEqual(list(given["tickers"]), ["AMD", "NVDA"])
        given = self.searched(tools.SearchSettings(mode="any"),
                              {"query": query, "tickers": ["AMD"], "k": 10}, scope)
        self.assert_searched(given, query=query, k=10, mode="any")
        self.assertEqual(list(given["tickers"]), ["AMD"])

    def test_the_forms_are_the_scopes(self):
        for forms in (("10-K",), ("10-Q", "10-K"), ("8-K",)):
            with self.subTest(forms=forms):
                given = self.searched(tools.SearchSettings(collapse="exact"),
                                      scope=tools.Scope(("NVDA",), forms))
                self.assertEqual(list(given["forms"]), list(forms))

    def test_read_period_itself_is_not_passed_to_search(self):
        # search_text has `period`, not `read_period` (B8): the setting decides what the
        # tool passes as period and is not itself an argument of the search.
        # `searched` fails on any argument the search does not have, so on this one.
        self.reader(None)
        for flag in (False, True):
            with self.subTest(read_period=flag):
                given = self.searched(tools.SearchSettings(read_period=flag))
                self.assert_searched(given, query="Alpha, BETA?", k=7, period=None)


class PeriodFromTheQueryTests(SettingsTestCase):
    """period=search.read_period(query) if settings.read_period else None."""

    def period_for(self, query, settings):
        recorder = self.recorder([served(0)])
        tools.call(self.db, SCOPE, "search_text", {"query": query, "tickers": ["NVDA"]},
                   "call-period", settings=settings)
        return self.one_call(recorder)

    def test_the_period_is_read_from_the_query_by_rule(self):
        # The readings are SE11's own examples.
        for query, period in (("export licences in the first quarter of 2024", "2024-Q1"),
                              ("charges received in March 2023", "from-2023-03"),
                              ("demand in the fiscal third quarter of 2026", "FY2026-Q3")):
            with self.subTest(query=query):
                given = self.period_for(query, tools.SearchSettings(read_period=True))
                self.assert_searched(given, query=query, k=5, period=period)

    def test_a_query_that_names_no_period_passes_none(self):
        given = self.period_for("main risks", tools.SearchSettings(read_period=True))
        self.assert_searched(given, query="main risks", k=5, period=None)

    def test_read_period_is_asked_once_with_the_query_as_typed(self):
        reader = self.reader("2025-late")
        query = "  Late-2025 EXPORT curbs?  "
        given = self.period_for(query, tools.SearchSettings(read_period=True, mode="any"))
        self.assert_searched(given, query=query, k=5, mode="any", period="2025-late")
        self.assertEqual(reader.call_count, 1)
        asked = reader.call_args
        self.assertEqual(len(asked.args) + len(asked.kwargs), 1)
        self.assertEqual(asked.args[0] if asked.args else asked.kwargs["text"], query)

    def test_without_read_period_no_period_is_passed_and_none_is_read(self):
        reader = self.reader("2024-Q1")
        for settings in (tools.SearchSettings(), tools.SearchSettings(read_period=False, collapse="near"),
                         tools.SearchSettings(mode="any", drop_names=True)):
            with self.subTest(settings=settings):
                given = self.period_for("export licences in the first quarter of 2024", settings)
                self.assertIsNone(given["period"])
                reader.assert_not_called()


class ModelArgumentsTests(SettingsTestCase):
    """B1.2 and ruling F7: the tool keeps its three arguments; nothing else changes either."""

    # Each new name with a value that would be valid for it, and with one that is not.
    NEW_ARGUMENTS = {"mode": "any", "collapse": "near", "keep": "earliest", "drop_names": True,
                     "period": "2024-Q1", "read_period": True, "depth": 50, "period_window": 20,
                     "near_share": 0.5, "forms": ["10-K"], "settings": {"mode": "any"},
                     "vector_query": "alpha", "rrf_k": 10}

    def extras(self):
        for name, value in self.NEW_ARGUMENTS.items():
            yield name, value
            yield name, None
            if name != "period":
                yield name, "2024-Q1"

    def test_validate_refuses_every_new_name(self):
        """DELIBERATE PIN: the argument schema does not change. It passes today."""
        base = {"query": "alpha", "tickers": ["NVDA"]}
        self.assertEqual(tools.validate("search_text", base), dict(base, k=5))
        self.assertEqual(tools.validate("search_text", dict(base, k=10)), dict(base, k=10))
        for name, value in self.extras():
            with self.subTest(argument=name, value=value):
                with self.assertRaises(tools.ToolError) as caught:
                    tools.validate("search_text", dict(base, **{name: value}))
                self.assertEqual(caught.exception.code, "bad_arguments")

    def test_the_model_cannot_pass_a_setting_as_an_argument(self):
        recorder = self.recorder([served(0)])
        self.reader("2024-Q1")
        base = {"query": "alpha", "tickers": ["NVDA"]}
        for settings in (tools.SearchSettings(), tools.SearchSettings(read_period=True, collapse="near")):
            for name, value in self.extras():
                with self.subTest(argument=name, value=value, settings=settings):
                    with self.assertRaises(tools.ToolError) as caught:
                        tools.call(self.db, SCOPE, "search_text", dict(base, **{name: value}),
                                   "call-extra", settings=settings)
                    self.assertEqual(caught.exception.code, "bad_arguments")
        self.assertEqual(recorder.calls, [])

    def test_the_error_codes_and_their_order_are_the_same_with_settings(self):
        recorder = self.recorder([served(0)])
        settings = tools.SearchSettings(mode="any", collapse="near", drop_names=True, read_period=True)
        cases = (
            ("not_a_tool", {"bad": object()}, "unknown_tool"),
            ("search_text", {"query": "", "tickers": ["MISSING"]}, "bad_arguments"),
            ("search_text", {"query": "alpha", "tickers": ["NVDA"], "k": 11}, "bad_arguments"),
            ("search_text", {"query": "alpha", "tickers": ["AMD", "MISSING"]}, "unknown_ticker"),
            ("search_text", {"query": "alpha", "tickers": ["AMD"]}, "out_of_scope"),
        )
        for tool, arguments, code in cases:
            with self.subTest(code=code, arguments=arguments):
                with self.assertRaises(tools.ToolError) as caught:
                    tools.call(self.db, SCOPE, tool, arguments, "call-error", max_chars=0, settings=settings)
                self.assertEqual(caught.exception.code, code)
        # Each was refused before anything was searched.
        self.assertEqual(recorder.calls, [])
        # `too_small` is last. Whether a search ran before it is not stated here:
        # design-v1-s1.md 9.12 decides it before any query, and that is not TL7's to change.
        with self.assertRaises(tools.ToolError) as caught:
            tools.call(self.db, SCOPE, "search_text", {"query": "alpha", "tickers": ["NVDA"]},
                       "call-error", max_chars=0, settings=settings)
        self.assertEqual(caught.exception.code, "too_small")

    def test_a_value_error_of_the_search_is_not_a_tool_error(self):
        """F42: a fault of the server's settings, not of the model's arguments. The settings
        here are valid ones, so the error can only be the search's, and it comes out itself."""
        self.assertFalse(issubclass(tools.ToolError, ValueError))
        for settings in (tools.SearchSettings(), tools.SearchSettings(mode="any", collapse="near"),
                         tools.SearchSettings(read_period=True)):
            with self.subTest(settings=settings):
                error = ValueError("the search refused this")
                recorder = self.recorder(error=error)
                with self.assertRaises(ValueError) as caught:
                    tools.call(self.db, SCOPE, "search_text",
                               {"query": "alpha in the first quarter of 2024", "tickers": ["NVDA"]},
                               "call-fault", settings=settings)
                self.assertIs(caught.exception, error)
                self.assertEqual(len(recorder.calls), 1)


class ServedExactlyTests(SettingsTestCase):
    """Rule 2 of design-v1 section 1 under collapsing: what the result holds and what its
    handles say are exactly the items served; capping, payload and handles do not change."""

    SETTINGS = dict(mode="any", collapse="near", drop_names=True, read_period=True)

    def items(self):
        return [served(0, repeats=REPEATS, similar=SIMILAR), served(1), served(2, repeats=REPEATS)]

    def call(self, call_id="call-served", **limits):
        return tools.call(self.db, SCOPE, "search_text", {"query": "needle", "tickers": ["NVDA"], "k": 10},
                          call_id, settings=tools.SearchSettings(**self.SETTINGS), **limits)

    def test_items_come_back_as_the_search_made_them(self):
        self.recorder(self.items())
        result = self.call()
        self.assertEqual(result, {"items": self.items(), "left_out": None})
        self.assertEqual(set(result["items"][0]), {"kind", "handle", "text", "ticker", "accession", "form",
                                                   "filed", "passage_id", "repeats", "similar"})
        self.assertEqual(set(result["items"][1]), {"kind", "handle", "text", "ticker", "accession", "form",
                                                   "filed", "passage_id"})

    def test_there_is_one_handle_for_each_served_item_and_none_for_a_repeat(self):
        self.recorder(self.items())
        result = self.call()
        self.assertEqual(tools.handles(result), [f"S-{NVDA_K}/{block}@0-11" for block in (0, 1, 2)])
        payload = tools.payload("call-served", "search_text", result).decode("utf-8")
        # The whole payload: the envelope, and each item with its `repeats` and `similar`.
        self.assertEqual(payload, canonical_text({"v": 1, "call_id": "call-served", "tool": "search_text",
                                                  "items": self.items(), "left_out": None}))
        self.assertIn('"similar":{"filings":3,"first_filed":"2023-05-26","last_filed":"2025-11-19"}', payload)
        self.assertEqual(payload.count('"handle"'), 3)
        self.assertEqual(payload.count("S-"), 3)
        self.assertIn('"repeats":{"filings":7,"first_filed":"2022-03-18","last_filed":"2026-02-25",'
                      '"same_as_previous":true}', payload)

    def test_max_items_cuts_whole_items_and_their_handles(self):
        self.recorder(self.items())
        capped = self.call(max_items=2)
        self.assertEqual(capped["items"], self.items()[:2])
        self.assertEqual(set(capped["left_out"]), {"items", "how"})
        self.assertEqual(capped["left_out"]["items"], 1)
        self.assertEqual(tools.handles(capped), [f"S-{NVDA_K}/0@0-11", f"S-{NVDA_K}/1@0-11"])
        self.assertNotIn(f"S-{NVDA_K}/2@0-11", tools.payload("call-served", "search_text", capped).decode())

    def test_max_chars_counts_the_whole_payload_repeats_included(self):
        self.recorder(self.items())
        full = self.call(max_chars=10000)
        # Characters, not bytes: each item's text has one letter of two bytes.
        allowance = len(canonical_text({"v": 1, "call_id": "call-served", "tool": "search_text",
                                        "items": self.items(), "left_out": None}))
        self.assertEqual(len(tools.payload("call-served", "search_text", full).decode("utf-8")), allowance)
        self.assertGreater(len(tools.payload("call-served", "search_text", full)), allowance)
        bare = len(tools.payload("call-served", "search_text",
                                 {"items": [served(0), served(1), served(2)], "left_out": None}).decode("utf-8"))
        self.assertGreater(allowance, bare)
        self.assertEqual(self.call(max_chars=allowance), full)
        one_less = self.call(max_chars=allowance - 1)
        self.assertEqual(one_less["items"], self.items()[:2])
        self.assertEqual(one_less["left_out"]["items"], 1)
        self.assertEqual(tools.handles(one_less), [f"S-{NVDA_K}/0@0-11", f"S-{NVDA_K}/1@0-11"])
        self.assertLessEqual(len(tools.payload("call-served", "search_text", one_less).decode("utf-8")),
                             allowance - 1)
        # A room that would hold the three bare items does not hold them with their repeats.
        self.assertLess(len(self.call(max_chars=bare)["items"]), 3)


class RealSearchTests(SettingsTestCase):
    """End to end on a store row-built with today's columns: only what needs no new table."""

    def call(self, query, settings, scope=SCOPE, k=5):
        return tools.call(self.db, scope, "search_text", {"query": query, "tickers": ["NVDA"], "k": k},
                          "call-real", settings=settings)

    def test_default_settings_give_todays_result(self):
        for query in ("alpha", "alpha beta", "absentword", "gamma"):
            with self.subTest(query=query):
                today = tools.call(self.db, SCOPE, "search_text", {"query": query, "tickers": ["NVDA"]},
                                   "call-real")
                self.assertEqual(self.call(query, tools.SearchSettings()), today)
        self.assertEqual(self.call("absentword", tools.SearchSettings()), {"items": [], "left_out": None})
        self.assertEqual(tools.handles(self.call("alpha beta", tools.SearchSettings())), [f"S-{NVDA_K}/0@0-16"])

    def test_the_any_word_setting_serves_a_passage_that_has_one_of_the_words(self):
        result = self.call("alpha beta", tools.SearchSettings(mode="any"))
        direct = search.search_text(self.db, "alpha beta", ["NVDA"], ("10-K",), k=5, mode="any")
        self.assertEqual(result, {"items": direct, "left_out": None})
        # Both words first, then the passage with one; the other company and the 10-Q stay out.
        self.assertEqual(tools.handles(result), [f"S-{NVDA_K}/0@0-16", f"S-{NVDA_K}/1@0-16"])
        for item in result["items"]:
            block, span = item["handle"].split("/")[1].split("@")
            start, end = map(int, span.split("-"))
            text = self.db.execute("SELECT text FROM block WHERE accession = ? AND ordinal = ?",
                                   (item["accession"], int(block))).fetchone()[0]
            # The handle covers exactly the text served.
            self.assertEqual(text[start:end], item["text"])
            self.assertEqual(set(item), {"kind", "handle", "text", "ticker", "accession", "form",
                                         "filed", "passage_id"})

    def test_the_scopes_forms_still_filter_with_settings(self):
        wide = self.call("beta", tools.SearchSettings(mode="any"), tools.Scope(("NVDA",), ("10-K", "10-Q")))
        self.assertEqual(sorted((item["accession"], item["form"]) for item in wide["items"]),
                         [(NVDA_K, "10-K"), (NVDA_Q, "10-Q")])
        quarterly = self.call("beta", tools.SearchSettings(mode="any"), tools.Scope(("NVDA",), ("10-Q",)))
        self.assertEqual([(item["accession"], item["form"]) for item in quarterly["items"]], [(NVDA_Q, "10-Q")])

    def test_k_and_the_caps_work_as_before_with_settings(self):
        one = self.call("alpha beta", tools.SearchSettings(mode="any"), k=1)
        self.assertEqual((tools.handles(one), one["left_out"]), ([f"S-{NVDA_K}/0@0-16"], None))
        capped = tools.call(self.db, SCOPE, "search_text", {"query": "alpha beta", "tickers": ["NVDA"]},
                            "call-real", max_items=1, settings=tools.SearchSettings(mode="any"))
        self.assertEqual(tools.handles(capped), [f"S-{NVDA_K}/0@0-16"])
        self.assertEqual(capped["left_out"]["items"], 1)


class GetFactsTests(unittest.TestCase):
    """get_facts is unaffected."""

    def test_get_facts_is_the_same_with_settings_and_searches_nothing(self):
        arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC1, hidden=False)])
            output = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, output, [ACC1])
            db = sqlite3.connect(output)
            self.addCleanup(db.close)
            today = tools.call(db, SCOPE, "get_facts", arguments, "call-facts")
            self.assertEqual([item["period_end"] for item in today["items"]], ["2025-01-26", "2026-01-25"])
            one_year = dict(arguments, period_end="2026-01-25")
            recorder = replace_in_search(self, "search_text", Recorder([served(0)]))
            reader = replace_in_search(self, "read_period", mock.Mock(return_value="2024-Q1"))
            for settings in (tools.SearchSettings(),
                             tools.SearchSettings(mode="any", collapse="near", keep="earliest",
                                                  drop_names=True, read_period=True, depth=3,
                                                  period_window=2, near_share=0.1)):
                with self.subTest(settings=settings):
                    self.assertEqual(tools.call(db, SCOPE, "get_facts", arguments, "call-facts",
                                                settings=settings), today)
                    # An argument of get_facts still reaches it: the one year asked for.
                    served_year = tools.call(db, SCOPE, "get_facts", one_year, "call-facts", settings=settings)
                    self.assertEqual(served_year, {"items": today["items"][1:], "left_out": None})
            with self.assertRaises(tools.ToolError) as caught:
                tools.call(db, SCOPE, "get_facts", dict(arguments, metric="absent"), "call-facts",
                           settings=tools.SearchSettings(read_period=True))
            self.assertEqual(caught.exception.code, "unknown_metric")
            self.assertEqual(recorder.calls, [])
            reader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
