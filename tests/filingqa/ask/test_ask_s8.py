"""AK13. Observe the provider input, the opened ledger scope and every record build."""
import unittest
import copy
import inspect
from contextlib import nullcontext
from importlib.util import find_spec
from unittest import mock

from filingqa import canonical, record, store
from filingqa.tools import Scope
from tests.filingqa.ask import test_ask_s6 as s6
from tests.filingqa.ask import test_ask_wb2 as wb


QUESTION = "Compare NVIDIA, Google and Tesla.\nWhat changed?"
MARKET = Scope((), ("10-Q", "10-K"))
NARROWED = Scope(("YUM", "CMG"), MARKET.forms)
RESOLUTION = {
    "v": 1,
    "companies": [
        {"ticker": "NVDA", "name": "NVIDIA Corporation", "how": "name", "text": "NVIDIA"},
        {"ticker": "GOOGL", "name": "Alphabet Inc.", "how": "alias", "text": "Google"},
    ],
    "sectors": [],
    "not_in_corpus": [{"ticker": "TSLA", "name": "Tesla, Inc.", "text": "Tesla"}],
    "table_sha256": "d" * 64,
}
UNRESOLVED = {"v": 1, "error": "the question could not be resolved"}
MINIMAL_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance",
}


class AskCase(s6.AskCase):
    def setUp(self):
        super().setUp()
        self.resolve = mock.Mock(spec=lambda table, question: None, return_value=copy.deepcopy(RESOLUTION))
        if find_spec("filingqa.companies") is None:
            # A pre-CO1 checkout can still exercise ask's existing input and minimal-record paths.
            self.table = object()
            return
        from filingqa import companies
        entries = tuple(
            {"cik": cik, "name": name, "tickers": [ticker], "ticker_aliases": [ticker],
             "names": [short], "former_names": [], "sic": sic, "sic_label": label,
             "sector": sector, "sub_industry": industry}
            for cik, ticker, name, short, sic, label, sector, industry in (
                (1045810, "NVDA", "NVIDIA Corporation", "nvidia", "3674", "Semiconductors",
                 "Information Technology", "Semiconductors"),
                (1318605, "TSLA", "Tesla, Inc.", "tesla", "3711", "Motor Vehicles",
                 "Consumer Discretionary", "Automobile Manufacturers"),
                (1652044, "GOOGL", "Alphabet Inc.", "alphabet", "7370", "Computer Services",
                 "Communication Services", "Interactive Media & Services"),
            )
        )
        self.table = companies.Table(
            companies=entries, stored=frozenset({"NVDA", "GOOGL"}), sha256=RESOLUTION["table_sha256"],
            aliases={"v": 1, "names": {"google": "GOOGL"}, "common_words": [], "ticker_words": [],
                     "sectors": {}},
        )
        if hasattr(companies, "resolve"):
            self.enterContext(self.patched(companies, "resolve", self.resolve))
        else:
            self.enterContext(mock.patch.object(companies, "resolve", self.resolve, create=True))

    def market_ask(self, provider, *, submission_id="market", scope=MARKET, **settings):
        return self.run_ask(provider, question=QUESTION, scope=scope, submission_id=submission_id,
                            settings={**wb.SETTINGS, "companies": self.table, **settings})

    def assert_builds(self, build, expected):
        self.assertTrue(build.called)
        for call in build.call_args_list:
            self.assertIn("resolution", tuple(call.kwargs))
            self.assertEqual(canonical(call.kwargs["resolution"]), canonical(expected))


