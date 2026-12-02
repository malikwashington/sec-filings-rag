"""IX1 to IX3 (design-v1-s2.md, parts B6 and C, group V) as rulings F85 to F103 leave them:
the index file, its header, opening it against a store and a model, and the nearest passages.

What the rulings change in part C, and what is tested here:

- the vectors are 16-bit floats (F88) and an interrupted build is resumed in the output file
  itself, which is not an index until the count is written (F87, F95);
- the header holds exactly `store_sha256`, `embedder`, `dims` and `passages` (F94);
- no token is counted: `count_tokens`, `over_limit`, `max_over_limit_share` and
  `IndexRefused` are gone (F93), so the embedder the tests pass has no `count_tokens`;
- a build onto a finished index of the same store and model asks for no vector (F96);
- `open_index(path, store_sha256=None, embedder=None)` refuses another model's name (F97);
- equal rows score exactly equal and are ordered by passage id (F100);
- an interrupted build opens as `not_an_index`; another store is reported before another
  model; a build onto an interrupted or finished index of another model or another store
  starts again from the first passage; the report has exactly eight keys (F103).

The layout of the file is the builder's choice (F95), so no test reads its tables or bytes.
16-bit floats are seen two ways: a score is the dot product of the row as a 16-bit float
would hold it, and the file is smaller than 32-bit rows alone would be. Resuming is seen
through the embedder: a second build on the same `out` is asked only for the passages the
first one was not answered for. The scope of a search is a list of accessions (IX3); the
tests make that list from the store by ticker and by form, as `search_text` will (SE16).

Nothing here accepts two outcomes. Left untested because nothing settles them: an embedder
that answers something that is not an array (IX1's "another type" is tested as an array of
another number type); texts answered inside an `embed` call that then fails, which the
interface gives a builder no way to keep.

The stores are written by tests/support/s1b.build_store; the embedder is the fake of EM1,
wrapped to record what it is asked. The OpenAI embedder (`embed.OpenAIEmbedder`, F92) is
used in one resume test and in the last class, on a fake transport and with a made-up key.
No test opens a socket or sleeps; one starts a second interpreter, to end a build without
any tidying. The whole file is skipped while numpy is not installed
(atom PY3 adds it)."""
import hashlib
import importlib
import io
import json
import math
import os
import socket
import logging
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store  # noqa: E402
from tests.support.s1b import (  # noqa: E402
    A_K1, A_K2, A_Q0, A_Q1, B_K0, B_K1, C_Q1, G_K1, NICKEL_CUT, SCORER_FILINGS,
    build_store, filing, passage_id, sha256_file)

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the index tests need it"
KEY_VARIABLE = "OPENAI_API_KEY"
MADE_UP_KEY = "sk-made-up-for-the-tests-7Qz4Lw9Xr2"
MODEL = "text-embedding-3-small"

# The fourteen texts `build` embeds for the scorer's store of tests/support/s1b.py, written
# out by hand in (accession, block, start) order. build_store gives every filing its filing
# date as its period end. GOOGL's accession sorts before CCC's.
SCORER_TEXTS = [
    "AAA 10-K period ending 2025-02-10. Cobalt sourcing tariff lithium risks persist.",
    "AAA 10-Q period ending 2025-08-10. Quarterly logistics remained broadly steady overall.",
    "AAA 10-Q period ending 2025-08-10. Nickel hedges offset currency swings partly.",
    "AAA 10-Q period ending 2025-08-10.  Smelter outages delayed nickel shipments twice.",
    "AAA 10-K period ending 2026-02-10. Tariff lithium exposure widened again materially.",
    "AAA 10-K period ending 2026-02-10. Headcount grew modestly within engineering teams.",
    "AAA 10-Q period ending 2026-05-10. Tariff schedules shifted across border lanes.",
    "BBB 10-K period ending 2025-01-15. Legacy plants closed during prior restructuring.",
    "BBB 10-K period ending 2026-01-15. Lithium risks intensified amid Cobalt Sourcing.",
    "BBB 10-K period ending 2026-01-15. Warehouse leases renewed under longer terms.",
    "GOOGL 10-K period ending 2026-02-01. Advertising risks rose throughout European markets.",
    "GOOGL 10-K period ending 2026-02-01. Cloud capacity expanded with new regions.",
    "GOOGL 10-K period ending 2026-02-01. Search traffic patterns stayed largely stable.",
    "CCC 10-Q period ending 2026-04-01. Pipeline maintenance costs increased last winter.",
]
# Where each of them is: accession, block, start. A passage ends where its text ends; the
# text is what follows the line's full stop and space.
SCORER_STARTS = [
    (A_K1, 0, 0),
    (A_Q0, 0, 0), (A_Q0, 1, 0), (A_Q0, 1, NICKEL_CUT),
    (A_K2, 0, 0), (A_K2, 1, 0),
    (A_Q1, 0, 0),
    (B_K0, 0, 0),
    (B_K1, 0, 0), (B_K1, 1, 0),
    (G_K1, 0, 0), (G_K1, 1, 0), (G_K1, 2, 0),
    (C_Q1, 0, 0),
]
SCORER_PLACES = [(accession, block, start, start + len(text.split(". ", 1)[1]))
                 for (accession, block, start), text in zip(SCORER_STARTS, SCORER_TEXTS)]
SCORER_IDS = [passage_id(*where) for where in SCORER_PLACES]

# Three filings of one company with one form and one date, each holding the same sentence
# twice: six rows that are the same row. Their passage ids, in order, do not follow the
# accessions: the third filing's first passage sorts before the second filing's.
T_1, T_2, T_3 = "0000000009-26-000001", "0000000009-26-000002", "0000000009-26-000003"
SAME = "Tariff lithium exposure widened again materially."
TIE_FILINGS = (
    filing(T_1, "TIE", "10-K", "2026-02-01", [SAME, SAME]),
    filing(T_2, "TIE", "10-K", "2026-02-01", [SAME, SAME]),
    filing(T_3, "TIE", "10-K", "2026-02-01", [SAME, SAME]),
    filing("0000000009-26-000004", "TIE", "10-Q", "2026-05-01",
           ["Warehouse leases renewed under longer terms."]),
)
TIE_IDS_IN_ID_ORDER = [
    "P-673cb099f9115ce6",   # T_1, block 0
    "P-9ade0cfc75ad594d",   # T_1, block 1
    "P-bebeedafb3d505f4",   # T_3, block 0
    "P-c04d1bd528bd8005",   # T_2, block 0
    "P-c15de8f83376149f",   # T_3, block 1
    "P-f0261ad827edce7d",   # T_2, block 1
]


def embedded_texts(store_path):
    """The reference for IX1: (passage id, accession, text embedded) for every passage, in
    (accession, block, start) order, a NULL of the filing row read as an empty string."""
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


def accessions_of(store_path, ticker=None, form=None):
    """The filings of a ticker, of a form, or of both: the scope `search_text` will pass."""
    with closing(sqlite3.connect(store_path)) as db:
        return [row[0] for row in db.execute(
            "SELECT accession FROM filing WHERE (?1 IS NULL OR ticker = ?1) "
            "AND (?2 IS NULL OR form = ?2) ORDER BY accession", (ticker, form))]


def many_filings(count, each=1):
    """`count` filings of one company with `each` one-sentence blocks, every text different."""
    return [filing(f"0000000007-26-{number:06d}", "MANY", "10-K", "2026-03-01",
                   [f"Item{number}x{block} covers segment{number} results and outlook{block}."
                    for block in range(each)])
            for number in range(count)]


class Stopped(Exception):
    """What the recording embedder raises when it is told to stop."""


HEADER_KEYS = {"store_sha256", "embedder", "dims", "passages"}
REPORT_KEYS = {"passages", "filings", "dims", "embedder", "seconds", "bytes", "store_sha256",
               "index_sha256"}   # IX1's, less `over_limit` (F93)


class Recorder:
    """An embedder of F93 (`name`, `dims`, `max_tokens`, `embed`: no `count_tokens`) that
    answers through another one and keeps what it was asked.

    `stop_at=n` makes the n-th request for vectors raise, before anything is answered, as a
    refused request or a pulled plug would. A request for no text is not counted."""

    def __init__(self, inner, stop_at=None, error=Stopped, name=None, change=None):
        self.inner = inner
        self.name = inner.name if name is None else name
        self.dims = inner.dims
        self.max_tokens = inner.max_tokens
        self.stop_at = stop_at
        self.error = error
        self.change = change
        self.calls = []      # (texts, kind) of every answered request
        self.asked = 0

    def embed(self, texts, kind):
        texts = list(texts)
        if not texts:
            return self.inner.embed(texts, kind)
        self.asked += 1
        if self.stop_at is not None and self.asked >= self.stop_at:
            raise self.error("stopped")
        rows = self.inner.embed(texts, kind)
        self.calls.append((texts, kind))
        return rows if self.change is None else self.change(rows)

    def texts(self):
        return [text for texts, _ in self.calls for text in texts]


