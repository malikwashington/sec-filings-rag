"""The whole-workflow test passes after the modules that used to leak connections into it.

test_01_one_named_company pins its captured stderr as exactly "". A sqlite connection left
open by an earlier module is collected during that capture and prints "ResourceWarning:
unclosed database", so the test failed only when run after test_ask or test_record_s4. The
suite runs in alphabetical order and never showed it; these runs put the pair back to back.
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WHOLE = "tests.whole.workflow.test_workflow_whole_s8c"
EARLIER = ("tests.filingqa.ask.test_ask", "tests.filingqa.record.test_record_s4")


class OrderTests(unittest.TestCase):
    def test_whole_workflow_passes_after_the_modules_that_leaked(self):
        for earlier in EARLIER:
            with self.subTest(earlier=earlier):
                run = subprocess.run(
                    [sys.executable, "-m", "unittest", earlier, WHOLE],
                    cwd=ROOT, capture_output=True, text=True, timeout=600,
                )
                self.assertEqual(run.returncode, 0, run.stderr[-3000:])
                self.assertNotIn("FAILED", run.stderr)


if __name__ == "__main__":
    unittest.main()
