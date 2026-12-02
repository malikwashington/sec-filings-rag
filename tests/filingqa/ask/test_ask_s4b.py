"""The minimal final record carries `unavailable` too: `filingqa/ask.py`, atom AK10.

Source: design-v1-s4.md H14 (the record gains one top-level key, `unavailable`, `[]` on a failed
record) and design-v1-s1.md 10.5 (the minimal final record: one shape of a record, failed or not;
its lists are empty and every key it does not carry is null). AK10 was ruled on 2026-12-01: the
minimal record's list keys include `unavailable`.

The whole-build helpers of `test_ask_wb2.py` are used through the module, unchanged, so that none
of its tests is collected here a second time. Both tests fail today.
"""
import sys
import unittest
from pathlib import Path
from contextlib import ExitStack
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import record as record_module  # noqa: E402
from tests.filingqa.ask import test_ask_wb2 as wb2  # noqa: E402

ROOT_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance",
}


# 10.5: what the minimal record carries; its lists are empty and every other key is null.
CARRIED = {"record_version", "question_id", "submission_id", "question", "scope", "created", "status",
           "failure", "provider_calls", "store_sha256"}
LISTS = {"ledger", "sections", "rejected", "not_found", "unavailable"}
ROW = {"ticker": "NVDA", "metric": "revenue", "span": "year", "period_end": "2020-01-26",
       "status": "no tag found", "sequence": 1}


class MinimalRecordUnavailableTests(wb2.WholeBuildCase):
    def assert_minimal(self, minimal):
        self.assertEqual(set(minimal), ROOT_KEYS)
        self.assertEqual(minimal["unavailable"], [])
        self.assertEqual(minimal["status"], "failed")
        for key in sorted(LISTS):
            self.assertEqual(minimal[key], [], key)
        for key in sorted(ROOT_KEYS - CARRIED - LISTS):
            self.assertIsNone(minimal[key], key)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_minimal_record_has_an_empty_unavailable_list_whatever_the_first_record_held(self):
        """`store_record` fails twice, so the third record stored is the minimal one. The first
        record, an answered one, lists a figure as unavailable; the minimal record is a failed
        record and lists none (H14), and carries no reply and no tokens (10.5)."""
        real = record_module.build_record

        def build(*args, **kwargs):
            built = real(*args, **kwargs)
            if built["status"] != "failed":
                built["unavailable"] = [dict(ROW)]
            return built

        wrapper = wb2.failing_first(self.ledger.store_record, 2)
        provider = wb2.CountingProvider(response=wb2.with_usage(wb2.successful_response()))
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(self.ledger, "store_record", wrapper))
            stack.enter_context(self.patched(record_module, "build_record", build))
            result = self.ask_to_a_final_state(provider, submission_id="minimal-s4b")
        self.assertEqual(len(wrapper.attempts), 3)
        first, _, minimal = wrapper.attempts
        self.assertEqual((first["status"], first["unavailable"]), ("ok", [ROW]))
        self.assertIsNotNone(first["reply"])
        self.assertEqual(result, minimal)
        self.assert_minimal(minimal)
        self.assertEqual(minimal["failure"], "internal_error")
        self.assertEqual(self.ledger.stored_record("minimal-s4b"), minimal)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_minimal_record_has_the_key_when_no_record_was_ever_built(self):
        """10.6: `build_record` raises on every call, so there is no record to take keys from."""
        wrapper = wb2.failing_first(self.ledger.store_record, 0)
        build = mock.Mock(side_effect=RuntimeError("injected: build_record"))
        provider = wb2.CountingProvider()
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(self.ledger, "store_record", wrapper))
            stack.enter_context(self.patched(record_module, "build_record", build))
            result = self.ask_to_a_final_state(provider, submission_id="minimal-s4b-unbuilt")
        self.assertEqual(build.call_count, 2)
        self.assertEqual(wrapper.attempts, [result])
        self.assert_minimal(result)
        self.assertEqual(self.ledger.stored_record("minimal-s4b-unbuilt"), result)


if __name__ == "__main__":
    unittest.main()
