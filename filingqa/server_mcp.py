import json
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path
from threading import Lock

from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from filingqa import canonical, store, tools
from filingqa.ledger import Ledger, Refused


async def _inspect_post(receive):
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return False, message
        body.extend(message.get("body", b""))
        if not message.get("more_body", False):
            break

    try:
        request = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        request = None
    is_listing = isinstance(request, dict) and request.get("method") == "tools/list"
    return is_listing, {"type": "http.request", "body": bytes(body)}


def build_app(store_path: Path, ledger: Ledger, bearer_token: str,
              clock=lambda: datetime.now(timezone.utc)):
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

    async def list_tools(_context, _params):
        tickers = {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 20,
        }
        return ListToolsResult(tools=[
            Tool(
                name="get_facts",
                description="Retrieve annual or quarterly financial facts for the requested tickers and metric.",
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
                description="Search filing passages for the requested tickers and return matching excerpts.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 200},
                        "tickers": tickers,
                        "k": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                    },
                    "required": ["query", "tickers"],
                    "additionalProperties": False,
                },
            ),
        ])

    async def call_tool(context, params):
        key = context.request.headers["x-request-key"]
        tool = params.name
        arguments = params.arguments if params.arguments is not None else {}
        try:
            call_id, allowance = ledger.admit(key, tool, arguments, clock())
        except Refused as error:
            if error.reason != "budget_spent":
                raise
            return CallToolResult(
                content=[TextContent(type="text", text='{"v":1,"error":{"code":"budget_spent"}}')],
                isError=True,
            )
        with open_fingerprinted_store() as (db, store_sha256):
            scope = ledger.scope_of(key)
            try:
                result = tools.call(
                    db, scope, tool, arguments, call_id, max_chars=allowance,
                )
            except tools.ToolError as error:
                payload = canonical({
                    "v": 1,
                    "call_id": call_id,
                    "error": {"code": error.code, "message": error.message},
                })
                ledger.record(
                    call_id, "error", payload, [], store_sha256, clock(),
                )
                return CallToolResult(
                    content=[TextContent(type="text", text=payload.decode("utf-8"))],
                    isError=True,
                )
        payload = tools.payload(call_id, tool, result)
        ledger.record(
            call_id, "served", payload, tools.handles(result),
            store_sha256, clock(),
        )
        return CallToolResult(content=[TextContent(type="text", text=payload.decode("utf-8"))])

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
                state = ledger.key_state(key.decode("latin-1"), clock()) if key else "unknown"
                if state == "spent" and scope["method"] == "POST":
                    is_listing, message = await _inspect_post(receive)
                    if not is_listing:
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
                status = 403

        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    return app
