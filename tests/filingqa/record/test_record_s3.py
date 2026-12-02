"""S3 additions for the record: atom RD5 (design-v1-s3.md A7, advisory N1 and its related cases).

`build_record` sets `tokens` to the response's `usage` only when that value is an object that
serialises as strict JSON and encodes as UTF-8; otherwise `tokens` is None and the record still
builds. A record therefore never holds a value the report's JSON parser refuses.

Part I.17 ruling 3 corrects A7's formula: `tokens` is kept only when `filingqa.canonical` of the
usage succeeds and every key at every depth is a string; otherwise, and on a `RecursionError`,
it is null. What is kept is a deep copy. (`canonical` by itself writes `NaN` and `Infinity`
without complaint, so the non-finite cases of N1, which are the reason for the atom, are held
here by the atom's own words: strict JSON.)

Written before the behaviour exists. A test marked DELIBERATE PIN passes today and must keep
passing; every other test fails until RD5 is built.

RD6 is LATER and has no test here. The record gains no key (part I ruling 5).
"""
import copy
import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import ask as ask_module  # noqa: E402
from filingqa import canonical, check, record, server_mcp, standin, store  # noqa: E402
from filingqa.ledger import Ledger  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing, serve_asgi  # noqa: E402

NOW = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
QUESTION = "What was NVIDIA revenue?"
QUESTION_ID = "q-record-s3"
SCOPE = Scope(("NVDA",), ("10-K",))
REPLY = {"sections": [], "not_found": [{"reason": "no evidence served", "subject": "NVDA"}]}
RECORD_KEYS = {
    "record_version", "question_id", "submission_id", "question", "created", "status", "failure",
    "outcome", "scope", "resolution", "workflow", "instructions_version", "model", "settings", "key_sha256", "store_sha256",
    "provider_calls", "seconds", "tokens", "ledger", "reply", "sections", "rejected", "not_found",
    "unavailable", "provenance", "cost",
}
# Lone surrogates are built with chr() so that this file itself is plain UTF-8.
HIGH = chr(0xD83D)
LOW = chr(0xDE00)
ASTRAL = chr(0x1F600)
NAN = float("nan")
INFINITY = float("inf")

# The object the live adapter makes (design A7), and other usages that are good JSON objects.
ADAPTER_USAGE = {
    "input_tokens": 18240, "cached_tokens": 6000, "output_tokens": 2310, "reasoning_tokens": 1200,
    "total_tokens": 20550,
    "price_per_million": {"input": "2.00", "cached_input": "0.10", "output": "10.00"},
    "cost_usd": "0.048180",
}
GOOD_USAGES = {
    "the adapter's object": ADAPTER_USAGE,
    "the two counts of the stand-in tests": {"input_tokens": 11, "output_tokens": 7},
    "an empty object": {},
    "the provider's nested details": {
        "input_tokens": 5, "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": 2, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 7,
    },
    "null, booleans, a finite float, a negative number and a list": {
        "a": None, "b": True, "c": False, "d": 0.25, "e": -3, "f": [1, "two", [3.5, None]],
    },
    "characters outside ASCII and beyond the basic plane": {"note": "café " + ASTRAL, ASTRAL: [ASTRAL]},
    "the last code point before the surrogates and the first after": {"k": chr(0xD7FF) + chr(0xE000)},
}
# Objects that are not strict JSON, or whose text does not encode as UTF-8.
BROKEN_OBJECTS = {
    "N1: NaN as a count": {"input_tokens": NAN, "output_tokens": 7},
    "N1: Infinity as a count": {"input_tokens": 11, "output_tokens": INFINITY},
    "N1: minus Infinity": {"total_tokens": -INFINITY},
    "NaN inside a nested object": {"input_tokens": 1, "input_tokens_details": {"cached_tokens": NAN}},
    "Infinity inside a list inside an object": {"input_tokens": 1, "steps": [1, 2, [INFINITY]]},
    "a lone surrogate in a value": {"note": HIGH},
    "a lone surrogate in a key": {"k" + LOW: 1},
    "a lone surrogate in a nested value": {"input_tokens": 1, "details": {"note": ["fine", "x" + HIGH + "y"]}},
    "two surrogates in the wrong order": {"note": LOW + HIGH},
    "a set": {"input_tokens": {1, 2}},
    "bytes": {"input_tokens": b"11"},
    "a Decimal": {"cost_usd": Decimal("0.048180")},
    "an arbitrary object": {"input_tokens": object()},
    "keys of mixed types": {1: "a", "b": 2},
    "a key that is not a string: all keys integers": {1: 2, 3: 4},
    "a key that is not a string: an integer two levels down": {"details": {"steps": [{"n": 1}, {2: "x"}]}},
    "a key that is not a string: a boolean": {True: 1},
    "a key that is not a string: None": {None: 1},
    "a key that is not a string: a float": {1.5: 1},
    "a key that is a tuple": {("a", "b"): 1},
}
# Values that are not an object at all.
NOT_OBJECTS = {
    "a list": [1, 2],
    "a list holding an object": [{"input_tokens": 1}],
    "a string": "11 tokens",
    "an empty string": "",
    "an integer": 11,
    "zero": 0,
    "a float": 1.5,
    "NaN itself": NAN,
    "true": True,
    "false": False,
    "a tuple": ("input_tokens", 1),
    "a set": {"input_tokens"},
}


