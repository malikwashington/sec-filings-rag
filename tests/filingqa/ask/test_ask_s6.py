"""AK11 and AK12. Exercise ask through a local provider, a store and a real ledger."""
import hashlib
import inspect
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from filingqa import canonical, record, store, tools
from tests.filingqa.ask import test_ask_wb2 as wb

SETTINGS = {
    **wb.SETTINGS,
    "max_tool_calls": 3,
    "max_result_chars": 12001,
    "ask_mode": "retrieve",
    "provider_extra": {"parallel_tool_calls": False, "reasoning": {"effort": "medium"},
                       "max_output_tokens": 731},
    "retrieve": {"max_calls": 2, "all_words": False},
    "instructions_version": "s6-test",
    "instructions": "Find the filing’s evidence.",
    "reply_schema": {**wb.ask_module.DEFAULT_REPLY_SCHEMA, "description": "Cited answer"},
    "scope_in_input": True,
    "model": "local-model",
}
SEARCH = {
    "mode": "any", "collapse": "none", "keep": "latest", "drop_names": False,
    "read_period": False, "depth": 32, "period_window": 11, "near_share": 0.8, "rrf_k": 9,
}
SERVER = {
    "code_sha256": "a" * 64, "metrics_sha256": "b" * 64, "search": SEARCH,
    "embedder": None, "index_sha256": None, "errors": {},
}
SERVER_PARTS = ("server_code_sha256", "metrics_sha256", "search", "embedder", "index_sha256")
FETCH_REASON = "fetch time was not recorded when this corpus was fetched"


class AskCase(wb.WholeBuildCase):
    def citing_provider(self, *setups, partial=False):
        """Serve one passage per admitted call and cite the last receipt, all in process."""
        digest = store.fingerprint(self.store_path)
        # A pre-S6 ledger can still serve the passage, just as an older server can.
        note = getattr(self.ledger, "note_server_setup", None)

        def respond(request):
            key = request["tools"][0]["headers"]["X-Request-Key"]
            outputs = []
            with closing(store.open_store(self.store_path)) as db:
                for setup in setups:
                    args = {"query": "operating", "tickers": ["NVDA"], "k": 1}
                    call_id, allowance = self.ledger.admit(key, "search_text", args, wb.NOW)
                    if setup is not None and note is not None:
                        note(call_id, setup)
                    served = tools.call(db, wb.SCOPE, "search_text", args, call_id,
                                        max_chars=allowance, settings=tools.SearchSettings(**SEARCH))
                    payload = tools.payload(call_id, "search_text", served)
                    handles = tools.handles(served)
                    self.ledger.record(call_id, "served", payload, handles, digest, wb.NOW)
                    outputs.append({"type": "mcp_call", "status": "completed", "error": None,
                                    "output": payload.decode()})
            reply = wb.claim_reply("The filing says ", handles[0])
            if partial:
                reply["not_found"] = [{"subject": "NVDA", "reason": "period not covered"}]
            return {"output": outputs + wb.successful_response(reply)["output"]}

        return wb.CountingProvider(response=respond)

    def assert_state(self, result, status, outcome, failure):
        self.assertEqual((result["status"], result["outcome"], result["failure"]),
                         (status, outcome, failure))
        self.assertEqual(self.ledger.stored_record(result["submission_id"]), result)

    def expected_setup(self, settings, request, store_sha256, setups):
        from filingqa import provenance
        asker = provenance.asker_parts(settings, request, store_sha256)
        return provenance.setup(asker, setups)

    def assert_fingerprint(self, setup):
        self.assertEqual(setup["errors"], {})
        serialized = canonical({"v": 1, "parts": setup["parts"]})
        self.assertEqual(setup["fingerprint"], hashlib.sha256(serialized).hexdigest())

    def assert_build_arguments(self, build, expected):
        self.assertTrue(build.call_args_list)
        for call in build.call_args_list:
            self.assertIn("setup", call.kwargs)
            self.assertIn("fetch_times", call.kwargs)
            self.assertEqual(call.kwargs["setup"], expected)
            self.assertIsNone(call.kwargs["fetch_times"])

    def ask_with_build_arguments(self, provider, **kwargs):
        build = mock.Mock(wraps=record.build_record)
        with self.patched(record, "build_record", build):
            result = self.run_ask(provider, **kwargs)
        self.assertIsInstance(result.get("provenance"), dict, (result["status"], result["failure"]))
        self.assert_build_arguments(build, result["provenance"]["setup"])
        return result


