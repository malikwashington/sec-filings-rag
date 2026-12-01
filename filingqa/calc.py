import re
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256

from filingqa import canonical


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
                {"role": role, "metric": metric, "handle": pick["handle"], "value": pick["value"]}
                for (role, metric), pick in zip(roles, selected)
            ],
        }
    return {}
