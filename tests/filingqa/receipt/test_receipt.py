import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import receipt  # noqa: E402


FACT = {
    "kind": "evidence", "handle": "F-0123456789abcdef", "ticker": "NVDA",
    "metric": "revenue", "span": "year", "period_start": "2025-01-27",
    "period_end": "2026-01-25", "unit": "USD", "value": "215938000000",
}
TEXT = {
    "kind": "evidence", "handle": "S-accession/12@10-20", "text": "héllo 😀",
    "ticker": "NVDA", "accession": "accession", "form": "10-K",
}
STATUS = {"kind": "status", "status": "no tag found", "ticker": "NVDA"}
ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def payload(call_id="call-1"):
    return {
        "v": 1, "call_id": call_id, "tool": "get_facts",
        "items": [copy.deepcopy(FACT), copy.deepcopy(TEXT), copy.deepcopy(STATUS)],
        "left_out": None,
    }


def entry_for(parsed, *, disposition="served", call_id=None):
    raw = canonical(parsed)
    identifier = parsed.get("call_id") if call_id is None else call_id
    return {
        "question_id": "q-1", "call_id": identifier, "sequence": 1,
        "tool": "get_facts", "arguments": ARGUMENTS, "disposition": disposition,
        "payload_sha256": hashlib.sha256(raw).hexdigest(), "payload": raw.decode(),
        "handles": [FACT["handle"], TEXT["handle"]], "store_sha256": "store-a",
        "admitted": "2026-11-30T19:00:00Z", "recorded": "2026-11-30T19:00:01Z",
    }


def provider_item(output, **changes):
    item = {
        "type": "mcp_call", "id": "provider-call-1", "server_label": "filingqa",
        "status": "completed", "name": "get_facts",
        "arguments": json.dumps(ARGUMENTS, sort_keys=True, separators=(",", ":")),
        "output": output, "error": None,
    }
    item.update(changes)
    return item


class ReceiptAcceptanceTests(unittest.TestCase):
    def test_completed_documented_item_returns_handle_to_evidence_mapping(self):
        parsed = payload()
        wire_output = json.dumps(parsed, ensure_ascii=False, indent=2)
        self.assertNotEqual(wire_output.encode(), canonical(parsed))
        item = provider_item(wire_output)
        self.assertIsInstance(item["arguments"], str)
        self.assertEqual(json.loads(item["arguments"]), ARGUMENTS)
        response = {"output": [
            {"type": "message", "content": []},
            item,
        ]}

        result = receipt.served_evidence(response, [entry_for(parsed)])
        self.assertEqual(result, {
            FACT["handle"]: FACT,
            TEXT["handle"]: TEXT,
        })
        self.assertEqual(list(result), [FACT["handle"], TEXT["handle"]])
        self.assertNotIn(STATUS, result.values())

    def test_digest_is_over_canonical_json_not_the_providers_whitespace_or_key_order(self):
        parsed = payload()
        reordered = {
            "left_out": parsed["left_out"], "items": parsed["items"],
            "tool": parsed["tool"], "call_id": parsed["call_id"], "v": parsed["v"],
        }
        output = json.dumps(reordered, ensure_ascii=False, separators=(" , ", " : "))
        self.assertEqual(
            receipt.served_evidence(
                {"output": [provider_item(output)]}, [entry_for(parsed)],
            )[FACT["handle"]],
            FACT,
        )

    def test_only_the_matching_served_call_contributes_evidence(self):
        matched = payload("matched")
        unmatched = payload("not-listed")
        unmatched["items"] = [dict(FACT, handle="F-unmatched")]
        other = payload("other")
        other["items"] = [dict(FACT, handle="F-error")]
        response = {"output": [
            provider_item(canonical(matched).decode()),
            provider_item(canonical(unmatched).decode(), id="provider-call-2"),
            provider_item(canonical(other).decode(), id="provider-call-3"),
        ]}
        entries = [entry_for(matched), entry_for(other, disposition="error")]
        self.assertEqual(
            receipt.served_evidence(response, entries),
            {FACT["handle"]: FACT, TEXT["handle"]: TEXT},
        )


