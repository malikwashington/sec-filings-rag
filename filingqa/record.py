import hashlib
import json
import math
import os
from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote as url_quote

from filingqa import canonical, facts, meaning, provenance
from filingqa.tools import Scope


def _sec_url(url: str | None) -> str | None:
    return url if url and url.startswith("https://www.sec.gov/") else None


def render_fact(db, item) -> dict:
    accession = item["accession"]
    handle = item["handle"]
    metrics = facts.load_metrics(Path(facts.__file__).with_name("resources") / "metrics.json")
    definition = metrics.get(item["metric"], {})
    ordinal = printed_label = None
    if "label" in definition:
        verdict = meaning.check(db, definition, handle)
        if verdict["ok"]:
            ordinal = verdict["ordinal"]
            printed_label = verdict["label"]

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

    return {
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
    words = quote.split()
    parts = (quote,) if len(words) <= 8 else (" ".join(words[:4]), " ".join(words[-4:]))
    # URL quoting leaves hyphens intact, but text fragments use them for prefix and suffix syntax.
    fragment = ",".join(url_quote(part, safe="").replace("-", "%2D") for part in parts)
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
        "link": sec_url + "#:~:text=" + fragment if sec_url is not None else None,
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
    unavailable = []
    if status != "failed":
        fields = ("ticker", "metric", "span", "period_end", "status")
        seen = set()
        for entry, receipt in zip(ordered_entries, ledger):
            if not receipt["matched"] or entry["tool"] != "get_facts":
                continue
            for item in json.loads(entry["payload"])["items"]:
                if item["kind"] != "status" or item["period_end"] is None:
                    continue
                key = tuple(item[field] for field in fields)
                if key not in seen:
                    seen.add(key)
                    unavailable.append({
                        **{field: item[field] for field in fields},
                        "sequence": entry["sequence"],
                    })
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
                    parts.append(rendered_part)
                blocks.append({**block, "parts": parts})
            sections.append({**section, "blocks": blocks})
        rejected = checked["rejected"]
        not_found = [
            {**item, "wording": wording[item["reason"]]} for item in checked["not_found"]
        ]
        outcome = checked["outcome"]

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
        "tokens": _copy_usage(response.get("usage")),
        "ledger": ledger,
        "reply": extract_reply(provider_response),
        "sections": sections,
        "rejected": rejected,
        "not_found": not_found,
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
