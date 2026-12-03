"""CL14 to CL17 (design-v1-s2.md, part C, group V) as the rulings leave them: the `index`
command, and the vector options of `search`, `score` and `serve-mcp`.

CL14. `filingqa index --store FILE --out FILE --embedder NAME [--batch N] [--progress]`
calls `embed.load_embedder(NAME)` and `index.build` and prints the build report as one
canonical JSON line, exit 0. The report has exactly the eight keys of the frozen index
tests (ruling F103; `over_limit` and `--max-over-limit-share` went with F93). With
`--progress`, `embedded <done>/<total>` goes to stderr after each batch. A store that is not
a file prints `no store: <path>`, exit 1. Nothing is written on failure.

CL15. `search --mode` also accepts `vector` and `hybrid`; `--index FILE` and `--embedder
NAME` are then required (exit 1 without them); `--rrf-k N` defaults to 10. The index is
opened with the store's fingerprint; an `IndexMismatch` prints `index mismatch: <reason>`,
exit 1. Ruling F34: the line's `options` gains `index_sha256`, `embedder` and `rrf_k` only
when `--index` or a vector mode is given; without them the keys are group R's.

CL16. `score --index FILE --embedder NAME` are passed to `scorer.run` (the embedder through
`load_embedder`); one without the other exits 1; the audit object gains `index_sha256` and
`embedder`, only then (F34).

CL17. `serve-mcp` builds a `tools.SearchSettings` from `--mode all|any|vector|hybrid`
(default `all`), `--collapse`, `--keep`, `--drop-names`, `--read-period`, with the embedder
from `--embedder` when given, and passes it and `--index` to `build_app`. With none of these
flags the server is today's. The line printed at start gains `"search"`: the settings' plain
fields, the embedder's name and the index fingerprint.

Ruling F101: every embedder named here is a fake (`fake`, `fake-64`, ...); no test names the
real model. A made-up `OPENAI_API_KEY` is set for every test, and it must appear in nothing
a command prints and in no file a command writes (F85); a connection attempted by any test
is an error. Every request to the fake embedder is counted, whoever makes it: a search in
a vector or hybrid mode asks for its query once, and nothing else asks for anything (F90,
F96, F106.2).
Ruling F69: the command finds `search.search_text` and `scorer.run` through their modules
when it runs, which lets recorders stand in for them; `server_mcp.build_app` and
`uvicorn.run` are replaced the same way, as tests/filingqa/cli/test_cli.py already does.

Other lanes add options to these commands today. Nothing here states the whole key set of
`options`, of the audit object or of the start line when a flag of this file is given, nor
the whole list of what `scorer.run` or `build_app` is passed: only the keys and arguments of
CL14 to CL17, and that group R's six option keys are still there.

Ruling F107 settles the rest:
- the start line has a `search` object only when a search flag was typed; it names the
  embedder under `embedder` (null when none) and the index under `index_sha256` (F107.6);
- `--rrf-k` must be 1 or more and may be typed alone; `--index` and `--embedder` go
  together in every mode (`give --index and --embedder together`, exit 1); a missing index
  file prints `no index: <path>`, exit 1; `search`, `score` and `serve-mcp` print
  `index mismatch: <reason>` and exit 1 on a refused index, `serve-mcp` with no start
  line (F107.7);
- `index` writes nothing only for a failure before any embedding (F107.9).

Left untested because nothing settles it: whether `--rrf-k` typed alone adds `options` or
reaches the search; the words printed for `--rrf-k 0` and for a vector mode typed with
neither `--index` nor `--embedder` (only: exit 1, nothing searched or served); `score`
with an index file that is missing (the recorder in place of `scorer.run` cannot tell
whether the command or the scorer finds it); `index_sha256` in the start line when no
index is given; whether F106.10 changes `serve-mcp`'s default `--mode` (CL17's `all` is
what is tested).
"""
import inspect
import io
import json
import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import cli, embed, index, scorer, search, server_mcp, store, tools  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_K1, A_K2, A_Q0, A_Q1, SCORER_FILINGS, build_store, canonical_text, filing, passage_id,
    scorer_store, sha256_file)

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the vector tests need it"
KEY_VARIABLE = "OPENAI_API_KEY"
REPORT_KEYS = {"passages", "filings", "dims", "embedder", "seconds", "bytes", "store_sha256",
               "index_sha256"}
GROUP_R_OPTIONS = {"collapse": "none", "keep": "latest", "drop_names": False, "period": None,
                   "depth": 100, "period_window": 50}
INDEX_OPTIONS = {"index_sha256", "embedder", "rrf_k"}
QUERY = "tariff lithium risks"
AAA_FILINGS = {A_K1, A_Q0, A_K2, A_Q1}
LEADER = passage_id(A_K1, 0, 0, 45)   # "Cobalt sourcing tariff lithium risks persist."
OTHER_FILINGS = SCORER_FILINGS + (
    filing("0000000005-26-000001", "EEE", "10-K", "2026-03-03", ["Freight rates fell after midsummer."]),)
# The plain fields of the settings a server is started with, at their defaults (TL7, TL8).
PLAIN_SETTINGS = {"mode": "all", "collapse": "none", "keep": "latest", "drop_names": False,
                  "read_period": False, "depth": 100, "period_window": 50, "near_share": 0.6,
                  "rrf_k": 10}
TOKEN = "token-from-the-environment"
MADE_UP_KEY = "sk-made-up-for-the-cli-tests-4Tq8Zx1Lw6"


class Interrupted(Exception):
    pass


