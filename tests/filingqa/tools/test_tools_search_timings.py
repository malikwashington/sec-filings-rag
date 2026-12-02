"""Search reliability in `tools.call`: the store deadline and the per-stage timings.

Run 7 had one search fail with "timeout" because the 5 s deadline also counted the
query embedding. The deadline now covers index and store work only, and a completed
search reports how long each stage took through `tools.stage_timings()`.

The deadline tests run on a virtual clock: `tools.monotonic` is replaced, the slow
embedder and the slow store advance it, and a recursive SQL query gives SQLite's
progress handler enough steps to look at the clock.
"""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from filingqa import embed, index, search, store, tools
from tests.support.s1b import scorer_store

SCOPE = tools.Scope(("AAA",), ("10-K", "10-Q"))
SEARCH_ARGS = {"query": "tariff lithium risks", "tickers": ["AAA"], "k": 3}
# Enough virtual-machine steps for SQLite to call the progress handler many times.
BUSY_SQL = ("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 200000) "
            "SELECT count(*) FROM n")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SlowQueryEmbedder(embed.FakeEmbedder):
    """The fake embedder, with each query embedding taking `seconds` on the clock."""

    def __init__(self, clock, seconds):
        super().__init__()
        self.clock = clock
        self.seconds = seconds

    def embed(self, texts, kind, usage=None):
        if kind == "query":
            self.clock.now += self.seconds
        return super().embed(texts, kind)


class SearchCase(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store_path = scorer_store(root)
        self.index_path = root / "index.bin"
        index.build(self.store_path, self.index_path, embed.FakeEmbedder())
        self.index = self.enterContext(closing(index.open_index(self.index_path)))
        self.db = self.enterContext(closing(store.open_store(self.store_path)))

    def settings(self, embedder, mode="vector"):
        return tools.SearchSettings(mode=mode, embedder=embedder, index=self.index)

    def search(self, settings, **options):
        return tools.call(self.db, SCOPE, "search_text", SEARCH_ARGS, "call-1",
                          settings=settings, **options)


class DeadlineTests(SearchCase):
    def slow_store(self, clock, seconds):
        """Patch the search so that, after it runs, the store takes `seconds` more."""
        real = search.search_text

        def slow(db, *args, **kwargs):
            items = real(db, *args, **kwargs)
            clock.now += seconds
            db.execute(BUSY_SQL).fetchone()
            return items

        return mock.patch.object(tools.search, "search_text", slow)

    def test_a_slow_query_embedding_is_not_a_timeout(self):
        """4.5 s embedding plus 1 s of store work is 5.5 s in all, but only 1 s counts."""
        clock = Clock()
        settings = self.settings(SlowQueryEmbedder(clock, 4.5))
        with mock.patch.object(tools, "monotonic", clock), self.slow_store(clock, 1.0):
            result = self.search(settings, max_seconds=5.0)
        self.assertTrue(result["items"])

    def test_a_slow_store_is_still_a_timeout(self):
        clock = Clock()
        settings = self.settings(SlowQueryEmbedder(clock, 0.0))
        with mock.patch.object(tools, "monotonic", clock), self.slow_store(clock, 5.1):
            with self.assertRaises(tools.ToolError) as caught:
                self.search(settings, max_seconds=5.0)
        self.assertEqual(caught.exception.code, "timeout")

    def test_a_slow_store_after_a_slow_embedding_is_still_a_timeout(self):
        clock = Clock()
        settings = self.settings(SlowQueryEmbedder(clock, 4.5))
        with mock.patch.object(tools, "monotonic", clock), self.slow_store(clock, 5.1):
            with self.assertRaises(tools.ToolError) as caught:
                self.search(settings, max_seconds=5.0)
        self.assertEqual(caught.exception.code, "timeout")

    def test_a_timed_out_search_reports_no_timings(self):
        clock = Clock()
        settings = self.settings(SlowQueryEmbedder(clock, 0.0))
        with mock.patch.object(tools, "monotonic", clock), self.slow_store(clock, 5.1), \
                tools.stage_timings() as timings:
            with self.assertRaises(tools.ToolError):
                self.search(settings, max_seconds=5.0)
        self.assertEqual(timings, {})


class StageTimingTests(SearchCase):
    def test_a_vector_search_reports_embed_index_and_store_seconds(self):
        with tools.stage_timings() as timings:
            self.search(self.settings(embed.FakeEmbedder()))
        self.assertEqual(set(timings), {"embed", "index", "store"})
        for stage, seconds in timings.items():
            self.assertIsInstance(seconds, float, stage)
            self.assertGreaterEqual(seconds, 0.0, stage)
        self.assertGreater(timings["embed"], 0.0)
        self.assertGreater(timings["index"], 0.0)

    def test_the_embed_time_covers_the_embedder_s_own_time(self):
        clock = Clock()
        with mock.patch.object(tools, "monotonic", clock), tools.stage_timings() as timings:
            self.search(self.settings(SlowQueryEmbedder(clock, 4.5)))
        self.assertGreaterEqual(timings["embed"], 4.5)
        self.assertGreaterEqual(timings["store"], 0.0)

    def test_the_store_time_leaves_out_the_embedding(self):
        clock = Clock()
        real = search.search_text

        def slow(db, *args, **kwargs):
            items = real(db, *args, **kwargs)
            clock.now += 0.75
            return items

        with mock.patch.object(tools, "monotonic", clock), \
                mock.patch.object(tools.search, "search_text", slow), \
                tools.stage_timings() as timings:
            self.search(self.settings(SlowQueryEmbedder(clock, 3.0)))
        self.assertEqual(timings["embed"], 3.0)
        # The index scan is timed on the real clock, so it is taken out of 0.75 s.
        self.assertAlmostEqual(timings["store"] + timings["index"], 0.75, delta=1e-9)

    def test_a_keyword_search_spends_nothing_on_embedding_or_the_index(self):
        with tools.stage_timings() as timings:
            self.search(self.settings(embed.FakeEmbedder(), mode="any"))
        self.assertEqual((timings["embed"], timings["index"]), (0.0, 0.0))
        self.assertGreaterEqual(timings["store"], 0.0)

    def test_timings_stay_out_of_the_result_and_the_payload(self):
        settings = self.settings(embed.FakeEmbedder())
        plain = self.search(settings)
        with tools.stage_timings() as timings:
            timed = self.search(settings)
        self.assertTrue(timings)
        self.assertEqual(timed, plain)
        self.assertNotIn("timings", timed)
        self.assertEqual(tools.payload("call-1", "search_text", timed),
                         tools.payload("call-1", "search_text", plain))

    def test_other_tools_report_no_timings(self):
        with tools.stage_timings() as timings:
            try:
                tools.call(self.db, SCOPE, "get_facts",
                           {"tickers": ["AAA"], "metric": "revenue", "span": "year"}, "call-1")
            except tools.ToolError:
                pass
        self.assertEqual(timings, {})

    def test_a_search_outside_the_block_needs_no_sink(self):
        self.assertTrue(self.search(self.settings(embed.FakeEmbedder()))["items"])


if __name__ == "__main__":
    unittest.main()