class ReceiptExclusionTests(unittest.TestCase):
    def assert_excluded(self, item, parsed=None, entries=None):
        parsed = payload() if parsed is None else parsed
        entries = [entry_for(parsed)] if entries is None else entries
        self.assertEqual(receipt.served_evidence({"output": [item]}, entries), {})

    def test_each_failing_provider_or_payload_condition_alone_excludes_the_item(self):
        cases = []
        for status in ("in_progress", "failed", "cancelled"):
            cases.append((f"status {status}", provider_item(canonical(payload()).decode(), status=status), payload(), None))
        cases.append((
            "non-null error",
            provider_item(canonical(payload()).decode(), error={"message": "failed"}), payload(), None,
        ))
        missing_output = provider_item(canonical(payload()).decode())
        del missing_output["output"]
        cases.append(("output absent", missing_output, payload(), None))
        cases.append(("output null", provider_item(None), payload(), None))
        cases.append(("output is not JSON", provider_item("{not json"), payload(), None))
        cases.append(("output JSON is not an object", provider_item("[]"), payload(), None))

        for name, mutate in (
            ("v absent", lambda value: value.pop("v")),
            ("v is 2", lambda value: value.update(v=2)),
            ("v is a string", lambda value: value.update(v="1")),
            ("v is true", lambda value: value.update(v=True)),
            ("call_id absent", lambda value: value.pop("call_id")),
        ):
            parsed = payload()
            mutate(parsed)
            cases.append((name, provider_item(canonical(parsed).decode()), parsed, None))

        for name, item, parsed, entries in cases:
            with self.subTest(case=name):
                self.assert_excluded(item, parsed, entries)

    def test_each_non_served_disposition_alone_excludes_the_item(self):
        parsed = payload()
        for disposition in ("error", "refused", "cancelled"):
            with self.subTest(disposition=disposition):
                self.assert_excluded(
                    provider_item(canonical(parsed).decode()), parsed,
                    [entry_for(parsed, disposition=disposition)],
                )

    def test_a_payload_without_a_ledger_entry_is_excluded(self):
        parsed = payload("unknown-call")
        self.assert_excluded(provider_item(canonical(parsed).decode()), parsed, [])

    def test_a_digest_mismatch_alone_excludes_every_handle(self):
        parsed = payload()
        entry = entry_for(parsed)
        entry["payload_sha256"] = hashlib.sha256(b"a different payload").hexdigest()
        self.assert_excluded(
            provider_item(canonical(parsed).decode()), parsed, [entry],
        )

    def test_non_tool_output_items_do_not_count(self):
        parsed = payload()
        for item in (
            {"type": "message", "output": canonical(parsed).decode()},
            {"type": "function_call", "status": "completed", "error": None,
             "output": canonical(parsed).decode(), "arguments": "{}"},
        ):
            with self.subTest(type=item["type"]):
                self.assert_excluded(item)


class CallBindingTests(unittest.TestCase):
    """Q2: a payload is matched to the ledger entry with that payload's own call id, and the
    digest must be that entry's."""

    def test_the_right_digest_under_another_call_id_is_excluded(self):
        parsed = payload("call-1")
        entry = entry_for(parsed, call_id="call-2")
        self.assertEqual(entry["payload_sha256"], hashlib.sha256(canonical(parsed)).hexdigest())
        self.assertEqual(
            receipt.served_evidence({"output": [provider_item(canonical(parsed).decode())]}, [entry]), {},
        )

    def test_call_ids_and_digests_swapped_between_two_entries_are_excluded(self):
        first, second = payload("call-1"), payload("call-2")
        second["items"] = [dict(FACT, handle="F-second")]
        entries = [entry_for(first, call_id="call-2"), entry_for(second, call_id="call-1")]
        response = {"output": [
            provider_item(canonical(first).decode()),
            provider_item(canonical(second).decode(), id="provider-call-2"),
        ]}
        self.assertEqual(receipt.served_evidence(response, entries), {})

    def test_a_served_entry_does_not_vouch_for_another_calls_error_entry(self):
        served, failed = payload("call-served"), payload("call-error")
        failed["items"] = [dict(FACT, handle="F-from-the-error-call")]
        entries = [entry_for(served), entry_for(failed, disposition="error")]
        response = {"output": [provider_item(canonical(failed).decode())]}
        self.assertEqual(receipt.served_evidence(response, entries), {})


if __name__ == "__main__":
    unittest.main()
