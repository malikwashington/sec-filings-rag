"""CL39 checks the page's ledger and credentials before serving live questions."""

import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx2

from filingqa import cli, standin
from filingqa.ledger import Ledger
from tests.support.s1b import build_store


class StartupProbeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "page-ledger.sqlite"
        self.store = build_store(self.root / "store.sqlite", [])
        self.url = "http://127.0.0.1:8765/mcp"
        self.token = "fixture-page-token"
        self.enterContext(patch.object(os, "environ", {
            "OPENAI_API_KEY": "offline-answer", "FILINGQA_TOKEN": self.token,
            "ANTHROPIC_API_KEY": "offline-helper",
        }))
        self.real_run_calls = standin.run_calls
        self.probe = self.enterContext(patch.object(standin, "run_calls", autospec=True))
        self.serve = self.enterContext(patch("uvicorn.run", autospec=True))

    def invoke(self, mode="workflow"):
        flags = ["--mode", mode] if mode else []
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["serve-page", "--port", "8080", "--records", str(self.root / "records"),
                             "--store", str(self.store), "--ledger", str(self.path),
                             "--mcp-url", self.url, *flags])
        return code, out.getvalue(), err.getvalue()

    def install_probe(self, error=None):
        keys = []

        def probe(tool, calls):
            now = datetime.now(UTC)
            key = tool["headers"]["X-Request-Key"]
            self.assertTrue(key)
            keys.append(key)
            self.assertEqual(tool["headers"]["Authorization"], f"Bearer {self.token}")
            self.assertEqual((tool["server_url"], tool["server_label"], calls), (self.url, "probe", []))
            book = Ledger(self.path)
            self.assertEqual(book.key_state(key, now), "live")
            with closing(sqlite3.connect(self.path)) as db:
                expiry, = db.execute("SELECT expires_at FROM questions WHERE question_id = ?",
                                     (book.question_of(key),)).fetchone()
            # The row records expiry, but no opened_at. Bracket its creation by the CLI
            # invocation and this callback to check the TTL without patching the clock.
            ttl = timedelta(seconds=30)
            self.assertLessEqual(self.before + ttl, datetime.fromisoformat(expiry))
            self.assertLessEqual(datetime.fromisoformat(expiry), now + ttl)
            if error is not None:
                raise error
            return []

        self.probe.side_effect = probe
        return keys

    def assert_closed(self):
        with closing(sqlite3.connect(self.path)) as db:
            total, closed = db.execute("SELECT count(*), count(closed_at) FROM questions").fetchone()
            self.assertEqual((total, closed), (self.probe.call_count, self.probe.call_count))

    def check_failure(self, error, message, *, exact=False):
        keys = self.install_probe(error)
        self.before = datetime.now(UTC)
        status, stdout, stderr = self.invoke()
        self.assertEqual(status, 1, stderr)
        self.probe.assert_called_once()
        key, = keys
        self.assertNotIn(key, stdout)
        self.assertNotIn(key, stderr)
        if exact:
            self.assertEqual(stderr, message + "\n")
        else:
            self.assertIn(message, stderr.splitlines())
        self.serve.assert_not_called()
        self.assert_closed()

    def test_unknown_key_stops_startup(self):
        self.check_failure(standin.ToolServerRefused("unknown_key"),
                           "The tool server does not know this page's ledger key. "
                           "Start the page and the tool server with the same --ledger file.", exact=True)

    def test_closed_key_stops_startup(self):
        self.check_failure(standin.ToolServerRefused("closed"),
                           "The tool server's ledger has closed this page's key. "
                           "Start both with a fresh ledger file.", exact=True)

    def test_expired_key_stops_startup(self):
        self.check_failure(standin.ToolServerRefused("expired"),
                           "This page's ledger key has expired on the tool server. "
                           "Start both with a fresh ledger file.", exact=True)

    def test_wrong_token_stops_startup(self):
        self.check_failure(standin.ToolServerRefused("http_401"),
                           f"token mismatch: the tool server at {self.url} refused the page's token; "
                           "check FILINGQA_TOKEN on both")

    def test_connect_error_stops_startup(self):
        self.check_failure(httpx2.ConnectError("offline"), f"tool server not reachable: {self.url}")

    def test_os_error_stops_startup(self):
        self.check_failure(OSError("offline"), f"tool server not reachable: {self.url}")

    def test_unreachable_during_real_mcp_initialize(self):
        # The MCP task groups can wrap a transport error on its way back to the CLI.
        def offline(request):
            raise httpx2.ConnectError("offline", request=request)

        factory = partial(httpx2.AsyncClient, transport=httpx2.MockTransport(offline))
        self.probe.side_effect = self.real_run_calls
        with patch.object(standin, "create_mcp_http_client", factory):
            status, _, stderr = self.invoke()
        self.assertEqual(status, 1, stderr)
        self.assertIn(f"tool server not reachable: {self.url}", stderr.splitlines())
        self.probe.assert_called_once()
        self.serve.assert_not_called()
        self.assert_closed()

    def test_success_closes_each_probe_before_serving(self):
        keys = self.install_probe()
        self.serve.side_effect = lambda *args, **kwargs: self.assert_closed()
        for count, mode in enumerate(("workflow", "loop", "retrieve"), 1):
            with self.subTest(mode=mode):
                self.before = datetime.now(UTC)
                status, _, stderr = self.invoke(mode)
                self.assertEqual(status, 0, stderr)
                self.assertEqual(self.probe.call_count, count)
                self.assertEqual(self.serve.call_count, self.probe.call_count)
        self.assertEqual(len(set(keys)), len(keys))

    def test_view_only_skips_probe(self):
        """DELIBERATE PIN. A page without --mode starts with no MCP handshake."""
        Ledger(self.path)
        status, _, stderr = self.invoke(mode=None)
        self.assertEqual(status, 0, stderr)
        self.probe.assert_not_called()
        self.serve.assert_called_once()
        self.assert_closed()