class SetupTests(AskCase):
    def test_full_setup_uses_the_request_and_the_closed_questions_calls(self):
        provider = self.citing_provider(SERVER, SERVER)
        events = mock.Mock()
        build_request = wb.ask_module.build_request

        def build(*args, **kwargs):
            request = build_request(*args, **kwargs)
            request["instructions"] += " Use the cited passage."
            request["model"] = "model-in-sent-request"
            fmt = request["text"]["format"]
            fmt["schema"] = dict(fmt["schema"], description="Schema actually sent")
            return request

        with (self.patched(wb.ask_module, "build_request", build),
              mock.patch.object(self.ledger, "close", wraps=self.ledger.close) as close,
              mock.patch.object(self.ledger, "server_setups", wraps=self.ledger.server_setups) as read):
            events.attach_mock(close, "close")
            events.attach_mock(read, "read")
            result = self.ask_with_build_arguments(provider, settings=SETTINGS)
        self.assert_state(result, "ok", "answered", None)
        question_id = result["question_id"]
        names = [call[0] for call in events.mock_calls]
        self.assertLess(names.index("close"), names.index("read"))
        for call in read.call_args_list:
            bound = inspect.signature(self.ledger.server_setups).bind(*call.args, **call.kwargs)
            self.assertEqual(bound.arguments["question_id"], question_id)
        sent, = provider.requests
        expected = self.expected_setup(SETTINGS, sent, result["store_sha256"], [SERVER, SERVER])
        actual = result["provenance"]["setup"]
        self.assertEqual(actual, expected)
        self.assertEqual(actual["parts"]["model"], sent["model"])
        self.assertEqual(actual["parts"]["instructions_sha256"],
                         hashlib.sha256(sent["instructions"].encode()).hexdigest())
        self.assertEqual(actual["parts"]["reply_schema_sha256"],
                         hashlib.sha256(canonical(sent["text"]["format"]["schema"])).hexdigest())
        self.assert_fingerprint(actual)
        self.assertNotIn("k", actual["parts"])
        self.assertEqual([entry["arguments"]["k"] for entry in result["ledger"]], [1, 1])

    def test_fields_missing_from_the_sent_request_stay_missing(self):
        build_request = wb.ask_module.build_request
        for field, part in (("model", "model"), ("schema", "reply_schema_sha256"),
                            ("instructions", "instructions_sha256")):
            with self.subTest(field=field):
                def omit_field(*args, **kwargs):
                    request = build_request(*args, **kwargs)
                    parent = request["text"]["format"] if field == "schema" else request
                    del parent[field]
                    return request

                provider = self.citing_provider(SERVER)
                with self.patched(wb.ask_module, "build_request", omit_field):
                    result = self.ask_with_build_arguments(provider, settings=SETTINGS, submission_id=field)
                self.assert_state(result, "ok", "answered", None)
                setup = result["provenance"]["setup"]
                sent, = provider.requests
                self.assertEqual(setup, self.expected_setup(SETTINGS, sent, result["store_sha256"], [SERVER]))
                self.assertIsNone(setup["parts"][part])
                self.assertEqual(set(setup["errors"]), {part})
                reason = setup["errors"][part]
                self.assertTrue(reason.strip())
                self.assertNotEqual(reason, "no request was built")
                if field == "model":
                    self.assertEqual(reason, "no model in the request")
                self.assertIsNone(setup["fingerprint"])

    def test_disagreeing_call_still_answers(self):
        notes = [SERVER, dict(SERVER, metrics_sha256="c" * 64)]
        provider = self.citing_provider(*notes)
        result = self.ask_with_build_arguments(provider, settings=SETTINGS)
        self.assert_state(result, "ok", "answered", None)
        setup = result["provenance"]["setup"]
        self.assertEqual(setup, self.expected_setup(SETTINGS, provider.requests[0], result["store_sha256"], notes))
        self.assertEqual(setup["parts"]["server_code_sha256"], SERVER["code_sha256"])
        self.assertEqual(setup["parts"]["search"], SEARCH)
        self.assertEqual(setup["errors"], {"metrics_sha256": "tool calls disagree"})
        self.assertIsNone(setup["parts"]["metrics_sha256"])
        self.assertIsNone(setup["fingerprint"])

    def test_a_call_without_a_note_makes_every_server_part_unknown(self):
        for name, notes in (("all-unnoted", [None]), ("mixed", [SERVER, None])):
            with self.subTest(name=name):
                result = self.ask_with_build_arguments(self.citing_provider(*notes), settings=SETTINGS,
                                                       submission_id=name)
                self.assert_state(result, "ok", "answered", None)
                self.assertEqual(len(result["ledger"]), len(notes))
                setup = result["provenance"]["setup"]
                self.assertEqual(setup["errors"], dict.fromkeys(SERVER_PARTS, "a tool call carried no server setup"))
                for part in SERVER_PARTS:
                    self.assertIsNone(setup["parts"][part], part)
                self.assertIsNone(setup["fingerprint"])

    def test_first_server_error_in_call_order_is_kept(self):
        reasons = ("metrics file unreadable", "metrics digest unavailable")
        for first, second in (reasons, reasons[::-1]):
            with self.subTest(first=first):
                notes = [dict(SERVER, metrics_sha256=None, errors={"metrics_sha256": why})
                         for why in (first, second)]
                result = self.ask_with_build_arguments(self.citing_provider(*notes), settings=SETTINGS,
                                                       submission_id=first)
                self.assert_state(result, "ok", "answered", None)
                setup = result["provenance"]["setup"]
                self.assertEqual(setup["errors"], {"metrics_sha256": first})
                self.assertIsNone(setup["parts"]["metrics_sha256"])
                self.assertIsNone(setup["fingerprint"])

    def test_store_replaced_during_question_keeps_original_fingerprint(self):
        original = store.fingerprint(self.store_path)
        other = wb.build_store(self.root / "b", prose_text=wb.PROSE_B)
        self.assertNotEqual(original, store.fingerprint(other))

        def replace_store(request):
            other.replace(self.store_path)
            return wb.successful_response()

        result = self.ask_with_build_arguments(wb.CountingProvider(response=replace_store), settings=SETTINGS)
        self.assert_state(result, "failed", None, "store_mismatch")
        self.assertEqual(result["store_sha256"], original)
        self.assertEqual(result["provenance"]["setup"]["parts"]["store_sha256"], original)

    def test_failed_initial_store_fingerprint_stays_unknown(self):
        def unavailable(path):
            raise OSError("store unavailable")

        result = self.ask_with_build_arguments(wb.CountingProvider(), settings=dict(SETTINGS, fingerprint=unavailable))
        self.assert_state(result, "failed", None, "store_unavailable")
        self.assertIsNone(result["store_sha256"])
        setup = result["provenance"]["setup"]
        self.assertIsNone(setup["parts"]["store_sha256"])
        self.assertEqual(setup["errors"]["store_sha256"], "the store could not be fingerprinted")
        self.assertIsNone(setup["fingerprint"])

    def test_missing_setting_and_explicit_null(self):
        for given in (False, True):
            with self.subTest(given=given):
                settings = dict(SETTINGS, ask_mode="script", retrieve=None)
                if given:
                    settings["provider_extra"] = None
                else:
                    del settings["provider_extra"]
                result = self.ask_with_build_arguments(self.citing_provider(SERVER), settings=settings,
                                                       submission_id=f"provider-extra-{given}")
                self.assert_state(result, "ok", "answered", None)
                setup = result["provenance"]["setup"]
                self.assertIsNone(setup["parts"]["provider_extra"])
                self.assertEqual(setup["errors"], {} if given else {"provider_extra": "not given to ask"})
                if given:
                    self.assert_fingerprint(setup)
                else:
                    self.assertIsNone(setup["fingerprint"])

    def test_failure_before_request(self):
        from filingqa import provenance
        parts = mock.Mock(wraps=provenance.asker_parts)
        provider = wb.CountingProvider()
        build = mock.Mock(wraps=record.build_record)
        with (mock.patch.object(self.ledger, "open_question", side_effect=RuntimeError("open")),
              self.patched(provenance, "asker_parts", parts),
              self.patched(record, "build_record", build)):
            result = self.run_ask(provider, settings=SETTINGS)
        self.assert_state(result, "failed", None, "internal_error")
        self.assertEqual(provider.calls, 0)
        self.assertTrue(parts.called)
        for call in parts.call_args_list:
            bound = inspect.signature(provenance.asker_parts).bind(*call.args, **call.kwargs)
            self.assertIsNone(bound.arguments["request"])
        setup = result["provenance"]["setup"]
        self.assertEqual(setup, self.expected_setup(SETTINGS, None, result["store_sha256"], []))
        for name in ("instructions_sha256", "reply_schema_sha256", "model"):
            self.assertEqual(setup["errors"][name], "no request was built")
            self.assertIsNone(setup["parts"][name])
        self.assertIsNone(setup["fingerprint"])
        self.assert_build_arguments(build, setup)

    def test_unreadable_ledger_preserves_each_question_result(self):
        for case, provider, state in (
            ("cited", self.citing_provider(SERVER), ("ok", "answered", None)),
            ("partial", self.citing_provider(SERVER, partial=True), ("ok", "partial", None)),
            ("empty", wb.CountingProvider(), ("ok", "not_found", None)),
            ("failed", wb.CountingProvider(error=RuntimeError("provider")),
             ("failed", None, "provider_error")),
        ):
            with self.subTest(case=case), mock.patch.object(
                self.ledger, "server_setups", create=True, side_effect=OSError("ledger"),
            ):
                result = self.ask_with_build_arguments(provider, submission_id=case, settings=SETTINGS)
                self.assert_state(result, *state)
                setup = result["provenance"]["setup"]
                self.assertEqual(setup, self.expected_setup(SETTINGS, provider.requests[0], result["store_sha256"], None))
                self.assertEqual(setup["errors"], dict.fromkeys(SERVER_PARTS, "the ledger could not be read"))
                for name in SERVER_PARTS:
                    self.assertIsNone(setup["parts"][name])
                self.assertIsNone(setup["fingerprint"])

    def test_corrupt_stored_setup_still_answers(self):
        with closing(sqlite3.connect(self.ledger_path)) as db:
            self.assertIn("server_setup", [row[1] for row in db.execute("PRAGMA table_info(calls)")])
        provider = self.citing_provider(SERVER)
        serve = provider.response

        def serve_then_corrupt(request):
            response = serve(request)
            with closing(sqlite3.connect(self.ledger_path)) as db, db:
                db.execute("UPDATE calls SET server_setup = ?", ("{broken",))
            return response

        provider.response = serve_then_corrupt
        result = self.ask_with_build_arguments(provider, settings=SETTINGS)
        self.assert_state(result, "ok", "answered", None)
        setup = result["provenance"]["setup"]
        self.assertEqual(setup["errors"], dict.fromkeys(SERVER_PARTS, "the ledger could not be read"))
        for part in SERVER_PARTS:
            self.assertIsNone(setup["parts"][part], part)
        self.assertIsNone(setup["fingerprint"])

    def test_setup_helper_exception_still_finishes_the_question(self):
        from filingqa import provenance
        for name in ("asker_parts", "setup"):
            with self.subTest(name=name):
                broken = mock.Mock(side_effect=RuntimeError(name))
                with self.patched(provenance, name, broken):
                    result = self.ask_with_build_arguments(self.citing_provider(SERVER), settings=SETTINGS,
                                                           submission_id=name)
                self.assertTrue(broken.called)
                self.assert_state(result, "ok", "answered", None)
                setup = result["provenance"]["setup"]
                self.assertTrue(setup["errors"])
                for reason in setup["errors"].values():
                    self.assertIsInstance(reason, str)
                    self.assertTrue(reason.strip())
                    self.assertNotEqual(reason, "not given to build_record")
                self.assertIsNone(setup["fingerprint"])

    def test_fetch_time_is_unrecorded_with_or_without_a_side_file(self):
        side_file = Path(str(self.store_path) + ".fetch-times.json")
        with closing(store.open_store(self.store_path)) as db:
            url, digest, extraction = db.execute(
                "SELECT sec_url, page_sha256, extraction_sha256 FROM filing WHERE accession = ?", (wb.ACC1,)
            ).fetchone()
        for present in (False, True):
            with self.subTest(present=present):
                if present:
                    side_file.write_text(json.dumps({
                        "v": 1, "basis": "raw file modified time", "filings": {
                            wb.ACC1: {"fetched_at": "2026-11-22T12:30:58Z", "document_sha256": digest},
                        },
                    }), encoding="utf-8")
                result = self.ask_with_build_arguments(self.citing_provider(SERVER), settings=SETTINGS,
                                                       submission_id=f"side-file-{present}")
                self.assert_state(result, "ok", "answered", None)
                source, = result["provenance"]["sources"]
                self.assertEqual(source, {
                    "accession": wb.ACC1, "sec_url": url, "document_sha256": digest,
                    "document_canonical_sha256": None,
                    "extraction_sha256": extraction, "fetched_at": None, "fetched_at_basis": None,
                    "errors": {"fetched_at": FETCH_REASON, "document_canonical_sha256": "no source digests file beside the store"},
                })


