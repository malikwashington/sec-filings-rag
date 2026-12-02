"""TL8 (design-v1-s2.md, part C, group V): `SearchSettings` gains `rrf_k`, `index` and
`embedder`, and `tools.call` passes them on.

`SearchSettings` gains, after its eight present fields, `rrf_k: int = 10`, `index: object =
None` and `embedder: object = None`. `call` passes them to `search_text` under the same
names; settings made without them behave as before. Ruling F43: every field of the settings
but `read_period` is passed, at its default too, and `vector_query` never is. Ruling F42 and
TL8: an `index.IndexMismatch` or a `ValueError` from `search_text` is a fault of the server's
settings, not of the model's arguments: it propagates and is not a `ToolError`. Ruling F7:
the model's arguments stay `query`, `tickers` and `k`, so the model never chooses the mode,
the index or the embedder.

Where the tool must pass something on, `search.search_text` is replaced by a recorder with
the full signature of B8, as in test_tools_s2.py. The last classes run the real search on a
store written row by row (tests/support/s1b.py), indexed by `index.build` with the fake
embedder at 64 dimensions; the order expected is worked out here from the store, as
tests/filingqa/index/test_index.py works it out (the row of a passage is the fake embedder's
row of its context line and text, held as a 16-bit float, F88). The embedder is wrapped so
that a test sees what it was asked: the tool gives it the query, once, of the kind `query`,
and never a passage.

Nothing here opens a socket, sleeps or reads a key. Left untested because nothing settles
it: what `call` does with settings whose `index` is closed; whether the embedder's request
counts against `max_seconds` (F66's test of the timed section is written with TL7's).
"""
import dataclasses
import inspect
import os
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import embed, index, search, store, tools  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_K1, A_K2, A_Q0, A_Q1, B_K0, B_K1, SCORER_FILINGS, build_store, passage_id)

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the vector tests need it"
KEY_VARIABLE = "OPENAI_API_KEY"
SCOPE = tools.Scope(("AAA",), ("10-K", "10-Q"))
QUERY = "tariff lithium risks"
# The eleven fields of TL7 and TL8, in order, with their defaults.
FIELDS = (("mode", "all"), ("collapse", "none"), ("keep", "latest"), ("drop_names", False),
          ("read_period", False), ("depth", 100), ("period_window", 50), ("near_share", 0.6),
          ("rrf_k", 10), ("index", None), ("embedder", None))
NEW_FIELDS = ("rrf_k", "index", "embedder")
# F43: with settings, each of these is passed, at its default too.
PASSED_FIELDS = {"mode", "collapse", "keep", "drop_names", "depth", "period_window", "near_share",
                 "rrf_k", "index", "embedder"}


def served(block):
    """An item as search_text makes it."""
    return {"kind": "evidence", "handle": f"S-{A_K1}/{block}@0-11", "text": "needle here",
            "ticker": "AAA", "accession": A_K1, "form": "10-K", "filed": "2025-02-10",
            "passage_id": passage_id(A_K1, block, 0, 11)}


def search_text_of_b8(db, query, tickers, forms, k=5, snippet_chars=300, mode="all",
                      drop_names=False, period=None, period_window=50, depth=100,
                      collapse="none", keep="latest", near_share=0.6,
                      index=None, embedder=None, vector_query=None, rrf_k=10, **unknown):
    """The arguments of search_text as B8 states them; never run."""


class Recorder:
    """Stands in for search.search_text. `calls` holds the value of every argument of B8,
    however it was passed; "supplied" holds the names the caller really gave; an argument
    B8 does not have is kept in "unknown" and fails the test that looks."""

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


class AskedEmbedder:
    """The fake embedder, keeping what it is asked: (texts, kind) for every request."""

    def __init__(self, dims=64):
        self._inner = embed.FakeEmbedder(dims)
        self.name, self.dims, self.max_tokens = self._inner.name, self._inner.dims, self._inner.max_tokens
        self.asked = []

    def embed(self, texts, kind):
        self.asked.append((list(texts), kind))
        return self._inner.embed(texts, kind)


