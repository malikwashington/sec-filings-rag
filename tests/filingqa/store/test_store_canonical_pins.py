"""store.load compares a page with its pin by canonical digest (rebuild audit 2026-12-02, G2)."""
import gzip
import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from filingqa import store
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing


def tagged(page: bytes, path: str) -> bytes:
    """The page as the SEC serves it: a script tag of its own just before </body>."""
    tag = f'<script type="text/javascript"  src="/{path}"></script>'.encode()
    assert b"</body>" in page
    return page.replace(b"</body>", tag + b"</body>", 1)


class CanonicalPinTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        extraction, page = make_extraction()
        self.page = page
        self.corpus = make_corpus(self.folder, [make_filing(ACC1, extraction=extraction,
                                                            page=tagged(page, "include/first/abc123"))])
        self.page_file = self.corpus.root / "pages" / f"{ACC1}.htm.gz"
        self.out = self.folder / "store.sqlite"

    def replace_page(self, page: bytes) -> None:
        self.page_file.write_bytes(gzip.compress(page, mtime=0))

    def test_a_page_downloaded_again_with_another_tag_loads(self):
        downloaded = tagged(self.page, "include/second/xyz789")
        self.replace_page(downloaded)
        with self.corpus.patched():
            report = store.load(self.corpus.extractions, self.out, [ACC1])
        self.assertEqual(report["filings"], 1)
        with closing(sqlite3.connect(self.out)) as db:
            (kept,) = db.execute("SELECT page_sha256 FROM filing WHERE accession = ?", (ACC1,)).fetchone()
        # The store keeps the digest of the file it was built from, as source_digests.py expects.
        self.assertEqual(kept, hashlib.sha256(downloaded).hexdigest())

    def test_a_page_whose_content_changed_is_refused(self):
        self.replace_page(tagged(self.page.replace(b"</body>", b"<p>A sentence added.</p></body>", 1),
                                 "include/first/abc123"))
        with self.corpus.patched(), self.assertRaises(store.LoadRefused) as refused:
            store.load(self.corpus.extractions, self.out, [ACC1])
        self.assertEqual(refused.exception.reason, "page_changed")
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
