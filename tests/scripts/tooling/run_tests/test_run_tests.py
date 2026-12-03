import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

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


    def test_an_empty_suite_is_logged_as_not_passed(self):
        self.assertFalse(run_tests.record("r1", "2026-11-27T00:00:00+00:00", "tests", run(), self.audit))
        self.assertEqual([(r["tests"], r["passed"]) for r in self.lines("runs.jsonl")], [(0, False)])

    def test_record_says_whether_the_run_passed(self):
        self.assertTrue(run_tests.record("r1", "t", "tests", run("passes"), self.audit))
        self.assertFalse(run_tests.record("r2", "t", "tests", run("passes", "fails"), self.audit))

    def test_the_message_is_the_exception_line_not_the_diff_under_it(self):
        class Long(unittest.TestCase):
            def runTest(self):
                self.assertEqual("abcdefgh" * 3, "abcdefgX" * 3)
        result = unittest.TestResult()
        Long().run(result)
        run_tests.record("r1", "t", "tests", result, self.audit)
        self.assertTrue(self.lines("failures.jsonl")[0]["message"].startswith("AssertionError"))

    def test_an_exception_with_an_unusual_name_still_has_a_message(self):
        class Odd(unittest.TestCase):
            def runTest(self):
                class Malformed(Exception):
                    pass
                raise Malformed("bad shape")
        result = unittest.TestResult()
        Odd().run(result)
        run_tests.record("r1", "t", "tests", result, self.audit)
        self.assertIn("Malformed: bad shape", self.lines("failures.jsonl")[0]["message"])

    def test_the_message_for_a_list_comparison_names_the_assertion(self):
        class Lists(unittest.TestCase):
            def runTest(self):
                self.assertEqual([1, 2, 3, 4], [1, 2, 3])
        result = unittest.TestResult()
        Lists().run(result)
        run_tests.record("r1", "t", "tests", result, self.audit)
        self.assertTrue(self.lines("failures.jsonl")[0]["message"].startswith("AssertionError: Lists differ"))


class Main(unittest.TestCase):
    """main() run against a small project in a temporary folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "tests" / "good").mkdir(parents=True)
        (self.root / "tests" / "__init__.py").touch()
        (self.root / "tests" / "good" / "__init__.py").touch()
        self.write("good", "test_ok.py", "def test_ok(self):\n        self.assertTrue(True)")

    def write(self, folder, name, body):
        (self.root / "tests" / folder).mkdir(parents=True, exist_ok=True)
        unique = f"T{abs(hash((folder, name, body)))}"
        (self.root / "tests" / folder / name).write_text(
            f"import unittest\n\n\nclass {unique}(unittest.TestCase):\n    {body}\n")

    def main(self, *argv):
        for name in [m for m in sys.modules if m == "tests" or m.startswith("tests.")]:
            self.addCleanup(sys.modules.__setitem__, name, sys.modules[name])
            del sys.modules[name]
        self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if (m == "tests" or m.startswith("tests."))
                                 and str(self.root) in str(getattr(sys.modules[m], "__file__", ""))])
        path = list(sys.path)
        self.addCleanup(sys.path.__setitem__, slice(None), path)
        with mock.patch.multiple(run_tests, ROOT=self.root, AUDIT=self.root / "audit"), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            # Revised 2026-12-02: only --record writes the audit trail these tests read.
            return run_tests.main([*argv, "--record"])

    def lines(self, name):
        path = self.root / "audit" / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_passing_suite_exits_zero_and_is_logged(self):
        self.assertEqual(self.main(), 0)
        self.assertEqual([(r["tests"], r["failed"], r["passed"]) for r in self.lines("runs.jsonl")], [(1, 0, True)])

    def test_a_failing_test_exits_one_and_is_logged_by_name(self):
        self.write("good", "test_bad.py", "def test_bad(self):\n        self.assertEqual(1, 2)")
        self.assertEqual(self.main(), 1)
        (failure,) = self.lines("failures.jsonl")
        self.assertEqual((failure["kind"], failure["test"].rsplit(".", 1)[-1]), ("failure", "test_bad"))
        self.assertEqual(self.lines("runs.jsonl")[0]["passed"], False)

    def test_a_test_file_in_a_folder_discovery_skips_fails_the_run(self):
        self.write("forgotten", "test_never_run.py", "def test_x(self):\n        self.assertTrue(True)")
        self.assertEqual(self.main(), 1)
        (failure,) = self.lines("failures.jsonl")
        self.assertEqual((failure["kind"], failure["test"]), ("not_loaded", "tests/forgotten/test_never_run.py"))

    def test_a_folder_with_no_tests_exits_one_and_is_logged(self):
        (self.root / "empty").mkdir()
        self.assertEqual(self.main("empty"), 1)
        self.assertEqual([(r["tests"], r["passed"]) for r in self.lines("runs.jsonl")], [(0, False)])

    def test_a_helper_file_with_no_tests_does_not_fail_the_run(self):
        (self.root / "tests" / "good" / "test_helpers.py").write_text("VALUE = 1\n")
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.lines("failures.jsonl"), [])

    def test_an_option_is_not_taken_for_a_folder(self):
        with self.assertRaises(SystemExit):
            self.main("--no-such-option")
        self.assertEqual(self.lines("runs.jsonl"), [])

    def test_an_interrupted_run_is_logged_as_not_passed_with_what_ran(self):
        self.write("good", "test_stop.py", "def test_stop(self):\n        raise KeyboardInterrupt")
        self.assertEqual(self.main(), 1)
        (run,) = self.lines("runs.jsonl")
        self.assertEqual((run["interrupted"], run["passed"]), (True, False))

    def test_a_misspelt_folder_exits_one_and_is_logged(self):
        self.assertEqual(self.main("testz"), 1)
        self.assertEqual(self.lines("runs.jsonl")[0]["passed"], False)
        self.assertEqual(self.lines("failures.jsonl")[0]["kind"], "not_loaded")

    def test_a_file_that_cannot_be_imported_exits_one_and_is_logged(self):
        (self.root / "tests" / "good" / "test_broken.py").write_text("import nothing_by_this_name\n")
        self.assertEqual(self.main(), 1)
        failures = self.lines("failures.jsonl")
        self.assertEqual([f["kind"] for f in failures], ["error"])        # once, as an error, not also as a skipped file
        self.assertIn("nothing_by_this_name", failures[0]["message"])


if __name__ == "__main__":
    unittest.main()
