import hashlib
import secrets
import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from . import check, companies, provenance, receipt, record, source_digest, standin, store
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
    try:
        for value in (question, submission_id, *scope.tickers, *scope.forms):
            value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("not text") from error

    reserved_at = now()
    if not ledger.reserve_submission(submission_id, question, scope, reserved_at):
        if not ledger.submission_matches(submission_id, question, scope):
            raise ValueError("submission id reused")
        stored = ledger.stored_record(submission_id)
        return {"status": "pending"} if stored is None else stored

    resolution = None
    table = settings.get("companies")
    if table is not None:
        try:
            resolution = companies.resolve(table, question)
        except Exception:
            resolution = {"v": 1, "error": "the question could not be resolved"}

    effective = companies.effective_scope(resolution, scope.tickers)
    effective_scope = Scope(tuple(effective["tickers"]) if table is not None else scope.tickers, companies.ALL_FORMS)
    scope_note = None
    if effective["set_aside"]:
        given = ", ".join(scope.tickers)
        named = ", ".join(effective_scope.tickers)
        scope_note = f"The companies chosen ({given}) were set aside: the question names {named}."

    question_id = None
    store_sha256 = None
    source_digests = None
    request = None
    asker = None
    question_setup = None
    provider_calls = 0
    response = None
    failure = None
    close_failed = False
    entries = []
    recorded_at = reserved_at
    build_attempted = False
    record_request = {
        "submission_id": submission_id,
        "key_sha256": None,
        "scope_requested": {"tickers": list(scope.tickers), "forms": list(scope.forms)},
        "scope_note": scope_note,
    }

    def read_asker_parts(request):
        try:
            return provenance.asker_parts(settings, request, store_sha256, source_digests=source_digests)
        except Exception:
            return None

    def build_final(provider_response, evidence, checked, db):
        nonlocal question_setup
        if question_setup is None:
            asking_parts = read_asker_parts(None) if request is None else asker
            try:
                server_setups = ledger.server_setups(question_id)
            except Exception:
                server_setups = None
            if asking_parts is not None:
                try:
                    question_setup = provenance.setup(asking_parts, server_setups)
                except Exception:
                    pass
            if question_setup is None:
                question_setup = {
                    "fingerprint": None,
                    "parts": {},
                    "errors": {"setup": "could not compute the question setup"},
                }
        return record.build_record(
            question, question_id, effective_scope,
            dict(record_request, provider_calls=provider_calls, store_sha256=store_sha256),
            provider_response, "failed" if failure else "ok", failure, entries,
            evidence, checked, db, recorded_at,
            setup=question_setup, fetch_times=None, source_digests=source_digests,
            resolution=resolution,
        )

    def rebuild_after_persistence_error():
        nonlocal failure
        failure = failure or "internal_error"
        return build_final(None, {}, None, None)

    def store_minimal():
        unknown_embeddings = {
            "provider": None, "model": None, "calls": None, "tokens": None, "cost_usd": None,
        }
        try:
            observed = response if isinstance(response, dict) else {}
            model = observed.get("model")
            if not isinstance(model, str):
                model = (request or {}).get("model", settings.get("model"))
            usage = observed.get("usage")
            usage = usage if isinstance(usage, dict) else None
            workflow = observed.get("workflow")
            try:
                known_entries = ledger.entries(question_id)
            except Exception:
                known_entries = None
            cost = record._record_cost(
                model, usage, {} if workflow is None else workflow, known_entries or (),
            )
            cost["answer"]["calls"] = provider_calls
            if known_entries is None:
                cost["embeddings"] = unknown_embeddings
                cost["total_excludes"] = ["embeddings"]
            if provider_calls > 0 and workflow is None and settings.get("ask_mode") == "workflow":
                cost["helpers"].update(models=None, calls=None, cost_usd=None, by_step=None)
            # Unlike a full record, a part that is lost makes the whole total unknown.
            if any(cost[part]["cost_usd"] is None for part in ("answer", "helpers", "embeddings")):
                cost["total_usd"] = None
        except Exception:
            cost = {
                "answer": {"provider": "openai", "model": None, "calls": None, "cost_usd": None},
                "helpers": {
                    "provider": "anthropic", "models": None, "calls": None,
                    "cost_usd": None, "by_step": None,
                },
                "embeddings": unknown_embeddings,
                "total_usd": None,
                "total_excludes": ["embeddings"],
                "mismatch": None,
            }

        minimal = {
            "record_version": 1,
            "question_id": question_id,
            "submission_id": submission_id,
            "question": question,
            "created": recorded_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "status": "failed",
            "failure": failure or "internal_error",
            "outcome": None,
            "scope": {"tickers": list(effective_scope.tickers), "forms": list(effective_scope.forms)},
            "instructions_version": None,
            "model": None,
            "settings": None,
            "key_sha256": None,
            "store_sha256": store_sha256,
            "provider_calls": provider_calls,
            "seconds": None,
            "tokens": None,
            "cost": cost,
            "ledger": [],
            "reply": None,
            "sections": [],
            "rejected": [],
            "not_found": [],
            "unavailable": [],
            "provenance": None,
        }
        ledger.store_record(submission_id, minimal)
        return minimal

    fingerprint = settings.get("fingerprint")

    def fingerprint_store():
        if fingerprint is None:
            return store.fingerprint(store_path)
        return fingerprint(store_path)

    try:
        try:
            store_sha256 = fingerprint_store()
        except OSError:
            pass
        try:
            source_digests = source_digest.read_digests(store_path, store_sha256)
        except Exception:
            source_digests = {
                "sha256": None,
                "filings": None,
                "reason": "the source digests file could not be read",
            }

        question_id = "q-" + secrets.token_hex(6)
        key = secrets.token_hex(32)
        record_request.update(
            key_sha256=hashlib.sha256(key.encode()).hexdigest(),
            instructions_version=settings.get("instructions_version"),
            settings={
                "max_tool_calls": settings.get("max_tool_calls", 8),
                "max_result_chars": settings.get("max_result_chars", 24000),
            },
        )
        try:
            ledger.open_question(
                question_id,
                key,
                effective_scope,
                record_request["settings"]["max_tool_calls"],
                record_request["settings"]["max_result_chars"],
                settings.get("key_ttl_seconds", 300),
                now(),
                per_call=settings.get("per_call", 6000),
                **({"quota": settings["quota"]} if "quota" in settings else {}),
            )
            provider_input = question
            if settings.get("scope_in_input") is True:
                company_scope = ", ".join(effective_scope.tickers) or "every company in the corpus"
                provider_input += (
                    f"\n\nCompanies in scope: {company_scope}."
                    f"\nForms in scope: {', '.join(effective_scope.forms)}."
                )
            request = build_request(
                provider_input,
                settings.get("instructions", DEFAULT_INSTRUCTIONS),
                mcp_url,
                bearer_token,
                key,
                ["get_facts", "search_text"],
                settings.get("reply_schema", DEFAULT_REPLY_SCHEMA),
                model=settings.get("model"),
            )
            asker = read_asker_parts(request)
            record_request = dict(
                request,
                **record_request,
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
            )
            try:
                provider_calls += 1
                response = provider.create_response(request)
            except standin.ToolServerRefused as refused:
                failure = "ledger_mismatch" if refused.reason == "unknown_key" else "tools_refused"
            except Exception:
                failure = "provider_error"
        finally:
            try:
                ledger.close(question_id, now())
            except Exception:
                close_failed = True
                try:
                    ledger.close(question_id, now())
                except Exception:
                    pass

        entries = ledger.entries(question_id)
        with ExitStack() as stack:
            db = None
            if failure is None:
                if store_sha256 is None:
                    failure = "store_unavailable"
                else:
                    try:
                        current_sha256 = fingerprint_store()
                        db = stack.enter_context(closing(store.open_store(store_path)))
                        after_open_sha256 = fingerprint_store()
                        tables = {name for (name,) in db.execute(
                            "SELECT name FROM sqlite_schema WHERE type = 'table'"
                        )}
                    except (OSError, sqlite3.Error):
                        failure = "store_unavailable"
                    else:
                        if not {
                            "filing", "block", "row", "cell", "figure", "unit",
                            "fact", "fact_figure", "passage", "passage_fts", "meta",
                        } <= tables:
                            failure = "store_unavailable"
                        elif (
                            current_sha256 != after_open_sha256
                            or current_sha256 != store_sha256
                            or any(
                                entry["store_sha256"] != current_sha256
                                for entry in entries
                                if entry["disposition"] == "served"
                            )
                        ):
                            failure = "store_mismatch"

            if failure is None and ledger.spent(question_id):
                failure = "budget_spent"

            evidence = {}
            checked = None
            if failure is None:
                if response is not None:
                    evidence = receipt.served_evidence(response, entries)
                reply = record.extract_reply(response)
                if reply is None:
                    failure = "schema_mismatch"
                else:
                    spelling = None
                    if table is not None:
                        try:
                            spelling = companies.spelling_names(table, resolution)
                        except Exception:
                            pass
                    checked = check.check(
                        reply, evidence, spelling,
                        company_count=len(effective_scope.tickers) or None,
                    )
                    if not checked["schema_ok"]:
                        failure = "schema_mismatch"

            if close_failed and failure is None:
                failure = "internal_error"

            recorded_at = now()
            build_attempted = True
            result = build_final(
                response,
                evidence if failure is None else {},
                checked if failure is None else None,
                db if failure is None else None,
            )
    except Exception:
        failure = failure or "internal_error"
        if question_id is None:
            question_id = "q-" + hashlib.sha256(submission_id.encode()).hexdigest()
        for attempt in range(1 if build_attempted else 2):
            try:
                result = build_final(
                    response if not build_attempted and attempt == 0 else None,
                    {}, None, None,
                )
            except Exception:
                continue
            break
        else:
            return store_minimal()

    try:
        record.write_record(result, records)
    except Exception:
        try:
            result = rebuild_after_persistence_error()
        except Exception:
            return store_minimal()
    try:
        ledger.store_record(submission_id, result)
    except Exception:
        try:
            result = rebuild_after_persistence_error()
        except Exception:
            return store_minimal()
        try:
            record.write_record(result, records)
        except Exception:
            pass
        try:
            ledger.store_record(submission_id, result)
        except Exception:
            return store_minimal()
    return result
