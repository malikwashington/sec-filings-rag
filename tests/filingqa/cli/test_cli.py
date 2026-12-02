import http.client
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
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
        self.assertEqual((code, stdout, stderr), (1, "", "company table not loaded: unable to open database file\n"
                                                       "stop after token capture\n"))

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


class ServingCommandTests(unittest.TestCase):
    """Section 3.13: serve-page and serve-mcp print one JSON line and serve; the page is served
    on the loopback address only."""

    RUN = "import sys; from filingqa import cli; sys.exit(cli.main(sys.argv[1:]))"

    def free_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    def other_address(self):
        """An address of this machine that is not the loopback one, or None."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))  # no packet is sent for a datagram connect
                address = probe.getsockname()[0]
        except OSError:
            return None
        return None if address.startswith("127.") or address == "0.0.0.0" else address

    def start(self, arguments, environment):
        process = subprocess.Popen(
            [sys.executable, "-c", self.RUN, *arguments], cwd=ROOT, env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def stop():
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(10)
            process.stdout.close()
            process.stderr.close()

        self.addCleanup(stop)
        lines = []
        reader = threading.Thread(target=lambda: lines.append(process.stdout.readline()), daemon=True)
        reader.start()
        reader.join(20)
        if not lines or not lines[0]:
            process.terminate()
            self.fail(f"no line on stdout; exit {process.poll()}; stderr: {process.stderr.read()}")
        return process, lines[0]

    def get(self, host, port, path, timeout=5):
        deadline = time.monotonic() + 10
        while True:
            try:
                connection = http.client.HTTPConnection(host, port, timeout=timeout)
                connection.request("GET", path)
                response = connection.getresponse()
                return response.status, response.read()
            except ConnectionRefusedError:
                if host != "127.0.0.1" or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
            finally:
                connection.close()

    def test_serve_page_prints_one_json_line_and_serves_on_loopback_only(self):
        with tempfile.TemporaryDirectory() as folder:
            records = Path(folder) / "records"
            records.mkdir()
            saved = {"record_version": 1, "question_id": "q-cli", "question": "CLI question",
                     "created": "2026-11-30T19:00:00Z", "status": "ok", "failure": None}
            (records / "q-cli.json").write_text(json.dumps(saved), encoding="utf-8")
            port = self.free_port()
            process, line = self.start(
                ["serve-page", "--records", str(records), "--port", str(port)], dict(os.environ),
            )
            self.assertTrue(line.endswith("\n"))
            self.assertIsInstance(json.loads(line), dict)

            status, body = self.get("127.0.0.1", port, "/api/records")
            self.assertEqual(status, 200)
            self.assertEqual([(item["id"], item["question"], item["status"]) for item in json.loads(body)],
                             [("q-cli", "CLI question", "ok")])
            status, body = self.get("127.0.0.1", port, "/api/record/q-cli")
            self.assertEqual((status, json.loads(body)), (200, saved))
            status, body = self.get("127.0.0.1", port, "/")
            self.assertEqual((status, body), (200, (ROOT / "web" / "index.html").read_bytes()))
            status, body = self.get("127.0.0.1", port, "/report/render.mjs")
            self.assertEqual((status, body), (200, (ROOT / "web" / "report" / "render.mjs").read_bytes()))
            self.assertIsNone(process.poll())

            other = self.other_address()
            if other is not None:
                with self.assertRaises(OSError):
                    self.get(other, port, "/api/records", timeout=2)

    def test_serve_mcp_prints_one_json_line_and_requires_the_environment_token(self):
        with tempfile.TemporaryDirectory() as folder:
            store_path = Path(folder) / "store.sqlite"
            sqlite3.connect(store_path).close()
            port = self.free_port()
            environment = dict(os.environ, FILINGQA_TOKEN="token-from-the-environment")
            process, line = self.start([
                "serve-mcp", "--store", str(store_path), "--ledger", str(Path(folder) / "ledger.sqlite"),
                "--port", str(port),
            ], environment)
            self.assertIsInstance(json.loads(line), dict)
            self.assertNotIn("token-from-the-environment", line)

            def post(headers):
                deadline = time.monotonic() + 10
                while True:
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        connection.request("POST", "/mcp", body=json.dumps({
                            "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {},
                        }), headers={"Content-Type": "application/json",
                                     "Accept": "application/json, text/event-stream", **headers})
                        return connection.getresponse().status
                    except ConnectionRefusedError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.05)
                    finally:
                        connection.close()

            self.assertEqual(post({}), 401)
            self.assertEqual(post({"Authorization": "Bearer wrong", "X-Request-Key": "k"}), 401)
            self.assertEqual(post({"Authorization": "Bearer token-from-the-environment",
                                   "X-Request-Key": "no-such-key"}), 403)
            self.assertIsNone(process.poll())


if __name__ == "__main__":
    unittest.main()
