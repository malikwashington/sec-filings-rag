"""build_companies.py: partial and full builds (rebuild audit G9 and G13).

Only --full writes the tracked table. A partial build goes to data/companies.json by
default, may lack alias targets the tracked full table holds, and still refuses a target
that no table holds. The script also runs by path, with no PYTHONPATH.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

from filingqa import companies

from .test_build_companies_s8 import ROOT, BuildCase, tree_state


class ScopeCase(BuildCase):
    def setUp(self):
        super().setUp()
        # Stand-ins for the tracked table and the default partial output, so that no test
        # can touch the real ones. The stand-in tracked table is a copy of the real one.
        self.tracked = self.work / "resources" / "companies.json"
        self.tracked.parent.mkdir()
        shutil.copyfile(self.tool.TRACKED, self.tracked)
        self.partial_out = self.work / "data" / "companies.json"
        for name, value in (("TRACKED", self.tracked), ("PARTIAL_OUT", self.partial_out)):
            patcher = mock.patch.object(self.tool, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def aliases(self, names):
        path = self.work / "aliases.json"
        path.write_text(json.dumps({"v": 1, "names": names, "common_words": [],
                                    "ticker_words": [], "sectors": {}}), encoding="utf-8")
        return path

    def main(self, *extra):
        return self.run_main(["--catalog", self.catalog, "--submissions", self.submissions, *extra])


class PartialBuildTests(ScopeCase):
    def test_a_partial_build_writes_data_companies_json_by_default(self):
        tracked = self.tracked.read_bytes()
        code, stderr = self.main()
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(self.partial_out.read_bytes())["companies"], self.build()["companies"])
        self.assertEqual(self.tracked.read_bytes(), tracked)

    def test_a_partial_build_may_not_write_the_tracked_table(self):
        before = tree_state(self.work)
        for out in (self.tracked, self.work / "resources" / ".." / "resources" / "companies.json"):
            with self.subTest(out=out):
                code, stderr = self.main("--out", out)
                self.assertEqual(code, 2)
                self.assertIn("--full", stderr)
                self.assertEqual(tree_state(self.work), before)

    def test_an_alias_target_out_of_scope_is_accepted_and_the_table_loads(self):
        # The tracked aliases name AXP, KO and others that the fixture catalog lacks.
        out = self.work / "partial.json"
        code, stderr = self.main("--out", out)
        self.assertEqual((code, stderr), (0, ""))
        table = companies.load(companies_path=out)
        self.assertEqual(table.aliases["names"]["google"], "GOOGL")
        self.assertNotIn("amex", table.aliases["names"])

    def test_a_typo_target_fails_a_partial_build_and_writes_nothing(self):
        aliases = self.aliases({"google": "GOOGL", "amex": "AXP", "typo": "GOOGLX"})
        before = tree_state(self.work)
        code, stderr = self.main("--aliases", aliases)
        self.assertEqual(code, 1)
        self.assertEqual(stderr.splitlines(), [
            f"{aliases}: alias target 'GOOGLX' is not a ticker of this catalog or the full table"])
        self.assertEqual(tree_state(self.work), before)


class FullBuildTests(ScopeCase):
    def test_a_full_build_writes_the_tracked_table_by_default(self):
        aliases = self.aliases({"google": "GOOGL", "jpmorgan": "JPM"})
        code, stderr = self.main("--full", "--aliases", aliases)
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(self.tracked.read_bytes())["companies"], self.build()["companies"])
        self.assertFalse(self.partial_out.exists())

    def test_a_full_build_may_name_another_output(self):
        aliases = self.aliases({"google": "GOOGL"})
        tracked = self.tracked.read_bytes()
        out = self.work / "full.json"
        self.assertEqual(self.main("--full", "--aliases", aliases, "--out", out), (0, ""))
        self.assertTrue(out.exists())
        self.assertEqual(self.tracked.read_bytes(), tracked)

    def test_a_full_build_needs_every_alias_target(self):
        # AXP is in the real full table but not in this catalog: in a full build that is an error.
        aliases = self.aliases({"google": "GOOGL", "amex": "AXP", "typo": "GOOGLX"})
        before = tree_state(self.work)
        code, stderr = self.main("--full", "--aliases", aliases)
        self.assertEqual(code, 1)
        self.assertEqual(stderr.splitlines(), [
            f"{aliases}: alias target 'AXP' is not a ticker of the full catalog",
            f"{aliases}: alias target 'GOOGLX' is not a ticker of the full catalog",
        ])
        self.assertEqual(tree_state(self.work), before)


class RunByPathTests(ScopeCase):
    def test_the_script_runs_by_path_without_pythonpath(self):
        out = self.work / "by-path.json"
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "build_companies.py"), "--catalog", str(self.catalog),
             "--submissions", str(self.submissions), "--out", str(out)],
            cwd=self.work, capture_output=True, text=True, env=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(out.read_bytes())["companies"], self.build()["companies"])

    def test_help_names_full_and_the_default_outputs(self):
        run = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_companies.py"), "--help"],
                             cwd=self.work, capture_output=True, text=True,
                             env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"})
        self.assertEqual(run.returncode, 0, run.stderr)
        text = " ".join(run.stdout.split())
        for words in ("--full", "filingqa/resources/companies.json", "data/companies.json"):
            self.assertIn(words, text)