class IndexCase(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(KEY_VARIABLE, None)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo"),
                            (socket, "gethostbyname"), (time, "sleep")):
            guard = mock.patch.object(owner, name,
                                      side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.index = importlib.import_module("filingqa.index")
        self.embed = importlib.import_module("filingqa.embed")
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.out = self.folder / "index.bin"

    def fake(self, dims=64):
        return self.embed.FakeEmbedder(dims)

    def scorer_store(self, name="store.sqlite"):
        return build_store(self.folder / name, SCORER_FILINGS)

    def open(self, path=None, store_sha256=None, *embedder):
        opened = self.index.open_index(self.out if path is None else path, store_sha256,
                                       *embedder)
        self.addCleanup(opened.close)
        return opened

    def built(self, store_path, embedder=None, out=None, **options):
        """Build and open against the store: the opened index."""
        out = self.out if out is None else out
        self.index.build(store_path, out, self.fake() if embedder is None else embedder,
                         **options)
        return self.open(out, store.fingerprint(store_path))

    def stored_rows(self, store_path, embedder):
        """Ids and the rows as an index of 16-bit floats holds them, read back as float32."""
        reference = embedded_texts(store_path)
        rows = embedder.embed([text for _, _, text in reference], "passage")
        return ([identity for identity, _, _ in reference],
                [accession for _, accession, _ in reference],
                rows.astype(np.float16).astype(np.float32))

    def expected_nearest(self, store_path, embedder, vector, accessions=None, n=100):
        """IX3 worked from the store: score highest first, then passage id. Scores that are
        not equal must stand clearly apart, so that the order does not hang on rounding."""
        ids, owners, rows = self.stored_rows(store_path, embedder)
        scores = rows @ vector.astype(np.float32)
        pairs = [(identity, float(score)) for identity, owner, score in zip(ids, owners, scores)
                 if accessions is None or owner in accessions]
        pairs.sort(key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower and higher - lower < 1e-4:
                self.fail(f"the test's scores are too close to order: {higher} and {lower}")
        return pairs[:n]

    def assert_pairs(self, actual, expected):
        self.assertIsInstance(actual, list)
        self.assertEqual([identity for identity, _ in actual],
                         [identity for identity, _ in expected])
        for pair, (_, score) in zip(actual, expected):
            self.assertIsInstance(pair, tuple)
            self.assertEqual(len(pair), 2)
            self.assertIs(type(pair[0]), str)
            self.assertIs(type(pair[1]), float)   # IX3: list[tuple[str, float]]
            self.assertAlmostEqual(pair[1], score, places=6)

    def query(self, embedder, text):
        return embedder.embed([text], "query")[0]


# ---------------------------------------------------------------------------------------
# IX1: what is embedded, in which order, in which batches
# ---------------------------------------------------------------------------------------
class BuildTextTests(IndexCase):
    def test_the_test_s_own_reading_of_the_store_is_the_hand_written_one(self):
        """The reference the other tests use, checked against texts written out by hand."""
        reference = embedded_texts(self.scorer_store())
        self.assertEqual([text for _, _, text in reference], SCORER_TEXTS)
        self.assertEqual([identity for identity, _, _ in reference], SCORER_IDS)
        self.assertEqual([accession for _, accession, _ in reference],
                         [where[0] for where in SCORER_PLACES])

    def test_every_passage_is_embedded_behind_its_context_line(self):
        recorder = Recorder(self.fake())
        self.index.build(self.scorer_store(), self.out, recorder)
        self.assertEqual(recorder.texts(), SCORER_TEXTS)

    def test_every_request_is_of_the_kind_passage(self):
        recorder = Recorder(self.fake())
        self.index.build(self.scorer_store(), self.out, recorder, batch=3)
        self.assertEqual({kind for _, kind in recorder.calls}, {"passage"})

    def test_the_order_is_accession_block_start_whatever_the_order_of_the_rows(self):
        """The filings are written last first, and one filing's passages are inserted from
        its end to its start."""
        path = build_store(self.folder / "store.sqlite", tuple(reversed(SCORER_FILINGS)))
        late = "0000000001-24-000009"   # sorts before every other accession
        text = "First sentence here. Second sentence follows. Third one ends."
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO filing (accession, ticker, form, filed, period_end, "
                       "is_amendment) VALUES (?, 'AAA', '8-K', '2024-12-01', '2024-11-30', 0)",
                       (late,))
            db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, 1, 'prose', ?)",
                       (late, "Later block."))
            db.execute("INSERT INTO block (accession, ordinal, kind, text) VALUES (?, 0, 'prose', ?)",
                       (late, text))
            for block, start, end in ((1, 0, 12), (0, 46, 61), (0, 21, 46), (0, 0, 21)):
                db.execute("INSERT INTO passage (passage_id, accession, block, start, end) "
                           "VALUES (?, ?, ?, ?, ?)",
                           (passage_id(late, block, start, end), late, block, start, end))
        recorder = Recorder(self.fake())
        self.index.build(path, self.out, recorder)
        line = "AAA 8-K period ending 2024-11-30. "
        self.assertEqual(recorder.texts(), [
            line + "First sentence here. ",
            line + "Second sentence follows. ",
            line + "Third one ends.",
            line + "Later block.",
        ] + SCORER_TEXTS)

    def test_a_null_of_the_filing_row_is_an_empty_string_in_the_line(self):
        path = self.scorer_store()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE filing SET ticker = NULL WHERE accession = ?", (A_K1,))
            db.execute("UPDATE filing SET period_end = NULL WHERE accession = ?", (A_Q1,))
            db.execute("UPDATE filing SET form = NULL WHERE accession = ?", (B_K0,))
            db.execute("UPDATE filing SET ticker = NULL, form = NULL, period_end = NULL "
                       "WHERE accession = ?", (C_Q1,))
        recorder = Recorder(self.fake())
        self.index.build(path, self.out, recorder)
        texts = recorder.texts()
        self.assertEqual(texts[0],
                         " 10-K period ending 2025-02-10. Cobalt sourcing tariff lithium risks persist.")
        self.assertEqual(texts[6],
                         "AAA 10-Q period ending . Tariff schedules shifted across border lanes.")
        self.assertEqual(texts[7],
                         "BBB  period ending 2025-01-15. Legacy plants closed during prior restructuring.")
        self.assertEqual(texts[13],
                         "  period ending . Pipeline maintenance costs increased last winter.")
        self.assertEqual(len(texts), 14)

    def test_the_period_end_is_the_filing_s_not_its_filing_date(self):
        path = self.scorer_store()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE filing SET period_end = '2025-12-31' WHERE accession = ?", (A_K2,))
        recorder = Recorder(self.fake())
        self.index.build(path, self.out, recorder)
        self.assertEqual(recorder.texts()[4],
                         "AAA 10-K period ending 2025-12-31. Tariff lithium exposure widened again materially.")

    def test_a_passage_over_the_embedder_s_token_limit_is_embedded_like_any_other(self):
        """F89, F93: nothing is counted and nothing is refused. Every text here has more
        tokens than this embedder's limit of three."""
        recorder = Recorder(self.embed.FakeEmbedder(64, max_tokens=3))
        report = self.index.build(self.scorer_store(), self.out, recorder)
        self.assertEqual(recorder.texts(), SCORER_TEXTS)
        self.assertEqual(report["passages"], 14)
        self.assertNotIn("over_limit", report)

    def test_the_texts_are_asked_in_batches_of_batch(self):
        for batch, sizes in ((4, [4, 4, 4, 2]), (7, [7, 7]), (14, [14]), (100, [14]), (1, [1] * 14)):
            with self.subTest(batch=batch):
                recorder = Recorder(self.fake())
                self.index.build(self.scorer_store(f"s{batch}.sqlite"),
                                 self.folder / f"i{batch}.bin", recorder, batch=batch)
                self.assertEqual([len(texts) for texts, _ in recorder.calls], sizes)
                self.assertEqual(recorder.texts(), SCORER_TEXTS)

    def test_the_default_batch_is_256(self):
        path = build_store(self.folder / "store.sqlite", many_filings(300))
        recorder = Recorder(self.fake())
        self.index.build(path, self.out, recorder)
        self.assertEqual([len(texts) for texts, _ in recorder.calls], [256, 44])

    def test_progress_is_called_after_each_batch_with_done_and_total(self):
        seen = []
        recorder = Recorder(self.fake())

        def progress(done, total):
            seen.append((done, total, len(recorder.texts())))

        self.index.build(self.scorer_store(), self.out, recorder, batch=4, progress=progress)
        self.assertEqual(seen, [(4, 14, 4), (8, 14, 8), (12, 14, 12), (14, 14, 14)])

    def test_rows_of_another_shape_are_refused(self):
        def wider(rows):
            return np.concatenate([rows, rows[:, :1]], axis=1)

        for name, change in (("a column more", wider),
                             ("a row fewer", lambda rows: rows[:-1]),
                             ("one flat row", lambda rows: rows.reshape(-1))):
            with self.subTest(name):
                recorder = Recorder(self.fake(), change=change)
                with self.assertRaises(ValueError) as caught:
                    self.index.build(self.scorer_store(f"{name}.sqlite"),
                                     self.folder / f"{name}.bin", recorder, batch=4)
                self.assertEqual(str(caught.exception), "bad vectors")

    def test_rows_of_another_number_type_are_refused(self):
        """IX1: "a returned array of another shape or type". B7: rows are 32-bit floats."""
        for name, change in (("float64", lambda rows: rows.astype(np.float64)),
                             ("float16", lambda rows: rows.astype(np.float16)),
                             ("integers", lambda rows: np.rint(rows).astype(np.int32))):
            with self.subTest(name):
                recorder = Recorder(self.fake(), change=change)
                with self.assertRaises(ValueError) as caught:
                    self.index.build(self.scorer_store(f"{name}.sqlite"),
                                     self.folder / f"{name}.bin", recorder, batch=4)
                self.assertEqual(str(caught.exception), "bad vectors")

    def test_the_store_is_not_changed_by_the_build(self):
        path = self.scorer_store()
        before = sha256_file(path)
        self.index.build(path, self.out, self.fake())
        self.assertEqual(sha256_file(path), before)
        self.assertEqual(sorted(item.name for item in self.folder.iterdir()
                                if item.name.startswith("store")), ["store.sqlite"])


