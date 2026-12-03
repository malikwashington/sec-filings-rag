import hashlib
import json
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import check, receipt, record, search, store, tools  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_filing  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "s1" / "record.json"


def assert_key_structure(test, actual, expected, path="$"):
    if isinstance(expected, dict):
        test.assertIsInstance(actual, dict, path)
        test.assertEqual(set(actual), set(expected), path)
        for key in expected:
            assert_key_structure(test, actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        test.assertIsInstance(actual, list, path)
        test.assertEqual(len(actual), len(expected), path)
        for index, (left, right) in enumerate(zip(actual, expected)):
            assert_key_structure(test, left, right, f"{path}[{index}]")


class RecordReportFrontTests(unittest.TestCase):
    def test_build_record_emits_the_fixture_key_structure(self):
        with tempfile.TemporaryDirectory() as folder:
            corpus = make_corpus(Path(folder), [make_filing(ACC1)])
            store_path = Path(folder) / "store.sqlite"
            with corpus.patched():
                store.load(corpus.extractions, store_path, [ACC1])
            with closing(sqlite3.connect(store_path)) as writable, writable:
                search.build_passages(writable)
            db = store.open_store(store_path)
            self.addCleanup(db.close)
            scope = tools.Scope(("NVDA",), ("10-K",))
            fact_arguments = {"tickers": ["NVDA"], "metric": "revenue", "span": "year",
                              "period_end": "2026-01-25"}
            text_arguments = {"query": "Sentence", "tickers": ["NVDA"], "k": 1}
            fact_result = tools.call(db, scope, "get_facts", fact_arguments, "call-fact")
            text_result = tools.call(db, scope, "search_text", text_arguments, "call-text")
            fact_handle = fact_result["items"][0]["handle"]
            text_handle = text_result["items"][0]["handle"]
            payloads = [tools.payload("call-fact", "get_facts", fact_result),
                        tools.payload("call-text", "search_text", text_result)]
            now = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
            entries = []
            output = []
            for sequence, (call_id, tool, arguments, result, body) in enumerate([
                ("call-fact", "get_facts", fact_arguments, fact_result, payloads[0]),
                ("call-text", "search_text", text_arguments, text_result, payloads[1]),
            ], 1):
                entries.append({
                    "question_id": "q-front", "call_id": call_id, "sequence": sequence, "tool": tool,
                    "arguments": arguments, "disposition": "served",
                    "payload_sha256": hashlib.sha256(body).hexdigest(), "payload": body.decode(),
                    "handles": tools.handles(result), "store_sha256": store.fingerprint(store_path),
                    "admitted": now.isoformat().replace("+00:00", "Z"),
                    "recorded": now.isoformat().replace("+00:00", "Z"),
                })
                output.append({
                    "type": "mcp_call", "id": f"provider-{call_id}", "server_label": "filingqa",
                    "status": "completed", "name": tool,
                    "arguments": json.dumps(arguments, sort_keys=True, separators=(",", ":")),
                    "output": body.decode(), "error": None,
                })
            provider_response = {"output": output}
            evidence = receipt.served_evidence(provider_response, entries)
            reply = {
                "sections": [{"kind": "summary", "blocks": [
                    {"type": "claim", "parts": [{"text": "Revenue for the fiscal year was "},
                                                {"ref": fact_handle}, {"text": "."}]},
                    {"type": "claim", "parts": [{"text": "The company describes its exposure: "},
                                                {"ref": text_handle}]},
                    # As in the fixture: the typed figure is followed by a reference, so that
                    # literal_number is the first reason that applies (section 3.10).
                    {"type": "claim", "parts": [{"text": "Revenue was 215.9 billion "},
                                                {"ref": fact_handle}]},
                ]}],
                "not_found": [{"reason": "period not covered", "subject": "NVDA"}],
            }
            checked = check.check(reply, evidence)
            # The record's reply is the one received: the response's final message item (3.12).
            output.append({"type": "message", "content": [{"type": "output_text", "text": json.dumps(reply)}]})
            provider_request = {
                "instructions": "s1-1", "input": "A figure and an excerpt",
                "store": False, "model": "stand-in", "instructions_version": "s1-1",
                "settings": {"max_tool_calls": 8, "max_result_chars": 24000},
                "submission_id": "submission-front", "key_sha256": hashlib.sha256(b"front-key").hexdigest(),
            }
            actual = record.build_record(
                "A figure and an excerpt", "q-front", scope, provider_request, provider_response,
                "ok", None, entries, evidence, checked, db, now,
            )
            expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
            expected["cost"] = {
                "answer": {"provider": "openai", "model": "stand-in", "calls": 1, "cost_usd": None},
                "helpers": {"provider": "anthropic", "models": [], "calls": 0, "cost_usd": "0", "by_step": {}},
                "embeddings": {"provider": "voyage", "model": "voyage-4-large", "calls": 0, "tokens": 0,
                               "cost_usd": "0"},
                "total_usd": None, "total_excludes": [], "mismatch": None,
            }
            # CK10 records the full figure on newly checked records.
            expected["rejected"][0]["matched"] = ["215.9 billion"]
            for row in expected["ledger"]:   # RD10 (F107.1): the fixture was made before it
                row["index_sha256"] = None
            self.assertEqual(set(actual), set(expected) | {"resolution", "workflow", "provenance", "scope_requested", "scope_note", "key_figures", "not_searched"})
            assert_key_structure(self, {key: actual[key] for key in expected}, expected)
            self.assertEqual(actual["rejected"][0]["matched"], expected["rejected"][0]["matched"])
            self.assertEqual(set(actual["provenance"]), {"v", "setup", "sources"})
            self.assertEqual([entry["reason"] for entry in actual["rejected"]],
                             [entry["reason"] for entry in expected["rejected"]])
            self.assertEqual(actual["record_version"], 1)
            # The scalar leaves the key-structure comparison does not look at.
            self.assertEqual(
                {key: actual[key] for key in ("submission_id", "instructions_version", "model", "settings",
                                              "key_sha256", "store_sha256", "status", "failure", "outcome",
                                              "question", "provider_calls", "tokens")},
                {"submission_id": "submission-front", "instructions_version": "s1-1", "model": "stand-in",
                 "settings": {"max_tool_calls": 8, "max_result_chars": 24000},
                 "key_sha256": hashlib.sha256(b"front-key").hexdigest(),
                 "store_sha256": store.fingerprint(store_path), "status": "ok", "failure": None,
                 "outcome": "partial", "question": "A figure and an excerpt", "provider_calls": 1,
                 "tokens": None},
            )
            for key in ("record_version", "status", "outcome", "scope", "instructions_version", "model",
                        "settings", "provider_calls", "tokens", "failure"):
                self.assertEqual(type(actual[key]), type(expected[key]), key)
            self.assertEqual(actual["question_id"], "q-front")
            self.assertEqual(actual["scope"], {"tickers": ["NVDA"], "forms": ["10-K"]})
            self.assertEqual(actual["created"], "2026-11-30T19:00:00Z")
            self.assertEqual([entry["matched"] for entry in actual["ledger"]], [True, True])
            self.assertEqual(actual["sections"][0]["blocks"][0]["parts"][1]["rendered"]["value"], "120")
            self.assertEqual(actual["sections"][0]["blocks"][0]["parts"][1]["rendered"]["label"], "Revenue")
            self.assertNotIn("secret-key", json.dumps(actual))


if __name__ == "__main__":
    unittest.main()
