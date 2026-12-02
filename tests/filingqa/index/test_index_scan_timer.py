"""`index.scan_timer()` sums the seconds `nearest` spends inside its block."""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import numpy as np

from filingqa import embed, index
from tests.support.s1b import scorer_store


class ScanTimerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "index.bin"
        self.embedder = embed.FakeEmbedder()
        index.build(scorer_store(root), path, self.embedder)
        self.index = self.enterContext(closing(index.open_index(path)))
        self.vector = self.embedder.embed(["tariff"], "query")[0]

    def test_each_scan_inside_the_block_adds_to_the_total(self):
        with index.scan_timer() as spent:
            index.nearest(self.index, self.vector)
            first = spent[0]
            index.nearest(self.index, self.vector)
        self.assertGreater(first, 0.0)
        self.assertGreater(spent[0], first)

    def test_a_failed_scan_still_counts(self):
        with index.scan_timer() as spent:
            with self.assertRaises(ValueError):
                index.nearest(self.index, np.zeros(self.index.dims + 1))
        self.assertGreater(spent[0], 0.0)

    def test_scans_outside_the_block_are_not_counted(self):
        with index.scan_timer() as spent:
            pass
        index.nearest(self.index, self.vector)
        self.assertEqual(spent, [0.0])

    def test_nested_blocks_count_only_into_the_inner_one(self):
        with index.scan_timer() as outer:
            with index.scan_timer() as inner:
                index.nearest(self.index, self.vector)
            self.assertEqual(outer, [0.0])
        self.assertGreater(inner[0], 0.0)

    def test_the_result_is_the_same_with_and_without_the_timer(self):
        plain = index.nearest(self.index, self.vector, n=5)
        with index.scan_timer():
            timed = index.nearest(self.index, self.vector, n=5)
        self.assertEqual(timed, plain)


if __name__ == "__main__":
    unittest.main()