# ---------------------------------------------------------------------------------------
# IX1, F87: the report and the header
# ---------------------------------------------------------------------------------------
class ReportTests(IndexCase):
    def test_the_report_names_the_store_the_model_the_size_and_the_count(self):
        path = self.scorer_store()
        report = self.index.build(path, self.out, self.fake(64))
        self.assertIsInstance(report, dict)
        self.assertEqual(set(report), REPORT_KEYS)
        self.assertEqual(report["passages"], 14)
        self.assertEqual(report["filings"], 8)
        self.assertEqual(report["dims"], 64)
        self.assertEqual(report["embedder"], "fake-64")
        self.assertEqual(report["store_sha256"], sha256_file(path))
        for key in ("passages", "filings", "dims"):
            self.assertIs(type(report[key]), int, key)

    def test_the_report_carries_the_file_s_size_and_fingerprint(self):
        report = self.index.build(self.scorer_store(), self.out, self.fake())
        self.assertTrue(self.out.is_file())
        self.assertEqual(report["bytes"], self.out.stat().st_size)
        self.assertEqual(report["index_sha256"], sha256_file(self.out))
        self.assertIsInstance(report["seconds"], (int, float))
        self.assertGreaterEqual(report["seconds"], 0)

    def test_the_report_is_plain_json(self):
        """CL14 prints it as one canonical JSON line."""
        report = self.index.build(self.scorer_store(), self.out, self.fake())
        self.assertEqual(json.loads(json.dumps(report)), report)


class HeaderTests(IndexCase):
    def test_the_header_holds_the_store_the_model_the_size_and_the_count(self):
        path = self.scorer_store()
        opened = self.built(path, self.fake(64))
        self.assertIsInstance(opened.meta, dict)
        self.assertEqual(set(opened.meta), HEADER_KEYS)   # F94: exactly these four
        self.assertEqual(opened.meta["store_sha256"], sha256_file(path))
        self.assertEqual(opened.meta["embedder"], "fake-64")
        self.assertEqual(opened.meta["dims"], "64")
        self.assertEqual(opened.meta["passages"], "14")

    def test_meta_is_a_dict_of_strings(self):
        opened = self.built(self.scorer_store())
        self.assertTrue(opened.meta)
        for key, value in opened.meta.items():
            self.assertIs(type(key), str, key)
            self.assertIs(type(value), str, key)

    def test_the_index_s_own_fields(self):
        path = self.scorer_store()
        opened = self.built(path, self.fake(32))
        self.assertEqual(opened.dims, 32)
        self.assertIs(type(opened.dims), int)
        self.assertEqual(opened.embedder, "fake-32")
        self.assertEqual(opened.store_sha256, sha256_file(path))
        self.assertEqual(opened.store_sha256, store.fingerprint(path))
        self.assertEqual(opened.sha256, sha256_file(self.out))

    def test_the_header_follows_the_embedder(self):
        for dims in (8, 16, 128):
            with self.subTest(dims=dims):
                out = self.folder / f"index-{dims}.bin"
                opened = self.built(self.scorer_store(f"store-{dims}.sqlite"), self.fake(dims), out)
                self.assertEqual((opened.meta["embedder"], opened.meta["dims"], opened.dims,
                                  opened.embedder),
                                 (f"fake-{dims}", str(dims), dims, f"fake-{dims}"))

    def test_the_count_follows_the_store(self):
        path = build_store(self.folder / "store.sqlite", many_filings(5, each=3))
        opened = self.built(path)
        self.assertEqual(opened.meta["passages"], "15")

    def test_a_store_with_no_passage_gives_an_index_with_no_row(self):
        path = build_store(self.folder / "store.sqlite", [])
        recorder = Recorder(self.fake(16))
        report = self.index.build(path, self.out, recorder)
        self.assertEqual((report["passages"], report["filings"]), (0, 0))
        self.assertEqual(recorder.calls, [])
        opened = self.open(self.out, store.fingerprint(path))
        self.assertEqual(opened.meta["passages"], "0")
        self.assertEqual(set(opened.meta), HEADER_KEYS)
        self.assertEqual(opened.meta["store_sha256"], sha256_file(path))
        self.assertEqual(self.index.nearest(opened, self.query(self.fake(16), "tariff")), [])

    def test_fingerprint_is_the_sha256_of_the_file(self):
        path = self.folder / "any.bin"
        path.write_bytes(b"not an index at all\n" * 5000)
        self.assertEqual(self.index.fingerprint(path),
                         hashlib.sha256(b"not an index at all\n" * 5000).hexdigest())
        self.index.build(self.scorer_store(), self.out, self.fake())
        self.assertEqual(self.index.fingerprint(self.out), sha256_file(self.out))

    def test_two_builds_of_one_store_hold_the_same_header_and_the_same_scores(self):
        """F15: the files need not be the same byte for byte; what they say must be."""
        path = self.scorer_store()
        first = self.built(path, self.fake(), self.folder / "one.bin")
        second = self.built(path, self.fake(), self.folder / "two.bin")
        for key in ("store_sha256", "embedder", "dims", "passages"):
            self.assertEqual(first.meta[key], second.meta[key], key)
        vector = self.query(self.fake(), "tariff lithium risks")
        self.assertEqual(self.index.nearest(first, vector), self.index.nearest(second, vector))


