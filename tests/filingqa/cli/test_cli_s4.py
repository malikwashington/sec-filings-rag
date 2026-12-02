"""CL20 selects a version for each live mode from resources/instructions.json.

Each fixture is a real file in a fresh copy of the package. The CLI can load it
at import time or on demand. Both commands use the real ask and retrieve-first
paths. Only tool execution, the model transport and serving a port are faked.
"""
import inspect
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from contextlib import chdir, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from uuid import uuid4

from starlette.testclient import TestClient

import filingqa
from tests.support.s1b import build_store, filing

PACKAGE = Path(filingqa.__file__).resolve().parent
ENVIRONMENT = {"OPENAI_API_KEY": "sk-made-up-test-key", "FILINGQA_TOKEN": "made-up-cli-token"}
QUESTION = "What was EBITDA in the latest fiscal year?"
REPLY = {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "MCD"}]}

ENTRIES = {
    "s3-1": {"mode": "loop", "text": "Older loop. Metrics {metrics}. Budget {max_tool_calls}."},
    "s3-1r": {"mode": "retrieve", "text": "Older retrieve. Report the supplied evidence."},
    "s4-1": {"mode": "loop", "text": "Newer loop. Budget {max_tool_calls}. Metrics {metrics}."},
    "s4-1r": {"mode": "retrieve", "text": "Newer retrieve. Use the supplied computed figures."},
}


def package_modules():
    return {name: module for name, module in sys.modules.copy().items()
            if name == "filingqa" or name.startswith("filingqa.")}


@contextmanager
def instruction_file(folder, versions):
    package = shutil.copytree(PACKAGE, folder / "filingqa",
                              ignore=shutil.ignore_patterns(".env*", "__pycache__", "*.pyc"))
    entries = {key: ENTRIES[key] for key in versions}
    (package / "resources/instructions.json").write_text(json.dumps(entries), encoding="utf-8")

    previous = package_modules()
    with mock.patch.object(sys, "path", [str(folder), *sys.path]), chdir(folder):
        for name in previous:
            del sys.modules[name]
        try:
            yield
        finally:
            for name in package_modules():
                del sys.modules[name]
            sys.modules.update(previous)


class CommandTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = build_store(self.folder / "store.sqlite", [
            filing("0000063908-26-000011", "MCD", "10-K", "2026-02-20", ["Franchise margins held steady."])
        ])
        self.records = self.folder / "records"
        self.records.mkdir()
        self.common = ["--store", str(self.store), "--ledger", str(self.folder / "ledger.sqlite"),
                       "--records", str(self.records), "--mcp-url", "http://127.0.0.1:9/mcp"]
        self.enterContext(mock.patch.object(os, "environ", ENVIRONMENT.copy()))
        for name in ("connect", "connect_ex"):
            self.enterContext(mock.patch.object(socket.socket, name, side_effect=AssertionError("unexpected network")))

    def invoke(self, argv):
        from filingqa import cli

        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(argv)
        self.assertEqual(code, 0, stderr.getvalue())
        return json.loads(stdout.getvalue())


