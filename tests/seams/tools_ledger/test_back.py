import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import receipt  # noqa: E402


EVIDENCE = {
    "kind": "evidence", "handle": "F-0123456789abcdef", "ticker": "NVDA",
    "metric": "revenue", "span": "year", "period_start": "2025-01-27",
    "period_end": "2026-01-25", "unit": "USD", "value": "120",
}
ARGUMENTS = {"tickers": ["NVDA"], "metric": "revenue", "span": "year"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def payload():
    return {
        "v": 1, "call_id": "call-back", "tool": "get_facts",
        "items": [copy.deepcopy(EVIDENCE)], "left_out": None,
    }


def ledger_entry(parsed, disposition="served"):
    text = canonical(parsed)
    return {
        "question_id": "q-back", "call_id": parsed.get("call_id"), "sequence": 1,
        "tool": "get_facts", "arguments": ARGUMENTS, "disposition": disposition,
        "payload_sha256": hashlib.sha256(text.encode()).hexdigest(), "payload": text,
        "handles": [EVIDENCE["handle"]], "store_sha256": "store-a",
        "admitted": "2026-11-30T19:00:00Z", "recorded": "2026-11-30T19:00:01Z",
    }


def provider_item(output, **changes):
    item = {
        "type": "mcp_call", "id": "provider-back", "server_label": "filingqa",
        "status": "completed", "name": "get_facts",
        "arguments": canonical(ARGUMENTS), "output": output, "error": None,
    }
    item.update(changes)
    return item


class ToolsLedgerBackTests(unittest.TestCase):
    def test_consumes_the_stated_payload_and_served_ledger_entry(self):
        parsed = payload()
        wire_output = json.dumps(parsed, indent=2)
        entry = ledger_entry(parsed)
        self.assertEqual(
            receipt.served_evidence(
                {"output": [provider_item(wire_output)]}, [entry],
            ),
            {EVIDENCE["handle"]: EVIDENCE},
        )

    def test_refuses_each_malformed_or_unproved_crossing(self):
        cases = []
        parsed = payload()
        cases.extend([
            ("not completed", provider_item(canonical(parsed), status="failed"), parsed, ledger_entry(parsed)),
            ("provider error", provider_item(canonical(parsed), error="failed"), parsed, ledger_entry(parsed)),
            ("null output", provider_item(None), parsed, ledger_entry(parsed)),
            ("unparseable output", provider_item("{"), parsed, ledger_entry(parsed)),
            ("missing ledger entry", provider_item(canonical(parsed)), parsed, []),
            ("digest mismatch", provider_item(canonical(parsed)), parsed,
             dict(ledger_entry(parsed), payload_sha256=hashlib.sha256(b"other").hexdigest())),
        ])
        absent = provider_item(canonical(parsed))
        del absent["output"]
        cases.append(("absent output", absent, parsed, ledger_entry(parsed)))
        for disposition in ("error", "refused", "cancelled"):
            cases.append((
                disposition, provider_item(canonical(parsed)), parsed,
                ledger_entry(parsed, disposition),
            ))
        for name, change in (
            ("wrong version", lambda value: value.update(v=2)),
            ("missing call id", lambda value: value.pop("call_id")),
        ):
            changed = payload()
            change(changed)
            cases.append((name, provider_item(canonical(changed)), changed, ledger_entry(changed)))

        for name, item, changed, entry in cases:
            # served_evidence takes the ledger's entries as a sequence (section 3.9).
            entries = entry if isinstance(entry, list) else [entry]
            with self.subTest(case=name):
                self.assertEqual(
                    receipt.served_evidence({"output": [item]}, entries), {},
                )


if __name__ == "__main__":
    unittest.main()
