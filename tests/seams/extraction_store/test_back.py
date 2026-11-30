import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from filingqa import store  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402


class StoreBackTests(unittest.TestCase):
    def test_accepts_the_stated_shape_and_rebuilds_it_exactly(self):
        with tempfile.TemporaryDirectory() as folder:
            extraction, page = make_extraction(values=("120", "120"), prior_values=("100",))
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            out = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, out, [ACC1])
            db = store.open_store(out)
            self.addCleanup(db.close)
            self.assertEqual(store.rebuild(db, ACC1), extraction)

    def test_refuses_corrupted_content_with_the_exact_proof_failure(self):
        def change_cell(extraction):
            extraction["blocks"][1]["rows"][1][0]["text"] = "Changed"

        def drop_hidden_figure(extraction):
            extraction["figures"].pop()

        def split_prose(extraction):
            text = extraction["blocks"][0]["text"]
            cut = text.index(" ", 100)
            extraction["blocks"][0:1] = [
                {"kind": "prose", "text": text[:cut], "figures": []},
                {"kind": "prose", "text": "ignored", "figures": []},
            ]
            extraction["blocks"][1]["text"] = text[cut + 1:]

        cases = [
            ("changed cell", change_cell, "digest_mismatch"),
            ("dropped hidden occurrence", drop_hidden_figure, "digest_mismatch"),
            ("changed block boundaries", split_prose, "order_mismatch"),
        ]
        for name, change, reason in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                extraction, page = make_extraction()
                corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
                read_back = store.rebuild

                def tamper_readback(db, accession):
                    rebuilt = copy.deepcopy(read_back(db, accession))
                    change(rebuilt)
                    return rebuilt

                out = Path(folder) / "store.sqlite"
                with corpus.patched(), mock.patch.object(store, "rebuild", side_effect=tamper_readback):
                    with self.assertRaises(store.LoadRefused) as caught:
                        store.load(corpus.extractions, out, [ACC1])
                self.assertEqual(caught.exception.reason, reason)
                self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
