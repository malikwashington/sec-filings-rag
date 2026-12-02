import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402
import page_truth as pt  # noqa: E402
from filingqa import store  # noqa: E402,F401
from scripts.extract_filing import extract  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402


class ExtractionFrontTests(unittest.TestCase):
    def test_page_produces_the_exact_extraction_contract(self):
        extraction, page = make_extraction(values=("120", "121"), prior_values=("100",))
        self.assertEqual(set(extraction), {"blocks", "figures"})
        self.assertEqual(extraction, extract(page.decode()))
        self.assertEqual([block["kind"] for block in extraction["blocks"]], ["prose", "table", "prose"])
        self.assertEqual(extraction["blocks"][1]["rows"][0], [])
        self.assertEqual(extraction["blocks"][1]["rows"][2][1]["figures"], [0, 1])
        self.assertEqual(extraction["blocks"][1]["rows"][2][2]["figures"], [2])
        self.assertEqual([figure["ordinal"] for figure in extraction["figures"]], [0, 1, 2, 3])
        self.assertEqual([figure["value"] for figure in extraction["figures"]], ["120", "121", "100", "7"])
        self.assertEqual([figure["visible"] for figure in extraction["figures"]], [True, True, True, False])
        for figure in extraction["figures"]:
            self.assertEqual(set(figure), {
                "ordinal", "name", "unit", "visible", "value", "skip", "period_start", "period_end", "members",
            })

    def test_emitted_file_and_gzipped_page_are_what_the_checker_pins(self):
        with tempfile.TemporaryDirectory() as folder:
            extraction, page = make_extraction()
            corpus = make_corpus(Path(folder), [make_filing(ACC1, extraction=extraction, page=page)])
            raw = (corpus.extractions / f"{ACC1}.json").read_bytes()
            self.assertEqual(json.loads(raw), extraction)
            self.assertEqual(gzip.decompress((corpus.pages / f"{ACC1}.htm.gz").read_bytes()), page)
            pin = ce.parse_pins(corpus.pins.read_text())[ACC1]
            self.assertEqual(pin["page_sha256"], hashlib.sha256(page).hexdigest())
            self.assertEqual(pin["reading_sha256"], pt.digest(ce.canonical_extraction(extraction)))
            self.assertEqual(corpus.run["summary"]["met"], True)


if __name__ == "__main__":
    unittest.main()
