"""MC7 and MC8 (design-v1-s2.md, part C, group V; B6 and B8; G4 and G6 of design-v1.md;
rulings F7 and F14): the tool server is built with the settings it serves with and with the
index it serves from, and every call it records names that index.

MC7. `build_app(…, settings=None, index_path=None)`. With neither, today's behaviour. With
`index_path`, the index is opened with the store's fingerprint when the app is built: an
`IndexMismatch` propagates and no app is returned. Settings whose mode is `vector` or
`hybrid` without an index or without an embedder raise `ValueError`. Every `search_text`
call goes through `tools.call(…, settings=<settings with the index>)`. When the store
fingerprint found for a call (MC6) is not the index's `store_sha256`, the call ends with the
error code `index_mismatch` and serves nothing.

MC8. Each call recorded while an index is open is recorded with `index_sha256` = the
index's fingerprint. Calls with no index record null.

Ruling F107 settles the rest:
- MC8 is every call recorded while an index is open, whatever the tool, the mode or the
  disposition; with no index open the key is null (F107.2);
- an index file replaced under a running server changes nothing: the server goes on serving
  from the index it opened and records that index's fingerprint (F107.3);
- `index_mismatch` is for a vector or hybrid `search_text` call only; its payload is the
  server's error form (`{"v": 1, "call_id", "error": {"code", "message"}}`) with the
  message `the store changed; rebuild the index`, recorded as `error` with no handles
  (F107.4). A `get_facts` call, and a search under a keyword mode, are served from the new
  store as before;
- at build the store is checked first, then the embedder's name, then its size; a wrong
  size is `IndexMismatch("embedder")` (F107.5, F107.9);
- a `ValueError` or an `IndexMismatch` raised by the search inside a running server is
  answered in the error form with the code `search_error`, recorded as `error`, and never
  leaves an admitted call unrecorded (F107.8). Its message is not stated and not tested.
  The fault is raised here by a stand-in for `tools.call`, through which every fault of
  the search reaches the server (TL8).

Readings made here: a missing index file is `open_index`'s `FileNotFoundError` (IX2), and a
file that is no index its `IndexMismatch("not_an_index")`: the app is not built.

The store is written row by row (tests/support/s1b.py) and indexed by `index.build` with the
fake embedder at 64 dimensions, wrapped so that a test sees what it was asked. `tools.call`
and the search are the real ones; where a test looks at what `tools.call` was given it is
watched, not replaced. The order of the items expected is worked out here from the store, as
tests/filingqa/index/test_index.py works it out. The application runs on a loopback port, as
in the server's other test modules. No test sleeps, reads a key or reaches beyond 127.0.0.1.

Left untested because nothing settles it: `index_path` together with settings that already
hold an index; whether a missing index or a missing embedder is reported before a mismatch;
the message of `search_error`; `search_error` for a fault of `get_facts`.
"""
import dataclasses
import hashlib
import inspect
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import embed, index, ledger as ledger_module, search, server_mcp, store, tools  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_K1, A_K2, A_Q0, A_Q1, B_K0, B_K1, SCORER_FILINGS, build_store, filing, passage_id)
import httpx2  # noqa: E402
import uvicorn  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the vector tests need it"
TOKEN = "static-bearer-token"
KEY = "live-request-key"
KEY_VARIABLE = "OPENAI_API_KEY"
QUERY = "tariff lithium risks"
SEARCH_ARGUMENTS = {"query": QUERY, "tickers": ["AAA"]}
FACT_ARGUMENTS = {"tickers": ["AAA"], "metric": "revenue", "span": "year"}
AAA_FILINGS = {A_K1, A_Q0, A_K2, A_Q1}
LEADER = passage_id(A_K1, 0, 0, 45)   # "Cobalt sourcing tariff lithium risks persist."
# Another store: the scorer's filings and one more, so that its fingerprint is another and
# every passage of the first store is still in it.
OTHER_FILINGS = SCORER_FILINGS + (
    filing("0000000005-26-000001", "EEE", "10-K", "2026-03-03", ["Freight rates fell after midsummer."]),)
SEARCH_PROPERTIES = {"query", "tickers", "k"}


class ReadyServer(uvicorn.Server):
    def __init__(self, config):
        super().__init__(config)
        self.ready = threading.Event()

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            self.ready.set()


class RunningApp:
    """The application on a loopback port, as in the server's first test module."""

    def __init__(self, app):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.port = self.socket.getsockname()[1]
        config = uvicorn.Config(app, log_level="critical", access_log=False)
        self.server = ReadyServer(config)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True,
        )

    def __enter__(self):
        self.thread.start()
        if not self.server.ready.wait(10):
            self.server.should_exit = True
            self.thread.join(10)
            self.socket.close()
            raise AssertionError("uvicorn did not start")
        return f"http://127.0.0.1:{self.port}/mcp"

    def __exit__(self, exc_type, exc_value, traceback):
        self.server.should_exit = True
        self.thread.join(10)
        self.socket.close()
        if self.thread.is_alive():
            raise AssertionError("uvicorn did not stop")


