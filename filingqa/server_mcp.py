from contextlib import closing
from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path

from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from filingqa import canonical, store, tools
from filingqa.ledger import Ledger


def build_app(store_path: Path, ledger: Ledger, bearer_token: str,
              clock=lambda: datetime.now(timezone.utc)):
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
        call_id, allowance = ledger.admit(key, tool, arguments, clock())
        with closing(store.open_store(store_path)) as db:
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
                    call_id, "error", payload, [], store.fingerprint(store_path), clock(),
                )
                return CallToolResult(
                    content=[TextContent(type="text", text=payload.decode("utf-8"))],
                    isError=True,
                )
        payload = tools.payload(call_id, tool, result)
        ledger.record(
            call_id, "served", payload, tools.handles(result),
            store.fingerprint(store_path), clock(),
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
            elif not key or ledger.key_state(key.decode("latin-1"), clock()) not in ("live", "spent"):
                status = 403
            else:
                await manager.handle_request(scope, receive, send)
                return

        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    return app
