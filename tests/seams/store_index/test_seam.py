"""Seam store_index, crossing: a store made by store.load, an index built from it by
index.build, and search_text in the vector mode through both.

The store is the one test_front.py defines and pins: four filings of three companies with
different forms and period ends, one block cut into two passages. The embedder is the fake
at 64 dimensions; no test opens a socket, sleeps or reads a key.

What crosses the seam (design-v1-s2.md, B6, IX1 to IX3, SE16):
- the passage ids in the index are exactly the loaded store's, in the store's order: every
  id is there once, and each has the vector of its own context line and text. The file's
  layout is the builder's choice (F95), so the order is seen through `nearest`: for several
  queries each id's score is the score of that passage's own text as a 16-bit float holds
  it, which a row filed under another id would not give;
- the index names the fingerprint of the loaded file (the load report's `store_sha256`);
- a vector search serves, nearest first, passages whose handles cover exactly the text
  served, from the filings of the tickers and forms asked for;
- the embedder is asked for every passage once, in the store's order, when the index is
  built, and for the query alone, once, when it is searched (F90); a search that cannot
  return anything asks nothing (F106.2); a finished index built again asks nothing (F96);
- an index is tied to its model as it is to its store: another name or another size is
  refused with `embedder` (B6, F97, SE16), and building onto it with another model starts
  again (F103);
- rebuilding the store invalidates the index: the store loaded again with one text changed
  is refused with `store_changed`, by `open_index` and so by every caller of it, until the
  index is built again from the new file.
"""
import os
import socket
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import embed, index, search, store  # noqa: E402
from tests.seams.store_index import test_front as front  # noqa: E402  (the loaded store is defined there)
from tests.support.s1b import passage_id, sha256_file  # noqa: E402

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the index tests need it"
N_K, N_Q, T_K, G_K = front.N_K, front.N_Q, front.T_K, front.G_K
P_CONTROLS = passage_id(N_K, 0, 0, 31)                          # "export controls widened sharply"
P_LONG_FIRST = passage_id(N_K, 4, 0, front.LONG_CUT)            # the long block, first passage
P_LONG_REST = passage_id(N_K, 4, front.LONG_CUT, front.LONG_END)   # the long block, second passage
P_BATTERY = passage_id(T_K, 4, 0, 27)                           # "battery supply stayed tight"
P_ADVERTISING = passage_id(G_K, 0, 0, 28)                       # "advertising risks rose again"
CHANGED_BLOCKS = {**front.BLOCKS, T_K: {0: "recall costs fell again", 4: front.BLOCKS[T_K][4]}}


class AskedEmbedder:
    """The fake embedder, keeping what it is asked: (texts, kind) for every request."""

    def __init__(self, dims=64):
        self._inner = embed.FakeEmbedder(dims)
        self.name, self.dims, self.max_tokens = self._inner.name, self._inner.dims, self._inner.max_tokens
        self.asked = []

    def embed(self, texts, kind):
        self.asked.append((list(texts), kind))
        return self._inner.embed(texts, kind)


