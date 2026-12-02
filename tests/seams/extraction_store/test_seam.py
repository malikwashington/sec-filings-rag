import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store  # noqa: E402
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ACC1, ACC2, make_corpus, make_extraction, make_filing  # noqa: E402


class ExtractionStoreCrossingTests(unittest.TestCase):
    def test_actual_extractor_output_crosses_through_a_passing_check_into_the_store(self):
        with tempfile.TemporaryDirectory() as folder:
            first_extraction, first_page = make_extraction(values=("120",), prior_values=("100",))
            second_extraction, second_page = make_extraction(values=("220",), prior_values=("120",), hidden=True)
            specs = [
                make_filing(ACC1, extraction=first_extraction, page=first_page,
                            filed="2025-02-26", period_end="2025-01-26"),
                make_filing(ACC2, extraction=second_extraction, page=second_page),
            ]
            corpus = make_corpus(Path(folder), specs)
            for spec in specs:
                accession = spec["accession"]
                emitted = json.loads((corpus.extractions / f"{accession}.json").read_text())
                page = gzip.decompress((corpus.pages / f"{accession}.htm.gz").read_bytes())
                self.assertEqual(emitted, extract(page.decode()))
                self.assertEqual(emitted, spec["extraction"])
            out = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, out, [ACC1, ACC2])
            db = store.open_store(out)
            self.addCleanup(db.close)
            self.assertEqual(db.execute("SELECT accession FROM filing ORDER BY accession").fetchall(),
                             [(ACC1,), (ACC2,)])
            self.assertEqual(store.rebuild(db, ACC1), first_extraction)
            self.assertEqual(store.rebuild(db, ACC2), second_extraction)
            self.assertEqual(db.execute("""SELECT ordinal, block, row, position, visible FROM figure
                                           WHERE accession=? ORDER BY ordinal""", (ACC2,)).fetchall(),
                             [(0, 1, 2, 1, 1), (1, 1, 2, 2, 1), (2, None, None, None, 0)])


if __name__ == "__main__":
    unittest.main()