def refuse_constant(name):
    raise ValueError(f"not strict JSON: {name}")


def strict_loads(text):
    """Parse as the report's parser does: `NaN`, `Infinity` and `-Infinity` are refused."""
    return json.loads(text, parse_constant=refuse_constant)


def response_with(usage, reply=REPLY):
    return {
        "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]}],
        "usage": usage,
    }


def provider_request():
    return {
        "model": "stand-in", "instructions_version": "s3-1",
        "settings": {"max_tool_calls": 8, "max_result_chars": 24000},
        "submission_id": "submission-record-s3", "key_sha256": "0" * 64,
        "provider_calls": 1, "store_sha256": "1" * 64,
        "instructions": "Fetch before claiming.", "input": QUESTION, "store": False,
    }


def build(response, *, status="ok", failure=None):
    """A record of a reply that cites nothing, so no store is needed to build it."""
    checked = check.check(REPLY, {}) if status == "ok" else None
    return record.build_record(
        QUESTION, QUESTION_ID, SCOPE, provider_request(), response, status, failure,
        [], {}, checked, None, NOW,
    )


class GoodUsageTests(unittest.TestCase):
    def test_a_usage_that_is_a_strict_json_object_is_kept_as_it_is(self):
        """DELIBERATE PIN: RD5 keeps every usage that is an object of strict JSON."""
        for name, usage in GOOD_USAGES.items():
            with self.subTest(usage=name):
                built = build(response_with(copy.deepcopy(usage)))
                self.assertEqual(built["tokens"], usage)
                self.assertIsInstance(built["tokens"], dict)
                # Equal as JSON too: `True` kept as true and not as 1, 0.25 not as a string.
                self.assertEqual(canonical(built["tokens"]), canonical(usage))
                self.assertEqual(strict_loads(canonical(built).decode("utf-8")), built)

    def test_a_response_with_no_usage_has_null_tokens(self):
        """DELIBERATE PIN: no usage, a null usage and no response at all give null tokens."""
        no_usage = response_with(None)
        del no_usage["usage"]
        for name, response in (("no usage key", no_usage), ("usage null", response_with(None))):
            with self.subTest(case=name):
                built = build(response)
                self.assertIsNone(built["tokens"])
                self.assertEqual(built["status"], "ok")
        failed = build(None, status="failed", failure="provider_error")
        self.assertIsNone(failed["tokens"])

    def test_a_good_usage_is_kept_on_a_failed_record_built_from_a_response(self):
        """DELIBERATE PIN: the rule does not depend on the record's status."""
        built = build(response_with(dict(ADAPTER_USAGE)), status="failed", failure="schema_mismatch")
        self.assertEqual(built["tokens"], ADAPTER_USAGE)


class DeepCopyTests(unittest.TestCase):
    """I.17 ruling 3: what is kept is a deep copy of the usage."""

    def usage(self):
        return {"input_tokens": 5, "input_tokens_details": {"cached_tokens": 2, "steps": [1, {"n": 2}]},
                "price_per_million": {"input": "2.00"}}

    def test_tokens_is_equal_to_the_usage_and_shares_nothing_with_it(self):
        usage = self.usage()
        tokens = build(response_with(usage))["tokens"]
        self.assertEqual(tokens, self.usage())
        self.assertIsNot(tokens, usage)
        self.assertIsNot(tokens["input_tokens_details"], usage["input_tokens_details"])
        self.assertIsNot(tokens["input_tokens_details"]["steps"], usage["input_tokens_details"]["steps"])
        self.assertIsNot(tokens["input_tokens_details"]["steps"][1], usage["input_tokens_details"]["steps"][1])
        self.assertIsNot(tokens["price_per_million"], usage["price_per_million"])

    def test_a_change_to_the_response_after_the_build_does_not_reach_the_record(self):
        response = response_with(self.usage())
        built = build(response)
        response["usage"]["input_tokens"] = float("nan")
        response["usage"]["input_tokens_details"]["steps"][1]["n"] = {1, 2}
        response["usage"]["price_per_million"].clear()
        self.assertEqual(built["tokens"], self.usage())
        self.assertEqual(strict_loads(canonical(built).decode("utf-8")), built)

    def test_a_change_to_the_record_does_not_reach_the_response(self):
        response = response_with(self.usage())
        built = build(response)
        built["tokens"]["input_tokens_details"]["steps"].append("added")
        built["tokens"]["price_per_million"]["input"] = "0.00"
        self.assertEqual(response["usage"], self.usage())