# ---------------------------------------------------------------------------------------
# IX2: opening, and the tie to the store
# ---------------------------------------------------------------------------------------
class OpenTests(IndexCase):
    def test_it_opens_against_the_store_it_was_built_from(self):
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake())
        opened = self.open(self.out, store.fingerprint(path))
        self.assertEqual(opened.store_sha256, store.fingerprint(path))

    def test_it_opens_without_a_fingerprint(self):
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake())
        self.assertEqual(self.open(self.out).store_sha256, store.fingerprint(path))
        self.assertEqual(self.open(self.out, None).meta["passages"], "14")

    def test_another_fingerprint_is_refused_as_store_changed(self):
        self.index.build(self.scorer_store(), self.out, self.fake())
        for other in ("0" * 64, "", "not a fingerprint"):
            with self.subTest(other=other):
                with self.assertRaises(self.index.IndexMismatch) as caught:
                    self.index.open_index(self.out, other)
                self.assertEqual(caught.exception.reason, "store_changed")

    def test_an_index_of_another_store_is_refused(self):
        first = self.scorer_store("first.sqlite")
        second = build_store(self.folder / "second.sqlite", SCORER_FILINGS[:5])
        self.index.build(first, self.folder / "first.bin", self.fake())
        self.index.build(second, self.folder / "second.bin", self.fake())
        self.open(self.folder / "first.bin", store.fingerprint(first))
        self.open(self.folder / "second.bin", store.fingerprint(second))
        for index_path, store_path in ((self.folder / "first.bin", second),
                                       (self.folder / "second.bin", first)):
            with self.assertRaises(self.index.IndexMismatch) as caught:
                self.index.open_index(index_path, store.fingerprint(store_path))
            self.assertEqual(caught.exception.reason, "store_changed")

    def test_a_store_that_is_rebuilt_refuses_its_old_index_until_that_is_rebuilt(self):
        """B6. The same passages with one word of one block changed: every passage id stays."""
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake())
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE block SET text = replace(text, 'Cobalt', 'Copper') "
                       "WHERE accession = ?", (A_K1,))
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, store.fingerprint(path))
        self.assertEqual(caught.exception.reason, "store_changed")
        self.index.build(path, self.out, self.fake())
        rebuilt = self.open(self.out, store.fingerprint(path))
        self.assertEqual(rebuilt.meta["store_sha256"], sha256_file(path))
        clean = self.built(path, self.fake(), self.folder / "clean.bin")
        vector = self.query(self.fake(), "copper sourcing tariff lithium risks persist")
        self.assertEqual(self.index.nearest(rebuilt, vector), self.index.nearest(clean, vector))
        self.assertEqual(self.index.nearest(rebuilt, vector)[0][0], SCORER_IDS[0])

    def test_it_opens_for_the_model_it_was_built_with(self):
        """F97."""
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake(64))
        fingerprint = store.fingerprint(path)
        for arguments, keywords in (((self.out, fingerprint, "fake-64"), {}),
                                    ((self.out, None, "fake-64"), {}),
                                    ((self.out,), {"embedder": "fake-64"}),
                                    ((self.out,), {"store_sha256": fingerprint,
                                                   "embedder": "fake-64"}),
                                    ((self.out, fingerprint, None), {}),
                                    ((self.out,), {"embedder": None})):
            with self.subTest(arguments=arguments[1:], keywords=keywords):
                opened = self.index.open_index(*arguments, **keywords)
                self.addCleanup(opened.close)
                self.assertEqual((opened.embedder, opened.dims, opened.meta["passages"]),
                                 ("fake-64", 64, "14"))

    def test_another_model_s_name_is_refused_as_embedder(self):
        """F97."""
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake(64))
        fingerprint = store.fingerprint(path)
        for name in ("fake-32", "fake-16", MODEL, "fake", "FAKE-64", "fake-64 ", ""):
            for given in (None, fingerprint):
                with self.subTest(name=name, store=given):
                    with self.assertRaises(self.index.IndexMismatch) as caught:
                        self.index.open_index(self.out, given, name)
                    self.assertEqual(caught.exception.reason, "embedder")
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, embedder="fake-32")
        self.assertEqual(caught.exception.reason, "embedder")

    def test_the_right_model_does_not_excuse_another_store(self):
        self.index.build(self.scorer_store(), self.out, self.fake(64))
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, "0" * 64, "fake-64")
        self.assertEqual(caught.exception.reason, "store_changed")

    def test_another_store_is_reported_before_another_model(self):
        """F103."""
        self.index.build(self.scorer_store(), self.out, self.fake(64))
        for name in ("fake-32", MODEL, ""):
            with self.subTest(name=name):
                with self.assertRaises(self.index.IndexMismatch) as caught:
                    self.index.open_index(self.out, "0" * 64, name)
                self.assertEqual(caught.exception.reason, "store_changed")
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, embedder="fake-32", store_sha256="f" * 64)
        self.assertEqual(caught.exception.reason, "store_changed")

    def test_the_embedder_s_name_is_what_the_index_was_built_with(self):
        """A caller passes `embedder.name`; a wrapped embedder's own name is the one kept."""
        path = self.scorer_store()
        named = Recorder(self.fake(64), name="some-model-v2")
        self.index.build(path, self.out, named)
        self.open(self.out, store.fingerprint(path), named.name)
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, store.fingerprint(path), "fake-64")
        self.assertEqual(caught.exception.reason, "embedder")

    def test_a_missing_file_is_file_not_found(self):
        for fingerprint in (None, "0" * 64):
            with self.assertRaises(FileNotFoundError):
                self.index.open_index(self.folder / "nothing.bin", fingerprint)
        with self.assertRaises(FileNotFoundError):
            self.index.open_index(self.folder / "nothing.bin", None, "fake-64")
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_file_that_is_no_index_is_refused_as_not_an_index(self):
        path = self.scorer_store()
        empty_database = self.folder / "empty.sqlite"
        with closing(sqlite3.connect(empty_database)) as db, db:
            db.execute("CREATE TABLE other (key TEXT)")
        cases = {"words.bin": b"these are not the bytes of an index\n" * 300,
                 "nothing.bin": b"", "zeros.bin": bytes(8192)}
        for name, content in cases.items():
            (self.folder / name).write_bytes(content)
        for candidate in [*cases, "empty.sqlite", path.name]:
            for fingerprint in (None, store.fingerprint(path)):
                with self.subTest(candidate=candidate, fingerprint=fingerprint):
                    with self.assertRaises(self.index.IndexMismatch) as caught:
                        self.index.open_index(self.folder / candidate, fingerprint)
                    self.assertEqual(caught.exception.reason, "not_an_index")

    def test_index_mismatch_carries_its_reason(self):
        error = self.index.IndexMismatch("store_changed")
        self.assertIsInstance(error, Exception)
        self.assertEqual(error.reason, "store_changed")
        self.assertEqual(self.index.IndexMismatch("embedder").reason, "embedder")

    def test_opening_and_searching_leave_the_file_as_it_was(self):
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake())
        before = sha256_file(self.out)
        names = sorted(item.name for item in self.folder.iterdir())
        opened = self.index.open_index(self.out, store.fingerprint(path))
        self.index.nearest(opened, self.query(self.fake(), "tariff lithium risks"))
        opened.close()
        self.assertEqual(sha256_file(self.out), before)
        self.assertEqual(sorted(item.name for item in self.folder.iterdir()), names)

    def test_the_fingerprint_is_the_one_of_the_file_opened(self):
        path = self.scorer_store()
        self.index.build(path, self.folder / "one.bin", self.fake(16))
        self.index.build(path, self.folder / "two.bin", self.fake(32))
        one, two = self.open(self.folder / "one.bin"), self.open(self.folder / "two.bin")
        self.assertEqual(one.sha256, sha256_file(self.folder / "one.bin"))
        self.assertEqual(two.sha256, sha256_file(self.folder / "two.bin"))
        self.assertNotEqual(one.sha256, two.sha256)


# ---------------------------------------------------------------------------------------
# F88, F86: 16-bit floats of length one
# ---------------------------------------------------------------------------------------
class FloatTests(IndexCase):
    def test_a_score_is_the_dot_product_with_the_row_as_a_16_bit_float(self):
        path = self.scorer_store()
        embedder = self.fake(64)
        opened = self.built(path, embedder)
        vector = self.query(embedder, "cobalt sourcing tariff lithium risks")
        ids, _, rows16 = self.stored_rows(path, embedder)
        exact = embedder.embed(SCORER_TEXTS, "passage")
        as_stored = dict(zip(ids, (float(score) for score in rows16 @ vector)))
        as_embedded = dict(zip(ids, (float(score) for score in exact @ vector)))
        # The test can tell the two apart: some score moves by more than a rounding of
        # 32-bit sums could explain.
        self.assertGreater(max(abs(as_stored[i] - as_embedded[i]) for i in ids), 2e-5)
        found = dict(self.index.nearest(opened, vector))
        self.assertEqual(set(found), set(ids))
        for identity in ids:
            self.assertAlmostEqual(float(found[identity]), as_stored[identity], delta=2e-6,
                                   msg=identity)

    def test_the_file_is_smaller_than_32_bit_rows_would_be(self):
        """200 rows of 256 numbers: 102,400 bytes as 16-bit floats, 204,800 as 32-bit."""
        path = build_store(self.folder / "store.sqlite", many_filings(40, each=5))
        report = self.index.build(path, self.out, self.fake(256))
        self.assertEqual(report["passages"], 200)
        self.assertLess(self.out.stat().st_size, 200 * 256 * 3)
        others = [item.name for item in self.folder.iterdir()
                  if item.name not in ("store.sqlite", self.out.name)]
        self.assertEqual(others, [], "a finished build leaves one file")

    def test_a_passage_s_own_text_scores_one_and_comes_first(self):
        """Rows are of length one (B7, F86), so a row against itself is 1, to the rounding
        of a 16-bit float."""
        path = self.scorer_store()
        embedder = self.fake(64)
        opened = self.built(path, embedder)
        for position in (0, 3, 8, 13):
            with self.subTest(position=position):
                vector = embedder.embed([SCORER_TEXTS[position]], "passage")[0]
                first = self.index.nearest(opened, vector, None, 1)
                self.assertEqual(first[0][0], SCORER_IDS[position])
                self.assertAlmostEqual(float(first[0][1]), 1.0, delta=2e-3)

    def test_no_score_is_above_one(self):
        path = self.scorer_store()
        embedder = self.fake(64)
        opened = self.built(path, embedder)
        vector = self.query(embedder, "tariff lithium risks")
        for _, score in self.index.nearest(opened, vector):
            self.assertLessEqual(abs(float(score)), 1.0 + 2e-3)
            self.assertFalse(math.isnan(float(score)))


