import json
import re
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from filingqa import canonical, meaning


_REJECTION_ORDER = ("conflict", "wrong sign", "wrong unit")


def load_metrics(path: Path) -> dict:
    metrics = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be a JSON object")

    owners = {}
    for name, metric in metrics.items():
        calculated = isinstance(metric, dict) and metric.get("kind") == "calculated"
        required = ("kind", "unit", "rule") if calculated else ("kind", "unit", "rule", "candidates")
        for field in required:
            if not isinstance(metric, dict) or field not in metric:
                raise ValueError(f"metric {name!r} is missing {field}")
        if metric["kind"] not in ("duration", "instant", "calculated"):
            raise ValueError(f"metric {name!r} has invalid kind")
        if not isinstance(metric["unit"], str) or not metric["unit"]:
            raise ValueError(f"metric {name!r} unit must be a non-empty string")
        if calculated:
            continue
        if metric["rule"] not in ("first", "largest"):
            raise ValueError(f"metric {name!r} has invalid rule")
        for flag in ("positive", "annual_only", "statement_required", "label_strict"):
            if flag in metric and not isinstance(metric[flag], bool):
                raise ValueError(f"metric {name!r} {flag} must be a boolean")
        _validate_label_rule(name, metric)

        candidates = metric["candidates"]
        if not isinstance(candidates, list) or not candidates or not all(
            isinstance(tag, str) for tag in candidates
        ):
            raise ValueError(f"metric {name!r} candidates must be a nonempty list of strings")
        for tag in candidates:
            owner = owners.setdefault(tag, name)
            if owner != name:
                raise ValueError(f"duplicate candidate {tag!r} in metrics {owner!r} and {name!r}")
        for part in _validate_parts(name, metric):
            for tag in part["candidates"]:
                owner = owners.setdefault(tag, name)
                if owner != name:
                    raise ValueError(f"duplicate candidate {tag!r} in metrics {owner!r} and {name!r}")

    tagged_names = {name for name, metric in metrics.items() if metric["kind"] in ("duration", "instant")}
    for name, metric in metrics.items():
        if metric["kind"] == "calculated":
            _validate_calculated_metric(name, metric, tagged_names)
    return metrics


def _validate_label_rule(name: str, metric: dict) -> None:
    if "label" in metric:
        label = metric["label"]
        if not isinstance(label, dict):
            raise ValueError(f"metric {name!r} label must be an object")
        for key in ("accept", "reject"):
            patterns = label.get(key)
            if not isinstance(patterns, list) or (key == "accept" and not patterns) or not all(
                isinstance(pattern, str) for pattern in patterns
            ):
                requirement = "a non-empty list" if key == "accept" else "a list"
                raise ValueError(f"metric {name!r} label.{key} must be {requirement} of strings")
            for pattern in patterns:
                try:
                    re.compile(pattern)
                except (re.error, OverflowError, RecursionError) as exc:
                    raise ValueError(f"metric {name!r} label.{key} has an invalid pattern: {exc}") from exc

    if "statements" in metric:
        statements = metric["statements"]
        if not isinstance(statements, list) or not statements or not all(
            statement in ("income", "balance_sheet", "cash_flow") for statement in statements
        ):
            raise ValueError(f"metric {name!r} statements must be a non-empty list of statement names")
    elif metric.get("statement_required"):
        raise ValueError(f"metric {name!r} statement_required needs statements")


_PART_FIELDS = {"candidates", "label", "label_strict", "statements", "statement_required"}


def _validate_parts(name: str, metric: dict) -> list[dict]:
    # `parts` lists the separately tagged pieces of a figure (depreciation, then
    # amortisation) for filings that never tag the figure as a whole.
    if "parts" not in metric:
        return []
    parts = metric["parts"]
    if metric["kind"] != "duration" or not isinstance(parts, list) or len(parts) < 2:
        raise ValueError(f"metric {name!r} parts must be a list of at least two parts on a duration metric")
    for part in parts:
        if not isinstance(part, dict) or not part.keys() <= _PART_FIELDS:
            raise ValueError(f"metric {name!r} parts must be objects with fields {sorted(_PART_FIELDS)}")
        candidates = part.get("candidates")
        if not isinstance(candidates, list) or not candidates or not all(
            isinstance(tag, str) for tag in candidates
        ):
            raise ValueError(f"metric {name!r} part candidates must be a nonempty list of strings")
        for flag in ("statement_required", "label_strict"):
            if flag in part and not isinstance(part[flag], bool):
                raise ValueError(f"metric {name!r} part {flag} must be a boolean")
        _validate_label_rule(name, part)
    return parts


def part_definitions(definition: dict) -> list[dict]:
    """Each part as a tagged-metric definition: the parent's kind, unit and sign
    rule, the part's own tags and label rule; the first passing tag wins."""
    inherited = {field: definition[field] for field in ("kind", "unit", "positive") if field in definition}
    return [dict(inherited, rule="first", **part) for part in definition.get("parts", ())]


