import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256

from filingqa import canonical, facts


_DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_ROLES = {
    "sum": ("plus", "minus"),
    "ratio": ("plus", "minus", "over"),
    "growth": ("current", "prior"),
}


def _write_decimal(coefficient, places):
    digits = format(Decimal(abs(coefficient)), "f").zfill(places + 1)
    sign = "-" if coefficient < 0 else ""
    if not places:
        return sign + digits
    return sign + digits[:-places] + "." + digits[-places:]


def recompute(item):
    if not isinstance(item, dict):
        return None
    rule = item.get("rule")
    inputs = item.get("inputs")
    if not isinstance(rule, str) or rule not in _ROLES or not isinstance(inputs, list) or not inputs:
        return None
    places = item.get("places")
    if rule != "sum" and (type(places) is not int or places < 0):
        return None

    terms = []
    roles = _ROLES[rule]
    for entry in inputs:
        if not isinstance(entry, dict):
            return None
        role = entry.get("role")
        value = entry.get("value")
        if role not in roles or not isinstance(value, str) or not _DECIMAL.fullmatch(value):
            return None
        whole, _, fraction = value.partition(".")
        terms.append((role, int(Decimal(whole + fraction)), len(fraction)))

    # A common decimal scale keeps every operand exact, independent of the Decimal context.
    scale = max(digits for _, _, digits in terms)
    totals = dict.fromkeys(roles, 0)
    for role, coefficient, digits in terms:
        totals[role] += coefficient * 10 ** (scale - digits)

    if rule == "growth":
        if len(terms) != 2 or terms[0][0] == terms[1][0]:
            return None
        denominator = totals["prior"]
        numerator = totals["current"] - denominator
    else:
        numerator = totals["plus"] - totals["minus"]
        if rule == "sum":
            return _write_decimal(numerator, scale)
        denominator = totals["over"]
    if denominator <= 0:
        return None

    # Compare the exact remainder with half the denominator to avoid double rounding.
    rounded, remainder = divmod(abs(numerator) * 10 ** places, denominator)
    if 2 * remainder > denominator or (2 * remainder == denominator and rounded % 2):
        rounded += 1
    return _write_decimal(-rounded if numerator < 0 else rounded, places)


def calc_id(item):
    body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + sha256(canonical(body)).hexdigest()[:16]


def filing_values(picks, definition) -> dict:
    """Select from each metric's `current` picks and, for growth, its `prior` candidates.

    Both lists contain per-filing picks for one company and the requested span.
    `current` is restricted to the requested period end. `prior` can include
    multiple period ends per filing. Return {} when no filing is complete.
    """
    rule = definition["rule"]
    current = {
        metric: {pick["accession"]: pick for pick in periods["current"]}
        for metric, periods in picks.items()
    }
    if rule == "growth":
        metric = definition["of"]
        roles = [("current", metric), ("prior", metric)]
        prior = {
            (pick["accession"], pick["period_end"]): pick
            for pick in picks.get(metric, {}).get("prior", ())
        }
    else:
        roles = [(role, metric) for role in _ROLES[rule] for metric in definition.get(role, ())]

    first_metric = roles[0][1]
    filings = sorted(current.get(first_metric, {}).values(), key=lambda pick: (pick["filed"], pick["accession"]))
    for first in filings:
        accession = first["accession"]
        if rule == "growth":
            period_start = first["period_start"]
            if period_start is None or period_start == date.min.isoformat():
                continue
            prior_end = (date.fromisoformat(period_start) - timedelta(days=1)).isoformat()
            selected = [first, prior.get((accession, prior_end))]
        else:
            selected = [current.get(metric, {}).get(accession) for _, metric in roles]
        if any(pick is None for pick in selected):
            continue
        return {
            "accession": accession,
            "filed": first["filed"],
            "period_start": first["period_start"],
            "inputs": [
                entry for (role, metric), pick in zip(roles, selected)
                for entry in _input_entries(role, metric, pick)
            ],
        }
    return {}


def _input_entries(role, metric, pick):
    if "parts" not in pick:
        return [{"role": role, "metric": metric, "handle": pick["handle"], "value": pick["value"]}]
    # A figure summed from its parts enters as one input per part, each naming
    # the tag it came from, so the total can be traced and recomputed.
    return [
        {"role": role, "metric": metric, "handle": part["handle"], "value": part["value"], "tag": part["tag"]}
        for part in pick["parts"]
    ]


def _missing_input(metric, refusals):
    # The facts layer returns each filing's refusals in candidate rank order.
    first = min(refusals, key=lambda refusal: (refusal["filed"], refusal["accession"]), default=None)
    if first is None:
        return metric
    cause = first["cause"]
    if first["label"] is not None:
        cause += f': "{first["label"]}"'
    return f"{metric} ({cause})"


