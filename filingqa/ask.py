import hashlib
import json
import secrets
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from . import check, receipt, record, store
from .ledger import Ledger
from .tools import Scope


DEFAULT_INSTRUCTIONS = (
    "Fetch evidence before making claims. Never write a figure or a quotation. "
    "Cite evidence by handle and say what was not found."
)


def _object_schema(**properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


DEFAULT_REPLY_SCHEMA = _object_schema(
    sections={
        "type": "array",
        "items": _object_schema(
            kind={"type": "string", "enum": ["summary", "figures", "discussion", "comparison"]},
            blocks={
                "type": "array",
                "items": _object_schema(
                    type={"type": "string", "enum": ["claim"]},
                    parts={
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "anyOf": [
                                _object_schema(text={"type": "string", "minLength": 1}),
                                _object_schema(ref={"type": "string", "minLength": 1}),
                                _object_schema(
                                    ref={"type": "string", "pattern": "^S-"},
                                    start={"type": "integer"},
                                    end={"type": "integer"},
                                ),
                            ],
                        },
                    },
                ),
            },
        ),
    },
    not_found={
        "type": "array",
        "items": _object_schema(
            reason={
                "type": "string",
                "enum": [
                    "no evidence served", "company not in corpus",
                    "period not covered", "metric not available",
                ],
            },
            subject={"type": "string", "pattern": r"^(?:[A-Z][A-Z0-9.-]{0,9}|[0-9]{10}-[0-9]{2}-[0-9]{6})$"},
        ),
    },
)

class Provider(Protocol):
    def create_response(self, request: dict) -> dict: ...


def build_request(
    question: str,
    instructions: str,
    mcp_url: str,
    bearer_token: str,
    key: str,
    allowed_tools: list[str],
    reply_schema: dict,
    model: str | None = None,
) -> dict:
    request = {
        "instructions": instructions,
        "input": question,
        "store": False,
        "tools": [
            {
                "type": "mcp",
                "server_label": "filings",
                "server_url": mcp_url,
                "headers": {
                    "Authorization": f"Bearer {bearer_token}",
                    "X-Request-Key": key,
                },
                "allowed_tools": allowed_tools,
                "require_approval": "never",
            }
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "filing_answer",
                "schema": reply_schema,
                "strict": True,
            }
        },
    }
    if model is not None:
        request["model"] = model
    return request


def ask(
    question: str,
    scope: Scope,
    submission_id: str,
    provider: Provider,
    store_path: Path,
    ledger: Ledger,
    records: Path,
    mcp_url: str,
    bearer_token: str,
    settings: dict,
    now=lambda: datetime.now(timezone.utc),
) -> dict:
    if not ledger.reserve_submission(submission_id, question, scope, now()):
        if not ledger.submission_matches(submission_id, question, scope):
            raise ValueError("submission id reused")
        stored = ledger.stored_record(submission_id)
        return {"status": "pending"} if stored is None else stored
    try:
        store_sha256 = store.fingerprint(store_path)
    except OSError:
        store_sha256 = None
    provider_calls = 0
    question_id = "q-" + secrets.token_hex(6)
    key = secrets.token_hex(32)
    ledger.open_question(
        question_id,
        key,
        scope,
        settings.get("max_tool_calls", 8),
        settings.get("max_result_chars", 24000),
        settings.get("key_ttl_seconds", 300),
        now(),
    )
    response = None
    failure = None
    try:
        request = build_request(
            question,
            settings.get("instructions", DEFAULT_INSTRUCTIONS),
            mcp_url,
            bearer_token,
            key,
            ["get_facts", "search_text"],
            settings.get("reply_schema", DEFAULT_REPLY_SCHEMA),
            model=settings.get("model"),
        )
        try:
            provider_calls += 1
            response = provider.create_response(request)
        except Exception:
            failure = "provider_error"
    finally:
        ledger.close(question_id, now())

    entries = ledger.entries(question_id)
    if ledger.spent(question_id):
        failure = "budget_spent"

    evidence = receipt.served_evidence(response, entries) if response is not None else {}
    checked = None
    if failure is None:
        message = next(
            (item for item in reversed(response.get("output", [])) if item.get("type") == "message"),
            {},
        )
        reply_text = next(
            (part.get("text") for part in message.get("content", []) if part.get("type") == "output_text"),
            None,
        )
        reply = None
        if isinstance(reply_text, str):
            try:
                reply = json.loads(reply_text)
            except (ValueError, RecursionError):
                pass
        checked = check.check(reply, evidence)
        if not checked["schema_ok"]:
            failure = "schema_mismatch"

    record_request = dict(
        request,
        tools=[
            {
                **tool,
                "headers": {
                    name: value for name, value in tool["headers"].items()
                    if name != "X-Request-Key"
                },
            }
            for tool in request["tools"]
        ],
        instructions_version=settings.get("instructions_version"),
        settings={
            "max_tool_calls": settings.get("max_tool_calls", 8),
            "max_result_chars": settings.get("max_result_chars", 24000),
        },
        submission_id=submission_id,
        key_sha256=hashlib.sha256(key.encode()).hexdigest(),
        store_sha256=store_sha256,
        provider_calls=provider_calls,
    )
    with closing(store.open_store(store_path)) as db:
        result = record.build_record(
            question, question_id, scope, record_request, response,
            "failed" if failure else "ok", failure, entries, evidence, checked, db, now(),
        )
    record.write_record(result, records)
    ledger.store_record(submission_id, result)
    return result
