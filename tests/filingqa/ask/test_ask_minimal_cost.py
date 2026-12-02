"""The emergency record from `ask` carries the full record's `cost` block (AK18).

When no full record can be built, `ask` stores a minimal one. Its `cost` has the same
keys as `record._record_cost` gives a full record, filled with what is known and null
for what was lost; `total_usd` is null as soon as any part is null. Amounts are decimal
strings, never floats.
"""
import unittest
from datetime import UTC, datetime
from unittest import mock

from filingqa import record, tools
from tests.filingqa.ask import test_ask_wb as wb

COST_KEYS = set(record._record_cost(None, None, {}))
NULL_EMBEDDINGS = {"provider": None, "model": None, "calls": None, "tokens": None, "cost_usd": None}


def priced_response(cost_usd):
    return {**wb.successful_response(), "model": "gpt-test", "usage": {"cost_usd": cost_usd}}


class MinimalCostTests(wb.WholeBuildCase):
    def minimal(self, provider, *patches):
        build = mock.Mock(side_effect=RuntimeError("cannot build"))
        with self.patched(record, "build_record", build):
            for target, name, replacement in patches:
                self.enterContext(mock.patch.object(target, name, replacement))
            result = self.run_ask(provider)
        self.assertTrue(build.called)
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["provenance"])
        self.assertEqual(self.ledger.stored_record(result["submission_id"]), result)
        return result["cost"]

    def assert_no_floats(self, value):
        if isinstance(value, dict):
            for item in value.values():
                self.assert_no_floats(item)
        elif isinstance(value, list):
            for item in value:
                self.assert_no_floats(item)
        else:
            self.assertNotIsInstance(value, float)

    def test_the_cost_block_has_the_full_record_s_keys(self):
        cost = self.minimal(wb.CountingProvider(response=priced_response("0.0123")))
        self.assertEqual(set(cost), COST_KEYS)
        self.assert_no_floats(cost)

    def test_a_known_answer_cost_with_no_helpers_and_no_embeddings_gives_a_total(self):
        cost = self.minimal(wb.CountingProvider(response=priced_response("0.0123")))
        self.assertEqual(cost["answer"], {
            "provider": "openai", "model": "gpt-test", "calls": 1, "cost_usd": "0.0123",
        })
        self.assertEqual(cost["helpers"], {
            "provider": "anthropic", "models": [], "calls": 0, "cost_usd": "0", "by_step": {},
        })
        self.assertEqual((cost["embeddings"]["calls"], cost["embeddings"]["cost_usd"]), (0, "0"))
        self.assertEqual(cost["total_usd"], "0.0123")
        self.assertIsNone(cost["mismatch"])

    def test_an_unknown_answer_cost_makes_the_total_null(self):
        cost = self.minimal(wb.CountingProvider())
        self.assertIsNone(cost["answer"]["cost_usd"])
        self.assertIsNone(cost["total_usd"])

    def test_an_unreadable_ledger_makes_embeddings_and_the_total_null(self):
        real = self.ledger.entries
        reads = []

        def entries(question_id):
            reads.append(question_id)
            if len(reads) > 1:
                raise OSError("ledger gone")
            return real(question_id)

        cost = self.minimal(wb.CountingProvider(response=priced_response("0.0123")),
                            (self.ledger, "entries", entries))
        self.assertGreater(len(reads), 1)
        self.assertEqual(cost["answer"]["cost_usd"], "0.0123")
        self.assertEqual(cost["embeddings"], NULL_EMBEDDINGS)
        self.assertEqual(cost["total_excludes"], ["embeddings"])
        self.assertIsNone(cost["total_usd"])

    def test_a_failure_inside_the_cost_code_still_writes_the_record_with_null_cost(self):
        broken = mock.Mock(side_effect=RuntimeError("cost"))
        cost = self.minimal(wb.CountingProvider(response=priced_response("0.0123")),
                            (record, "_record_cost", broken))
        self.assertTrue(broken.called)
        self.assertEqual(set(cost), COST_KEYS)
        self.assertEqual(cost["answer"], {
            "provider": "openai", "model": None, "calls": None, "cost_usd": None,
        })
        self.assertEqual(cost["helpers"], {
            "provider": "anthropic", "models": None, "calls": None, "cost_usd": None, "by_step": None,
        })
        self.assertEqual(cost["embeddings"], NULL_EMBEDDINGS)
        self.assertIsNone(cost["total_usd"])
        self.assertIsNone(cost["mismatch"])

    def test_embedding_calls_in_the_ledger_are_counted(self):
        embedding = {"provider": "voyage", "model": "voyage-4-large", "calls": 2, "tokens": 10}
        real = self.ledger.entries

        def entries(question_id):
            listed = real(question_id)
            if listed:
                return listed
            # The provider made no tool call, so stand in one served search's ledger row.
            return [{"server_setup": {"embedding": embedding}}]

        cost = self.minimal(wb.CountingProvider(response=priced_response("0.0123")),
                            (self.ledger, "entries", entries))
        self.assertEqual(cost["embeddings"]["calls"], 2)
        self.assertEqual(cost["embeddings"]["tokens"], 10)
        self.assertIsInstance(cost["embeddings"]["cost_usd"], str)
        self.assertIsInstance(cost["total_usd"], str)
        self.assertNotEqual(cost["total_usd"], "0.0123")


if __name__ == "__main__":
    unittest.main()
