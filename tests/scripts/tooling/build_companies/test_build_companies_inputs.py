"""build_companies.py: the tracked table is rebuilt from committed inputs.

filingqa/resources/companies.json covers the whole S&P 500 catalog (502 registrants), so
that a named S&P company outside the corpus is reported as not in the corpus. The catalog
it was built from is not committed; corpus/sp500-companies.json holds what the build reads
from it and from the submissions files, and --full with no --catalog rebuilds the tracked
table from that file byte for byte.
"""
import contextlib
import json
import os
import subprocess
import sys
from unittest import mock

from filingqa import canonical

from .test_build_companies_s8 import ROOT, tree_state
from .test_build_companies_scope import ScopeCase

TRACKED = ROOT / "filingqa" / "resources" / "companies.json"
INPUTS = ROOT / "corpus" / "sp500-companies.json"
CORPUS = ROOT / "corpus" / "companies.json"


class SavedInputsTests(ScopeCase):
    def test_building_from_read_inputs_equals_building_from_the_catalog(self):
        with contextlib.chdir(self.work):
            inputs = self.tool.read_inputs(self.catalog, self.submissions)
        self.assertEqual(self.tool.build_from_inputs(inputs), self.build())

    def test_saved_inputs_rebuild_the_same_table(self):
        saved = self.work / "inputs.json"
        code, stderr = self.main("--save-inputs", saved)
        self.assertEqual((code, stderr), (0, ""))
        self.assertFalse(self.partial_out.exists())

        aliases = self.aliases({"google": "GOOGL"})
        with mock.patch.object(self.tool, "SP500_INPUTS", saved):
            code, stderr = self.run_main(["--full", "--aliases", aliases])
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(self.tracked.read_bytes(), canonical(self.build()))

    def test_a_missing_inputs_file_writes_nothing(self):
        before = tree_state(self.work)
        with mock.patch.object(self.tool, "SP500_INPUTS", self.work / "absent.json"):
            code, stderr = self.run_main(["--full"])
        self.assertEqual(code, 1)
        self.assertIn("absent.json", stderr)
        self.assertEqual(tree_state(self.work), before)

    def test_usage_errors_write_nothing(self):
        cases = (
            ["--catalog", self.catalog],
            ["--submissions", self.submissions, "--full"],
            ["--out", self.work / "x.json"],
            ["--catalog", self.catalog, "--submissions", self.submissions, "--full",
             "--save-inputs", self.work / "x.json"],
            ["--catalog", self.catalog, "--submissions", self.submissions,
             "--out", self.work / "y.json", "--save-inputs", self.work / "x.json"],
        )
        before = tree_state(self.work)
        for argv in cases:
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as error:
                    self.run_main(argv)
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(tree_state(self.work), before)


class CommittedTableTests(ScopeCase):
    def test_the_committed_inputs_rebuild_the_tracked_table_byte_for_byte(self):
        out = self.work / "rebuilt.json"
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "build_companies.py"), "--full", "--out", str(out)],
            cwd=self.work, capture_output=True, text=True, env=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(out.read_bytes(), TRACKED.read_bytes())

    def test_the_tracked_table_is_the_whole_catalog_and_holds_the_corpus(self):
        inputs = json.loads(INPUTS.read_bytes())
        table = json.loads(TRACKED.read_bytes())
        self.assertEqual(len(table["companies"]), 502)
        self.assertEqual(table["source"]["catalog_sha256"], inputs["catalog_sha256"])
        corpus = {company["cik"] for company in json.loads(CORPUS.read_bytes())["companies"]}
        self.assertEqual(len(corpus), 228)
        self.assertLessEqual(corpus, {company["cik"] for company in table["companies"]})

    def test_help_says_what_full_builds(self):
        run = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_companies.py"), "--help"],
                             cwd=self.work, capture_output=True, text=True,
                             env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"})
        self.assertEqual(run.returncode, 0, run.stderr)
        text = " ".join(run.stdout.split())
        for words in ("whole S&P 500", "502 registrants", "corpus/sp500-companies.json",
                      "byte for byte", "--save-inputs"):
            self.assertIn(words, text)
