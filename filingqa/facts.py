import json
from pathlib import Path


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
        if metric["rule"] not in ("first", "largest"):
            raise ValueError(f"metric {name!r} has invalid rule")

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
