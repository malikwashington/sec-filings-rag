import json
import time
from decimal import Decimal

from filingqa import canonical
from filingqa.openai_provider import _reject_json_constant, post_json


def _read_json(data):
    return json.loads(data, parse_constant=_reject_json_constant)


def _score(response, result):
    try:
        reply = _read_json(response)
    except ValueError:
        return
    if not isinstance(reply, dict):
        return

    usage = reply.get("usage")
    if isinstance(usage, dict):
        result["usage"] = usage

    if reply.get("stop_reason") != "end_turn":
        result["reason"] = "Reply did not end normally"
        return
    content = reply.get("content")
    if not isinstance(content, list):
        return
    text = "".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )
    try:
        result["value"] = _read_json(text)
    except ValueError:
        return
    result["status"] = "ok"
    result["reason"] = None


def call(
    model, system, user, schema, *, api_key, effort="low", max_tokens=2000,
    timeout=60.0, price=None, transport=post_json, clock=time.monotonic,
) -> dict:
    if not api_key:
        raise ValueError("An Anthropic API key is required")

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    body = canonical({
        "model": model,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "max_tokens": max_tokens,
        "output_config": {
            "format": {"type": "json_schema", "schema": schema},
            "effort": effort,
        },
    })
    result = {
        "status": "failed",
        "value": None,
        "reason": "Transport error",
        "usage": {},
        "cost_usd": None,
        "seconds": None,
    }
    started = clock()
    try:
        status, response = transport("https://api.anthropic.com/v1/messages", headers, body, timeout)
    except Exception:
        pass
    else:
        if status == 200:
            result["status"] = "unscored"
            result["reason"] = "Unreadable Messages reply"
            _score(response, result)
        else:
            result["reason"] = f"HTTP {status}"
    result["seconds"] = clock() - started

    usage = result["usage"]
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    if price is not None and type(input_tokens) is int and type(output_tokens) is int:
        cost = (
            input_tokens * Decimal(price["input"])
            + output_tokens * Decimal(price["output"])
        ) / 1_000_000
        result["cost_usd"] = format(cost, ".4f")

    if result["reason"] is not None:
        result["reason"] = result["reason"].replace(api_key, "")
    return result
