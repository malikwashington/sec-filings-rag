"""CN7. Each new question takes one source-digest snapshot for its setup and records."""
import hashlib
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from unittest import mock

from filingqa import canonical, provenance, record, search, store, tools
from tests.filingqa.ask import test_ask_s6 as s6
from tests.filingqa.ask import test_ask_wb2 as wb
from tests.support.s1 import ACC2, make_corpus, make_filing


UNREADABLE = "the source digests file could not be read"
ABSENT = "no source digests file beside the store"
OTHER_STORE = "the source digests file was built for another store"


class AskDigestCase(s6.AskCase):
    def served_digests(self):
        with closing(store.open_store(self.store_path)) as db:
            return dict(db.execute("SELECT accession, page_sha256 FROM filing"))

    def write_side_file(self, edition="first", store_sha256=None):
        filings = {}
        for accession, served in self.served_digests().items():
            document = f"<html><body>{accession} {edition}</body></html>".encode()
            filings[accession] = {
                "canonical_sha256": hashlib.sha256(document).hexdigest(), "bytes": len(document),
                "tag_removed": True, "document_sha256": served,
            }
        data = canonical({
            "v": 1, "rule": 1, "store_sha256": store_sha256 or store.fingerprint(self.store_path),
            "filings": filings,
        })
        Path(f"{self.store_path}.source-digests.json").write_bytes(data)
        return filings, hashlib.sha256(data).hexdigest()

    @contextmanager
    def watch_consumers(self):
        parts = mock.Mock(wraps=provenance.asker_parts)
        build = mock.Mock(wraps=record.build_record)
        with self.patched(provenance, "asker_parts", parts), self.patched(record, "build_record", build):
            yield parts, build

    def assert_forwarded(self, snapshot, *consumers):
        for consumer in consumers:
            self.assertTrue(consumer.called)
            for call in consumer.call_args_list:
                self.assertIn("source_digests", call.kwargs)
                self.assertIs(call.kwargs["source_digests"], snapshot)


class DigestWiringTests(AskDigestCase):
    def test_read_once_after_initial_fingerprint(self):
        from filingqa import source_digest

        for unavailable in (False, True):
            with self.subTest(unavailable=unavailable):
                events = []
                expected = None if unavailable else "a" * 64

                def fingerprint(path):
                    events.append("fingerprint")
                    if unavailable:
                        raise OSError("injected fingerprint failure")
                    return expected if events.count("fingerprint") == 1 else "b" * 64

                snapshot = {"sha256": None, "filings": None,
                            "reason": "the store could not be fingerprinted" if unavailable else ABSENT}

                def read(store_path, store_sha256):
                    events.append(("read", store_path, store_sha256))
                    return snapshot

                def respond(request):
                    events.append("provider")
                    return wb.successful_response()

                reader = mock.Mock(side_effect=read)
                with (self.patched(source_digest, "read_digests", reader),
                      self.watch_consumers() as (parts, build)):
                    result = self.run_ask(wb.CountingProvider(response=respond), submission_id=str(unavailable),
                                          settings=dict(s6.SETTINGS, fingerprint=fingerprint))
                reader.assert_called_once()
                self.assertEqual(events[:2], ["fingerprint", ("read", self.store_path, expected)])
                self.assert_forwarded(snapshot, parts, build)
                if unavailable:
                    self.assert_state(result, "failed", None, "store_unavailable")
                else:
                    self.assertIn("provider", events)
                    self.assert_state(result, "failed", None, "store_mismatch")

    def test_failure_before_request_forwards_snapshot(self):
        from filingqa import source_digest

        read = mock.Mock(return_value={"sha256": "b" * 64, "filings": {}, "reason": None})
        with (self.patched(source_digest, "read_digests", read),
              mock.patch.object(self.ledger, "open_question", side_effect=RuntimeError("open")),
              self.watch_consumers() as (parts, build)):
            result = self.run_ask(wb.CountingProvider(), settings=s6.SETTINGS)
        self.assert_state(result, "failed", None, "internal_error")
        read.assert_called_once()
        self.assert_forwarded(read.return_value, parts, build)

    def test_every_persistence_rebuild_reuses_snapshot(self):
        from filingqa import source_digest

        for target in ("file", "ledger"):
            with self.subTest(target=target):
                if target == "file":
                    fault = self.patched(record, "write_record", self.recording_write(fails=True))
                else:
                    fault = mock.patch.object(self.ledger, "store_record",
                                              wb.failing_first(self.ledger.store_record, 1))
                read = mock.Mock(return_value={"sha256": "d" * 64, "filings": {}, "reason": None})
                with (self.patched(source_digest, "read_digests", read), fault,
                      self.watch_consumers() as (parts, build)):
                    result = self.run_ask(self.citing_provider(s6.SERVER), settings=s6.SETTINGS,
                                          submission_id=target)
                self.assert_state(result, "failed", None, "internal_error")
                self.assertGreaterEqual(build.call_count, 2)
                read.assert_called_once()
                self.assert_forwarded(read.return_value, parts, build)
                self.assertIsInstance(result["provenance"], dict)
                self.assertEqual(result["provenance"]["setup"]["parts"]["source_digests_sha256"],
                                 read.return_value["sha256"])

    def test_failed_build_retry_reuses_snapshot(self):
        from filingqa import source_digest

        real_build = record.build_record

        def fail_first(*args, **kwargs):
            if build.call_count == 1:
                raise RuntimeError("build")
            return real_build(*args, **kwargs)

        build = mock.Mock(side_effect=fail_first)
        read = mock.Mock(return_value={"sha256": "e" * 64, "filings": {}, "reason": None})
        with (self.patched(source_digest, "read_digests", read),
              self.patched(record, "build_record", build)):
            result = self.run_ask(wb.CountingProvider(), settings=s6.SETTINGS)
        self.assert_state(result, "failed", None, "internal_error")
        self.assertGreaterEqual(build.call_count, 2)
        read.assert_called_once()
        self.assert_forwarded(read.return_value, build)


