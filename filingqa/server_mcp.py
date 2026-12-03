import json
import weakref
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from uuid import uuid4

from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from filingqa import canonical, embed, index, provenance, store, tools
from filingqa.ledger import Ledger, Refused


_BUDGET_SPENT = b'{"v":1,"error":{"code":"budget_spent"}}'
_REFUSED = '{"v":1,"error":{"code":"refused"}}'
_STOP_NOTE = "No more searches: answer now from what you have."
_COUNTDOWN = {
    2: "2 tool calls left for this question.",
    1: "1 tool call left for this question.",
    0: "That was the last tool call: answer now from what you have.",
}


def _with_countdown(call_id, tool, result, note, allowance):
    items = list(result["items"])
    result = {**result, "items": items, "note": [*result.get("note", []), note]}
    omitted = result["left_out"]["items"] if result["left_out"] else 0
    while len(tools.payload(call_id, tool, result).decode("utf-8")) > allowance:
        if not items or tool == "select_evidence":
            return None
        items.pop()
        omitted += 1
        result["left_out"] = {"items": omitted, "how": "Narrow the request."}
    return result


async def _inspect_post(receive):
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return {}, message
        body.extend(message.get("body", b""))
        if not message.get("more_body", False):
            break

    try:
        request = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        request = None
    return (request if isinstance(request, dict) else {}), {
        "type": "http.request", "body": bytes(body),
    }


def _select_evidence(ledger, key, arguments, call_id, allowance):
    requested = tools.validate("select_evidence", arguments, names=True)["handles"]
    wanted = set(requested)
    copies = {}
    for entry in ledger.entries(ledger.question_of(key)):
        if entry["tool"] != "search_text" or entry["disposition"] != "served":
            continue
        for item in json.loads(entry["payload"])["items"]:
            if item["kind"] == "evidence" and item["handle"] in wanted:
                copies.setdefault(item["handle"], item)
        if copies.keys() == wanted:
            break

    items = []
    for handle in requested:
        if handle not in copies:
            raise tools.ToolError(
                "unknown_handle", f"Handle {handle[:60]} was not served to this question.",
            )
        items.append(copies[handle])

    result = {"items": items, "left_out": None}
    if len(tools.payload(call_id, "select_evidence", result).decode("utf-8")) > allowance:
        raise tools.ToolError("too_small", "The selection exceeds max_chars")
    return result


def _served_handles(ledger, key):
    """Handles already served to the question of `key`; empty when there is none."""
    try:
        question_id = ledger.question_of(key)
    except Refused:
        return frozenset()
    return frozenset(handle for entry in ledger.entries(question_id)
                     for handle in (entry["handles"] or []))


