import re
from datetime import date

from . import canonical, companies
from .anthropic_client import _matches_shape
from .search import read_latest, read_period


_JUDGE_GRADES = ("answers", "part", "related")
REFETCH_BELOW = 2
_REFETCH_EXCLUDED = frozenset(
    "they them these those say says said describe describes describing "
    "face faces facing latest annual report".split()
)


def _judge_grades(value, count):
    if (
        not isinstance(value, dict)
        or value.keys() != {"items", "none_answer"}
        or type(value["none_answer"]) is not bool
        or not isinstance(value["items"], list)
        or len(value["items"]) > 10
    ):
        return None

    grades = {}
    for item in value["items"]:
        if not isinstance(item, dict) or item.keys() != {"n", "grade"}:
            return None
        number, grade = item["n"], item["grade"]
        if (
            type(number) is not int
            or not 1 <= number <= count
            or number in grades
            or grade not in _JUDGE_GRADES
        ):
            return None
        grades[number] = grade
    return grades


def judge(client_call, model, question, company, topic, passages, rubric) -> dict:
    user = f"Question: {question}"
    if topic and topic != question:
        user += f"\nTopic: {topic}"
    candidates = [
        f"[{number}] {company['name']} ({company['ticker']}), "
        f"form {passage['form']}, filed {passage['filed']}\n{passage['text'][:1200]}"
        for number, passage in enumerate(passages, 1)
    ]
    user += "\n\nCandidates:\n" + "\n\n".join(candidates)
    reply = client_call(model, rubric["text"], user, rubric["schema"])
    status, reason = reply["status"], reply["reason"]
    handles = [passage["handle"] for passage in passages]

    grades = None
    if status == "ok":
        grades = _judge_grades(reply["value"], len(handles))
        if grades is None:
            status, reason = "unscored", "invalid judge ranking"

    if grades is None:
        default_grade = "unscored"
        grades = {}
        none_answer = None
        forward = handles[:6]
    else:
        status = "scored"
        default_grade = "not relevant"
        none_answer = reply["value"]["none_answer"]
        forward = [
            handles[number - 1]
            for priority in _JUDGE_GRADES
            for number, grade in grades.items()
            if grade == priority
        ][:6]

    return {
        "status": status,
        "grades": [
            {"handle": handle, "grade": grades.get(number, default_grade)}
            for number, handle in enumerate(handles, 1)
        ],
        "none_answer": none_answer,
        "forward": forward,
        "usage": reply["usage"],
        "cost_usd": reply["cost_usd"],
        "reason": reason,
    }


def _metric_kind(definition):
    return "calculated" if definition["kind"] == "calculated" else "fact"


def topic_text(question, phrases) -> str:
    phrases = sorted(phrases, key=len, reverse=True)
    # A word-character marker prevents later names from matching across a removed span.
    marker = "_"
    while marker in question or any(marker in phrase for phrase in phrases):
        marker += "_"

    topic = question
    for phrase in phrases:
        parts = phrase.split()
        if parts:
            name = r"\W+".join(map(re.escape, parts))
            topic = re.sub(
                rf"(?<!\w){name}(?!\w)(?:['’]s\b|')?",
                f" {marker} ", topic, flags=re.IGNORECASE,
            )

    topic = re.sub(
        r",?\s*(?:and\s+)?how\s+(?:do|does)\s+"
        r"(?:they|it|these|those|the\s+companies)\s+(?:compare|differ)\b[^?.!]*",
        "", topic, flags=re.IGNORECASE,
    )
    if topic == question:
        return question

    topic = topic.strip()
    joiner = re.compile(r"[,&]|\bvs\b\.?|\b(?:and|or|versus)\b", re.IGNORECASE)
    token = rf"(?:{marker}|{joiner.pattern})"

    def clean_run(match):
        run = match[0]
        if marker not in run:
            return run
        if match.start() == 0 or re.match(r"\s*(?:[?.!]|$)", topic[match.end():]):
            return " "
        trailing = joiner.findall(run.rsplit(marker, 1)[1])
        return f" {trailing[-1]} " if trailing else " "

    topic = re.sub(rf"{token}(?:\s*{token})*", clean_run, topic, flags=re.IGNORECASE)
    topic = re.sub(
        r"\b\w\b",
        lambda match: " " if match[0].isalpha() and match[0] not in "aAI" else match[0],
        topic,
    )
    topic = re.sub(r"\s+([,?.!])", r"\1", " ".join(topic.split()))
    return topic if any(len(word) >= 3 and word.isalpha() for word in re.findall(r"\w+", topic)) else question


