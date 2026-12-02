"""RD19. Both provenance fields are root fields for current and older callers."""
import unittest
from datetime import UTC, datetime

from filingqa import record
from filingqa.tools import Scope


class RequestedScopeTests(unittest.TestCase):
    def build(self, **request):
        return record.build_record(
            "Compare Apple and Tesla.", "q-record", Scope(("AAPL", "TSLA"), ("10-K", "10-Q")),
            request, None, "ok", None, [], {}, None, None, datetime(2026, 12, 1, tzinfo=UTC),
        )

    def assert_fields(self, built, requested, note):
        self.assertIn("scope_requested", built)
        self.assertIn("scope_note", built)
        self.assertEqual(built["scope_requested"], requested)
        self.assertEqual(built["scope_note"], note)
        self.assertEqual(built["scope"], {"tickers": ["AAPL", "TSLA"], "forms": ["10-K", "10-Q"]})

    def test_preserves_supplied_request_and_note(self):
        requested = {"tickers": ["JPM", "MSFT"], "forms": ["10-Q"]}
        note = "The companies chosen (JPM, MSFT) were set aside: the question names AAPL, TSLA."
        self.assert_fields(self.build(scope_requested=requested, scope_note=note), requested, note)

    def test_legacy_caller(self):
        self.assert_fields(self.build(), None, None)

    def test_fields_default_independently(self):
        requested = {"tickers": [], "forms": []}
        self.assert_fields(self.build(scope_requested=requested), requested, None)
        self.assert_fields(self.build(scope_note="A supplied note."), None, "A supplied note.")
