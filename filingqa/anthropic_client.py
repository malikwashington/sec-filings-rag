import json
import time
from decimal import Decimal

from filingqa import canonical
from filingqa.openai_provider import _reject_json_constant, post_json


def _read_json(data):
    return json.loads(data, parse_constant=_reject_json_constant)


_JSON_TYPES = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "null": (type(None),),
    "integer": (int,),
    "number": (int, float),
}

_UNSUPPORTED_SCHEMA_KEYWORDS = {
    "oneOf", "allOf", "not", "$ref", "$defs", "prefixItems", "if", "then", "else",
}


def _validate_schema(schema):
    if isinstance(schema, bool):
        return
    for keyword in schema:
        if keyword in _UNSUPPORTED_SCHEMA_KEYWORDS:
            raise ValueError(f"Unsupported schema keyword: {keyword}")
    for keyword in ("properties", "patternProperties", "dependentSchemas", "definitions"):
        for subschema in schema.get(keyword, {}).values():
            _validate_schema(subschema)
    for keyword in (
        "additionalProperties", "contains", "propertyNames", "additionalItems",
        "unevaluatedProperties", "unevaluatedItems",
    ):
        if keyword in schema:
            _validate_schema(schema[keyword])
    if "items" in schema:
        items = schema["items"]
        if isinstance(items, list):
            for subschema in items:
                _validate_schema(subschema)
        else:
            _validate_schema(items)
    for dependency in schema.get("dependencies", {}).values():
        if isinstance(dependency, (dict, bool)):
            _validate_schema(dependency)
    for subschema in schema.get("anyOf", ()):
        _validate_schema(subschema)


def _json_equal(left, right):
    """JSON Schema equality: booleans never equal numbers, though 1 and 1.0 do."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_json_equal, left, right))
    return type(left) is type(right) and left == right


def _matches_shape(value, schema):
    if isinstance(schema, bool):
        return schema
    types = schema.get("type", ())
    if isinstance(types, str):
        types = (types,)
    if types and not any(type(value) in _JSON_TYPES[kind] for kind in types):
        return False
    if "const" in schema and not _json_equal(value, schema["const"]):
        return False
    if "enum" in schema and not any(_json_equal(value, item) for item in schema["enum"]):
        return False
    if "anyOf" in schema and not any(_matches_shape(value, branch) for branch in schema["anyOf"]):
        return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if not all(key in value for key in schema.get("required", ())):
            return False
        additional = schema.get("additionalProperties", True)
        if not all(_matches_shape(item, properties.get(key, additional))
                   for key, item in value.items()):
            return False
    if isinstance(value, list) and "items" in schema:
        if not all(_matches_shape(item, schema["items"]) for item in value):
            return False
    if "if" in schema:
        branch = "then" if _matches_shape(value, schema["if"]) else "else"
        return _matches_shape(value, schema.get(branch, True))
    return True


def _score(response, schema, result):
    try:
        reply = _read_json(response)
    except (ValueError, RecursionError):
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
        value = _read_json(text)
        if not _matches_shape(value, schema):
            return
    except (ValueError, RecursionError):
        return
    result["value"] = value
    result["status"] = "ok"
    result["reason"] = None


def call(
    model, system, user, schema, *, api_key, effort="low", max_tokens=2000,
    timeout=60.0, price=None, transport=post_json, clock=time.monotonic,
) -> dict:
    _validate_schema(schema)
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
            _score(response, schema, result)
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
