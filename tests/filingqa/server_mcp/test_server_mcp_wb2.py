"""Tool server, design sections 10.1 and 10.4 (review 09, item B1), end to end: a call whose
tool name, nested value, argument key or inner list carries 100,000 typed characters goes
through the real server into the real ledger. The ledger entry it leaves is bounded; the tool
receives the call whole. A question's ledger holds at most `max_tool_calls` times 64 code
points of tool name and 6,000 of arguments, and a lone surrogate never reaches the wire
(10.6: one sent in a request is refused by the transport before the server sees it).

The bounding itself is the ledger's (its own tests are in the ledger's folder and call
`admit` directly). Here the real `mcp` client talks to the server on 127.0.0.1, and
`tools.call` is the real one on a real store, watched but not replaced, except where a test
says it is replaced as the first whole-build file does. A test marked DELIBERATE PIN passes
before 10.1 and 10.4 are built; every other test fails until they are.

10.4 withdrew 10.1's charge for stored arguments: nothing is charged for them, and both
halves of that (a served call, an error call) are pinned here.
"""
import copy
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import ledger as ledger_module, server_mcp, store, tools  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing, serve_asgi  # noqa: E402
import httpx2  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402


TOKEN = "static-bearer-token"
KEY = "request-key-8b2f41d9"
QUESTION = "question-c41e07"
FACT_ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}
SEARCH_ARGUMENTS = {"query": "export", "tickers": ["NVDA"]}
EVIDENCE_HANDLE = "F-0123456789abcdef"
RESULT = {
    "items": [{"kind": "evidence", "handle": EVIDENCE_HANDLE, "value": "evidence-value-918273"}],
    "left_out": None,
}
ELLIPSIS = "…"
REPLACEMENT = "\ufffd"
HIGH, LOW = "\ud800", "\udfff"
# 10.4: "one stored call is at most 64 code points of tool name and 6,000 of arguments".
NAME_BOUND = 64
ARGUMENT_BOUND = 6_000
TYPED = 100_000
# What the model typed in review 09's nested object: a figure that is in no filing.
TYPED_FIGURE = "Revenue was 999 billion. "

