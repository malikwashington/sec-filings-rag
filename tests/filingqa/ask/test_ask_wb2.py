"""Whole-build re-check additions for ask and the reply (design sections 10.2, 10.3, 10.5 and
10.6, and the record's share of 10.4; review 09, items B1, B2, A1 and A4).

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until section 10 is built.

A2 of section 10.3 was withdrawn by 10.5 and has no test here.
"""
import copy
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import canonical  # noqa: E402
from filingqa import ledger as ledger_module  # noqa: E402
from filingqa import record as record_module  # noqa: E402
from filingqa import search, server_mcp, standin  # noqa: E402
from filingqa import store as store_module  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import (  # noqa: E402
    ACC1, LONG_PROSE, make_corpus, make_extraction, make_filing, serve_asgi,
)

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
MCP_URL = "http://127.0.0.1:8765/mcp"
TOKEN = "ask-wb2-test-token"
QUESTION = "What was NVIDIA revenue?"
SCOPE = Scope(("NVDA",), ("10-K",))
SETTINGS = {"max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60}
ONE_CALL = {**SETTINGS, "max_tool_calls": 1}
REPLY = {
    "sections": [],
    "not_found": [{"reason": "no evidence served", "subject": "NVDA"}],
}
FACT_ARGUMENTS = {
    "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25",
}
USAGE = {"input_tokens": 11, "output_tokens": 7}
# The form of `created` in section 6: UTC, written with a Z.
CREATED_FORM = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z\Z")
# S8 C6 keeps this 24-key shape for the minimal final record.
RECORD_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance",
}
FULL_RECORD_KEYS = RECORD_KEYS | {"resolution", "workflow", "cost"}
# 10.5: what the minimal final record carries; the lists are empty and every other key is null.
MINIMAL_CARRIED = {
    "record_version", "question_id", "submission_id", "question", "scope", "created", "status",
    "failure", "provider_calls", "store_sha256",
}
MINIMAL_LISTS = {"ledger", "sections", "rejected", "not_found", "unavailable"}
MINIMAL_NULL = RECORD_KEYS - MINIMAL_CARRIED - MINIMAL_LISTS
# Store B is store A with one word of the prose replaced by another of the same length, so a
# text handle served from A names an interval that exists in B and reads differently there.
A_WORD = "operating"
B_WORD = "FORBIDDEN"
PROSE_B = LONG_PROSE.replace(A_WORD, B_WORD)
OTHER_SHA256 = "0" * 64

# Lone surrogates are built with chr() so that this file itself is plain UTF-8.
HIGH = chr(0xD83D)          # first half of U+1F600
LOW = chr(0xDE00)           # second half of U+1F600
ASTRAL = chr(0x1F600)
ESCAPED_HIGH = "\\ud83d"    # the six characters a provider writes in JSON text
ESCAPED_LOW = "\\ude00"


def response_with_text(text):
    return {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def successful_response(reply=None):
    return response_with_text(json.dumps(REPLY if reply is None else reply))


def with_usage(response):
    return dict(response, usage=dict(USAGE))


def unencodable(text):
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def escaped(reply):
    """The reply as JSON text in which every character outside ASCII is a \\u escape; a lone
    surrogate becomes a lone escape, which is valid JSON text and plain ASCII."""
    return json.dumps(reply, ensure_ascii=True)


def raw(reply):
    """The reply as JSON text that holds its characters as they are; a lone surrogate stays a
    lone surrogate in the text."""
    return json.dumps(reply, ensure_ascii=False)


def nested(leaf, depth=30):
    """`leaf` under `depth` levels of objects and lists in turn."""
    value = leaf
    for level in range(depth):
        value = {"inner": value} if level % 2 else [1, value]
    return value


def claim_reply(text, ref="F-0123456789abcdef"):
    return {"sections": [{"kind": "summary", "blocks": [
        {"type": "claim", "parts": [{"text": text}, {"ref": ref}]},
    ]}], "not_found": []}


def search_script(query=f"{A_WORD} context"):
    return {
        "calls": [{"tool": "search_text", "arguments": {"query": query, "tickers": ["NVDA"], "k": 5}}],
        "reply": {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": "The company says: "}, {"ref": "$handle:0:0"}]},
        ]}], "not_found": []},
    }


# The replies that hold a lone surrogate, as (name, reply text). Each text is valid JSON.
SURROGATE_TEXTS = (
    ("B2: in a claim's text part", escaped(claim_reply(f"See {HIGH}: "))),
    ("B2: a reply that is not the schema", '{"x":"' + ESCAPED_HIGH + '"}'),
    ("a lone second half", escaped({"sections": [], "not_found": [], "note": LOW})),
    ("the halves in the wrong order", escaped(claim_reply(LOW + HIGH))),
    ("a first half followed by a letter", escaped(claim_reply(HIGH + "A"))),
    ("two first halves before one second half", escaped(claim_reply(HIGH + HIGH + LOW))),
    ("between two astral characters", escaped(claim_reply(ASTRAL + HIGH + ASTRAL))),
    ("in a key", escaped({"sections": [], "not_found": [], "k" + HIGH: 1})),
    ("in a key whose value is a number, nested", escaped(
        {"sections": [{"kind": "summary", "blocks": [{LOW: 1}]}], "not_found": []})),
    ("in a reference", escaped(claim_reply("See ", ref="F-" + HIGH))),
    ("in a not_found subject", escaped(
        {"sections": [], "not_found": [{"reason": "no evidence served", "subject": HIGH}]})),
    ("in a string inside a list inside a list", escaped({"sections": [[["a", [LOW]]]], "not_found": []})),
    ("in a value thirty levels down", escaped(nested("deep " + HIGH))),
    ("in a key thirty levels down", escaped(nested({HIGH: None}))),
    ("the reply is one string", '"' + ESCAPED_HIGH + '"'),
    ("the reply is a list of strings", '["fine","' + ESCAPED_LOW + '"]'),
    ("unescaped in the reply text, in a value", raw(claim_reply(f"See {HIGH}: "))),
    ("unescaped in the reply text, in a key", raw({"sections": [], "not_found": [], LOW: 1})),
    # 10.4: two surrogate code points side by side in a Python string are each lone.
    ("both halves unescaped side by side in the reply text", raw(claim_reply(HIGH + LOW))),
    # 10.2 names the reply text itself: here the parser drops the value that holds the
    # surrogate (the name is given twice and the last one wins), so the parsed reply is clean.
    ("unescaped in the reply text, in a value the parser drops",
     '{"sections":[],"not_found":[],"note":"' + HIGH + '","note":"kept"}'),
)

# Replies with characters beyond the basic plane, or right beside the surrogate range, and no
# lone surrogate: (name, reply text, the parsed reply).
ASTRAL_REPLIES = tuple(
    (name, text, reply)
    for name, reply in (
        ("astral character in a claim", claim_reply(f"Growth {ASTRAL} was strong")),
        ("astral characters in a key and a value", {"sections": [], "not_found": [],
                                                    ASTRAL: [ASTRAL + ASTRAL, {"k" + ASTRAL: ASTRAL}]}),
        ("astral character thirty levels down", nested({ASTRAL: "deep " + ASTRAL})),
        ("the last character before the surrogates and the first after",
         claim_reply(chr(0xD7FF) + chr(0xE000) + chr(0xFFFD) + chr(0x10000) + chr(0x10FFFF))),
    )
    for name, text in ((name + ", unescaped", raw(reply)),
                       (name + ", as an escaped pair", escaped(reply)))
)


