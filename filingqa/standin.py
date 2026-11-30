import asyncio
import json
from uuid import uuid4

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from filingqa import canonical


class ScriptedProvider:
    def __init__(self, script: dict):
        self.script = script
        self.calls = 0

    def create_response(self, request: dict) -> dict:
        self.calls += 1
        tool = next(tool for tool in request["tools"] if tool["type"] == "mcp")
        output = asyncio.run(self._run_calls(tool))
        output.append({
            "type": "message",
            "content": [{"type": "output_text", "text": json.dumps(self.script["reply"])}],
        })
        return {"output": output}

    async def _run_calls(self, tool: dict) -> list[dict]:
        server_label = tool["server_label"]
        async with (
            create_mcp_http_client(headers=tool["headers"]) as http_client,
            streamable_http_client(tool["server_url"], http_client=http_client) as streams,
            ClientSession(*streams[:2]) as session,
        ):
            await session.initialize()
            listing = await session.list_tools()
            output = [{
                "type": "mcp_list_tools",
                "id": f"mcpl_{uuid4().hex}",
                "server_label": server_label,
                "tools": [
                    {
                        "name": listed.name,
                        "description": listed.description,
                        "input_schema": listed.input_schema,
                    }
                    for listed in listing.tools
                ],
                "error": None,
            }]
            for call in self.script["calls"]:
                name = call["tool"]
                arguments = call["arguments"]
                result = await session.call_tool(name, arguments)
                text = result.content[0].text
                output.append({
                    "type": "mcp_call",
                    "id": f"mcp_{uuid4().hex}",
                    "server_label": server_label,
                    "status": "failed" if result.is_error else "completed",
                    "name": name,
                    "arguments": canonical(arguments).decode("utf-8"),
                    "output": None if result.is_error else text,
                    "error": json.loads(text)["error"] if result.is_error else None,
                })
        return output
