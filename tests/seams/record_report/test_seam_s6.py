"""The saved Python record is the Node renderer's only input."""
import json
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path

from filingqa import record, store
from tests.seams.record_report.test_back_s6 import NODE, LineageHTML, download, render, visible
from tests.seams.record_report.test_front_s6 import cited_record, complete_setup, store_sources
from tests.support.s1b import G_K, N_OLD, N_Q, seam_store


@unittest.skipUnless(NODE, "record/report crossing needs Node.js")
class RecordReportSeamS6Tests(unittest.TestCase):
    def test_saved_record_matches_store_in_rows_and_download(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = seam_store(root)
            store_hash = store.fingerprint(path)
            setup = complete_setup(store_hash)
            incomplete = deepcopy(setup)
            incomplete["fingerprint"] = incomplete["parts"]["model"] = None
            incomplete["errors"] = {"model": "no model in the request"}
            with closing(store.open_store(path)) as db:
                filings = store_sources(db)
                sources = [filings[acc] for acc in sorted((G_K, N_OLD, N_Q))]
                for given in (setup, incomplete):
                    with self.subTest(fingerprint=given["fingerprint"]):
                        expected = deepcopy(given)
                        provenance = {"v": 1, "setup": expected, "sources": sources}
                        built = cited_record(db, store_hash, setup=given)
                        self.assertEqual(built["provenance"], provenance)
                        saved = record.write_record(built, root / "records").read_bytes()
                        restored = json.loads(saved)["provenance"]
                        self.assertEqual(restored, provenance)
                        self.assertIs(type(restored["v"]), int)
                        report = render(saved)
                        for rows in (report["rows"], download(report)):
                            self.assertEqual([r["accession"] for r in rows], [G_K, N_Q, N_OLD, G_K])
                            for row in rows:
                                source = filings[row["accession"]]
                                self.assertEqual(row["sec_url"], source["sec_url"])
                                self.assertEqual(row["document_sha256"], source["document_canonical_sha256"] or "")
                                self.assertEqual(row["extraction_sha256"], source["extraction_sha256"])
                                self.assertEqual(row["fetched_at"], "")
                                self.assertEqual(row["setup_fingerprint"], expected["fingerprint"] or "")
                        paragraph = LineageHTML(report["html"]).paragraphs["lineage-setup"]
                        value = expected["fingerprint"] or "not computed (model: no model in the request)"
                        self.assertEqual(visible(paragraph), "Setup fingerprint: " + value)