class StoreIndexCrossingCase(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("OPENAI_API_KEY", None)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                            (socket, "create_connection"), (socket, "getaddrinfo"), (time, "sleep")):
            guard = mock.patch.object(owner, name, side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path, self.load_report = front.load_store(self.folder)
        self.index_path = self.folder / "index.bin"
        self.fake = embed.FakeEmbedder(64)        # the test's own, for the scores expected
        self.embedder = AskedEmbedder(64)         # the one the build and the search are given
        self.report = index.build(self.store_path, self.index_path, self.embedder)
        self.asked_by_the_build = list(self.embedder.asked)
        self.embedder.asked.clear()

    def open(self, index_path=None, store_path=None):
        opened = index.open_index(index_path or self.index_path,
                                  store.fingerprint(store_path or self.store_path), "fake-64")
        self.addCleanup(opened.close)
        return opened

    def db(self, store_path=None):
        db = store.open_store(store_path or self.store_path)
        self.addCleanup(db.close)
        return db

    def scores(self, text, rows):
        held = self.fake.embed([front.context_text(row) for row in rows], "passage")
        held = held.astype(np.float16).astype(np.float32)
        return [float(score) for score in held @ self.fake.embed([text], "query")[0].astype(np.float32)]

    def expected_ids(self, text, rows):
        pairs = sorted(zip((row[0] for row in rows), self.scores(text, rows)),
                       key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower and higher - lower < 1e-4:
                self.fail(f"the test's scores are too close to order: {higher} and {lower}")
        return [identity for identity, _ in pairs]

    def vector(self, text):
        return self.fake.embed([text], "query")[0]

    def search(self, query, tickers=None, forms=None, k=20, store_path=None, opened=None, **more):
        return search.search_text(self.db(store_path), query, tickers, forms, k=k, mode="vector",
                                  index=opened or self.open(), embedder=self.embedder, **more)


class StoreIndexCrossingTests(StoreIndexCrossingCase):
    def test_the_index_holds_exactly_the_loaded_store_s_passage_ids(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        rows = front.expected_rows()
        opened = self.open()
        found = index.nearest(opened, self.vector("export controls"), None, 1000)
        self.assertEqual(len(found), front.PASSAGES)
        self.assertEqual(sorted(identity for identity, _ in found), sorted(row[0] for row in rows))
        self.assertEqual((self.report["passages"], self.report["filings"]), (front.PASSAGES, 4))
        self.assertEqual(opened.meta["passages"], str(front.PASSAGES))
        with closing(store.open_store(self.store_path)) as db:
            self.assertEqual(sorted(identity for identity, _ in found),
                             [row[0] for row in db.execute("SELECT passage_id FROM passage ORDER BY passage_id")])

    def test_the_build_asked_for_every_passage_once_in_the_store_s_order(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built.
        IX1: the texts are the context line and the passage, in (accession, block, start)
        order, of the kind `passage`."""
        self.assertEqual([text for texts, _ in self.asked_by_the_build for text in texts],
                         [front.context_text(row) for row in front.expected_rows()])
        self.assertEqual({kind for _, kind in self.asked_by_the_build}, {"passage"})

    def test_a_finished_index_built_again_asks_for_nothing(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built.
        F96."""
        data = self.index_path.read_bytes()
        again = index.build(self.store_path, self.index_path, self.embedder)
        self.assertEqual(self.embedder.asked, [])
        self.assertEqual(self.index_path.read_bytes(), data)
        self.assertEqual((again["index_sha256"], again["passages"]), (self.report["index_sha256"], front.PASSAGES))

    def test_a_search_asks_for_its_query_once_and_for_no_passage(self):
        """F90: the vectors of the passages come from the index, not from the embedder."""
        query = "Which export controls widened?"
        opened = self.open()
        self.search(query, opened=opened)
        self.assertEqual(self.embedder.asked, [([query], "query")])
        self.search(query, ["NVDA"], ["10-K"], k=1, opened=opened)
        self.assertEqual(self.embedder.asked, [([query], "query")] * 2)

    def test_a_search_that_can_return_nothing_asks_for_nothing(self):
        """F106.2: a scope that holds no filing, an empty filter list, a text with no word."""
        opened = self.open()
        for tickers, forms, query in ((["GOOG"], None, "export controls"), (["TSLA"], ["10-Q"], "export controls"),
                                      ([], None, "export controls"), (None, [], "export controls"),
                                      (["NVDA"], None, "?!")):
            with self.subTest(tickers=tickers, forms=forms, query=query):
                self.assertEqual(self.search(query, tickers, forms, opened=opened), [])
        self.assertEqual(self.embedder.asked, [])

    def test_the_scope_is_applied_before_the_nearest_are_taken(self):
        """SE16: the candidates are the nearest passages of the scope's filings. With one
        candidate asked for, a scope that does not hold the nearest passage of the whole
        store still gives its own nearest."""
        rows = front.expected_rows()
        query = "export controls widened"
        opened = self.open()
        self.assertEqual(self.search(query, k=1, depth=1, opened=opened)[0]["passage_id"], P_CONTROLS)
        for tickers, forms, filings in ((["TSLA"], None, {T_K}), (["GOOGL"], None, {G_K}),
                                        (["NVDA"], ["10-Q"], {N_Q}), (None, ["10-Q"], {N_Q})):
            with self.subTest(tickers=tickers, forms=forms):
                best = self.expected_ids(query, [row for row in rows if row[1] in filings])[0]
                self.assertNotEqual(best, P_CONTROLS)
                items = self.search(query, tickers, forms, k=1, depth=1, opened=opened)
                self.assertEqual([item["passage_id"] for item in items], [best])

    def test_the_ids_are_in_the_store_s_order_beside_their_vectors(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built.
        Each id's score is that of its own passage, for queries that single out a prose
        passage, each half of the cut block, a context line, and an exhibit line."""
        rows = front.expected_rows()
        opened = self.open()
        queries = ("export controls widened", "smelter backlog delayed deliveries of sponge metal",
                   "hafnium offtake zirconium refiners", "TSLA 10-K period ending 2025-12-31",
                   "End of the exhibit", "battery supply advertising risks")
        for text in queries:
            with self.subTest(query=text):
                found = dict(index.nearest(opened, self.vector(text), None, 1000))
                expected = dict(zip((row[0] for row in rows), self.scores(text, rows)))
                self.assertEqual(set(found), set(expected))
                for identity, score in expected.items():
                    self.assertAlmostEqual(found[identity], score, places=6, msg=identity)
        # Taken together the queries tell every passage from every other.
        signatures = {tuple(round(score, 4) for score in column)
                      for column in zip(*(self.scores(text, rows) for text in queries))}
        self.assertEqual(len(signatures), front.PASSAGES)

    def test_the_loaded_store_indexed_in_small_batches_gives_the_same_scores(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built.
        The cut block's two passages fall in different batches of three."""
        opened = self.open()
        out = self.folder / "index-3.bin"
        index.build(self.store_path, out, self.embedder, batch=3)
        batched = self.open(out)
        for text in ("export controls widened", "smelter backlog delayed deliveries of sponge metal"):
            with self.subTest(query=text):
                self.assertEqual(index.nearest(batched, self.vector(text), None, 1000),
                                 index.nearest(opened, self.vector(text), None, 1000))
                self.assertEqual(len(index.nearest(batched, self.vector(text), None, 1000)), front.PASSAGES)

    def test_the_index_names_the_file_the_loader_wrote(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        opened = self.open()
        self.assertEqual(self.report["store_sha256"], self.load_report["store_sha256"])
        self.assertEqual(opened.store_sha256, self.load_report["store_sha256"])
        self.assertEqual(opened.store_sha256, sha256_file(self.store_path))
        self.assertEqual((opened.embedder, opened.dims), ("fake-64", 64))
        self.assertEqual(opened.sha256, self.report["index_sha256"])
        self.assertEqual(opened.sha256, sha256_file(self.index_path))

    def test_a_vector_search_through_both_serves_the_nearest_passages(self):
        rows = front.expected_rows()
        for query in ("export controls widened", "battery supply advertising risks"):
            with self.subTest(query=query):
                items = self.search(query)
                self.assertEqual([item["passage_id"] for item in items], self.expected_ids(query, rows))
                self.assertEqual(len(items), front.PASSAGES)
        self.assertEqual(self.search("export controls widened", k=1)[0]["passage_id"], P_CONTROLS)

    def test_each_half_of_the_cut_block_is_served_as_its_own_passage(self):
        first = self.search("hafnium offtake zirconium refiners ore lots assayed", k=1)[0]
        self.assertEqual((first["passage_id"], first["accession"]), (P_LONG_FIRST, N_K))
        second = self.search("smelter backlog delayed deliveries of sponge metal", k=1)[0]
        self.assertEqual((second["passage_id"], second["accession"]), (P_LONG_REST, N_K))
        self.assertTrue(second["handle"].startswith(f"S-{N_K}/4@"))
        offset = int(second["handle"].split("@")[1].split("-")[0])
        self.assertGreaterEqual(offset, front.LONG_CUT)   # inside the second passage, not the first

    def test_the_tickers_and_forms_of_the_loaded_filings_bound_the_search(self):
        rows = front.expected_rows()
        query = "battery supply advertising risks"
        cases = ((["NVDA"], None, {N_K, N_Q}), (["TSLA"], None, {T_K}), (["GOOGL"], None, {G_K}),
                 (["TSLA", "GOOGL"], ["10-K"], {T_K, G_K}), (None, ["10-Q"], {N_Q}),
                 (["NVDA"], ["10-K"], {N_K}), (["GOOG"], None, set()), (["TSLA"], ["10-Q"], set()))
        for tickers, forms, filings in cases:
            with self.subTest(tickers=tickers, forms=forms):
                items = self.search(query, tickers, forms)
                self.assertEqual([item["passage_id"] for item in items],
                                 self.expected_ids(query, [row for row in rows if row[1] in filings]))
                self.assertEqual({item["accession"] for item in items}, filings)
        self.assertEqual(self.search(query, ["TSLA"], k=1)[0]["passage_id"], P_BATTERY)
        self.assertEqual(self.search(query, ["GOOGL"], k=1)[0]["passage_id"], P_ADVERTISING)

    def test_every_item_says_exactly_what_was_served(self):
        """Design-v1.md section 1: a handle covers exactly the snippet of the one copy served,
        and the item's filing fields are the loaded filing's."""
        db = self.db()
        items = self.search("smelter backlog export controls", k=20)
        self.assertEqual(len(items), front.PASSAGES)
        self.assertEqual(len({item["handle"] for item in items}), front.PASSAGES)
        for item in items:
            with self.subTest(passage=item["passage_id"]):
                self.assertEqual(set(item), {"kind", "handle", "text", "ticker", "accession", "form",
                                             "filed", "passage_id"})
                _, ticker, _, form, filed, _ = front.FILINGS[item["accession"]]
                self.assertEqual((item["kind"], item["ticker"], item["form"], item["filed"]),
                                 ("evidence", ticker, form, filed))
                accession, block, start, end = db.execute(
                    "SELECT accession, block, start, end FROM passage WHERE passage_id = ?",
                    (item["passage_id"],)).fetchone()
                self.assertEqual(item["accession"], accession)
                place, _, span = item["handle"].partition("@")
                self.assertEqual(place, f"S-{accession}/{block}")
                first, last = (int(number) for number in span.split("-"))
                self.assertTrue(start <= first < last <= end)
                text, = db.execute("SELECT text FROM block WHERE accession = ? AND ordinal = ?",
                                   (accession, block)).fetchone()
                self.assertEqual(item["text"], text[first:last])
                # The snippet rule is unchanged (SE16): it starts at the first of the query's
                # words in the passage, or at the passage's start when it has none, and runs
                # for 300 characters or to the passage's end.
                passage = text[start:end].lower()
                found = [passage.find(word) for word in ("smelter", "backlog", "export", "controls")
                         if word in passage]
                self.assertEqual(first, start + (min(found) if found else 0))
                self.assertEqual(last, min(first + 300, end))
        by_id = {item["passage_id"]: item for item in items}
        self.assertEqual(by_id[P_CONTROLS]["handle"], f"S-{N_K}/0@0-31")
        self.assertEqual(by_id[P_LONG_REST]["handle"], f"S-{N_K}/4@{front.LONG_CUT + 1}-{front.LONG_END}")
        self.assertEqual(by_id[P_LONG_FIRST]["handle"], f"S-{N_K}/4@0-300")   # none of the words

    def test_building_and_searching_change_neither_file(self):
        self.search("export controls widened")
        self.assertEqual(sha256_file(self.store_path), self.load_report["store_sha256"])
        self.assertEqual(sha256_file(self.index_path), self.report["index_sha256"])


class OtherModelTests(StoreIndexCrossingCase):
    """B6, F97, SE16, F103: vectors of two models are never compared or mixed."""

    def other_embedders(self):
        other_name = AskedEmbedder(64)
        other_name.name = "another-model-64"   # the index's size under another name
        other_size = AskedEmbedder(32)
        other_size.name = "fake-64"            # the index's name with rows of another size
        return (("name", other_name), ("size", other_size), ("both", AskedEmbedder(32)))

    def test_the_index_is_not_opened_for_another_model_s_name(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        for name in ("fake-32", "fake", "another-model-64", "text-embedding-3-small"):
            with self.subTest(embedder=name):
                with self.assertRaises(index.IndexMismatch) as caught:
                    index.open_index(self.index_path, self.load_report["store_sha256"], name)
                self.assertEqual(caught.exception.reason, "embedder")

    def test_a_search_with_another_model_is_refused_and_asks_nothing(self):
        opened = self.open()
        for case, other in self.other_embedders():
            for mode in ("vector", "hybrid"):
                with self.subTest(differs_in=case, mode=mode):
                    with self.assertRaises(index.IndexMismatch) as caught:
                        search.search_text(self.db(), "export controls", ["NVDA"], None, mode=mode,
                                           index=opened, embedder=other)
                    self.assertEqual(caught.exception.reason, "embedder")
            self.assertEqual(other.asked, [])

    def test_building_onto_the_index_with_another_model_starts_again(self):
        other = AskedEmbedder(128)
        report = index.build(self.store_path, self.index_path, other)
        self.assertEqual((report["embedder"], report["dims"], report["passages"]), ("fake-128", 128, front.PASSAGES))
        self.assertEqual([text for texts, _ in other.asked for text in texts],
                         [front.context_text(row) for row in front.expected_rows()])
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, self.load_report["store_sha256"], "fake-64")
        self.assertEqual(caught.exception.reason, "embedder")
        opened = index.open_index(self.index_path, self.load_report["store_sha256"], "fake-128")
        self.addCleanup(opened.close)
        items = search.search_text(self.db(), "export controls widened", None, None, k=20, mode="vector",
                                   index=opened, embedder=other)
        self.assertEqual(len(items), front.PASSAGES)
        self.assertEqual(items[0]["passage_id"], P_CONTROLS)


class RebuiltStoreTests(StoreIndexCrossingCase):
    """B6: a store that is rebuilt has a new fingerprint, so its old index is refused until
    rebuilt."""

    def setUp(self):
        super().setUp()
        self.rebuilt, self.rebuilt_report = front.load_store(self.folder, CHANGED_BLOCKS, "rebuilt.sqlite")

    def test_the_old_index_is_refused_for_the_rebuilt_store(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        self.assertNotEqual(self.rebuilt_report["store_sha256"], self.load_report["store_sha256"])
        # Every passage id is the same in both stores: only the fingerprint tells them apart.
        self.assertEqual([row[0] for row in front.read_rows(self.rebuilt)],
                         [row[0] for row in front.read_rows(self.store_path)])
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, store.fingerprint(self.rebuilt))
        self.assertEqual(caught.exception.reason, "store_changed")
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, self.rebuilt_report["store_sha256"], "fake-64")
        self.assertEqual(caught.exception.reason, "store_changed")

    def test_the_old_index_is_refused_when_the_store_is_rebuilt_in_its_place(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        index.open_index(self.index_path, store.fingerprint(self.store_path)).close()   # it opened
        os.replace(self.rebuilt, self.store_path)
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, store.fingerprint(self.store_path))
        self.assertEqual(caught.exception.reason, "store_changed")

    def test_the_old_index_still_opens_for_the_store_it_was_built_from(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        opened = self.open()
        self.assertEqual(index.nearest(opened, self.vector("export controls widened"), None, 1)[0][0],
                         P_CONTROLS)

    def test_an_index_built_again_from_the_rebuilt_store_serves_its_new_text(self):
        new_index = self.folder / "index-rebuilt.bin"
        report = index.build(self.rebuilt, new_index, self.embedder)
        self.assertEqual(report["store_sha256"], self.rebuilt_report["store_sha256"])
        self.assertNotEqual(report["index_sha256"], self.report["index_sha256"])
        opened = self.open(new_index, self.rebuilt)
        rows = front.expected_rows(CHANGED_BLOCKS)
        found = dict(index.nearest(opened, self.vector("recall costs fell"), None, 1000))
        expected = dict(zip((row[0] for row in rows), self.scores("recall costs fell", rows)))
        self.assertEqual(set(found), set(expected))
        for identity, score in expected.items():
            self.assertAlmostEqual(found[identity], score, places=6, msg=identity)
        item = self.search("recall costs fell", ["TSLA"], k=1, store_path=self.rebuilt, opened=opened)[0]
        self.assertEqual((item["passage_id"], item["text"]), (passage_id(T_K, 0, 0, 23), "recall costs fell again"))

    def test_the_index_built_again_asked_for_every_passage_of_the_rebuilt_store(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        new_index = self.folder / "index-rebuilt.bin"
        index.build(self.rebuilt, new_index, self.embedder)
        self.assertEqual([text for texts, _ in self.embedder.asked for text in texts],
                         [front.context_text(row) for row in front.expected_rows(CHANGED_BLOCKS)])
        self.assertEqual({kind for _, kind in self.embedder.asked}, {"passage"})

    def test_building_onto_the_old_index_from_the_rebuilt_store_starts_again(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built.
        F103: a build onto a finished index of another store starts again from the first
        passage and never mixes vectors."""
        report = index.build(self.rebuilt, self.index_path, self.embedder)
        self.assertEqual((report["store_sha256"], report["passages"]),
                         (self.rebuilt_report["store_sha256"], front.PASSAGES))
        rows = front.expected_rows(CHANGED_BLOCKS)
        # Every passage of the rebuilt store was asked for again, in its order: no vector
        # of the old store is kept, not even for a text that did not change.
        self.assertEqual([text for texts, _ in self.embedder.asked for text in texts],
                         [front.context_text(row) for row in rows])
        opened = self.open(self.index_path, self.rebuilt)
        # The text that was replaced scores as the new text does, for the new words and
        # for the old ones, and each id is there once.
        for text in ("recall costs fell", "recall risks grew"):
            with self.subTest(query=text):
                pairs = index.nearest(opened, self.vector(text), None, 1000)
                self.assertEqual(len(pairs), front.PASSAGES)
                found = dict(pairs)
                self.assertEqual(set(found), {row[0] for row in rows})
                for identity, score in zip((row[0] for row in rows), self.scores(text, rows)):
                    self.assertAlmostEqual(found[identity], score, places=6, msg=identity)
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, self.load_report["store_sha256"])
        self.assertEqual(caught.exception.reason, "store_changed")


if __name__ == "__main__":
    unittest.main()