# ---------------------------------------------------------------------------------------
# IX3: the nearest passages, in a scope
# ---------------------------------------------------------------------------------------
class NearestTests(IndexCase):
    def setUp(self):
        super().setUp()
        self.path = self.scorer_store()
        self.embedder = self.fake(64)
        self.opened = self.built(self.path, self.embedder)
        self.vector = self.query(self.embedder, "tariff lithium risks")

    def expected(self, accessions=None, n=100):
        return self.expected_nearest(self.path, self.embedder, self.vector, accessions, n)

    def test_every_passage_highest_score_first(self):
        found = self.index.nearest(self.opened, self.vector)
        self.assert_pairs(found, self.expected())
        self.assertEqual(len(found), 14)
        scores = [float(score) for _, score in found]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertGreater(scores[0], scores[-1])

    def test_the_passages_sharing_the_query_s_words_come_first(self):
        """By construction (B7): the two passages with `tariff`, `lithium` and `risks` or
        two of them stand above one that has none of the words."""
        found = [identity for identity, _ in self.index.nearest(self.opened, self.vector)]
        with_all_three, with_none = SCORER_IDS[0], SCORER_IDS[9]
        self.assertLess(found.index(with_all_three), found.index(with_none))
        self.assertEqual(found[0], with_all_three)

    def test_no_accessions_given_and_none_are_every_filing(self):
        everything = self.index.nearest(self.opened, self.vector)
        self.assertEqual(self.index.nearest(self.opened, self.vector, None), everything)
        self.assertEqual(self.index.nearest(self.opened, self.vector, accessions=None, n=100),
                         everything)

    def test_one_ticker_s_filings(self):
        for ticker, count in (("AAA", 7), ("BBB", 3), ("GOOGL", 3), ("CCC", 1)):
            with self.subTest(ticker=ticker):
                scope = accessions_of(self.path, ticker=ticker)
                found = self.index.nearest(self.opened, self.vector, scope)
                self.assert_pairs(found, self.expected(scope))
                self.assertEqual(len(found), count)

    def test_two_tickers_filings(self):
        scope = accessions_of(self.path, ticker="BBB") + accessions_of(self.path, ticker="CCC")
        found = self.index.nearest(self.opened, self.vector, scope)
        self.assert_pairs(found, self.expected(scope))
        self.assertEqual({identity for identity, _ in found},
                         set(SCORER_IDS[7:10]) | {SCORER_IDS[13]})

    def test_one_form_s_filings(self):
        for form, count in (("10-K", 9), ("10-Q", 5)):
            with self.subTest(form=form):
                scope = accessions_of(self.path, form=form)
                found = self.index.nearest(self.opened, self.vector, scope)
                self.assert_pairs(found, self.expected(scope))
                self.assertEqual(len(found), count)

    def test_a_ticker_and_a_form_together(self):
        scope = accessions_of(self.path, ticker="AAA", form="10-Q")
        self.assertEqual(scope, [A_Q0, A_Q1])
        found = self.index.nearest(self.opened, self.vector, scope)
        self.assert_pairs(found, self.expected(scope))
        self.assertEqual({identity for identity, _ in found},
                         {SCORER_IDS[1], SCORER_IDS[2], SCORER_IDS[3], SCORER_IDS[6]})

    def test_one_filing(self):
        found = self.index.nearest(self.opened, self.vector, [A_Q0])
        self.assert_pairs(found, self.expected([A_Q0]))
        self.assertEqual({identity for identity, _ in found}, set(SCORER_IDS[1:4]))

    def test_the_order_of_the_accessions_given_does_not_matter(self):
        scope = accessions_of(self.path, ticker="AAA")
        forward = self.index.nearest(self.opened, self.vector, scope)
        self.assertEqual(self.index.nearest(self.opened, self.vector, list(reversed(scope))),
                         forward)

    def test_an_empty_list_of_accessions_is_no_result(self):
        self.assertEqual(self.index.nearest(self.opened, self.vector, []), [])

    def test_an_accession_with_no_row_is_ignored(self):
        self.assertEqual(self.index.nearest(self.opened, self.vector, ["0000000099-26-000001"]), [])
        found = self.index.nearest(self.opened, self.vector,
                                   ["0000000099-26-000001", B_K1, "no such filing"])
        self.assert_pairs(found, self.expected([B_K1]))
        self.assertEqual(len(found), 2)

    def test_n_cuts_the_list(self):
        full = self.expected()
        for n in (1, 3, 13, 14, 15):
            with self.subTest(n=n):
                self.assert_pairs(self.index.nearest(self.opened, self.vector, None, n), full[:n])
        scope = accessions_of(self.path, ticker="AAA")
        self.assert_pairs(self.index.nearest(self.opened, self.vector, scope, n=2),
                          self.expected(scope)[:2])

    def test_a_vector_of_another_length_or_shape_is_refused(self):
        wide = self.query(self.fake(128), "tariff")
        bad = {"too long": wide, "too short": self.vector[:63], "empty": self.vector[:0],
               "two rows": np.stack([self.vector, self.vector]),
               "one row of a table": self.vector.reshape(1, 64)}
        for name, vector in bad.items():
            for accessions in (None, [A_K1]):
                with self.subTest(name, accessions=accessions):
                    with self.assertRaises(ValueError) as caught:
                        self.index.nearest(self.opened, vector, accessions)
                    self.assertEqual(str(caught.exception), "bad vector")

    def test_another_query_gives_another_order(self):
        vector = self.query(self.embedder, "warehouse leases renewed under longer terms")
        found = self.index.nearest(self.opened, vector)
        self.assert_pairs(found, self.expected_nearest(self.path, self.embedder, vector))
        self.assertEqual(found[0][0], SCORER_IDS[9])