@asynccontextmanager
async def mcp_session(url, key=KEY):
    headers = {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": key}
    async with httpx2.AsyncClient(headers=headers) as http_client:
        async with streamable_http_client(
            url, http_client=http_client, terminate_on_close=False,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


class AskedEmbedder:
    """The fake embedder, keeping what it is asked: (texts, kind) for every request."""

    def __init__(self, dims=64):
        self._inner = embed.FakeEmbedder(dims)
        self.name, self.dims, self.max_tokens = self._inner.name, self._inner.dims, self._inner.max_tokens
        self.asked = []

    def embed(self, texts, kind):
        self.asked.append((list(texts), kind))
        return self._inner.embed(texts, kind)


class Interrupted(Exception):
    pass


class StoppingEmbedder:
    """The fake embedder, answering one batch and then failing: what a build is left with
    is an interrupted build (F87)."""

    def __init__(self, dims=64):
        self._inner = embed.FakeEmbedder(dims)
        self.name, self.dims, self.max_tokens = self._inner.name, self._inner.dims, self._inner.max_tokens
        self.batches = 0

    def embed(self, texts, kind):
        self.batches += 1
        if self.batches > 1:
            raise Interrupted("stopped after the first batch")
        return self._inner.embed(texts, kind)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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


class IndexedServerCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(KEY_VARIABLE, None)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = build_store(self.root / "store.sqlite", SCORER_FILINGS)
        self.store_sha256 = sha256_file(self.store_path)
        self.pristine = self.root / "pristine.sqlite"   # the store as indexed, to put back
        shutil.copyfile(self.store_path, self.pristine)
        self.index_path = self.build_index(self.store_path, "index.bin")
        self.index_sha256 = sha256_file(self.index_path)
        self.pristine_index = self.root / "pristine-index.bin"   # the index as built, to put back
        shutil.copyfile(self.index_path, self.pristine_index)
        self.embedder = AskedEmbedder(64)
        self.ledger = ledger_module.Ledger(self.root / "ledger.sqlite")
        self.scope = tools.Scope(tickers=("AAA", "BBB"), forms=("10-K", "10-Q"))
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def build_index(self, store_path, name, dims=64):
        out = self.root / name
        index.build(store_path, out, embed.FakeEmbedder(dims))
        return out

    def interrupted_index(self, name="interrupted.bin"):
        """A build of this store stopped after its first batch of four passages."""
        out = self.root / name
        with self.assertRaises(Interrupted):
            index.build(self.store_path, out, StoppingEmbedder(64), batch=4)
        self.assertTrue(out.is_file())
        return out

    def other_store(self, name="other.sqlite"):
        return build_store(self.root / name, OTHER_FILINGS)

    def settings(self, mode="vector", **more):
        return tools.SearchSettings(mode=mode, embedder=self.embedder, **more)

    def build_app(self, settings=None, index_path=None, *, max_calls=12, max_chars=60000, **more):
        """Open the question and build the application with what is given."""
        self.ledger.open_question("q-1", KEY, self.scope, max_calls, max_chars, 300, self.now)
        if settings is not None:
            more["settings"] = settings
        if index_path is not None:
            more["index_path"] = index_path
        return server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: self.now, **more)

    def indexed_app(self, mode="vector", **more):
        return self.build_app(self.settings(mode), self.index_path, **more)

    def replace_file(self, path, source):
        """Put a copy of `source` where `path` is, as a new file (a new inode)."""
        copy = self.root / "incoming.tmp"
        shutil.copyfile(source, copy)
        os.replace(copy, path)

    def expected_ids(self, text, accessions, store_path=None, dims=64):
        """The passages of the given filings, nearest first, then by passage id (IX3, F100)."""
        reference = embedded_texts(self.store_path if store_path is None else store_path)
        fake = embed.FakeEmbedder(dims)
        rows = fake.embed([line for _, _, line in reference], "passage").astype(np.float16).astype(np.float32)
        scores = rows @ fake.embed([text], "query")[0].astype(np.float32)
        pairs = sorted(((identity, float(score)) for (identity, accession, _), score in zip(reference, scores)
                        if accession in accessions), key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower and higher - lower < 1e-4:
                self.fail(f"the test's scores are too close to order: {higher} and {lower}")
        return [identity for identity, _ in pairs]

    def watch_tools_call(self):
        """Let every call through to the real `tools.call` and keep what it was given, by the
        names of its parameters."""
        real = tools.call
        received = []

        def call(*args, **kwargs):
            bound = inspect.signature(real).bind(*args, **kwargs)
            bound.apply_defaults()
            received.append(dict(bound.arguments))
            return real(*args, **kwargs)

        patch = mock.patch.object(tools, "call", side_effect=call)
        patch.start()
        self.addCleanup(patch.stop)
        return received

    def watch_search(self):
        watched = mock.patch.object(search, "search_text", wraps=search.search_text)
        started = watched.start()
        self.addCleanup(watched.stop)
        return started

    def payload(self, response):
        self.assertEqual(len(response.content), 1)
        self.assertEqual(response.content[0].type, "text")
        return json.loads(response.content[0].text)

    def entries(self):
        return self.ledger.entries("q-1")


# ---------------------------------------------------------------------------------------
# MC7: the signature
# ---------------------------------------------------------------------------------------
class BuildAppSignatureTests(unittest.TestCase):
    def test_settings_and_index_path_follow_the_present_parameters_and_default_to_none(self):
        parameters = inspect.signature(server_mcp.build_app).parameters
        self.assertEqual(list(parameters),
                         ["store_path", "ledger", "bearer_token", "clock", "settings", "index_path",
                          "companies", "soft_stop", "quota", "drop_served"])
        for name in ("settings", "index_path"):
            self.assertIsNone(parameters[name].default, name)
            self.assertIs(parameters[name].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD, name)

    def test_the_four_present_parameters_are_as_they_were(self):
        """DELIBERATE PIN. It passes today."""
        parameters = inspect.signature(server_mcp.build_app).parameters
        self.assertEqual(list(parameters)[:4], ["store_path", "ledger", "bearer_token", "clock"])
        for name in ("store_path", "ledger", "bearer_token"):
            self.assertIs(parameters[name].default, inspect.Parameter.empty, name)


class BuildAppIndexStateTests(IndexedServerCase):
    """MC11 gives the caller access to the index opened by build_app."""

    def test_search_index_is_the_open_index_returned_by_open_index(self):
        with closing(index.open_index(self.index_path)) as opened:
            with mock.patch.object(index, "open_index", return_value=opened) as opener:
                app = self.indexed_app()
            opener.assert_called_once()
            self.assertIs(app.state.search_index, opened)
            self.assertFalse(opened._file.closed)

    def test_search_index_is_none_without_an_index(self):
        self.assertIsNone(self.build_app().state.search_index)


# ---------------------------------------------------------------------------------------
# MC7, G6: the server refuses to be built on a mismatch
# ---------------------------------------------------------------------------------------
class RefuseToBuildTests(IndexedServerCase):
    def assert_no_app(self, error, reason=None, **given):
        with self.assertRaises(error) as caught:
            server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: self.now, **given)
        if reason is not None:
            self.assertIsInstance(caught.exception, index.IndexMismatch)
            self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(self.embedder.asked, [])
        return caught.exception

    def test_an_index_built_from_another_store_is_refused_whatever_the_settings(self):
        other_index = self.build_index(self.other_store(), "other-index.bin")
        for settings in (None, tools.SearchSettings(), tools.SearchSettings(mode="any"),
                         self.settings("vector"), self.settings("hybrid")):
            with self.subTest(settings=settings):
                given = {} if settings is None else {"settings": settings}
                self.assert_no_app(index.IndexMismatch, "store_changed", index_path=other_index, **given)

    def test_a_store_rebuilt_after_the_index_was_made_is_refused(self):
        """B6: a store that is rebuilt has a new fingerprint, so its old index is refused."""
        self.replace_file(self.store_path, self.other_store())
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.assert_no_app(index.IndexMismatch, "store_changed", settings=self.settings(mode),
                                   index_path=self.index_path)

    def test_an_index_built_with_another_embedder_is_refused(self):
        other_index = self.build_index(self.store_path, "index-128.bin", dims=128)
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.assert_no_app(index.IndexMismatch, "embedder", settings=self.settings(mode),
                                   index_path=other_index)

    def test_an_embedder_other_than_the_index_s_is_refused(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                other = AskedEmbedder(32)
                self.assert_no_app(index.IndexMismatch, "embedder", index_path=self.index_path,
                                   settings=tools.SearchSettings(mode=mode, embedder=other))
                self.assertEqual(other.asked, [])

    def test_an_embedder_of_the_index_s_size_and_another_name_is_refused(self):
        """Two models of one size are still two models: their vectors are never compared."""
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                other = AskedEmbedder(64)
                other.name = "another-model-64"
                self.assert_no_app(index.IndexMismatch, "embedder", index_path=self.index_path,
                                   settings=tools.SearchSettings(mode=mode, embedder=other))
                self.assertEqual(other.asked, [])

    def test_an_embedder_of_the_index_s_name_and_another_size_is_refused(self):
        """F107.5: after the name, the size; a wrong size is `IndexMismatch("embedder")`."""
        for mode in ("vector", "hybrid"):
            for dims in (32, 63, 128):
                with self.subTest(mode=mode, dims=dims):
                    other = AskedEmbedder(dims)
                    other.name = "fake-64"   # the index's name, and rows of another length
                    self.assert_no_app(index.IndexMismatch, "embedder", index_path=self.index_path,
                                       settings=tools.SearchSettings(mode=mode, embedder=other))
                    self.assertEqual(other.asked, [])

    def test_another_store_is_reported_before_another_embedder(self):
        """F107.5: the store is checked first."""
        other_index = self.build_index(self.other_store(), "other-index-128.bin", dims=128)
        wrong_size = AskedEmbedder(32)
        wrong_size.name = "fake-128"
        for embedder in (self.embedder, wrong_size):   # another name; the name and another size
            for mode in ("vector", "hybrid"):
                with self.subTest(embedder=(embedder.name, embedder.dims), mode=mode):
                    self.assert_no_app(index.IndexMismatch, "store_changed", index_path=other_index,
                                       settings=tools.SearchSettings(mode=mode, embedder=embedder))

    def test_a_file_that_is_no_index_is_refused(self):
        # The store file is no index; an interrupted build is not one until it is finished
        # (F95, F103).
        for path in (self.store_path, self.interrupted_index()):
            for mode in ("vector", "hybrid"):
                with self.subTest(path=path.name, mode=mode):
                    self.assert_no_app(index.IndexMismatch, "not_an_index", settings=self.settings(mode),
                                       index_path=path)

    def test_a_missing_index_file_is_refused(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.assert_no_app(FileNotFoundError, settings=self.settings(mode),
                                   index_path=self.root / "no-such-index.bin")

    def test_a_vector_mode_without_an_index_is_a_value_error(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                error = self.assert_no_app(ValueError, settings=self.settings(mode))
                self.assertNotIsInstance(error, tools.ToolError)

    def test_a_vector_mode_without_an_embedder_is_a_value_error(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.assert_no_app(ValueError, settings=tools.SearchSettings(mode=mode),
                                   index_path=self.index_path)

    def test_a_refusal_writes_nothing_to_the_ledger_and_changes_no_file(self):
        self.ledger.open_question("q-1", KEY, self.scope, 4, 6000, 300, self.now)
        other_index = self.build_index(self.other_store(), "other-index.bin")
        before = (sha256_file(self.store_path), sha256_file(other_index))
        self.assert_no_app(index.IndexMismatch, "store_changed", settings=self.settings(),
                           index_path=other_index)
        self.assertEqual(self.entries(), [])
        self.assertEqual((sha256_file(self.store_path), sha256_file(other_index)), before)

    def test_the_matching_index_and_embedder_build_an_app(self):
        for mode in ("vector", "hybrid", "all", "any"):
            with self.subTest(mode=mode):
                app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: self.now,
                                           settings=self.settings(mode), index_path=self.index_path)
                self.assertIsNotNone(app)
        self.assertEqual(self.embedder.asked, [])   # nothing is embedded to build a server


# ---------------------------------------------------------------------------------------
# F7: what the model is shown and may send does not change
# ---------------------------------------------------------------------------------------
class PublishedSchemaTests(IndexedServerCase):
    async def listed(self, app):
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                return {tool.name: tool for tool in (await session.list_tools()).tools}

    async def test_the_search_tool_s_arguments_are_query_tickers_and_k_in_every_mode(self):
        self.ledger.open_question("q-1", KEY, self.scope, 4, 6000, 300, self.now)
        for mode in ("vector", "hybrid", "any"):
            with self.subTest(mode=mode):
                app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: self.now,
                                           settings=self.settings(mode), index_path=self.index_path)
                by_name = await self.listed(app)
                self.assertEqual(set(by_name), {"get_facts", "search_text"})
                schema = by_name["search_text"].input_schema
                self.assertEqual(set(schema["properties"]), SEARCH_PROPERTIES)
                self.assertEqual(set(schema["required"]), {"query", "tickers"})
                self.assertIs(schema["additionalProperties"], False)
        self.assertEqual(self.entries(), [])

    async def test_both_tools_are_published_exactly_as_by_a_server_without_settings(self):
        self.ledger.open_question("q-1", KEY, self.scope, 4, 6000, 300, self.now)
        plain = await self.listed(server_mcp.build_app(self.store_path, self.ledger, TOKEN,
                                                       clock=lambda: self.now))
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                indexed = await self.listed(server_mcp.build_app(
                    self.store_path, self.ledger, TOKEN, clock=lambda: self.now,
                    settings=self.settings(mode, collapse="near", drop_names=True, read_period=True),
                    index_path=self.index_path))
                self.assertEqual({name: tool.model_dump() for name, tool in indexed.items()},
                                 {name: tool.model_dump() for name, tool in plain.items()})

    async def test_the_model_cannot_choose_the_mode_the_index_or_the_embedder(self):
        searched = self.watch_search()
        app = self.indexed_app("vector")
        extras = (("mode", "all"), ("mode", "hybrid"), ("index", "other.bin"), ("index_path", "other.bin"),
                  ("embedder", "fake-8"), ("rrf_k", 60), ("vector_query", "other words"))
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                responses = [await session.call_tool("search_text", dict(SEARCH_ARGUMENTS, **{name: value}))
                             for name, value in extras]
        for (name, _), response, entry in zip(extras, responses, self.entries(), strict=True):
            with self.subTest(argument=name):
                self.assertTrue(response.is_error)
                self.assertEqual(self.payload(response)["error"]["code"], "bad_arguments")
                self.assertNotIn("items", self.payload(response))
                self.assertEqual((entry["disposition"], entry["handles"]), ("error", []))
        searched.assert_not_called()
        self.assertEqual(self.embedder.asked, [])


# ---------------------------------------------------------------------------------------
# MC7: every search goes through tools.call with the settings and the index
# ---------------------------------------------------------------------------------------
class ServedFromTheIndexTests(IndexedServerCase):
    async def one_search(self, app, arguments=SEARCH_ARGUMENTS):
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                return await session.call_tool("search_text", arguments)

    async def test_a_vector_server_serves_the_passages_nearest_the_query(self):
        response = await self.one_search(self.indexed_app("vector"), dict(SEARCH_ARGUMENTS, k=10))
        self.assertFalse(response.is_error)
        payload = self.payload(response)
        expected = self.expected_ids(QUERY, AAA_FILINGS)
        self.assertEqual(len(expected), 7)
        self.assertEqual([item["passage_id"] for item in payload["items"]], expected)
        self.assertEqual(payload["items"][0]["passage_id"], LEADER)
        self.assertEqual((payload["v"], payload["tool"], payload["left_out"]), (1, "search_text", None))

    async def test_the_scope_and_the_asked_tickers_still_bound_what_is_served(self):
        self.scope = tools.Scope(tickers=("AAA", "BBB"), forms=("10-K",))
        response = await self.one_search(self.indexed_app("vector"),
                                         {"query": QUERY, "tickers": ["BBB", "AAA"], "k": 10})
        payload = self.payload(response)
        self.assertEqual([item["passage_id"] for item in payload["items"]],
                         self.expected_ids(QUERY, {A_K1, A_K2, B_K0, B_K1}))
        self.assertEqual({item["form"] for item in payload["items"]}, {"10-K"})

    async def test_a_hybrid_server_serves_first_the_passage_that_leads_both_lists(self):
        response = await self.one_search(self.indexed_app("hybrid"))
        self.assertFalse(response.is_error)
        payload = self.payload(response)
        self.assertEqual(payload["items"][0]["passage_id"], LEADER)
        self.assertEqual(len(payload["items"]), 5)

    async def test_what_is_recorded_is_what_was_sent(self):
        response = await self.one_search(self.indexed_app("vector"))
        entry, = self.entries()
        payload = self.payload(response)
        self.assertEqual(entry["disposition"], "served")
        self.assertEqual(entry["payload"], response.content[0].text)
        self.assertEqual(entry["call_id"], payload["call_id"])
        self.assertEqual(entry["handles"], [item["handle"] for item in payload["items"]])
        self.assertEqual(len(entry["handles"]), 5)
        self.assertEqual(entry["arguments"], SEARCH_ARGUMENTS)

    async def test_tools_call_is_given_the_settings_with_the_opened_index(self):
        received = self.watch_tools_call()
        given = self.settings("hybrid", collapse="exact", keep="earliest", drop_names=True,
                              read_period=True, depth=40, period_window=20, near_share=0.75, rrf_k=25)
        with RunningApp(self.build_app(given, self.index_path)) as url:
            async with mcp_session(url) as session:
                await session.call_tool("search_text", SEARCH_ARGUMENTS)
                await session.call_tool("search_text", dict(SEARCH_ARGUMENTS, k=2))
        self.assertEqual(len(received), 2)
        for call in received:
            settings = call["settings"]
            self.assertIsInstance(settings, tools.SearchSettings)
            # Every field is the one the server was built with; the index is the opened file.
            self.assertEqual(dataclasses.replace(settings, index=None), given)
            self.assertIs(settings.embedder, self.embedder)
            self.assertIsInstance(settings.index, index.Index)
            self.assertEqual(settings.index.sha256, self.index_sha256)
            self.assertEqual(settings.index.store_sha256, self.store_sha256)
            self.assertEqual((call["tool"], call["scope"]), ("search_text", self.scope))
        self.assertIs(received[0]["settings"].index, received[1]["settings"].index)   # opened once

    async def test_settings_without_an_index_reach_tools_call_as_given(self):
        received = self.watch_tools_call()
        given = tools.SearchSettings(mode="any", depth=40)
        with RunningApp(self.build_app(given)) as url:
            async with mcp_session(url) as session:
                response = await session.call_tool("search_text",
                                                   {"query": "tariff nickel", "tickers": ["AAA"], "k": 10})
        self.assertEqual(received[0]["settings"], given)
        # The any-word setting is what served: no passage holds both words.
        self.assertFalse(response.is_error)
        self.assertEqual(len(self.payload(response)["items"]), 5)

    async def test_the_embedder_is_asked_for_each_query_once_and_for_nothing_else(self):
        queries = ["Which tariff and lithium risks persist?", "nickel hedges", QUERY]
        with RunningApp(self.indexed_app("vector")) as url:
            async with mcp_session(url) as session:
                await session.list_tools()
                for query in queries:
                    await session.call_tool("search_text", {"query": query, "tickers": ["AAA"]})
        self.assertEqual(self.embedder.asked, [([query], "query") for query in queries])

    async def test_calls_that_search_nothing_ask_the_embedder_nothing(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{mode}.sqlite")
                with RunningApp(self.indexed_app(mode)) as url:
                    async with mcp_session(url) as session:
                        await session.call_tool("get_facts", FACT_ARGUMENTS)
                        await session.call_tool("search_text", {"query": QUERY, "tickers": ["ZZZ"]})
                        await session.call_tool("search_text", {"query": QUERY, "tickers": ["GOOGL"]})
                        await session.call_tool("search_text", {"query": "", "tickers": ["AAA"]})
                self.assertEqual([entry["disposition"] for entry in self.entries()],
                                 ["served", "error", "error", "error"])
                self.assertEqual(self.embedder.asked, [])

    async def test_a_keyword_server_never_asks_the_embedder(self):
        for mode in ("all", "any"):
            with self.subTest(mode=mode):
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{mode}.sqlite")
                response = await self.one_search(self.indexed_app(mode))
                self.assertFalse(response.is_error)
        self.assertEqual(self.embedder.asked, [])


# ---------------------------------------------------------------------------------------
# MC8, G4: every recorded call names the index
# ---------------------------------------------------------------------------------------
class RecordedFingerprintTests(IndexedServerCase):
    async def test_a_served_vector_or_hybrid_search_names_the_index_and_the_store(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{mode}.sqlite")
                with RunningApp(self.indexed_app(mode)) as url:
                    async with mcp_session(url) as session:
                        await session.call_tool("search_text", SEARCH_ARGUMENTS)
                        await session.call_tool("search_text", dict(SEARCH_ARGUMENTS, k=1))
                entries = self.entries()
                self.assertEqual([entry["disposition"] for entry in entries], ["served", "served"])
                for entry in entries:
                    self.assertEqual(entry["index_sha256"], self.index_sha256)
                    self.assertEqual(entry["store_sha256"], self.store_sha256)

    async def test_a_server_without_an_index_records_null(self):
        for number, settings in enumerate((None, tools.SearchSettings(),
                                           tools.SearchSettings(mode="any", depth=40))):
            with self.subTest(settings=settings):
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{number}.sqlite")
                with RunningApp(self.build_app(settings)) as url:
                    async with mcp_session(url) as session:
                        await session.call_tool("search_text", {"query": "tariff", "tickers": ["AAA"]})
                        await session.call_tool("get_facts", FACT_ARGUMENTS)
                        await session.call_tool("search_text", {"query": "", "tickers": ["AAA"]})
                entries = self.entries()
                self.assertEqual([entry["disposition"] for entry in entries], ["served", "served", "error"])
                for entry in entries:
                    self.assertIn("index_sha256", entry)
                    self.assertIsNone(entry["index_sha256"])
                    self.assertEqual(entry["store_sha256"], self.store_sha256)

    async def test_two_servers_on_two_indexes_record_each_their_own(self):
        other_index = self.build_index(self.store_path, "index-128.bin", dims=128)
        other_sha256 = sha256_file(other_index)
        self.assertNotEqual(other_sha256, self.index_sha256)
        first = self.indexed_app("vector")
        other_ledger = ledger_module.Ledger(self.root / "ledger-other.sqlite")
        other_ledger.open_question("q-1", KEY, self.scope, 4, 24000, 300, self.now)
        second = server_mcp.build_app(self.store_path, other_ledger, TOKEN, clock=lambda: self.now,
                                      settings=tools.SearchSettings(mode="vector", embedder=AskedEmbedder(128)),
                                      index_path=other_index)
        # Both run at once in this process, and each is asked twice, in turn.
        served = {64: [], 128: []}
        with RunningApp(first) as first_url, RunningApp(second) as second_url:
            for dims, url in ((64, first_url), (128, second_url), (64, first_url), (128, second_url)):
                async with mcp_session(url) as session:
                    served[dims].append(await session.call_tool("search_text", dict(SEARCH_ARGUMENTS, k=10)))
        for dims, responses in served.items():
            for response in responses:
                self.assertFalse(response.is_error)
                self.assertEqual([item["passage_id"] for item in self.payload(response)["items"]],
                                 self.expected_ids(QUERY, AAA_FILINGS, dims=dims))
        self.assertEqual([entry["index_sha256"] for entry in self.entries()], [self.index_sha256] * 2)
        self.assertEqual([entry["index_sha256"] for entry in other_ledger.entries("q-1")], [other_sha256] * 2)


class EveryRecordedCallTests(IndexedServerCase):
    """MC8 as written: "each call recorded while an index is open", whatever the tool, the
    disposition or the mode of the settings."""

    async def test_served_error_and_refused_calls_of_both_tools_name_the_index(self):
        first_three = (("get_facts", FACT_ARGUMENTS), ("get_facts", dict(FACT_ARGUMENTS, span="decade")),
                       ("search_text", {"query": QUERY, "tickers": ["ZZZ"]}))
        # The length of the first three payloads, taken from a server without an index on a
        # ledger of its own (a call id has a fixed length). The question is then given forty
        # characters more than they cost: too few for any payload of a fourth call, which is
        # therefore answered with the fixed budget error and recorded as refused.
        real_ledger = self.ledger
        self.ledger = ledger_module.Ledger(self.root / "ledger-measure.sqlite")
        with RunningApp(self.build_app()) as url:
            async with mcp_session(url) as session:
                for tool, arguments in first_three:
                    await session.call_tool(tool, arguments)
        cost = sum(len(entry["payload"]) for entry in self.entries())
        self.ledger = real_ledger

        app = self.indexed_app("vector", max_chars=cost + 40)
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                for tool, arguments in first_three:
                    await session.call_tool(tool, arguments)
                await session.call_tool("search_text", SEARCH_ARGUMENTS)
        entries = self.entries()
        self.assertEqual([(entry["tool"], entry["disposition"]) for entry in entries],
                         [("get_facts", "served"), ("get_facts", "error"), ("search_text", "error"),
                          ("search_text", "refused")])
        for entry in entries:
            with self.subTest(tool=entry["tool"], disposition=entry["disposition"]):
                self.assertEqual(entry["index_sha256"], self.index_sha256)
                self.assertEqual(entry["store_sha256"], self.store_sha256)

    async def test_an_index_open_under_keyword_settings_or_under_none_is_named_too(self):
        for name, settings in (("none", None), ("all", self.settings("all")), ("any", self.settings("any"))):
            with self.subTest(settings=name):
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{name}.sqlite")
                with RunningApp(self.build_app(settings, self.index_path)) as url:
                    async with mcp_session(url) as session:
                        response = await session.call_tool("search_text", {"query": "tariff", "tickers": ["AAA"]})
                self.assertFalse(response.is_error)
                entry, = self.entries()
                self.assertEqual((entry["disposition"], entry["index_sha256"]), ("served", self.index_sha256))
        self.assertEqual(self.embedder.asked, [])


# ---------------------------------------------------------------------------------------
# MC7, G6: the store changes under a running server
# ---------------------------------------------------------------------------------------
class StoreChangedUnderTheServerTests(IndexedServerCase):
    async def test_a_search_after_the_store_was_replaced_ends_with_index_mismatch(self):
        other = self.other_store()
        other_sha256 = sha256_file(other)
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.replace_file(self.store_path, self.pristine)
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{mode}.sqlite")
                self.embedder.asked.clear()
                app = self.indexed_app(mode)
                searched = self.watch_search()
                with RunningApp(app) as url:
                    async with mcp_session(url) as session:
                        before = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                        asked_before = list(self.embedder.asked)
                        searches_before = searched.call_count
                        self.replace_file(self.store_path, other)
                        after = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                        again = await session.call_tool("search_text", dict(SEARCH_ARGUMENTS, k=1))
                self.assertFalse(before.is_error)
                first, second, third = self.entries()
                for response, entry in ((after, second), (again, third)):
                    self.assertTrue(response.is_error)
                    payload = self.payload(response)
                    # The server's error form, with the code MC7 states; nothing is served.
                    self.assertEqual(set(payload), {"v", "call_id", "error"})
                    self.assertEqual(set(payload["error"]), {"code", "message"})
                    self.assertEqual(payload["error"], {"code": "index_mismatch",
                                                        "message": "the store changed; rebuild the index"})
                    self.assertEqual((payload["v"], payload["call_id"]), (1, entry["call_id"]))
                    self.assertEqual((entry["disposition"], entry["handles"]), ("error", []))
                    self.assertEqual(entry["payload"], response.content[0].text)
                    # MC6 and MC8: the entry names the store found for the call and the index.
                    self.assertEqual(entry["store_sha256"], other_sha256)
                    self.assertEqual(entry["index_sha256"], self.index_sha256)
                self.assertEqual((first["disposition"], first["store_sha256"], first["index_sha256"]),
                                 ("served", self.store_sha256, self.index_sha256))
                # Nothing was searched and nothing embedded for the two refused calls.
                self.assertEqual(searched.call_count, searches_before)
                self.assertEqual(self.embedder.asked, asked_before)
                self.assertEqual(len(asked_before), 1)

    async def test_the_passage_is_in_the_new_store_and_is_still_not_served(self):
        """The replaced store holds every passage the index names: serving from the old
        index would look right and would not be what G6 allows."""
        other = self.other_store()
        self.assertEqual(self.expected_ids(QUERY, AAA_FILINGS, other), self.expected_ids(QUERY, AAA_FILINGS))
        app = self.indexed_app("vector")
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                self.replace_file(self.store_path, other)
                response = await session.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertTrue(response.is_error)
        self.assertNotIn("items", self.payload(response))
        self.assertNotIn(LEADER, response.content[0].text)
        self.assertEqual(self.embedder.asked, [])

    async def test_the_store_put_back_is_served_again(self):
        other = self.other_store()
        app = self.indexed_app("vector")
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                self.replace_file(self.store_path, other)
                refused = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                self.replace_file(self.store_path, self.pristine)
                served = await session.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertTrue(refused.is_error)
        self.assertFalse(served.is_error)
        self.assertEqual([item["passage_id"] for item in self.payload(served)["items"]],
                         self.expected_ids(QUERY, AAA_FILINGS)[:5])
        self.assertEqual([(entry["disposition"], entry["store_sha256"], entry["index_sha256"])
                          for entry in self.entries()],
                         [("error", sha256_file(other), self.index_sha256),
                          ("served", self.store_sha256, self.index_sha256)])

    async def test_an_index_mismatch_leaves_the_question_open(self):
        app = self.indexed_app("vector", max_calls=3)
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                self.replace_file(self.store_path, self.other_store())
                await session.call_tool("search_text", SEARCH_ARGUMENTS)
                state = self.ledger.key_state(KEY, self.now)
        self.assertEqual(state, "live")
        self.assertFalse(self.ledger.spent("q-1"))

    async def test_get_facts_is_served_from_the_new_store_and_is_no_index_mismatch(self):
        """F107.4: `index_mismatch` is for a vector or hybrid `search_text` call only."""
        other = self.other_store()
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.replace_file(self.store_path, self.pristine)
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{mode}.sqlite")
                app = self.indexed_app(mode)
                with RunningApp(app) as url:
                    async with mcp_session(url) as session:
                        self.replace_file(self.store_path, other)
                        served = await session.call_tool("get_facts", FACT_ARGUMENTS)
                        failed = await session.call_tool("get_facts", dict(FACT_ARGUMENTS, span="decade"))
                        refused = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                self.assertFalse(served.is_error)
                self.assertEqual(self.payload(failed)["error"]["code"], "bad_arguments")
                self.assertEqual(self.payload(refused)["error"]["code"], "index_mismatch")
                self.assertEqual([(entry["tool"], entry["disposition"], entry["store_sha256"],
                                   entry["index_sha256"]) for entry in self.entries()],
                                 [("get_facts", "served", sha256_file(other), self.index_sha256),
                                  ("get_facts", "error", sha256_file(other), self.index_sha256),
                                  ("search_text", "error", sha256_file(other), self.index_sha256)])

    async def test_a_keyword_server_holding_an_index_serves_the_new_store(self):
        """F107.4: under a keyword mode, or with no settings, a search does not use the index
        and is served from the store found for the call. The passage served is only in the
        new store."""
        other = self.other_store()
        self.scope = tools.Scope(tickers=("AAA", "EEE"), forms=("10-K", "10-Q"))
        for name, settings in (("none", None), ("all", self.settings("all")), ("any", self.settings("any"))):
            with self.subTest(settings=name):
                self.replace_file(self.store_path, self.pristine)
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{name}.sqlite")
                app = self.build_app(settings, self.index_path)
                with RunningApp(app) as url:
                    async with mcp_session(url) as session:
                        self.replace_file(self.store_path, other)
                        response = await session.call_tool("search_text",
                                                           {"query": "freight rates", "tickers": ["EEE"]})
                self.assertFalse(response.is_error)
                self.assertEqual([item["accession"] for item in self.payload(response)["items"]],
                                 ["0000000005-26-000001"])
                entry, = self.entries()
                self.assertEqual((entry["disposition"], entry["store_sha256"], entry["index_sha256"]),
                                 ("served", sha256_file(other), self.index_sha256))
        self.assertEqual(self.embedder.asked, [])

    async def test_without_an_index_a_replaced_store_is_served_as_before(self):
        """DELIBERATE PIN (MC6): with no index there is nothing to mismatch. It passes today."""
        self.ledger.open_question("q-1", KEY, self.scope, 4, 24000, 300, self.now)
        app = server_mcp.build_app(self.store_path, self.ledger, TOKEN, clock=lambda: self.now)
        other = self.other_store()
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                await session.call_tool("search_text", {"query": "tariff", "tickers": ["AAA"]})
                self.replace_file(self.store_path, other)
                response = await session.call_tool("search_text", {"query": "tariff", "tickers": ["AAA"]})
        self.assertFalse(response.is_error)
        self.assertEqual([(entry["disposition"], entry["store_sha256"]) for entry in self.entries()],
                         [("served", self.store_sha256), ("served", sha256_file(other))])


class SearchErrorTests(IndexedServerCase):
    """F107.8: a `ValueError` or an `IndexMismatch` raised by the search inside a running
    server is answered in the error form with the code `search_error`, recorded as `error`,
    and never leaves an admitted call unrecorded."""

    def faulty_search(self, error):
        """Stand in for `tools.call`: a `search_text` call raises `error`, as `tools.call`
        lets a fault of the search out (TL8); any other call goes to the real one."""
        real = tools.call
        state = {"raise": True}

        def call(db, scope, tool, *args, **kwargs):
            if tool == "search_text" and state["raise"]:
                raise error
            return real(db, scope, tool, *args, **kwargs)

        patch = mock.patch.object(tools, "call", side_effect=call)
        patch.start()
        self.addCleanup(patch.stop)
        return state

    async def test_a_fault_of_the_search_is_answered_as_search_error_and_recorded(self):
        faults = (ValueError("bad rrf_k: 0"), ValueError("store has no text keys"),
                  index.IndexMismatch("embedder"))
        servers = (("vector", lambda: self.indexed_app("vector")),
                   ("hybrid", lambda: self.indexed_app("hybrid")),
                   ("keyword settings", lambda: self.build_app(tools.SearchSettings(mode="any", collapse="near"))),
                   ("no settings", lambda: self.build_app()))
        for number, (name, make) in enumerate(servers):
            for fault in faults:
                with self.subTest(server=name, fault=repr(fault)):
                    self.ledger = ledger_module.Ledger(self.root / f"ledger-{number}-{faults.index(fault)}.sqlite")
                    state = self.faulty_search(fault)
                    with RunningApp(make()) as url:
                        async with mcp_session(url) as session:
                            response = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                            facts = await session.call_tool("get_facts", FACT_ARGUMENTS)
                            state["raise"] = False
                            again = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                    self.assertTrue(response.is_error)
                    payload = self.payload(response)
                    self.assertEqual(set(payload), {"v", "call_id", "error"})
                    self.assertEqual(set(payload["error"]), {"code", "message"})
                    self.assertEqual(payload["error"]["code"], "search_error")
                    self.assertIsInstance(payload["error"]["message"], str)
                    first, second, third = self.entries()
                    self.assertEqual((payload["v"], payload["call_id"]), (1, first["call_id"]))
                    self.assertEqual((first["disposition"], first["handles"]), ("error", []))
                    self.assertEqual(first["payload"], response.content[0].text)
                    self.assertEqual(first["store_sha256"], self.store_sha256)
                    self.assertEqual(first["index_sha256"],
                                     self.index_sha256 if name in ("vector", "hybrid") else None)
                    # The server goes on: the next calls are served, and no call is left
                    # admitted and unrecorded.
                    self.assertFalse(facts.is_error)
                    self.assertFalse(again.is_error)
                    self.assertEqual([entry["disposition"] for entry in (second, third)], ["served", "served"])
                    self.assertEqual(self.ledger.key_state(KEY, self.now), "live")

    async def test_a_tool_error_keeps_its_own_code(self):
        """Only a fault of the search becomes `search_error`: a `ToolError` is answered with
        its own code, as before."""
        self.faulty_search(tools.ToolError("timeout", "The tool query deadline expired"))
        with RunningApp(self.indexed_app("vector")) as url:
            async with mcp_session(url) as session:
                response = await session.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertEqual(self.payload(response)["error"],
                         {"code": "timeout", "message": "The tool query deadline expired"})
        entry, = self.entries()
        self.assertEqual((entry["disposition"], entry["index_sha256"]), ("error", self.index_sha256))


class IndexReplacedTests(IndexedServerCase):
    """F107.3: the server goes on serving from the index it opened and records that index's
    fingerprint. It never serves or records against the replacement."""

    async def replaced_under_the_server(self, replacement, mode="vector"):
        app = self.indexed_app(mode)
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                before = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                self.replace_file(self.index_path, replacement)
                after = await session.call_tool("search_text", SEARCH_ARGUMENTS)
                facts = await session.call_tool("get_facts", FACT_ARGUMENTS)
        self.assertNotEqual(sha256_file(self.index_path), self.index_sha256)   # the file did change
        return before, after, facts

    async def test_an_index_of_another_store_put_in_its_place_is_never_served_or_recorded(self):
        other_index = self.build_index(self.other_store(), "other-index.bin")
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.replace_file(self.index_path, self.pristine_index)
                self.ledger = ledger_module.Ledger(self.root / f"ledger-{mode}.sqlite")
                before, after, facts = await self.replaced_under_the_server(other_index, mode)
                self.assertFalse(after.is_error)
                self.assertFalse(facts.is_error)
                self.assertEqual(self.payload(after)["items"], self.payload(before)["items"])
                self.assertEqual([(entry["disposition"], entry["store_sha256"], entry["index_sha256"])
                                  for entry in self.entries()],
                                 [("served", self.store_sha256, self.index_sha256)] * 3)

    async def test_an_index_of_the_same_store_and_another_size_put_in_its_place_changes_nothing(self):
        """The replacement belongs to the store, so only the server's holding on to the index
        it opened keeps the 64-number embedder and the recorded fingerprint right."""
        other_index = self.build_index(self.store_path, "index-128.bin", dims=128)
        before, after, _ = await self.replaced_under_the_server(other_index)
        self.assertFalse(after.is_error)
        self.assertEqual([item["passage_id"] for item in self.payload(after)["items"]],
                         self.expected_ids(QUERY, AAA_FILINGS)[:5])
        self.assertEqual({entry["index_sha256"] for entry in self.entries()}, {self.index_sha256})
        self.assertEqual({entry["disposition"] for entry in self.entries()}, {"served"})

    async def test_an_index_file_removed_under_the_server_changes_nothing(self):
        app = self.indexed_app("vector")
        with RunningApp(app) as url:
            async with mcp_session(url) as session:
                os.replace(self.index_path, self.root / "moved-away.bin")
                response = await session.call_tool("search_text", SEARCH_ARGUMENTS)
        self.assertFalse(response.is_error)
        entry, = self.entries()
        self.assertEqual((entry["disposition"], entry["index_sha256"]), ("served", self.index_sha256))
        self.assertEqual([item["passage_id"] for item in self.payload(response)["items"]],
                         self.expected_ids(QUERY, AAA_FILINGS)[:5])


if __name__ == "__main__":
    unittest.main()
