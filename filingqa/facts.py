import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from filingqa import canonical


def load_metrics(path: Path) -> dict:
    metrics = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be a JSON object")

    owners = {}
    for name, metric in metrics.items():
        for field in ("kind", "unit", "rule", "candidates"):
            if not isinstance(metric, dict) or field not in metric:
                raise ValueError(f"metric {name!r} is missing {field}")
        if metric["kind"] not in ("duration", "instant"):
            raise ValueError(f"metric {name!r} has invalid kind")
        if not isinstance(metric["unit"], str) or not metric["unit"]:
            raise ValueError(f"metric {name!r} unit must be a non-empty string")
        if metric["rule"] not in ("first", "largest"):
            raise ValueError(f"metric {name!r} has invalid rule")
        for flag in ("positive", "annual_only"):
            if flag in metric and not isinstance(metric[flag], bool):
                raise ValueError(f"metric {name!r} {flag} must be a boolean")

        candidates = metric["candidates"]
        if not isinstance(candidates, list) or not candidates or not all(
            isinstance(tag, str) for tag in candidates
        ):
            raise ValueError(f"metric {name!r} candidates must be a nonempty list of strings")
        for tag in candidates:
            owner = owners.setdefault(tag, name)
            if owner != name:
                raise ValueError(f"duplicate candidate {tag!r} in metrics {owner!r} and {name!r}")

    return metrics


def _filing_picks(db, tickers, definition, span, period_end, forms) -> list[dict]:
    if not tickers or not forms:
        return []

    instant = definition["kind"] == "instant"
    if instant:
        report_form = {"year": "10-K", "quarter": "10-Q"}.get(span)
        if report_form not in forms:
            return []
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
               fact.name AS tag, fact.accession, filing.filed
        FROM fact
        JOIN filing ON filing.accession = fact.accession
        WHERE filing.ticker IN ({ticker_slots})
          AND filing.form IN ({form_slots})
          AND fact.name IN ({tag_slots})
          AND fact.numerator = ? AND fact.denominator = '[]'
          AND fact.members = '[]' AND fact.conflict = 0 AND fact.span = ?
    """
    numerator = canonical([["http://www.xbrl.org/2003/iso4217", definition["unit"]]]).decode("utf-8")
    params = [span, definition["unit"], *tickers, *forms, *ranks, numerator,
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
    columns = [column[0] for column in cursor.description]
    largest = definition["rule"] == "largest"
    positive = definition.get("positive", False)
    picks = {}
    for row in cursor:
        fact = dict(zip(columns, row))
        value = Decimal(fact["value"]) if largest or positive else 0
        if positive and value <= 0:
            continue
        key = (fact["accession"], fact["period_end"])
        priority = (value if largest else 0, -ranks[fact["tag"]])
        current = picks.get(key)
        if current is None or priority > current[0]:
            picks[key] = (priority, fact)
    return [fact for _, fact in picks.values()]


def get_facts(db, tickers: Sequence[str], metric: str, span: str, period_end: str | None,
              forms: Sequence[str]) -> list[dict]:
    metrics = load_metrics(Path(__file__).with_name("resources") / "metrics.json")
    if metric not in metrics:
        raise ValueError(f"unknown metric {metric!r}")
    definition = metrics[metric]
    annual_only = span == "quarter" and definition.get("annual_only", False)
    status = "not available by quarter" if annual_only else "no tag found"
    picks = [] if annual_only else _filing_picks(db, tickers, definition, span, period_end, forms)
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