class NearestOrderTests(IndexCase):
    def test_equal_scores_are_ordered_by_passage_id(self):
        path = build_store(self.folder / "store.sqlite", TIE_FILINGS)
        self.assertEqual(sorted(passage_id(accession, block, 0, len(SAME))
                                for accession in (T_1, T_2, T_3) for block in (0, 1)),
                         TIE_IDS_IN_ID_ORDER)
        embedder = self.fake(64)
        opened = self.built(path, embedder)
        vector = self.query(embedder, "tariff lithium exposure")
        found = self.index.nearest(opened, vector)
        self.assertEqual(len(found), 7)
        self.assertEqual([identity for identity, _ in found[:6]], TIE_IDS_IN_ID_ORDER)
        self.assertEqual(len({float(score) for _, score in found[:6]}), 1)
        self.assertGreater(float(found[5][1]), float(found[6][1]))

    def test_equal_scores_are_ordered_by_passage_id_inside_a_scope_and_a_cut(self):
        path = build_store(self.folder / "store.sqlite", TIE_FILINGS)
        embedder = self.fake(64)
        opened = self.built(path, embedder)
        vector = self.query(embedder, "tariff lithium exposure")
        found = self.index.nearest(opened, vector, [T_3, T_2], 3)
        self.assertEqual([identity for identity, _ in found],
                         ["P-bebeedafb3d505f4", "P-c04d1bd528bd8005", "P-c15de8f83376149f"])

    def test_equal_rows_score_exactly_equal_wherever_they_stand(self):
        """F100. The same sentence is a filing's only passage, one of three, the last of
        five and two of two, among filings of other sizes; every copy has the same line."""
        def tie(number, blocks):
            return filing(f"0000000008-26-{number:06d}", "TIE", "10-K", "2026-02-01", blocks)

        def fill(number, count):
            return [f"Filler{number}x{block} names nothing shared here." for block in range(count)]

        filings = [tie(1, [SAME]), tie(2, [*fill(2, 1), SAME, *fill(22, 1)]),
                   tie(3, [*fill(3, 4), SAME]), tie(4, [SAME, SAME]), tie(5, fill(5, 7)),
                   tie(6, [*fill(6, 2), SAME, *fill(66, 9)])]
        path = build_store(self.folder / "store.sqlite", filings)
        copies = sorted(identity for identity, _, text in embedded_texts(path)
                        if text.endswith(". " + SAME))
        self.assertEqual(len(copies), 6)
        for dims in (64, 512):
            with self.subTest(dims=dims):
                embedder = self.fake(dims)
                opened = self.built(path, embedder, self.folder / f"index-{dims}.bin")
                for words in ("tariff lithium exposure", "exposure widened again materially 2026",
                              "TIE 10-K period ending 2026-02-01. " + SAME):
                    found = self.index.nearest(opened, self.query(embedder, words))
                    self.assertEqual([identity for identity, _ in found[:6]], copies, words)
                    self.assertEqual(len({score for _, score in found[:6]}), 1, words)
                    self.assertGreater(found[5][1], found[6][1])
                    scoped = self.index.nearest(opened, self.query(embedder, words),
                                                ["0000000008-26-000003", "0000000008-26-000004",
                                                 "0000000008-26-000006"])
                    self.assertEqual([identity for identity, _ in scoped[:4]],
                                     [c for c in copies if c in {i for i, _ in scoped[:4]}])
                    self.assertEqual({score for _, score in scoped[:4]}, {found[0][1]})

    def test_the_default_n_is_100(self):
        path = build_store(self.folder / "store.sqlite", many_filings(60, each=2))
        embedder = self.fake(64)
        opened = self.built(path, embedder)
        vector = self.query(embedder, "segment7 results and outlook1")
        found = self.index.nearest(opened, vector)
        self.assertEqual(len(found), 100)
        self.assertEqual(len(self.index.nearest(opened, vector, None, 120)), 120)
        self.assertEqual(len(self.index.nearest(opened, vector, None, 500)), 120)
        self.assertEqual(found, self.index.nearest(opened, vector, None, 120)[:100])