def build_app(store_path: Path, ledger: Ledger, bearer_token: str,
              clock=lambda: datetime.now(timezone.utc),
              settings: tools.SearchSettings | None = None, index_path: Path | None = None,
              companies=None, soft_stop=False, quota=False, drop_served=False):
    fingerprint_lock = Lock()
    cached_fingerprint = None

    def store_stamp():
        stat = store_path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ino

    @contextmanager
    def open_fingerprinted_store():
        nonlocal cached_fingerprint
        while True:
            stamp = store_stamp()
            with closing(store.open_store(store_path)) as db:
                with fingerprint_lock:
                    if cached_fingerprint is None or cached_fingerprint[0] != stamp:
                        digest = store.fingerprint(store_path)
                    else:
                        digest = cached_fingerprint[1]
                    # A replacement during setup can leave SQLite and the path on different files.
                    if store_stamp() != stamp:
                        continue
                    cached_fingerprint = (stamp, digest)
                yield db, digest
                return

    vector_mode = settings is not None and settings.mode in ("vector", "hybrid")
    embedder = settings.embedder if settings is not None else None
    search_index = settings.index if settings is not None else None
    if vector_mode and (embedder is None or (index_path is None and search_index is None)):
        raise ValueError("vector search needs an index and an embedder")
    if index_path is not None or search_index is not None:
        with open_fingerprinted_store() as (_, store_sha256):
            if index_path is not None:
                search_index = index.open_index(
                    index_path, store_sha256, embedder.name if embedder is not None else None,
                )
            elif search_index.store_sha256 != store_sha256:
                raise index.IndexMismatch("store_changed")
        if embedder is not None and (
            search_index.embedder != embedder.name or search_index.dims != embedder.dims
        ):
            if index_path is not None:
                search_index.close()
            raise index.IndexMismatch("embedder")
        if index_path is not None:
            settings = replace(settings or tools.SearchSettings(), index=search_index)
    index_sha256 = search_index.sha256 if search_index is not None else None
    setup = provenance.server_setup(settings, index_sha256)

    async def list_tools(_context, _params):
        named = companies is not None
        tickers = {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 20,
        }
        facts_description = "Retrieve annual or quarterly financial facts for the requested tickers and metric."
        search_description = "Search filing passages for the requested tickers and return matching excerpts."
        search_properties = {
            "query": {"type": "string", "minLength": 1, "maxLength": 200},
            "tickers": tickers,
            "k": {"type": "integer", "minimum": 1, "maximum": 20 if named else 10, "default": 5},
        }
        if named:
            tickers["items"].update(minLength=1, maxLength=100)
            search_properties["chars"] = {"type": "integer", "minimum": 300, "maximum": 1200, "default": 300}
            facts_description = "Retrieve annual or quarterly financial facts by ticker or company name for a metric."
            search_description = (
                "Search filing passages by ticker or company name and return matching excerpts. "
                "Omit tickers to search the current scope, or the entire corpus if no company scope is set."
            )
        listed = [
            Tool(
                name="get_facts",
                description=facts_description,
                inputSchema={
                    "type": "object",
                    "properties": {
                        "tickers": tickers,
                        "metric": {"type": "string"},
                        "span": {"type": "string", "enum": ["year", "quarter"]},
                        "period_end": {
                            "type": ["string", "null"],
                            "format": "date",
                            "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
                            "default": None,
                        },
                    },
                    "required": ["tickers", "metric", "span"],
                    "additionalProperties": False,
                },
            ),
            Tool(
                name="search_text",
                description=search_description,
                inputSchema={
                    "type": "object",
                    "properties": search_properties,
                    "required": ["query"] if named else ["query", "tickers"],
                    "additionalProperties": False,
                },
            ),
        ]
        if named:
            listed.append(Tool(
                name="select_evidence",
                description="Retrieve exact copies of passages already served by search_text for this question.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "handles": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 6,
                        },
                    },
                    "required": ["handles"],
                    "additionalProperties": False,
                },
            ))
        return ListToolsResult(tools=listed)

    def refuse_call(tool, reason):
        if reason in ("closed", "expired"):
            ledger.log_late(tool, reason, clock())
        return CallToolResult(content=[TextContent(type="text", text=_REFUSED)], isError=True)

    def tool_error_payload(call_id, code, message, details=None):
        error = {"code": code, "message": message}
        if details:
            extra = {key: value for key, value in details.items() if key not in error}
            if extra:
                # Canonical sorting would put some detail keys before code and message.
                error_json = canonical(error)[:-1] + b"," + canonical(extra)[1:]
                return b'{"call_id":' + canonical(call_id) + b',"error":' + error_json + b',"v":1}'
        return canonical({"v": 1, "call_id": call_id, "error": error})

    def stop_call(tool, call_id=None, store_sha256=None):
        now = clock()
        payload = tools.payload(call_id or uuid4().hex, tool, {
            "items": [], "left_out": None, "note": [_STOP_NOTE],
        })
        if call_id is not None:
            try:
                ledger.record(call_id, "stopped", payload, [], store_sha256, now,
                              index_sha256=index_sha256)
            except Refused as error:
                if error.reason != "stopped":
                    return refuse_call(tool, error.reason)
                ledger.log_late(tool, "after_stop", now)
        else:
            ledger.log_late(tool, "after_stop", now)
        return CallToolResult(
            content=[TextContent(type="text", text=payload.decode("utf-8"))], isError=False,
        )

    async def call_tool(context, params):
        key = context.request.headers["x-request-key"]
        tool = params.name
        arguments = params.arguments if params.arguments is not None else {}
        try:
            if soft_stop:
                question_id = ledger.question_of(key)
                stop_count = sum(entry["disposition"] == "stopped"
                                 for entry in ledger.entries(question_id))
                if stop_count >= 4:
                    return stop_call(tool)
                call_id, allowance = ledger.admit(key, tool, arguments, clock(), soft=True)
            else:
                call_id, allowance = ledger.admit(key, tool, arguments, clock())
        except Refused as error:
            if soft_stop and error.reason == "stopped":
                return stop_call(tool)
            if error.reason != "budget_spent":
                return refuse_call(tool, error.reason)
            return CallToolResult(
                content=[TextContent(type="text", text=_BUDGET_SPENT.decode("utf-8"))],
                isError=True,
            )
        try:
            ledger.note_server_setup(call_id, setup)
        except Exception:
            pass
        with open_fingerprinted_store() as (db, store_sha256):
            if soft_stop:
                remaining = ledger.remaining(question_id)
                if not allowance or stop_count or remaining["bad_arguments"] >= 2:
                    return stop_call(tool, call_id, store_sha256)
            scope = ledger.scope_of(key)
            if tool == "search_text" and vector_mode and store_sha256 != search_index.store_sha256:
                disposition = "error"
                payload = tool_error_payload(
                    call_id, "index_mismatch", "the store changed; rebuild the index",
                )
                handles = []
            else:
                options = {"settings": settings} if tool == "search_text" and settings is not None else {}
                if companies is not None:
                    options["companies"] = companies
                    if tool == "search_text":
                        options["max_items"] = 20
                if quota and tool in ("search_text", "get_facts"):
                    options["quota"] = ledger.quota_of(key)
                stage_timings = {}
                try:
                    if tool == "select_evidence" and companies is not None:
                        result = _select_evidence(ledger, key, arguments, call_id, allowance)
                    else:
                        # Searches only: the workflow reads its own get_facts results again.
                        if drop_served and tool == "search_text":
                            served = _served_handles(ledger, key)
                            if served:
                                options["served"] = served
                        with tools.stage_timings() as stage_timings:
                            result = tools.call(
                                db, scope, tool, arguments, call_id, max_chars=allowance, **options,
                            )
                except tools.ToolError as error:
                    disposition = "refused"
                    payload = _BUDGET_SPENT
                    if error.code != "too_small":
                        error_payload = tool_error_payload(
                            call_id, error.code, error.message, error.details,
                        )
                        if len(error_payload.decode("utf-8")) <= min(600, allowance):
                            disposition = "error"
                            payload = error_payload
                    handles = []
                except (ValueError, index.IndexMismatch, embed.EmbedError) as error:
                    if tool != "search_text":
                        raise
                    disposition = "error"
                    if isinstance(error, embed.EmbedError):
                        payload = tool_error_payload(
                            call_id, "embedding_unavailable", "the query could not be embedded; try again",
                        )
                    else:
                        payload = tool_error_payload(call_id, "search_error", "the search failed")
                    handles = []
                else:
                    disposition = "served"
                    embedding = result.get("embedding")
                    if isinstance(embedding, dict):
                        try:
                            ledger.note_server_setup(call_id, {**setup, "embedding": embedding})
                        except Exception:
                            pass
                    if stage_timings:
                        try:
                            ledger.note_timings(call_id, stage_timings)
                        except Exception:
                            pass
        if disposition == "served":
            if soft_stop and (note := _COUNTDOWN.get(remaining["calls"])):
                result = _with_countdown(call_id, tool, result, note, allowance)
                if result is None:
                    return stop_call(tool, call_id, store_sha256)
            payload = tools.payload(call_id, tool, result)
            handles = tools.handles(result)
        if soft_stop and (disposition == "refused" or len(payload.decode("utf-8")) > allowance):
            return stop_call(tool, call_id, store_sha256)
        now = clock()
        try:
            ledger.record(
                call_id, disposition, payload, handles, store_sha256, now,
                index_sha256=index_sha256,
            )
        except Refused as error:
            return refuse_call(tool, error.reason)
        if disposition == "refused":
            ledger.mark_spent(ledger.question_of(key))
        return CallToolResult(
            content=[TextContent(type="text", text=payload.decode("utf-8"))],
            isError=disposition != "served",
        )

    manager = StreamableHTTPSessionManager(
        Server("filingqa", on_list_tools=list_tools, on_call_tool=call_tool),
        stateless=True, json_response=True,
    )
    expected_authorization = f"Bearer {bearer_token}".encode()

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            async with manager.run():
                await send({"type": "lifespan.startup.complete"})
                await receive()
            if index_path is not None:
                search_index.close()
            await send({"type": "lifespan.shutdown.complete"})
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1000})
            return

        if scope["path"] != "/mcp":
            status = 404
        else:
            headers = dict(scope["headers"])
            authorization = headers.get(b"authorization", b"")
            key = headers.get(b"x-request-key", b"")
            if not bearer_token or not compare_digest(authorization, expected_authorization):
                status = 401
            else:
                key = key.decode("latin-1")
                state = ledger.key_state(key, clock()) if key else "unknown"
                if soft_stop and state == "spent" and not ledger.spent(ledger.question_of(key)):
                    state = "live"
                if state == "spent" and scope["method"] == "POST":
                    request, message = await _inspect_post(receive)
                    if request.get("method") != "tools/list":
                        # The MCP transport still needs the body consumed to identify the method.
                        async def replay():
                            nonlocal message
                            if message is not None:
                                first, message = message, None
                                return first
                            return await receive()

                        await manager.handle_request(scope, replay, send)
                        return
                elif state in ("live", "spent"):
                    await manager.handle_request(scope, receive, send)
                    return
                elif state in ("closed", "expired") and scope["method"] == "POST":
                    request, _ = await _inspect_post(receive)
                    if request.get("method") == "tools/call":
                        params = request.get("params")
                        name = params.get("name") if isinstance(params, dict) else None
                        ledger.log_late(name if isinstance(name, str) and name else "unknown",
                                        state, clock())
                status = 403
                if state != "spent":
                    reason = "unknown_key" if state == "unknown" else state
                    await send({"type": "http.response.start", "status": status,
                                "headers": [(b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": canonical({"error": reason})})
                    return

        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app.state = SimpleNamespace(search_index=search_index if index_path is not None else None)
    if index_path is not None:
        # An app that is built but never served gets no lifespan shutdown.
        weakref.finalize(app, search_index.close)
    return app
