"""Run the test suite, and with --record leave an audit trail of the run.

A plain run writes nothing, so it leaves the git tree as it found it. With
--record it appends one line to audit/tests/runs.jsonl (when, at which
commit, how many tests, how many failed) and one line to
audit/tests/failures.jsonl for every test that failed or errored, with its
name and the line of its traceback that names the exception. Both files are
kept in git, so a reader can see when a test was failing and when it stopped;
use --record only for a run that should be recorded.

A run passes only when every test passed, at least one test ran, and every
test file under the start folder was loaded: a test file in a folder with no
__init__.py is silently skipped by discovery, and is logged here as a failure.

Usage:
    run_tests.py [START_DIR] [--record]      default: tests
Exit 0 when the run passed, 1 otherwise.
"""
import argparse
import json
import re
import subprocess
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "audit" / "tests"


def commit_state() -> dict:
    def git(*args: str) -> str | None:
        try:
            return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    # The folders runs write their logs to are left out; the pin table is not.
    status = git("status", "--porcelain", "--", ".", ":(exclude)audit/check_extraction", ":(exclude)audit/tests")
    return {"commit": git("rev-parse", "--short", "HEAD"), "uncommitted_changes": None if status is None else bool(status)}


def test_ids(suite: unittest.TestSuite) -> list[str]:
    return [i for item in suite for i in (test_ids(item) if isinstance(item, unittest.TestSuite) else [item.id()])]


def not_loaded(start: Path, top: Path, suite: unittest.TestSuite) -> list[str]:
    """Test files under `start` that discovery never imported.

    A file with no test in it (a helper named test_*.py) was still imported and
    is not listed. A file whose import failed is already a test error, under
    the id unittest gives it, and is not listed twice.
    """
    imported = {str(Path(m.__file__).resolve()) for m in list(sys.modules.values()) if getattr(m, "__file__", None)}
    failed = {i.removeprefix("unittest.loader._FailedTest.") for i in test_ids(suite) if i.startswith("unittest.loader._FailedTest.")}
    return [str(f.relative_to(top)) for f in sorted(start.rglob("test_*.py"))
            if str(f.resolve()) not in imported and ".".join(f.relative_to(top).with_suffix("").parts) not in failed]


EXCEPTION_LINE = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt|Warning)\b")


def failure_rows(run: str, result: unittest.TestResult, skipped_files: list[str] = ()) -> list[dict]:
    rows = [{"run": run, "test": name, "kind": "not_loaded", "message": "discovery did not load this test file"}
            for name in skipped_files]
    for kind, items in (("failure", result.failures), ("error", result.errors), ("unexpected_success", result.unexpectedSuccesses)):
        for item in items:
            test, trace = item if isinstance(item, tuple) else (item, "")
            # The line naming the exception; lines after it are the assertion's own diff.
            # An exception class with an unusual name still starts at the margin.
            at_margin = [line for line in trace.strip().splitlines() if line[:1].isalpha() and not line.startswith("Traceback")]
            lines = [line for line in at_margin if EXCEPTION_LINE.match(line)] or at_margin
            rows.append({"run": run, "test": test.id(), "kind": kind, "message": lines[-1][:300] if lines else ""})
    return rows


def verdict(result: unittest.TestResult, rows: list[dict], interrupted: bool) -> bool:
    # No tests at all is not a pass: an empty suite has shown nothing.
    return result.wasSuccessful() and result.testsRun > 0 and not rows and not interrupted


def record(run: str, started: str, start_dir: str, result: unittest.TestResult, audit: Path, skipped_files: list[str] = (),
           interrupted: bool = False) -> bool:
    """Log the run and its failures; return whether the run passed."""
    audit.mkdir(parents=True, exist_ok=True)
    rows = failure_rows(run, result, skipped_files)
    passed = verdict(result, rows, interrupted)
    with (audit / "failures.jsonl").open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    entry = {"run": run, "started": started, **commit_state(), "start_dir": start_dir, "tests": result.testsRun,
             "failed": len(rows), "skipped": len(result.skipped), "passed": passed, "interrupted": interrupted}
    with (audit / "runs.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return passed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("start_dir", nargs="?", default="tests", help="folder of tests, relative to the repository (default: tests)")
    parser.add_argument("--record", action="store_true",
                        help="append the run to audit/tests/runs.jsonl and its failures to failures.jsonl (tracked files)")
    args = parser.parse_args(argv)
    start_dir = args.start_dir
    now = datetime.now(UTC)
    start = ROOT / start_dir
    result, skipped_files, interrupted = unittest.TestResult(), [], False
    try:
        if not start.is_dir():
            print(f"no such folder: {start_dir}", file=sys.stderr)
            skipped_files = [f"{start_dir} (folder not found)"]
        else:
            try:
                suite = unittest.defaultTestLoader.discover(str(start), top_level_dir=str(ROOT))
            except ImportError as error:        # the start folder is not a package, so nothing in it can be loaded
                skipped_files = [f"{start_dir} ({error})"]
            else:
                skipped_files = not_loaded(start, ROOT, suite)
                runner = unittest.TextTestRunner(verbosity=1)
                result = runner._makeResult()       # made here so a run cut short still has its results to log
                runner._makeResult = lambda: result
                runner.run(suite)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        if args.record:
            # Written whatever happened, so an interrupted run still leaves its line.
            passed = record(f"{now:%Y%m%dT%H%M%S.%fZ}", now.isoformat(timespec="seconds"), start_dir, result, AUDIT,
                            skipped_files, interrupted)
        else:
            passed = verdict(result, failure_rows("", result, skipped_files), interrupted)
    for name in skipped_files:
        print(f"NOT LOADED: {name}", file=sys.stderr)
    if args.record:
        print(f"audit trail: {AUDIT.relative_to(ROOT)}/runs.jsonl")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