# ---------------------------------------------------------------------------------------
# F87: an interrupted build is resumed
# ---------------------------------------------------------------------------------------
class ResumeTests(IndexCase):
    def interrupted(self, path, stop_at, error=Stopped, batch=4, embedder=None):
        """A build that stops at its `stop_at`-th request for vectors."""
        recorder = Recorder(self.fake() if embedder is None else embedder, stop_at, error)
        with self.assertRaises(BaseException) as caught:
            self.index.build(path, self.out, recorder, batch=batch)
        self.assertNotIsInstance(caught.exception, AssertionError)
        return recorder

    def assert_same_as_a_clean_build(self, path, embedder=None, words="tariff lithium risks"):
        embedder = self.fake() if embedder is None else embedder
        clean = self.built(path, embedder, self.folder / "clean.bin")
        resumed = self.open(self.out, store.fingerprint(path))
        for key in ("store_sha256", "embedder", "dims", "passages"):
            self.assertEqual(resumed.meta[key], clean.meta[key], key)
        vector = self.query(embedder, words)
        self.assertEqual(self.index.nearest(resumed, vector), self.index.nearest(clean, vector))
        return resumed

    def test_the_second_build_embeds_only_what_the_first_was_not_answered(self):
        path = self.scorer_store()
        first = self.interrupted(path, stop_at=3)
        self.assertEqual(first.texts(), SCORER_TEXTS[:8])
        second = Recorder(self.fake())
        report = self.index.build(path, self.out, second, batch=4)
        self.assertEqual(second.texts(), SCORER_TEXTS[8:])
        self.assertEqual(report["passages"], 14)
        self.assertEqual(report["index_sha256"], sha256_file(self.out))
        resumed = self.assert_same_as_a_clean_build(path)
        self.assertEqual(resumed.meta["passages"], "14")

    def test_a_build_stopped_by_the_keyboard_is_resumed_too(self):
        """An interruption is not an Exception: nothing may wait for a tidy ending."""
        path = self.scorer_store()
        first = self.interrupted(path, stop_at=4, error=KeyboardInterrupt)
        self.assertEqual(first.texts(), SCORER_TEXTS[:12])
        second = Recorder(self.fake())
        self.index.build(path, self.out, second, batch=4)
        self.assertEqual(second.texts(), SCORER_TEXTS[12:])
        self.assert_same_as_a_clean_build(path)

    def test_a_build_whose_process_ends_without_tidying_is_resumed_too(self):
        """F87: what was answered is in the file before the next request is made. A second
        interpreter builds with the fake and leaves through `os._exit` inside its third
        request: no `finally`, no `atexit`, nothing flushed."""
        path = self.scorer_store()
        child = (
            "import os, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from pathlib import Path\n"
            "from filingqa import embed, index\n"
            "class Dying:\n"
            "    def __init__(self):\n"
            "        self.inner = embed.FakeEmbedder(64)\n"
            "        self.name, self.dims, self.max_tokens = self.inner.name, 64, 512\n"
            "        self.asked = 0\n"
            "    def embed(self, texts, kind):\n"
            "        self.asked += 1\n"
            "        if self.asked == 3:\n"
            "            os._exit(7)\n"
            "        return self.inner.embed(texts, kind)\n"
            "index.build(Path(sys.argv[2]), Path(sys.argv[3]), Dying(), batch=4)\n"
            "os._exit(0)\n")
        ended = subprocess.run([sys.executable, "-c", child, str(ROOT), str(path), str(self.out)],
                               env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(ended.returncode, 7, ended.stderr)
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, store.fingerprint(path)).close()
        self.assertEqual(caught.exception.reason, "not_an_index")
        second = Recorder(self.fake())
        self.index.build(path, self.out, second, batch=4)
        self.assertEqual(second.texts(), SCORER_TEXTS[8:])
        self.assert_same_as_a_clean_build(path)

    def test_a_build_stopped_at_its_first_request_embeds_everything_the_next_time(self):
        path = self.scorer_store()
        first = self.interrupted(path, stop_at=1)
        self.assertEqual(first.texts(), [])
        second = Recorder(self.fake())
        self.index.build(path, self.out, second, batch=4)
        self.assertEqual(second.texts(), SCORER_TEXTS)
        self.assert_same_as_a_clean_build(path)

    def test_a_build_stopped_at_its_last_request_embeds_only_that_one(self):
        path = self.scorer_store()
        self.interrupted(path, stop_at=14, batch=1)
        second = Recorder(self.fake())
        self.index.build(path, self.out, second, batch=1)
        self.assertEqual(second.texts(), SCORER_TEXTS[13:])
        self.assert_same_as_a_clean_build(path)

    def test_a_build_interrupted_twice_pays_for_no_passage_twice(self):
        path = self.scorer_store()
        first = self.interrupted(path, stop_at=3)            # answered 0 to 7
        second = self.interrupted(path, stop_at=2)           # answered 8 to 11
        third = Recorder(self.fake())
        self.index.build(path, self.out, third, batch=4)     # 12 and 13
        self.assertEqual(first.texts(), SCORER_TEXTS[:8])
        self.assertEqual(second.texts(), SCORER_TEXTS[8:12])
        self.assertEqual(third.texts(), SCORER_TEXTS[12:])
        self.assert_same_as_a_clean_build(path)

    def test_the_batch_may_differ_when_the_build_is_resumed(self):
        path = self.scorer_store()
        self.interrupted(path, stop_at=3, batch=3)           # answered 0 to 5
        second = Recorder(self.fake())
        self.index.build(path, self.out, second, batch=5)
        self.assertEqual(second.texts(), SCORER_TEXTS[6:])
        self.assert_same_as_a_clean_build(path)

    def test_a_filing_cut_by_the_interruption_is_whole_afterwards(self):
        """The first build stops inside A_Q0, whose three passages are texts 1 to 3."""
        path = self.scorer_store()
        self.interrupted(path, stop_at=2, batch=2)           # answered 0 and 1
        second = Recorder(self.fake())
        self.index.build(path, self.out, second, batch=2)
        self.assertEqual(second.texts(), SCORER_TEXTS[2:])
        resumed = self.assert_same_as_a_clean_build(path)
        found = self.index.nearest(resumed, self.query(self.fake(), "nickel"), [A_Q0])
        self.assertEqual({identity for identity, _ in found}, set(SCORER_IDS[1:4]))

    def test_an_interrupted_build_cannot_be_opened_as_an_index(self):
        """F87, F95, F103: the partial build is in the output file, which is not an index
        until the count is written."""
        path = self.scorer_store()
        self.interrupted(path, stop_at=3)
        self.assertTrue(self.out.is_file())
        for arguments in ((None,), (store.fingerprint(path),), (store.fingerprint(path), "fake-64")):
            with self.subTest(arguments=arguments):
                with self.assertRaises(self.index.IndexMismatch) as caught:
                    self.index.open_index(self.out, *arguments).close()
                self.assertEqual(caught.exception.reason, "not_an_index")
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, "0" * 64, "fake-32").close()
        self.assertEqual(caught.exception.reason, "not_an_index")

    def test_the_partial_build_is_in_the_output_file_and_nowhere_else(self):
        """F95. With the output file gone, the next build starts from the first passage;
        with it moved to another name, the build goes on under that name."""
        path = self.scorer_store()
        self.interrupted(path, stop_at=3)
        moved = self.folder / "moved.bin"
        moved.write_bytes(self.out.read_bytes())
        self.out.unlink()
        again = Recorder(self.fake())
        self.index.build(path, self.out, again, batch=4)
        self.assertEqual(again.texts(), SCORER_TEXTS)
        carried = Recorder(self.fake())
        self.index.build(path, moved, carried, batch=4)
        self.assertEqual(carried.texts(), SCORER_TEXTS[8:])
        vector = self.query(self.fake(), "tariff lithium risks")
        self.assertEqual(self.index.nearest(self.open(moved, store.fingerprint(path)), vector),
                         self.index.nearest(self.open(self.out, store.fingerprint(path)), vector))

    def test_a_finished_build_leaves_one_file_after_being_resumed(self):
        path = self.scorer_store()
        self.interrupted(path, stop_at=3)
        self.index.build(path, self.out, self.fake(), batch=4)
        self.assertEqual(sorted(item.name for item in self.folder.iterdir()),
                         ["index.bin", "store.sqlite"])

    def test_the_store_is_not_changed_by_an_interrupted_build(self):
        path = self.scorer_store()
        before = sha256_file(path)
        self.interrupted(path, stop_at=3)
        self.assertEqual(sha256_file(path), before)

    def test_a_build_onto_a_finished_index_asks_for_no_vector(self):
        """F96: the same store and the same model."""
        path = self.scorer_store()
        first = self.index.build(path, self.out, self.fake(), batch=4)
        seen = []
        again = Recorder(self.fake())
        second = self.index.build(path, self.out, again, batch=4,
                                  progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(again.asked, 0)
        self.assertEqual(again.calls, [])
        self.assertEqual(set(second), REPORT_KEYS)
        for key in ("passages", "filings", "dims", "embedder", "store_sha256"):
            self.assertEqual(second[key], first[key], key)
        self.assertEqual(second["passages"], 14)
        self.assertEqual(second["index_sha256"], sha256_file(self.out))
        self.assertEqual(second["bytes"], self.out.stat().st_size)
        opened = self.assert_same_as_a_clean_build(path)
        self.assertEqual(set(opened.meta), HEADER_KEYS)

    def test_a_build_onto_a_resumed_and_finished_index_asks_for_no_vector(self):
        path = self.scorer_store()
        self.interrupted(path, stop_at=3)
        self.index.build(path, self.out, self.fake(), batch=4)
        for batch in (4, 256):
            again = Recorder(self.fake())
            report = self.index.build(path, self.out, again, batch=batch)
            self.assertEqual(again.asked, 0)
            self.assertEqual(report["passages"], 14)
        self.assert_same_as_a_clean_build(path)

    def test_a_build_onto_a_finished_index_makes_no_request_of_the_real_embedder(self):
        """F96 in OpenAI's terms: no embeddings request, so no key is needed either (F98)."""
        os.environ[KEY_VARIABLE] = MADE_UP_KEY
        path = self.scorer_store()
        requests = []

        def transport(url, headers, body):
            requests.append(body)
            return 200, json.dumps({"data": [
                {"index": position, "embedding": openai_vector(text)}
                for position, text in enumerate(json.loads(body)["input"])]}).encode("utf-8")

        self.index.build(path, self.out,
                         self.embed.OpenAIEmbedder(transport=transport, sleeper=lambda s: None))
        sent = len(requests)
        self.assertGreaterEqual(sent, 1)
        del os.environ[KEY_VARIABLE]
        report = self.index.build(
            path, self.out, self.embed.OpenAIEmbedder(transport=transport, sleeper=lambda s: None))
        self.assertEqual(len(requests), sent)
        self.assertEqual((report["passages"], report["embedder"], report["dims"]), (14, MODEL, 512))

    def test_a_finished_index_of_a_store_since_changed_is_built_again(self):
        """F96 is for the same store; B6: a rebuilt store's old index is refused until it is
        rebuilt."""
        path = self.scorer_store()
        self.index.build(path, self.out, self.fake())
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE block SET text = replace(text, 'Cobalt', 'Copper') "
                       "WHERE accession = ?", (A_K1,))
        again = Recorder(self.fake())
        self.index.build(path, self.out, again)
        self.assertEqual(len(again.texts()), 14)
        self.assertEqual(again.texts()[0],
                         "AAA 10-K period ending 2025-02-10. Copper sourcing tariff lithium risks persist.")
        self.assert_same_as_a_clean_build(path, words="copper sourcing tariff lithium risks persist")

    def other_models(self):
        """(case, an embedder that is another model than fake-64): another name with the same
        size, another name and size, and the same name with another size."""
        return (("another name", lambda: Recorder(self.fake(64), name="other-model",
                                                  change=lambda rows: -rows)),
                ("another name and size", lambda: Recorder(self.fake(32), name="other-model")),
                ("another size", lambda: Recorder(self.fake(32), name="fake-64")))

    def assert_built_again(self, path, out, recorder, make, holder):
        """F103: every passage was asked of the new model, from the first, and the index is
        the one a clean build with it gives."""
        self.assertEqual(recorder.texts(), SCORER_TEXTS)
        rebuilt = self.open(out, store.fingerprint(path), recorder.name)
        clean = self.built(path, make(), holder / "clean.bin")
        self.assertEqual(rebuilt.meta, clean.meta)
        self.assertEqual((rebuilt.embedder, rebuilt.dims), (recorder.name, recorder.dims))
        vector = make().embed([SCORER_TEXTS[0]], "passage")[0]   # the first passage's own row
        self.assertEqual(self.index.nearest(rebuilt, vector), self.index.nearest(clean, vector))
        first = self.index.nearest(rebuilt, vector, None, 1)[0]
        self.assertEqual(first[0], SCORER_IDS[0])
        self.assertAlmostEqual(first[1], 1.0, delta=2e-3)
        self.assertEqual(sorted(item.name for item in holder.iterdir()),
                         ["clean.bin", "index.bin", "store.sqlite"])

    def test_a_finished_index_of_another_model_is_built_again_from_the_first_passage(self):
        """F103. F96's "no request" is for the same model only."""
        for name, make in self.other_models():
            with self.subTest(name):
                holder = self.folder / name
                holder.mkdir()
                path = build_store(holder / "store.sqlite", SCORER_FILINGS)
                out = holder / "index.bin"
                self.index.build(path, out, self.fake(64))
                recorder = make()
                report = self.index.build(path, out, recorder, batch=4)
                self.assertEqual((report["embedder"], report["dims"], report["passages"]),
                                 (recorder.name, recorder.dims, 14))
                self.assert_built_again(path, out, recorder, make, holder)

    def test_an_interrupted_build_of_another_model_is_started_again_from_the_first_passage(self):
        """F103: the eight vectors the first build was answered are not carried over."""
        for name, make in self.other_models():
            with self.subTest(name):
                holder = self.folder / name
                holder.mkdir()
                path = build_store(holder / "store.sqlite", SCORER_FILINGS)
                out = holder / "index.bin"
                first = Recorder(self.fake(64), stop_at=3)
                with self.assertRaises(Stopped):
                    self.index.build(path, out, first, batch=4)
                self.assertEqual(len(first.texts()), 8)
                recorder = make()
                self.index.build(path, out, recorder, batch=4)
                self.assert_built_again(path, out, recorder, make, holder)

    def test_an_interrupted_build_of_another_store_is_started_again_from_the_first_passage(self):
        """F103. The store changes between the two builds; every passage id stays the same."""
        path = self.scorer_store()
        self.interrupted(path, stop_at=3)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE block SET text = replace(text, 'Cobalt', 'Copper') "
                       "WHERE accession = ?", (A_K1,))
        again = Recorder(self.fake())
        self.index.build(path, self.out, again, batch=4)
        self.assertEqual(len(again.texts()), 14)
        self.assertEqual(again.texts()[1:], SCORER_TEXTS[1:])
        self.assertEqual(again.texts()[0],
                         "AAA 10-K period ending 2025-02-10. Copper sourcing tariff lithium risks persist.")
        self.assert_same_as_a_clean_build(path, words="copper sourcing tariff lithium risks persist")

    def test_an_interrupted_build_of_a_store_that_only_lost_its_last_filing_is_started_again(self):
        """The answered passages are all still in the store, unchanged; its fingerprint is
        not the same, so they are another store's (F103)."""
        path = self.scorer_store()
        self.interrupted(path, stop_at=3)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM passage WHERE accession = ?", (C_Q1,))
        again = Recorder(self.fake())
        report = self.index.build(path, self.out, again, batch=4)
        self.assertEqual(again.texts(), SCORER_TEXTS[:13])
        self.assertEqual(report["passages"], 13)
        self.assert_same_as_a_clean_build(path)

    def test_a_refused_request_is_not_paid_for_twice_with_the_real_embedder(self):
        """F86 and F87 together, on a fake transport: the endpoint answers the first two
        batches and refuses the request that opens the third, six times; the next build
        sends only the passages not yet answered."""
        os.environ[KEY_VARIABLE] = MADE_UP_KEY
        path = self.scorer_store()
        answered = []

        def transport(url, headers, body):
            payload = json.loads(body)
            if transport.refusing and SCORER_TEXTS[8] in payload["input"]:
                return 503, b'{"error": {"message": "overloaded"}}'
            answered.append(payload["input"])
            return 200, json.dumps({"data": [
                {"index": position, "embedding": openai_vector(text)}
                for position, text in enumerate(payload["input"])]}).encode("utf-8")

        transport.refusing = True
        waits = []
        embedder = self.embed.OpenAIEmbedder(transport=transport, sleeper=waits.append)
        with self.assertRaises(self.embed.EmbedError) as caught:
            self.index.build(path, self.out, embedder, batch=4)
        self.assertIn("503", str(caught.exception))
        self.assertEqual(waits, [1, 2, 4, 8, 16])
        paid_first = [text for inputs in answered for text in inputs]
        self.assertEqual(paid_first, SCORER_TEXTS[:8])
        transport.refusing = False
        self.index.build(path, self.out, embedder, batch=4)
        paid = [text for inputs in answered for text in inputs]
        self.assertEqual(paid, SCORER_TEXTS)
        opened = self.open(self.out, store.fingerprint(path))
        self.assertEqual((opened.meta["embedder"], opened.meta["dims"], opened.meta["passages"]),
                         (MODEL, "512", "14"))


