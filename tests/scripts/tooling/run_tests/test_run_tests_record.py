"""Rebuild audit (b): a plain run_tests.py run writes nothing; --record writes the audit trail."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
import run_tests  # noqa: E402


class Record(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.audit = self.root / "audit"
        # A package name no other test uses, so discovery here cannot collide with tests.*
        self.suite = self.root / "recordsuite"
        self.suite.mkdir()
        (self.suite / "__init__.py").touch()
        self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("recordsuite")])
        path = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), path)

    def write(self, body):
        (self.suite / "test_one.py").write_text(
            f"import unittest\n\n\nclass One(unittest.TestCase):\n    def test_it(self):\n        {body}\n")

    def main(self, *argv):
        out = io.StringIO()
        with mock.patch.multiple(run_tests, ROOT=self.root, AUDIT=self.audit), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            return run_tests.main(["recordsuite", *argv]), out.getvalue()

    def files(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")
                      if p.is_file() and "__pycache__" not in p.parts)

    def test_a_plain_run_writes_nothing(self):
        self.write("self.assertTrue(True)")
        before = self.files()
        code, printed = self.main()
        self.assertEqual(code, 0)
        self.assertEqual(self.files(), before)
        self.assertNotIn("audit trail", printed)

    def test_a_plain_failing_run_exits_one_and_writes_nothing(self):
        self.write("self.assertEqual(1, 2)")
        before = self.files()
        self.assertEqual(self.main()[0], 1)
        self.assertEqual(self.files(), before)

    def test_record_writes_the_run_line(self):
        self.write("self.assertTrue(True)")
        code, printed = self.main("--record")
        self.assertEqual(code, 0)
        (line,) = (self.audit / "runs.jsonl").read_text().splitlines()
        self.assertEqual((json.loads(line)["tests"], json.loads(line)["passed"]), (1, True))
        self.assertIn("audit trail", printed)

    def test_record_and_a_plain_run_give_the_same_verdict(self):
        for body, expected in (("self.assertTrue(True)", 0), ("self.assertEqual(1, 2)", 1)):
            with self.subTest(body=body):
                self.write(body)
                for name in [m for m in sys.modules if m.startswith("recordsuite")]:
                    del sys.modules[name]
                plain = self.main()[0]
                for name in [m for m in sys.modules if m.startswith("recordsuite")]:
                    del sys.modules[name]
                self.assertEqual((plain, self.main("--record")[0]), (expected, expected))


if __name__ == "__main__":
    unittest.main()