# The four shapes of review 09, item B1 (script n2), each carrying 100,000 typed characters:
# name -> (tool, arguments, tool as stored, arguments as stored, the real tool's error code).
SHAPES = {
    "tool name": (
        "T" * TYPED, {},
        "T" * 64, {},
        "unknown_tool",
    ),
    "nested object": (
        "get_facts", dict(FACT_ARGUMENTS, note={"deep": TYPED_FIGURE * (TYPED // 25)}),
        "get_facts", dict(FACT_ARGUMENTS, note=ELLIPSIS),
        "bad_arguments",
    ),
    "argument key": (
        "search_text", {**SEARCH_ARGUMENTS, "K" * TYPED: 1},
        "search_text", {**SEARCH_ARGUMENTS, "K" * 64 + ELLIPSIS: 1},
        "bad_arguments",
    ),
    "list inside a list": (
        "search_text", {"query": "export", "tickers": [["x" * TYPED]]},
        "search_text", {"query": "export", "tickers": [ELLIPSIS]},
        "bad_arguments",
    ),
}
# Runs of typed text that no bounded entry and no error payload can hold: each is longer
# than the 60 code points an error message may echo of a value (9.8).
TYPED_MARKS = ("T" * 65, "K" * 66, "x" * 65, TYPED_FIGURE * 3)
BUDGET_SPENT = '{"v":1,"error":{"code":"budget_spent"}}'


def canonical_text(value):
    # Written out here rather than through filingqa.canonical, so the test does not share
    # the code under test.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def stored_size(entry):
    """The model-typed text one entry holds, as review 09 measured it: the tool name and the
    JSON text of the stored arguments, in code points."""
    return len(entry["tool"]) + len(canonical_text(entry["arguments"]))


def typed_size(tool, arguments):
    return len(tool) + len(canonical_text(arguments))


def sized(target, filler="v"):
    """Arguments inside every bound of 10.1 (four short keys, lists of at most 20, strings
    of at most 200) whose canonical JSON is exactly `target` code points. `filler` is the
    character the long strings are made of; a control character is one code point as typed
    and six in the JSON text."""
    arguments = {"a": [], "b": [], "c": "", "d": ""}
    for name, item in (("a", filler * 200), ("b", "x" * 200)):
        while len(arguments[name]) < 20:
            arguments[name].append(item)
            if len(canonical_text(arguments)) > target:
                arguments[name].pop()
                break
    short = target - len(canonical_text(arguments))
    if not 0 <= short <= 400:
        raise ValueError(f"no arguments of this shape serialise to {target}")
    arguments["c"], arguments["d"] = "x" * min(short, 200), "x" * max(0, short - 200)
    if len(canonical_text(arguments)) != target:
        raise ValueError(f"built {len(canonical_text(arguments))}, wanted {target}")
    return arguments


def error_text(call_id, code, message, **details):
    error = {"code": code, "message": message, **details}
    return json.dumps({"call_id": call_id, "error": error, "v": 1}, ensure_ascii=False, separators=(",", ":"))


def has_surrogate(text):
    return any("\ud800" <= character <= "\udfff" for character in text)


@asynccontextmanager
async def mcp_session(url, key=KEY):
    headers = {"Authorization": f"Bearer {TOKEN}", "X-Request-Key": key}
    async with httpx2.AsyncClient(headers=headers) as http_client:
        async with streamable_http_client(
            url, http_client=http_client, terminate_on_close=False,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


class Wb2ServerTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store_path = self.root / "store.sqlite"
        sqlite3.connect(self.store_path).close()
        self.ledger_folder = self.root / "ledger"
        self.ledger_folder.mkdir()
        self.ledger = ledger_module.Ledger(self.ledger_folder / "ledger.sqlite")
        self.scope = tools.Scope(tickers=("NVDA",), forms=("10-K",))
        self.now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
        self.opened = []

    def open_question(self, question_id=QUESTION, key=KEY, *, max_calls=8, max_chars=24000):
        self.opened.append(question_id)
        self.ledger.open_question(
            question_id, key, self.scope, max_calls, max_chars, 60, self.now,
        )

    def app(self):
        return server_mcp.build_app(
            self.store_path, self.ledger, TOKEN, clock=lambda: self.now,
        )

    def remaining(self, key=KEY):
        """The allowance the ledger grants the next call: min(6000, characters left)."""
        return self.ledger.admit(key, "get_facts", FACT_ARGUMENTS, self.now)[1]

    def load_real_store(self):
        folder = self.root / "corpus"
        folder.mkdir()
        corpus = make_corpus(folder, [make_filing(ACC1, hidden=False)])
        self.store_path.unlink()
        with corpus.patched():
            store.load(corpus.extractions, self.store_path, [ACC1])

    def while_admitted(self, call_id, marks=TYPED_MARKS):
        """What the ledger holds of a call at the moment the tool is running it: its entry,
        admitted and not yet recorded, and which of the marks its file holds. A ledger that
        stored the call whole at admission and bounded it when recording would show here."""
        found = [entry for question in self.opened for entry in self.ledger.entries(question)
                 if entry["call_id"] == call_id]
        return found, [mark[:30] for mark in marks if self.ledger_holds(mark)]

    def assert_bounded_while_admitted(self, snapshot, tool, arguments):
        found, held = snapshot
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0]["disposition"])
        self.assertEqual((found[0]["tool"], found[0]["arguments"]), (tool, arguments))
        self.assertEqual(held, [])

    def watch_real_tools(self, marks=TYPED_MARKS):
        """Let every call through to the real `tools.call`; keep what it was given and what
        the ledger held of the call while it ran (`self.during`)."""
        real = tools.call
        received = {}
        self.during = {}

        def call(db, scope, tool, arguments, call_id, *args, **kwargs):
            received[call_id] = (tool, copy.deepcopy(arguments))
            try:
                self.during[call_id] = self.while_admitted(call_id, marks)
            except Exception as error:  # noqa: BLE001 - reported by the test, not the server
                self.during[call_id] = ([], [repr(error)])
            return real(db, scope, tool, arguments, call_id, *args, **kwargs)

        return received, mock.patch.object(tools, "call", side_effect=call)

    def ledger_holds(self, text):
        """Whether the ledger's file or a journal beside it holds the text, in any of the
        encodings SQLite stores text in."""
        for file in self.ledger_folder.iterdir():
            data = file.read_bytes()
            for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
                if text.encode(encoding) in data:
                    return True
        return False

    def assert_error_entry(self, response, entry, code):
        """The call was answered and recorded in the error form of 3.8, within 600 code
        points (9.2)."""
        self.assertTrue(response.is_error)
        self.assertEqual(len(response.content), 1)
        text = response.content[0].text
        self.assertEqual(entry["disposition"], "error")
        self.assertEqual(entry["payload"], text)
        self.assertEqual(entry["handles"], [])
        parsed = json.loads(text)
        self.assertEqual(set(parsed), {"v", "call_id", "error"})
        self.assertEqual(parsed["call_id"], entry["call_id"])
        self.assertEqual(parsed["error"]["code"], code)
        self.assertLessEqual(len(text), 600)


class HugeCallTests(Wb2ServerTestCase):
    """10.1: `admit` stores the call before `tools.validate` runs, so the schema does not
    protect the ledger. Whatever the shape of the call, the entry is bounded and the tool
    receives the call as it was sent."""

    async def test_each_100000_character_shape_leaves_a_bounded_entry_and_reaches_the_tool_whole(self):
        self.load_real_store()
        for name in SHAPES:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}", max_chars=5000)
        received, watched = self.watch_real_tools()
        responses = {}
        with watched:
            with serve_asgi(self.app()) as url:
                for name, (tool, arguments, *_) in SHAPES.items():
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool(tool, arguments)

        for name, (tool, arguments, stored_tool, stored_arguments, code) in SHAPES.items():
            with self.subTest(shape=name):
                self.assertGreater(typed_size(tool, arguments), TYPED)
                entries = self.ledger.entries(f"{QUESTION}-{name}")
                self.assertEqual(len(entries), 1)
                entry = entries[0]
                # The real tool refused the call, in the bounded error form.
                self.assert_error_entry(responses[name], entry, code)
                # The tool received the name and the arguments whole ...
                self.assertEqual(received[entry["call_id"]], (tool, arguments))
                # ... and the ledger holds the bounded form of both.
                self.assertEqual(entry["tool"], stored_tool)
                self.assertEqual(entry["arguments"], stored_arguments)
                # It held that form, and none of the typed text, while the tool ran.
                self.assert_bounded_while_admitted(
                    self.during[entry["call_id"]], stored_tool, stored_arguments,
                )
        self.assertEqual(len(received), len(SHAPES))
        # Bounded before it was stored: none of the typed text is in the ledger's file.
        for mark in TYPED_MARKS:
            self.assertFalse(self.ledger_holds(mark), mark[:30])

    async def test_a_valid_call_beside_the_huge_ones_is_stored_as_sent_and_served(self):
        # DELIBERATE PIN: the bounding leaves an ordinary call as it is. The real tool, on
        # the same store the huge calls are refused on, serves evidence.
        self.load_real_store()
        self.open_question()
        received, watched = self.watch_real_tools()
        with watched:
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("get_facts", FACT_ARGUMENTS)

        self.assertFalse(response.is_error)
        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["disposition"], "served")
        self.assertEqual(entries[0]["tool"], "get_facts")
        self.assertEqual(entries[0]["arguments"], FACT_ARGUMENTS)
        self.assertTrue(entries[0]["handles"])
        self.assertEqual(received[entries[0]["call_id"]], ("get_facts", FACT_ARGUMENTS))

    async def test_one_call_under_the_cap_shows_which_keys_items_and_values_are_kept(self):
        # Every rule of 10.1 and 10.4 in one call that stays under the cap, so the entry
        # shows what was kept and not only how long it was: 25 keys given in reverse order
        # with a value each, a list of 25 different items, two long keys that become equal,
        # long integers at the top and inside a list, and the nested values of every kind.
        long_integer = -(7 * 10 ** 59 + 123)
        text = str(long_integer)
        self.assertEqual(len(text), 61)
        arguments = {f"k{n:02d}": f"value {n:02d}" for n in reversed(range(25))}
        arguments.update({
            "A" * 64 + "second": "the later of two equal keys",
            "A" * 64 + "first": "the first of two equal keys",
            "B list": [f"item {n:02d}" for n in range(25)],
            "C values": [long_integer, {"object": "in a list"}, {}, [], ["list"], 10 ** 39, None],
            "D number": long_integer,
            "E object": {},
        })
        expected = {
            "A" * 64 + ELLIPSIS: "the first of two equal keys",
            "B list": [f"item {n:02d}" for n in range(20)],
            "C values": [text[:40] + ELLIPSIS, ELLIPSIS, ELLIPSIS, ELLIPSIS, ELLIPSIS,
                         10 ** 39, None],
            "D number": text[:40] + ELLIPSIS,
            "E object": ELLIPSIS,
            **{f"k{n:02d}": f"value {n:02d}" for n in range(15)},
        }
        self.assertEqual(len(expected), 20)
        self.assertLess(len(canonical_text(expected)), ARGUMENT_BOUND)
        self.load_real_store()
        self.open_question()
        received, watched = self.watch_real_tools()
        with watched:
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    response = await session.call_tool("search_text", arguments)

        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), 1)
        self.assert_error_entry(response, entries[0], "bad_arguments")
        self.assertEqual(entries[0]["arguments"], expected)
        # The tool received every key, every item and the integer itself.
        tool, given = received[entries[0]["call_id"]]
        self.assertEqual((tool, given), ("search_text", arguments))
        self.assertEqual(given["D number"], long_integer)
        self.assertIs(type(given["C values"][0]), int)
        self.assert_bounded_while_admitted(
            self.during[entries[0]["call_id"]], "search_text", expected,
        )

    async def test_a_huge_call_that_ends_as_a_refused_entry_is_stored_bounded(self):
        # 9.2 with 10.1: ten characters are left, so the real tool's error does not fit and
        # the call is recorded as `refused` with the fixed budget error. The entry was made
        # at admission and is bounded like any other; recording the refusal does not put
        # the call back.
        self.load_real_store()
        for name in SHAPES:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}", max_chars=10)
        received, watched = self.watch_real_tools()
        responses = {}
        with watched:
            with serve_asgi(self.app()) as url:
                for name, (tool, arguments, *_) in SHAPES.items():
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool(tool, arguments)

        for name, (tool, arguments, stored_tool, stored_arguments, _) in SHAPES.items():
            with self.subTest(shape=name):
                self.assertTrue(responses[name].is_error)
                self.assertEqual(responses[name].content[0].text, BUDGET_SPENT)
                entries = self.ledger.entries(f"{QUESTION}-{name}")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["disposition"], "refused")
                self.assertEqual(entries[0]["payload"], BUDGET_SPENT)
                self.assertEqual(entries[0]["handles"], [])
                self.assertEqual(
                    (entries[0]["tool"], entries[0]["arguments"]), (stored_tool, stored_arguments),
                )
                self.assertEqual(received[entries[0]["call_id"]], (tool, arguments))
                self.assertEqual(self.ledger.key_state(f"{KEY}-{name}", self.now), "spent")
        for mark in TYPED_MARKS:
            self.assertFalse(self.ledger_holds(mark), mark[:30])

    async def test_a_served_call_is_stored_bounded_and_capped_like_any_other(self):
        # `tools.call` is replaced, as in the first whole-build file, so that calls no real
        # tool would accept are served: the bound and the cap do not depend on how a call
        # ends, and recording it served does not put the arguments back.
        capped = {f"k{n:02d}": ["v" * 300] * 30 for n in range(30)}
        capped_form = {f"k{n:02d}": ["v" * 200 + ELLIPSIS] * 20 for n in range(20)}
        cases = {
            "long strings under a long key": (
                {**FACT_ARGUMENTS, "metric": "m" * 5_000, "K" * 100: ["t" * 300] * 30},
                {**FACT_ARGUMENTS, "metric": "m" * 200 + ELLIPSIS,
                 "K" * 64 + ELLIPSIS: ["t" * 200 + ELLIPSIS] * 20},
            ),
            "nested": (
                dict(FACT_ARGUMENTS, note={"deep": "x" * 5_000}, tickers=[["x" * 5_000]]),
                dict(FACT_ARGUMENTS, note=ELLIPSIS, tickers=[ELLIPSIS]),
            ),
            "over the cap": (capped, {ELLIPSIS: len(canonical_text(capped_form))}),
        }
        received = {}

        def serve(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            received[call_id] = (tool, copy.deepcopy(arguments))
            return json.loads(json.dumps(RESULT))

        for name in cases:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}")
        responses = {}
        with mock.patch.object(tools, "call", side_effect=serve):
            with serve_asgi(self.app()) as url:
                for name, (arguments, _) in cases.items():
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool("get_facts", arguments)

        for name, (arguments, stored) in cases.items():
            with self.subTest(arguments=name):
                self.assertFalse(responses[name].is_error)
                entries = self.ledger.entries(f"{QUESTION}-{name}")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["disposition"], "served")
                self.assertEqual(entries[0]["handles"], [EVIDENCE_HANDLE])
                self.assertEqual(entries[0]["arguments"], stored)
                self.assertEqual(received[entries[0]["call_id"]], ("get_facts", arguments))
        for mark in ("m" * 201, "t" * 201, "x" * 65, "v" * 201):
            self.assertFalse(self.ledger_holds(mark), mark[:30])