def openai_vector(text):
    """What the fake endpoint answers: 512 numbers, not of length one, from the text's words."""
    row = [0.0] * 512
    for word in "".join(c if c.isalnum() else " " for c in text.lower()).split():
        digest = hashlib.sha256(word.encode("utf-8")).digest()
        row[int.from_bytes(digest[:4], "big") % 512] += 3.0 if digest[4] % 2 == 0 else -3.0
    return row


# ---------------------------------------------------------------------------------------
# F85: the real embedder's index, and its key
# ---------------------------------------------------------------------------------------
class OpenAIIndexTests(IndexCase):
    def build_with_openai(self):
        os.environ[KEY_VARIABLE] = MADE_UP_KEY
        path = self.scorer_store()
        sent = []

        def transport(url, headers, body):
            payload = json.loads(body)
            sent.append(payload)
            return 200, json.dumps({"data": [
                {"index": position, "embedding": openai_vector(text)}
                for position, text in enumerate(payload["input"])]}).encode("utf-8")

        embedder = self.embed.OpenAIEmbedder(transport=transport, sleeper=lambda seconds: None)
        report = self.index.build(path, self.out, embedder)
        return path, embedder, report, sent

    def test_the_header_names_the_model_and_512_dimensions(self):
        path, _, report, sent = self.build_with_openai()
        opened = self.open(self.out, store.fingerprint(path), MODEL)
        self.assertEqual((opened.embedder, opened.dims), (MODEL, 512))
        self.assertEqual(set(opened.meta), HEADER_KEYS)
        with self.assertRaises(self.index.IndexMismatch) as caught:
            self.index.open_index(self.out, store.fingerprint(path), "fake-512")
        self.assertEqual(caught.exception.reason, "embedder")
        self.assertEqual((opened.meta["embedder"], opened.meta["dims"], opened.meta["passages"]),
                         (MODEL, "512", "14"))
        self.assertEqual((report["embedder"], report["dims"], report["passages"]),
                         (MODEL, 512, 14))
        self.assertEqual([text for payload in sent for text in payload["input"]], SCORER_TEXTS)

    def test_the_rows_stored_are_of_length_one(self):
        """F86: the endpoint's rows here are of length 3 and more."""
        path, embedder, _, _ = self.build_with_openai()
        opened = self.open(self.out, store.fingerprint(path))
        for position in (0, 8):
            vector = embedder.embed([SCORER_TEXTS[position]], "query")[0]
            first = self.index.nearest(opened, vector, None, 1)
            self.assertEqual(first[0][0], SCORER_IDS[position])
            self.assertAlmostEqual(float(first[0][1]), 1.0, delta=2e-3)

    def test_the_key_is_in_no_file_the_build_leaves(self):
        path, _, report, _ = self.build_with_openai()
        files = [item for item in self.folder.rglob("*") if item.is_file()]
        self.assertIn(self.out, files)
        for item in files:
            content = item.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                self.assertNotIn(MADE_UP_KEY.encode(encoding), content, f"{item.name}, {encoding}")
        opened = self.open(self.out, store.fingerprint(path))
        self.assertNotIn(MADE_UP_KEY, json.dumps(opened.meta))
        self.assertNotIn(MADE_UP_KEY, json.dumps(report))

    def test_the_key_is_in_no_file_log_or_error_of_an_interrupted_build(self):
        """The endpoint answers the first batch and refuses the rest with a 401 whose body
        quotes the key. The build ends with the embedder's error (F98); the key is in no
        file left, in no record any logger handles, in nothing printed, and nowhere in the
        error or what it was raised from."""
        os.environ[KEY_VARIABLE] = MADE_UP_KEY
        path = self.scorer_store()
        requests = []

        def transport(url, headers, body):
            requests.append(body)
            if SCORER_TEXTS[0] not in json.loads(body)["input"]:
                return 401, json.dumps({"error": {"message": f"bad key {MADE_UP_KEY}"}}).encode()
            return 200, json.dumps({"data": [
                {"index": position, "embedding": openai_vector(text)}
                for position, text in enumerate(json.loads(body)["input"])]}).encode("utf-8")

        embedder = self.embed.OpenAIEmbedder(transport=transport, sleeper=lambda seconds: None)
        records = []
        root = logging.getLogger()
        level, was_disabled = root.level, logging.root.manager.disable
        printed = io.StringIO()
        handled = mock.patch.object(logging.Logger, "handle",
                                    lambda logger, record: records.append(record))
        root.setLevel(logging.NOTSET)
        logging.disable(logging.NOTSET)
        handled.start()
        try:
            with redirect_stdout(printed), redirect_stderr(printed):
                with self.assertRaises(self.embed.EmbedError) as caught:
                    self.index.build(path, self.out, embedder, batch=4)
        finally:
            handled.stop()
            root.setLevel(level)
            logging.disable(was_disabled)
        self.assertIn("401", str(caught.exception))
        self.assertGreaterEqual(len(requests), 2)
        self.assertEqual(sum(SCORER_TEXTS[0] in json.loads(body)["input"] for body in requests), 1)
        shown = "\n".join([str(caught.exception), repr(caught.exception),
                           "".join(traceback.format_exception(caught.exception)),
                           printed.getvalue(),
                           *(f"{record.getMessage()} {vars(record)!r}" for record in records)])
        self.assertNotIn(MADE_UP_KEY, shown)
        self.assertNotIn(MADE_UP_KEY[-12:], shown)
        files = [item for item in self.folder.rglob("*") if item.is_file()]
        self.assertIn(self.out, files)
        for item in files:
            content = item.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                self.assertNotIn(MADE_UP_KEY.encode(encoding), content, item.name)


if __name__ == "__main__":
    unittest.main()
