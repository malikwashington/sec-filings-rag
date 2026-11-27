import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
import run_tests  # noqa: E402


class Sample(unittest.TestCase):
    def passes(self):
        self.assertEqual(1, 1)

    def fails(self):
        self.assertEqual(1, 2)

    def errors(self):
        raise KeyError("missing")


def run(*names: str) -> unittest.TestResult:
    result = unittest.TestResult()
    unittest.TestSuite(Sample(name) for name in names).run(result)
    return result


class Record(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.audit = Path(folder.name) / "audit"

    def lines(self, name):
        path = self.audit / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_failing_run_logs_each_failure_by_name_and_kind(self):
        run_tests.record("r1", "2026-11-27T00:00:00+00:00", "tests", run("passes", "fails", "errors"), self.audit)
        failures = self.lines("failures.jsonl")
        self.assertEqual([(f["run"], f["test"].rsplit(".", 1)[-1], f["kind"]) for f in failures],
                         [("r1", "fails", "failure"), ("r1", "errors", "error")])
        self.assertIn("1 != 2", failures[0]["message"])
        self.assertIn("KeyError", failures[1]["message"])
        self.assertEqual([(r["tests"], r["failed"], r["passed"]) for r in self.lines("runs.jsonl")], [(3, 2, False)])

    def test_a_passing_run_is_logged_too(self):
        run_tests.record("r1", "2026-11-27T00:00:00+00:00", "tests", run("passes"), self.audit)
        self.assertEqual([(r["run"], r["tests"], r["failed"], r["passed"]) for r in self.lines("runs.jsonl")], [("r1", 1, 0, True)])
        self.assertEqual(self.lines("failures.jsonl"), [])

    def test_runs_are_appended_not_overwritten(self):
        for name in ("r1", "r2"):
            run_tests.record(name, "2026-11-27T00:00:00+00:00", "tests", run("fails"), self.audit)
        self.assertEqual([r["run"] for r in self.lines("runs.jsonl")], ["r1", "r2"])
        self.assertEqual([f["run"] for f in self.lines("failures.jsonl")], ["r1", "r2"])


if __name__ == "__main__":
    unittest.main()