def part_sum_picks(db, tickers, definition, span, period_end, forms, covered) -> list[dict]:
    """Picks for filing periods whose figure is the sum of its tagged parts.

    A filing period gets a pick only when it is not in `covered` (the
    (accession, period_end) pairs the metric's own tags answered) and every
    part has a value for it in that same filing. A missing part means no pick,
    never a partial sum. The pick carries the total as its value and, under
    "parts", the fact behind each addend.
    """
    parts = part_definitions(definition)
    if not parts:
        return []
    by_part = []
    for part in parts:
        picks, _, _ = _filing_picks_with_refused(db, tickers, part, span, period_end, forms)
        by_part.append({(pick["accession"], pick["period_end"]): pick for pick in picks})

    sums = []
    for key, first in sorted(by_part[0].items()):
        if key in covered:
            continue
        addends = [first, *(found.get(key) for found in by_part[1:])]
        if any(pick is None or pick["period_start"] != first["period_start"] for pick in addends):
            continue
        sums.append(dict(
            first, handle=None, tag=None,
            value=str(sum(Decimal(pick["value"]) for pick in addends)),
            parts=addends,
        ))
    return sums


def _validate_calculated_metric(name: str, metric: dict, tagged_names: set[str]) -> None:
    rule = metric["rule"]
    if rule not in ("sum", "ratio", "growth"):
        raise ValueError(f"metric {name!r} has invalid rule")
    if "candidates" in metric:
        raise ValueError(f"metric {name!r} cannot have candidates")

    inputs = []
    for field in ("plus", "minus", "over"):
        names = metric.get(field, [])
        if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
            raise ValueError(f"metric {name!r} {field} must be a list of metric names")
        inputs.extend(names)
    if rule in ("sum", "ratio") and not (metric.get("plus") or metric.get("minus")):
        raise ValueError(f"metric {name!r} needs a plus or minus input")
    if rule == "ratio" and not metric.get("over"):
        raise ValueError(f"metric {name!r} needs an over input")
    if rule == "growth" or "of" in metric:
        source = metric.get("of")
        if not isinstance(source, str):
            raise ValueError(f"metric {name!r} 'of' must be a metric name")
        inputs.append(source)
    if (rule in ("ratio", "growth") or "places" in metric) and type(metric.get("places")) is not int:
        raise ValueError(f"metric {name!r} places must be a whole number")
    for source in inputs:
        if source not in tagged_names:
            raise ValueError(f"metric {name!r} input {source!r} must name a duration or instant metric")
    for field in ("basis", "label"):
        if field in metric and not isinstance(metric[field], str):
            raise ValueError(f"metric {name!r} {field} must be a string")
    if "fallback" in metric:
        # A second route for the same figure, used only for periods where
        # `when_missing` (an input of the main route) has no value.
        fallback = metric["fallback"]
        if not isinstance(fallback, dict) or rule not in ("sum", "ratio"):
            raise ValueError(f"metric {name!r} fallback must be an object on a sum or ratio")
        for field in ("basis", "label", "when_missing"):
            if not isinstance(fallback.get(field), str):
                raise ValueError(f"metric {name!r} fallback.{field} must be a string")
        if fallback["when_missing"] not in inputs:
            raise ValueError(f"metric {name!r} fallback.when_missing must be an input of the metric")
        for field in ("plus", "minus", "over"):
            names = fallback.get(field, [])
            if not isinstance(names, list) or not all(item in tagged_names for item in names):
                raise ValueError(f"metric {name!r} fallback.{field} must name duration or instant metrics")
        if not (fallback.get("plus") or fallback.get("minus")) or (rule == "ratio") != bool(fallback.get("over")):
            raise ValueError(f"metric {name!r} fallback needs the inputs its rule needs")


def _filing_picks(db, tickers, definition, span, period_end, forms) -> tuple[list[dict], dict[str, str]]:
    picks, missing, _ = _filing_picks_with_refused(db, tickers, definition, span, period_end, forms)
    return picks, missing