def calculate(db, metrics, name, tickers, span, period_end, forms) -> list:
    definition = metrics[name]
    items = _calculate(db, metrics, name, definition, tickers, span, period_end, forms)
    fallback = definition.get("fallback")
    if fallback is None:
        return items

    # The fallback route answers only the periods where the main route's
    # `when_missing` input has no value at all; anywhere else the main route stands.
    gate = metrics[fallback["when_missing"]]
    if span == "quarter" and gate.get("annual_only"):
        return items
    gate_picks, _, _ = facts._filing_picks_with_refused(db, tickers, gate, span, period_end, forms)
    covered = {(pick["ticker"], pick["period_end"]) for pick in gate_picks}
    second = dict(definition, **{field: fallback.get(field, []) for field in ("plus", "minus", "over")},
                  basis=fallback["basis"], label=fallback["label"])
    del second["fallback"]
    replacements = {
        (item["ticker"], item["period_end"]): item
        for item in _calculate(db, metrics, name, second, tickers, span, period_end, forms)
        if item["kind"] == "evidence" and (item["ticker"], item["period_end"]) not in covered
    }
    merged = []
    for item in items:
        key = item["ticker"], item["period_end"]
        merged.append(replacements.pop(key) if item["kind"] == "status" and key in replacements else item)
    merged.extend(replacements.values())
    return sorted(merged, key=lambda item: (item["ticker"], item["period_end"] or ""))


def _calculate(db, metrics, name, definition, tickers, span, period_end, forms) -> list:
    rule = definition["rule"]
    growth = rule == "growth"
    inputs = ([definition["of"]] if growth else
              [metric for role in _ROLES[rule] for metric in definition.get(role, ())])

    def status(ticker, reason):
        return {"kind": "status", "status": reason, "ticker": ticker, "metric": name,
                "span": span, "period_end": period_end}

    if span == "quarter" and (growth or any(metrics[metric].get("annual_only") for metric in inputs)):
        if period_end is None:
            return []
        return [status(ticker, "not available by quarter") for ticker in sorted(set(tickers))]

    by_metric = {}
    refusals = defaultdict(list)
    periods = set()
    for metric in dict.fromkeys(inputs):
        picks, _, refused = facts._filing_picks_with_refused(
            db, tickers, metrics[metric], span, None if growth else period_end, forms
        )
        if "parts" in metrics[metric]:
            covered = {(pick["accession"], pick["period_end"]) for pick in picks}
            picks += facts.part_sum_picks(
                db, tickers, metrics[metric], span, None if growth else period_end, forms, covered
            )
        if period_end is not None:
            for refusal in refused:
                refusals[metric, refusal["ticker"], refusal["period_end"]].append(refusal)
        by_period = defaultdict(list)
        for pick in picks:
            by_period[pick["ticker"], pick["period_end"]].append(pick)
        by_metric[metric] = by_period
        periods.update(by_period)
    if period_end is not None:
        periods = {(ticker, period_end) for ticker in tickers}

    items = []
    for ticker, end in sorted(periods):
        picks = {metric: {"current": by_period.get((ticker, end), [])}
                 for metric, by_period in by_metric.items()}
        if growth:
            source = picks[inputs[0]]
            prior_ends = {
                (date.fromisoformat(pick["period_start"]) - timedelta(days=1)).isoformat()
                for pick in source["current"]
                if pick["period_start"] and pick["period_start"] != date.min.isoformat()
            }
            source["prior"] = [
                pick for prior_end in sorted(prior_ends)
                for pick in by_metric[inputs[0]].get((ticker, prior_end), ())
            ]

        selected = filing_values(picks, definition)
        if selected:
            item = {
                "kind": "evidence", "ticker": ticker, "metric": name, "span": span,
                "period_end": end, "unit": definition["unit"], "rule": rule,
                "version": 1, "places": definition.get("places"), **selected,
            }
            for field in ("basis", "label"):
                if field in definition:
                    item[field] = definition[field]
            value = recompute(item)
            if value is not None:
                item["value"] = value
                item["handle"] = calc_id(item)
                items.append(item)
            elif period_end is not None:
                items.append(status(ticker, "zero denominator"))
        elif period_end is not None:
            missing = [_missing_input(metric, refusals.get((metric, ticker, end), ()))
                       for metric in inputs if not picks[metric]["current"]]
            if growth and not missing and not source["prior"]:
                metric = inputs[0]
                missing = [_missing_input(
                    metric, (refusal for prior_end in sorted(prior_ends)
                             for refusal in refusals.get((metric, ticker, prior_end), ()))
                )]
            if missing:
                reason = "inputs missing: " + ", ".join(missing)
            else:
                reason = "inputs not in one filing: " + ", ".join(inputs)
            items.append(status(ticker, reason))
    return items
