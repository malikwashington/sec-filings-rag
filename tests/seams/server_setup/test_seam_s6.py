"""The scripted provider talks MCP to the real app, with separate ledger instances."""
import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from filingqa import ask, embed, index, standin, tools
from tests.filingqa.ask.test_ask_wb2 import CountingProvider
from tests.filingqa.cases.test_cases_s4 import in_process_client
from tests.seams.server_setup.test_front_s6 import (
    ARGS, ASK_SETTINGS, NOW, SetupCase, asking_parts, expected_note, expected_setup, server_parts, sha,
)
from tests.support.s1b import A_K1


class ServerSetupRoundTripTests(SetupCase):
    def setUp(self):
        super().setUp()
        with closing(sqlite3.connect(self.store)) as db, db:
            db.execute("UPDATE filing SET page_sha256 = ?, extraction_sha256 = ? WHERE accession = ?",
                       (sha(b"served SEC document"), sha(b"extracted JSON"), A_K1))
            self.filing_row = db.execute(
                "SELECT accession, sec_url, page_sha256, extraction_sha256 FROM filing WHERE accession = ?",
                (A_K1,),
            ).fetchone()

    def check_round_trip(self, settings=None, index_path=None, unmatched=False):
        note = expected_note(settings, index_path)
        app = self.app(settings=settings)
        counts = (1,) if unmatched else (1, 2)
        query = "levy" if index_path is not None else "tariff"
        script = standin.ScriptedProvider({
            "calls": [{"tool": "search_text", "arguments": dict(ARGS, query=query, k=k)} for k in counts],
            "reply": {"sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"text": "The filing says "}, {"ref": "$handle:0:0"}]},
            ]}], "not_found": []},
        })

        def respond(request):
            response = script.create_response(request)
            if unmatched:
                key = request["tools"][0]["headers"]["X-Request-Key"]
                self.writer.admit(key, "search_text", dict(ARGS, k=3), NOW)
            return response

        provider = CountingProvider(response=respond)
        schema = dict(ask.DEFAULT_REPLY_SCHEMA, description="Réponse fondée sur le dépôt.")
        with patch.object(standin, "create_mcp_http_client", side_effect=lambda headers: in_process_client(app, headers)):
            result = self.run_ask(provider, settings=dict(ASK_SETTINGS, reply_schema=schema))

        self.assertEqual((result["status"], result["outcome"]), ("ok", "answered"))
        self.assertEqual([(c["matched"], c["arguments"]["k"]) for c in result["ledger"]],
                         [(True, 1), (False, 3) if unmatched else (True, 2)])
        # A served vector search notes its setup again with what its query embedding used.
        served = ({**note, "embedding": {"provider": "openai", "model": "fake-64", "calls": 1, "tokens": None}}
                  if index_path is not None else note)
        self.assertEqual(self.reader.server_setups(result["question_id"]), [served, None if unmatched else served])
        request, = provider.requests
        sent_schema = request["text"]["format"]["schema"]
        self.assertEqual(sent_schema, schema)
        server = server_parts(note)
        errors = {}
        if unmatched:
            server = dict.fromkeys(server)
            errors = dict.fromkeys(server, "a tool call carried no server setup")
        asking = asking_parts(ASK_SETTINGS, sent_schema, self.store)
        asking["source_digests_sha256"] = None
        setup = expected_setup({**asking, **server}, errors)
        accession, url, document, extraction = self.filing_row
        source = {"accession": accession, "sec_url": url, "document_sha256": document,
                  "document_canonical_sha256": None, "extraction_sha256": extraction, "fetched_at": None, "fetched_at_basis": None,
                  "errors": {"fetched_at": "fetch time was not recorded when this corpus was fetched",
                             "document_canonical_sha256": "no source digests file beside the store"}}
        expected = {"v": 1, "setup": setup, "sources": [source]}
        stored = self.reader.stored_record(result["submission_id"])
        saved = self.root / "records" / (result["question_id"] + ".json")
        for location, answer in (("returned", result), ("ledger", stored), ("file", json.loads(saved.read_bytes()))):
            with self.subTest(location=location):
                self.assertEqual(answer["provenance"], expected)

    def test_answer_with_an_unmatched_unnoted_admission_has_no_fingerprint(self):
        self.check_round_trip(unmatched=True)

    def test_keyword_setup_and_fingerprint(self):
        self.check_round_trip()

    def test_indexed_setup_and_fingerprint(self):
        fake = embed.FakeEmbedder(64)
        path = self.root / "index.bin"
        index.build(self.store, path, fake)
        with closing(index.open_index(path, sha(self.store.read_bytes()), fake.name)) as opened:
            self.check_round_trip(tools.SearchSettings(mode="vector", index=opened, embedder=fake, depth=17), path)
