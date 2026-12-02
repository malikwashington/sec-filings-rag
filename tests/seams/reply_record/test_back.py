import copy
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import facts, receipt, record, store  # noqa: E402
from filingqa.check import check  # noqa: E402
from filingqa.tools import Scope  # noqa: E402
from tests.support.s1 import ACC1, make_corpus, make_extraction, make_filing  # noqa: E402

NOW = datetime(2026, 11, 30, 19, 0, 0, tzinfo=UTC)
KEY = "reply-record-back-key"


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class ReplyRecordBackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        extraction, page = make_extraction(values=("120",), prior_values=(), hidden=False)
        corpus = make_corpus(root, [make_filing(ACC1, extraction=extraction, page=page)])
        self.store_path = root / "store.sqlite"
        with corpus.patched():
            store.load(corpus.extractions, self.store_path, [ACC1])
        self.db = store.open_store(self.store_path)
        self.addCleanup(self.db.close)
        self.item = facts.get_facts(
            self.db, ["NVDA"], "revenue", "year", "2026-01-25", ["10-K"],
        )[0]
        self.reply = {
            "sections": [{"kind": "summary", "blocks": [
                {"type": "claim", "parts": [{"text": "Revenue: "}, {"ref": self.item["handle"]}]},
            ]}],
            "not_found": [],
        }
        self.payload = canonical({
            "v": 1, "call_id": "call-back", "tool": "get_facts", "items": [self.item], "left_out": None,
        }).decode()
        self.entry = {
            "question_id": "q-back", "call_id": "call-back", "sequence": 1, "tool": "get_facts",
            "arguments": {"tickers": ["NVDA"], "metric": "revenue", "span": "year", "period_end": "2026-01-25"},
            "disposition": "served", "payload_sha256": hashlib.sha256(canonical(json.loads(self.payload))).hexdigest(),
            "payload": self.payload, "handles": [self.item["handle"]], "store_sha256": "store-hash",
            "admitted": "2026-11-30T18:59:59Z", "recorded": "2026-11-30T19:00:00Z",
        }
        self.response = {
            "output": [{
                "type": "mcp_call", "id": "provider-call", "server_label": "filingqa", "status": "completed",
                "name": "get_facts", "arguments": json.dumps(self.entry["arguments"]),
                "output": self.payload, "error": None,
            }, {"type": "message", "content": [{"type": "output_text", "text": json.dumps(self.reply)}]}],
        }
        self.request = {
            "instructions": "Fetch before claiming.", "input": "Question", "store": False,
            "tools": [{
                "type": "mcp", "server_label": "filingqa", "server_url": "http://127.0.0.1:8765/mcp",
                "headers": {"Authorization": "Bearer token", "X-Request-Key": KEY},
                "allowed_tools": ["get_facts", "search_text"], "require_approval": "never",
            }],
            "text": {"format": {"type": "json_schema", "strict": True, "schema": {}}},
        }

    def build(self, response, evidence, checked, status="ok", failure=None):
        return record.build_record(
            "Question", "q-back", Scope(("NVDA",), ("10-K",)), self.request, response,
            status, failure, [self.entry], evidence, checked, self.db, NOW,
        )

    def test_accepts_the_documented_shape_and_resolves_the_kept_reference(self):
        evidence = receipt.served_evidence(self.response, [self.entry])
        self.assertEqual(evidence, {self.item["handle"]: self.item})
        checked = check(self.reply, evidence)
        self.assertTrue(checked["schema_ok"])
        self.assertEqual(checked["outcome"], "answered")
        built = self.build(self.response, evidence, checked)
        self.assertEqual(built["status"], "ok")
        self.assertEqual(built["outcome"], "answered")
        self.assertIs(built["ledger"][0]["matched"], True)
        rendered = built["sections"][0]["blocks"][0]["parts"][1]["rendered"]
        self.assertEqual(rendered["kind"], "fact")
        self.assertEqual(rendered["value"], "120")
        self.assertEqual(rendered["display"], "120")
        self.assertEqual(rendered["scale"], "units")
        self.assertEqual(rendered["display_source"], "cell")

    def test_malformed_or_unmatched_tool_outputs_provide_no_evidence(self):
        tampered_payload = json.loads(self.payload)
        tampered_payload["items"][0]["value"] = "999"
        wrong_version = dict(json.loads(self.payload), v=2)
        unknown_call = dict(json.loads(self.payload), call_id="unknown-call")
        cases = [
            ("failed status", lambda response: response["output"][0].update(status="failed")),
            ("call error", lambda response: response["output"][0].update(error={"message": "failed"})),
            ("null output", lambda response: response["output"][0].update(output=None)),
            ("output not JSON", lambda response: response["output"][0].update(output="not-json")),
            ("wrong payload version", lambda response: response["output"][0].update(
                output=canonical(wrong_version).decode())),
            ("unknown call id", lambda response: response["output"][0].update(
                output=canonical(unknown_call).decode())),
            ("payload digest mismatch", lambda response: response["output"][0].update(
                output=canonical(tampered_payload).decode())),
        ]
        for name, change in cases:
            with self.subTest(case=name):
                response = copy.deepcopy(self.response)
                change(response)
                evidence = receipt.served_evidence(response, [self.entry])
                self.assertEqual(evidence, {})
                checked = check(self.reply, evidence)
                self.assertEqual(checked["rejected"], [{
                    "section": 0, "block": 0, "reason": "unknown_reference", "parts": self.reply["sections"][0]["blocks"][0]["parts"],
                }])
                self.assertEqual(checked["outcome"], "not_found")
                built = self.build(response, evidence, checked)
                self.assertEqual(built["outcome"], "not_found")
                self.assertIs(built["ledger"][0]["matched"], False)
                self.assertEqual(built["sections"], [])

    def test_malformed_reply_has_the_exact_schema_failure_and_failed_record_is_empty(self):
        malformed = {"sections": []}
        expected = {"schema_ok": False, "sections": [], "rejected": [], "not_found": [], "outcome": None}
        self.assertEqual(check(malformed, {}), expected)
        built = self.build(self.response, {}, expected, status="failed", failure="schema_mismatch")
        self.assertEqual(built["status"], "failed")
        self.assertEqual(built["failure"], "schema_mismatch")
        self.assertEqual(built["sections"], [])
        self.assertEqual(built["rejected"], [])
        self.assertEqual(built["not_found"], [])
        self.assertIsNone(built["outcome"])


if __name__ == "__main__":
    unittest.main()