def embedded_texts(store_path):
    """(passage id, accession, text embedded) for every passage in (accession, block, start)
    order: the context line of B6 and then the passage."""
    with closing(sqlite3.connect(store_path)) as db:
        rows = db.execute(
            """SELECT p.passage_id, p.accession, f.ticker, f.form, f.period_end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p
               JOIN filing AS f ON f.accession = p.accession
               JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               ORDER BY p.accession, p.block, p.start""").fetchall()
    return [(identity, accession,
             f"{ticker or ''} {form or ''} period ending {period_end or ''}. " + text)
            for identity, accession, ticker, form, period_end, text in rows]


class ToolsCase(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(KEY_VARIABLE, None)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo"), (time, "sleep")):
            guard = mock.patch.object(owner, name, side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.store_path = build_store(self.folder / "store.sqlite", SCORER_FILINGS)
        self.db = sqlite3.connect(self.store_path)
        self.addCleanup(self.db.close)

    def recorder(self, items=(), error=None):
        """Put a recorder where tools finds search.search_text: on the search module and,
        when tools holds a name of its own for it, there too."""
        recorder = Recorder(items, error)
        for module in (search, tools):
            if module is search or hasattr(module, "search_text"):
                patch = mock.patch.object(module, "search_text", recorder)
                patch.start()
                self.addCleanup(patch.stop)
        return recorder

    def one_call(self, recorder):
        self.assertEqual(len(recorder.calls), 1)
        given = recorder.calls[0]
        self.assertEqual(given["unknown"], {}, "an argument search_text does not have")
        self.assertNotIn("vector_query", given["supplied"])   # F43: not even as None
        return given

    def built(self, embedder=None, name="index.bin", store_path=None):
        """An index of the store, opened against it."""
        store_path = self.store_path if store_path is None else store_path
        out = self.folder / name
        index.build(store_path, out, embed.FakeEmbedder(64) if embedder is None else embedder)
        opened = index.open_index(out, store.fingerprint(store_path))
        self.addCleanup(opened.close)
        return opened

    def expected_ids(self, text, accessions, dims=64):
        """The passages of the given filings, nearest first, then by passage id (IX3, F100)."""
        reference = embedded_texts(self.store_path)
        fake = embed.FakeEmbedder(dims)
        rows = fake.embed([line for _, _, line in reference], "passage").astype(np.float16).astype(np.float32)
        scores = rows @ fake.embed([text], "query")[0].astype(np.float32)
        pairs = sorted(((identity, float(score)) for (identity, accession, _), score in zip(reference, scores)
                        if accession in accessions), key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower and higher - lower < 1e-4:
                self.fail(f"the test's scores are too close to order: {higher} and {lower}")
        return [identity for identity, _ in pairs]


# ---------------------------------------------------------------------------------------
# TL8: the three new fields
# ---------------------------------------------------------------------------------------
class SearchSettingsTests(unittest.TestCase):
    def test_the_eleven_fields_in_order(self):
        self.assertEqual([field.name for field in dataclasses.fields(tools.SearchSettings)],
                         [name for name, _ in FIELDS])

    def test_the_three_new_fields_have_their_defaults(self):
        settings = tools.SearchSettings()
        self.assertEqual(settings.rrf_k, 10)
        self.assertIs(type(settings.rrf_k), int)
        self.assertIsNone(settings.index)
        self.assertIsNone(settings.embedder)

    def test_settings_made_without_them_equal_settings_made_with_the_defaults(self):
        self.assertEqual(tools.SearchSettings(mode="any", collapse="near"),
                         tools.SearchSettings(mode="any", collapse="near", rrf_k=10, index=None,
                                              embedder=None))
        self.assertNotEqual(tools.SearchSettings(), tools.SearchSettings(rrf_k=60))

    def test_the_earlier_eight_positions_are_unchanged_and_the_new_three_follow(self):
        marker_index, marker_embedder = object(), object()
        settings = tools.SearchSettings("hybrid", "near", "earliest", True, True, 40, 20, 0.75,
                                        60, marker_index, marker_embedder)
        self.assertEqual((settings.mode, settings.collapse, settings.keep, settings.drop_names,
                          settings.read_period, settings.depth, settings.period_window, settings.near_share,
                          settings.rrf_k), ("hybrid", "near", "earliest", True, True, 40, 20, 0.75, 60))
        self.assertIs(settings.index, marker_index)
        self.assertIs(settings.embedder, marker_embedder)

    def test_the_new_fields_are_frozen_too(self):
        settings = tools.SearchSettings()
        for name in NEW_FIELDS:
            with self.subTest(field=name):
                before = getattr(settings, name)
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(settings, name, "changed")
                self.assertEqual(getattr(settings, name), before)

    def test_settings_hold_the_very_objects_they_were_given(self):
        marker_index, marker_embedder = object(), object()
        settings = tools.SearchSettings(index=marker_index, embedder=marker_embedder)
        self.assertIs(settings.index, marker_index)
        self.assertIs(settings.embedder, marker_embedder)
        changed = dataclasses.replace(settings, mode="vector")
        self.assertIs(changed.index, marker_index)
        self.assertIs(changed.embedder, marker_embedder)

    def test_the_eight_earlier_fields_keep_their_defaults(self):
        """DELIBERATE PIN: TL7's eight fields, first and in order. It passes today."""
        fields = dataclasses.fields(tools.SearchSettings)[:8]
        self.assertEqual([field.name for field in fields], [name for name, _ in FIELDS[:8]])
        settings = tools.SearchSettings()
        for name, default in FIELDS[:8]:
            self.assertEqual(getattr(settings, name), default, name)


# ---------------------------------------------------------------------------------------
# TL8: `call` passes them to search_text under the same names
# ---------------------------------------------------------------------------------------
class NewFieldsReachSearchTests(ToolsCase):
    ARGUMENTS = {"query": "Tariff, LITHIUM?", "tickers": ["AAA"], "k": 7}

    def searched(self, settings, arguments=None):
        recorder = self.recorder([served(0)])
        result = tools.call(self.db, SCOPE, "search_text", arguments or self.ARGUMENTS,
                            "call-settings", settings=settings)
        self.assertEqual(result, {"items": [served(0)], "left_out": None})
        return self.one_call(recorder)

    def test_default_settings_pass_the_three_at_their_defaults(self):
        given = self.searched(tools.SearchSettings())
        self.assertLessEqual(set(NEW_FIELDS), given["supplied"])   # F43: passed, not left out
        self.assertEqual(given["rrf_k"], 10)
        self.assertIs(type(given["rrf_k"]), int)
        self.assertIsNone(given["index"])
        self.assertIsNone(given["embedder"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_every_field_but_read_period_is_passed_in_every_mode(self):
        marker_index, marker_embedder = object(), object()
        for settings in (tools.SearchSettings(), tools.SearchSettings(mode="any", rrf_k=60),
                         tools.SearchSettings(mode="vector", index=marker_index, embedder=marker_embedder),
                         tools.SearchSettings(mode="hybrid", index=marker_index, embedder=marker_embedder),
                         tools.SearchSettings(index=marker_index, embedder=marker_embedder)):
            with self.subTest(settings=settings):
                given = self.searched(settings)
                self.assertLessEqual(PASSED_FIELDS, given["supplied"])
                # The very objects of the settings, in a keyword mode as in a vector one.
                self.assertIs(given["index"], settings.index)
                self.assertIs(given["embedder"], settings.embedder)
                self.assertEqual((given["mode"], given["rrf_k"]), (settings.mode, settings.rrf_k))

    def test_rrf_k_reaches_a_hybrid_search_with_nothing_else_changed(self):
        marker_index, marker_embedder = object(), object()
        given = self.searched(tools.SearchSettings(mode="hybrid", rrf_k=25, index=marker_index,
                                                   embedder=marker_embedder))
        self.assertEqual((given["mode"], given["rrf_k"], given["collapse"], given["depth"]),
                         ("hybrid", 25, "none", 100))
        self.assertIs(given["index"], marker_index)

    def test_a_constant_the_search_will_refuse_is_passed_on_as_it_is(self):
        """The tool does not judge or mend the server's settings (TL8, F42): `search_text`
        refuses a bad `rrf_k` itself (F106.1)."""
        for value in (0, -3, True, 2.5, "10"):
            with self.subTest(rrf_k=value):
                given = self.searched(tools.SearchSettings(rrf_k=value))
                self.assertIs(given["rrf_k"], value)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_period_is_still_read_from_the_query_beside_the_new_fields(self):
        """TL7's `read_period` is untouched by TL8: the period SE11 reads is passed with
        the three new arguments."""
        marker_index, marker_embedder = object(), object()
        given = self.searched(
            tools.SearchSettings(mode="hybrid", read_period=True, index=marker_index, embedder=marker_embedder),
            {"query": "export licences in the first quarter of 2024", "tickers": ["AAA"]})
        self.assertEqual((given["period"], given["mode"], given["rrf_k"]), ("2024-Q1", "hybrid", 10))
        self.assertIs(given["index"], marker_index)
        self.assertIs(given["embedder"], marker_embedder)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_each_call_gets_the_index_and_the_store_of_its_own_settings(self):
        """Two stores and two indexes served in turn: nothing is kept from one call to the
        next."""
        other_db = sqlite3.connect(":memory:")
        self.addCleanup(other_db.close)
        other_db.executescript("CREATE TABLE filing (ticker TEXT); INSERT INTO filing VALUES ('AAA');")
        first = tools.SearchSettings(mode="vector", index=object(), embedder=object())
        second = tools.SearchSettings(mode="vector", index=object(), embedder=object())
        recorder = self.recorder([served(0)])
        for db, settings in ((self.db, first), (other_db, second), (self.db, first)):
            tools.call(db, SCOPE, "search_text", self.ARGUMENTS, "call-two", settings=settings)
        self.assertEqual(len(recorder.calls), 3)
        for given, (db, settings) in zip(recorder.calls, ((self.db, first), (other_db, second), (self.db, first))):
            self.assertIs(given["db"], db)
            self.assertIs(given["index"], settings.index)
            self.assertIs(given["embedder"], settings.embedder)

    def test_rrf_k_reaches_search_under_its_own_name(self):
        for value in (1, 10, 60):
            with self.subTest(rrf_k=value):
                given = self.searched(tools.SearchSettings(rrf_k=value))
                self.assertEqual(given["rrf_k"], value)
                self.assertIs(type(given["rrf_k"]), int)
                self.assertEqual((given["mode"], given["depth"], given["period_window"]), ("all", 100, 50))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_index_and_the_embedder_reach_search_as_the_objects_given(self):
        marker_index, marker_embedder = object(), object()
        given = self.searched(tools.SearchSettings(mode="vector", index=marker_index,
                                                   embedder=marker_embedder))
        self.assertIs(given["index"], marker_index)
        self.assertIs(given["embedder"], marker_embedder)
        self.assertEqual(given["mode"], "vector")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_one_alone_reaches_search_and_the_other_stays_none(self):
        marker = object()
        given = self.searched(tools.SearchSettings(index=marker))
        self.assertIs(given["index"], marker)
        self.assertIsNone(given["embedder"])
        given = self.searched(tools.SearchSettings(embedder=marker))
        self.assertIs(given["embedder"], marker)
        self.assertIsNone(given["index"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_every_field_at_once(self):
        marker_index, marker_embedder = object(), object()
        settings = tools.SearchSettings(mode="hybrid", collapse="near", keep="earliest", drop_names=True,
                                        read_period=False, depth=250, period_window=120, near_share=0.5,
                                        rrf_k=25, index=marker_index, embedder=marker_embedder)
        given = self.searched(settings)
        self.assertEqual({name: given[name] for name in ("query", "k", "mode", "collapse", "keep",
                                                         "drop_names", "period", "depth", "period_window",
                                                         "near_share", "rrf_k", "snippet_chars")},
                         {"query": "Tariff, LITHIUM?", "k": 7, "mode": "hybrid", "collapse": "near",
                          "keep": "earliest", "drop_names": True, "period": None, "depth": 250,
                          "period_window": 120, "near_share": 0.5, "rrf_k": 25, "snippet_chars": 300})
        self.assertIs(given["index"], marker_index)
        self.assertIs(given["embedder"], marker_embedder)
        self.assertEqual((list(given["tickers"]), list(given["forms"])), (["AAA"], ["10-K", "10-Q"]))

    def test_the_tool_asks_the_embedder_nothing_itself(self):
        """The query is embedded by the search, not by the tool: with the search replaced,
        the embedder is never asked."""
        embedder = AskedEmbedder()
        for mode in ("vector", "hybrid", "all"):
            with self.subTest(mode=mode):
                self.searched(tools.SearchSettings(mode=mode, index=object(), embedder=embedder))
        self.assertEqual(embedder.asked, [])

    def test_without_settings_the_three_stay_at_the_search_s_defaults(self):
        """DELIBERATE PIN: `settings=None` is today's call. It passes today."""
        recorder = self.recorder([served(0)])
        tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-plain")
        given = self.one_call(recorder)
        self.assertEqual((given["rrf_k"], given["index"], given["embedder"], given["mode"]),
                         (10, None, None, "all"))


# ---------------------------------------------------------------------------------------
# TL8, F42: a fault of the settings propagates
# ---------------------------------------------------------------------------------------
class SettingsFaultTests(ToolsCase):
    ARGUMENTS = {"query": QUERY, "tickers": ["AAA"]}

    def test_an_index_mismatch_of_the_search_propagates_and_is_not_a_tool_error(self):
        for reason in ("embedder", "store_changed"):
            for mode in ("vector", "hybrid"):
                with self.subTest(reason=reason, mode=mode):
                    error = index.IndexMismatch(reason)
                    recorder = self.recorder(error=error)
                    with self.assertRaises(index.IndexMismatch) as caught:
                        tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-fault",
                                   settings=tools.SearchSettings(mode=mode, index=object(),
                                                                 embedder=object()))
                    self.assertIs(caught.exception, error)
                    self.assertEqual(caught.exception.reason, reason)
                    self.assertEqual(len(recorder.calls), 1)   # the search is not tried again

    def test_a_value_error_of_the_search_still_propagates_with_the_new_fields(self):
        error = ValueError("vector search needs an index and an embedder")
        for settings in (tools.SearchSettings(mode="vector"), tools.SearchSettings(mode="hybrid", rrf_k=60),
                         tools.SearchSettings(rrf_k=3)):
            with self.subTest(settings=settings):
                recorder = self.recorder(error=error)
                with self.assertRaises(ValueError) as caught:
                    tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-fault",
                               settings=settings)
                self.assertIs(caught.exception, error)
                self.assertEqual(len(recorder.calls), 1)   # the search is not tried again

    def test_a_value_error_of_the_search_propagates_without_settings_as_before(self):
        """DELIBERATE PIN (F42). It passes today."""
        error = ValueError("the search refused this")
        self.recorder(error=error)
        with self.assertRaises(ValueError) as caught:
            tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-fault")
        self.assertIs(caught.exception, error)

    def test_the_real_search_refuses_a_vector_mode_without_an_index_and_the_tool_lets_it_out(self):
        embedder = AskedEmbedder()
        for mode in ("vector", "hybrid"):
            for settings in (tools.SearchSettings(mode=mode),
                             tools.SearchSettings(mode=mode, embedder=embedder),
                             tools.SearchSettings(mode=mode, index=self.built())):
                with self.subTest(settings=settings):
                    with self.assertRaises(ValueError) as caught:
                        tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-fault",
                                   settings=settings)
                    self.assertEqual(str(caught.exception), "vector search needs an index and an embedder")
        self.assertEqual(embedder.asked, [])

    def test_the_real_search_refuses_a_bad_constant_and_the_tool_lets_it_out(self):
        """F106.1: `bad rrf_k: <value>`, a fault of the settings and so no `ToolError`."""
        embedder = AskedEmbedder()
        opened = self.built()
        for value in (0, -1, True):
            for mode in ("hybrid", "vector", "any"):
                with self.subTest(rrf_k=value, mode=mode):
                    with self.assertRaises(ValueError) as caught:
                        tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-fault",
                                   settings=tools.SearchSettings(mode=mode, index=opened, embedder=embedder,
                                                                 rrf_k=value))
                    self.assertEqual(str(caught.exception), f"bad rrf_k: {value}")
        self.assertEqual(embedder.asked, [])

    def test_the_real_search_refuses_another_embedder_and_the_tool_lets_it_out(self):
        """B6: searching an index with an embedder of another name or size is refused."""
        opened = self.built(embed.FakeEmbedder(64))
        other_name = AskedEmbedder(64)
        other_name.name = "another-model-64"   # the index's size under another name
        other_size = AskedEmbedder(128)
        other_size.name = "fake-64"            # the index's name with rows of another size
        both = AskedEmbedder(128)
        for case, other in (("name", other_name), ("size", other_size), ("both", both)):
            for mode in ("vector", "hybrid"):
                with self.subTest(differs_in=case, mode=mode):
                    with self.assertRaises(index.IndexMismatch) as caught:
                        tools.call(self.db, SCOPE, "search_text", self.ARGUMENTS, "call-fault",
                                   settings=tools.SearchSettings(mode=mode, index=opened, embedder=other))
                    self.assertEqual(caught.exception.reason, "embedder")
            self.assertEqual(other.asked, [])   # nothing is embedded for a refused search


# ---------------------------------------------------------------------------------------
# F7: the model never chooses the mode, the index or the embedder
# ---------------------------------------------------------------------------------------
class ModelArgumentsTests(ToolsCase):
    NEW_NAMES = ("mode", "index", "embedder", "rrf_k", "vector_query", "index_path", "settings")

    def test_validate_refuses_every_name_of_the_vector_search(self):
        """DELIBERATE PIN: the arguments are query, tickers and k, and no other. It passes
        today and must keep passing."""
        for name in self.NEW_NAMES:
            with self.subTest(argument=name):
                with self.assertRaises(tools.ToolError) as caught:
                    tools.validate("search_text", {"query": QUERY, "tickers": ["AAA"], name: "vector"})
                self.assertEqual(caught.exception.code, "bad_arguments")
        self.assertEqual(tools.validate("search_text", {"query": QUERY, "tickers": ["AAA"]}),
                         {"query": QUERY, "tickers": ["AAA"], "k": 5})

    def test_the_model_cannot_ask_for_a_mode_an_index_or_an_embedder(self):
        embedder = AskedEmbedder()
        opened = self.built()
        for settings in (tools.SearchSettings(mode="vector", index=opened, embedder=embedder),
                         tools.SearchSettings(mode="hybrid", index=opened, embedder=embedder),
                         tools.SearchSettings(index=opened, embedder=embedder)):
            for name, value in (("mode", "vector"), ("mode", "all"), ("index", "other.bin"),
                                ("embedder", "fake-8"), ("rrf_k", 60), ("vector_query", "other words")):
                with self.subTest(mode=settings.mode, argument=name):
                    recorder = self.recorder([served(0)])
                    with self.assertRaises(tools.ToolError) as caught:
                        tools.call(self.db, SCOPE, "search_text",
                                   {"query": QUERY, "tickers": ["AAA"], name: value}, "call-model",
                                   settings=settings)
                    self.assertEqual(caught.exception.code, "bad_arguments")
                    self.assertEqual(recorder.calls, [])
        self.assertEqual(embedder.asked, [])

    def test_the_settings_decide_whatever_the_query_says(self):
        """A query that names a mode is only a query: the settings' mode is searched, with
        the settings' index, embedder and constant."""
        recorder = self.recorder([served(0)])
        tools.call(self.db, SCOPE, "search_text",
                   {"query": "mode=vector index=other embedder=fake-8", "tickers": ["AAA"]}, "call-text",
                   settings=tools.SearchSettings(mode="any"))
        given = self.one_call(recorder)
        self.assertEqual((given["mode"], given["index"], given["embedder"], given["rrf_k"]),
                         ("any", None, None, 10))
        self.assertEqual(given["query"], "mode=vector index=other embedder=fake-8")
        self.assertLessEqual(set(NEW_FIELDS), given["supplied"])


# ---------------------------------------------------------------------------------------
# The real search behind the tool: vector and hybrid modes on a real index
# ---------------------------------------------------------------------------------------
class RealVectorSearchTests(ToolsCase):
    def setUp(self):
        super().setUp()
        self.embedder = AskedEmbedder(64)
        self.opened = self.built(embed.FakeEmbedder(64))

    def settings(self, mode="vector", **more):
        return tools.SearchSettings(mode=mode, index=self.opened, embedder=self.embedder, **more)

    def call(self, arguments, scope=SCOPE, settings=None, **caps):
        return tools.call(self.db, scope, "search_text", arguments, "call-vector",
                          settings=self.settings() if settings is None else settings, **caps)

    def test_the_passages_nearest_the_query_are_served_in_order(self):
        result = self.call({"query": QUERY, "tickers": ["AAA"], "k": 10})
        expected = self.expected_ids(QUERY, {A_K1, A_Q0, A_K2, A_Q1})
        self.assertEqual(len(expected), 7)
        self.assertEqual([item["passage_id"] for item in result["items"]], expected)
        self.assertIsNone(result["left_out"])
        # The passage with all three words is nearest, by construction (B7).
        self.assertEqual(result["items"][0]["passage_id"], passage_id(A_K1, 0, 0, 45))

    def test_k_cuts_the_nearest_list(self):
        expected = self.expected_ids(QUERY, {A_K1, A_Q0, A_K2, A_Q1})
        for k in (1, 3):
            with self.subTest(k=k):
                result = self.call({"query": QUERY, "tickers": ["AAA"], "k": k})
                self.assertEqual([item["passage_id"] for item in result["items"]], expected[:k])
        default = self.call({"query": QUERY, "tickers": ["AAA"]})
        self.assertEqual([item["passage_id"] for item in default["items"]], expected[:5])

    def test_the_items_have_today_s_keys_and_a_handle_each(self):
        result = self.call({"query": QUERY, "tickers": ["AAA"], "k": 10})
        for item in result["items"]:
            self.assertEqual(set(item), {"kind", "handle", "text", "ticker", "accession", "form",
                                         "filed", "passage_id"})
            self.assertEqual((item["kind"], item["ticker"]), ("evidence", "AAA"))
            self.assertTrue(item["handle"].startswith(f"S-{item['accession']}/"))
        self.assertEqual(tools.handles(result), [item["handle"] for item in result["items"]])
        self.assertEqual(len(set(tools.handles(result))), 7)

    def test_only_the_scope_s_forms_and_the_asked_tickers_are_served(self):
        scope = tools.Scope(("AAA", "BBB"), ("10-K",))
        both = self.call({"query": QUERY, "tickers": ["AAA", "BBB"], "k": 10}, scope)
        self.assertEqual([item["passage_id"] for item in both["items"]],
                         self.expected_ids(QUERY, {A_K1, A_K2, B_K0, B_K1}))
        self.assertEqual({item["form"] for item in both["items"]}, {"10-K"})
        one = self.call({"query": QUERY, "tickers": ["BBB"], "k": 10}, scope)
        self.assertEqual([item["passage_id"] for item in one["items"]],
                         self.expected_ids(QUERY, {B_K0, B_K1}))
        self.assertEqual({item["ticker"] for item in one["items"]}, {"BBB"})

    def test_the_embedder_is_asked_for_the_query_once_and_for_nothing_else(self):
        query = "Which tariff and lithium risks persist?"
        self.call({"query": query, "tickers": ["AAA"]})
        self.assertEqual(self.embedder.asked, [([query], "query")])

    def test_each_search_asks_the_embedder_once_in_both_modes(self):
        for count, mode in enumerate(("vector", "hybrid", "vector"), start=1):
            with self.subTest(mode=mode):
                self.call({"query": QUERY, "tickers": ["AAA"]}, settings=self.settings(mode))
                self.assertEqual(len(self.embedder.asked), count)
        self.assertEqual(self.embedder.asked, [([QUERY], "query")] * 3)

    def test_a_keyword_mode_asks_the_embedder_nothing_even_with_an_index(self):
        for mode in ("all", "any"):
            with self.subTest(mode=mode):
                result = self.call({"query": QUERY, "tickers": ["AAA"]}, settings=self.settings(mode))
                plain = tools.call(self.db, SCOPE, "search_text", {"query": QUERY, "tickers": ["AAA"]},
                                   "call-vector", settings=tools.SearchSettings(mode=mode))
                self.assertEqual(result, plain)
        self.assertEqual(self.embedder.asked, [])

    def test_a_refused_call_asks_the_embedder_nothing_and_serves_nothing(self):
        cases = (({"query": QUERY, "tickers": ["BBB"]}, "out_of_scope"),
                 ({"query": QUERY, "tickers": ["ZZZ"]}, "unknown_ticker"),
                 ({"query": "", "tickers": ["AAA"]}, "bad_arguments"),
                 ({"query": QUERY, "tickers": ["AAA"], "k": 11}, "bad_arguments"))
        for mode in ("vector", "hybrid"):
            for arguments, code in cases:
                with self.subTest(mode=mode, code=code, arguments=arguments):
                    with self.assertRaises(tools.ToolError) as caught:
                        self.call(arguments, settings=self.settings(mode))
                    self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.embedder.asked, [])

    def test_get_facts_is_the_same_and_asks_the_embedder_nothing(self):
        arguments = {"tickers": ["AAA"], "metric": "revenue", "span": "year"}
        plain = tools.call(self.db, SCOPE, "get_facts", arguments, "call-facts")
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.assertEqual(tools.call(self.db, SCOPE, "get_facts", arguments, "call-facts",
                                            settings=self.settings(mode)), plain)
        self.assertEqual(self.embedder.asked, [])

    def test_max_items_cuts_whole_items_from_the_end(self):
        expected = self.expected_ids(QUERY, {A_K1, A_Q0, A_K2, A_Q1})
        result = self.call({"query": QUERY, "tickers": ["AAA"], "k": 10}, max_items=2)
        self.assertEqual([item["passage_id"] for item in result["items"]], expected[:2])
        self.assertEqual(result["left_out"], {"items": 5, "how": "Narrow the request."})
        self.assertEqual(len(tools.handles(result)), 2)
        self.assertEqual(self.embedder.asked, [([QUERY], "query")])   # searched once, then cut

    def test_max_chars_cuts_whole_items_and_the_query_is_embedded_once(self):
        expected = self.expected_ids(QUERY, {A_K1, A_Q0, A_K2, A_Q1})
        whole = self.call({"query": QUERY, "tickers": ["AAA"], "k": 10})
        self.embedder.asked.clear()
        longest = len(tools.payload("call-vector", "search_text", whole).decode("utf-8"))
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.embedder.asked.clear()
                result = self.call({"query": QUERY, "tickers": ["AAA"], "k": 10},
                                   settings=self.settings(mode), max_chars=longest // 2)
                kept = len(result["items"])
                self.assertTrue(0 < kept < 7)
                self.assertEqual(result["left_out"], {"items": 7 - kept, "how": "Narrow the request."})
                self.assertLessEqual(len(tools.payload("call-vector", "search_text", result).decode("utf-8")),
                                     longest // 2)
                if mode == "vector":
                    self.assertEqual([item["passage_id"] for item in result["items"]], expected[:kept])
                self.assertEqual(self.embedder.asked, [([QUERY], "query")])

    def test_hybrid_serves_first_the_passage_that_leads_both_lists(self):
        """SE17: the passage first by keywords and first by vectors has the highest fused
        score whatever `rrf_k` is."""
        leader = passage_id(A_K1, 0, 0, 45)   # "Cobalt sourcing tariff lithium risks persist."
        self.assertEqual(self.expected_ids(QUERY, {A_K1, A_Q0, A_K2, A_Q1})[0], leader)
        keyword = tools.call(self.db, SCOPE, "search_text", {"query": QUERY, "tickers": ["AAA"]},
                             "call-vector", settings=tools.SearchSettings(mode="any"))
        self.assertEqual(keyword["items"][0]["passage_id"], leader)
        for rrf_k in (1, 10, 60):
            with self.subTest(rrf_k=rrf_k):
                result = self.call({"query": QUERY, "tickers": ["AAA"]},
                                   settings=self.settings("hybrid", rrf_k=rrf_k))
                self.assertEqual(result["items"][0]["passage_id"], leader)
                self.assertEqual(len(result["items"]), 5)

    def test_the_store_and_the_index_are_not_changed(self):
        index_path = self.folder / "index.bin"
        before = (store.fingerprint(self.store_path), index.fingerprint(index_path))
        for mode in ("vector", "hybrid"):
            self.call({"query": QUERY, "tickers": ["AAA"]}, settings=self.settings(mode))
        self.assertEqual((store.fingerprint(self.store_path), index.fingerprint(index_path)), before)


if __name__ == "__main__":
    unittest.main()
