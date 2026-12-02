"""Seam store_index, consuming end: index.build, open_index and search_text in the vector
and hybrid modes accept a store of the shape the loader writes.

The stores here are written row by row, not loaded, so that this end is tested apart from
the loader. They have the loader's whole schema (store.create_schema, through
tests/support/s1b.py's build_store): filings of several companies and forms, a block cut
into two passages, and a filing with no passage at all.

What is stated (design-v1-s2.md, B6, IX1 to IX3, SE16 and SE17, rulings F87, F88, F94, F100):
the passage ids in the index are exactly the store's, each with the vector of its own
context line and text, in (accession, block, start) order; the index names the store's
fingerprint and refuses another store's; a vector search serves passages of the store's
own rows, within the tickers and forms asked for; the embedder is asked for the query
alone; neither file is changed by reading it.

The index's file layout is the builder's choice (F95), so "in order" is seen from outside:
`nearest` gives every id once, and each id's score is the dot product of the query with the
row of that passage's own text, held as a 16-bit float. A row filed under a neighbour's id
would give the neighbour's score. The embedder is the fake at 64 dimensions.
"""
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
from filingqa import embed, index, search, store  # noqa: E402
from tests.support.s1b import build_store, filing, passage_id, sha256_file  # noqa: E402

try:
    import numpy as np
except ImportError:   # atom PY3 adds numpy to the project
    np = None

NO_NUMPY = "numpy is not installed (atom PY3 adds it): the index tests need it"
K_OLD, Q_MID, K_NEW, OTHER_K, OTHER_Q, EMPTY = (
    "0000000001-25-000001", "0000000001-25-000002", "0000000001-26-000001",
    "0000000002-26-000001", "0000000002-26-000002", "0000000003-26-000001",
)
NICKEL_FIRST = "Nickel hedges offset currency swings partly."
NICKEL_BLOCK = NICKEL_FIRST + " Smelter outages delayed nickel shipments twice."
NICKEL_CUT = len(NICKEL_FIRST)
FILINGS = (
    filing(K_OLD, "AAA", "10-K", "2025-02-10", ["Cobalt sourcing tariff lithium risks persist."]),
    filing(Q_MID, "AAA", "10-Q", "2025-08-10", ["Quarterly logistics remained broadly steady overall.",
                                                (NICKEL_BLOCK, [NICKEL_CUT])]),
    filing(K_NEW, "AAA", "10-K", "2026-02-10", ["Tariff lithium exposure widened again materially.",
                                                "Headcount grew modestly within engineering teams."]),
    filing(OTHER_K, "BBB", "10-K", "2026-01-15", ["Lithium risks intensified amid cobalt shortages.",
                                                  "Warehouse leases renewed under longer terms."]),
    filing(OTHER_Q, "BBB", "10-Q", "2026-04-15", ["Tariff refunds arrived later than planned."]),
    filing(EMPTY, "CCC", "10-K", "2026-03-01", []),   # a filing with no block and no passage
)
PASSAGES = 9   # AAA 6 (K_OLD 1, Q_MID 3, K_NEW 2), BBB 3, CCC 0
LEADER = passage_id(K_OLD, 0, 0, 45)   # the one passage with "tariff", "lithium" and "risks"
QUERY = "tariff lithium risks"


class AskedEmbedder:
    """The fake embedder, keeping what it is asked: (texts, kind) for every request."""

    def __init__(self, dims=64):
        self._inner = embed.FakeEmbedder(dims)
        self.name, self.dims, self.max_tokens = self._inner.name, self._inner.dims, self._inner.max_tokens
        self.asked = []

    def embed(self, texts, kind):
        self.asked.append((list(texts), kind))
        return self._inner.embed(texts, kind)


def store_rows(store_path):
    """(passage id, accession, ticker, form, text embedded) in (accession, block, start) order."""
    with closing(sqlite3.connect(store_path)) as db:
        rows = db.execute(
            """SELECT p.passage_id, p.accession, f.ticker, f.form, f.period_end,
                      substr(b.text, p.start + 1, p.end - p.start)
               FROM passage AS p
               JOIN filing AS f ON f.accession = p.accession
               JOIN block AS b ON b.accession = p.accession AND b.ordinal = p.block
               ORDER BY p.accession, p.block, p.start""").fetchall()
    return [(identity, accession, ticker, form,
             f"{ticker or ''} {form or ''} period ending {period_end or ''}. " + text)
            for identity, accession, ticker, form, period_end, text in rows]


