from datetime import datetime, timezone
from hmac import compare_digest
from pathlib import Path

from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from filingqa.ledger import Ledger


def build_app(store_path: Path, ledger: Ledger, bearer_token: str,
              clock=lambda: datetime.now(timezone.utc)):
    manager = StreamableHTTPSessionManager(
        Server("filingqa"), stateless=True, json_response=True,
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
