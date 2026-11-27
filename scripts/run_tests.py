"""Run the test suite and leave an audit trail of the run.

Appends one line to audit/tests/runs.jsonl for every run (when, at which
commit, how many tests, how many failed) and one line to
audit/tests/failures.jsonl for every test that failed or errored, with its
name and the last line of its traceback. Both files are kept in git, so a
reader can see when a test was failing and when it stopped.

Usage:
    run_tests.py [START_DIR]      default: tests
Exit 0 when every test passed, 1 otherwise.
"""
import json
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
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": git("rev-parse", "--short", "HEAD"), "uncommitted_changes": None if status is None else bool(status)}


def failure_rows(run: str, result: unittest.TestResult) -> list[dict]:
    rows = []
    for kind, items in (("failure", result.failures), ("error", result.errors), ("unexpected_success", result.unexpectedSuccesses)):
        for item in items:
            test, trace = item if isinstance(item, tuple) else (item, "")
            lines = [line for line in trace.strip().splitlines() if line.strip()]
            rows.append({"run": run, "test": test.id(), "kind": kind, "message": lines[-1] if lines else ""})
    return rows


def record(run: str, started: str, start_dir: str, result: unittest.TestResult, audit: Path) -> None:
    audit.mkdir(parents=True, exist_ok=True)
    rows = failure_rows(run, result)
    with (audit / "failures.jsonl").open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    entry = {"run": run, "started": started, **commit_state(), "start_dir": start_dir, "tests": result.testsRun,
             "failed": len(rows), "skipped": len(result.skipped), "passed": result.wasSuccessful()}
    with (audit / "runs.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main(argv: list[str]) -> int:
    start_dir = argv[0] if argv else "tests"
    now = datetime.now(UTC)
    suite = unittest.defaultTestLoader.discover(str(ROOT / start_dir), top_level_dir=str(ROOT))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    record(f"{now:%Y%m%dT%H%M%SZ}", now.isoformat(timespec="seconds"), start_dir, result, AUDIT)
    print(f"audit trail: {AUDIT.relative_to(ROOT)}/runs.jsonl")
    # No tests found is not a pass: an empty suite has shown nothing.
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