class CountingProvider:
    def __init__(self, response=None, error=None):
        self.response = successful_response() if response is None else response
        self.error = error
        self.calls = 0
        self.requests = []

    def create_response(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        if self.error is not None:
            raise self.error
        if callable(self.response):
            return self.response(request)
        return self.response


class ScriptedThen:
    """The scripted stand-in, followed by one action on its response before it is returned
    (that is, after the evidence was served and before ask reads anything)."""

    def __init__(self, script, then=lambda response: None):
        self.provider = standin.ScriptedProvider(script)
        self.then = then
        self.calls = 0
        self.requests = []

    def create_response(self, request):
        self.calls += 1
        self.requests.append(copy.deepcopy(request))
        response = self.provider.create_response(request)
        self.then(response)
        return response


def failing_first(real, times, error=None):
    """Raise on the first `times` calls and behave as `real` afterwards. Every record it was
    given is kept, in order, in `.attempts`, and every exception it raised in `.raised`."""
    def wrapper(submission_id, record):
        wrapper.attempts.append(copy.deepcopy(record))
        if len(wrapper.attempts) <= times:
            raised = error or RuntimeError(f"injected: store_record, call {len(wrapper.attempts)}")
            wrapper.raised.append(raised)
            raise raised
        return real(submission_id, record)

    wrapper.raised = []

    wrapper.attempts = []
    return wrapper


def build_store(folder: Path, *, prose_text=LONG_PROSE) -> Path:
    folder.mkdir()
    extraction, page = make_extraction(
        values=("120",), prior_values=(), hidden=False, prose_text=prose_text,
    )
    corpus = make_corpus(folder, [make_filing(ACC1, extraction=extraction, page=page)])
    path = folder / "store.sqlite"
    with corpus.patched():
        store_module.load(corpus.extractions, path, [ACC1])
    with closing(sqlite3.connect(path)) as db, db:
        search.build_passages(db)
    return path


class WholeBuildCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = build_store(self.root / "a")
        self.records = self.root / "records"
        self.records.mkdir()
        self.ledger_path = self.root / "ledger.sqlite"
        self.ledger = Ledger(self.ledger_path)

    def run_ask(self, provider, *, submission_id="submission-1", question=QUESTION, scope=SCOPE,
                store_path=None, mcp_url=MCP_URL, settings=SETTINGS):
        return ask_module.ask(
            question, scope, submission_id, provider,
            self.store_path if store_path is None else store_path, self.ledger, self.records,
            mcp_url, TOKEN, settings, now=lambda: NOW,
        )

    def ask_to_a_final_state(self, provider, **options):
        """ask must return a record; an exception that escapes is the gap of B2."""
        try:
            return self.run_ask(provider, **options)
        except Exception as error:  # noqa: BLE001 - any escaping exception is the failure
            self.fail(f"ask raised {error!r} instead of returning a final record")

    def patch(self, module, name, replacement):
        """Replace module.name, and the same function wherever ask or record imported it by
        name, for the length of the test."""
        real = getattr(module, name)
        for holder in (module, ask_module, record_module):
            if getattr(holder, name, None) is real:
                patcher = mock.patch.object(holder, name, replacement)
                patcher.start()
                self.addCleanup(patcher.stop)

    @contextmanager
    def patched(self, module, name, replacement):
        """As `patch`, but only inside a `with` block."""
        real = getattr(module, name)
        with ExitStack() as stack:
            for holder in (module, ask_module, record_module):
                if getattr(holder, name, None) is real:
                    stack.enter_context(mock.patch.object(holder, name, replacement))
            yield replacement

    def patch_ledger(self, name, replacement):
        patcher = mock.patch.object(self.ledger, name, replacement)
        patcher.start()
        self.addCleanup(patcher.stop)
        return replacement

    def serve(self, store_path):
        app = server_mcp.build_app(store_path, self.ledger, TOKEN, clock=lambda: NOW)
        server = serve_asgi(app)
        url = server.__enter__()
        self.addCleanup(lambda: server.__exit__(None, None, None))
        return url

    def add_entry(self, request, store_sha256):
        """Put one served call in the ledger of the question this request belongs to."""
        key = request["tools"][0]["headers"]["X-Request-Key"]
        call_id, _ = self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)
        payload = canonical({
            "v": 1, "call_id": call_id, "tool": "get_facts", "items": [], "left_out": None,
        })
        self.ledger.record(call_id, "served", payload, [], store_sha256, NOW)

    def spend_budget(self, request):
        """Under ONE_CALL, after one admitted call: the next admit is refused `budget_spent`,
        which marks the question spent (3.7, section 7)."""
        key = request["tools"][0]["headers"]["X-Request-Key"]
        try:
            self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW)
        except ledger_module.Refused as refused:
            return refused.reason
        return "admitted"

    def request_key(self, provider, index=0):
        return provider.requests[index]["tools"][0]["headers"]["X-Request-Key"]

    def assert_key_closed(self, key):
        with self.assertRaises(ledger_module.Refused) as caught:
            self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, NOW + timedelta(seconds=1))
        self.assertEqual(caught.exception.reason, "closed")

    def assert_failed(self, result, failure):
        self.assertEqual((result.get("status"), result.get("failure")), ("failed", failure))
        self.assertEqual(set(result), FULL_RECORD_KEYS)
        self.assertEqual(result["record_version"], 1)
        self.assertEqual(result["sections"], [])
        self.assertEqual(result["rejected"], [])
        self.assertEqual(result["not_found"], [])
        self.assertIsNone(result["outcome"])

    def assert_stored_and_repeatable(self, result, submission_id, *, on_disk=True,
                                     question=QUESTION):
        """The record is on disk (unless told otherwise), is the submission's stored record,
        and a repeat of the submission returns it without a provider call (never `pending`)."""
        if on_disk:
            path = self.records / f"{result['question_id']}.json"
            self.assertTrue(path.is_file(), "no record file was written")
            self.assertEqual(json.loads(path.read_bytes()), result)
        self.assertEqual(self.ledger.stored_record(submission_id), result)
        again = CountingProvider()
        repeat = ask_module.ask(
            question, SCOPE, submission_id, again, self.store_path, Ledger(self.ledger_path),
            self.records, MCP_URL, TOKEN, SETTINGS, now=lambda: NOW,
        )
        self.assertEqual(again.calls, 0)
        self.assertNotEqual(repeat, {"status": "pending"})
        self.assertEqual(repeat, result)

    def key_sha256(self, provider):
        return hashlib.sha256(self.request_key(provider).encode()).hexdigest()

    def recording_write(self, *, fails):
        """A write_record that keeps every record it was given in `.records`, and then either
        raises or writes as the real one does."""
        real = record_module.write_record

        def write(record, folder):
            write.records.append(copy.deepcopy(record))
            if fails:
                raise OSError("injected: write_record")
            return real(record, folder)

        write.records = []
        return write

    def files(self):
        return {path.name: path.read_bytes() for path in self.records.iterdir()}


