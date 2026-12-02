"""CLH chooses and accounts for workflow helpers at each question boundary."""

import io
import json
import logging
import os
import tempfile
import time
import unittest
from argparse import Namespace
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import create_autospec, patch

from filingqa import cli
from tests.filingqa.cli import test_cli_s8 as s8


NOW = datetime(2026, 12, 2, 12, tzinfo=timezone(timedelta(hours=-5)))
MIDNIGHT = "2026-12-02T05:00:00Z"
MISSING = "ANTHROPIC_API_KEY is missing or empty; workflow helpers are disabled"


def record(cost, created=MIDNIGHT):
    return {"created": created, "workflow": {"cost_usd": cost}}


class SpendTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Make the machine's local calendar match NOW even on a UTC test runner.
        self.addCleanup(time.tzset)
        previous = os.environ.get("TZ")
        if previous is None:
            self.addCleanup(os.environ.pop, "TZ")
        else:
            self.addCleanup(os.environ.__setitem__, "TZ", previous)
        os.environ["TZ"] = "EST5"
        time.tzset()

    def spend(self, folder):
        self.assertTrue(hasattr(cli, "_helper_spend_today"), "missing recorded helper spend reader")
        total = cli._helper_spend_today(folder, NOW)
        self.assertIsInstance(total, Decimal)
        return total

    def test_missing_folder_costs_zero(self):
        self.assertEqual(self.spend(self.folder / "missing"), Decimal(0))

    def test_local_midnight_to_next_midnight_sums_decimal_workflow_cost(self):
        for name, created, cost in (
            ("before", "2026-12-02T04:59:00Z", "4"),
            ("midnight", MIDNIGHT, "0.1"),
            ("late", "2026-12-03T04:59:59.999999Z", "0.2"),
            ("tomorrow", "2026-12-03T05:00:00Z", "8"),
        ):
            data = {**record(cost, created), "cost_usd": "99", "tokens": {"cost_usd": "77"}}
            (self.folder / f"{name}.json").write_text(json.dumps(data))
        self.assertEqual(self.spend(self.folder), Decimal("0.3"))

    def test_only_readable_direct_json_workflow_records_count(self):
        for name, entry in enumerate((
            [], None, {"created": MIDNIGHT}, {"created": MIDNIGHT, "workflow": []},
            {"created": MIDNIGHT, "workflow": {}}, record(None), record("oops"),
            record("NaN"), record("Infinity"), record("2", "bad date"), record("1.25"),
        )):
            (self.folder / f"record-{name}.json").write_text(json.dumps(entry))
        (self.folder / "not-json.json").write_bytes(b"{")
        (self.folder / "not-utf8.json").write_bytes(b"\xff")
        (self.folder / "unreadable.json").symlink_to(self.folder / "missing")
        nested = self.folder / "nested"
        nested.mkdir()
        (nested / "saved.json").write_text(json.dumps(record("16")))
        (self.folder / "ledger.jsonl").write_text(json.dumps(record("32")))
        self.assertEqual(self.spend(self.folder), Decimal("1.25"))


