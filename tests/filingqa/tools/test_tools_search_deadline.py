"""TL16 measures local search time across the query embedding."""
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from filingqa import embed, index, store, tools
from tests.support.s1b import A_K1, build_store, filing


class TimedEmbedder(embed.FakeEmbedder):
    def __init__(self):
        super().__init__()
        self.now = 0.0
        self.query_count = 0

    def embed(self, texts, kind):
        if kind == "query":
            self.query_count += 1
            self.now += 4.9
        return super().embed(texts, kind)


class SearchDeadlineTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.fake = TimedEmbedder()
        path = build_store(root / "store.sqlite", [
            filing(A_K1, "AAA", "10-K", "2025-02-10", ["Tariffs increased costs."]),
        ])
        index_path = root / "index.bin"
        index.build(path, index_path, self.fake)
        opened = self.enterContext(closing(index.open_index(index_path)))
        self.settings = tools.SearchSettings(mode="vector", index=opened, embedder=self.fake)
        self.db = self.enterContext(closing(store.open_store(path)))
        self.enterContext(patch.object(tools, "monotonic", new=lambda: self.fake.now))

    def charge_sql(self, table, seconds):
        """The first read charges virtual time inside SQLite. The finite CTE lets its
        progress handler see the clock while the statement is still running."""
        def charge():
            nonlocal seconds
            self.fake.now += seconds
            seconds = 0
            return 1

        self.db.create_function(f"charge_{table}", 0, charge)
        self.db.execute(f"""
            CREATE TEMP VIEW {table} AS SELECT * FROM main.{table} WHERE (
                WITH RECURSIVE steps(n) AS (
                    VALUES(charge_{table}()) UNION ALL SELECT n + 1 FROM steps WHERE n < 2000
                ) SELECT max(n) FROM steps
            ) > 0
        """)

    def search(self):
        return tools.call(self.db, tools.Scope(("AAA",), ("10-K",)), "search_text",
                          {"query": "tariffs", "tickers": ["AAA"]}, "c",
                          max_seconds=5, settings=self.settings)

    def test_slow_embedding_leaves_sql_its_budget(self):
        """Expected to fail on head. A 4.9 s embed and 0.25 s of SQL still serve evidence."""
        self.charge_sql("block", 0.25)
        try:
            result = self.search()
        except tools.ToolError as error:
            self.fail(f"4.9 s of embedding and 0.25 s of SQL returned {error.code}")
        self.assertTrue(result["items"])
        self.assertEqual(self.fake.query_count, 1)
        self.assertGreater(self.fake.now, 5)

    def test_slow_sql_still_expires(self):
        """DELIBERATE PIN. SQL taking more than five seconds still produces a timeout."""
        self.charge_sql("block", 5.25)
        with self.assertRaises(tools.ToolError) as caught:
            self.search()
        self.assertEqual(caught.exception.code, "timeout")
        self.assertEqual(self.fake.query_count, 1)
        self.assertGreater(self.fake.now, 10)

    def test_sql_before_and_after_the_embed_share_one_budget(self):
        """DELIBERATE PIN. Two three-second SQL stages together exhaust the local budget."""
        self.charge_sql("filing", 3)
        self.charge_sql("block", 3)
        with self.assertRaises(tools.ToolError) as caught:
            self.search()
        self.assertEqual(caught.exception.code, "timeout")
        self.assertGreater(self.fake.now, 10)