class LiveInstructions:
    def check_file(self, versions, loop, retrieve, budget=None):
        self.enterContext(instruction_file(self.folder, versions))
        from filingqa import openai_provider, standin

        self.sent = []

        def transport(url, headers, body, timeout):
            self.sent.append(json.loads(body))
            message = {"type": "message", "content": [{"type": "output_text", "text": json.dumps(REPLY)}]}
            return 200, json.dumps({"output": [message]}).encode("utf-8")

        self.enterContext(mock.patch.object(openai_provider, "post_json", transport))
        self.enterContext(mock.patch.object(standin, "run_calls", return_value=[]))
        metrics = json.loads((self.folder / "filingqa/resources/metrics.json").read_text(encoding="utf-8"))

        for mode, version in (("loop", loop), ("retrieve", retrieve)):
            with self.subTest(mode=mode, expected=version):
                self.sent.clear()
                options = ["--mode", mode]
                if budget is not None:
                    options += ["--max-tool-calls", str(budget)]
                record = self.run_mode(options, str(uuid4()))
                self.assertEqual(record["instructions_version"], version)
                self.assertEqual(len(self.sent), 1)
                expected = ENTRIES[version]["text"].replace("{metrics}", ", ".join(metrics))
                self.assertEqual(self.sent[0]["instructions"],
                                 expected.replace("{max_tool_calls}", str(12 if budget is None else budget)))
                self.assertNotIn("instructions_version", self.sent[0])

    def test_both_modes_prefer_their_s4_entry(self):
        self.check_file(("s3-1", "s3-1r", "s4-1", "s4-1r"), "s4-1", "s4-1r")

    def test_s3_entries_listed_last_do_not_override_s4(self):
        self.check_file(("s4-1r", "s4-1", "s3-1r", "s3-1"), "s4-1", "s4-1r", budget=5)

    def test_only_the_loop_entry_has_been_upgraded(self):
        self.check_file(("s3-1", "s3-1r", "s4-1"), "s4-1", "s3-1r")

    def test_only_the_retrieve_entry_has_been_upgraded(self):
        self.check_file(("s3-1", "s3-1r", "s4-1r"), "s3-1", "s4-1r")

    def test_both_modes_fall_back_to_their_s3_entry(self):
        """DELIBERATE PIN. An S3-only resource supplies both the recorded key and the model text."""
        self.check_file(("s3-1", "s3-1r"), "s3-1", "s3-1r")


class AskVersionTests(LiveInstructions, CommandTestCase):
    def run_mode(self, options, submission_id):
        result = self.invoke(["ask", *self.common, "--question", QUESTION, "--submission-id", submission_id,
                              "--tickers", "MCD", "--forms", "10-K", *options])
        return json.loads(Path(result["record"]).read_text(encoding="utf-8"))


class ServePageVersionTests(LiveInstructions, CommandTestCase):
    def run_mode(self, options, submission_id):
        apps = []
        with mock.patch("uvicorn.run", side_effect=lambda app, *args, **kwargs: apps.append(app)):
            self.invoke(["serve-page", *self.common, *options, "--port", "8000",
                         "--web", str(PACKAGE.parent / "web")])
        app, = apps
        with TestClient(app) as client:
            response = client.post("/api/ask", json={"question": QUESTION, "tickers": ["MCD"], "forms": ["10-K"],
                                                     "period": "", "submission_id": submission_id})
            self.assertEqual(response.status_code, 202, response.text)
            deadline = time.monotonic() + 10
            while True:
                progress = client.get(f"/api/ask/{submission_id}")
                self.assertEqual(progress.status_code, 200, progress.text)
                state = progress.json()
                if state["status"] != "pending" or time.monotonic() >= deadline:
                    break
            self.assertEqual(state["status"], "done", state)
            self.assertEqual(state["record_status"], "ok", state)
            record = client.get(f"/api/record/{state['question_id']}")
            self.assertEqual(record.status_code, 200, record.text)
            return record.json()


class AskScriptUnchangedTests(CommandTestCase):
    def test_script_keeps_the_s1_settings_with_s4_entries_present(self):
        """CL20 keeps the scripted S1 version. CL25 records the script mode and both null settings."""
        del os.environ["OPENAI_API_KEY"]
        self.enterContext(instruction_file(self.folder, ENTRIES))
        from filingqa import ask

        script = self.folder / "script.json"
        script.write_text(json.dumps({"calls": [], "reply": REPLY}), encoding="utf-8")
        result = {"status": "ok", "question_id": "q-0123456789ab", "outcome": "not_found"}
        with mock.patch.object(ask, "ask", autospec=True, return_value=result) as run:
            self.invoke(["ask", *self.common, "--script", str(script), "--question", QUESTION])
        call = inspect.signature(run).bind(*run.call_args.args, **run.call_args.kwargs)
        settings = call.arguments["settings"]
        self.assertEqual(settings, {
            "max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 300,
            "model": "stand-in", "instructions_version": "s1-1",
            "ask_mode": "script",
            "provider_extra": None,
            "retrieve": None,
        })


if __name__ == "__main__":
    unittest.main()
