import asyncio
import json
import re
from contextlib import asynccontextmanager
from uuid import uuid4

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from filingqa import canonical


class ToolServerRefused(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


async def _raise_on_refusal(response):
    if response.status_code not in (401, 403):
        return
    await response.aread()
    reason = f"http_{response.status_code}"
    try:
        body = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = None
    if isinstance(body, dict):
        reason = body.get("error", reason)
    raise ToolServerRefused(reason)


@asynccontextmanager
async def _refusal_aware_client(headers):
    async with create_mcp_http_client(headers=headers) as http_client:
        http_client.event_hooks["response"].append(_raise_on_refusal)
        yield http_client


def _substitute_handles(value, calls: list[dict]):
    if isinstance(value, dict):
        return {key: _substitute_handles(item, calls) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute_handles(item, calls) for item in value]
    if isinstance(value, str):
        match = re.fullmatch(r"\$handle:(-?[0-9]+):(-?[0-9]+)", value)
        if match:
            call_index, item_index = map(int, match.groups())
            if call_index < 0 or item_index < 0:
                raise ValueError(f"Invalid handle reference {value}")
            try:
                payload = json.loads(calls[call_index]["output"])
                return payload["items"][item_index]["handle"]
            except (IndexError, KeyError, TypeError) as exc:
                raise ValueError(f"Invalid handle reference {value}") from exc
    return value


def run_calls(tool: dict, calls: list[dict]) -> list[dict]:
    try:
        return asyncio.run(_run_calls(tool, calls))
    except* ToolServerRefused as group:
        first = group.exceptions[0]
        while isinstance(first, BaseExceptionGroup):
            first = first.exceptions[0]
    raise first from None


async def _run_calls(tool: dict, calls: list[dict]) -> list[dict]:
    server_label = tool["server_label"]
    async with (
        _refusal_aware_client(tool["headers"]) as http_client,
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
        for call in calls:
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


class ScriptedProvider:
    def __init__(self, script: dict):
        self.script = script
        self.calls = 0

    def create_response(self, request: dict) -> dict:
        self.calls += 1
        tool = next(tool for tool in request["tools"] if tool["type"] == "mcp")
        output = run_calls(tool, self.script["calls"])
        calls = [item for item in output if item["type"] == "mcp_call"]
        reply = _substitute_handles(self.script["reply"], calls)
        output.append({
            "type": "message",
            "content": [{"type": "output_text", "text": canonical(reply).decode("utf-8")}],
        })
        return {"output": output}
