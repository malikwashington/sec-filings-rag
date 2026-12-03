"""Rebuild audit (a): a check run logs the commit of the code that ran it, also when --root
points outside the repository."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
import check_extraction as ce  # noqa: E402


def repository_commit():
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


class CodeCommit(unittest.TestCase):
    def setUp(self):
        if repository_commit() is None:
            self.skipTest("the tests are not running from a git checkout")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "data").mkdir()
        with closing(sqlite3.connect(self.root / "data" / "catalog.sqlite")) as db:
            db.execute("CREATE TABLE filings (accession TEXT, form TEXT)")
        names = ("ROOT", "CATALOG", "AUDIT", "PINS", "PIN_LOG")
        patch = mock.patch.multiple(ce, **{name: getattr(ce, name) for name in names})
        patch.start()
        self.addCleanup(patch.stop)

    def test_code_is_the_repository_the_script_is_in(self):
        self.assertEqual(ce.CODE, ROOT)

    def test_a_root_outside_the_repository_still_logs_the_code_commit(self):
        ce.use_root(self.root)
        self.assertEqual(ce.ROOT, self.root)
        self.assertEqual(ce.commit_state()["commit"], repository_commit())

    def test_a_pin_run_under_another_root_logs_the_code_commit(self):
        ce.use_root(self.root)
        args = ce.argparse.Namespace(reason="test", repin=False)
        with mock.patch.object(ce, "catalog_pages", return_value=[]), \
                mock.patch("builtins.print"):
            self.assertEqual(ce.run_pin(args, ce.datetime.now(ce.UTC)), 0)
        line = json.loads((self.root / "audit" / "pins.jsonl").read_text().splitlines()[-1])
        self.assertEqual(line["commit"], repository_commit())


if __name__ == "__main__":
    unittest.main()
