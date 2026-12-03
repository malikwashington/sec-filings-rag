import hashlib
import json
import math
import os
import re
from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote as url_quote

from filingqa import canonical, facts, meaning, provenance
from filingqa.tools import Scope


def _sec_url(url: str | None) -> str | None:
    return url if url and url.startswith("https://www.sec.gov/") else None


def _tag_words(tag: str) -> str:
    """"us-gaap:AmortizationOfIntangibleAssets" -> "Amortization of intangible assets"."""
    words = re.findall(r"[A-Z][a-z0-9]*|[a-z0-9]+", tag.partition(":")[2] or tag)
    text = " ".join(word if word.isupper() else word.lower() for word in words)
    return text[:1].upper() + text[1:]


def render_fact(db, item) -> dict:
    accession = item["accession"]
    handle = item["handle"]
    metrics = facts.load_metrics(Path(facts.__file__).with_name("resources") / "metrics.json")
    definition = metrics.get(item["metric"], {})
    # A line summed into a total (depreciation, amortisation) is read by its
    # part's own label rule; the total's rule would never match it.
    part = next((part for part in facts.part_definitions(definition)
                 if item.get("tag") in part["candidates"]
                 and item.get("tag") not in definition.get("candidates", ())), None)
    if part is not None:
        definition = part
    ordinal = printed_label = None
    if "label" in definition:
        verdict = meaning.check(db, definition, handle)
        if verdict["ok"]:
            ordinal = verdict["ordinal"]
            printed_label = verdict["label"]
    if part is not None and printed_label is None:
        printed_label = _tag_words(item["tag"])

    company, sec_url, block, row, position, cell_text, figure_count = db.execute(
        """
        SELECT filing.ticker, filing.sec_url, cell.block, cell.row, cell.position,
               cell.text,
               (SELECT COUNT(*) FROM figure AS other
                WHERE other.accession = cell.accession AND other.block = cell.block
                  AND other.row = cell.row AND other.position = cell.position)
        FROM fact_figure
        JOIN figure ON figure.accession = ? AND figure.ordinal = fact_figure.ordinal
        JOIN filing ON filing.accession = figure.accession
        LEFT JOIN cell ON cell.accession = figure.accession AND cell.block = figure.block
                      AND cell.row = figure.row AND cell.position = figure.position
        WHERE fact_figure.fact_id = ? AND (? IS NULL OR fact_figure.ordinal = ?)
        ORDER BY fact_figure.ordinal
        LIMIT 1
        """,
        (accession, handle, ordinal, ordinal),
    ).fetchone()

    value = Decimal(item["value"])
    display = format(value, ",f")
    scale = "units"
    display_source = "tag"
    if figure_count == 1:
        number = cell_text.strip().replace(",", "")
        if number.startswith("(") and number.endswith(")"):
            number = "-" + number[1:-1].strip()
        try:
            cell_value = Decimal(number) if "_" not in number else None
        except InvalidOperation:
            cell_value = None
        if cell_value is not None and cell_value.is_finite():
            sign, digits, exponent = cell_value.as_tuple()
            for shift, label in ((0, "units"), (3, "thousands"), (6, "millions"), (9, "billions")):
                # Shifting the exponent avoids rounding through the decimal context.
                if Decimal((sign, digits, exponent + shift)) == value:
                    display = cell_text
                    scale = label
                    display_source = "cell"
                    break

    return {
        "kind": "fact",
        "value": item["value"],
        "unit": item["unit"],
        "scale": scale,
        "display": display,
        "display_source": display_source,
        "company": company,
        "metric": item["metric"],
        "period_start": item["period_start"],
        "period_end": item["period_end"],
        "accession": accession,
        "filed": item["filed"],
        "sec_url": _sec_url(sec_url),
        "location": {"block": block, "row": row, "position": position} if position is not None else None,
        "label": printed_label,
    }