def code_needs(question, scope_tickers, metrics, resolution=None):
    # The workflow imports this module and owns the shared metric matcher.
    from .retrieve_first import _mentioned_metrics

    if not scope_tickers:
        return []
    table = companies.load()
    mentioned = _mentioned_metrics(question.replace("_", " "), metrics)
    period = read_period(question)
    tickers = dict.fromkeys(scope_tickers)
    phrases = list(tickers)
    for company in table.companies:
        if any(ticker in tickers for ticker in company["tickers"]):
            phrases.extend(company["names"])
    if resolution is not None:
        phrases.extend(match["text"] for match in resolution["companies"] if match["ticker"] in tickers)
    topic = topic_text(question, phrases)
    items = []
    for ticker in tickers:
        items.append({
            "id": f"n{len(items) + 1}", "kind": "passage", "company": ticker,
            "topic": topic, "metric": None, "period": period,
        })
        for metric in mentioned:
            items.append({
                "id": f"n{len(items) + 1}", "kind": _metric_kind(metrics[metric]),
                "company": ticker, "topic": None, "metric": metric, "period": period,
            })
    restriction = read_latest(question)
    if restriction is not None:
        for item in items:
            item["restriction"] = restriction.copy()
    return items


def _needs_scope(resolution, proposed, table):
    resolved = [row["ticker"] for row in resolution["companies"]]
    if resolved:
        return list(dict.fromkeys(resolved))
    if proposed["companies"] and not resolution.get("largest"):
        return list(dict.fromkeys(proposed["companies"]))
    if resolution["sectors"]:
        tickers = [ticker for sector in resolution["sectors"] for ticker in sector["tickers"]]
    else:
        tickers = []
        for company in table.companies:
            if company["sub_industry"] in proposed["sectors"]:
                ticker = next((symbol for symbol in company["tickers"] if symbol in table.stored), None)
                if ticker is not None:
                    tickers.append(ticker)
        tickers.sort()
    return list(dict.fromkeys(tickers + proposed["companies"]))


def _needs_period(value, dropped, field):
    if value is None:
        return None
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    period = read_period(value)
    if period is None:
        dropped.append({"field": field, "value": value})
    return period


PROPOSED_COMPANIES = 8


def _needs_proposal(value, labels, table, dropped):
    proposed = {"companies": [], "sectors": [], "phrases": [], "period": None, "not_in_corpus": []}
    for name in value["companies"]:
        hit = companies.lookup(table, name)
        if hit["status"] == "not_in_corpus":
            absent = {"ticker": hit["ticker"], "name": hit["name"]}
            if absent not in proposed["not_in_corpus"]:
                proposed["not_in_corpus"].append(absent)
        elif hit["status"] != "found":
            dropped.append({"field": "companies", "value": name})
        elif hit["ticker"] not in proposed["companies"]:
            if len(proposed["companies"]) < PROPOSED_COMPANIES:
                proposed["companies"].append(hit["ticker"])
            else:
                dropped.append({"field": "companies", "value": name})
    for field, limit in (("sectors", 3), ("phrases", 4)):
        for entry in value[field]:
            valid = entry in labels if field == "sectors" else 2 <= len(entry) <= 80
            if valid and len(proposed[field]) < limit:
                proposed[field].append(entry)
            else:
                dropped.append({"field": field, "value": entry})
    proposed["period"] = _needs_period(value["period"], dropped, "period")
    return proposed