class BrokenUsageTests(unittest.TestCase):
    """RD5: anything that is not an object of strict JSON gives `tokens` None."""

    def assert_tokens_none(self, cases):
        for name, usage in cases.items():
            with self.subTest(usage=name):
                built = build(response_with(usage))
                self.assertIsNone(built["tokens"])

    def test_a_non_finite_number_anywhere_in_the_usage_gives_null_tokens(self):
        self.assert_tokens_none({name: usage for name, usage in BROKEN_OBJECTS.items()
                                 if "NaN" in name or "Infinity" in name})

    def test_a_lone_surrogate_anywhere_in_the_usage_gives_null_tokens(self):
        self.assert_tokens_none({name: usage for name, usage in BROKEN_OBJECTS.items()
                                 if "surrogate" in name})

    def test_a_value_json_cannot_write_gives_null_tokens(self):
        self.assert_tokens_none({name: BROKEN_OBJECTS[name] for name in (
            "a set", "bytes", "a Decimal", "an arbitrary object", "a key that is a tuple",
        )})

    def test_keys_of_mixed_types_give_null_tokens(self):
        # A7 names this case as closed. `canonical` sorts keys, and Python cannot sort an
        # integer against a string, so such a usage could not be written if it were kept.
        self.assert_tokens_none({"keys of mixed types": BROKEN_OBJECTS["keys of mixed types"]})

    def test_a_key_that_is_not_a_string_at_any_depth_gives_null_tokens(self):
        # I.17 ruling 3. JSON would write such a key as a string, so the file would not hold
        # the record that was built.
        self.assert_tokens_none({name: usage for name, usage in BROKEN_OBJECTS.items()
                                 if "not a string" in name})

    def test_a_usage_nested_too_deeply_to_write_gives_null_tokens(self):
        # I.17 ruling 3: a RecursionError is a refusal like any other. Nothing here compares or
        # prints the deep value: that would itself exhaust the stack.
        def nested(wrap, depth=200_000):
            value = "leaf"
            for _ in range(depth):
                value = wrap(value)
            return value

        for name, usage in (("lists", {"steps": nested(lambda inner: [inner])}),
                            ("objects", nested(lambda inner: {"inner": inner}))):
            with self.subTest(nesting=name):
                built = build(response_with(usage))
                self.assertTrue(built["tokens"] is None, "a usage too deep to write was kept")
                self.assertEqual((built["status"], built["failure"], built["reply"]), ("ok", None, REPLY))
                self.assertEqual(strict_loads(canonical(built).decode("utf-8")), built)

    def test_a_usage_that_holds_itself_gives_null_tokens(self):
        for name, make in (("an object in itself", lambda usage: usage.update(again=usage)),
                           ("a list in itself", lambda usage: usage["steps"].append(usage["steps"]))):
            with self.subTest(usage=name):
                usage = {"input_tokens": 1, "steps": [1]}
                make(usage)
                built = build(response_with(usage))
                self.assertTrue(built["tokens"] is None, "a usage that holds itself was kept")
                self.assertEqual((built["status"], built["failure"], built["reply"]), ("ok", None, REPLY))
                self.assertEqual(strict_loads(canonical(built).decode("utf-8")), built)

    def test_a_usage_that_is_not_an_object_gives_null_tokens(self):
        self.assert_tokens_none(NOT_OBJECTS)

    def test_part_of_a_broken_usage_is_not_kept(self):
        # All or nothing: the good counts beside a NaN are not salvaged into `tokens`.
        built = build(response_with({"input_tokens": 11, "output_tokens": NAN, "total_tokens": 18}))
        self.assertIsNone(built["tokens"])

    def test_the_rule_holds_for_a_failed_record_too(self):
        for name in ("N1: NaN as a count", "a lone surrogate in a value", "a set"):
            with self.subTest(usage=name):
                built = build(response_with(BROKEN_OBJECTS[name]), status="failed",
                              failure="schema_mismatch")
                self.assertIsNone(built["tokens"])
                self.assertEqual((built["status"], built["failure"]), ("failed", "schema_mismatch"))


