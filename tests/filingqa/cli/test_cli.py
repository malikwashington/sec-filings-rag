import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import cli, server_mcp  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing  # noqa: E402


class CLITests(unittest.TestCase):
    def invoke(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = cli.main(argv)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_load_success_prints_exactly_one_json_line_and_exits_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC1)])
            out = Path(folder) / "store.sqlite"
            with corpus.patched():
                code, stdout, stderr = self.invoke([
                    "load", "--extractions", str(corpus.extractions), "--out", str(out), "--allow", ACC1,
                ])
            self.assertEqual(code, 0)
            self.assertEqual(stderr, "")
            self.assertEqual(stdout.count("\n"), 1)
            self.assertTrue(stdout.endswith("\n"))
            report = json.loads(stdout)
            self.assertEqual(report["filings"], 1)
            self.assertEqual(report["store_sha256"], __import__("hashlib").sha256(out.read_bytes()).hexdigest())

    def test_load_failure_has_the_exact_reason_on_stderr_and_no_stdout(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC1)])
            (corpus.audit / "runs.jsonl").write_text("", encoding="utf-8")
            with corpus.patched():
                code, stdout, stderr = self.invoke([
                    "load", "--extractions", str(corpus.extractions),
                    "--out", str(Path(folder) / "store.sqlite"), "--allow", ACC1,
                ])
            self.assertEqual((code, stdout, stderr), (1, "", "no_passing_run\n"))

    def test_serve_mcp_refuses_to_start_without_filingqa_token(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(server_mcp, "build_app") as build_app:
            code, stdout, stderr = self.invoke([
                "serve-mcp", "--store", str(Path(folder) / "store.sqlite"),
                "--ledger", str(Path(folder) / "ledger.sqlite"), "--port", "8765",
            ])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("FILINGQA_TOKEN", stderr)
        build_app.assert_not_called()

    def test_serve_mcp_takes_the_token_from_filingqa_token(self):
        seen = []

        def stop_after_capture(*args, **kwargs):
            seen.append(kwargs.get("bearer_token", args[2] if len(args) > 2 else None))
            raise RuntimeError("stop after token capture")

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict("os.environ", {"FILINGQA_TOKEN": "secret-from-environment"}, clear=True), \
                mock.patch.object(server_mcp, "build_app", side_effect=stop_after_capture):
            code, stdout, stderr = self.invoke([
                "serve-mcp", "--store", str(Path(folder) / "store.sqlite"),
                "--ledger", str(Path(folder) / "ledger.sqlite"), "--port", "8765",
            ])
        self.assertEqual(seen, ["secret-from-environment"])
        self.assertEqual((code, stdout, stderr), (1, "", "stop after token capture\n"))

    def test_missing_command_arguments_and_unknown_commands_exit_one_with_a_reason(self):
        cases = [
            ([], "command"),
            (["not-a-command"], "not-a-command"),
            (["load"], "--extractions"),
            (["ask"], "--script"),
            (["serve-mcp"], "--store"),
            (["serve-page"], "--records"),
            (["serve-page", "--records", "records"], "--port"),
        ]
        for argv, reason in cases:
            with self.subTest(argv=argv):
                code, stdout, stderr = self.invoke(argv)
                self.assertEqual(code, 1)
                self.assertEqual(stdout, "")
                self.assertIn(reason, stderr)


if __name__ == "__main__":
    unittest.main()