def _needs_items(rows, scope, metrics, table, dropped, unknown):
    items = []
    for row in rows[:12]:
        company, kind, metric = row["company"], row["kind"], row["metric"]
        if company != "each":
            hit = companies.lookup(table, company)
            if hit["status"] != "found" or hit["ticker"] not in scope:
                dropped.append({"field": "needs", "value": row})
                continue
            company = hit["ticker"]
        if metric is not None and metric not in metrics:
            unknown.append({"company": company if company != "each" else "", "metric": metric})
            dropped.append({"field": "needs", "value": row})
            continue
        if kind != "passage":
            if metric is None:
                dropped.append({"field": "needs", "value": row})
                continue
            kind = _metric_kind(metrics[metric])
        period = _needs_period(row["period"], dropped, "needs.period")
        items.append({
            **row, "id": f"n{len(items) + 1}", "company": company, "kind": kind, "period": period,
            "metric": None if kind == "passage" else metric,
        })
    dropped.extend({"field": "needs", "value": row} for row in rows[12:])
    return items


def needs(client_call, model, question, resolution, metrics, labels, forms, rubric, table) -> dict:
    metric_groups = {"tagged": [], "calculated": []}
    for name, definition in metrics.items():
        group = "calculated" if _metric_kind(definition) == "calculated" else "tagged"
        metric_groups[group].append(name)
    user = canonical({
        "question": question, "resolution": resolution, "metrics": metric_groups,
        "labels": labels, "forms": forms,
    }).decode("utf-8")
    reply = client_call(model, rubric["text"], user, rubric["schema"])
    status, reason = reply["status"], reply["reason"]
    dropped, unknown = [], []
    proposed = None
    empty_proposal = {"companies": [], "sectors": []}
    if status == "ok":
        value = reply["value"]
        if _matches_shape(value, rubric["schema"]):
            status = "scored"
            proposed = _needs_proposal(value, labels, table, dropped)
        else:
            status, reason = "unscored", reason or "invalid needs reply"

    scope = _needs_scope(resolution, proposed or empty_proposal, table)
    if status == "scored":
        for metric in value["unknown_metrics"]:
            if metric in metrics:
                dropped.append({"field": "unknown_metrics", "value": metric})
            else:
                unknown.append(metric)
        items = _needs_items(value["needs"], scope, metrics, table, dropped, unknown)
        q = read_period(question)
        if q is not None:
            for item in items:
                period = item["period"]
                if period is None:
                    item["period"] = q
                elif not period.removeprefix("FY").startswith(q.removeprefix("FY")):
                    dropped.append({"field": "needs.period", "value": period, "kept": q})
                    item["period"] = q
        restriction = read_latest(question)
        if restriction is not None:
            for item in items:
                item["restriction"] = restriction.copy()
    else:
        items = code_needs(question, scope, metrics)

    return {
        "status": status, "items": items, "dropped": dropped, "proposed": proposed,
        "unknown_metrics": unknown, "scope_hint": scope, "usage": reply["usage"],
        "cost_usd": reply["cost_usd"], "reason": reason,
    }


_ENOUGH_STATES = ("met", "partly", "not_met")
_ENOUGH_VERDICTS = ("enough", "gather_more", "cannot_answer")


def _enough_evidence(items):
    for item in items:
        if "text" not in item:
            yield item
        elif item.get("grade") in _JUDGE_GRADES:
            yield {**item, "text": item["text"][:300]}


def _readable_enough(value):
    return (
        isinstance(value, dict)
        and value.keys() == {"needs", "verdict"}
        and value["verdict"] in _ENOUGH_VERDICTS
        and isinstance(value["needs"], list)
        and all(
            isinstance(row, dict)
            and row.keys() == {"id", "state", "next"}
            and isinstance(row["id"], str)
            and row["state"] in _ENOUGH_STATES
            for row in value["needs"]
        )
    )


def _already_searched(query, need_id, evidence_by_need):
    return any(
        entry["need"] == need_id and entry["tool"] == "search_text"
        and entry["arguments"]["query"] == query
        for entry in evidence_by_need.get("actions", ())
    )


def _valid_enough_action(suggestion, need_id, evidence_by_need):
    if not isinstance(suggestion, dict) or suggestion.keys() != {"action", "value"}:
        return False
    action, value = suggestion["action"], suggestion["value"]
    if action == "give_up":
        return value is None or isinstance(value, str)
    if not isinstance(value, str):
        return False
    if action == "search":
        return 2 <= len(value) <= 80 and not _already_searched(value, need_id, evidence_by_need)
    if action == "other_period":
        return read_period(value) is not None
    if action == "other_form":
        return value in evidence_by_need.get("scope", {}).get("forms", ()) and not any(
            item.get("form") == value for item in evidence_by_need.get(need_id, ())
        )
    return False


