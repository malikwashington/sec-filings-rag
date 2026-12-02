"""AK19, producer side. Observe the public build_record call that ask makes."""
import inspect
from unittest.mock import patch

from filingqa import companies, record
from filingqa.tools import Scope
from tests.filingqa.ask import test_ask as scripted


class AskScopeHandoffTests(scripted.AskTestCase):
    def handoff(self, requested, *, fail=False):
        provider = scripted.CountingProvider(error=RuntimeError("offline failure") if fail else None)
        builder = record.build_record
        with patch.object(record, "build_record", wraps=builder) as wrapped:
            built = self.run_ask(provider, scope=requested, settings={
                "companies": companies.load(self.store_path), "scope_in_input": True,
            })
        self.assertEqual(built["status"], "failed" if fail else "ok")
        self.assertTrue(wrapped.called)
        args = inspect.signature(builder).bind(*wrapped.call_args.args, **wrapped.call_args.kwargs).arguments
        self.assertIn("scope_requested", args["provider_request"])
        self.assertIn("scope_note", args["provider_request"])
        return args["scope"], args["provider_request"]

    def test_disjoint_selection_reaches_record_builder_even_on_provider_failure(self):
        scope, request = self.handoff(Scope(("TSLA", "MSFT"), ("10-Q",)), fail=True)
        self.assertEqual(scope, Scope(("NVDA",), ("10-K", "10-Q")))
        self.assertEqual(request["scope_requested"], {"tickers": ["TSLA", "MSFT"], "forms": ["10-Q"]})
        self.assertEqual(request["scope_note"],
                         "The companies chosen (TSLA, MSFT) were set aside: the question names NVDA.")

    def test_overlap_preserves_the_page_selection_verbatim_and_sets_note_to_none(self):
        scope, request = self.handoff(Scope(("MSFT", "NVDA", "MSFT"), ("10-Q", "10-K")))
        self.assertEqual(scope, Scope(("NVDA", "MSFT"), ("10-K", "10-Q")))
        self.assertEqual(request["scope_requested"],
                         {"tickers": ["MSFT", "NVDA", "MSFT"], "forms": ["10-Q", "10-K"]})
        self.assertIsNone(request["scope_note"])