class BuildRecordTests(AskCase):
    def test_partial_not_found_and_provider_error_forward_both_keywords(self):
        for name, provider, state in (
            ("partial", self.citing_provider(SERVER, partial=True), ("ok", "partial", None)),
            ("not-found", wb.CountingProvider(), ("ok", "not_found", None)),
            ("provider-error", wb.CountingProvider(error=RuntimeError("provider")),
             ("failed", None, "provider_error")),
        ):
            with self.subTest(name=name):
                result = self.ask_with_build_arguments(provider, settings=SETTINGS, submission_id=name)
                self.assert_state(result, *state)
                setup = result["provenance"]["setup"]
                if name == "partial":
                    self.assert_fingerprint(setup)
                else:
                    self.assertEqual(setup["errors"], dict.fromkeys(SERVER_PARTS, "no tool call was made"))
                    for part in SERVER_PARTS:
                        self.assertIsNone(setup["parts"][part], part)
                    self.assertIsNone(setup["fingerprint"])

    def test_each_persistence_rebuild_gets_both_keywords(self):
        for target in ("file", "ledger"):
            with self.subTest(target=target):
                build = mock.Mock(wraps=record.build_record)
                provider = self.citing_provider(SERVER)
                if target == "file":
                    fault = self.patched(record, "write_record", self.recording_write(fails=True))
                else:
                    fault = mock.patch.object(self.ledger, "store_record", wb.failing_first(self.ledger.store_record, 1))
                with self.patched(record, "build_record", build), fault:
                    result = self.run_ask(provider, submission_id=target, settings=SETTINGS)
                self.assert_state(result, "failed", None, "internal_error")
                self.assertEqual(build.call_count, 2)
                expected = self.expected_setup(SETTINGS, provider.requests[0], result["store_sha256"], [SERVER])
                self.assertEqual(result["provenance"]["setup"], expected)
                self.assert_build_arguments(build, expected)