def _has_weak_company(need, evidence_by_need):
    items = evidence_by_need.get(need["id"], ())
    for ticker in evidence_by_need.get("scope", {}).get("tickers", ()):
        if need["company"] not in ("each", ticker):
            continue
        grades = [item.get("grade") for item in items if item.get("ticker") == ticker]
        if grades and "unscored" not in grades:
            if sum(grade in ("answers", "part") for grade in grades) < REFETCH_BELOW:
                return True
    return False


def enough(client_call, model, question, needs, evidence_by_need, round_no, rounds_left, rubric) -> dict:
    user = canonical({
        "question": question,
        "needs": {
            need["id"]: {
                **{key: value for key, value in need.items() if key != "id"},
                "evidence": list(_enough_evidence(evidence_by_need.get(need["id"], ()))),
            }
            for need in needs
        },
        "round_no": round_no,
        "rounds_left": rounds_left,
    }).decode("utf-8")
    reply = client_call(model, rubric["text"], user, rubric["schema"])
    status, reason = reply["status"], reply["reason"]
    rows, dropped = [], []
    verdict = model_verdict = None
    if status == "ok":
        value = reply["value"]
        if _readable_enough(value):
            status, model_verdict = "scored", value["verdict"]
            remaining_needs = {need["id"]: need for need in needs}
            for row in value["needs"]:
                need_id, model_state, suggestion = row["id"], row["state"], row["next"]
                need = remaining_needs.pop(need_id, None)
                if need is None:
                    dropped.append(row)
                    continue
                if suggestion is not None and (
                    model_state == "met" or not _valid_enough_action(suggestion, need_id, evidence_by_need)
                ):
                    dropped.append(row)
                    suggestion = None
                state = model_state
                can_refetch = rounds_left >= 1 and need["kind"] == "passage"
                if can_refetch and _has_weak_company(need, evidence_by_need):
                    state = "not_met"
                if can_refetch and state != "met" and suggestion is None and need["topic"] is not None:
                    query = refetch_query(need["topic"])
                    if not _already_searched(query, need_id, evidence_by_need):
                        suggestion = {"action": "search", "value": query}
                rows.append({"id": need_id, "state": state, "next": suggestion})
            verdict = model_verdict
            if verdict != "cannot_answer":
                verdict = "enough" if all(row["state"] == "met" for row in rows) else "gather_more"
        else:
            status, reason = "unscored", reason or "invalid enough reply"

    return {
        "status": status, "needs": rows, "verdict": verdict,
        "model_verdict": model_verdict, "overridden": verdict != model_verdict, "dropped": dropped,
        "usage": reply["usage"], "cost_usd": reply["cost_usd"], "reason": reason,
    }


def refetch_query(topic) -> str:
    from .retrieve_first import _STOP_WORDS

    excluded = _STOP_WORDS | _REFETCH_EXCLUDED
    words = []
    for word in re.findall(r"\w+", topic):
        if len(word) >= 3 and word.isalpha() and word.lower() not in excluded:
            words.append(word.lower())
            if len(words) == 6:
                break
    return " ".join(words) if len(words) >= 2 else topic


def code_enough(needs, evidence_by_need, rounds_left=0):
    rows = []
    for need in needs:
        need_id = need["id"]
        items = evidence_by_need.get(need_id, ())
        state = "not_met"
        next_action = None
        if need["kind"] == "passage":
            grades = [item.get("grade") for item in items]
            strong = sum(grade in ("answers", "part") for grade in grades)
            if rounds_left >= 1 and grades and "unscored" not in grades and strong < REFETCH_BELOW:
                topic = need["topic"]
                if topic:
                    next_action = {"action": "search", "value": refetch_query(topic)}
            elif strong:
                state = "met"
            elif "related" in grades:
                state = "partly"
            elif "unscored" in grades:
                state = "not_judged"
        elif any(item.get("value") is not None for item in items):
            state = "met"
        rows.append({"id": need_id, "state": state, "next": next_action})

    verdict = "enough" if all(row["state"] != "not_met" for row in rows) else "gather_more"
    return {
        "status": "code", "needs": rows, "verdict": verdict, "dropped": [],
        "usage": None, "cost_usd": None, "reason": None,
    }
