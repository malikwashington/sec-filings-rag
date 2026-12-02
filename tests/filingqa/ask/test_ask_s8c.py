"""AK14 (I2). A quota setting belongs to the ledger opening for this question."""
import unittest
import hashlib
from unittest import mock

from filingqa import canonical, companies
from filingqa.ledger import Ledger
from filingqa.tools import Scope
from tests.filingqa.ask import test_ask_wb as wb


LIMITS = {"max_tool_calls": 5, "max_result_chars": 41003, "key_ttl_seconds": 73}
MODES = (None, "loop", "retrieve", "workflow")


class QuotaTests(wb.WholeBuildCase):
    def assert_opening(self, mode, quota_setting, cap_setting, expected_cap, *,
                       scope=wb.SCOPE, question=wb.QUESTION, **other_settings):
        provider = wb.CountingProvider()
        settings = {**LIMITS, **cap_setting, **quota_setting, **other_settings}
        if mode is not None:
            settings["ask_mode"] = mode
        with mock.patch.object(self.ledger, "open_question", wraps=self.ledger.open_question) as opened:
            result = self.run_ask(provider, submission_id=f"{mode}-{expected_cap}",
                                  question=question, scope=scope, settings=settings)
        self.assertEqual(result["status"], "ok", result["failure"])
        opened.assert_called_once_with(
            result["question_id"], self.request_key(provider), scope, 5, 41003, 73, wb.NOW,
            per_call=expected_cap, **quota_setting,
        )
        if "quota" in quota_setting:
            # Mock call equality alone also accepts the integers 0 and 1.
            self.assertIs(opened.call_args.kwargs["quota"], quota_setting["quota"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_explicit_false(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                self.assert_opening(mode, {"quota": False}, {"per_call": 7319}, 7319)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_explicit_true(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                self.assert_opening(mode, {"quota": True}, {}, 6000)

    def test_present_non_boolean_quota(self):
        # Observe the handoff without imposing a validation rule on the ledger.
        for value in (None, 0):
            with self.subTest(value=value), mock.patch.object(
                self.ledger, "open_question", side_effect=RuntimeError("stop at ledger opening"),
            ) as opened:
                self.run_ask(wb.CountingProvider(), submission_id=f"value-{value}",
                             settings={**LIMITS, "quota": value})
                opened.assert_called_once()
                self.assertIn("quota", opened.call_args.kwargs)
                supplied = opened.call_args.kwargs["quota"]
                self.assertIs(type(supplied), type(value))
                self.assertEqual(supplied, value)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_workflow_then_loop_on_one_ledger(self):
        self.assert_opening("workflow", {"quota": False}, {"per_call": 32000}, 32000,
                            scope=Scope((), wb.SCOPE.forms), companies=companies.load(self.store_path),
                            scope_in_input=True)
        self.assert_opening("loop", {}, {}, 6000, question="What was NVIDIA net income?")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_absent_quota(self):
        """DELIBERATE PIN. Preserve the seven positional arguments and per_call keyword."""
        for mode in MODES:
            for cap_setting, expected_cap in (({}, 6000), ({"per_call": 7319}, 7319)):
                with self.subTest(mode=mode, cap=expected_cap):
                    self.assert_opening(mode, {}, cap_setting, expected_cap)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_same_request_and_record(self):
        """DELIBERATE PIN. Only the question's fresh identifiers may differ within a mode."""
        def capture(mode, label, quota_setting):
            self.ledger = Ledger(self.root / f"{mode}-{label}.sqlite")
            provider = wb.CountingProvider()
            mode_setting = {} if mode is None else {"ask_mode": mode}
            with mock.patch.object(self.ledger, "open_question", wraps=self.ledger.open_question) as opened:
                result = self.run_ask(provider, settings={**LIMITS, "per_call": 32000,
                                                          **mode_setting, **quota_setting})
            self.assertEqual((result["status"], result["outcome"]), ("ok", "not_found"))
            self.assertEqual(provider.calls, 1)
            self.assertEqual(set(result), wb.RECORD_KEYS)
            self.assertEqual(result["settings"], {"max_tool_calls": 5, "max_result_chars": 41003})
            # Compare the remaining fields only after matching the identities across the seam.
            opened.assert_called_once()
            request = provider.requests[0]
            key = request["tools"][0]["headers"].pop("X-Request-Key")
            self.assertEqual((result.pop("question_id"), key), opened.call_args.args[:2])
            self.assertEqual(result.pop("key_sha256"), hashlib.sha256(key.encode()).hexdigest())
            request_bytes, record_bytes = canonical(request), canonical(result)
            self.assertNotIn(b'"quota":', request_bytes)
            self.assertNotIn(b'"quota":', record_bytes)
            return request_bytes, record_bytes

        for mode in MODES:
            original = capture(mode, "omitted", {})
            for value in (False, True):
                with self.subTest(mode=mode, quota=value):
                    self.assertEqual(capture(mode, str(value), {"quota": value}), original)

    def test_completed_submission_ignores_quota_change(self):
        """DELIBERATE PIN. A quota change on replay still returns the original record."""
        settings = {**LIMITS, "ask_mode": "workflow", "per_call": 32000}
        first = self.run_ask(wb.CountingProvider(), settings={**settings, "quota": False})
        self.assertEqual(first["status"], "ok", first["failure"])
        repeat = wb.CountingProvider()
        with mock.patch.object(self.ledger, "open_question", wraps=self.ledger.open_question) as opened:
            result = self.run_ask(repeat, settings={**settings, "quota": True})
        opened.assert_not_called()
        self.assertEqual(repeat.calls, 0)
        self.assertEqual(result, first)