def render_calc(db, item) -> dict:
    accession = item["accession"]
    sec_url, = db.execute(
        "SELECT sec_url FROM filing WHERE accession = ?", (accession,),
    ).fetchone()
    value = Decimal(item["value"])
    if item["unit"] == "ratio":
        sign, digits, exponent = value.as_tuple()
        percentage = Decimal((sign, digits, exponent + 2))
        with localcontext(rounding=ROUND_HALF_EVEN):
            display = f"{percentage:.1f}%"
    else:
        display = format(value, ",f")

    inputs = []
    for entry in item["inputs"]:
        fact = db.execute(
            """
            SELECT fact.accession, fact.name, fact.span, fact.unit_label, fact.period_start,
                   fact.period_end, fact.value, filing.ticker, filing.filed
            FROM fact
            JOIN filing ON filing.accession = fact.accession
            WHERE fact.fact_id = ?
            """,
            (entry["handle"],),
        ).fetchone()
        rendered = None
        if fact is not None:
            source, tag, span, unit, start, end, stored_value, ticker, filed = fact
            if stored_value is not None and Decimal(stored_value) == Decimal(entry["value"]):
                rendered = render_fact(db, {
                    "handle": entry["handle"],
                    "accession": source,
                    "tag": tag,
                    "span": span,
                    "unit": unit,
                    "period_start": start,
                    "period_end": end,
                    "value": stored_value,
                    "ticker": ticker,
                    "filed": filed,
                    "metric": entry["metric"],
                })
        inputs.append({"role": entry["role"], "metric": entry["metric"], "rendered": rendered})

    figure = {
        "kind": "calc",
        "value": item["value"],
        "unit": item["unit"],
        "display": display,
        "company": item["ticker"],
        "metric": item["metric"],
        "rule": item["rule"],
        "places": item["places"],
        "period_start": item["period_start"],
        "period_end": item["period_end"],
        "accession": accession,
        "filed": item["filed"],
        "sec_url": _sec_url(sec_url),
        "inputs": inputs,
    }
    # A figure with more than one route names the route it took, e.g.
    # "EBITDA (from pre-tax income)"; other calculations carry neither key.
    for field in ("label", "basis"):
        if field in item:
            figure[field] = item[field]
    return figure


def render_text(db, item, start=None, end=None) -> dict:
    accession, location = item["handle"][2:].split("/")
    block_number, interval = location.split("@")
    block = int(block_number)
    served_start, served_end = map(int, interval.split("-"))
    start = served_start if start is None else start
    end = served_end if end is None else end

    block_text, passage_start, passage_end, filed, sec_url, company = db.execute(
        """
        SELECT block.text, passage.start, passage.end, filing.filed, filing.sec_url, filing.ticker
        FROM passage
        JOIN block ON block.accession = passage.accession AND block.ordinal = passage.block
        JOIN filing ON filing.accession = passage.accession
        WHERE passage.accession = ? AND passage.block = ?
          AND passage.start <= ? AND ? < passage.end
        """,
        (accession, block, start, start),
    ).fetchone()

    sec_url = _sec_url(sec_url)
    quote = block_text[start:end]
    words = []
    # The character window can begin mid-word.
    for word in quote.split()[1:]:
        if any(char.isdigit() for char in word):
            continue
        words.append(word)
        if len(words) == 6:
            break
    link = sec_url
    if sec_url is not None and words:
        # URL quoting leaves hyphens intact, but text fragments use them for prefix and suffix syntax.
        fragment = url_quote(" ".join(words), safe="").replace("-", "%2D")
        link = sec_url + "#:~:text=" + fragment
    return {
        "kind": "text",
        "company": company,
        "quote": quote,
        "context": block_text[passage_start:passage_end],
        "accession": accession,
        "filed": filed,
        "sec_url": sec_url,
        "block": block,
        "start": start,
        "end": end,
        "link": link,
    }


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def extract_reply(provider_response: dict | None) -> object | None:
    output = provider_response.get("output") if isinstance(provider_response, dict) else None
    if not isinstance(output, list):
        return None

    message = next(
        (item for item in reversed(output)
         if isinstance(item, dict) and item.get("type") == "message"),
        {},
    )
    content = message.get("content")
    if not isinstance(content, list):
        return None

    reply_text = next(
        (part.get("text") for part in content
         if isinstance(part, dict) and part.get("type") == "output_text"),
        None,
    )
    if not isinstance(reply_text, str):
        return None
    try:
        reply_text.encode("utf-8")
        reply = json.loads(reply_text, parse_constant=_reject_json_constant)
        json.dumps(reply, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return reply
    except (ValueError, RecursionError):
        return None


def _is_json_value(value: object) -> bool:
    value_type = type(value)
    if value_type is dict:
        return all(type(key) is str and _is_json_value(item) for key, item in value.items())
    if value_type is list:
        return all(_is_json_value(item) for item in value)
    if value_type is float:
        return math.isfinite(value)
    return value is None or value_type in (str, bool, int)


def _copy_usage(usage: object) -> dict | None:
    try:
        if type(usage) is dict and _is_json_value(usage):
            canonical(usage)
            return deepcopy(usage)
    except (ValueError, RecursionError):
        pass
    return None


def _decimal_cost(value: object) -> Decimal | None:
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value):
        return Decimal(value)
    return None


