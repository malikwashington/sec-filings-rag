"""AK16 classifies the refusal at the provider boundary and saves the failed record."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from filingqa import asker, cli, openai_provider, standin
from tests.filingqa.ask.test_ask import MCP_URL, QUESTION, SCOPE, TOKEN, AskTestCase, CountingProvider


class LedgerFailureTests(AskTestCase):
    def assert_recorded_failure(self, error, failure):
        provider = CountingProvider(error=error)
        record = self.run_ask(provider)
        saved = json.loads((self.records / f"{record['question_id']}.json").read_bytes())
        for actual in (record, saved):
            self.assertEqual(actual["status"], "failed")
            self.assertEqual(actual["failure"], failure)

    def test_unknown_key_is_ledger_mismatch(self):
        self.assert_recorded_failure(standin.ToolServerRefused("unknown_key"), "ledger_mismatch")

    def test_closed_is_tools_refused(self):
        self.assert_recorded_failure(standin.ToolServerRefused("closed"), "tools_refused")

    def test_http_401_is_tools_refused(self):
        self.assert_recorded_failure(standin.ToolServerRefused("http_401"), "tools_refused")

    def test_ordinary_exception_is_provider_error(self):
        """DELIBERATE PIN. Only the refusal type changes the failure classification."""
        self.assert_recorded_failure(RuntimeError("unknown_key"), "provider_error")

    def test_workflow_keeps_refusal_reason_in_page_detail(self):
        def run_calls(tool, calls):
            if not calls:
                return []  # The startup handshake succeeds. The question fails later.
            raise standin.ToolServerRefused("closed")

        with (
            patch.object(os, "environ", {"OPENAI_API_KEY": "fixture-api-key", "FILINGQA_TOKEN": TOKEN}),
            patch.object(standin, "run_calls", side_effect=run_calls),
            patch.object(openai_provider, "post_json", side_effect=AssertionError("unexpected model call")) as model,
            patch.object(asker, "Asker", autospec=True) as worker,
            patch("uvicorn.run"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err,
        ):
            code = cli.main(["serve-page", "--mode", "workflow", "--no-helpers", "--port", "8080",
                             "--store", str(self.store_path), "--ledger", str(self.ledger_path),
                             "--records", str(self.records), "--mcp-url", MCP_URL])
            self.assertEqual(code, 0, err.getvalue())
            # Invoke the page's real question callback synchronously, as in the CLI tests.
            run = worker.call_args.args[0]
            record, detail = run(QUESTION, SCOPE, "submission-detail")
            model.assert_not_called()
        self.assertEqual((record["status"], record["failure"]), ("failed", "tools_refused"))
        self.assertIn("closed", detail)
        self.assertNotIn("provider_error", detail)
