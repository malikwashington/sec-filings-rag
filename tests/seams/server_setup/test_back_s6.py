"""LG13/AK11/PV4. Feed ask a ledger written independently of the MCP server."""
import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from inspect import signature
from unittest.mock import patch

from filingqa import ask, record
from tests.filingqa.ask.test_ask_wb2 import CountingProvider, successful_response
from tests.seams.server_setup.test_front_s6 import (
    ARGS, ASK_SETTINGS, NOW, SCOPE, SetupCase, asking_parts, encoded, expected_note,
    expected_setup, server_parts,
)


class AskReadsSetupTests(SetupCase):
    def setUp(self):
        super().setUp()
        # The server's code digest must be independent of the asking process's.
        self.note = dict(expected_note(), code_sha256="a" * 64, embedder="café", index_sha256="b" * 64)
        self.parts = server_parts(self.note)
        # A call belonging to a different question must never enter this record.
        self.writer.open_question("foreign", "other-key", SCOPE, 1, 6000, 60, NOW)
        self.writer.admit("other-key", "search_text", ARGS, NOW)
        self.writer.close("foreign", NOW)

    def provider_for(self, notes, corrupt=False):
        write = self.writer.note_server_setup if any(note is not None for note in notes) else None

        def respond(request):
            key = request["tools"][0]["headers"]["X-Request-Key"]
            for note in notes:
                call_id, _ = self.writer.admit(key, "search_text", ARGS, NOW)
                if note is not None:
                    write(call_id, note)
                if corrupt:
                    with closing(sqlite3.connect(self.path)) as db, db:
                        db.execute("UPDATE calls SET server_setup = ? WHERE call_id = ?", ('{"search":', call_id))
                # close() finalises these admitted calls. Each still has a setup slot.
            return successful_response({"sections": [], "not_found": [
                {"subject": "AAA", "reason": "no evidence served"},
            ]})

        return CountingProvider(response=respond)

    def read_notes(self, *notes, submission="submission", settings=ASK_SETTINGS, corrupt=False):
        result = self.run_ask(self.provider_for(notes, corrupt), submission, settings)
        self.assertEqual((result["status"], result["outcome"]), ("ok", "not_found"))
        self.assertEqual(len(result["ledger"]), len(notes))
        return result["provenance"]["setup"]

    def assert_merge(self, actual, expected_server, errors, settings=ASK_SETTINGS):
        asking = asking_parts(settings, ask.DEFAULT_REPLY_SCHEMA, self.store)
        asking["source_digests_sha256"] = None
        self.assertEqual(actual, expected_setup({**asking, **expected_server}, errors))

    def test_agreement_uses_this_questions_notes(self):
        self.assert_merge(self.read_notes(self.note, self.note), self.parts, {})
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT server_setup FROM calls WHERE question_id != ?", ("foreign",)).fetchall()
        self.assertEqual(rows, [(encoded(self.note).decode("utf-8"),)] * 2)

    def test_missing_provider_extra_keeps_asking_error_and_agreeing_server_parts(self):
        settings = ASK_SETTINGS.copy()
        del settings["provider_extra"]
        self.assert_merge(self.read_notes(self.note, self.note, settings=settings), self.parts,
                          {"provider_extra": "not given to ask"}, settings)

    def test_disagreement_is_local_to_each_part(self):
        changes = {"code_sha256": "d" * 64, "metrics_sha256": "e" * 64,
                   "search": {**self.note["search"], "depth": 17}, "embedder": None, "index_sha256": None}
        for key, value in changes.items():
            with self.subTest(key=key):
                part = "server_code_sha256" if key == "code_sha256" else key
                actual = self.read_notes(self.note, dict(self.note, **{key: value}), self.note, submission=key)
                self.assert_merge(actual, {**self.parts, part: None}, {part: "tool calls disagree"})

    def test_server_read_error_wins_over_differing_value(self):
        reason = "cannot read métriques.json"
        bad = dict(self.note, metrics_sha256=None, errors={"metrics_sha256": reason})
        for i, notes in enumerate(((self.note, bad), (bad, self.note))):
            with self.subTest(order=i):
                self.assert_merge(self.read_notes(*notes, submission=str(i)),
                                  {**self.parts, "metrics_sha256": None}, {"metrics_sha256": reason})

    def test_missing_note_in_any_position_nulls_all_five(self):
        for i, notes in enumerate(((None,), (None, self.note), (self.note, None, self.note), (self.note, None))):
            with self.subTest(position=i):
                self.assert_merge(self.read_notes(*notes, submission=str(i)), dict.fromkeys(self.parts),
                                  dict.fromkeys(self.parts, "a tool call carried no server setup"))

    def test_first_metrics_error_in_ledger_order_wins(self):
        reasons = ("could not read metrics", "metrics file disappeared")
        for first, second in (reasons, reasons[::-1]):
            with self.subTest(first=first):
                notes = [dict(self.note, metrics_sha256=None, errors={"metrics_sha256": text})
                         for text in (first, second)]
                self.assert_merge(self.read_notes(*notes, submission=first),
                                  {**self.parts, "metrics_sha256": None}, {"metrics_sha256": first})

    def test_no_calls_has_its_own_reason(self):
        self.assert_merge(self.read_notes(), dict.fromkeys(self.parts),
                          dict.fromkeys(self.parts, "no tool call was made"))

    def test_unreadable_ledger_has_its_own_reason(self):
        with patch.object(self.reader, "server_setups", side_effect=OSError("read failed"), create=True):
            self.assert_merge(self.read_notes(self.note), dict.fromkeys(self.parts),
                              dict.fromkeys(self.parts, "the ledger could not be read"))

    def test_corrupt_stored_json_has_the_ledger_read_reason(self):
        self.assert_merge(self.read_notes(self.note, corrupt=True), dict.fromkeys(self.parts),
                          dict.fromkeys(self.parts, "the ledger could not be read"))

    def test_persistence_rebuild_keeps_setup(self):
        for owner, method in ((record, "write_record"), (self.reader, "store_record")):
            with self.subTest(method=method):
                persist = getattr(owner, method)
                attempts = []

                def fail_once(*args, **kwargs):
                    attempted = signature(persist).bind(*args, **kwargs).arguments["record"]
                    attempts.append(deepcopy(attempted))
                    if len(attempts) == 1:
                        raise OSError("first persistence attempt failed")
                    return persist(*args, **kwargs)

                with patch.object(owner, method, new=fail_once):
                    result = self.run_ask(self.provider_for([self.note]), submission=method)
                self.assertEqual(attempts[0]["status"], "ok")
                self.assert_merge(attempts[0]["provenance"]["setup"], self.parts, {})
                self.assertEqual((result["status"], result["failure"]), ("failed", "internal_error"))
                self.assert_merge(result["provenance"]["setup"], self.parts, {})
                saved = self.reader.stored_record(method)
                self.assertEqual(saved["provenance"]["setup"], result["provenance"]["setup"])
                if method == "store_record":
                    saved_file = self.root / "records" / (result["question_id"] + ".json")
                    self.assertEqual(json.loads(saved_file.read_bytes())["provenance"]["setup"],
                                     result["provenance"]["setup"])

    def test_read_sees_the_closed_questions_calls(self):
        observed = []
        read = self.reader.server_setups

        def observe(question_id):
            observed.append([entry["disposition"] for entry in self.reader.entries(question_id)])
            return read(question_id)

        with patch.object(self.reader, "server_setups", side_effect=observe):
            self.assert_merge(self.read_notes(self.note), self.parts, {})
        self.assertTrue(observed)
        for dispositions in observed:
            self.assertEqual(dispositions, ["cancelled"])
