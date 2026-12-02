import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from decimal import Context, Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext

from filingqa import ask, canonical


class ProviderError(Exception):
    kind: str

    def __init__(self, kind: str, message: str = ""):
        super().__init__(message)
        self.kind = kind


class _ReturnHttpResponse(urllib.request.HTTPErrorProcessor):
    # Return all statuses before urllib dispatches redirects or other HTTP errors.
    def http_response(self, request, response):
        return response

    https_response = http_response


def post_json(
    url: str, headers: dict[str, str], body: bytes, timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_ReturnHttpResponse())
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise error.reason from None
        raise
    except http.client.HTTPException as error:
        raise OSError("no HTTP response") from error

    limit = 8 * 1024 * 1024
    with response:
        # One extra byte distinguishes a full-size body from an oversized stream.
        data = response.read(limit + 1)
        if len(data) > limit:
            raise OSError("response too large")
        return response.status, data


def _reject_json_constant(value: str) -> None:
    raise ValueError("non-JSON constant")


class OpenAIProvider:
    def __init__(
        self, api_key: str, model: str, prices: dict | None = None,
        timeout_seconds: float = 180.0, transport=post_json,
        url: str = "https://api.openai.com/v1/responses", extra: dict | None = None,
    ):
        if not api_key:
            raise ValueError("no provider key")
        self._api_key = api_key
        self._model = model
        self._prices = prices if prices is not None else {}
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._url = url
        self._extra = {
            "parallel_tool_calls": False,
            "max_output_tokens": 8000,
            "reasoning": {"effort": "medium"},
        } if extra is None else extra
        self.calls = 0
        self.last_error: str | None = None

    def create_response(self, request: dict) -> dict:
        self.calls += 1
        self.last_error = None
        body = request.copy()
        body.setdefault("model", self._model)
        for key, value in self._extra.items():
            body.setdefault(key, value)
        encoded = canonical(body)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            status, data = self._transport(self._url, headers, encoded, self._timeout_seconds)
        except Exception as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            kind = "timeout" if isinstance(reason, TimeoutError) else "connection"
            self.last_error = kind
            raise ProviderError(kind) from None

        try:
            response = json.loads(data.decode("utf-8"), parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            response = None

        if status != 200:
            kind = f"http_{status}"
            self.last_error = kind
            error = response.get("error") if isinstance(response, dict) else None
            message = error.get("message") if isinstance(error, dict) else None
            if isinstance(message, str) and message:
                message = message.replace(self._api_key, "[key]")[:300]
                message = re.sub(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]", " ", message)
                message = message.encode("utf-8", errors="replace").decode("utf-8")
                print(f"{kind}: {message}", file=sys.stderr)
            else:
                print(kind, file=sys.stderr)
            raise ProviderError(kind) from None

        price = self._prices.get(body["model"])
        try:
            return normalise(response, price if isinstance(price, dict) else None)
        except ProviderError as error:
            self.last_error = error.kind
            raise


def normalise(body: dict, price: dict | None = None) -> dict:
    if not isinstance(body, dict):
        raise ProviderError("not_json")
    if body.get("error") is not None:
        raise ProviderError("error")
    if body.get("status") not in (None, "completed"):
        raise ProviderError("incomplete")
    output = body.get("output")
    if not isinstance(output, list):
        raise ProviderError("no_output")

    items = [item for item in output if isinstance(item, dict)]
    if any(item.get("type") == "mcp_list_tools" and item.get("error") is not None for item in items):
        raise ProviderError("tools_unreachable")
    if any(item.get("type") == "mcp_approval_request" for item in items):
        raise ProviderError("approval_requested")
    last_message = next((item for item in reversed(items) if item.get("type") == "message"), {})
    content = last_message.get("content")
    if isinstance(content, list):
        part_types = [part.get("type") for part in content if isinstance(part, dict)]
        if "refusal" in part_types and "output_text" not in part_types:
            raise ProviderError("refusal")

    normalised_output = output.copy()
    for index, item in enumerate(output):
        if not isinstance(item, dict) or item.get("type") != "mcp_call":
            continue
        if "error" in item and item.get("status") is not None:
            continue
        call = item.copy()
        call.setdefault("error", None)
        if call.get("status") is None:
            completed = call["error"] is None and isinstance(call.get("output"), str)
            call["status"] = "completed" if completed else "failed"
        normalised_output[index] = call
    return {"output": normalised_output, "usage": usage_and_cost(body.get("usage"), price)}


def usage_and_cost(usage: object, price: dict | None) -> dict | None:
    if not isinstance(usage, dict):
        return None

    input_details = usage.get("input_tokens_details")
    output_details = usage.get("output_tokens_details")
    counts = {
        "input_tokens": usage.get("input_tokens"),
        "cached_tokens": input_details.get("cached_tokens") if isinstance(input_details, dict) else None,
        "output_tokens": usage.get("output_tokens"),
        "reasoning_tokens": output_details.get("reasoning_tokens") if isinstance(output_details, dict) else None,
        "total_tokens": usage.get("total_tokens"),
    }
    result = {
        name: count for name, count in counts.items()
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0
    }
    if price is None or "input_tokens" not in result or "output_tokens" not in result:
        return result

    price_names = ("input", "cached_input", "output")
    prices = {name: price.get(name) for name in price_names}
    if any(not isinstance(value, str) for value in prices.values()):
        return result
    try:
        rates = [Decimal(value) for value in prices.values()]
    except InvalidOperation:
        return result
    if any(not rate.is_finite() or rate < 0 for rate in rates):
        return result

    input_tokens = result["input_tokens"]
    output_tokens = result["output_tokens"]
    cached_tokens = min(result.get("cached_tokens", 0), input_tokens)
    billed_counts = (input_tokens - cached_tokens, cached_tokens, output_tokens)
    # Keep every digit through the sum, including when the rates have different scales.
    lowest_place = min(0, *(rate.as_tuple().exponent for rate in rates))
    highest_place = max(0, *(rate.adjusted() for rate in rates))
    count_digits = Decimal(max(billed_counts)).adjusted() + 1
    precision = highest_place - lowest_place + count_digits + 2
    with localcontext(Context(prec=precision, rounding=ROUND_HALF_EVEN)):
        microdollars = sum(count * rate for count, rate in zip(billed_counts, rates))
        dollars = microdollars.quantize(Decimal(1)).scaleb(-6)
    result["price_per_million"] = prices
    result["cost_usd"] = format(dollars, "f")
    return result


def live_reply_schema() -> dict:
    def copy_without_constraints(node):
        if isinstance(node, dict):
            return {
                key: copy_without_constraints(value)
                for key, value in node.items()
                if key not in ("minLength", "minItems", "pattern")
            }
        if isinstance(node, list):
            return [copy_without_constraints(value) for value in node]
        return node

    return copy_without_constraints(ask.DEFAULT_REPLY_SCHEMA)