def _sum_costs(costs: Sequence[Decimal | None]) -> Decimal | None:
    amounts = [cost for cost in costs if cost is not None]
    if len(amounts) != len(costs):
        return None
    if not amounts:
        return Decimal(0)
    with localcontext() as context:
        places = min(amount.as_tuple().exponent for amount in amounts)
        digits = max(amount.adjusted() for amount in amounts) - places + 1
        context.prec = digits + len(str(len(amounts)))
        return sum(amounts, Decimal(0))


def _helper_steps(workflow: dict):
    yield "needs", workflow.get("needs")
    for round_ in workflow.get("rounds", []):
        for judged in round_.get("judged", []):
            yield "judge", judged
        yield "enough", round_.get("enough")


def _embedding_cost(entries: Sequence[dict]) -> dict:
    provider = "voyage"
    model = "voyage-4-large"
    calls = 0
    tokens = 0
    for entry in entries:
        embedding = (entry.get("server_setup") or {}).get("embedding")
        if not embedding or not embedding["calls"]:
            continue
        provider = embedding["provider"]
        model = embedding["model"]
        calls += embedding["calls"]
        if tokens is not None:
            reported = embedding["tokens"]
            tokens = tokens + reported if reported is not None else None

    cost = "0" if calls == 0 else None
    if calls and tokens is not None:
        cost = embedding_cost_usd(model, tokens)

    return {"provider": provider, "model": model, "calls": calls, "tokens": tokens, "cost_usd": cost}


def embedding_cost_usd(model: str, tokens: int) -> str | None:
    """Dollars for `tokens` input tokens at the model's rate in prices.json, to
    six places, or None when the model has no price. `filingqa index` uses it too."""
    price_path = Path(__file__).with_name("resources") / "prices.json"
    prices = json.loads(price_path.read_text(encoding="utf-8"), parse_float=Decimal)
    if model not in prices:
        return None
    rate = Decimal(prices[model]["input"])
    with localcontext(rounding=ROUND_HALF_EVEN) as context:
        context.prec = max(context.prec, len(str(tokens)) + len(rate.as_tuple().digits))
        return format((Decimal(tokens) * rate).scaleb(-6), ".6f")


def _record_cost(model, usage: dict | None, workflow: dict, entries: Sequence[dict] = ()) -> dict:
    answer_cost = usage.get("cost_usd") if usage is not None else None
    answer_amount = _decimal_cost(answer_cost)
    if answer_amount is None:
        answer_cost = None

    settings = workflow.get("settings", {})
    models = []
    step_costs = {}
    for step, row in _helper_steps(workflow):
        if row is None or row.get("usage") is None:
            continue
        helper_model = settings.get(f"{step}_model")
        if helper_model is not None and helper_model not in models:
            models.append(helper_model)
        step_costs.setdefault(step, []).append(_decimal_cost(row.get("cost_usd")))

    by_step = {}
    subtotals = []
    for step, costs in step_costs.items():
        subtotal = _sum_costs(costs)
        subtotals.append(subtotal)
        by_step[step] = {
            "calls": len(costs),
            "cost_usd": format(subtotal, "f") if subtotal is not None else None,
        }
    helpers_amount = _sum_costs(subtotals)
    helpers_cost = format(helpers_amount, "f") if helpers_amount is not None else None
    embeddings = _embedding_cost(entries)
    embedding_amount = _decimal_cost(embeddings["cost_usd"])
    total_excludes = ["embeddings"] if embedding_amount is None else []
    total_cost = answer_cost
    if by_step or (embeddings["calls"] and embedding_amount is not None):
        amounts = [answer_amount, helpers_amount]
        if embedding_amount is not None:
            amounts.append(embedding_amount)
        total = _sum_costs(amounts)
        total_cost = format(total, "f") if total is not None else None

    workflow_cost = workflow.get("cost_usd")
    workflow_amount = _decimal_cost(workflow_cost)
    mismatch = None
    if workflow_amount is not None and helpers_amount is not None and workflow_amount != helpers_amount:
        mismatch = {"workflow_cost_usd": workflow_cost, "steps_sum_usd": helpers_cost}

    return {
        "answer": {"provider": "openai", "model": model, "calls": 1, "cost_usd": answer_cost},
        "helpers": {
            "provider": "anthropic", "models": models,
            "calls": sum(len(costs) for costs in step_costs.values()),
            "cost_usd": helpers_cost, "by_step": by_step,
        },
        "embeddings": embeddings,
        "total_usd": total_cost,
        "total_excludes": total_excludes,
        "mismatch": mismatch,
    }