class BackCase(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest(NO_NUMPY)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("OPENAI_API_KEY", None)
        for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"), (socket, "create_connection"),
                            (socket, "getaddrinfo"), (time, "sleep")):
            guard = mock.patch.object(owner, name, side_effect=AssertionError(f"a test called {name}"))
            guard.start()
            self.addCleanup(guard.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.store_path = build_store(self.folder / "store.sqlite", FILINGS)
        self.store_sha256 = sha256_file(self.store_path)
        self.index_path = self.folder / "index.bin"
        self.embedder = AskedEmbedder(64)
        self.report = index.build(self.store_path, self.index_path, self.embedder)
        self.opened = index.open_index(self.index_path, self.store_sha256, "fake-64")
        self.addCleanup(self.opened.close)
        self.db = store.open_store(self.store_path)
        self.addCleanup(self.db.close)

    def scores(self, text, rows):
        """Each row's score for the query text, as IX3 states it: the dot product of the
        query with the row held as a 16-bit float."""
        fake = embed.FakeEmbedder(64)
        held = fake.embed([row[4] for row in rows], "passage").astype(np.float16).astype(np.float32)
        return [float(score) for score in held @ fake.embed([text], "query")[0].astype(np.float32)]

    def expected_ids(self, text, tickers=None, forms=None):
        rows = [row for row in store_rows(self.store_path)
                if (tickers is None or row[2] in tickers) and (forms is None or row[3] in forms)]
        pairs = sorted(zip((row[0] for row in rows), self.scores(text, rows)),
                       key=lambda pair: (-pair[1], pair[0]))
        for (_, higher), (_, lower) in zip(pairs, pairs[1:]):
            if higher != lower and higher - lower < 1e-4:
                self.fail(f"the test's scores are too close to order: {higher} and {lower}")
        return [identity for identity, _ in pairs]


class StoreIndexBackTests(BackCase):
    def test_the_index_holds_exactly_the_store_s_passage_ids(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        rows = store_rows(self.store_path)
        self.assertEqual(len(rows), PASSAGES)
        vector = embed.FakeEmbedder(64).embed([QUERY], "query")[0]
        found = index.nearest(self.opened, vector, None, 1000)
        self.assertEqual(sorted(identity for identity, _ in found), sorted(row[0] for row in rows))
        self.assertEqual(len(found), PASSAGES)
        self.assertEqual((self.report["passages"], self.report["filings"]), (PASSAGES, 5))
        self.assertEqual(self.opened.meta["passages"], str(PASSAGES))

    def test_each_id_has_the_vector_of_its_own_passage(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built.
        The ids are in the store's order beside their vectors: for several queries, every
        id's score is the score of that passage's own context line and text."""
        rows = store_rows(self.store_path)
        queries = (QUERY, "nickel smelter outages", "warehouse leases headcount logistics",
                   "BBB 10-Q period ending 2026-04-15", "hedges refunds cobalt")
        for text in queries:
            with self.subTest(query=text):
                vector = embed.FakeEmbedder(64).embed([text], "query")[0]
                found = dict(index.nearest(self.opened, vector, None, 1000))
                expected = dict(zip((row[0] for row in rows), self.scores(text, rows)))
                self.assertEqual(set(found), set(expected))
                for identity, score in expected.items():
                    self.assertAlmostEqual(found[identity], score, places=6, msg=identity)
        # Taken together the queries tell every passage from every other, so a row filed
        # under another passage's id would be seen.
        signatures = {tuple(round(score, 4) for score in column)
                      for column in zip(*(self.scores(text, rows) for text in queries))}
        self.assertEqual(len(signatures), PASSAGES)

    def test_an_index_built_in_small_batches_holds_the_same_ids_and_vectors(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        vector = embed.FakeEmbedder(64).embed([QUERY], "query")[0]
        whole = index.nearest(self.opened, vector, None, 1000)
        for batch in (1, 2, 4):
            with self.subTest(batch=batch):
                out = self.folder / f"index-{batch}.bin"
                report = index.build(self.store_path, out, embed.FakeEmbedder(64), batch=batch)
                self.assertEqual(report["passages"], PASSAGES)
                opened = index.open_index(out, self.store_sha256, "fake-64")
                self.addCleanup(opened.close)
                self.assertEqual(index.nearest(opened, vector, None, 1000), whole)

    def test_the_passages_were_asked_for_in_the_store_s_order_and_only_as_passages(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        self.assertEqual([text for texts, _ in self.embedder.asked for text in texts],
                         [row[4] for row in store_rows(self.store_path)])
        self.assertEqual({kind for _, kind in self.embedder.asked}, {"passage"})
        # The nearest passages of a scope are found without asking the embedder anything more.
        vector = embed.FakeEmbedder(64).embed([QUERY], "query")[0]
        asked = len(self.embedder.asked)
        self.assertEqual(index.nearest(self.opened, vector, [K_OLD], 1)[0][0], LEADER)
        self.assertEqual(len(self.embedder.asked), asked)

    def test_a_scope_of_filings_gives_only_their_passages_and_none_for_a_filing_without_any(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        vector = embed.FakeEmbedder(64).embed([QUERY], "query")[0]
        rows = store_rows(self.store_path)
        for scope in ([Q_MID], [K_OLD, K_NEW], [OTHER_K, OTHER_Q, EMPTY]):
            with self.subTest(scope=scope):
                found = index.nearest(self.opened, vector, scope, 1000)
                self.assertEqual(sorted(identity for identity, _ in found),
                                 sorted(row[0] for row in rows if row[1] in scope))
        self.assertEqual(index.nearest(self.opened, vector, [EMPTY], 1000), [])

    def test_the_index_names_this_store_and_refuses_another(self):
        """DELIBERATE PIN: it passes today, the index (IX1 to IX3) being built."""
        self.assertEqual(self.opened.store_sha256, self.store_sha256)
        self.assertEqual(self.report["store_sha256"], self.store_sha256)
        self.assertEqual(self.opened.sha256, sha256_file(self.index_path))
        other = build_store(self.folder / "other.sqlite", FILINGS[:-1])   # the same passages, one filing fewer
        self.assertEqual([row[0] for row in store_rows(other)], [row[0] for row in store_rows(self.store_path)])
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, store.fingerprint(other))
        self.assertEqual(caught.exception.reason, "store_changed")
        # Its own search still works afterwards.
        vector = embed.FakeEmbedder(64).embed([QUERY], "query")[0]
        self.assertEqual(index.nearest(self.opened, vector, None, 1)[0][0], LEADER)


class StoreSearchBackTests(BackCase):
    def vector_search(self, query, tickers=None, forms=None, k=10, mode="vector", **more):
        return search.search_text(self.db, query, tickers, forms, k=k, mode=mode, index=self.opened,
                                  embedder=self.embedder, **more)

    def test_vector_search_serves_the_store_s_passages_nearest_first(self):
        items = self.vector_search(QUERY, k=20)
        self.assertEqual([item["passage_id"] for item in items], self.expected_ids(QUERY))
        self.assertEqual(len(items), PASSAGES)
        self.assertEqual(items[0]["passage_id"], LEADER)

    def test_every_item_is_a_row_of_the_store(self):
        """Each item's ticker, accession, form, filing date and id are one passage's own, and
        its handle covers exactly the text it carries (design-v1.md section 1, rule 2)."""
        for item in self.vector_search(QUERY, k=20):
            with self.subTest(passage=item["passage_id"]):
                self.assertEqual(set(item), {"kind", "handle", "text", "ticker", "accession", "form",
                                             "filed", "passage_id"})
                accession, block, start, end, ticker, form, filed = self.db.execute(
                    """SELECT p.accession, p.block, p.start, p.end, f.ticker, f.form, f.filed
                       FROM passage AS p JOIN filing AS f ON f.accession = p.accession
                       WHERE p.passage_id = ?""", (item["passage_id"],)).fetchone()
                self.assertEqual((item["accession"], item["ticker"], item["form"], item["filed"]),
                                 (accession, ticker, form, filed))
                place, _, span = item["handle"].partition("@")
                self.assertEqual(place, f"S-{accession}/{block}")
                first, last = (int(number) for number in span.split("-"))
                self.assertTrue(start <= first < last <= end)
                text, = self.db.execute("SELECT text FROM block WHERE accession = ? AND ordinal = ?",
                                        (accession, block)).fetchone()
                self.assertEqual(item["text"], text[first:last])

    def test_tickers_and_forms_bound_the_search_as_the_store_has_them(self):
        cases = ((["AAA"], None, 6), (["BBB"], None, 3), (["AAA", "BBB"], ["10-K"], 5),
                 (None, ["10-Q"], 4), (["BBB"], ["10-Q"], 1), (["CCC"], None, 0), (["ZZZ"], None, 0))
        for tickers, forms, count in cases:
            with self.subTest(tickers=tickers, forms=forms):
                items = self.vector_search(QUERY, tickers, forms, k=20)
                self.assertEqual([item["passage_id"] for item in items],
                                 self.expected_ids(QUERY, tickers, forms))
                self.assertEqual(len(items), count)

    def test_a_scope_with_no_filing_asks_the_embedder_nothing(self):
        """F106.2: no request is paid when the scope holds no filing, a filter list is empty
        or the text has no word."""
        asked = len(self.embedder.asked)
        for tickers, forms in ((["ZZZ"], None), (["CCC"], ["10-Q"]), (["BBB"], ["8-K"]), ([], None), (None, [])):
            with self.subTest(tickers=tickers, forms=forms):
                self.assertEqual(self.vector_search(QUERY, tickers, forms), [])
                self.assertEqual(self.vector_search(QUERY, tickers, forms, mode="hybrid"), [])
        self.assertEqual(self.vector_search("?!", ["AAA"]), [])
        self.assertEqual(len(self.embedder.asked), asked)

    def test_the_scope_is_applied_before_the_nearest_are_taken(self):
        """SE16: with one candidate asked for, a scope that does not hold the store's
        nearest passage still gives its own nearest."""
        self.assertEqual(self.vector_search(QUERY, k=1, depth=1)[0]["passage_id"], LEADER)
        for tickers, forms in ((["BBB"], None), (["AAA"], ["10-Q"]), (None, ["10-Q"]), (["BBB"], ["10-Q"])):
            with self.subTest(tickers=tickers, forms=forms):
                best = self.expected_ids(QUERY, tickers, forms)[0]
                self.assertNotEqual(best, LEADER)
                items = self.vector_search(QUERY, tickers, forms, k=1, depth=1)
                self.assertEqual([item["passage_id"] for item in items], [best])

    def test_the_snippet_starts_at_the_first_query_word_or_at_the_passage_s_start(self):
        """SE16 keeps the snippet rule. The second passage of the cut block starts at offset
        44 with a space; a passage holding none of the words is served from its start."""
        items = {item["passage_id"]: item for item in self.vector_search("outages lithium", ["AAA"], k=20)}
        self.assertEqual(len(items), 6)
        cases = ((passage_id(Q_MID, 1, NICKEL_CUT, len(NICKEL_BLOCK)), f"S-{Q_MID}/1@{NICKEL_CUT + 9}-{len(NICKEL_BLOCK)}",
                  "outages delayed nickel shipments twice."),
                 (passage_id(Q_MID, 1, 0, NICKEL_CUT), f"S-{Q_MID}/1@0-{NICKEL_CUT}", NICKEL_FIRST),
                 (LEADER, f"S-{K_OLD}/0@23-45", "lithium risks persist."))
        for identity, handle, text in cases:
            with self.subTest(handle=handle):
                self.assertEqual((items[identity]["handle"], items[identity]["text"]), (handle, text))

    def test_the_two_passages_of_a_cut_block_are_found_apart(self):
        first, second = (passage_id(Q_MID, 1, 0, NICKEL_CUT),
                         passage_id(Q_MID, 1, NICKEL_CUT, len(NICKEL_BLOCK)))
        self.assertEqual(self.vector_search("hedges offset currency swings", ["AAA"], k=1)[0]["passage_id"], first)
        found = self.vector_search("smelter outages delayed shipments twice", ["AAA"], k=1)[0]
        self.assertEqual(found["passage_id"], second)
        self.assertEqual(found["handle"].split("@")[0], f"S-{Q_MID}/1")

    def test_the_search_asks_the_embedder_for_the_query_alone(self):
        asked = len(self.embedder.asked)
        self.vector_search("Which tariff risks persist?", ["AAA"])
        self.vector_search("Which tariff risks persist?", ["AAA"], mode="hybrid")
        self.assertEqual(self.embedder.asked[asked:], [(["Which tariff risks persist?"], "query")] * 2)

    def test_hybrid_search_serves_rows_of_the_store_within_the_scope(self):
        items = self.vector_search(QUERY, ["AAA"], ["10-K"], k=20, mode="hybrid")
        scope = {row[0] for row in store_rows(self.store_path) if row[2] == "AAA" and row[3] == "10-K"}
        self.assertEqual({item["passage_id"] for item in items}, scope)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["passage_id"], LEADER)   # first by keywords and first by vectors

    def test_an_embedder_other_than_the_index_s_is_refused(self):
        """B6: another name or another size, each alone, is another model."""
        other_name = AskedEmbedder(64)
        other_name.name = "another-model-64"
        other_size = AskedEmbedder(128)
        other_size.name = "fake-64"
        for case, other in (("name", other_name), ("size", other_size), ("both", AskedEmbedder(128))):
            for mode in ("vector", "hybrid"):
                with self.subTest(differs_in=case, mode=mode):
                    with self.assertRaises(index.IndexMismatch) as caught:
                        search.search_text(self.db, QUERY, ["AAA"], None, mode=mode, index=self.opened,
                                           embedder=other)
                    self.assertEqual(caught.exception.reason, "embedder")
            self.assertEqual(other.asked, [])
        with self.assertRaises(index.IndexMismatch) as caught:
            index.open_index(self.index_path, self.store_sha256, "another-model-64")
        self.assertEqual(caught.exception.reason, "embedder")

    def test_reading_changes_neither_file(self):
        index_sha256 = sha256_file(self.index_path)
        self.vector_search(QUERY, k=20)
        self.vector_search(QUERY, ["AAA"], mode="hybrid")
        self.assertEqual((sha256_file(self.store_path), sha256_file(self.index_path)),
                         (self.store_sha256, index_sha256))
        self.assertEqual(index_sha256, self.report["index_sha256"])


if __name__ == "__main__":
    unittest.main()