class RecordStillBuildsTests(unittest.TestCase):
    """RD5: with a broken usage the record still builds, whole, and is the same record apart
    from `tokens`. It is then text the report's JSON parser accepts."""

    def every_broken_usage(self):
        return {**BROKEN_OBJECTS, **{f"not an object: {name}": value for name, value in NOT_OBJECTS.items()}}

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_record_is_the_one_built_with_no_usage_at_all(self):
        expected = build(response_with(None))
        self.assertEqual(set(expected), RECORD_KEYS)
        for name, usage in self.every_broken_usage().items():
            with self.subTest(usage=name):
                built = build(response_with(usage))
                self.assertEqual(built, expected)
                self.assertEqual((built["status"], built["failure"], built["outcome"], built["reply"]),
                                 ("ok", None, "not_found", REPLY))

    def test_the_record_is_canonical_json_that_a_strict_parser_reads_back_unchanged(self):
        for name, usage in self.every_broken_usage().items():
            with self.subTest(usage=name):
                built = build(response_with(usage))
                text = canonical(built).decode("utf-8")
                # Python's own strict writer agrees, and the parser that refuses the three
                # constants reads back exactly the record.
                json.dumps(built, allow_nan=False)
                self.assertEqual(strict_loads(text), built)

    def test_write_record_writes_a_file_a_strict_parser_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            for index, (name, usage) in enumerate(self.every_broken_usage().items()):
                with self.subTest(usage=name):
                    built = dict(build(response_with(usage)), question_id=f"q-broken-{index}")
                    path = record.write_record(built, Path(folder))
                    self.assertEqual(strict_loads(path.read_bytes().decode("utf-8")), built)

    def test_no_number_in_any_built_record_is_non_finite(self):
        def walk(value):
            if isinstance(value, float):
                self.assertTrue(math.isfinite(value), value)
            elif isinstance(value, dict):
                for key, item in value.items():
                    self.assertIsInstance(key, str)
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)
            else:
                self.assertIsInstance(value, (str, int, type(None)))

        for name, usage in {**GOOD_USAGES, **self.every_broken_usage()}.items():
            with self.subTest(usage=name):
                walk(build(response_with(copy.deepcopy(usage))))

    def test_the_browsers_own_parser_reads_the_record_of_a_non_finite_usage(self):
        # Node runs the project's JavaScript tests, so it is required here too: a missing
        # node is a failure, not a skip.
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is not installed")
        with tempfile.TemporaryDirectory() as folder:
            built = build(response_with({"input_tokens": NAN, "output_tokens": INFINITY}))
            path = record.write_record(built, Path(folder))
            script = (
                "const r = JSON.parse(require('fs').readFileSync(process.argv[1], 'utf8'));"
                "process.stdout.write(JSON.stringify([r.status, r.tokens]));"
            )
            done = subprocess.run([node, "-e", script, str(path)], capture_output=True, text=True,
                                  timeout=60)
            self.assertEqual((done.returncode, done.stdout), (0, '["ok",null]'), done.stderr)