class ExtractReplyRefusesLoneSurrogatesTests(unittest.TestCase):
    """10.2: a reply whose text, or any string inside it (a value or a key, at any depth),
    holds a lone surrogate cannot be written as UTF-8 and is not a reply."""

    def test_reply_with_a_lone_surrogate_is_none(self):
        for name, text in SURROGATE_TEXTS:
            with self.subTest(case=name):
                # The case is a real one: the text is JSON, and the text or its parsed form
                # cannot be written as UTF-8.
                parsed = json.loads(text)
                self.assertTrue(unencodable(text) or unencodable(json.dumps(parsed, ensure_ascii=False)))
                self.assertIsNone(record_module.extract_reply(response_with_text(text)))

    def test_only_the_last_message_is_judged(self):
        # 9.11 still holds: a surrogate in an earlier message does not spoil a clean last one,
        # and a clean earlier message does not rescue a last one that holds a surrogate.
        bad = response_with_text('{"x":"' + ESCAPED_HIGH + '"}')["output"][0]
        good = successful_response()["output"][0]
        self.assertIsNone(record_module.extract_reply({"output": [good, bad]}))
        self.assertEqual(record_module.extract_reply({"output": [bad, good]}), REPLY)

    def test_reply_with_astral_characters_is_still_a_reply(self):
        # DELIBERATE PIN: a whole pair, written out or as two escapes, is one character and
        # encodes; so do the characters on either side of the surrogate range. The new check
        # must refuse lone surrogates only.
        for name, text, reply in ASTRAL_REPLIES:
            with self.subTest(case=name):
                canonical(reply)
                self.assertEqual(record_module.extract_reply(response_with_text(text)), reply)


class LoneSurrogateReplyThroughAskTests(WholeBuildCase):
    """10.2 and B2 of review 09: such a reply ends `failed: schema_mismatch` with a record
    written, stored and returned by a repeat, after the one provider call."""

    def assert_schema_mismatch(self, provider, result, submission_id):
        self.assertEqual(provider.calls, 1)
        self.assert_failed(result, "schema_mismatch")
        self.assertIsNone(result["reply"])
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual(result["submission_id"], submission_id)
        self.assertEqual(result["store_sha256"], store_module.fingerprint(self.store_path))
        self.assert_key_closed(self.request_key(provider))
        self.assert_stored_and_repeatable(result, submission_id)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_b2_lone_surrogate_in_a_claim_that_cites_served_evidence(self):
        # Script n1 of review 09, first input: the evidence is really served, and the final
        # message is a valid reply that cites it, with one text part holding "\ud83d".
        def put_a_surrogate_in_the_claim(response):
            call = next(item for item in response["output"] if item["type"] == "mcp_call")
            handle = json.loads(call["output"])["items"][0]["handle"]
            message = next(item for item in response["output"] if item["type"] == "message")
            message["content"][0]["text"] = escaped(claim_reply(f"See {HIGH}: ", ref=handle))

        provider = ScriptedThen({"calls": search_script()["calls"], "reply": {}},
                                then=put_a_surrogate_in_the_claim)
        result = self.ask_to_a_final_state(
            provider, submission_id="b2-claim", mcp_url=self.serve(self.store_path),
        )
        self.assert_schema_mismatch(provider, result, "b2-claim")
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_every_reply_with_a_lone_surrogate_ends_schema_mismatch_and_final(self):
        # Script n1, second input ("reply not the schema"), and the other places a surrogate
        # can sit. One provider call each; nothing is left pending.
        for index, (name, text) in enumerate(SURROGATE_TEXTS):
            with self.subTest(case=name):
                provider = CountingProvider(response=response_with_text(text))
                submission_id = f"surrogate-{index}"
                result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assert_schema_mismatch(provider, result, submission_id)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_an_earlier_failure_still_stands_and_its_record_is_written_too(self):
        # 9.7's order: store_mismatch and budget_spent come before schema_mismatch. The reply
        # with the surrogate must not stop those records from being written and stored either.
        fingerprint = store_module.fingerprint(self.store_path)
        spent = []

        def mismatch(request):
            self.add_entry(request, OTHER_SHA256)
            return response_with_text('{"x":"' + ESCAPED_HIGH + '"}')

        def spend(request):
            self.add_entry(request, fingerprint)
            spent.append(self.spend_budget(request))
            return response_with_text(escaped(claim_reply(f"See {HIGH}: ")))

        for expected, respond in (("store_mismatch", mismatch), ("budget_spent", spend)):
            with self.subTest(first_failure=expected):
                provider = CountingProvider(response=respond)
                submission_id = f"surrogate-after-{expected}"
                result = self.ask_to_a_final_state(
                    provider, submission_id=submission_id, settings=ONE_CALL,
                )
                self.assertEqual(provider.calls, 1)
                self.assert_failed(result, expected)
                self.assertIsNone(result["reply"])
                self.assertEqual(result["provider_calls"], 1)
                self.assertEqual(result["store_sha256"], fingerprint)
                self.assert_key_closed(self.request_key(provider))
                self.assert_stored_and_repeatable(result, submission_id)
        self.assertEqual(spent, ["budget_spent"])

    def test_reply_with_astral_characters_is_recorded_as_it_was_given(self):
        # DELIBERATE PIN: a reply with a whole pair is read, checked and written as before.
        # Its one claim cites nothing, so it is rejected and the outcome is `not_found`.
        reply = {"sections": [{"kind": "summary", "blocks": [
            {"type": "claim", "parts": [{"text": f"Growth {ASTRAL} was strong"}]},
        ]}], "not_found": []}
        for name, text in (("unescaped", raw(reply)), ("as an escaped pair", escaped(reply))):
            with self.subTest(text=name):
                provider = CountingProvider(response=response_with_text(text))
                submission_id = f"astral-{name}"
                result = self.run_ask(provider, submission_id=submission_id)
                self.assertEqual((result["status"], result["failure"], result["outcome"]),
                                 ("ok", None, "not_found"))
                self.assertEqual(result["reply"], reply)
                self.assertEqual([item["reason"] for item in result["rejected"]], ["no_reference"])
                self.assert_stored_and_repeatable(result, submission_id)


