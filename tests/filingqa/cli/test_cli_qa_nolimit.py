"""CL40 makes the daily helper spending limit opt-in for both workflow commands."""

import io
import json
from contextlib import redirect_stderr
from datetime import timedelta
from unittest.mock import patch

from tests.filingqa.cli import test_cli_s8 as s8
from tests.filingqa.cli import test_cli_s8h as s8h


class HelperDailyLimitTests(s8.CommandCase):
    def setUp(self):
        super().setUp()
        self.install_recorders()
        self.client = self.enterContext(patch.object(self.module("anthropic_client"), "call", autospec=True))
        self.client.return_value = {"status": "ok", "value": {}, "usage": {}, "seconds": 0,
                                    "cost_usd": "0.0000", "reason": None}
        self.enterContext(patch.object(self.cli, "_local_now", return_value=s8h.NOW))
        records = self.folder / "records"
        records.mkdir()
        for name, date, cost in (("first", s8h.NOW, "240"), ("second", s8h.NOW, "260"),
                                 ("yesterday", s8h.NOW - timedelta(days=1), "1000")):
            (records / f"{name}.json").write_text(json.dumps(s8h.record(cost, date.isoformat())))

    def workflow(self, command, *flags):
        if command == "ask":
            return self.question("workflow", *flags)[0]
        run, _ = self.page_asker("workflow", *flags)
        return self.page_question(run, 1)

    def check_settings(self, given, decision, model):
        for settings in (given["provider"].settings, given["settings"]["retrieve"]):
            self.assertEqual(settings["helpers"], decision)
            self.assertEqual([settings[f"{step}_model"] for step in s8.STEPS], [model] * 3)

    def check_enabled(self, given, limit):
        self.check_settings(given, {"on": True, "reason": "key", "daily_limit_usd": limit, "note": None}, s8.OPUS)
        provider = given["provider"]
        for step in s8.STEPS:
            with self.subTest(step=step):
                self.client.reset_mock()
                args = (provider.settings[f"{step}_model"], f"{step} system", f"{step} user", {"type": "object"})
                self.assertEqual(provider.client(*args), self.client.return_value)
                self.client.assert_called_once()
                sent = s8.bound_arguments(s8.helper_call, self.client.call_args)
                self.assertEqual(tuple(sent[k] for k in ("model", "system", "user", "schema")), args)
                self.assertEqual((sent["api_key"], sent["effort"]), (s8.ANTHROPIC_KEY, "low"))

    def test_ask_keeps_all_helpers_after_500_dollars(self):
        self.check_enabled(self.workflow("ask"), None)

    def test_page_keeps_all_helpers_after_500_dollars(self):
        self.check_enabled(self.workflow("serve-page"), None)

    def test_main_parses_an_omitted_limit_as_none(self):
        with patch.object(self.cli, "_workflow_options", wraps=self.cli._workflow_options) as options:
            for command in ("ask", "serve-page"):
                with self.subTest(command=command):
                    options.reset_mock()
                    self.workflow(command)
                    args = options.call_args.args[0]
                    self.assertIsNone(getattr(args, "helper_daily_limit", None))

    def test_explicit_limit_below_spend_records_the_fallback(self):
        """DELIBERATE PIN. Both commands expose the same normalized fallback and disable all steps."""
        decision = {"on": False, "reason": "daily_limit", "daily_limit_usd": "499.99",
                    "note": "helper steps ran in code: the daily limit of $499.99 was reached"}
        for command in ("ask", "serve-page"):
            with self.subTest(command=command):
                given = self.workflow(command, "--helper-daily-limit", "499.990")
                self.check_settings(given, decision, "none")
                self.assertIsNone(given["provider"].client)
        self.client.assert_not_called()

    def test_explicit_limit_above_todays_spend_keeps_all_helpers(self):
        """DELIBERATE PIN. Yesterday's spend does not count against the explicit ceiling."""
        for command in ("ask", "serve-page"):
            with self.subTest(command=command):
                self.check_enabled(self.workflow(command, "--helper-daily-limit", "500.010"), "500.01")

    def test_invalid_explicit_limit_keeps_the_cli_error(self):
        """DELIBERATE PIN. Both commands reject invalid amounts during argument parsing."""
        for command, tail in (("ask", ["--question", s8.QUESTION]), ("serve-page", ["--port", "8080"])):
            for invalid in ("-0.01", "abc", "NaN", "Infinity", ""):
                with self.subTest(command=command, invalid=invalid), redirect_stderr(io.StringIO()) as err:
                    status = self.cli.main([command, *self.live, "--mode", "workflow", *tail,
                                            "--helper-daily-limit", invalid])
                    self.assertEqual(status, 1)
                    self.assertEqual(err.getvalue().splitlines()[-1], f"filingqa {command}: error: "
                                     "argument --helper-daily-limit: expected a finite, non-negative decimal")
        self.ask.assert_not_called()
        self.page.assert_not_called()
        self.client.assert_not_called()