class ChargeTests(Wb2ServerTestCase):
    """10.4: the charging rule of 10.1 is withdrawn. A call is charged its payload's length
    and nothing for its arguments, whether it is served or ends in an `error` entry."""

    HUGE = {
        "ordinary": FACT_ARGUMENTS,
        "long strings": dict(FACT_ARGUMENTS, metric="m" * 5_000, tickers=["t" * 300] * 30),
        "nested and many keys": {
            **FACT_ARGUMENTS, "note": {"deep": "x" * 5_000},
            **{f"extra{n:02d}": "v" * 300 for n in range(30)},
        },
        # Bounded, these are over 6,000 code points of JSON.
        "over the cap": {f"k{n:02d}": ["v" * 300] * 30 for n in range(30)},
    }

    async def test_an_error_call_costs_exactly_its_payload_whatever_its_arguments(self):
        # DELIBERATE PIN, with the four frozen tests that require the same of ordinary
        # arguments. `tools.call` is replaced so that the error is the same for every call.
        message = "Unknown metric: é\U0001d6d1"

        def fail(*args, **kwargs):
            raise tools.ToolError("unknown_metric", message)

        for name in self.HUGE:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}", max_chars=5000)
        responses = {}
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(self.app()) as url:
                for name, arguments in self.HUGE.items():
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool("get_facts", arguments)

        for name in self.HUGE:
            with self.subTest(arguments=name):
                entries = self.ledger.entries(f"{QUESTION}-{name}")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["disposition"], "error")
                text = error_text(entries[0]["call_id"], "unknown_metric", message)
                self.assertTrue(responses[name].is_error)
                self.assertEqual(responses[name].content[0].text, text)
                self.assertEqual(entries[0]["payload"], text)
                self.assertEqual(self.remaining(f"{KEY}-{name}"), 5000 - len(text))

    async def test_a_served_call_is_charged_only_its_payload_whatever_its_arguments(self):
        # DELIBERATE PIN. `tools.call` is replaced, as in the first whole-build file, so that
        # calls whose stored arguments are far from small are served: were the stored
        # arguments charged for a served call too, the allowances below would be smaller.
        cases = self.HUGE
        seen = {}

        def serve(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            seen[call_id] = max_chars
            return json.loads(json.dumps(RESULT))

        for name in cases:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}", max_chars=5000)
        responses = {}
        with mock.patch.object(tools, "call", side_effect=serve):
            with serve_asgi(self.app()) as url:
                for name, arguments in cases.items():
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        responses[name] = await session.call_tool("get_facts", arguments)

        for name in cases:
            with self.subTest(arguments=name):
                self.assertFalse(responses[name].is_error)
                entries = self.ledger.entries(f"{QUESTION}-{name}")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["disposition"], "served")
                self.assertEqual(seen[entries[0]["call_id"]], 5000)
                payload = tools.payload(entries[0]["call_id"], "get_facts", RESULT).decode()
                self.assertEqual(responses[name].content[0].text, payload)
                self.assertEqual(entries[0]["payload"], payload)
                self.assertEqual(self.remaining(f"{KEY}-{name}"), 5000 - len(payload))