class HelperCommandTests(s8.CommandCase):
    def setUp(self):
        super().setUp()
        self.real_ask = self.module("ask").ask
        self.install_recorders()
        self.anthropic = self.module("anthropic_client")
        self.client = self.enterContext(patch.object(self.anthropic, "call", autospec=True))
        self.client.return_value = {"status": "ok", "value": {}, "usage": {}, "seconds": 0,
                                    "cost_usd": "0.2500", "reason": None}
        self.clock = self.enterContext(patch.object(self.cli, "_local_now", return_value=NOW, create=True))
        self.records = self.folder / "records"

    def assert_policy(self, given, reason, limit=None):
        notes = {"key": None,
                 "no_key": "helper steps ran in code: no ANTHROPIC_API_KEY was set",
                 "disabled": "helper steps ran in code: --no-helpers was given",
                 "daily_limit": f"helper steps ran in code: the daily limit of ${limit} was reached"}
        on = reason == "key"
        policy = {"on": on, "reason": reason, "daily_limit_usd": limit, "note": notes[reason]}
        for settings in (given["settings"]["retrieve"], given["provider"].settings):
            self.assertEqual(settings.get("helpers"), policy)
            self.assertIs(settings["helpers"]["on"], on)
            self.assertEqual([settings[step + "_model"] for step in s8.STEPS],
                             [s8.OPUS if on else "none"] * 3)
        if not on:
            self.assertIsNone(given["provider"].client)

    def call_step(self, provider, step):
        client = provider.client
        if isinstance(client, Mapping):
            client = client[step]
        elif not callable(client):
            client = getattr(client, step)
        return client(provider.settings[step + "_model"], step + " system", step + " user", {"type": "object"})

    def check_calls(self, given, expected, steps=s8.STEPS):
        for step in steps:
            with self.subTest(step=step):
                expected.reset_mock()
                reply = self.call_step(given["provider"], step)
                expected.assert_called_once()
                sent = s8.bound_arguments(s8.helper_call, expected.call_args)
                self.assertEqual([sent[k] for k in ("model", "system", "user", "schema", "api_key", "effort")],
                                 [s8.OPUS, step + " system", step + " user", {"type": "object"},
                                  s8.ANTHROPIC_KEY, "low"])
                self.assertEqual(reply, expected.return_value)

    def test_workflow_options_return_the_decision_in_both_settings(self):
        args = Namespace(needs_model=None, judge_model=None, enough_model=None, judge_candidates=None,
                         records=self.records, no_helpers=False, helper_daily_limit="7.500")
        _, options, retrieve = self.cli._workflow_options(args, helper_call=None)
        expected = {"on": True, "reason": "key", "daily_limit_usd": "7.5", "note": None}
        for settings in (options, retrieve):
            self.assertEqual(settings.get("helpers"), expected)
            self.assertNotIn(s8.ANTHROPIC_KEY, repr(settings))

    def test_default_client_is_looked_up_when_each_step_runs(self):
        given, _ = self.question("workflow")
        self.assert_policy(given, "key")
        for step in s8.STEPS:
            with patch.object(self.anthropic, "call", create_autospec(s8.helper_call)) as late:
                late.return_value = self.client.return_value
                self.check_calls(given, late, (step,))
        self.client.assert_not_called()

    def test_explicit_client_overrides_the_module_client(self):
        """DELIBERATE PIN. An explicit injected client still owns all three calls."""
        self.inject_helper = True
        self.helper = create_autospec(s8.helper_call, return_value=self.client.return_value)
        given, _ = self.question("workflow")
        self.check_calls(given, self.helper)
        self.client.assert_not_called()

    def test_missing_and_empty_key_keep_the_warning_and_disable_every_step(self):
        self.helper = self.client
        for key in (None, ""):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            if key is not None:
                os.environ["ANTHROPIC_API_KEY"] = key
            for injected in (False, True):
                with self.subTest(key=key, injected=injected):
                    self.inject_helper = injected
                    given, err = self.question("workflow")
                    self.assertEqual(err.splitlines(), [MISSING])
                    self.assert_policy(given, "no_key")
        self.client.assert_not_called()

    def test_no_helpers_disables_ask_and_page_even_with_an_injected_client(self):
        self.helper = self.client
        flags = ("--no-helpers", "--helper-daily-limit", "7.500")
        for injected in (False, True):
            with self.subTest(injected=injected):
                self.inject_helper = injected
                given, _ = self.question("workflow", *flags)
                self.assert_policy(given, "disabled", "7.5")
                run, _ = self.page_asker("workflow", *flags)
                self.assert_policy(self.page_question(run, 1), "disabled", "7.5")
        self.client.assert_not_called()

    def test_invalid_daily_limits_exit_one_before_work(self):
        for command, tail in (("ask", ["--question", s8.QUESTION]), ("serve-page", ["--port", "8080"])):
            for invalid in ("-0.01", "abc", "", "NaN", "Infinity"):
                with self.subTest(command=command, invalid=invalid):
                    err = io.StringIO()
                    with redirect_stderr(err), redirect_stdout(io.StringIO()):
                        status = self.cli.main([command, *self.live, "--mode", "workflow", *tail,
                                                "--helper-daily-limit", invalid])
                    self.assertEqual(status, 1)
                    self.assertIn("--helper-daily-limit", err.getvalue())
                    for collaborator in (self.ask, self.adapter, self.client, self.load, self.page, self.serve):
                        collaborator.assert_not_called()
                    self.assertFalse(self.records.exists())
                    self.assertFalse((self.folder / "ledger.sqlite").exists())

        # On older builds every value gives the same unknown-option error.
        # A valid control distinguishes value validation from a missing option.
        self.question("workflow", "--helper-daily-limit", "0.01")
        self.page_asker("workflow", "--helper-daily-limit", "0.01")

    def test_ask_compares_todays_sum_below_at_and_above_the_explicit_limit(self):
        """DELIBERATE PIN. The explicit ceiling includes equality."""
        self.records.mkdir()
        (self.records / "first.json").write_text(json.dumps(record("19.9", "2026-12-02T17:00:00Z")))
        for cost, reason in (("0.0999", "key"), ("0.1000", "daily_limit"), ("0.1001", "daily_limit")):
            with self.subTest(cost=cost):
                (self.records / "second.json").write_text(json.dumps(record(cost, "2026-12-02T17:00:00Z")))
                given, _ = self.question("workflow", "--helper-daily-limit", "20")
                self.assert_policy(given, reason, "20")

    def test_zero_limit_is_off_before_any_records_exist(self):
        given, _ = self.question("workflow", "--helper-daily-limit", "0")
        self.assert_policy(given, "daily_limit", "0")

    def test_ceiling_and_helper_decision_change_the_setup_fingerprint(self):
        provenance = self.module("provenance")

        def fingerprint(*flags):
            settings = self.question("workflow", *flags)[0]["settings"]
            request = {"model": settings["model"], "instructions": settings["instructions"],
                       "text": {"format": {"schema": settings["reply_schema"]}}}
            parts = provenance.asker_parts(settings, request, "a" * 64)
            setup = provenance.setup(parts, [provenance.server_setup(None, None)])
            self.assertEqual(setup["errors"], {})
            self.assertIsNotNone(setup["fingerprint"])
            return setup["fingerprint"]

        self.assertNotEqual(fingerprint(), fingerprint("--helper-daily-limit", "7.5"))
        # Hold the step models constant to isolate the helper decision in retrieve.
        same_models = [arg for step in s8.STEPS for arg in (f"--{step}-model", "none")]
        self.assertNotEqual(fingerprint(*same_models), fingerprint(*same_models, "--no-helpers"))

    def test_page_reads_the_first_questions_date_and_resets_the_next_day(self):
        """DELIBERATE PIN. The explicit ceiling resets on the next local date."""
        run, _ = self.page_asker("workflow", "--helper-daily-limit", "20")
        self.records.mkdir(exist_ok=True)
        (self.records / "another-question.json").write_text(json.dumps(record("20", "2026-12-02T17:00:00Z")))
        self.assert_policy(self.page_question(run, 1), "daily_limit", "20")
        self.clock.return_value = NOW + timedelta(days=1)
        self.assert_policy(self.page_question(run, 2), "key", "20")

    def test_page_rechecks_saved_cost_and_keeps_the_key_out_of_outputs(self):
        # Use the real ask, record writer and ledger. Only the providers and page server are fakes.
        def persist(*args, **kwargs):
            given = s8.bound_arguments(self.real_ask, self.ask.call_args)
            provider = given["provider"]

            def response(request):
                cost = Decimal(0)
                for step in s8.STEPS:
                    if provider.settings[step + "_model"] != "none":
                        cost += Decimal(self.call_step(provider, step)["cost_usd"])
                reply = json.dumps({"sections": [], "not_found": []})
                return {"workflow": {"cost_usd": str(cost)},
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": reply}]}]}

            provider.create_response = response
            return self.real_ask(*args, **kwargs, now=lambda: NOW)

        self.ask.side_effect = persist
        logs, stdout, stderr = io.StringIO(), io.StringIO(), io.StringIO()
        root = logging.getLogger()
        handler = logging.StreamHandler(logs)
        self.addCleanup(root.setLevel, root.level)
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        with redirect_stdout(stdout), redirect_stderr(stderr):
            run, _ = self.page_asker("workflow", "--helper-daily-limit", "0.500")
            first = self.page_question(run, 1)
            self.assert_policy(first, "key", "0.5")
            saved, = self.records.glob("*.json")
            self.assertEqual(Decimal(json.loads(saved.read_text())["workflow"]["cost_usd"]), Decimal("0.75"))
            second = self.page_question(run, 2)
            self.assert_policy(second, "daily_limit", "0.5")
            self.assertEqual(self.client.call_count, 3)
            standalone, _ = self.question("workflow")
            self.assert_policy(standalone, "key")
        self.assertEqual(self.client.call_count, 6)
        self.assertEqual(len(list(self.records.glob("*.json"))), 3)
        for stream in (stdout, stderr, logs):
            self.assertNotIn(s8.ANTHROPIC_KEY, stream.getvalue())
        for given in (first, second, standalone):
            for settings in (given["settings"], given["provider"].settings):
                self.assertNotIn(s8.ANTHROPIC_KEY, repr(settings))
        ledger = self.folder / "ledger.sqlite"
        self.assertTrue(ledger.is_file())
        for path in (*self.records.rglob("*"), *self.folder.glob("ledger.sqlite*")):
            self.assertNotIn(s8.ANTHROPIC_KEY, str(path.relative_to(self.folder)))
            if path.is_file():
                self.assertNotIn(s8.ANTHROPIC_KEY.encode(), path.read_bytes(), path.name)


class HelperPricingTests(s8.CommandCase):
    def setUp(self):
        super().setUp()
        self.resource = self.resources / "workflow.json"
        self.workflow = json.loads(self.resource.read_text(encoding="utf-8"))

    def wrapper(self, client, **overrides):
        args = Namespace(model="fixture-answer", records=self.folder / "records",
                         helper_daily_limit="20", no_helpers=False, judge_candidates=None,
                         needs_model=None, judge_model=None, enough_model=None)
        vars(args).update(overrides)
        helper, settings, _ = self.module("cli")._workflow_options(args, helper_call=client)
        return helper, settings

    def check_prices(self, overrides):
        anthropic = self.module("anthropic_client")
        injected = create_autospec(anthropic.call)
        with patch.object(anthropic, "call", autospec=True) as module_client:
            for client, recorder in ((injected, injected), (None, module_client)):
                helper, settings = self.wrapper(client, **overrides)
                for step in s8.STEPS:
                    name = step + "_model"
                    model = overrides.get(name, self.workflow["defaults"][name])
                    self.assertEqual(settings[name], model)
                    recorder.reset_mock()
                    helper(model, step + " system", step + " user", {"type": "object"})
                    recorder.assert_called_once()
                    sent = s8.bound_arguments(s8.helper_call, recorder.call_args)
                    self.assertEqual([sent[k] for k in ("model", "system", "user", "schema", "api_key", "effort")],
                                     [model, step + " system", step + " user", {"type": "object"},
                                      s8.ANTHROPIC_KEY, "low"])
                    # Binding defaults would hide an omitted price for an unpriced model.
                    self.assertIn("price", recorder.call_args.kwargs, step)
                    self.assertEqual(recorder.call_args.kwargs["price"],
                                     self.workflow["prices"].get(model), step)

    def test_default_steps_receive_their_model_prices(self):
        self.check_prices({})

    def test_overrides_receive_their_own_price_or_explicit_none(self):
        # Only the per-test copy changes. Both overrides differ from the default
        # judge, so using a fixed step's model cannot satisfy all three calls.
        self.workflow["prices"]["fixture-priced"] = {"input": "2.31", "output": "9.57"}
        self.resource.write_text(json.dumps(self.workflow), encoding="utf-8")
        self.check_prices({"needs_model": "fixture-unpriced", "enough_model": "fixture-priced"})

    def usage_transport(self, value, input_tokens, output_tokens):
        def transport(url, headers, body, timeout):
            reply = {"stop_reason": "end_turn",
                     "content": [{"type": "text", "text": json.dumps(value)}],
                     "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens}}
            return 200, json.dumps(reply).encode("utf-8")

        return create_autospec(transport, side_effect=transport)

    def test_usage_is_billed_at_the_wrapped_models_rates(self):
        input_tokens, output_tokens = 4321, 123
        transport = self.usage_transport({}, input_tokens, output_tokens)
        helper, settings = self.wrapper(partial(self.module("anthropic_client").call, transport=transport))
        model = settings["judge_model"]
        reply = helper(model, "system", "user", {"type": "object"})
        transport.assert_called_once()
        self.assertEqual(reply["status"], "ok")
        price = self.workflow["prices"][model]
        cost = (input_tokens * Decimal(price["input"]) + output_tokens * Decimal(price["output"])) / 1_000_000
        self.assertEqual(reply["cost_usd"], format(cost, ".4f"))

    def test_page_charges_first_questions_usage_before_second_question(self):
        """DELIBERATE PIN. One needs call costs exactly the explicit $20 ceiling."""
        self.workflow["prices"]["fixture-priced"] = {"input": "198.00", "output": "200.00"}
        self.resource.write_text(json.dumps(self.workflow), encoding="utf-8")
        value = {"companies": [], "sectors": [], "phrases": [], "period": None,
                 "needs": [], "unknown_metrics": []}
        transport = self.usage_transport(value, 100_000, 1000)
        self.inject_helper = True
        self.helper = partial(self.module("anthropic_client").call, transport=transport)

        # Use the real workflow, ask, ledger and record writer on both questions.
        self.cli = self.module("cli")
        self.enterContext(patch.object(self.cli, "_local_now", return_value=NOW, create=True))
        ask = self.module("ask")
        self.ask = self.enterContext(patch.object(ask, "ask", autospec=True,
                                                  side_effect=partial(ask.ask, now=lambda: NOW)))
        self.enterContext(patch.object(self.module("standin"), "run_calls",
                                      return_value=[{}, {"status": "completed", "output": '{"items":[]}'}]))
        self.enterContext(patch.object(self.module("asker"), "Asker", side_effect=lambda run, **kw: run))
        self.page = self.enterContext(patch.object(self.module("server_http"), "build_app", autospec=True))
        self.enterContext(patch("uvicorn.run", autospec=True))

        self.enterContext(redirect_stderr(io.StringIO()))
        run, _ = self.page_asker("workflow", "--needs-model", "fixture-priced", "--helper-daily-limit", "20")
        self.page_question(run, 1)
        transport.assert_called_once()
        saved, = (self.folder / "records").glob("*.json")
        first = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(first["status"], "ok")
        self.assertEqual(Decimal(first["workflow"]["cost_usd"]), Decimal("20"))

        second = self.page_question(run, 2)
        self.assertEqual(second["settings"]["retrieve"]["helpers"]["reason"], "daily_limit")
        transport.assert_called_once()