def _filing_picks_with_refused(
    db, tickers, definition, span, period_end, forms
) -> tuple[list[dict], dict[str, str], list[dict]]:
    if not tickers or not forms:
        return [], {}, []

    instant = definition["kind"] == "instant"
    if instant:
        report_form = {"year": "10-K", "quarter": "10-Q"}.get(span)
        if report_form not in forms:
            return [], {}, []
        forms = (report_form,)

    ranks = {}
    for rank, tag in enumerate(definition["candidates"]):
        ranks.setdefault(tag, rank)
    ticker_slots = ", ".join("?" for _ in tickers)
    form_slots = ", ".join("?" for _ in forms)
    tag_slots = ", ".join("?" for _ in ranks)
    query = f"""
        SELECT fact.fact_id AS handle, filing.ticker, ? AS span,
               fact.period_start, fact.period_end, ? AS unit, fact.value,
               fact.name AS tag, fact.accession, filing.filed,
               fact.conflict, fact.numerator = ? AND fact.denominator = '[]'
        FROM fact
        JOIN filing ON filing.accession = fact.accession
        WHERE filing.ticker IN ({ticker_slots})
          AND filing.form IN ({form_slots})
          AND fact.name IN ({tag_slots})
          AND fact.members = '[]' AND fact.span = ?
    """
    numerator = canonical([["http://www.xbrl.org/2003/iso4217", definition["unit"]]]).decode("utf-8")
    params = [span, definition["unit"], numerator, *tickers, *forms, *ranks,
              "instant" if instant else span]
    if instant:
        query += f"""
          AND filing.is_amendment = 0
          AND fact.period_start IS NULL AND fact.period_end = filing.period_end
          AND fact.period_end IN (
              SELECT period_end FROM filing
              WHERE ticker IN ({ticker_slots}) AND form = ? AND is_amendment = 0
          )
        """
        params.extend((*tickers, report_form))
    if period_end is not None:
        query += " AND fact.period_end = ?"
        params.append(period_end)
    query += " ORDER BY filing.ticker, fact.period_end, filing.filed, fact.accession, fact.fact_id"

    cursor = db.cursor()
    cursor.row_factory = None
    cursor.execute(query, params)
    columns = [column[0] for column in cursor.description[:-2]]
    largest = definition["rule"] == "largest"
    positive = definition.get("positive", False)
    check_labels = "label" in definition
    picks = {}
    candidates = {}
    missing = {}
    for *row, conflict, matches_unit in cursor:
        fact = dict(zip(columns, row))
        value = Decimal(fact["value"]) if not conflict and (largest or positive) else 0
        if conflict:
            cause = "conflict"
        elif positive and value <= 0:
            cause = "wrong sign"
        elif not matches_unit:
            cause = "wrong unit"
        else:
            cause = None
        if cause is not None:
            if period_end is not None:
                missing.setdefault(fact["ticker"], set()).add(cause)
            continue
        key = (fact["accession"], fact["period_end"])
        priority = (value if largest else 0, -ranks[fact["tag"]])
        if check_labels and not largest:
            candidates.setdefault(key, []).append((priority, fact))
            continue
        current = picks.get(key)
        if current is None or priority > current[0]:
            picks[key] = (priority, fact)

    refused = []
    if check_labels:
        if largest:
            candidates = {key: [pick] for key, pick in picks.items()}
        picks = {}
        for key, options in candidates.items():
            for priority, fact in sorted(options, key=lambda option: option[0], reverse=True):
                verdict = meaning.check(db, definition, fact["handle"])
                if verdict["ok"]:
                    picks[key] = (priority, fact)
                    break
                refused.append({
                    **{field: fact[field] for field in ("ticker", "period_end", "accession", "filed")},
                    "cause": verdict["cause"],
                    "label": verdict["label"],
                })

    return [fact for _, fact in picks.values()], {
        ticker: next(cause for cause in _REJECTION_ORDER if cause in causes)
        for ticker, causes in missing.items()
    }, refused


def get_facts(db, tickers: Sequence[str], metric: str, span: str, period_end: str | None,
              forms: Sequence[str]) -> list[dict]:
    metrics = load_metrics(Path(__file__).with_name("resources") / "metrics.json")
    if metric not in metrics:
        raise ValueError(f"unknown metric {metric!r}")
    definition = metrics[metric]
    if definition["kind"] == "calculated":
        from filingqa import calc

        return calc.calculate(db, metrics, metric, tickers, span, period_end, forms)
    annual_only = span == "quarter" and definition.get("annual_only", False)
    default_status = "not available by quarter" if annual_only else "no tag found"
    picks, missing, refused = ([], {}, []) if annual_only else _filing_picks_with_refused(
        db, tickers, definition, span, period_end, forms
    )
    refused_by_ticker = {}
    if period_end is not None:
        # Refusals follow filing order, then candidate priority within each filing.
        for refusal in refused:
            refused_by_ticker.setdefault(refusal["ticker"], refusal)
    periods = {}
    for pick in picks:
        key = (pick["ticker"], pick["period_end"])
        periods.setdefault(key, []).append(pick)
    if period_end is not None:
        for ticker in tickers:
            periods.setdefault((ticker, period_end), [])

    items = []
    for (ticker, end), picks in sorted(periods.items()):
        if not picks:
            refusal = refused_by_ticker.get(ticker)
            status = missing.get(ticker, default_status)
            if refusal is not None:
                status = refusal["cause"]
                if refusal["label"] is not None:
                    status += f': "{refusal["label"]}"'
            items.append({
                "kind": "status", "status": status, "ticker": ticker,
                "metric": metric, "span": span, "period_end": end,
            })
            continue

        first, *later = picks
        original_value = Decimal(first["value"])
        restated_in = [
            {key: pick[key] for key in ("accession", "filed", "value")}
            for pick in later
            if Decimal(pick["value"]) != original_value
        ]
        items.append(dict(first, kind="evidence", metric=metric, rule=definition["rule"],
                          restated_in=restated_in))
    return items