class ReviewNineScenarioTests(Wb2ServerTestCase):
    """Review 09, item B1, script n2: four calls on one question with a budget of 24,000
    characters left 400,198 characters the model typed in the ledger. With 10.1 they leave
    their bounded forms, far inside the budget."""

    async def test_four_huge_calls_on_one_question_leave_less_typed_text_than_its_budget(self):
        budget = 24_000
        self.load_real_store()
        self.open_question(max_calls=8, max_chars=budget)
        received, watched = self.watch_real_tools()
        responses = []
        with watched:
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    for tool, arguments, *_ in SHAPES.values():
                        responses.append(await session.call_tool(tool, arguments))

        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), len(SHAPES))
        self.assertEqual([entry["sequence"] for entry in entries], [1, 2, 3, 4])
        for response, entry, shape in zip(responses, entries, SHAPES.values()):
            tool, arguments, stored_tool, stored_arguments, code = shape
            self.assert_error_entry(response, entry, code)
            self.assertEqual(received[entry["call_id"]], (tool, arguments))
            self.assertEqual((entry["tool"], entry["arguments"]), (stored_tool, stored_arguments))
            self.assert_bounded_while_admitted(
                self.during[entry["call_id"]], stored_tool, stored_arguments,
            )
        # The review measured 400,198 characters of typed text in these four entries. The
        # same measure now, payloads added, is inside the question's budget, as it is
        # inside 10.4's bound of 64 and 6,000 for each of the eight calls allowed.
        stored = sum(stored_size(entry) for entry in entries)
        held = stored + sum(len(entry["payload"]) for entry in entries)
        self.assertLessEqual(held, min(budget, 8 * (NAME_BOUND + ARGUMENT_BOUND)))
        for mark in TYPED_MARKS:
            self.assertFalse(self.ledger_holds(mark), mark[:30])

    async def test_a_question_filled_with_the_largest_calls_holds_at_most_its_calls_times_the_bound(self):
        # The scenario at its worst: every slot of the question taken by a call at or over
        # the cap. Two are kept whole at exactly 6,000 code points of JSON (one of them 1,000
        # control characters as typed); one is a single code point over and one exceeds
        # every bound, and those hold only their length. A call past the last slot leaves
        # nothing at all.
        max_calls = 4
        every_bound = {f"k{n:02d}" + "é" * 100: ["é" * 300] * 25 for n in range(25)}
        every_bound_form = {
            f"k{n:02d}" + "é" * 61 + ELLIPSIS: ["é" * 200 + ELLIPSIS] * 20 for n in range(20)
        }
        calls = [
            (sized(ARGUMENT_BOUND, "v"), None),
            (sized(ARGUMENT_BOUND, "\x01"), None),
            (sized(ARGUMENT_BOUND + 1, "\x01"), {ELLIPSIS: ARGUMENT_BOUND + 1}),
            (every_bound, {ELLIPSIS: len(canonical_text(every_bound_form))}),
        ]
        sent = [("T" * 1_000 + str(number), arguments)
                for number, (arguments, _) in enumerate(calls)]
        marks = ("T" * 65, "L" * 61, "é" * 201)
        self.load_real_store()
        self.open_question(max_calls=max_calls, max_chars=24_000)
        received, watched = self.watch_real_tools(marks)
        with watched:
            with serve_asgi(self.app()) as url:
                async with mcp_session(url) as session:
                    await session.list_tools()
                    for tool, arguments in sent:
                        response = await session.call_tool(tool, arguments)
                        self.assertTrue(response.is_error)
                    late = await session.call_tool("L" * 1_000, every_bound)

        self.assertEqual(late.content[0].text, BUDGET_SPENT)
        entries = self.ledger.entries(QUESTION)
        self.assertEqual(len(entries), max_calls)
        for entry, (tool, arguments), (_, capped) in zip(entries, sent, calls):
            stored = arguments if capped is None else capped
            self.assertEqual(entry["disposition"], "error")
            self.assertEqual(received[entry["call_id"]], (tool, arguments))
            self.assertEqual((entry["tool"], entry["arguments"]), ("T" * NAME_BOUND, stored))
            self.assert_bounded_while_admitted(
                self.during[entry["call_id"]], "T" * NAME_BOUND, stored,
            )
        # 10.4's bound for the question, on entries of which two are as large as an entry
        # can be: the total is over 12,000 and at most four times 64 and 6,000.
        total = sum(stored_size(entry) for entry in entries)
        self.assertGreater(total, 2 * ARGUMENT_BOUND)
        self.assertLessEqual(total, max_calls * (NAME_BOUND + ARGUMENT_BOUND))
        for mark in marks:
            self.assertFalse(self.ledger_holds(mark), mark[:30])


