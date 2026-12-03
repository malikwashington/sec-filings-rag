"""build_catalog declares SEC_CONTACT on every request and stops without it."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import build_catalog as bc  # noqa: E402
import fetch_filings as ff  # noqa: E402


class Contact(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        patch = mock.patch.object(bc, "REPO", self.repo)
        patch.start()
        self.addCleanup(patch.stop)

    def test_environment_wins(self):
        (self.repo / ".env").write_text("SEC_CONTACT=file@example.com\n")
        with mock.patch.dict(os.environ, {"SEC_CONTACT": "env@example.com"}):
            self.assertEqual(bc.contact(), "env@example.com")

    def test_falls_back_to_the_repository_env_file(self):
        (self.repo / ".env").write_text("OTHER=1\nSEC_CONTACT=file@example.com\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(bc.contact(), "file@example.com")

    def test_unset_stops_with_a_message(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as stop:
            bc.contact()
        self.assertIn("SEC_CONTACT", str(stop.exception.code))


class UserAgent(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.multiple(
            bc, ROOT=bc.ROOT, RAW=bc.RAW, DB=bc.DB, REPORTS=bc.REPORTS,
            USER_AGENT=bc.USER_AGENT, WINDOW=bc.WINDOW, STALE_USED=[]))
        stack.enter_context(mock.patch.object(bc.time, "sleep"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_request_carries_the_contact_as_fetch_filings_does(self):
        seen = []

        def urlopen(req, timeout=None):
            seen.append(req.get_header("User-agent"))
            return io.BytesIO(b"{}")

        with mock.patch.dict(os.environ, {"SEC_CONTACT": "ops@example.com"}):
            with mock.patch.object(ff, "ROOT", self.tmp):
                expected = f"eliza-corpus-research {ff.contact()}"
            corpus = self.tmp / "corpus.json"
            corpus.write_text(json.dumps({"window": {"start": "2022-01-01", "end": "2026-11-26"},
                                          "companies": []}))
            with mock.patch.object(bc.urllib.request, "urlopen", urlopen), \
                    contextlib.redirect_stdout(io.StringIO()):
                bc.main(["--root", str(self.tmp), "--corpus", str(corpus)])
                bc.fetch("https://data.sec.gov/submissions/CIK0000000001.json", self.tmp / "c.json")
        self.assertEqual(seen, [expected])
        self.assertEqual(expected, "eliza-corpus-research ops@example.com")

    def test_no_contact_means_no_request_and_no_catalog(self):
        with mock.patch.object(bc, "REPO", self.tmp), \
                mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(bc.urllib.request, "urlopen",
                                  side_effect=AssertionError("no request expected")), \
                self.assertRaises(SystemExit):
            bc.main(["--root", str(self.tmp)])
        self.assertFalse((self.tmp / "data" / "catalog.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