class MinimalRecordTests(AskCase):
    def assert_minimal(self, result):
        self.assert_state(result, "failed", None, "internal_error")
        self.assertEqual(len(result), 24)
        self.assertEqual(set(result), wb.RECORD_KEYS | {"unavailable", "provenance"})
        self.assertIsNone(result["provenance"])
        self.assertEqual(result["unavailable"], [])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_no_build_succeeds(self):
        build = mock.Mock(side_effect=RuntimeError("build"))
        provider = wb.CountingProvider()
        with self.patched(record, "build_record", build):
            result = self.run_ask(provider, settings=SETTINGS)
        self.assert_minimal(result)
        self.assertEqual(build.call_count, 2)
        self.assert_build_arguments(build, self.expected_setup(SETTINGS, provider.requests[0], result["store_sha256"], []))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_twice_failed_store_discards_earlier_provenance(self):
        save = wb.failing_first(self.ledger.store_record, 2)
        build = mock.Mock(wraps=record.build_record)
        with mock.patch.object(self.ledger, "store_record", save), self.patched(record, "build_record", build):
            result = self.run_ask(self.citing_provider(SERVER), settings=SETTINGS)
        first, rebuilt, minimal = save.attempts
        self.assertEqual((first["status"], first["outcome"], first["failure"]), ("ok", "answered", None))
        self.assert_fingerprint(first["provenance"]["setup"])
        self.assert_fingerprint(rebuilt["provenance"]["setup"])
        self.assert_build_arguments(build, first["provenance"]["setup"])
        self.assertEqual(minimal, result)
        self.assert_minimal(result)