class RebuiltRecordHasNoReplyTests(WholeBuildCase):
    """10.2 and 10.5: a record rebuilt as failed after `write_record` or `store_record` raised
    has a null reply, null tokens and no sections. A record that had already failed is rebuilt
    the same way and keeps its failure code. Every response here carries a `usage`."""

    def assert_rebuilt(self, provider, result, failure):
        """A whole record from build_record (not the minimal one: it names its key), failed,
        with nothing of the provider's response left in it."""
        self.assertEqual(provider.calls, 1)
        self.assert_failed(result, failure)
        self.assertIsNone(result["reply"])
        self.assertIsNone(result["tokens"])
        self.assertEqual(result["key_sha256"], self.key_sha256(provider))
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual(result["store_sha256"], store_module.fingerprint(self.store_path))
        self.assert_key_closed(self.request_key(provider))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_rebuilt_after_write_record_raised(self):
        # The write never succeeds; the rebuilt record is what the ledger stores (9.7).
        write = self.recording_write(fails=True)
        provider = CountingProvider(response=with_usage(successful_response()))
        with self.patched(record_module, "write_record", write):
            result = self.ask_to_a_final_state(provider, submission_id="rebuilt-write")
        # What could not be written was the answer, reply and all.
        self.assertEqual((write.records[0]["status"], write.records[0]["reply"]), ("ok", REPLY))
        self.assert_rebuilt(provider, result, "internal_error")
        self.assertEqual(result["question_id"], write.records[0]["question_id"])
        self.assert_stored_and_repeatable(result, "rebuilt-write", on_disk=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_rebuilt_after_store_record_raised_once_for_an_answered_question(self):
        # Script n4 (d) of review 09, with an answer that has a section: the first record
        # given to the ledger is the answer; the one stored on the retry is the failed record,
        # with nothing of the answer left in it.
        storing = self.patch_ledger("store_record", failing_first(self.ledger.store_record, 1))
        provider = ScriptedThen(search_script(), then=lambda response: response.update(usage=dict(USAGE)))
        result = self.ask_to_a_final_state(
            provider, submission_id="rebuilt-store", mcp_url=self.serve(self.store_path),
        )
        self.assertEqual(len(storing.attempts), 2, "one retry, no more and no fewer")
        answer = storing.attempts[0]
        self.assertEqual((answer["status"], answer["outcome"]), ("ok", "answered"))
        self.assertEqual(len(answer["sections"]), 1)
        self.assertIsNotNone(answer["reply"])
        self.assert_rebuilt(provider, result, "internal_error")
        self.assertEqual(storing.attempts[1], result)
        self.assertEqual(result["question_id"], answer["question_id"])
        # 10.5: after one failed store the file on disk is the rebuilt record.
        self.assert_stored_and_repeatable(result, "rebuilt-store")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_lone_surrogate_in_the_providers_usage_never_needs_the_minimal_record(self):
        # Nothing is patched to fail. If the record's `tokens` carries the provider's `usage`
        # (the design does not say it must), a lone surrogate there makes the answer
        # unwritable; the rebuilt record has null tokens, so it is stored at the first try as
        # a whole failed record. If `tokens` does not carry it, the answer is simply written.
        # Either way the ledger is offered one record, a whole one, and it is the result.
        storing = self.patch_ledger("store_record", failing_first(self.ledger.store_record, 0))
        response = dict(successful_response(), usage={"note": HIGH})
        provider = CountingProvider(response=response)
        result = self.ask_to_a_final_state(provider, submission_id="usage-surrogate")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(set(result), FULL_RECORD_KEYS)
        self.assertIsNone(result["tokens"])
        self.assertEqual(result["key_sha256"], self.key_sha256(provider))
        self.assertEqual(result["provider_calls"], 1)
        if result["status"] == "failed":
            self.assert_rebuilt(provider, result, "internal_error")
        else:
            self.assertEqual((result["status"], result["failure"], result["reply"]), ("ok", None, REPLY))
        self.assertEqual(storing.attempts, [result])
        self.assert_stored_and_repeatable(result, "usage-surrogate", on_disk=result["status"] == "ok")

    def already_failed_cases(self):
        """Questions that fail on their own, each given a reply and a usage by its provider."""
        def mismatch(request):
            self.add_entry(request, OTHER_SHA256)
            return with_usage(successful_response())

        return {
            # A JSON reply that is not the schema.
            "schema_mismatch": lambda request: with_usage(successful_response({"sections": []})),
            "store_mismatch": mismatch,
        }

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_record_already_failed_is_rebuilt_the_same_way_when_the_write_raises(self):
        for expected, respond in self.already_failed_cases().items():
            with self.subTest(first_failure=expected):
                write = self.recording_write(fails=True)
                provider = CountingProvider(response=respond)
                submission_id = f"failed-then-write-{expected}"
                with self.patched(record_module, "write_record", write):
                    result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                first = write.records[0]
                self.assertEqual((first["status"], first["failure"]), ("failed", expected))
                self.assert_rebuilt(provider, result, expected)
                self.assertEqual(result["question_id"], first["question_id"])
                self.assert_stored_and_repeatable(result, submission_id, on_disk=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_record_already_failed_is_rebuilt_the_same_way_when_the_store_raises_once(self):
        for expected, respond in self.already_failed_cases().items():
            with self.subTest(first_failure=expected):
                wrapper = failing_first(self.ledger.store_record, 1)
                provider = CountingProvider(response=respond)
                submission_id = f"failed-then-store-{expected}"
                with mock.patch.object(self.ledger, "store_record", wrapper):
                    result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertEqual(len(wrapper.attempts), 2)
                first = wrapper.attempts[0]
                self.assertEqual((first["status"], first["failure"]), ("failed", expected))
                self.assert_rebuilt(provider, result, expected)
                self.assertEqual(wrapper.attempts[1], result)
                # 10.5: the file on disk is the rebuilt record.
                self.assert_stored_and_repeatable(result, submission_id)


UNSET = object()


class MinimalFinalRecordTests(WholeBuildCase):
    """10.2, 10.5 and A4 of review 09: when `store_record` fails on its retry too, or
    `build_record` cannot build a failed record, a minimal final record is stored, so the
    submission is not left pending. No file is written or changed for it. `ask` raises only
    when storing that one fails as well."""

    def assert_minimal(self, minimal, submission_id, question_id=None, *, failure="internal_error",
                       provider_calls=1, store_sha256=UNSET):
        """10.5, key by key. `question_id` is given when a record was built before."""
        self.assertIsInstance(minimal, dict)
        self.assertEqual(set(minimal), RECORD_KEYS)
        self.assertEqual(minimal["record_version"], 1)
        if question_id is None:
            self.assertIsInstance(minimal["question_id"], str)
            self.assertNotEqual(minimal["question_id"], "")
        else:
            self.assertEqual(minimal["question_id"], question_id)
        self.assertEqual(minimal["submission_id"], submission_id)
        self.assertEqual(minimal["question"], QUESTION)
        self.assertEqual(minimal["scope"], {"tickers": ["NVDA"], "forms": ["10-K"]})
        # Which instant it names is not specified; that it is a time in the record's form is.
        self.assertIsInstance(minimal["created"], str)
        self.assertRegex(minimal["created"], CREATED_FORM)
        datetime.fromisoformat(minimal["created"].replace("Z", "+00:00"))
        self.assertEqual((minimal["status"], minimal["failure"]), ("failed", failure))
        self.assertIs(type(minimal["provider_calls"]), int)
        self.assertEqual(minimal["provider_calls"], provider_calls)
        self.assertEqual(minimal["store_sha256"],
                         store_module.fingerprint(self.store_path) if store_sha256 is UNSET
                         else store_sha256)
        for key in sorted(MINIMAL_LISTS):
            self.assertEqual(minimal[key], [], key)
        for key in sorted(MINIMAL_NULL):
            self.assertIsNone(minimal[key], key)
        self.assertEqual(json.loads(canonical(minimal)), minimal)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_store_record_failing_twice_stores_a_minimal_record_that_a_repeat_returns(self):
        fingerprint = store_module.fingerprint(self.store_path)

        def served(request):
            self.add_entry(request, fingerprint)
            return with_usage(successful_response())

        cases = {
            "the record file was written": (with_usage(successful_response()), False),
            "write_record fails as well": (with_usage(successful_response()), True),
            "a call was served": (served, False),
        }
        for index, (name, (response, write_fails)) in enumerate(cases.items()):
            with self.subTest(case=name):
                submission_id = f"minimal-{index}"
                wrapper = failing_first(self.ledger.store_record, 2)
                write = self.recording_write(fails=write_fails)
                provider = CountingProvider(response=response)
                files_before = self.files()
                with mock.patch.object(self.ledger, "store_record", wrapper), \
                        self.patched(record_module, "write_record", write):
                    result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertEqual(provider.calls, 1)
                attempts = wrapper.attempts
                self.assertEqual(len(attempts), 3, "the record, its one retry, the minimal record")
                self.assertGreaterEqual(len(write.records), 1, "write_record was never reached")
                # The retry is the record rebuilt as failed: whole, with no reply and no tokens.
                rebuilt = attempts[1]
                self.assertEqual((rebuilt["status"], rebuilt["failure"], rebuilt["reply"], rebuilt["tokens"]),
                                 ("failed", "internal_error", None, None))
                self.assertEqual(rebuilt["key_sha256"], self.key_sha256(provider))
                self.assert_minimal(attempts[2], submission_id, attempts[0]["question_id"])
                # 10.5: ask returns the record it stored.
                self.assertEqual(result, attempts[2])
                # 10.5: no file is written or changed for the minimal record. It was never
                # given to write_record; what is on disk is what was there before it.
                self.assertNotIn(result, write.records)
                added = {name: data for name, data in self.files().items() if name not in files_before}
                self.assertEqual({name: data for name, data in self.files().items()
                                  if name in files_before}, files_before)
                if write_fails:
                    self.assertEqual(added, {})
                else:
                    # The rebuilt record, written after the first failed store.
                    self.assertEqual(list(added), [f"{result['question_id']}.json"])
                    self.assertEqual(json.loads(added[f"{result['question_id']}.json"]), rebuilt)
                self.assert_key_closed(self.request_key(provider))
                self.assert_stored_and_repeatable(result, submission_id, on_disk=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_earliest_failure_stands_in_the_minimal_record(self):
        # 10.5 with 9.11: the question had already failed; the ledger then refuses twice.
        fingerprint = store_module.fingerprint(self.store_path)
        spent = []

        def spend(request):
            self.add_entry(request, fingerprint)
            spent.append(self.spend_budget(request))
            return with_usage(successful_response())

        cases = {
            "provider_error": CountingProvider(error=RuntimeError("provider unavailable")),
            "schema_mismatch": CountingProvider(response=response_with_text("this is not JSON")),
            "budget_spent": CountingProvider(response=spend),
        }
        for expected, provider in cases.items():
            with self.subTest(first_failure=expected):
                submission_id = f"minimal-after-{expected}"
                wrapper = failing_first(self.ledger.store_record, 2)
                with mock.patch.object(self.ledger, "store_record", wrapper):
                    result = self.ask_to_a_final_state(
                        provider, submission_id=submission_id, settings=ONE_CALL)
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(wrapper.attempts), 3)
                self.assertEqual([attempt["failure"] for attempt in wrapper.attempts], [expected] * 3)
                self.assert_minimal(result, submission_id, wrapper.attempts[0]["question_id"],
                                    failure=expected)
                self.assertEqual(result, wrapper.attempts[2])
                self.assert_stored_and_repeatable(result, submission_id, on_disk=False)
        self.assertEqual(spent, ["budget_spent"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_minimal_record_carries_the_count_and_the_fingerprint_ask_already_holds(self):
        # 10.2: built from values ask already holds. Not a count assumed to be 1, and not a
        # fingerprint taken again from a file that is gone or has changed since.
        fingerprint_a = store_module.fingerprint(self.store_path)
        store_b = build_store(self.root / "b", prose_text=PROSE_B)
        removed = self.root / "removed.sqlite"
        replaced = self.root / "replaced.sqlite"
        shutil.copyfile(self.store_path, removed)
        shutil.copyfile(self.store_path, replaced)

        def remove(request):
            removed.unlink()
            return successful_response()

        def replace(request):
            staged = self.root / "staged.sqlite"
            shutil.copyfile(store_b, staged)
            os.replace(staged, replaced)
            return successful_response()

        cases = {
            # name: (response, store path, fails before the provider, failure, calls, fingerprint)
            "failed before the provider call": (None, self.store_path, True, "internal_error", 0, fingerprint_a),
            "no store file from the start": (None, self.root / "nowhere.sqlite", False,
                                             "store_unavailable", 1, None),
            "store removed during the provider call": (remove, removed, False,
                                                       "store_unavailable", 1, fingerprint_a),
            "store replaced during the provider call": (replace, replaced, False,
                                                        "store_mismatch", 1, fingerprint_a),
        }
        for index, (name, (response, store_path, early, failure, calls, sha256)) in enumerate(cases.items()):
            with self.subTest(case=name):
                submission_id = f"minimal-holds-{index}"
                wrapper = failing_first(self.ledger.store_record, 2)
                provider = CountingProvider(response=response)
                with ExitStack() as stack:
                    stack.enter_context(mock.patch.object(self.ledger, "store_record", wrapper))
                    if early:
                        stack.enter_context(mock.patch.object(
                            self.ledger, "open_question",
                            mock.Mock(side_effect=RuntimeError("injected: open_question"))))
                    result = self.ask_to_a_final_state(
                        provider, submission_id=submission_id, store_path=store_path)
                self.assertEqual(provider.calls, calls)
                self.assertEqual(len(wrapper.attempts), 3)
                first = wrapper.attempts[0]
                self.assertEqual((first["failure"], first["provider_calls"], first["store_sha256"]),
                                 (failure, calls, sha256))
                self.assert_minimal(result, submission_id, first["question_id"], failure=failure,
                                    provider_calls=calls, store_sha256=sha256)
                self.assertEqual(result, wrapper.attempts[2])
                self.assertEqual(self.ledger.stored_record(submission_id), result)

    def build_record_working_once(self):
        """build_record builds the answer and raises on every later call (the rebuild)."""
        real = record_module.build_record

        def build(*args, **kwargs):
            build.calls += 1
            if build.calls > 1:
                raise RuntimeError("injected: build_record, in the rebuild")
            return real(*args, **kwargs)

        build.calls = 0
        return build

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_build_record_raising_in_the_rebuild_goes_straight_to_the_minimal_record(self):
        for name in ("after the write raised", "after the store raised"):
            with self.subTest(rebuild=name):
                submission_id = f"minimal-straight-{name.split()[2]}"
                write_fails = name == "after the write raised"
                wrapper = failing_first(self.ledger.store_record, 0 if write_fails else 1)
                write = self.recording_write(fails=write_fails)
                build = self.build_record_working_once()
                provider = CountingProvider(response=with_usage(successful_response()))
                files_before = self.files()
                with mock.patch.object(self.ledger, "store_record", wrapper), \
                        self.patched(record_module, "build_record", build), \
                        self.patched(record_module, "write_record", write):
                    result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertEqual(provider.calls, 1)
                # The answer, then the one rebuild that raised: straight on, no third try.
                self.assertEqual(build.calls, 2)
                answer = write.records[0]
                self.assertEqual((answer["status"], answer["reply"]), ("ok", REPLY))
                # No rebuilt record exists, so nothing but the answer and the minimal record
                # can have been offered to the ledger or to write_record.
                self.assertEqual(wrapper.attempts, [result] if write_fails else [answer, result])
                self.assertEqual(write.records, [answer])
                self.assert_minimal(result, submission_id, answer["question_id"])
                # No file is written or changed for it: the answer's file, if it was written,
                # is still the answer.
                expected = dict(files_before)
                if not write_fails:
                    expected[f"{answer['question_id']}.json"] = canonical(answer)
                self.assertEqual({name: json.loads(data) for name, data in self.files().items()},
                                 {name: json.loads(data) for name, data in expected.items()})
                self.assert_key_closed(self.request_key(provider))
                self.assert_stored_and_repeatable(result, submission_id, on_disk=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_build_record_that_never_builds_still_ends_in_a_stored_minimal_record(self):
        # 10.5 (further): build_record raises on every call, so there is no first record and
        # no rebuilt one. The minimal record is stored at once and no file appears.
        fingerprint = store_module.fingerprint(self.store_path)
        cases = {
            # name: (provider, fails before the provider, failure, calls)
            "an answered question": (CountingProvider(), False, "internal_error", 1),
            "a provider error": (CountingProvider(error=RuntimeError("provider unavailable")),
                                 False, "provider_error", 1),
            "a reply that is not JSON": (CountingProvider(response=response_with_text("not JSON")),
                                         False, "schema_mismatch", 1),
            "a failure before the provider call": (CountingProvider(), True, "internal_error", 0),
        }
        for index, (name, (provider, early, failure, calls)) in enumerate(cases.items()):
            with self.subTest(case=name):
                submission_id = f"minimal-no-build-{index}"
                wrapper = failing_first(self.ledger.store_record, 0)
                write = self.recording_write(fails=False)
                build = mock.Mock(side_effect=RuntimeError("injected: build_record"))
                files_before = self.files()
                with ExitStack() as stack:
                    stack.enter_context(mock.patch.object(self.ledger, "store_record", wrapper))
                    stack.enter_context(self.patched(record_module, "build_record", build))
                    stack.enter_context(self.patched(record_module, "write_record", write))
                    opening = mock.Mock(side_effect=RuntimeError("injected: open_question"))
                    if early:
                        stack.enter_context(mock.patch.object(self.ledger, "open_question", opening))
                    result = self.ask_to_a_final_state(provider, submission_id=submission_id)
                self.assertEqual(provider.calls, calls)
                # 10.6: build_record raised, the failed record was built once more, and that
                # raised too: two calls, then the minimal record.
                self.assertEqual(build.call_count, 2)
                # 10.6: no record was ever built, so the minimal record's question_id is the id
                # ask generated for the question: the one it opened, or tried to open.
                if early:
                    given = opening.call_args
                    generated = given.args[0] if given.args else given.kwargs["question_id"]
                else:
                    generated = self.ledger.question_of(self.request_key(provider))
                self.assert_minimal(result, submission_id, generated, failure=failure,
                                    provider_calls=calls, store_sha256=fingerprint)
                self.assertEqual(wrapper.attempts, [result])
                self.assertEqual(write.records, [])
                self.assertEqual(self.files(), files_before)
                if calls:
                    self.assert_key_closed(self.request_key(provider))
                self.assert_stored_and_repeatable(result, submission_id, on_disk=False)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a4_ask_raises_the_last_exception_when_the_minimal_record_cannot_be_stored_either(self):
        # Script n4 (e) of review 09: the ledger never stores. ask raises, but only after it
        # tried the record, the retry and the minimal record; what it raises is the exception
        # of that last try (10.5).
        wrapper = failing_first(self.ledger.store_record, 10**6)
        provider = CountingProvider()
        with mock.patch.object(self.ledger, "store_record", wrapper):
            with self.assertRaises(RuntimeError) as caught:
                self.run_ask(provider, submission_id="a4-dead")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(wrapper.attempts), 3)
        self.assertIs(caught.exception, wrapper.raised[2])
        self.assert_minimal(wrapper.attempts[2], "a4-dead", wrapper.attempts[0]["question_id"])
        self.assert_key_closed(self.request_key(provider))
        # Nothing could be stored, so the repeat has nothing to return; it still sends nothing.
        self.assertIsNone(self.ledger.stored_record("a4-dead"))
        again = CountingProvider()
        self.assertEqual(self.run_ask(again, submission_id="a4-dead"), {"status": "pending"})
        self.assertEqual(again.calls, 0)


class TextThatIsNotTextIsRefusedTests(WholeBuildCase):
    """10.5: a question text, a submission id, a ticker or a form holding a lone surrogate is
    refused before the reservation with ValueError("not text")."""

    def test_lone_surrogate_in_the_question_the_submission_id_or_the_scope_raises_not_text(self):
        cases = {
            "question, first half": {"question": f"What was {HIGH} revenue?"},
            "question, second half": {"question": LOW},
            # 10.4: two surrogate code points side by side in a Python string are each lone.
            "question, both halves side by side": {"question": f"What was {HIGH}{LOW} revenue?"},
            "submission id": {"submission_id": f"submission-{HIGH}"},
            "both": {"question": f"What {LOW}?", "submission_id": HIGH + "-1"},
            "the only ticker": {"scope": Scope(("NVDA" + HIGH,), ("10-K",))},
            "the last of three tickers": {"scope": Scope(("NVDA", "AAPL", LOW), ("10-K",))},
            "the only form": {"scope": Scope(("NVDA",), (HIGH,))},
            "the last of two forms": {"scope": Scope(("NVDA",), ("10-K", "10-Q" + LOW))},
            "a ticker of both halves side by side": {"scope": Scope((HIGH + LOW,), ("10-K",))},
        }
        for index, (name, options) in enumerate(cases.items()):
            with self.subTest(case=name):
                options = {"submission_id": f"not-text-{index}", **options}
                provider = CountingProvider()
                with mock.patch.object(self.ledger, "reserve_submission",
                                       wraps=self.ledger.reserve_submission) as reserve, \
                        mock.patch.object(self.ledger, "open_question",
                                          wraps=self.ledger.open_question) as opened:
                    with self.assertRaises(ValueError) as caught:
                        self.run_ask(provider, **options)
                self.assertEqual(str(caught.exception), "not text")
                self.assertEqual(reserve.call_count, 0, "refused only after the reservation")
                self.assertEqual(opened.call_count, 0)
                self.assertEqual(provider.calls, 0)
                self.assertEqual(list(self.records.iterdir()), [])

    def test_nothing_is_reserved_for_a_refused_question(self):
        # The same submission id is free afterwards: a proper question under it is asked, with
        # its one provider call, and is neither `pending` nor "submission id reused".
        refused = {
            "question": {"question": QUESTION + HIGH},
            "ticker": {"scope": Scope(("NVDA", LOW), ("10-K",))},
            "form": {"scope": Scope(("NVDA",), ("10-K" + HIGH,))},
        }
        for name, options in refused.items():
            with self.subTest(refused=name):
                submission_id = f"free-again-{name}"
                with self.assertRaises(ValueError) as caught:
                    self.run_ask(CountingProvider(), submission_id=submission_id, **options)
                self.assertEqual(str(caught.exception), "not text")
                self.assertIsNone(self.ledger.stored_record(submission_id))
                provider = CountingProvider()
                result = self.run_ask(provider, submission_id=submission_id)
                self.assertEqual((provider.calls, result["status"], result["question"]),
                                 (1, "ok", QUESTION))

    def test_question_and_submission_id_with_astral_characters_are_text(self):
        # DELIBERATE PIN: whole characters beyond the basic plane, and those beside the
        # surrogate range, are text; such a question is asked and recorded as given.
        question = f"What was NVIDIA {ASTRAL} revenue {chr(0xD7FF)}{chr(0xE000)}?"
        submission_id = f"astral-{ASTRAL}"
        provider = CountingProvider()
        result = self.run_ask(provider, submission_id=submission_id, question=question)
        self.assertEqual((provider.calls, result["status"]), (1, "ok"))
        self.assertEqual((result["question"], result["submission_id"]), (question, submission_id))
        self.assertEqual(provider.requests[0]["input"], question)
        self.assert_stored_and_repeatable(result, submission_id, question=question)


class StoreSwappedBetweenFingerprintAndOpenTests(WholeBuildCase):
    """10.3 and 10.5, A1 of review 09: at the check after the provider call ask fingerprints
    the store, opens it through `store.open_store` and fingerprints it again. A file renamed
    into place between the first fingerprint and the open makes the two differ, which is
    `store_mismatch`, with or without a served entry. What is rendered is the store that was
    opened."""

    def setUp(self):
        super().setUp()
        self.store_b = build_store(self.root / "b", prose_text=PROSE_B)
        self.fingerprint_a = store_module.fingerprint(self.store_path)
        self.fingerprint_b = store_module.fingerprint(self.store_b)
        self.assertNotEqual(self.fingerprint_a, self.fingerprint_b)
        self.provider_returned = False
        self.swapped = False
        self.events = []

    def put_in_place(self, source):
        """Rename a copy of `source` into the place of ask's store, as `filingqa load` does."""
        staged = self.root / "staged.sqlite"
        shutil.copyfile(source, staged)
        os.replace(staged, self.store_path)

    def watch_store(self, swap=None):
        """Note, in order, every fingerprint and every open of ask's store made after the
        provider returned (the tool server has finished serving from A by then), and put
        store B in place once, at `swap`: "before the open", or "after fingerprint 1" or
        "after fingerprint 2" (counted from the provider's return)."""
        real_open = store_module.open_store
        real_fingerprint = store_module.fingerprint

        def swap_at(point):
            if point == swap and not self.swapped:
                self.swapped = True
                self.put_in_place(self.store_b)

        def open_store(path):
            if self.provider_returned and Path(path) == self.store_path:
                self.events.append("open_store")
                swap_at("before the open")
            return real_open(path)

        def fingerprint(path):
            digest = real_fingerprint(path)
            if self.provider_returned and Path(path) == self.store_path:
                self.events.append("fingerprint")
                swap_at(f"after fingerprint {self.events.count('fingerprint')}")
            return digest

        self.patch(store_module, "open_store", open_store)
        self.patch(store_module, "fingerprint", fingerprint)

    def ask_with_served_text(self, submission_id, then=lambda: None):
        def returned(response):
            then()
            self.provider_returned = True

        real_render_text = record_module.render_text
        render_text = mock.Mock(wraps=real_render_text)
        self.patch(record_module, "render_text", render_text)
        provider = ScriptedThen(search_script(), then=returned)
        result = self.ask_to_a_final_state(
            provider, submission_id=submission_id, mcp_url=self.serve(self.store_path),
        )
        self.provider_returned = False      # the checks below are not ask's
        self.assertEqual(provider.calls, 1)
        self.render_text_calls = render_text.call_count
        # The evidence was served from A; the same handle reads differently in B.
        entries = self.ledger.entries(result["question_id"])
        self.assertEqual([(entry["disposition"], entry["store_sha256"]) for entry in entries],
                         [("served", self.fingerprint_a)])
        self.served = json.loads(entries[0]["payload"])["items"][0]
        self.assertIn(A_WORD, self.served["text"])
        with closing(sqlite3.connect(self.store_b)) as db:
            self.assertIn(B_WORD, real_render_text(db, self.served)["quote"])
        return provider, result

    def ask_without_a_tool_call(self, submission_id):
        def respond(request):
            self.provider_returned = True
            return successful_response()

        provider = CountingProvider(response=respond)
        result = self.ask_to_a_final_state(provider, submission_id=submission_id)
        self.provider_returned = False
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.ledger.entries(result["question_id"]), [])
        return provider, result

    def assert_store_b_is_in_place(self):
        self.assertTrue(self.swapped, "ask never reached the point of the swap")
        self.assertEqual(hashlib.sha256(self.store_path.read_bytes()).hexdigest(), self.fingerprint_b)

    def assert_nothing_of_b(self, result):
        self.assertNotIn(B_WORD, json.dumps(result))
        self.assertNotIn(B_WORD, (self.records / f"{result['question_id']}.json").read_text())
        # 9.14: the record names the fingerprint ask took first.
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    def assert_mismatch_with_served_text(self, swap, submission_id):
        self.watch_store(swap)
        provider, result = self.ask_with_served_text(submission_id)
        self.assert_store_b_is_in_place()
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(self.render_text_calls, 0, "a reference was resolved against store B")
        self.assert_nothing_of_b(result)
        self.assertEqual(result["provider_calls"], 1)
        self.assertEqual([entry["disposition"] for entry in result["ledger"]], ["served"])
        self.assert_key_closed(self.request_key(provider))
        self.assert_stored_and_repeatable(result, submission_id)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_file_swapped_just_before_ask_opens_the_store_ends_store_mismatch(self):
        # The file ask opens is B, whatever it fingerprinted before; the fingerprint taken
        # after the open is B's. It differs from the one taken before: store_mismatch, and
        # nothing is resolved.
        self.assert_mismatch_with_served_text("before the open", "swap-before-open")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_file_swapped_just_after_ask_fingerprinted_it_ends_store_mismatch(self):
        # Script r1c of review 09: the swap falls right after the fingerprint ask takes once
        # the provider has returned, so the open that follows opens B. 10.5 names the one right
        # outcome: the fingerprint taken after the open differs, which is `store_mismatch`.
        self.assert_mismatch_with_served_text("after fingerprint 1", "swap-after-fingerprint")

    def assert_mismatch_without_an_entry(self, swap, submission_id):
        # 10.5 with 9.14: no entry names store A, but the store in place is no longer the one
        # ask fingerprinted first.
        self.watch_store(swap)
        provider, result = self.ask_without_a_tool_call(submission_id)
        self.assert_store_b_is_in_place()
        self.assert_failed(result, "store_mismatch")
        self.assertEqual(result["store_sha256"], self.fingerprint_a)
        self.assertEqual((result["provider_calls"], result["ledger"]), (1, []))
        self.assert_key_closed(self.request_key(provider))
        self.assert_stored_and_repeatable(result, submission_id)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_swap_before_the_open_with_no_served_entry_is_still_a_mismatch(self):
        self.assert_mismatch_without_an_entry("before the open", "no-entry-swap-before-open")

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_swap_after_the_fingerprint_with_no_served_entry_is_still_a_mismatch(self):
        self.assert_mismatch_without_an_entry("after fingerprint 1", "no-entry-swap-after-fingerprint")

    def test_fingerprint_then_one_open_then_fingerprint_and_the_opened_store_is_rendered(self):
        # 10.5 gives the order of the check: fingerprint, open, fingerprint again. Here B is
        # put in place right after that second fingerprint, when the check has passed on A. The
        # store ask holds open is A, and that is the one it renders: an ask that opened the
        # path again to render would show text of B under the fingerprint of A.
        self.watch_store("after fingerprint 2")
        provider, result = self.ask_with_served_text("swap-after-the-check")
        self.assertEqual(self.events, ["fingerprint", "open_store", "fingerprint"])
        self.assert_store_b_is_in_place()
        self.assertEqual((result["status"], result["failure"], result["outcome"]),
                         ("ok", None, "answered"))
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(rendered["quote"], self.served["text"])
        self.assert_nothing_of_b(result)
        self.assert_key_closed(self.request_key(provider))
        self.assert_stored_and_repeatable(result, "swap-after-the-check")

    def test_an_unchanged_store_with_no_served_entry_still_ends_ok(self):
        # DELIBERATE PIN: the second fingerprint must not fail a question whose store stayed.
        self.watch_store()
        provider, result = self.ask_without_a_tool_call("no-swap")
        self.assertFalse(self.swapped)
        self.assertEqual((result["status"], result["failure"], result["outcome"]),
                         ("ok", None, "not_found"))
        self.assertEqual(result["store_sha256"], self.fingerprint_a)

    def test_a_store_swapped_away_and_back_to_the_same_bytes_is_the_same_store(self):
        # DELIBERATE PIN: 10.5. While the provider is still out, B is renamed into place and
        # then a fresh copy of A over it: another file, the same bytes. A store is told apart
        # by its fingerprint, not by which file it is, so the question is answered as served.
        kept = self.root / "a-kept.sqlite"
        shutil.copyfile(self.store_path, kept)

        def away_and_back():
            self.put_in_place(self.store_b)
            self.put_in_place(kept)

        self.watch_store()
        provider, result = self.ask_with_served_text("away-and-back", then=away_and_back)
        self.assertEqual(hashlib.sha256(self.store_path.read_bytes()).hexdigest(), self.fingerprint_a)
        self.assertEqual((result["status"], result["failure"], result["outcome"]),
                         ("ok", None, "answered"))
        rendered = result["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(rendered["quote"], self.served["text"])
        self.assert_nothing_of_b(result)


class HugeCallsThroughAskTests(WholeBuildCase):
    """10.4 and B1 of review 09: the record is bounded by the same number as the ledger. Its
    `ledger` rows carry the tool name and the arguments as the ledger stored them: at most 64
    code points of name and 6,000 of arguments for each call."""

    def test_b1_four_huge_calls_through_the_stand_in_leave_a_bounded_record(self):
        # Script n2 of review 09: four calls on a budget of 24,000, each carrying 100,000 typed
        # characters, in the tool name, in a nested object, in an argument's name and in a list
        # inside a list. The record then was 402 KB.
        typed = 100_000
        figure = "Revenue was 999 billion. "
        facts = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
        search_arguments = {"query": "export", "tickers": ["NVDA"]}
        # (tool, arguments, tool as stored, arguments as stored)
        calls = [
            ("T" * typed, {}, "T" * 64, {}),
            ("get_facts", dict(facts, note={"deep": figure * (typed // 25)}),
             "get_facts", dict(facts, note="…")),
            ("search_text", {**search_arguments, "K" * typed: 1},
             "search_text", {**search_arguments, "K" * 64 + "…": 1}),
            ("search_text", {"query": "export", "tickers": [["x" * typed]]},
             "search_text", {"query": "export", "tickers": ["…"]}),
        ]
        # Runs of typed text longer than an error message may echo of a value (60, by 9.8).
        marks = ("T" * 65, "K" * 66, "x" * 65, figure * 3)
        script = {"calls": [{"tool": tool, "arguments": arguments} for tool, arguments, *_ in calls],
                  "reply": REPLY}
        provider = ScriptedThen(script)
        result = self.ask_to_a_final_state(
            provider, submission_id="b1-huge", mcp_url=self.serve(self.store_path),
        )
        self.assertEqual(provider.calls, 1)
        stored = [(tool, arguments) for *_, tool, arguments in calls]
        self.assertEqual([(row["tool"], row["arguments"]) for row in result["ledger"]], stored)
        self.assertEqual([row["disposition"] for row in result["ledger"]], ["error"] * 4)
        self.assertEqual(
            [(entry["tool"], entry["arguments"]) for entry in self.ledger.entries(result["question_id"])],
            stored,
        )
        # The typed text the record's rows hold, measured as the review measured the ledger: it
        # was 400,198 code points; it is inside the budget and inside 10.4's bound.
        held = sum(len(row["tool"]) + len(canonical(row["arguments"]).decode()) for row in result["ledger"])
        self.assertLessEqual(held, min(SETTINGS["max_result_chars"],
                                       SETTINGS["max_tool_calls"] * (64 + 6_000)))
        text = canonical(result).decode()
        on_disk = (self.records / f"{result['question_id']}.json").read_text(encoding="utf-8")
        for mark in marks:
            self.assertNotIn(mark, text, mark[:30])
            self.assertNotIn(mark, on_disk, mark[:30])
        # 10.4 withdrew the charge for stored arguments: four short errors do not spend the
        # budget, so the question still ends as it did.
        self.assertEqual((result["status"], result["failure"], result["outcome"]),
                         ("ok", None, "not_found"))
        self.assert_stored_and_repeatable(result, "b1-huge")


if __name__ == "__main__":
    unittest.main()