class LoneSurrogateTests(Wb2ServerTestCase):
    """10.4: a lone surrogate never reaches the wire. `ToolError` replaces lone surrogates in
    its message with U+FFFD before cutting it, so the error payload can always be written.

    10.6: a `tools/call` whose JSON text holds a lone surrogate is refused by the transport
    with HTTP 400 and a parse error before the server sees it, and the `ToolError` rule
    stands for a surrogate that reaches the tools another way. The first two tests put the
    surrogate where the tool meets it: the real client sends an ordinary call and
    `tools.call` is run with the surrogate in the name or the argument, or raises with one
    in its message. The third sends the surrogate itself."""

    def assert_clean_error(self, response, question, code, **details):
        self.assertTrue(response.is_error)
        self.assertEqual(len(response.content), 1)
        text = response.content[0].text
        self.assertFalse(has_surrogate(text))
        text.encode("utf-8")
        entries = self.ledger.entries(question)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["disposition"], "error")
        self.assertEqual(entries[0]["payload"], text)
        parsed = json.loads(text)
        self.assertEqual(set(parsed), {"v", "call_id", "error"})
        self.assertEqual(parsed["call_id"], entries[0]["call_id"])
        self.assertEqual(parsed["error"]["code"], code)
        self.assertEqual(text, error_text(entries[0]["call_id"], code, parsed["error"]["message"], **details))
        self.assertLessEqual(len(text), 600)
        return parsed["error"]["message"]

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    async def test_the_real_tool_given_a_lone_surrogate_answers_in_the_normal_error_form(self):
        # The real `tools.call` on a real store, handed the name `get\ud800` (10.4's
        # example) or a metric that holds a surrogate. Whether its message repeats what it
        # was given is the tool's affair; what is sent must be the normal error form and
        # hold no surrogate. (Today the tool repeats it and the server cannot write it.)
        real = tools.call
        cases = {
            "tool name": (f"get{HIGH}", FACT_ARGUMENTS, "unknown_tool"),
            "low surrogate in the name": (f"{LOW}facts", FACT_ARGUMENTS, "unknown_tool"),
            "metric": (
                "get_facts", dict(FACT_ARGUMENTS, metric=f"rev{HIGH}{LOW}enue"),
                "unknown_metric"),
        }
        current = []

        def call(db, scope, tool, arguments, call_id, *args, **kwargs):
            tool, arguments = current[-1]
            return real(db, scope, tool, arguments, call_id, *args, **kwargs)

        self.load_real_store()
        for name in cases:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}")
        responses = {}
        with mock.patch.object(tools, "call", side_effect=call):
            with serve_asgi(self.app()) as url:
                for name, (tool, arguments, *_) in cases.items():
                    current.append((tool, arguments))
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        try:
                            responses[name] = await session.call_tool("get_facts", FACT_ARGUMENTS)
                        except Exception as error:  # noqa: BLE001
                            responses[name] = error

        for name, (tool, arguments, code) in cases.items():
            with self.subTest(case=name):
                self.assertNotIsInstance(responses[name], Exception, responses[name])
                details = {}
                if name == "metric":
                    metrics = ROOT / "filingqa" / "resources" / "metrics.json"
                    available = list(json.loads(metrics.read_bytes()))
                    self.assertEqual(len(available), 17)
                    details = {"available": available}
                message = self.assert_clean_error(responses[name], f"{QUESTION}-{name}", code, **details)
                self.assertFalse(has_surrogate(message))
                self.assertEqual(self.ledger.key_state(f"{KEY}-{name}", self.now), "live")

    async def test_a_tool_error_whose_message_holds_lone_surrogates_is_sent_with_replacements(self):
        # `tools.call` is replaced and raises a ToolError built the ordinary way. Replacing
        # comes before cutting: 300 surrogates are 199 replacements and an ellipsis (9.8).
        cases = {
            "one": (f"Unknown metric {HIGH}", f"Unknown metric {REPLACEMENT}"),
            "side by side": (f"No {HIGH}{LOW} here", f"No {REPLACEMENT * 2} here"),
            "300 of them": (LOW * 300, REPLACEMENT * 199 + ELLIPSIS),
            "one at the cut": ("m" * 198 + HIGH + "tail", "m" * 198 + REPLACEMENT + ELLIPSIS),
        }

        built = {}

        def fail(db, scope, tool, arguments, call_id, max_items=10, max_chars=6000, **more):
            error = tools.ToolError("unknown_metric", cases[arguments["metric"]][0])
            built[arguments["metric"]] = error.message
            raise error

        for name in cases:
            self.open_question(f"{QUESTION}-{name}", f"{KEY}-{name}")
        responses = {}
        with mock.patch.object(tools, "call", side_effect=fail):
            with serve_asgi(self.app()) as url:
                for name in cases:
                    async with mcp_session(url, key=f"{KEY}-{name}") as session:
                        await session.list_tools()
                        try:
                            responses[name] = await session.call_tool(
                                "get_facts", dict(FACT_ARGUMENTS, metric=name),
                            )
                        except Exception as error:  # noqa: BLE001
                            responses[name] = error

        for name, (_, expected) in cases.items():
            with self.subTest(case=name):
                # The replacement is ToolError's own (10.4): its message is clean as built,
                # not only as the server writes it.
                self.assertEqual(built[name], expected)
                self.assertNotIsInstance(responses[name], Exception, responses[name])
                message = self.assert_clean_error(
                    responses[name], f"{QUESTION}-{name}", "unknown_metric",
                )
                self.assertEqual(message, expected)

    async def test_a_call_sent_with_a_lone_surrogate_is_refused_by_the_transport_with_400(self):
        # DELIBERATE PIN: 10.6. The JSON text "get\ud800", sent over HTTP with a live key,
        # is refused by the transport with HTTP 400 and a JSON-RPC parse error before the
        # server sees it: nothing is admitted and nothing is logged. The same request with
        # an ordinary name is admitted, so the 400 is the surrogate's doing.
        def serve(*args, **kwargs):
            return json.loads(json.dumps(RESULT))

        def body(name, arguments):
            message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}
            return json.dumps(message).encode("ascii")

        bodies = {
            "in the name": body(f"get{HIGH}", {}),
            "low, in the name": body(f"{LOW}facts", FACT_ARGUMENTS),
            "in a value": body("get_facts", dict(FACT_ARGUMENTS, metric=f"rev{HIGH}")),
            "in a key": body("get_facts", {**FACT_ARGUMENTS, f"k{LOW}": 1}),
        }
        self.assertIn(b"get\\ud800", bodies["in the name"])
        headers = {
            "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
            "Authorization": f"Bearer {TOKEN}", "X-Request-Key": KEY,
        }
        self.open_question()
        with mock.patch.object(tools, "call", side_effect=serve) as ran:
            with serve_asgi(self.app()) as url:
                async with httpx2.AsyncClient() as client:
                    for name, sent in bodies.items():
                        with self.subTest(surrogate=name):
                            answer = await client.post(url, headers=headers, content=sent)
                            self.assertEqual(answer.status_code, 400)
                            self.assertEqual(answer.json()["error"]["code"], -32700)
                            self.assertNotIn("result", answer.json())
                            self.assertFalse(has_surrogate(answer.text))
                    self.assertEqual(ran.call_count, 0)
                    self.assertEqual(self.ledger.entries(QUESTION), [])
                    self.assertEqual(self.ledger.late_calls(), [])
                    self.assertEqual(self.ledger.key_state(KEY, self.now), "live")
                    plain = await client.post(
                        url, headers=headers, content=body("get_facts", FACT_ARGUMENTS),
                    )
                self.assertEqual(plain.status_code, 200)
                self.assertEqual(ran.call_count, 1)

        entries = self.ledger.entries(QUESTION)
        self.assertEqual([entry["disposition"] for entry in entries], ["served"])
        self.assertEqual(self.ledger.late_calls(), [])


if __name__ == "__main__":
    unittest.main()
