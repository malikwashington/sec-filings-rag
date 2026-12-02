import hashlib
import json
from collections.abc import Sequence

from filingqa import canonical


def served_evidence(provider_response: dict, entries: Sequence[dict]) -> dict[str, dict]:
    """Return evidence by handle from completed tool calls that match the ledger."""
    output = provider_response.get("output") if isinstance(provider_response, dict) else None
    if not isinstance(output, list):
        return {}

    served = {
        (entry.get("call_id"), entry.get("payload_sha256"))
        for entry in entries
        if entry.get("disposition") == "served"
    }
    evidence = {}
    for item in output:
        if (
            not isinstance(item, dict)
            or item.get("type") != "mcp_call"
            or item.get("status") != "completed"
            or item.get("error", False) is not None
        ):
            continue
        raw = item.get("output")
        if not isinstance(raw, str):
            continue
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                continue
            version = payload.get("v")
            call_id = payload.get("call_id")
            items = payload.get("items")
            if (
                type(version) is not int
                or version != 1
                or not isinstance(call_id, str)
                or not isinstance(items, list)
            ):
                continue
            digest = hashlib.sha256(canonical(payload)).hexdigest()
        except (ValueError, RecursionError):
            continue
        if (call_id, digest) not in served:
            continue
        for entry in items:
            if isinstance(entry, dict) and entry.get("kind") == "evidence":
                handle = entry.get("handle")
                if isinstance(handle, str):
                    evidence[handle] = entry
    return evidence
