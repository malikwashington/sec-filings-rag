"""reconcile_oec.py takes the OEC folder as --oec DIR (rebuild audit G12).

The folder is the client-supplied corpus and is not in git, so a missing folder
must stop the run with a message that says so, before any catalog is opened.
"""
import contextlib
import hashlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import reconcile_oec as ro  # noqa: E402
from .test_reconcile_oec import Fixture  # noqa: E402


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = ro.main(argv)
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue(), err.getvalue()


class OecFolderArgument(Fixture):
    def setUp(self):
        super().setUp()
        self.record(hashlib.sha256(self.raw).hexdigest())

    def move_corpus(self):
        """The OEC folder somewhere other than the default, with its manifest."""
        moved = self.root / "elsewhere"
        (self.root / "edgar_corpus").rename(moved)
        (moved / "manifest.json").write_text('{"files": ["%s"]}' % self.oec_file.name)
        return moved

    def test_a_folder_given_with_oec_is_the_one_read(self):
        moved = self.move_corpus()
        code, out, _ = run(["--oec", str(moved)])
        self.assertEqual(code, 0)
        self.assertIn('"oec_files": 1', out)

    def test_a_missing_folder_exits_2_naming_the_folder_and_the_zip(self):
        missing = self.root / "no-such-folder"
        with mock.patch.object(ro.sqlite3, "connect") as connect:
            code, out, err = run(["--oec", str(missing), "--write"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn(str(missing), err)
        self.assertIn("edgar_corpus.zip", err)
        self.assertIn("--oec", err)
        connect.assert_not_called()
        self.assertFalse((self.root / "data" / "reports").exists())

    def test_the_default_folder_is_used_when_oec_is_not_given(self):
        moved = self.move_corpus()
        code, _, err = run([])
        self.assertEqual(code, 2)
        self.assertIn(str(self.root / "edgar_corpus"), err)
        moved.rename(self.root / "edgar_corpus")
        self.assertEqual(run([])[0], 0)

    def test_help_names_the_untracked_corpus(self):
        code, out, _ = run(["--help"])
        self.assertEqual(code, 0)
        text = " ".join(out.split())
        self.assertIn("--oec", text)
        self.assertIn("not in git", text)
        self.assertIn("edgar_corpus.zip", text)


if __name__ == "__main__":
    unittest.main()