def invoke(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = cli.main(argv)
    for printed in (stdout.getvalue(), stderr.getvalue()):
        if MADE_UP_KEY in printed:
            raise AssertionError("a command printed the embedding key")
    return result, stdout.getvalue(), stderr.getvalue()


def served(block):
    """An item as search_text makes it."""
    return {"kind": "evidence", "handle": f"S-{A_K1}/{block}@0-11", "text": "needle here",
            "ticker": "AAA", "accession": A_K1, "form": "10-K", "filed": "2025-02-10",
            "passage_id": passage_id(A_K1, block, 0, 11)}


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


class SearchRecorder:
    """Stands in for search.search_text, with the arguments of B8. An argument B8 does not
    have is kept in "unknown"; this file does not look at it."""

    def __init__(self, items=()):
        self.items = list(items)
        self.calls = []

    def __call__(self, db, query, tickers, forms, k=5, snippet_chars=300, mode="all",
                 drop_names=False, period=None, period_window=50, depth=100,
                 collapse="none", keep="latest", near_share=0.6,
                 index=None, embedder=None, vector_query=None, rrf_k=10, **unknown):
        given = dict(locals())
        del given["self"]
        self.calls.append(given)
        return [dict(item) for item in self.items]


class RunRecorder:
    """Stands in for scorer.run, with the arguments of SC13 and SC14. It returns a result of
    today's shape and, when an index is given, SC14's two keys."""

    INDEX_SHA256 = "d" * 64

    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def __call__(self, store_path, questions_path, cases_path=None, gold_path=None, aliases_path=None,
                 ks=(5, 10), variants=None, index_path=None, embedder=None, **unknown):
        given = dict(locals())
        del given["self"]
        self.calls.append(given)
        if self.error is not None:
            raise self.error
        result = {
            "scorer_version": 1, "mode": "any", "ks": list(ks),
            "store_sha256": "a" * 64, "questions_sha256": "b" * 64, "cases_sha256": None,
            "gold_sha256": None, "questions": [],
            "summary": {"total": {"questions": 0, "scored": 0, "skipped": {}}},
            "cases": None, "gold": None,
        }
        if variants is not None:
            result["variants"] = {name: {"options": {}, "gold": {"rows": [], "entries": {}, "by_style": {},
                                                               "by_topic": {}},
                                         "repetition": {"style": "paraphrase", "k": 5, "lists": 0,
                                                        "with_repeat": 0, "with_near": 0, "mean_distinct": None},
                                         "period": {}} for name in variants}
        if index_path is not None:
            result["index_sha256"] = self.INDEX_SHA256
            result["embedder"] = getattr(embedder, "name", None)
        return result


class CliCase(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ[KEY_VARIABLE] = MADE_UP_KEY
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo")):
            guard = mock.patch.object(owner, name, side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.addCleanup(self.assert_no_file_holds_the_key)
        self.store_path = scorer_store(self.folder)
        self.store_sha256 = sha256_file(self.store_path)
        # Every request made to a fake embedder, by a command or by a function it calls.
        self.embedded = []
        self.stop_after = None
        self.real_embed = real_embed = embed.FakeEmbedder.embed
        case = self

        def counted(embedder, texts, kind):
            if case.stop_after is not None and len(case.embedded) >= case.stop_after:
                raise Interrupted("the embedder stopped")
            case.embedded.append((list(texts), kind))
            return real_embed(embedder, texts, kind)

        counting = mock.patch.object(embed.FakeEmbedder, "embed", counted)
        counting.start()
        self.addCleanup(counting.stop)

    def assert_no_file_holds_the_key(self):
        for path in self.folder.rglob("*"):
            if path.is_file():
                self.assertNotIn(MADE_UP_KEY.encode(), path.read_bytes(), path.name)

    def built(self, name="index.bin", dims=64, store_path=None):
        """An index of the store, built by the function the command calls. The requests it
        made are forgotten: `embedded` holds what happens after."""
        out = self.folder / name
        index.build(self.store_path if store_path is None else store_path, out, embed.FakeEmbedder(dims))
        self.embedded.clear()
        return out

    def interrupted(self, name="interrupted.bin"):
        """A build of the store that stopped after its first batch of four passages (F87)."""
        out = self.folder / name
        self.stop_after = 1
        with self.assertRaises(Interrupted):
            index.build(self.store_path, out, embed.FakeEmbedder(64), batch=4)
        self.stop_after = None
        self.assertEqual([len(texts) for texts, _ in self.embedded], [4])
        self.embedded.clear()
        return out

    def other_store(self):
        return build_store(self.folder / "other.sqlite", OTHER_FILINGS)

    def expected_ids(self, text, accessions, dims=64):
        """The passages of the given filings, nearest first, then by passage id (IX3, F100)."""
        reference = embedded_texts(self.store_path)
        fake = embed.FakeEmbedder(dims)
        rows = self.real_embed(fake, [line for _, _, line in reference], "passage")
        rows = rows.astype(np.float16).astype(np.float32)
        scores = rows @ self.real_embed(fake, [text], "query")[0].astype(np.float32)
        pairs = sorted(((identity, float(score)) for (identity, accession, _), score in zip(reference, scores)
                        if accessions is None or accession in accessions),
                       key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower and higher - lower < 1e-4:
                self.fail(f"the test's scores are too close to order: {higher} and {lower}")
        return [identity for identity, _ in pairs]

    def files(self):
        return sorted(path.name for path in self.folder.iterdir())


# ---------------------------------------------------------------------------------------
# CL14: the `index` command
# ---------------------------------------------------------------------------------------
class IndexCommandTests(CliCase):
    def setUp(self):
        super().setUp()
        self.out = self.folder / "index.bin"

    def run_index(self, *arguments, embedder="fake-64", out=None, store_path=None):
        return invoke(["index", "--store", str(self.store_path if store_path is None else store_path),
                       "--out", str(self.out if out is None else out), "--embedder", embedder, *arguments])

    def test_it_prints_the_build_report_as_one_canonical_json_line(self):
        code, stdout, stderr = self.run_index()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        self.assertTrue(stdout.endswith("\n"))
        report = json.loads(stdout)
        self.assertEqual(stdout, canonical_text(report) + "\n")
        # Revised 2026-12-02: the command adds what the embedding cost (rebuild audit item 10).
        self.assertEqual(set(report), REPORT_KEYS | {"embedding"})

    def test_the_report_is_the_build_s(self):
        code, stdout, _ = self.run_index()
        self.assertEqual(code, 0)
        report = json.loads(stdout)
        self.assertEqual({key: report[key] for key in REPORT_KEYS - {"seconds"}}, {
            "passages": 14, "filings": 8, "dims": 64, "embedder": "fake-64",
            "bytes": self.out.stat().st_size, "store_sha256": self.store_sha256,
            "index_sha256": sha256_file(self.out)})
        self.assertIsInstance(report["seconds"], (int, float))
        self.assertGreaterEqual(report["seconds"], 0)

    def test_the_file_written_is_an_index_of_that_store_and_that_embedder(self):
        self.assertEqual(self.run_index()[0], 0)
        opened = index.open_index(self.out, self.store_sha256, "fake-64")
        self.addCleanup(opened.close)
        self.assertEqual((opened.meta["passages"], opened.dims, opened.embedder), ("14", 64, "fake-64"))
        vector = self.real_embed(embed.FakeEmbedder(64), [QUERY], "query")[0]
        self.assertEqual([identity for identity, _ in index.nearest(opened, vector)],
                         self.expected_ids(QUERY, None))
        # Each passage was asked for once, as a passage, and nothing else was asked.
        self.assertEqual([text for texts, _ in self.embedded for text in texts],
                         [line for _, _, line in embedded_texts(self.store_path)])
        self.assertEqual({kind for _, kind in self.embedded}, {"passage"})

    def test_the_embedder_is_the_one_named(self):
        for name, dims in (("fake", 16), ("fake-128", 128)):
            with self.subTest(embedder=name):
                out = self.folder / f"{name}.bin"
                code, stdout, stderr = self.run_index(embedder=name, out=out)
                self.assertEqual((code, stderr), (0, ""))
                report = json.loads(stdout)
                self.assertEqual((report["embedder"], report["dims"]), (f"fake-{dims}", dims))
                index.open_index(out, self.store_sha256, f"fake-{dims}").close()

    def test_without_progress_stderr_is_empty(self):
        self.assertEqual(self.run_index("--batch", "3")[2], "")

    def test_progress_is_one_line_on_stderr_after_each_batch(self):
        code, stdout, stderr = self.run_index("--progress", "--batch", "4")
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "embedded 4/14\nembedded 8/14\nembedded 12/14\nembedded 14/14\n")
        self.assertEqual(stdout.count("\n"), 1)
        self.assertEqual(json.loads(stdout)["passages"], 14)

    def test_the_default_batch_is_256(self):
        """Fourteen passages are one batch; 300 are two, of 256 and 44."""
        code, _, stderr = self.run_index("--progress")
        self.assertEqual((code, stderr), (0, "embedded 14/14\n"))
        many = build_store(self.folder / "many.sqlite", [
            filing(f"0000000007-26-{number:06d}", "MANY", "10-K", "2026-03-01",
                   [f"Item{number} covers segment{number} results."]) for number in range(300)])
        code, _, stderr = self.run_index("--progress", store_path=many, out=self.folder / "many.bin")
        self.assertEqual((code, stderr), (0, "embedded 256/300\nembedded 300/300\n"))

    def test_a_batch_of_one_embeds_one_passage_at_a_time(self):
        code, _, stderr = self.run_index("--progress", "--batch", "1")
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "".join(f"embedded {done}/14\n" for done in range(1, 15)))

    def test_a_store_that_is_not_a_file_is_refused_and_nothing_is_written(self):
        folder = self.folder / "a-folder"
        folder.mkdir()
        for missing in (self.folder / "no-such-store.sqlite", folder):
            with self.subTest(store=missing.name):
                code, stdout, stderr = self.run_index(store_path=missing)
                self.assertEqual((code, stdout, stderr), (1, "", f"no store: {missing}\n"))
                self.assertFalse(self.out.exists())
        self.assertFalse((self.folder / "no-such-store.sqlite").exists())

    def test_an_unknown_embedder_is_refused_and_nothing_is_written(self):
        before = self.files()
        for name in ("nope", "fake-0", "FAKE"):
            with self.subTest(embedder=name):
                code, stdout, stderr = self.run_index(embedder=name)
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn(f"unknown embedder: {name}", stderr)
                self.assertEqual(self.files(), before)

    def test_store_out_and_embedder_are_required(self):
        whole = ["--store", str(self.store_path), "--out", str(self.out), "--embedder", "fake-64"]
        for position, option in ((0, "--store"), (2, "--out"), (4, "--embedder")):
            with self.subTest(missing=option):
                code, stdout, stderr = invoke(["index", *whole[:position], *whole[position + 2:]])
                self.assertEqual((code, stdout), (1, ""))
                self.assertIn(option, stderr)
                self.assertFalse(self.out.exists())
        # With all three the same command works: the refusals above are of the missing one.
        self.assertEqual(invoke(["index", *whole])[0], 0)

    def test_a_batch_that_is_not_a_number_is_a_usage_error(self):
        code, stdout, _ = self.run_index("--batch", "many")
        self.assertEqual((code, stdout), (1, ""))
        self.assertFalse(self.out.exists())
        self.assertEqual(self.run_index("--batch", "7")[0], 0)

    def test_run_again_on_a_finished_index_it_reports_the_same_file(self):
        """F96: building onto a finished index of the same store and model returns the report."""
        first = json.loads(self.run_index()[1])
        data = self.out.read_bytes()
        self.assertEqual(sum(len(texts) for texts, _ in self.embedded), 14)
        self.embedded.clear()
        code, stdout, stderr = self.run_index("--progress")
        # No request is made, so nothing is paid twice and there is no batch to report.
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.embedded, [])
        second = json.loads(stdout)
        self.assertEqual({key: second[key] for key in REPORT_KEYS - {"seconds"}},
                         {key: first[key] for key in REPORT_KEYS - {"seconds"}})
        self.assertEqual(self.out.read_bytes(), data)

    def test_an_interrupted_build_at_out_is_finished_without_asking_twice(self):
        """F87, F107.9: the batch answered before the interruption stays in the file and
        the command asks only for the ten passages after it."""
        self.interrupted(self.out.name)
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.out, self.store_sha256)
        self.assertEqual(caught.exception.reason, "not_an_index")
        code, stdout, stderr = self.run_index("--progress", "--batch", "4")
        self.assertEqual((code, stderr), (0, "embedded 8/14\nembedded 12/14\nembedded 14/14\n"))
        reference = [line for _, _, line in embedded_texts(self.store_path)]
        self.assertEqual([text for texts, _ in self.embedded for text in texts], reference[4:])
        self.assertEqual({kind for _, kind in self.embedded}, {"passage"})
        self.assertEqual(json.loads(stdout)["passages"], 14)
        opened = index.open_index(self.out, self.store_sha256, "fake-64")
        self.addCleanup(opened.close)
        vector = self.real_embed(embed.FakeEmbedder(64), [QUERY], "query")[0]
        self.assertEqual([identity for identity, _ in index.nearest(opened, vector)],
                         self.expected_ids(QUERY, None))

    def test_out_holding_an_index_of_another_embedder_or_store_is_built_again_from_the_start(self):
        """F103: vectors of two models or two stores are never mixed."""
        self.assertEqual(self.run_index()[0], 0)
        self.embedded.clear()
        code, stdout, stderr = self.run_index("--progress", embedder="fake-128")
        self.assertEqual((code, stderr), (0, "embedded 14/14\n"))
        report = json.loads(stdout)
        self.assertEqual((report["embedder"], report["dims"], report["passages"]), ("fake-128", 128, 14))
        self.assertEqual(sum(len(texts) for texts, _ in self.embedded), 14)
        index.open_index(self.out, self.store_sha256, "fake-128").close()
        other = self.other_store()
        self.embedded.clear()
        code, stdout, stderr = self.run_index("--progress", embedder="fake-128", store_path=other)
        self.assertEqual((code, stderr), (0, "embedded 15/15\n"))
        self.assertEqual(json.loads(stdout)["store_sha256"], sha256_file(other))
        self.assertEqual([text for texts, _ in self.embedded for text in texts],
                         [line for _, _, line in embedded_texts(other)])
        index.open_index(self.out, sha256_file(other), "fake-128").close()

    def test_the_store_is_not_changed(self):
        self.assertEqual(self.run_index("--progress", "--batch", "5")[0], 0)
        self.assertEqual(sha256_file(self.store_path), self.store_sha256)

    def test_the_index_it_writes_is_what_the_search_command_reads(self):
        self.assertEqual(self.run_index()[0], 0)
        code, stdout, stderr = invoke(["search", "--store", str(self.store_path), "--query", QUERY,
                                       "--mode", "vector", "--index", str(self.out),
                                       "--embedder", "fake-64", "--k", "3"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual([item["passage_id"] for item in json.loads(stdout)["items"]],
                         self.expected_ids(QUERY, None)[:3])


# ---------------------------------------------------------------------------------------
# CL15: search --mode vector|hybrid --index --embedder --rrf-k
# ---------------------------------------------------------------------------------------
class SearchCase(CliCase):
    def setUp(self):
        super().setUp()
        self.index_path = self.built()
        self.index_sha256 = sha256_file(self.index_path)

    def search(self, *arguments, query=QUERY):
        return invoke(["search", "--store", str(self.store_path), "--query", query, *arguments])

    def with_index(self, mode, *arguments, index_path=None, embedder="fake-64", query=QUERY):
        return self.search("--mode", mode, "--index", str(index_path or self.index_path),
                           "--embedder", embedder, *arguments, query=query)

    def recorder(self, items=()):
        recorder = SearchRecorder(items)
        patch = mock.patch.object(search, "search_text", recorder)
        patch.start()
        self.addCleanup(patch.stop)
        return recorder


class SearchVectorOptionsTests(SearchCase):
    """What reaches search_text, seen by a recorder in its place."""

    def test_the_mode_the_index_and_the_embedder_reach_search(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                recorder = self.recorder([served(0)])
                code, stdout, stderr = self.with_index(mode)
                self.assertEqual((code, stderr), (0, ""))
                given, = recorder.calls
                self.assertEqual((given["mode"], given["query"], given["k"]), (mode, QUERY, 5))
                # The index is the file, opened against this store.
                self.assertIsInstance(given["index"], index.Index)
                self.assertEqual((given["index"].sha256, given["index"].store_sha256),
                                 (self.index_sha256, self.store_sha256))
                # The embedder is the one the name loads.
                self.assertIsInstance(given["embedder"], embed.FakeEmbedder)
                self.assertEqual((given["embedder"].name, given["embedder"].dims), ("fake-64", 64))
                self.assertEqual(json.loads(stdout)["items"], [served(0)])

    def test_rrf_k_defaults_to_ten_and_is_passed_as_typed(self):
        for arguments, expected in (((), 10), (("--rrf-k", "60"), 60), (("--rrf-k", "1"), 1)):
            with self.subTest(arguments=arguments):
                recorder = self.recorder([served(0)])
                code, stdout, stderr = self.with_index("hybrid", *arguments)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(recorder.calls[0]["rrf_k"], expected)
                self.assertIs(type(recorder.calls[0]["rrf_k"]), int)
                self.assertEqual(json.loads(stdout)["options"]["rrf_k"], expected)

    def test_the_other_options_reach_search_beside_them(self):
        recorder = self.recorder([served(0)])
        code, _, stderr = self.with_index("hybrid", "--rrf-k", "25", "--collapse", "near", "--keep", "earliest",
                                          "--drop-names", "--period", "FY2026-Q3", "--depth", "250",
                                          "--period-window", "120", "--tickers", "AAA", "BBB",
                                          "--forms", "10-K", "--k", "9", "--snippet-chars", "40")
        self.assertEqual((code, stderr), (0, ""))
        given, = recorder.calls
        self.assertEqual({name: given[name] for name in ("mode", "rrf_k", "collapse", "keep", "drop_names",
                                                         "period", "depth", "period_window", "k",
                                                         "snippet_chars")},
                         {"mode": "hybrid", "rrf_k": 25, "collapse": "near", "keep": "earliest",
                          "drop_names": True, "period": "FY2026-Q3", "depth": 250, "period_window": 120,
                          "k": 9, "snippet_chars": 40})
        self.assertEqual((list(given["tickers"]), list(given["forms"])), (["AAA", "BBB"], ["10-K"]))
        self.assertEqual(given["index"].sha256, self.index_sha256)

    def test_the_line_s_options_gain_the_fingerprint_the_embedder_and_the_constant(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.recorder([served(0)])
                code, stdout, stderr = self.with_index(mode)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(stdout.count("\n"), 1)
                report = json.loads(stdout)
                self.assertEqual(stdout, canonical_text(report) + "\n")
                self.assertEqual((report["mode"], report["query"]), (mode, QUERY))
                options = report["options"]
                self.assertEqual({key: options[key] for key in INDEX_OPTIONS},
                                 {"index_sha256": self.index_sha256, "embedder": "fake-64", "rrf_k": 10})
                # Group R's six keys are there too, at their defaults.
                self.assertEqual({key: options[key] for key in GROUP_R_OPTIONS}, GROUP_R_OPTIONS)

    def test_the_fingerprint_is_the_index_file_s_own(self):
        self.recorder([served(0)])
        other = self.built("index-128.bin", dims=128)
        report = json.loads(self.with_index("vector", index_path=other, embedder="fake-128")[1])
        self.assertEqual((report["options"]["index_sha256"], report["options"]["embedder"]),
                         (sha256_file(other), "fake-128"))
        self.assertEqual(report["options"]["index_sha256"], index.fingerprint(other))
        self.assertNotEqual(report["options"]["index_sha256"], self.store_sha256)

    def test_an_index_given_with_a_keyword_mode_is_reported_too(self):
        """F34: the three keys are added when `--index` or a vector mode is given."""
        for mode in ("all", "any"):
            with self.subTest(mode=mode):
                recorder = self.recorder([served(0)])
                code, stdout, stderr = self.with_index(mode)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(recorder.calls[0]["mode"], mode)
                options = json.loads(stdout)["options"]
                self.assertEqual({key: options[key] for key in INDEX_OPTIONS},
                                 {"index_sha256": self.index_sha256, "embedder": "fake-64", "rrf_k": 10})

    def test_without_an_index_or_a_vector_mode_the_three_keys_are_absent(self):
        """DELIBERATE PIN (F34): group R's flags alone add group R's keys. It passes today."""
        self.recorder([served(0)])
        for arguments in (("--collapse", "near"), ("--mode", "any", "--depth", "40")):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(INDEX_OPTIONS & set(json.loads(stdout)["options"]), set())
        self.assertNotIn("options", json.loads(self.search()[1]))

    def test_a_vector_mode_with_neither_the_index_nor_the_embedder_exits_one(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                recorder = self.recorder([served(0)])
                code, stdout, stderr = self.search("--mode", mode)
                self.assertEqual((code, stdout), (1, ""))
                self.assertNotEqual(stderr, "")
                self.assertEqual(recorder.calls, [])
        # With both, the same command searches.
        self.recorder([served(0)])
        self.assertEqual(self.with_index("vector")[0], 0)

    def test_the_index_and_the_embedder_go_together_in_every_mode(self):
        """F107.7."""
        for mode in ("all", "any", "vector", "hybrid"):
            for arguments in (("--index", str(self.index_path)), ("--embedder", "fake-64")):
                with self.subTest(mode=mode, alone=arguments[0]):
                    recorder = self.recorder([served(0)])
                    self.assertEqual(self.search("--mode", mode, *arguments),
                                     (1, "", "give --index and --embedder together\n"))
                    self.assertEqual(recorder.calls, [])
        recorder = self.recorder([served(0)])
        self.assertEqual(self.search("--index", str(self.index_path), "--collapse", "near")[2],
                         "give --index and --embedder together\n")
        self.assertEqual(recorder.calls, [])

    def test_rrf_k_may_be_typed_alone(self):
        """F107.7: without an index and under a keyword mode it is no error, and it does not
        bring the index's keys into the line (F34)."""
        for arguments in (("--rrf-k", "25"), ("--rrf-k", "1", "--mode", "any"),
                          ("--rrf-k", "60", "--collapse", "near")):
            with self.subTest(arguments=arguments):
                recorder = self.recorder([served(0)])
                code, stdout, stderr = self.search(*arguments)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(len(recorder.calls), 1)
                report = json.loads(stdout)
                self.assertEqual(report["items"], [served(0)])
                self.assertEqual({"index_sha256", "embedder"} & set(report.get("options", {})), set())

    def test_text_output_is_unchanged_in_a_vector_mode(self):
        self.recorder([served(0)])
        code, stdout, stderr = self.with_index("vector", "--text")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout, f"1\tAAA\t10-K\t2025-02-10\tS-{A_K1}/0@0-11\tneedle here\n")


class SearchIndexMismatchTests(SearchCase):
    """An `IndexMismatch` prints `index mismatch: <reason>`, exit 1. The search is the real
    one here: the design does not say whether the command or the search finds the mismatch."""

    def test_rrf_k_must_be_one_or_more(self):
        """F107.7. The search is the real one, which refuses such a constant too (F106.1)."""
        for value in ("0", "-1", "-10"):
            for arguments in (("--mode", "hybrid", "--index", str(self.index_path), "--embedder", "fake-64"),
                              ("--mode", "vector", "--index", str(self.index_path), "--embedder", "fake-64"),
                              ("--mode", "any"), ()):
                with self.subTest(rrf_k=value, arguments=arguments[:2]):
                    code, stdout, stderr = self.search(*arguments, "--rrf-k", value)
                    self.assertEqual((code, stdout), (1, ""))
                    self.assertNotEqual(stderr, "")
        self.assertEqual(self.with_index("hybrid", "--rrf-k", "1")[0], 0)

    def test_a_missing_index_file_is_named(self):
        """F107.7."""
        folder = self.folder / "a-folder"
        folder.mkdir()
        for missing in (self.folder / "no-such-index.bin", folder):
            for mode in ("vector", "hybrid", "any", "all"):
                with self.subTest(index=missing.name, mode=mode):
                    self.assertEqual(self.with_index(mode, index_path=missing),
                                     (1, "", f"no index: {missing}\n"))
        self.assertFalse((self.folder / "no-such-index.bin").exists())

    def test_an_index_of_another_store_is_refused(self):
        other_index = self.built("other-index.bin", store_path=self.other_store())
        for mode in ("vector", "hybrid", "any", "all"):
            with self.subTest(mode=mode):
                self.assertEqual(self.with_index(mode, index_path=other_index),
                                 (1, "", "index mismatch: store_changed\n"))

    def test_the_index_of_a_store_since_rebuilt_is_refused(self):
        rebuilt = build_store(self.folder / "rebuilt.sqlite", OTHER_FILINGS)
        code, stdout, stderr = invoke(["search", "--store", str(rebuilt), "--query", QUERY, "--mode", "vector",
                                       "--index", str(self.index_path), "--embedder", "fake-64"])
        self.assertEqual((code, stdout, stderr), (1, "", "index mismatch: store_changed\n"))

    def test_an_index_of_another_embedder_is_refused(self):
        for mode in ("vector", "hybrid"):
            for name in ("fake-32", "fake", "fake-128"):
                with self.subTest(mode=mode, embedder=name):
                    self.assertEqual(self.with_index(mode, embedder=name),
                                     (1, "", "index mismatch: embedder\n"))
        self.assertEqual(self.embedded, [])   # nothing is paid for a refused search

    def test_a_file_that_is_no_index_is_refused(self):
        # The store file is no index; an interrupted build is not one until finished (F103).
        for path in (self.store_path, self.interrupted()):
            with self.subTest(path=path.name):
                self.assertEqual(self.with_index("vector", index_path=path),
                                 (1, "", "index mismatch: not_an_index\n"))
        self.assertEqual(self.embedded, [])

    def test_an_unknown_embedder_name_is_refused(self):
        code, stdout, stderr = self.with_index("vector", embedder="nope")
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("unknown embedder: nope", stderr)


class RealVectorSearchTests(SearchCase):
    def ids(self, stdout):
        return [item["passage_id"] for item in json.loads(stdout)["items"]]

    def test_vector_mode_prints_the_nearest_passages_in_order(self):
        code, stdout, stderr = self.with_index("vector", "--k", "14")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.ids(stdout), self.expected_ids(QUERY, None))
        self.assertEqual(self.ids(stdout)[0], LEADER)
        self.assertEqual(json.loads(stdout)["options"]["index_sha256"], self.index_sha256)

    def test_the_tickers_the_forms_and_k_bound_the_list(self):
        code, stdout, stderr = self.with_index("vector", "--tickers", "AAA", "--k", "3")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.ids(stdout), self.expected_ids(QUERY, AAA_FILINGS)[:3])
        code, stdout, stderr = self.with_index("vector", "--tickers", "AAA", "--forms", "10-K", "--k", "10")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.ids(stdout), self.expected_ids(QUERY, {A_K1, A_K2}))

    def test_a_question_in_other_words_is_found_by_vectors_where_all_word_search_finds_nothing(self):
        query = "Do tariff and lithium risks persist for cobalt sourcing?"
        self.assertEqual(json.loads(self.search("--tickers", "AAA", query=query)[1])["items"], [])
        code, stdout, stderr = self.with_index("vector", "--tickers", "AAA", "--k", "1", query=query)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.ids(stdout), [LEADER])

    def test_each_vector_or_hybrid_search_asks_for_its_query_once(self):
        """F90: one embeddings request per search made with a vector or hybrid mode."""
        query = "Which tariff and lithium risks persist?"
        for count, mode in enumerate(("vector", "hybrid", "vector"), start=1):
            with self.subTest(mode=mode):
                self.assertEqual(self.with_index(mode, "--tickers", "AAA", query=query)[0], 0)
                self.assertEqual(self.embedded, [([query], "query")] * count)

    def test_a_search_that_cannot_use_vectors_asks_for_nothing(self):
        """F106.2 and F106.4: a keyword mode ignores the index; a scope with no filing, and a
        query with no word, cannot return anything."""
        for arguments in (("--mode", "any"), ("--mode", "all"), ("--mode", "vector", "--tickers", "ZZZ"),
                          ("--mode", "hybrid", "--forms", "8-K")):
            with self.subTest(arguments=arguments):
                code, _, stderr = self.search("--index", str(self.index_path), "--embedder", "fake-64",
                                              *arguments)
                self.assertEqual((code, stderr), (0, ""))
        code, stdout, _ = self.with_index("vector", query="?!")
        self.assertEqual((code, json.loads(stdout)["items"]), (0, []))
        self.assertEqual(self.embedded, [])

    def test_hybrid_mode_prints_first_the_passage_that_leads_both_lists(self):
        for arguments in ((), ("--rrf-k", "60")):
            with self.subTest(arguments=arguments):
                code, stdout, stderr = self.with_index("hybrid", "--tickers", "AAA", *arguments)
                self.assertEqual((code, stderr), (0, ""))
                self.assertEqual(self.ids(stdout)[0], LEADER)
                self.assertEqual(len(self.ids(stdout)), 5)

    def test_text_output_has_one_line_for_each_passage(self):
        code, stdout, stderr = self.with_index("vector", "--tickers", "AAA", "--k", "2", "--text")
        self.assertEqual((code, stderr), (0, ""))
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith(f"1\tAAA\t10-K\t2025-02-10\tS-{A_K1}/0@"), lines[0])
        self.assertTrue(lines[1].startswith("2\tAAA\t"), lines[1])

    def test_the_store_and_the_index_are_not_changed(self):
        for mode in ("vector", "hybrid"):
            self.assertEqual(self.with_index(mode)[0], 0)
        self.assertEqual((sha256_file(self.store_path), sha256_file(self.index_path)),
                         (self.store_sha256, self.index_sha256))