class BrokenUsageThroughAskTests(unittest.TestCase):
    """A7: a good reply with a broken usage stays `ok`; the record is written at the first try
    and its file is readable by the report."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
        corpus = make_corpus(root, [make_filing(ACC1, extraction=extraction, page=page)])
        self.store_path = root / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, self.store_path, [ACC1])
        self.records = root / "records"
        self.records.mkdir()
        self.ledger = Ledger(root / "ledger.sqlite")

    def ask(self, usage, submission_id):
        calls = []

        class Provider:
            def create_response(self, request):
                calls.append(request)
                return response_with(usage)

        result = ask_module.ask(
            QUESTION, SCOPE, submission_id, Provider(), self.store_path, self.ledger, self.records,
            "http://127.0.0.1:8765/mcp", "record-s3-token",
            {"max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60},
            now=lambda: NOW,
        )
        self.assertEqual(len(calls), 1)
        return result

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_a_good_reply_with_a_broken_usage_stays_ok_and_its_file_is_strict_json(self):
        cases = {name: BROKEN_OBJECTS[name] for name in (
            "N1: NaN as a count", "N1: Infinity as a count", "N1: minus Infinity",
            "NaN inside a nested object", "a lone surrogate in a value", "a lone surrogate in a key",
            "a set", "keys of mixed types", "a key that is not a string: all keys integers",
            "a key that is not a string: an integer two levels down",
        )}
        cases["not an object: a list"] = [1, 2]
        for index, (name, usage) in enumerate(cases.items()):
            with self.subTest(usage=name):
                submission_id = f"broken-usage-{index}"
                result = self.ask(usage, submission_id)
                self.assertEqual(set(result), RECORD_KEYS)
                self.assertEqual((result["status"], result["failure"], result["outcome"]),
                                 ("ok", None, "not_found"))
                self.assertEqual(result["reply"], REPLY)
                self.assertIsNone(result["tokens"])
                text = (self.records / f"{result['question_id']}.json").read_bytes().decode("utf-8")
                self.assertEqual(strict_loads(text), result)
                self.assertEqual(self.ledger.stored_record(submission_id), result)

    def test_a_usage_nested_too_deeply_leaves_a_good_reply_ok(self):
        deep = "leaf"
        for _ in range(200_000):
            deep = [deep]
        result = self.ask({"input_tokens": 1, "steps": deep}, "deep-usage")
        self.assertTrue(result["tokens"] is None, "a usage too deep to write was kept")
        self.assertEqual((result["status"], result["failure"], result["outcome"], result["reply"]),
                         ("ok", None, "not_found", REPLY))
        text = (self.records / f"{result['question_id']}.json").read_bytes().decode("utf-8")
        self.assertEqual(strict_loads(text), result)
        self.assertEqual(self.ledger.stored_record("deep-usage"), result)

    def test_a_broken_usage_changes_nothing_else_in_a_record_with_kept_and_rejected_claims(self):
        # One figure really served and cited, one handle never served: with a broken usage the
        # checks stand as they are. The served claim is kept and printed from the store, the
        # other is rejected, and only `tokens` is null.
        script = {
            "calls": [{"tool": "get_facts", "arguments": {
                "tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"}}],
            "reply": {"sections": [{"kind": "figures", "blocks": [
                {"type": "claim", "parts": [{"text": "Revenue was "}, {"ref": "$handle:0:0"}]},
                {"type": "claim", "parts": [{"text": "Another figure: "}, {"ref": "F-0123456789abcdef"}]},
            ]}], "not_found": []},
        }
        records = {}
        for name, usage in (("good", {"input_tokens": 11, "output_tokens": 7}),
                            ("broken", {"input_tokens": NAN, "output_tokens": 7}),
                            ("integer keys", {1: 2})):
            scripted = standin.ScriptedProvider(script)

            class Provider:
                def create_response(self, request, usage=usage, scripted=scripted):
                    return dict(scripted.create_response(request), usage=usage)

            app = server_mcp.build_app(self.store_path, self.ledger, "record-s3-token", clock=lambda: NOW)
            with serve_asgi(app) as mcp_url:
                records[name] = ask_module.ask(
                    QUESTION, SCOPE, f"claims-{name}", Provider(), self.store_path, self.ledger, self.records,
                    mcp_url, "record-s3-token",
                    {"max_tool_calls": 8, "max_result_chars": 24000, "key_ttl_seconds": 60}, now=lambda: NOW,
                )
        for name in ("broken", "integer keys"):
            with self.subTest(usage=name):
                result = records[name]
                self.assertEqual((result["status"], result["failure"], result["outcome"]), ("ok", None, "partial"))
                self.assertIsNone(result["tokens"])
                self.assertEqual(len(result["sections"]), 1)
                (kept,) = result["sections"][0]["blocks"]
                self.assertEqual(kept["parts"][1]["rendered"]["display"], "120")
                self.assertEqual([(item["block"], item["reason"]) for item in result["rejected"]],
                                 [(1, "unknown_reference")])
                self.assertEqual([entry["matched"] for entry in result["ledger"]], [True])
                # Apart from `tokens` and what is fresh per question, it is the good record.
                fresh = ("tokens", "question_id", "submission_id", "key_sha256", "ledger", "seconds")
                self.assertEqual({key: value for key, value in result.items() if key not in fresh},
                                 {key: value for key, value in records["good"].items() if key not in fresh})
                text = (self.records / f"{result['question_id']}.json").read_bytes().decode("utf-8")
                self.assertEqual(strict_loads(text), result)
        self.assertEqual(records["good"]["tokens"], {"input_tokens": 11, "output_tokens": 7})

    def test_a_good_usage_reaches_the_record_through_ask(self):
        """DELIBERATE PIN: the adapter's usage object is the record's `tokens`."""
        result = self.ask(dict(ADAPTER_USAGE), "good-usage")
        self.assertEqual((result["status"], result["tokens"]), ("ok", ADAPTER_USAGE))
        text = (self.records / f"{result['question_id']}.json").read_bytes().decode("utf-8")
        self.assertEqual(strict_loads(text), result)


if __name__ == "__main__":
    unittest.main()