class OpenQuestionTests(AskCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_empty_scope_and_per_call(self):
        for mode, given, expected in (
            ("loop", {}, 6000),
            ("workflow", {}, 6000),
            ("workflow", {"per_call": 32000}, 32000),
            ("loop", {"per_call": 7319}, 7319),
            ("workflow", {"per_call": 7319}, 7319),
        ):
            with self.subTest(mode=mode, expected=expected):
                provider = wb.CountingProvider()
                opening = self.ledger.open_question
                with mock.patch.object(self.ledger, "open_question", wraps=opening) as opened:
                    result = self.market_ask(provider, submission_id=f"{mode}-{expected}", ask_mode=mode,
                                             max_result_chars=600000, **given)
                self.assert_state(result, "ok", "not_found", None)
                opened.assert_called_once()
                args, kwargs = opened.call_args
                bound = inspect.signature(opening).bind(*args, **kwargs)
                self.assertEqual(bound.arguments["scope"], MARKET)
                self.assertEqual(self.ledger.scope_of(self.request_key(provider)), MARKET)
                self.assertEqual(result["scope"], {"tickers": [], "forms": ["10-Q", "10-K"]})
                self.assertIn("per_call", tuple(bound.arguments))
                self.assertEqual(bound.arguments["per_call"], expected)

    def test_configured_cap_with_no_table_or_with_explicit_tickers(self):
        for label, scope, table_settings in (
            ("absent", MARKET, {}), ("null", MARKET, {"companies": None}),
            ("narrowed", NARROWED, {"companies": self.table}),
        ):
            with self.subTest(label=label):
                provider = wb.CountingProvider()
                opening = self.ledger.open_question
                with mock.patch.object(self.ledger, "open_question", wraps=opening) as opened:
                    result = self.run_ask(provider, submission_id=label, scope=scope, settings={
                        **wb.SETTINGS, **table_settings, "ask_mode": "workflow",
                        "per_call": 32000, "max_result_chars": 600000,
                    })
                self.assert_state(result, "ok", "not_found", None)
                opened.assert_called_once()
                args, kwargs = opened.call_args
                bound = inspect.signature(opening).bind(*args, **kwargs)
                self.assertEqual(bound.arguments.get("per_call"), 32000)


class ScopeLineTests(AskCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_named_companies_in_workflow_and_loop(self):
        for mode, line in (
            ("workflow", "Companies in scope: NVDA (NVIDIA Corporation), GOOGL (Alphabet Inc.) "
                         "(chosen by the workflow from the question)."),
            ("loop", "Companies in scope: every company in the corpus; named in the question: "
                     "NVDA (NVIDIA Corporation), GOOGL (Alphabet Inc.)."),
        ):
            with self.subTest(mode=mode):
                provider = wb.CountingProvider()
                result = self.market_ask(provider, submission_id=mode, ask_mode=mode, scope_in_input=True)
                self.assertEqual(provider.calls, 1)
                self.assertEqual(provider.requests[0]["input"],
                                 QUESTION + "\n\n" + line + "\nForms in scope: 10-Q, 10-K.")
                self.assertEqual(result["question"], QUESTION)
                self.assertEqual(result["provider_calls"], 1)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_explicit_tickers_keep_the_s3_input(self):
        """DELIBERATE PIN. A resolved name cannot replace an explicit narrowing."""
        for mode in ("workflow", "loop"):
            with self.subTest(mode=mode):
                provider = wb.CountingProvider()
                self.market_ask(provider, submission_id=mode, scope=NARROWED,
                                ask_mode=mode, scope_in_input=True)
                self.assertEqual(self.ledger.scope_of(self.request_key(provider)), NARROWED)
                self.assertEqual(provider.requests[0]["input"],
                                 QUESTION + "\n\nCompanies in scope: YUM, CMG.\nForms in scope: 10-Q, 10-K.")

    def test_only_boolean_true_appends_market_scope(self):
        """DELIBERATE PIN. With market scope the S3 opt-in is still boolean True."""
        for mode in ("workflow", "loop"):
            for index, flags in enumerate(({}, {"scope_in_input": False}, {"scope_in_input": 1})):
                with self.subTest(mode=mode, flags=flags):
                    provider = wb.CountingProvider()
                    self.market_ask(provider, submission_id=f"{mode}-{index}", ask_mode=mode, **flags)
                    self.assertEqual(provider.requests[0]["input"], QUESTION)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_scope_line_without_resolved_names(self):
        # Design question 1. C1 specifies the framing; this is our reading of the fallback text.
        self.resolve.return_value = {**RESOLUTION, "companies": [], "not_in_corpus": []}
        question = "What changed in the market?"
        for mode in ("workflow", "loop"):
            for case, tables in (("empty", {"companies": self.table}), ("error", {"companies": self.table}),
                                 ("absent", {}), ("null", {"companies": None})):
                with self.subTest(mode=mode, case=case):
                    self.resolve.side_effect = RuntimeError("resolver unavailable") if case == "error" else None
                    provider = wb.CountingProvider()
                    self.run_ask(provider, question=question, submission_id=f"{mode}-{case}", scope=MARKET,
                                 settings={**wb.SETTINGS, "ask_mode": mode, "scope_in_input": True, **tables})
                    self.assertEqual(provider.calls, 1)
                    self.assertEqual(provider.requests[0]["input"], question +
                                     "\n\nCompanies in scope: every company in the corpus.\nForms in scope: 10-Q, 10-K.")


class ResolutionTests(AskCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_resolve_once_per_new_question(self):
        provider = wb.CountingProvider()
        settings = {**wb.SETTINGS, "companies": self.table, "ask_mode": "workflow", "scope_in_input": True}
        next_question = "What did Google report?"
        google = {**RESOLUTION, "companies": [RESOLUTION["companies"][1]], "not_in_corpus": []}
        self.resolve.side_effect = [copy.deepcopy(RESOLUTION), copy.deepcopy(google)]
        build = mock.Mock(wraps=record.build_record)
        with self.patched(record, "build_record", build):
            first = self.run_ask(provider, question=QUESTION, scope=MARKET, settings=settings)
            self.assertEqual(self.run_ask(provider, question=QUESTION, scope=MARKET, settings=settings), first)
            self.resolve.assert_called_once_with(self.table, QUESTION)
            self.assert_builds(build, RESOLUTION)
            build.reset_mock()
            second = self.run_ask(provider, submission_id="next", question=next_question,
                                  scope=MARKET, settings=settings)
        self.assert_state(second, "ok", "not_found", None)
        self.assertEqual(self.resolve.call_count, 2)
        self.resolve.assert_called_with(self.table, next_question)
        self.assert_builds(build, google)
        self.assertEqual(provider.calls, 2)
        self.assertEqual(provider.requests[1]["input"], next_question +
                         "\n\nCompanies in scope: GOOGL (Alphabet Inc.) (chosen by the workflow from the question)."
                         "\nForms in scope: 10-Q, 10-K.")

    def test_sector_only_resolution_reaches_the_record_builder(self):
        question = "What changed for semiconductors?"
        sector = {**RESOLUTION, "companies": [], "not_in_corpus": [],
                  "sectors": [{"label": "Semiconductors", "text": "semiconductors", "tickers": ["NVDA"]}]}
        self.resolve.return_value = copy.deepcopy(sector)
        build = mock.Mock(wraps=record.build_record)
        with self.patched(record, "build_record", build):
            result = self.run_ask(wb.CountingProvider(), question=question, scope=MARKET,
                                  settings={**wb.SETTINGS, "companies": self.table, "ask_mode": "workflow"})
        self.assert_state(result, "ok", "not_found", None)
        self.resolve.assert_called_once_with(self.table, question)
        self.assert_builds(build, sector)

    def test_resolution_preserves_each_final_state(self):
        for error_type in (None, LookupError, RuntimeError):
            for outcome, provider, status, failure in (
                ("answered", self.citing_provider(s6.SERVER), "ok", None),
                ("partial", self.citing_provider(s6.SERVER, partial=True), "ok", None),
                ("not_found", wb.CountingProvider(), "ok", None),
                (None, wb.CountingProvider(error=RuntimeError("provider")), "failed", "provider_error"),
            ):
                with self.subTest(error_type=error_type, outcome=outcome):
                    self.resolve.reset_mock()
                    self.resolve.side_effect = error_type("private detail") if error_type else None
                    build = mock.Mock(wraps=record.build_record)
                    with self.patched(record, "build_record", build):
                        result = self.market_ask(provider, submission_id=f"{error_type}-{outcome}",
                                                 scope_in_input=True, ask_mode="workflow")
                    self.assert_state(result, status, outcome, failure)
                    self.assertEqual(provider.calls, 1)
                    self.assertEqual(result["provider_calls"], 1)
                    self.resolve.assert_called_once_with(self.table, QUESTION)
                    self.assert_builds(build, UNRESOLVED if error_type else RESOLUTION)

    def test_reply_and_budget_failures_forward_resolution(self):
        digest = store.fingerprint(self.store_path)

        def spend(request):
            self.add_entry(request, digest)
            self.spend_budget(request)
            return wb.successful_response()

        for failure, response in (("schema_mismatch", wb.response_with_text("unparseable")),
                                  ("budget_spent", spend)):
            with self.subTest(failure=failure):
                build = mock.Mock(wraps=record.build_record)
                with self.patched(record, "build_record", build):
                    result = self.market_ask(wb.CountingProvider(response=response), submission_id=failure,
                                             ask_mode="workflow", max_tool_calls=1)
                self.assert_state(result, "failed", None, failure)
                self.assert_builds(build, RESOLUTION)

    def test_no_table_passes_none_without_resolving(self):
        for label, mode, settings in (("absent", "workflow", {}), ("null", "loop", {"companies": None})):
            with self.subTest(label=label):
                build = mock.Mock(wraps=record.build_record)
                with self.patched(record, "build_record", build):
                    result = self.run_ask(wb.CountingProvider(), submission_id=label, scope=MARKET,
                                          settings={**wb.SETTINGS, "ask_mode": mode, "scope_in_input": True,
                                                    **settings})
                self.assert_state(result, "ok", "not_found", None)
                self.resolve.assert_not_called()
                self.assert_builds(build, None)

    def test_open_failure_still_forwards_resolution(self):
        build = mock.Mock(wraps=record.build_record)
        provider = wb.CountingProvider()
        with (self.patched(record, "build_record", build),
              mock.patch.object(self.ledger, "open_question", side_effect=OSError("ledger"))):
            result = self.market_ask(provider, scope=wb.SCOPE, ask_mode="loop")
        self.assert_state(result, "failed", None, "internal_error")
        self.assertEqual(provider.calls, 0)
        self.resolve.assert_called_once_with(self.table, QUESTION)
        self.assert_builds(build, RESOLUTION)

    def test_rebuilds_reuse_the_first_resolution(self):
        for fault, table, expected in (
            ("build", self.table, RESOLUTION),
            ("file", self.table, RESOLUTION),
            ("ledger", self.table, UNRESOLVED),
            ("ledger", None, None),
        ):
            with self.subTest(fault=fault, table=table):
                self.resolve.reset_mock()
                self.resolve.side_effect = LookupError("lookup failed") if expected == UNRESOLVED else None
                build = mock.Mock(wraps=record.build_record)
                if fault == "build":
                    # Let the recovery call reach the real record builder.
                    build.side_effect = [RuntimeError("first build"), mock.DEFAULT]
                with self.patched(record, "build_record", build), self._persistence_fault(fault):
                    result = self.market_ask(wb.CountingProvider(), submission_id=f"{fault}-{table is None}",
                                             scope=wb.SCOPE, ask_mode="loop", companies=table)
                self.assert_state(result, "failed", None, "internal_error")
                self.assertGreaterEqual(build.call_count, 2)
                if table is None:
                    self.resolve.assert_not_called()
                else:
                    self.resolve.assert_called_once_with(table, QUESTION)
                self.assert_builds(build, expected)

    def _persistence_fault(self, fault):
        if fault == "file":
            return self.patched(record, "write_record", self.recording_write(fails=True))
        if fault == "ledger":
            return mock.patch.object(self.ledger, "store_record", wb.failing_first(self.ledger.store_record, 1))
        return nullcontext()


class MinimalRecordTests(AskCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_minimal_record_omits_resolution(self):
        """DELIBERATE PIN. Even with a table the minimal stored record has no resolution."""
        provider = wb.CountingProvider(error=RuntimeError("provider"))
        build = mock.Mock(side_effect=RuntimeError("cannot build"))
        with self.patched(record, "build_record", build):
            result = self.market_ask(provider, ask_mode="workflow")
        self.assertTrue(build.called)
        self.assert_state(result, "failed", None, "provider_error")
        self.assertIsNone(result["provenance"])
        self.assertEqual(set(result), MINIMAL_KEYS)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_minimal_after_two_store_failures_discards_full_record_fields(self):
        """DELIBERATE PIN. Both full records existed before the ledger accepted the minimal record."""
        real_build = record.build_record

        def full_build(*args, **kwargs):
            # Model C6's full-record fields even on a build that predates RD12 and RD14.
            return {**real_build(*args, **kwargs), "resolution": RESOLUTION, "workflow": {"v": 1}}

        save = wb.failing_first(self.ledger.store_record, 2)
        with (self.patched(record, "build_record", full_build),
              mock.patch.object(self.ledger, "store_record", save)):
            result = self.market_ask(wb.CountingProvider(), ask_mode="workflow")
        first, rebuilt, minimal = save.attempts
        self.assertEqual((first["status"], rebuilt["failure"]), ("ok", "internal_error"))
        self.assert_state(result, "failed", None, "internal_error")
        self.assertEqual(minimal, result)
        self.assertEqual(set(result), MINIMAL_KEYS)
        self.assertIsNone(result["provenance"])