class DigestRecordTests(AskDigestCase):
    def test_next_question_reads_new_side_file_for_source_and_setup(self):
        def ask(submission):
            result = self.run_ask(self.citing_provider(s6.SERVER), settings=s6.SETTINGS,
                                  submission_id=submission)
            self.assert_state(result, "ok", "answered", None)
            source, = result["provenance"]["sources"]
            self.assertEqual(source["accession"], wb.ACC1)
            setup = result["provenance"]["setup"]
            self.assert_fingerprint(setup)
            return source, setup

        source, before = ask("without-file")
        self.assertIsNone(source["document_canonical_sha256"])
        self.assertEqual(source["errors"]["document_canonical_sha256"], ABSENT)
        self.assertIsNone(before["parts"]["source_digests_sha256"])

        for edition in ("first", "replacement"):
            with self.subTest(edition=edition):
                filings, file_hash = self.write_side_file(edition)
                source, after = ask(edition)
                self.assertEqual(source["document_sha256"], filings[wb.ACC1]["document_sha256"])
                self.assertEqual(source["document_canonical_sha256"], filings[wb.ACC1]["canonical_sha256"])
                self.assertNotIn("document_canonical_sha256", source["errors"])
                self.assertEqual(after["parts"]["source_digests_sha256"], file_hash)
                self.assertNotEqual(after["fingerprint"], before["fingerprint"])
                before = after

    def test_two_cited_accessions_get_their_own_digests(self):
        filings = [make_filing(accession, prose_text=f"The operating costs {change} during the year.")
                   for accession, change in ((wb.ACC1, "rose"), (ACC2, "fell"))]
        corpus = make_corpus(self.root / "two-filings", filings)
        self.store_path = self.root / "two.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, self.store_path, [wb.ACC1, ACC2])
        with closing(sqlite3.connect(self.store_path)) as db, db:
            search.build_passages(db)
        expected, _ = self.write_side_file()
        fingerprint = store.fingerprint(self.store_path)

        def respond(request):
            key = request["tools"][0]["headers"]["X-Request-Key"]
            args = {"query": "operating", "tickers": ["NVDA"], "k": 2}
            call_id, allowance = self.ledger.admit(key, "search_text", args, wb.NOW)
            self.ledger.note_server_setup(call_id, s6.SERVER)
            with closing(store.open_store(self.store_path)) as db:
                served = tools.call(db, wb.SCOPE, "search_text", args, call_id, max_chars=allowance,
                                    settings=tools.SearchSettings(**s6.SEARCH))
            handles = tools.handles(served)
            payload = tools.payload(call_id, "search_text", served)
            self.ledger.record(call_id, "served", payload, handles, fingerprint, wb.NOW)
            reply = {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"text": "The filing says "}, {"ref": handle}]}
                for handle in handles
            ]}], "not_found": []}
            output = {"type": "mcp_call", "status": "completed", "error": None, "output": payload.decode()}
            return {"output": [output, *wb.successful_response(reply)["output"]]}

        result = self.run_ask(wb.CountingProvider(response=respond), settings=s6.SETTINGS)
        self.assert_state(result, "ok", "answered", None)
        sources = {s["accession"]: s for s in result["provenance"]["sources"]}
        self.assertEqual(set(sources), {wb.ACC1, ACC2})
        for accession, entry in expected.items():
            self.assertEqual(sources[accession]["document_canonical_sha256"], entry["canonical_sha256"])
            self.assertEqual(sources[accession]["document_sha256"], entry["document_sha256"])

    def test_side_file_for_another_store_preserves_refusal(self):
        self.write_side_file(store_sha256="f" * 64)
        result = self.run_ask(self.citing_provider(s6.SERVER), settings=s6.SETTINGS)
        self.assert_state(result, "ok", "answered", None)
        setup = result["provenance"]["setup"]
        self.assertIsNone(setup["fingerprint"])
        self.assertIsNone(setup["parts"]["source_digests_sha256"])
        self.assertEqual(setup["errors"], {"source_digests_sha256": OTHER_STORE})
        source, = result["provenance"]["sources"]
        self.assertIsNone(source["document_canonical_sha256"])
        self.assertEqual(source["errors"]["document_canonical_sha256"], OTHER_STORE)
        self.assertEqual(source["document_sha256"], self.served_digests()[wb.ACC1])

    def test_reader_exception_preserves_each_question_result(self):
        from filingqa import source_digest

        served = self.served_digests()[wb.ACC1]
        for name, error, provider, state in (
            ("answered", ValueError, self.citing_provider(s6.SERVER), ("ok", "answered", None)),
            ("partial", KeyError, self.citing_provider(s6.SERVER, partial=True), ("ok", "partial", None)),
            ("empty", OSError, wb.CountingProvider(), ("ok", "not_found", None)),
            ("failed", RuntimeError, wb.CountingProvider(error=RuntimeError("provider")),
             ("failed", None, "provider_error")),
        ):
            with self.subTest(name=name):
                read = mock.Mock(side_effect=error("reader fault"))
                with (self.patched(source_digest, "read_digests", read),
                      self.watch_consumers() as (parts, build)):
                    result = self.run_ask(provider, settings=s6.SETTINGS, submission_id=name)
                self.assert_state(result, *state)
                read.assert_called_once()
                snapshot = build.call_args.kwargs["source_digests"]
                self.assertEqual(snapshot, {"sha256": None, "filings": None, "reason": UNREADABLE})
                self.assert_forwarded(snapshot, parts, build)
                setup = result["provenance"]["setup"]
                self.assertIsNone(setup["fingerprint"])
                self.assertIsNone(setup["parts"]["source_digests_sha256"])
                self.assertEqual(setup["errors"]["source_digests_sha256"], UNREADABLE)
                if name in ("answered", "partial"):
                    source, = result["provenance"]["sources"]
                    self.assertEqual(source["document_sha256"], served)
                    self.assertIsNone(source["document_canonical_sha256"])
                    self.assertEqual(source["errors"]["document_canonical_sha256"], UNREADABLE)

    def test_minimal_record_has_null_provenance_with_side_file(self):
        """DELIBERATE PIN. A question that cannot build a record still stores null provenance."""
        self.write_side_file()
        with self.patched(record, "build_record", mock.Mock(side_effect=RuntimeError("build"))):
            result = self.run_ask(self.citing_provider(s6.SERVER), settings=s6.SETTINGS)
        self.assert_state(result, "failed", None, "internal_error")
        self.assertIsNone(result["provenance"])

    def test_minimal_record_after_persistence_does_not_copy_prior_provenance(self):
        """DELIBERATE PIN. Persist null provenance even after building a cited answer."""
        self.write_side_file()
        real_build = record.build_record
        for scenario, failed_saves in (("two failed saves", 2), ("rebuild after ledger error", 1),
                                       ("rebuild after write error", 0)):
            with self.subTest(scenario=scenario):
                saves = wb.failing_first(self.ledger.store_record, failed_saves)
                write = self.recording_write(fails=scenario == "rebuild after write error")

                def build(*args, **kwargs):
                    if scenario != "two failed saves" and write.records:
                        raise RuntimeError("rebuild failed")
                    return real_build(*args, **kwargs)

                builds = mock.Mock(side_effect=build)
                with (self.patched(record, "build_record", builds),
                      self.patched(record, "write_record", write),
                      mock.patch.object(self.ledger, "store_record", saves)):
                    result = self.run_ask(self.citing_provider(s6.SERVER), settings=s6.SETTINGS,
                                          submission_id=scenario)
                self.assertEqual(write.records[0]["outcome"], "answered")
                self.assertTrue(write.records[0]["provenance"]["sources"])
                self.assertGreaterEqual(builds.call_count, 2)
                self.assertEqual(len(saves.raised), failed_saves)
                self.assert_state(result, "failed", None, "internal_error")
                self.assertIsNone(result["provenance"])

    def test_replay_returns_stored_record_without_another_read(self):
        from filingqa import source_digest

        self.write_side_file()
        provider = self.citing_provider(s6.SERVER)
        read = mock.Mock(wraps=source_digest.read_digests)
        with self.patched(source_digest, "read_digests", read):
            original = self.run_ask(provider, settings=s6.SETTINGS)
            self.assert_state(original, "ok", "answered", None)
            read.assert_called_once()
            Path(f"{self.store_path}.source-digests.json").unlink()
            replay = self.run_ask(provider, settings=s6.SETTINGS)
        self.assertEqual(replay, original)
        read.assert_called_once()