def _need_period(period: str | None) -> tuple[str, str | None]:
    quarter = re.fullmatch(r"(?:FY)?([0-9]{4})-Q([1-4])", period or "")
    if quarter:
        year, number = quarter.groups()
        return "quarter", f"{year}-{('03-31', '06-30', '09-30', '12-31')[int(number) - 1]}"
    try:
        return "year", date.fromisoformat(period).isoformat() if period else None
    except ValueError:
        return "year", None


def _unknown_metric_status(metric, available) -> str:
    return f"unknown metric: {metric}; available: {', '.join(available)}"


def _ledger_payload(entry: dict) -> dict:
    try:
        payload = json.loads(entry.get("payload"))
    except (TypeError, ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _unavailable_rows(resolution, workflow, entries, ledger) -> list[dict]:
    fields = ("ticker", "metric", "span", "period_end", "status")
    rows = {}

    def add(ticker, metric, span, period_end, status, sequence):
        key = (ticker, metric, span, period_end, status)
        rows.setdefault(key, dict(zip(fields, key), sequence=sequence))

    for company in (resolution or {}).get("not_in_corpus", []):
        add(company["ticker"], None, None, None,
            f"company not in the corpus: {company['name']}", None)

    for entry in entries:
        if entry["disposition"] != "error" or entry["tool"] not in ("get_facts", "search_text"):
            continue
        error = _ledger_payload(entry).get("error")
        arguments = entry["arguments"]
        if not isinstance(error, dict) or not isinstance(arguments, dict):
            continue
        tickers = arguments.get("tickers")
        if not isinstance(tickers, list) or not all(isinstance(ticker, str) for ticker in tickers):
            continue
        metric = arguments.get("metric")
        span = arguments.get("span")
        if any(value is not None and not isinstance(value, str) for value in (metric, span)):
            continue
        if error.get("code") == "unknown_metric" and entry["tool"] == "get_facts":
            available = error.get("available")
            period_end = arguments.get("period_end")
            if (
                metric is None or span is None
                or (period_end is not None and not isinstance(period_end, str))
                or not isinstance(available, list)
                or not all(isinstance(name, str) for name in available)
            ):
                continue
            for ticker in tickers:
                add(ticker, metric, span, period_end,
                    _unknown_metric_status(metric, available), entry["sequence"])
        elif error.get("code") in ("not_in_corpus", "unknown_company") and tickers:
            message = error.get("message")
            if isinstance(message, str):
                add(tickers[0], metric, span, None, message, entry["sequence"])

    workflow = workflow if isinstance(workflow, dict) else {}
    needs = workflow.get("needs", {})
    unknown = needs.get("unknown_metrics", [])
    if unknown:
        available = facts.load_metrics(Path(__file__).with_name("resources") / "metrics.json")
        for item in unknown:
            ticker, metric = (item.get("company") or "", item["metric"]) if isinstance(item, dict) else ("", item)
            add(ticker, metric, None, None, _unknown_metric_status(metric, available), None)

    statuses = {}
    for entry in entries:
        if entry["disposition"] != "served" or entry["tool"] != "get_facts":
            continue
        items = _ledger_payload(entry).get("items")
        if isinstance(items, list):
            statuses[entry["sequence"]] = [
                item for item in items
                if isinstance(item, dict) and item.get("kind") == "status"
                and all(isinstance(item.get(field), str) for field in ("ticker", "metric", "span", "status"))
                and "period_end" in item
                and (item["period_end"] is None or isinstance(item["period_end"], str))
            ]

    # Calculated measures (ebitda, margins) are looked up with get_facts too, so a
    # missing one is listed the same way as a missing reported fact.
    fact_needs = {need["id"]: need for need in needs.get("items", []) if need["kind"] in ("fact", "calculated")}
    actions = [
        action for round_ in workflow.get("rounds", []) for action in round_["actions"]
        if action["tool"] == "get_facts"
    ]
    for gap in workflow.get("unmet", []):
        need = fact_needs.get(gap["need"])
        if need is None:
            continue
        ticker, metric = gap["ticker"], gap["metric"]
        span, need_end = _need_period(need["period"])
        period_end = need_end
        status = "not found in the filings searched"
        sequence = None
        for action in actions:
            arguments = action["arguments"]
            if action["need"] != need["id"] or ticker not in arguments["tickers"]:
                continue
            call_sequence = action["sequence"]
            call_span = arguments["span"]
            call_end = arguments.get("period_end", need_end)
            if sequence is None:
                sequence, span, period_end = call_sequence, call_span, call_end
            item = next((
                item for item in statuses.get(call_sequence, [])
                if (item["ticker"], item["metric"], item["span"]) == (ticker, metric, call_span)
                and (call_end is None or item["period_end"] == call_end)
            ), None)
            if item is not None:
                sequence, span, period_end = call_sequence, call_span, call_end
                status = item["status"]
                break
        add(ticker, metric, span, period_end, status, sequence)

    for receipt in ledger:
        if receipt["matched"]:
            for item in statuses.get(receipt["sequence"], []):
                if item["period_end"] is not None:
                    add(*(item[field] for field in fields), receipt["sequence"])
    return list(rows.values())


def _key_figures(db, workflow, entries, ledger) -> list[dict] | None:
    if not isinstance(workflow, dict):
        return None

    from filingqa import retrieve_first

    annual = {}
    not_reported = set()
    for entry, receipt in zip(entries, ledger):
        if entry["tool"] != "get_facts" or not receipt["matched"]:
            continue
        payload = _ledger_payload(entry)
        items = payload.get("items")
        if not isinstance(items, list):
            continue
        arguments = entry["arguments"]
        if not items and payload.get("left_out") is None and arguments.get("span") == "year":
            not_reported.update((ticker, arguments["metric"]) for ticker in arguments["tickers"])
        for item in items:
            if not isinstance(item, dict) or item.get("span") != "year":
                continue
            key = (item["ticker"], item["metric"])
            if item["kind"] == "status":
                not_reported.add(key)
            elif item["kind"] == "evidence" and item["handle"].startswith(("F-", "C-")):
                annual.setdefault(key, {}).setdefault(item["period_end"], item)

    rows = []
    for ticker in workflow.get("scope", {}).get("tickers", []):
        for metric in retrieve_first.KEY_METRICS:
            key = (ticker, metric)
            periods = annual.get(key, {})
            values = []
            for end in sorted(periods, reverse=True)[:2]:
                item = periods[end]
                render = render_calc if item["handle"].startswith("C-") else render_fact
                values.append(render(db, item))
            missing = None
            if not values:
                missing = "not reported" if key in not_reported else "not served"
            rows.append({"ticker": ticker, "metric": metric, "values": values, "missing": missing})
    return rows


def _need_company(row) -> tuple[str | None, str | None]:
    # needs.items holds need dicts; needs.dropped wraps each one as {"field", "value"}.
    need = row.get("value", row) if isinstance(row, dict) else None
    if not isinstance(need, dict):
        return None, None
    label = need.get("topic") or need.get("metric")
    return need.get("company"), label if isinstance(label, str) else None


def _not_searched(workflow, resolution, ledger: Sequence[dict]) -> dict[str, dict]:
    """Companies in a workflow's scope that no search_text or get_facts call reached.

    Only a workflow with a non-empty scope is judged; script mode and direct
    callers get nothing. A search_text call without tickers is not limited to
    any company, so it counts as reaching all of them.
    """
    if not isinstance(workflow, dict):
        return {}
    workflow_scope = workflow.get("scope")
    if not isinstance(workflow_scope, dict) or not workflow_scope.get("tickers"):
        return {}
    set_aside = list(workflow_scope.get("set_aside") or [])
    named = []
    if isinstance(resolution, dict) and "error" not in resolution:
        named = [company["ticker"] for company in resolution.get("companies", [])
                 if isinstance(company, dict) and company.get("ticker")]
    tickers = dict.fromkeys([*workflow_scope["tickers"], *named, *set_aside])

    searched = set()
    for entry in ledger:
        arguments = entry["arguments"]
        if entry["tool"] not in ("search_text", "get_facts") or not isinstance(arguments, dict):
            continue
        given = arguments.get("tickers")
        if entry["tool"] == "search_text" and not given:
            return {}
        if isinstance(given, (list, tuple)):
            searched.update(ticker for ticker in given if isinstance(ticker, str))

    needs = workflow.get("needs") if isinstance(workflow.get("needs"), dict) else {}
    labels: dict[str, list[str]] = {}
    for row in [*needs.get("items", []), *needs.get("dropped", [])]:
        company, label = _need_company(row)
        if company is not None and label is not None and label not in labels.setdefault(company, []):
            labels[company].append(label)
    dropped = {_need_company(row)[0] for row in needs.get("dropped", [])}
    stopped = workflow.get("stopped")

    rows = {}
    for ticker in tickers:
        if ticker in searched:
            continue
        if ticker in set_aside:
            why = "set aside: the question names other companies"
        elif ticker in dropped:
            why = "its evidence needs were dropped (outside the companies chosen)"
        elif stopped:
            why = f"the workflow stopped before searching ({stopped})"
        else:
            why = "no search was planned for it"
        rows[ticker] = {"subject": ticker, "why": why, "wording": f"Not searched: {why}.",
                        "needs": labels.get(ticker, [])}
    return rows


def build_record(question: str, question_id: str, scope: Scope, provider_request: dict,
                 provider_response: dict | None, status: str, failure: str | None,
                 entries: Sequence[dict], evidence: dict[str, dict], checked: dict | None,
                 db, now: datetime, *, setup=None, fetch_times=None, source_digests=None,
                 resolution=None) -> dict:
    wording = {
        "no evidence served": "No evidence was found for this.",
        "company not in corpus": "That company is not in the filings available.",
        "period not covered": "The filings in scope do not cover that period.",
        "metric not available": "That measure is not available from these filings.",
    }
    ledger_fields = (
        "call_id", "sequence", "tool", "arguments", "disposition", "payload_sha256",
        "handles", "admitted", "recorded",
    )
    response = provider_response if isinstance(provider_response, dict) else {}
    workflow = response.get("workflow")
    output = response.get("output")
    if not isinstance(output, list):
        output = []
    received = set()
    for item in output:
        if (
            not isinstance(item, dict)
            or item.get("type") != "mcp_call"
            or item.get("status") != "completed"
            or item.get("error", False) is not None
        ):
            continue
        raw = item.get("output")
        if not isinstance(raw, str):
            continue
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                continue
            version = payload.get("v")
            call_id = payload.get("call_id")
            if type(version) is not int or version != 1 or not isinstance(call_id, str):
                continue
            received.add((call_id, hashlib.sha256(canonical(payload)).hexdigest()))
        except (ValueError, RecursionError):
            continue

    ordered_entries = sorted(entries, key=lambda entry: entry["sequence"])
    ledger = [
        {
            **{field: entry[field] for field in ledger_fields},
            "index_sha256": entry.get("index_sha256"),
            "matched": entry["disposition"] == "served"
            and (entry["call_id"], entry["payload_sha256"]) in received,
        }
        for entry in ordered_entries
    ]
    unavailable = [] if status == "failed" else _unavailable_rows(resolution, workflow, ordered_entries, ledger)
    recorded = [datetime.fromisoformat(entry["recorded"]) for entry in entries if entry["recorded"]]
    seconds = 0.0
    if recorded:
        admitted = min(datetime.fromisoformat(entry["admitted"]) for entry in entries)
        seconds = (max(recorded) - admitted).total_seconds()

    sections = []
    rejected = []
    not_found = []
    outcome = None
    if status != "failed" and checked is not None:
        cited_companies = set()
        for section in checked["sections"]:
            blocks = []
            for block in section["blocks"]:
                parts = []
                for part in block["parts"]:
                    rendered_part = dict(part)
                    if "ref" in part:
                        handle = part["ref"]
                        item = evidence[handle]
                        if handle.startswith("F-"):
                            rendered_part["rendered"] = render_fact(db, item)
                        elif handle.startswith("C-"):
                            rendered_part["rendered"] = render_calc(db, item)
                        else:
                            rendered_part["rendered"] = render_text(
                                db, item, part.get("start"), part.get("end"),
                            )
                        cited_companies.add(rendered_part["rendered"]["company"])
                    parts.append(rendered_part)
                blocks.append({**block, "parts": parts})
            sections.append({**section, "blocks": blocks})
        rejected = checked["rejected"]
        reason = "no evidence served"
        for item in checked["not_found"]:
            row = {**item, "wording": wording[item["reason"]]}
            if item["reason"] == reason and item["subject"] in cited_companies:
                row["wording"] = "Part of the question was not answered for this company from the filings searched."
                row["cited"] = True
            not_found.append(row)
        outcome = checked["outcome"]
        if isinstance(workflow, dict) and workflow.get("unmet"):
            passage_needs = {
                need["id"] for need in workflow.get("needs", {}).get("items", [])
                if need["kind"] == "passage"
            }
            model_subjects = {item["subject"] for item in not_found if item["reason"] == reason}
            not_found.extend(
                {"reason": reason, "subject": gap["ticker"], "wording": wording[reason], "need": gap["topic"]}
                for gap in workflow["unmet"]
                if gap["need"] in passage_needs and gap["ticker"] not in model_subjects
            )
            if outcome == "answered" and not_found:
                outcome = "partial"

    # Kept apart from not_found on purpose: outcome turns partial whenever
    # not_found is non-empty, and an unsearched company must not change it.
    not_searched = [] if status == "failed" else list(_not_searched(workflow, resolution, ledger).values())

    key_sha256 = provider_request.get("key_sha256")
    if "key_sha256" not in provider_request:
        for tool in provider_request.get("tools", []):
            if tool.get("type") == "mcp":
                raw_key = tool.get("headers", {}).get("X-Request-Key")
                if raw_key is not None:
                    key_sha256 = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
                    break

    if setup is None:
        setup = {
            "fingerprint": None,
            "parts": {},
            "errors": {"setup": "not given to build_record"},
        }

    tokens = _copy_usage(response.get("usage"))
    return {
        "record_version": 1,
        "question_id": question_id,
        "submission_id": provider_request.get("submission_id"),
        "question": question,
        "created": now.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "status": status,
        "failure": failure,
        "outcome": outcome,
        "scope": {"tickers": list(scope.tickers), "forms": list(scope.forms)},
        "scope_requested": provider_request.get("scope_requested"),
        "scope_note": provider_request.get("scope_note"),
        "resolution": resolution,
        "workflow": workflow if isinstance(workflow, dict) else None,
        "instructions_version": provider_request.get("instructions_version"),
        "model": provider_request.get("model"),
        "settings": provider_request.get("settings"),
        "key_sha256": key_sha256,
        "store_sha256": (
            provider_request["store_sha256"] if "store_sha256" in provider_request
            else next((entry["store_sha256"] for entry in entries if entry["store_sha256"]), None)
        ),
        "provider_calls": provider_request.get(
            "provider_calls", 1 if provider_response is not None or status == "failed" else 0,
        ),
        "seconds": seconds,
        "tokens": tokens,
        "cost": _record_cost(
            provider_request.get("model"), tokens, workflow if isinstance(workflow, dict) else {},
            ordered_entries,
        ),
        "ledger": ledger,
        "reply": extract_reply(provider_response),
        "sections": sections,
        "key_figures": _key_figures(db, workflow, ordered_entries, ledger),
        "rejected": rejected,
        "not_found": not_found,
        "not_searched": not_searched,
        "unavailable": unavailable,
        "provenance": {
            "v": 1,
            "setup": setup,
            "sources": provenance.sources(db, sections, fetch_times, source_digests=source_digests),
        },
    }


def write_record(record: dict, folder: Path) -> Path:
    path = folder / f"{record['question_id']}.json"
    data = canonical(record)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=folder, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(data)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return path