# ---------------------------------------------------------------------------------------
# CL16: score --index --embedder
# ---------------------------------------------------------------------------------------
class ScoreIndexTests(CliCase):
    def setUp(self):
        super().setUp()
        self.index_path = self.built()
        self.questions = self.folder / "questions.json"
        self.questions.write_text("[]", encoding="utf-8")
        self.out = self.folder / "score.json"
        self.audit = self.folder / "audit" / "retrieval_runs.jsonl"

    def score(self, *arguments):
        return invoke(["score", "--store", str(self.store_path), "--questions", str(self.questions),
                       "--out", str(self.out), "--audit", str(self.audit), *arguments])

    def recorder(self, error=None):
        recorder = RunRecorder(error)
        patch = mock.patch.object(scorer, "run", recorder)
        patch.start()
        self.addCleanup(patch.stop)
        return recorder

    def assert_nothing_written(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(self.audit.exists())
        self.assertFalse(self.audit.parent.exists())

    def test_the_index_and_the_loaded_embedder_reach_run(self):
        recorder = self.recorder()
        code, _, stderr = self.score("--index", str(self.index_path), "--embedder", "fake-64")
        self.assertEqual((code, stderr), (0, ""))
        given, = recorder.calls
        self.assertEqual(Path(given["index_path"]), self.index_path)
        self.assertIsInstance(given["embedder"], embed.FakeEmbedder)
        self.assertEqual((given["embedder"].name, given["embedder"].dims), ("fake-64", 64))
        self.assertEqual((Path(given["store_path"]), Path(given["questions_path"])),
                         (self.store_path, self.questions))

    def test_the_embedder_is_the_one_named(self):
        recorder = self.recorder()
        code, stdout, _ = self.score("--index", str(self.built("index-128.bin", dims=128)),
                                     "--embedder", "fake-128")
        self.assertEqual(code, 0)
        self.assertEqual((recorder.calls[0]["embedder"].name, recorder.calls[0]["embedder"].dims),
                         ("fake-128", 128))
        self.assertEqual(json.loads(stdout)["embedder"], "fake-128")

    def test_the_audit_object_gains_the_fingerprint_and_the_embedder_s_name(self):
        self.recorder()
        code, stdout, stderr = self.score("--index", str(self.index_path), "--embedder", "fake-64")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        audit = json.loads(stdout)
        self.assertEqual((audit["index_sha256"], audit["embedder"]), (RunRecorder.INDEX_SHA256, "fake-64"))
        # The line appended to the log is the line printed, and the result file has both keys.
        self.assertEqual(self.audit.read_text(encoding="utf-8"), stdout)
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual((result["index_sha256"], result["embedder"]), (RunRecorder.INDEX_SHA256, "fake-64"))

    def test_the_variants_are_passed_with_the_index(self):
        recorder = self.recorder()
        code, stdout, stderr = self.score("--index", str(self.index_path), "--embedder", "fake-64",
                                          "--variants", "vector", "hybrid+near", "keyword")
        self.assertEqual((code, stderr), (0, ""))
        given, = recorder.calls
        self.assertEqual(list(given["variants"]), ["vector", "hybrid+near", "keyword"])
        self.assertEqual(Path(given["index_path"]), self.index_path)
        audit = json.loads(stdout)
        self.assertEqual(set(audit["variants"]), {"vector", "hybrid+near", "keyword"})
        self.assertEqual(audit["index_sha256"], RunRecorder.INDEX_SHA256)

    def test_without_the_two_flags_run_gets_neither_and_the_audit_object_has_neither(self):
        """DELIBERATE PIN (F34). It passes today."""
        recorder = self.recorder()
        code, stdout, stderr = self.score()
        self.assertEqual((code, stderr), (0, ""))
        given, = recorder.calls
        self.assertIsNone(given["index_path"])
        self.assertIsNone(given["embedder"])
        audit = json.loads(stdout)
        self.assertNotIn("index_sha256", audit)
        self.assertNotIn("embedder", audit)

    def test_one_flag_without_the_other_exits_one_and_scores_nothing(self):
        for arguments in (("--index", str(self.index_path)), ("--embedder", "fake-64"),
                          ("--index", str(self.index_path), "--variants", "vector")):
            with self.subTest(arguments=arguments[0]):
                recorder = self.recorder()
                self.assertEqual(self.score(*arguments), (1, "", "give --index and --embedder together\n"))
                self.assertEqual(recorder.calls, [])
                self.assert_nothing_written()
        # Together, the same flags score.
        self.recorder()
        self.assertEqual(self.score("--index", str(self.index_path), "--embedder", "fake-64")[0], 0)

    def test_an_unknown_embedder_name_exits_one_and_scores_nothing(self):
        recorder = self.recorder()
        code, stdout, stderr = self.score("--index", str(self.index_path), "--embedder", "nope")
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("unknown embedder: nope", stderr)
        self.assertEqual(recorder.calls, [])
        self.assert_nothing_written()

    def test_an_index_the_scorer_refuses_is_named_and_nothing_is_written(self):
        """F107.7: `score` prints `index mismatch: <reason>` and exits 1. The scorer opens
        the index against the store and the embedder's name (F106.6)."""
        for reason in ("store_changed", "embedder", "not_an_index"):
            with self.subTest(reason=reason):
                recorder = self.recorder(index.IndexMismatch(reason))
                code, stdout, stderr = self.score("--index", str(self.index_path), "--embedder", "fake-64",
                                                  "--variants", "vector")
                self.assertEqual((code, stdout, stderr), (1, "", f"index mismatch: {reason}\n"))
                self.assertEqual(len(recorder.calls), 1)
                self.assert_nothing_written()

    def test_a_value_error_of_the_scorer_goes_to_stderr_and_nothing_is_written(self):
        self.recorder(ValueError("variant vector needs an index"))
        code, stdout, stderr = self.score("--index", str(self.index_path), "--embedder", "fake-64",
                                          "--variants", "vector")
        self.assertEqual((code, stdout, stderr), (1, "", "variant vector needs an index\n"))
        self.assert_nothing_written()


# ---------------------------------------------------------------------------------------
# CL17: serve-mcp --index --embedder --mode --collapse --keep --drop-names --read-period
# ---------------------------------------------------------------------------------------
def build_app_of_mc7(store_path, ledger, bearer_token, clock=None, settings=None, index_path=None,
                     companies=None, soft_stop=False, quota=False, drop_served=False, **unknown):
    """The MC7 and CL29 build_app arguments captured by the recorder; never run."""


class ServeMcpSettingsTests(CliCase):
    """`server_mcp.build_app` is replaced by a recorder and `uvicorn.run` by nothing, so the
    command builds, prints its line and returns."""

    def setUp(self):
        super().setUp()
        self.index_path = self.built()
        self.index_sha256 = sha256_file(self.index_path)
        os.environ["FILINGQA_TOKEN"] = TOKEN
        self.built_with = []
        self.app = object()

        def build_app(*args, **kwargs):
            bound = inspect.signature(build_app_of_mc7).bind(*args, **kwargs)
            bound.apply_defaults()
            self.built_with.append(dict(bound.arguments))
            return self.app

        building = mock.patch.object(server_mcp, "build_app", side_effect=build_app)
        building.start()
        self.addCleanup(building.stop)
        serving = mock.patch("uvicorn.run")
        self.served = serving.start()
        self.addCleanup(serving.stop)

    def serve(self, *arguments):
        return invoke(["serve-mcp", "--store", str(self.store_path),
                       "--ledger", str(self.folder / "ledger.sqlite"), "--port", "8765", *arguments])

    def settings_for(self, *arguments):
        code, stdout, stderr = self.serve(*arguments)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(len(self.built_with), 1)
        given = self.built_with.pop()
        self.assertIsInstance(given["settings"], tools.SearchSettings)
        return given, json.loads(stdout)

    def plain(self, settings):
        return {name: getattr(settings, name) for name in PLAIN_SETTINGS}

    def test_without_a_new_flag_the_server_is_today_s(self):
        """DELIBERATE PIN: no search flags means no settings, index or search object (F107.6)."""
        self.store_path = self.folder / "missing.sqlite"
        code, stdout, stderr = self.serve()
        self.assertEqual((code, stderr), (0, "company table not loaded: unable to open database file\n"))
        given, = self.built_with
        self.assertIsNone(given["settings"])
        self.assertIsNone(given["index_path"])
        self.assertEqual((Path(given["store_path"]), given["bearer_token"]), (self.store_path, TOKEN))
        self.assertEqual(json.loads(stdout), {"serving": "mcp", "host": "127.0.0.1", "port": 8765, "companies": None})
        self.assertNotIn("search", json.loads(stdout))
        self.served.assert_called_once()

    def test_each_flag_makes_the_setting_it_names_and_leaves_the_others_at_their_defaults(self):
        cases = ((("--mode", "any"), {"mode": "any"}),
                 (("--mode", "all"), {}),
                 (("--collapse", "exact"), {"collapse": "exact"}),
                 (("--collapse", "near"), {"collapse": "near"}),
                 (("--collapse", "none"), {}),
                 (("--keep", "earliest"), {"keep": "earliest"}),
                 (("--keep", "latest"), {}),
                 (("--drop-names",), {"drop_names": True}),
                 (("--read-period",), {"read_period": True}))
        for arguments, changed in cases:
            with self.subTest(arguments=arguments):
                given, _ = self.settings_for(*arguments)
                self.assertEqual(self.plain(given["settings"]), {**PLAIN_SETTINGS, **changed})
                for name, value in PLAIN_SETTINGS.items():
                    self.assertIs(type(getattr(given["settings"], name)), type(value), name)
                self.assertIsNone(given["settings"].embedder)
                self.assertIsNone(given["index_path"])

    def test_the_embedder_named_is_loaded_into_the_settings(self):
        """`build_app` is a recorder here, so the index file is not opened; it only has to be
        there (F107.7)."""
        for name, dims in (("fake-64", 64), ("fake", 16)):
            with self.subTest(embedder=name):
                given, _ = self.settings_for("--embedder", name, "--index", str(self.index_path))
                self.assertEqual(Path(given["index_path"]), self.index_path)
                self.assertIsInstance(given["settings"].embedder, embed.FakeEmbedder)
                self.assertEqual((given["settings"].embedder.name, given["settings"].embedder.dims),
                                 (f"fake-{dims}", dims))
                self.assertEqual(self.plain(given["settings"]), PLAIN_SETTINGS)

    def test_the_index_file_is_passed_to_build_app(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                given, _ = self.settings_for("--mode", mode, "--index", str(self.index_path),
                                             "--embedder", "fake-64")
                self.assertEqual(Path(given["index_path"]), self.index_path)
                self.assertEqual(self.plain(given["settings"]), {**PLAIN_SETTINGS, "mode": mode})
                self.assertEqual(given["settings"].embedder.name, "fake-64")
                self.assertEqual((Path(given["store_path"]), given["bearer_token"]), (self.store_path, TOKEN))

    def test_every_search_flag_at_once(self):
        given, _ = self.settings_for("--mode", "hybrid", "--collapse", "near", "--drop-names",
                                     "--read-period", "--keep", "earliest", "--index", str(self.index_path),
                                     "--embedder", "fake-64", "--host", "127.0.0.1")
        self.assertEqual(self.plain(given["settings"]),
                         {**PLAIN_SETTINGS, "mode": "hybrid", "collapse": "near", "keep": "earliest",
                          "drop_names": True, "read_period": True})
        self.assertEqual(Path(given["index_path"]), self.index_path)
        self.assertEqual(given["unknown"], {})
        self.served.assert_called_once()
        self.assertIs(self.served.call_args.args[0], self.app)

    def test_the_start_line_gains_search_with_the_settings_plain_fields(self):
        _, line = self.settings_for("--mode", "any", "--collapse", "near", "--drop-names")
        self.assertEqual((line["serving"], line["host"], line["port"]), ("mcp", "127.0.0.1", 8765))
        self.assertIsInstance(line["search"], dict)
        self.assertEqual({name: line["search"][name] for name in PLAIN_SETTINGS},
                         {**PLAIN_SETTINGS, "mode": "any", "collapse": "near", "drop_names": True})

    def test_the_start_line_names_the_embedder_and_the_index_fingerprint(self):
        code, stdout, stderr = self.serve("--mode", "hybrid", "--index", str(self.index_path),
                                          "--embedder", "fake-64")
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(stdout.count("\n"), 1)
        line = json.loads(stdout)
        self.assertEqual(stdout, canonical_text(line) + "\n")
        self.assertEqual(line["search"]["mode"], "hybrid")
        self.assertEqual((line["search"]["embedder"], line["search"]["index_sha256"]),
                         ("fake-64", self.index_sha256))
        self.assertEqual(self.index_sha256, index.fingerprint(self.index_path))
        self.assertNotIn(TOKEN, stdout)

    def test_the_start_line_s_embedder_is_null_when_none_is_given(self):
        for arguments in (("--mode", "any"), ("--drop-names",), ("--collapse", "near", "--read-period")):
            with self.subTest(arguments=arguments):
                _, line = self.settings_for(*arguments)
                self.assertIn("embedder", line["search"])
                self.assertIsNone(line["search"]["embedder"])

    def test_every_search_flag_alone_adds_search_to_the_start_line(self):
        """F107.6: "only when a search flag was typed", at its default value too."""
        for arguments in (("--mode", "all"), ("--collapse", "none"), ("--keep", "latest"), ("--drop-names",),
                          ("--read-period",), ("--index", str(self.index_path), "--embedder", "fake-64")):
            with self.subTest(arguments=arguments):
                _, line = self.settings_for(*arguments)
                self.assertIsInstance(line["search"], dict)
                self.assertEqual(line["search"]["mode"], "all")

    def test_the_index_and_the_embedder_go_together_in_every_mode(self):
        """F107.7."""
        for mode in ((), ("--mode", "all"), ("--mode", "any"), ("--mode", "vector"), ("--mode", "hybrid")):
            for arguments in (("--index", str(self.index_path)), ("--embedder", "fake-64")):
                with self.subTest(mode=mode, alone=arguments[0]):
                    self.assertEqual(self.serve(*mode, *arguments),
                                     (1, "", "give --index and --embedder together\n"))
                    self.assertEqual(self.built_with, [])
                    self.served.assert_not_called()

    def test_a_value_outside_the_choices_is_a_usage_error_and_builds_nothing(self):
        for option, good, bad in (("--mode", ("all", "any", "vector", "hybrid"), ("near", "keyword", "")),
                                  ("--collapse", ("none", "exact", "near"), ("all", "digits")),
                                  ("--keep", ("latest", "earliest"), ("newest", "first"))):
            for value in good:
                with self.subTest(option=option, value=value):
                    self.assertEqual(self.serve(option, value, "--index", str(self.index_path),
                                                "--embedder", "fake-64")[0], 0)
            self.built_with.clear()
            self.served.reset_mock()
            for value in bad:
                with self.subTest(option=option, value=value):
                    code, stdout, _ = self.serve(option, value, "--index", str(self.index_path),
                                                 "--embedder", "fake-64")
                    self.assertEqual((code, stdout), (1, ""))
                    self.assertEqual(self.built_with, [])
                    self.served.assert_not_called()

    def test_an_unknown_embedder_name_exits_one_and_serves_nothing(self):
        code, stdout, stderr = self.serve("--mode", "vector", "--index", str(self.index_path),
                                          "--embedder", "nope")
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("unknown embedder: nope", stderr)
        self.served.assert_not_called()


class ServeMcpRealBuildTests(CliCase):
    """The real `build_app` behind the command; only `uvicorn.run` is replaced. A server that
    MC7 refuses to build is not started and prints no start line."""

    def setUp(self):
        super().setUp()
        self.index_path = self.built()
        os.environ["FILINGQA_TOKEN"] = TOKEN
        patch = mock.patch("uvicorn.run")
        self.served = patch.start()
        self.addCleanup(patch.stop)
        self.opened = []
        real_open = index.open_index

        def open_index(*args, **kwargs):
            opened = real_open(*args, **kwargs)
            self.addCleanup(opened._file.close)
            opened.close = mock.Mock(wraps=opened.close)
            self.opened.append(opened)
            return opened

        self.enterContext(mock.patch.object(index, "open_index", side_effect=open_index))
        # The control: with the matching index and embedder the command starts a server, so
        # each refusal below is of what it names and not of the options themselves.
        self.assertEqual(self.serve("--mode", "vector", "--index", str(self.index_path),
                                    "--embedder", "fake-64")[0], 0)
        self.served.reset_mock()
        self.opened.clear()

    def serve(self, *arguments):
        return invoke(["serve-mcp", "--store", str(self.store_path),
                       "--ledger", str(self.folder / "ledger.sqlite"), "--port", "8765", *arguments])

    def assert_index_closed_after_run(self, error=None):
        def run(app, **kwargs):
            opened, = self.opened
            self.assertFalse(opened._file.closed)
            if error is not None:
                raise error

        self.served.side_effect = run
        code, _, stderr = self.serve("--mode", "vector", "--index", str(self.index_path),
                                     "--embedder", "fake-64")
        self.assertEqual((code, stderr), (0, "") if error is None else (1, f"{error}\n"))
        self.served.assert_called_once()
        opened, = self.opened
        opened.close.assert_called_once_with()
        self.assertTrue(opened._file.closed)

    def test_index_is_closed_once_when_uvicorn_returns(self):
        self.assert_index_closed_after_run()

    def test_index_is_closed_once_when_uvicorn_raises(self):
        self.assert_index_closed_after_run(RuntimeError("uvicorn stopped"))

    def assert_not_started(self, *arguments):
        code, stdout, stderr = self.serve(*arguments)
        self.assertEqual((code, stdout), (1, ""))
        self.assertNotEqual(stderr, "")
        self.assertNotIn(TOKEN, stderr)
        self.served.assert_not_called()

    def test_the_matching_index_and_embedder_start_the_server(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.served.reset_mock()
                code, stdout, stderr = self.serve("--mode", mode, "--index", str(self.index_path),
                                                  "--embedder", "fake-64", "--collapse", "near")
                self.assertEqual((code, stderr), (0, ""))
                line = json.loads(stdout)
                self.assertEqual((line["search"]["mode"], line["search"]["collapse"]), (mode, "near"))
                self.assertIn(sha256_file(self.index_path), line["search"].values())
                self.served.assert_called_once()
                self.assertIsNotNone(self.served.call_args.args[0])
        self.assertEqual(self.embedded, [])   # starting a server embeds nothing (F107.9)

    def assert_refused(self, message, *arguments):
        """Exit 1 with exactly the message, no start line, and no server started."""
        self.assertEqual(self.serve(*arguments), (1, "", message))
        self.served.assert_not_called()

    def test_a_vector_mode_without_an_index_and_an_embedder_is_not_started(self):
        for mode in ("vector", "hybrid"):
            with self.subTest(mode=mode):
                self.assert_not_started("--mode", mode)
            for arguments in (("--index", str(self.index_path)), ("--embedder", "fake-64")):
                with self.subTest(mode=mode, alone=arguments[0]):
                    self.assert_refused("give --index and --embedder together\n", "--mode", mode, *arguments)

    def test_an_index_of_another_store_is_named_and_not_served(self):
        other_index = self.built("other-index.bin", store_path=build_store(self.folder / "other.sqlite",
                                                                           OTHER_FILINGS))
        for mode in ("vector", "hybrid", "any", "all"):
            with self.subTest(mode=mode):
                self.assert_refused("index mismatch: store_changed\n", "--mode", mode,
                                    "--index", str(other_index), "--embedder", "fake-64")

    def test_an_index_of_another_embedder_is_named_and_not_served(self):
        for mode in ("vector", "hybrid"):
            for name in ("fake-32", "fake"):
                with self.subTest(mode=mode, embedder=name):
                    self.assert_refused("index mismatch: embedder\n", "--mode", mode,
                                        "--index", str(self.index_path), "--embedder", name)

    def test_a_file_that_is_no_index_is_named_and_not_served(self):
        for path in (self.store_path, self.interrupted()):
            with self.subTest(path=path.name):
                self.assert_refused("index mismatch: not_an_index\n", "--mode", "vector",
                                    "--index", str(path), "--embedder", "fake-64")

    def test_a_missing_index_file_is_named_and_not_served(self):
        missing = self.folder / "no-such-index.bin"
        for mode in ("vector", "hybrid", "any"):
            with self.subTest(mode=mode):
                self.assert_refused(f"no index: {missing}\n", "--mode", mode, "--index", str(missing),
                                    "--embedder", "fake-64")
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
