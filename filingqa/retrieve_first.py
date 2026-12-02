import json
import re
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from importlib.resources import files

from . import canonical, companies, model_steps, standin
from .facts import load_metrics
from .search import _FILING_PERIOD, query_words, read_latest, read_period


KEY_METRICS = ("revenue", "net_income", "ebitda", "ebitda_margin", "operating_margin")


@dataclass(frozen=True)
class Step:
    name: str
    kind: str
    setting: str | None


STEPS = (
    Step("resolve", "code", None),
    Step("needs", "model", "needs_model"),
    Step("gather", "code", None),
    Step("judge", "model", "judge_model"),
    Step("enough", "model", "enough_model"),
    Step("loop", "code", None),
    Step("select", "code", None),
    Step("answer", "model", "model"),
)

_WORKFLOW = json.loads(
    files(__package__).joinpath("resources", "workflow.json").read_text(encoding="utf-8")
)
_DEFAULTS = _WORKFLOW["defaults"]


@dataclass(frozen=True)
class Bounds:
    rounds: int = _DEFAULTS["bounds"]["rounds"]
    companies: int = _DEFAULTS["bounds"]["companies"]
    candidates: int = _DEFAULTS["candidates"]
    per_company: int = _DEFAULTS["per_company"]
    cost_usd: str = _DEFAULTS["bounds"]["cost_usd"]
    seconds: int = _DEFAULTS["bounds"]["seconds"]
    needs_calls: int = 1
    needs_per_company: int = _DEFAULTS["bounds"]["needs_per_company"]
    candidate_searches: int = _DEFAULTS["bounds"]["candidate_searches"]

    @property
    def passages(self) -> int:
        return self.companies * self.candidates * self.rounds

    @property
    def judge_calls(self) -> int:
        return self.companies * self.rounds

    @property
    def enough_calls(self) -> int:
        return self.rounds


def workflow_budget(table, question, scope_tickers, bounds, per_call=32000) -> dict:
    candidate_searches = 0
    sizing_calls = 0
    if scope_tickers:
        company_count = len(companies.effective_scope(companies.resolve(table, question), scope_tickers)['tickers'])
    else:
        resolution = companies.resolve(table, question)
        largest = bool(resolution.get("largest"))
        if resolution["companies"]:
            company_count = len(resolution["companies"])
        elif resolution["sectors"]:
            company_count = len({
                ticker for sector in resolution["sectors"] for ticker in sector["tickers"]
            })
            if company_count > bounds.companies:
                candidate_searches = bounds.candidate_searches
                sizing_calls = company_count
            if largest:
                # A "largest" question ranks every member, even in a small sector, plus any company
                # the model proposes outside it: one revenue lookup each.
                sizing_calls = company_count + model_steps.PROPOSED_COMPANIES
        else:
            company_count = bounds.companies
            candidate_searches = bounds.candidate_searches
            if largest:
                # The model may propose up to 8 companies, each looked up for its revenue.
                sizing_calls = model_steps.PROPOSED_COMPANIES

    company_count = min(company_count, bounds.companies)
    max_tool_calls = sizing_calls + candidate_searches + company_count * (
        bounds.rounds * bounds.needs_per_company + 1 + len(KEY_METRICS)
    )
    return {
        "companies": company_count,
        "candidate_searches": candidate_searches,
        "max_tool_calls": max_tool_calls,
        "max_result_chars": max_tool_calls * per_call,
    }


def new_state(question, scope_tickers, forms):
    bounds = Bounds()
    tickers = list(scope_tickers)
    return {
        "v": 1,
        "settings": {
            "needs_model": _DEFAULTS["needs_model"],
            "judge_model": _DEFAULTS["judge_model"],
            "enough_model": _DEFAULTS["enough_model"],
            "rubrics": {"needs": "needs-1", "judge": "judge-1", "enough": "enough-1"},
            "candidates": bounds.candidates,
            "bounds": {
                "rounds": bounds.rounds,
                "companies": bounds.companies,
                "per_company": bounds.per_company,
                "cost_usd": bounds.cost_usd,
                "seconds": bounds.seconds,
                "needs_per_company": bounds.needs_per_company,
                "candidate_searches": bounds.candidate_searches,
            },
        },
        "needs": {"status": "code", "items": [], "dropped": [], "proposed": None, "usage": None},
        "scope": {
            "tickers": tickers,
            "forms": list(forms),
            "how": "given" if tickers else None,
            "candidates": [],
        },
        "rounds": [],
        "stopped": None,
        "stop": None,
        "selected": [],
        "unmet": [],
        "cost_usd": "0",
        "seconds": 0,
    }


_SYNONYMS = {
    "revenue": ("revenues", "sales", "turnover", "top line"),
    "revenue growth": ("growth", "grew"),
    "capex": ("capital expenditure", "capital expenditures"),
    "depreciation amortization": ("depreciation",),
    "free cash flow": ("fcf",),
    "net income": ("profit", "earnings"),
    "equity": ("shareholders equity",),
}
_QUARTER = re.compile(r"\b(?:quarter|quarterly|q[1-4])\b")
_STOP_WORDS = frozenset(
    "a an and are as at be been by did do does for from had has have how in is it "
    "its of on or that the their this to was were what when where which who why "
    "will with would you".split()
)


def _every_word_query(question, tickers):
    excluded = _STOP_WORDS | {ticker.lower() for ticker in tickers}
    words = [word for word in query_words(question) if word not in excluded]
    longest = sorted(range(len(words)), key=lambda index: len(words[index]), reverse=True)[:3]
    return " ".join(words[index] for index in sorted(longest))


def candidate_scope(payload_items, limit=8) -> list:
    rows = {}
    for rank, item in enumerate(payload_items, 1):
        ticker = item["ticker"]
        if item["kind"] != "evidence" or not ticker:
            continue
        row = rows.setdefault(ticker, {"ticker": ticker, "hits": 0, "best_rank": rank})
        row["hits"] += 1
    ranked = sorted(rows.values(), key=lambda row: (-row["hits"], row["best_rank"], row["ticker"]))
    return ranked[:limit]


def candidate_search(state, tool, members, phrases, query, bounds) -> list:
    sector_members = set(members)
    remaining = sorted(sector_members)
    sector = bool(remaining)
    queries = phrases or [query]
    if sector:
        queries = [queries[0]] * bounds.candidate_searches

    rows = {}
    sequence = _last_sequence(state)
    calls = chars = 0
    cause = "no_companies"
    detail = "No company matched the question."
    stopped_sequence = sequence
    for pass_number, phrase in enumerate(queries[:bounds.candidate_searches], 1):
        if not phrase or (sector and (not remaining or len(rows) >= bounds.companies)):
            break
        arguments = {"query": phrase[:200], "k": 20, "chars": 300}
        if sector:
            arguments["tickers"] = remaining[:20]
        action = {"need": None, "tool": "search_text", "arguments": arguments}
        _, result = standin.run_calls(tool, [action])
        calls += 1
        chars += len(result["output"] or "")
        stopped_sequence = sequence + 1
        admitted = _call_sequence(result, sequence)
        if admitted is not None:
            sequence = admitted
        if not state["rounds"]:
            state["rounds"].append({"n": 1, "actions": [], "judged": []})
        state["rounds"][0]["actions"].append({**action, "sequence": admitted})
        if result["status"] != "completed":
            code = result["error"]["code"]
            cause = "tool_error"
            detail = f"The candidate search failed: {code}."
            break

        payload = json.loads(result["output"])
        items = payload["items"]
        if not items and "No more searches: answer now from what you have." in (payload.get("note") or ()):
            cause = "server_stop"
            detail = "The tool server stopped serving this question."
            break
        hits = candidate_scope(items, None)
        if sector:
            hits = [row for row in hits if row["ticker"] in arguments["tickers"]]
            if not hits:
                break
        for hit in hits:
            ticker = hit["ticker"]
            row = rows.setdefault(ticker, {
                "ticker": ticker,
                "hits": 0,
                "best_rank": (pass_number - 1) * 20 + hit["best_rank"],
                "pass": pass_number,
            })
            row["hits"] += hit["hits"]
        if sector:
            remaining = [ticker for ticker in remaining if ticker not in rows]

    ranked = sorted(rows.values(), key=lambda row: (
        row["pass"] if sector else 0, -row["hits"], row["best_rank"], row["ticker"],
    ))
    chosen = ranked[:bounds.companies]
    chosen_tickers = [row["ticker"] for row in chosen]
    state["scope"]["candidates"] = chosen + [
        {"ticker": ticker, "hits": 0, "best_rank": None, "pass": None}
        for ticker in sorted(sector_members.difference(chosen_tickers))
    ]
    if "_tool_usage" in state:
        state["_tool_usage"].update(calls=calls, chars=chars)
    if cause != "no_companies" or not chosen:
        state["stop"] = {
            "step": "candidates",
            "cause": cause,
            "tool": "search_text" if calls else None,
            "sequence": stopped_sequence,
            "calls": calls,
            "chars": chars,
            "limits": {},
            "detail": detail,
            "answer_sent": False,
        }
    return chosen_tickers


def largest_by_revenue(state, tool, members, limit) -> dict:
    actions = [
        {"need": None, "tool": "get_facts",
         "arguments": {"tickers": [ticker], "metric": "revenue", "span": "year"}}
        for ticker in members
    ]
    sequence = _last_sequence(state)
    latest = {}
    missing = {}
    failed = False
    if actions:
        _, *results = standin.run_calls(tool, actions)
        if not state["rounds"]:
            state["rounds"].append({"n": 1, "actions": [], "judged": []})
    else:
        results = []

    for ticker, action, result in zip(members, actions, results, strict=True):
        _count_tool_result(state, result)
        call_sequence = _call_sequence(result, sequence)
        state["rounds"][0]["actions"].append({**action, "sequence": call_sequence})
        next_sequence = sequence + 1
        if call_sequence is not None:
            sequence = call_sequence

        if result["status"] != "completed":
            missing[ticker] = "tool_error"
            if not failed:
                code = result["error"]["code"]
                state["stop"] = {
                    "step": "candidates", "cause": "tool_error", "tool": "get_facts",
                    "sequence": next_sequence, "calls": 1, "chars": len(result["output"] or ""),
                    "limits": {}, "detail": f"The candidate search failed: {code}.", "answer_sent": False,
                }
                failed = True
            continue

        payload = json.loads(result["output"])
        stop = _result_stop(action["tool"], result, payload)
        if stop is not None:
            cause, detail = stop
            _record_stop(state, "candidates", cause, action["tool"], call_sequence, detail)
        if payload["left_out"] is not None:
            missing[ticker] = "truncated"
            continue
        evidence = (
            (item["period_end"], Decimal(item["value"]), item["value"])
            for item in payload["items"] if item["kind"] == "evidence"
        )
        best = max(evidence, key=lambda row: row[:2], default=None)
        if best is None:
            missing[ticker] = "no_value"
        else:
            latest[ticker] = best

    if latest:
        newest = date.fromisoformat(max(row[0] for row in latest.values()))
        if newest.year > 2:
            day = 28 if (newest.month, newest.day) == (2, 29) else newest.day
            cutoff = newest.replace(year=newest.year - 2, day=day).isoformat()
            for ticker in latest.copy():
                if latest[ticker][0] < cutoff:
                    missing[ticker] = "stale"
                    del latest[ticker]

    measured = sorted(latest)
    measured.sort(key=lambda ticker: latest[ticker][1], reverse=True)
    ranked = [
        {"ticker": ticker, "revenue": latest[ticker][2], "period_end": latest[ticker][0]}
        for ticker in measured
    ]
    missing_tickers = sorted(missing)
    ranked.extend({"ticker": ticker, "revenue": None, "period_end": None} for ticker in missing_tickers)
    return {
        "measure": "revenue", "of": len(members), "kept": ranked[:limit], "dropped": ranked[limit:],
        "missing": [{"ticker": ticker, "why": missing[ticker]} for ticker in missing_tickers],
    }


def _sector_members(resolution, proposal, table):
    if resolution["sectors"]:
        return [ticker for sector in resolution["sectors"] for ticker in sector["tickers"]]
    labels = set(proposal.get("sectors", ()))
    tickers = []
    for company in table.companies:
        if company["sub_industry"] in labels:
            ticker = next((ticker for ticker in company["tickers"] if ticker in table.stored), None)
            if ticker:
                tickers.append(ticker)
    return sorted(tickers)


def _gather_scope(scope, needs, resolution, table):
    if scope["tickers"]:
        return scope["tickers"], scope["how"] or "given"
    proposal = needs.get("proposed") or {}
    # A "largest" question keeps the sector even when the model also proposes companies
    # (model_steps._needs_scope), so the sector's members can be ranked by revenue.
    sector_first = bool(resolution.get("largest"))
    hint = needs.get("scope_hint")
    if hint is not None:
        if resolution["companies"]:
            return hint, "resolved"
        if proposal.get("companies") and not (sector_first and _sector_members(resolution, proposal, table)):
            return hint, "proposed"
        return hint, "sector" if hint else None
    if resolution["companies"]:
        return [company["ticker"] for company in resolution["companies"]], "resolved"

    proposed = [companies.lookup(table, name) for name in proposal.get("companies", ())]
    tickers = [company["ticker"] for company in proposed if company["status"] == "found"]
    members = _sector_members(resolution, proposal, table)
    if members and (sector_first or not tickers):
        return members + [ticker for ticker in tickers if ticker not in members], "sector"
    if tickers:
        return tickers, "proposed"
    return [], None


def _passage_fallback(question, needs):
    proposal = needs.get("proposed") or {}
    phrases = proposal.get("phrases") or []
    fallback_query = " ".join(word for word in query_words(question) if word not in _STOP_WORDS)
    return (phrases[0] if phrases else fallback_query or question)[:200]


def restriction_query(query, restriction, period) -> str:
    if restriction:
        suffix = {
            "10-K": " annual report 10-K",
            "10-Q": " quarterly report 10-Q",
        }[restriction["form"]]
    else:
        suffix = f" {period}" if period else ""
    suffix = suffix[:200].rstrip()
    return (query[:200 - len(suffix)] + suffix).rstrip()


def gather_actions(state, needs, resolution, table, bounds) -> list:
    scope = state["scope"]
    tickers, how = _gather_scope(scope, needs, resolution, table)
    tickers = list(dict.fromkeys(tickers))
    question = resolution.get("question", "")
    proposal = needs.get("proposed") or {}
    query = _passage_fallback(question, needs)

    tickers = tickers[:bounds.companies]
    scope.update(tickers=tickers, how=how)
    if needs.get("status") == "scored":
        company_phrases = list(tickers)
        for company in table.companies:
            if any(ticker in tickers for ticker in company["tickers"]):
                company_phrases.extend(company["names"])
        company_phrases.extend(
            match["text"] for match in resolution["companies"] if match["ticker"] in tickers
        )
        for need in needs["items"]:
            if need["kind"] == "passage" and need["topic"]:
                need["topic"] = model_steps.topic_text(need["topic"], company_phrases)
    default_period = resolution.get("period") or read_period(question) or proposal.get("period")
    actions = []
    counts = Counter()
    retained = []
    for need in needs["items"]:
        latest = {}
        targets = _need_targets(state, need, needs)
        allowed = []
        for ticker in targets:
            if need.get("standard") is True:
                allowed.append(ticker)
            elif counts[ticker] >= bounds.needs_per_company:
                needs.setdefault("dropped", []).append({
                    "need": need["id"],
                    "company": ticker,
                    "reason": f"bound: {bounds.needs_per_company} needs per company",
                })
            else:
                counts[ticker] += 1
                allowed.append(ticker)
        if targets and not allowed:
            continue
        retained.append(need)
        if need["kind"] == "passage":
            topic = need["topic"] or query
            if not topic:
                continue
            tool = "search_text"
            arguments = {"query": topic[:200], "k": min(bounds.candidates, 20), "chars": 1200}
        else:
            period = need["period"] or default_period or ""
            parsed = read_period(period) or ""
            span = "quarter" if _QUARTER.search(f"{question} {period} {parsed}".lower()) else "year"
            restriction = need.get("restriction")
            if restriction:
                form = restriction["form"]
                span = {"10-K": "year", "10-Q": "quarter"}[form]
            tool = "get_facts"
            arguments = {"metric": need["metric"], "span": span}
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
                try:
                    arguments["period_end"] = date.fromisoformat(period).isoformat()
                except ValueError:
                    pass
            if restriction and allowed and not (need["period"] and "period_end" in arguments):
                lookup = (state["settings"].get("filings") or {}).get("latest")
                if lookup is not None:
                    latest = lookup(allowed, form)
        for ticker in allowed:
            ticker_arguments = {**arguments, "tickers": [ticker]}
            period_end = latest.get(ticker, {}).get("period_end")
            if period_end is not None:
                ticker_arguments["period_end"] = period_end
            actions.append({"need": need["id"], "tool": tool, "arguments": ticker_arguments})
    needs["items"] = retained
    return actions


def _last_sequence(state):
    # The MCP item ID is unrelated to the ledger's sequence.
    previous = [row for rnd in state["rounds"] for row in rnd["actions"]]
    return max((row["sequence"] or 0 for row in previous + state["selected"]), default=0)


def _call_sequence(result, previous):
    if result["status"] != "completed" and result["error"]["code"] in {"refused", "budget_spent"}:
        return None
    return previous + 1


def _record_stop(state, step, cause, tool, sequence, detail):
    if state["stop"] is None:
        budget = state["settings"].get("budget", {})
        state["stop"] = {
            "step": step, "cause": cause, "tool": tool, "sequence": sequence,
            **state.get("_tool_usage", {"calls": 0, "chars": 0}),
            "limits": {
                key: budget[key]
                for key in ("max_tool_calls", "max_result_chars")
                if key in budget
            },
            "detail": detail, "answer_sent": False,
        }


def _count_tool_result(state, result):
    usage = state.setdefault("_tool_usage", {"calls": 0, "chars": 0})
    usage["calls"] += 1
    usage["chars"] += len(result["output"] or "")


def _result_stop(tool, result, payload):
    if payload is None:
        code = result["error"]["code"]
        if code not in {"budget_spent", "refused"}:
            return "tool_error", f"{tool} failed: {code}."
    elif payload["items"] or "No more searches: answer now from what you have." not in (payload.get("note") or ()):
        return None
    return "server_stop", "The tool server stopped serving this question."


def _judge_stop(state, bounds, sequence, expired):
    if expired:
        _record_stop(state, "judge", "seconds", None, sequence,
                     f"The {bounds.seconds}-second bound was reached.")
    else:
        _record_stop(state, "judge", "cost_usd", None, sequence,
                     f"The judge's cost bound (${bounds.cost_usd}) was reached.")
    state["stopped"] = "bounds"


_SPLIT_RETRY_CODES = frozenset({"timeout", "embedding_unavailable"})
_SPLIT = object()


def _gather_batches(state, round_state, actions, tool, bounds):
    sequence = _last_sequence(state)
    fact_calls = state.get("_fact_calls")
    needs = {need["id"]: need for need in state["needs"]["items"]}
    filings = state["settings"].get("filings") or {}
    restrictions = {(row["need"], row["ticker"]): row for row in round_state.get("restricted", [])}
    limit = min(bounds.candidates, 20)
    graded = set()
    if round_state["n"] >= 2:
        graded = {
            (batch["ticker"], grade["handle"])
            for prior_round in state["rounds"][:round_state["n"] - 1]
            for batch in prior_round["judged"]
            for grade in batch["grades"]
            if grade["grade"] != "unscored"
        }
    admitted = Counter()
    for batch in round_state["judged"]:
        admitted[batch["ticker"]] += len(batch["grades"])

    halted = False

    def gather(action, restriction_row=None):
        nonlocal sequence, halted
        name = action["tool"]
        budget = state["settings"].get("budget")
        if budget is not None:
            selected = {row["ticker"] for row in state["selected"]}
            reserved = len(set(state["scope"]["tickers"]) - selected)
            usage = state.setdefault("_tool_usage", {"calls": 0, "chars": 0})
            slots, chars = budget["max_tool_calls"], budget["max_result_chars"]
            if usage["calls"] + 1 + reserved > slots:
                cause = "max_tool_calls"
                detail = f"The tool-call budget ({slots}) leaves no slot for this call and one selection per company."
            elif usage["chars"] + budget.get("per_call", 32_000) + reserved * 10_000 > chars:
                cause = "max_result_chars"
                detail = f"The character budget ({chars}) leaves no room for this call and one selection per company."
            else:
                cause = None
            if cause is not None:
                _record_stop(state, "gather", cause, name, sequence + 1, detail)
                state["stopped"] = "bounds"
                halted = True
                return None, None
        _, result = standin.run_calls(tool, [action])
        _count_tool_result(state, result)
        next_sequence = sequence + 1
        admitted_sequence = _call_sequence(result, sequence)
        if admitted_sequence is not None:
            sequence = admitted_sequence
        round_state["actions"].append({**action, "sequence": admitted_sequence})
        if restriction_row is not None:
            restriction_row["refetched"] = True
        payload = json.loads(result["output"]) if result["status"] == "completed" else None
        if (name == "search_text" and payload is None and len(action["arguments"].get("tickers") or ()) > 1
                and result["error"]["code"] in _SPLIT_RETRY_CODES):
            # Retried once as single-company calls before any stop; each of those records its own.
            return _SPLIT, None
        stop = _result_stop(name, result, payload)
        if stop is not None:
            _record_stop(state, "gather", stop[0], name, next_sequence, stop[1])
            if stop[0] == "tool_error" and result["error"]["code"] != "search_error":
                return None, None
            state["_gather_stopped"] = True
            halted = True
            return None, None
        return result, payload

    batches = []
    pending = deque(actions)
    while pending:
        action = pending.popleft()
        name = action["tool"]
        result, payload = gather(action)
        if halted:
            break
        if result is _SPLIT:
            pending.extendleft(reversed([
                {**action, "arguments": {**action["arguments"], "tickers": [ticker]}}
                for ticker in action["arguments"]["tickers"]
            ]))
            continue
        if result is None:
            continue
        first_sequence = sequence
        if fact_calls is not None and name == "get_facts":
            fact_calls.append((action, result))
        if name != "search_text" or action["need"] is None:
            continue

        need = needs.get(action["need"], {})
        restriction = need.get("restriction")
        form = restriction["form"] if restriction else None
        period = need.get("period")
        if form:
            period = None
        elif period and not _FILING_PERIOD.fullmatch(period):
            period = read_period(period)
        lookup = filings.get("latest" if form else "period")
        rows = {}
        if lookup is not None and (form or period):
            tickers = action["arguments"]["tickers"]
            missing = [ticker for ticker in tickers if (action["need"], ticker) not in restrictions]
            matches = lookup(missing, form or period) if missing else {}
            for ticker in missing:
                match = matches.get(ticker)
                row = {
                    "need": action["need"], "ticker": ticker,
                    "accessions": ([match["accession"]] if match else []) if form else (match or []),
                    "form": form, "filed": match["filed"] if form and match else None,
                    "which": "latest" if form else None, "period": period,
                    "kept": 0, "left_out": 0, "refetched": False,
                }
                restrictions[action["need"], ticker] = row
                round_state.setdefault("restricted", []).append(row)
            rows = {ticker: restrictions[action["need"], ticker] for ticker in tickers}

        by_ticker = {}
        seen = set()

        def merge(items, applicable_rows):
            for passage in items:
                if passage["kind"] != "evidence":
                    continue
                ticker = passage["ticker"]
                if applicable_rows:
                    row = applicable_rows.get(ticker)
                    if row is None:
                        continue
                    if passage["accession"] not in row["accessions"]:
                        row["left_out"] += 1
                        continue
                    handle = passage["handle"]
                    if handle in seen:
                        continue
                    seen.add(handle)
                    row["kept"] += 1
                if (ticker, passage["handle"]) not in graded and admitted[ticker] < limit:
                    by_ticker.setdefault(ticker, []).append(passage)
                    admitted[ticker] += 1

        if payload is not None:
            merge(payload["items"], rows)
            for ticker, row in rows.items():
                if row["refetched"] or row["kept"] >= bounds.per_company:
                    continue
                arguments = action["arguments"]
                retry = {**action, "arguments": {
                    **arguments, "tickers": [ticker],
                    "query": restriction_query(arguments["query"], restriction, period),
                }}
                _, retry_payload = gather(retry, row)
                if halted:
                    break
                if retry_payload is not None:
                    merge(retry_payload["items"], {ticker: row})
        evidence = state.get("_passages")
        if evidence is not None:
            evidence[first_sequence] = {item["handle"]: item for items in by_ticker.values() for item in items}
        topic = need.get("topic") or action["arguments"]["query"]
        batches.extend((ticker, first_sequence, topic, passages) for ticker, passages in by_ticker.items())
        if halted:
            break
    return batches


def _judge_estimate(model, rubric, topic, passages):
    # The callback binds the question and company name, so estimate from the visible input.
    chars = len(_WORKFLOW["rubrics"][rubric]["text"]) + len(topic)
    for number, passage in enumerate(passages, 1):
        header = f"[{number}] ({passage['ticker']}), form {passage['form']}, filed {passage['filed']}"
        chars += len(header) + len(passage["text"][:1200]) + 3
    price = _WORKFLOW["prices"].get(model, {}).get("input", "0")
    return chars * Decimal(price) / 3_500_000


def _unscored_batch(passages, reason):
    handles = [passage["handle"] for passage in passages]
    return {
        "status": "unscored",
        "grades": [{"handle": handle, "grade": "unscored"} for handle in handles],
        "none_answer": None,
        "forward": handles[:6],
        "usage": None,
        "cost_usd": None,
        "reason": reason,
    }


def run_round(state, actions, tool, judge_call, bounds):
    clock = state.get("_clock", time.monotonic)
    started = clock()
    rounds = state["rounds"]
    if not rounds or "enough" in rounds[-1]:
        rounds.append({"n": len(rounds) + 1, "actions": [], "judged": []})
    round_state = rounds[-1]
    batches = _gather_batches(state, round_state, actions, tool, bounds)
    if "_set_step" in state:
        state["_set_step"]("judge")
    model = state["settings"]["judge_model"]
    rubric = state["settings"]["rubrics"]["judge"]
    numbers = Counter(batch["ticker"] for batch in round_state["judged"])
    cost = Decimal(state["cost_usd"])
    ceiling = Decimal(bounds.cost_usd)
    reserved = Decimal(0)
    pending = []

    def collect():
        nonlocal cost, reserved
        for row, future in pending:
            result = future.result()
            cost += Decimal(result["cost_usd"] or "0")
            state["cost_usd"] = format(cost, "f")
            round_state["judged"].append({**row, **result})
        pending.clear()
        reserved = Decimal(0)

    with ThreadPoolExecutor(max_workers=4) as executor:
        for ticker, sequence, topic, passages in batches:
            numbers[ticker] += 1
            row = {
                "ticker": ticker, "sequence": sequence, "batch": numbers[ticker],
                "model": model, "rubric": rubric,
            }
            estimate = _judge_estimate(model, rubric, topic, passages) if model != "none" else 0
            if len(pending) == 4 or (pending and cost + reserved + estimate > ceiling):
                collect()
            expired = state["seconds"] + (clock() - started) >= bounds.seconds
            if expired or cost + estimate > ceiling:
                collect()
                round_state["judged"].append({**row, **_unscored_batch(passages, "bounds")})
                _judge_stop(state, bounds, sequence, expired)
            elif model == "none":
                round_state["judged"].append({**row, **_unscored_batch(passages, None)})
            else:
                pending.append((row, executor.submit(judge_call, ticker, topic, passages)))
                reserved += estimate
        collect()
    state["seconds"] += clock() - started
    return state


def _mentioned_metrics(question, metrics):
    folded = question.casefold()
    matches = []
    for metric in metrics:
        name = metric.replace("_", " ").casefold()
        names = (name, *_SYNONYMS.get(name, ()))
        positions = {
            match.span()
            for phrase in names
            for match in re.finditer(rf"\b{re.escape(phrase)}\b", folded)
        }
        matches.append((metric, positions))

    all_positions = {position for _, positions in matches for position in positions}
    longest_positions = {
        (start, end)
        for start, end in all_positions
        if not any(
            outer_start <= start and end <= outer_end and (outer_start, outer_end) != (start, end)
            for outer_start, outer_end in all_positions
        )
    }

    return [metric for metric, positions in matches if positions & longest_positions]


def plan(question, tickers, metrics, max_calls=8, all_words=False) -> list[dict]:
    if not tickers or max_calls < 1:
        return []

    span = "quarter" if _QUARTER.search(question.casefold()) else "year"
    calls = [
        {"tool": "get_facts", "arguments": {"tickers": [ticker], "metric": metric, "span": span}}
        for metric in _mentioned_metrics(question, metrics)
        for ticker in tickers
    ]

    query = _every_word_query(question, tickers) if all_words else question[:200]
    if query or not all_words:
        calls.append({
            "tool": "search_text",
            "arguments": {"query": query, "tickers": list(tickers[:20]), "k": 8},
        })
    return calls[:max_calls]


class RetrieveFirstProvider:
    def __init__(self, inner, tickers, metrics, max_calls=8, all_words=False):
        self.inner = inner
        self.tickers = tickers
        self.metrics = metrics
        self.max_calls = max_calls
        self.all_words = all_words

    @property
    def last_error(self):
        return self.inner.last_error

    @property
    def calls(self):
        return self.inner.calls

    def create_response(self, request: dict) -> dict:
        given_input = request["input"]
        question = re.sub(
            r"\n\nCompanies in scope: [^\n]*\.\nForms in scope: [^\n]*\.\Z",
            "",
            given_input,
        )
        planned = plan(question, self.tickers, self.metrics, self.max_calls, self.all_words)
        tool = next(tool for tool in request["tools"] if tool["type"] == "mcp")
        output = standin.run_calls(tool, planned)

        completed = (
            item for item in output
            if item["type"] == "mcp_call" and item["status"] == "completed"
        )
        evidence = "\n".join(
            f"call {number}: {item['name']} {item['arguments']}\n{item['output']}"
            for number, item in enumerate(completed, 1)
        )
        inner_request = request.copy()
        del inner_request["tools"]
        inner_request["input"] = f"{given_input}\n\nEvidence served:\n{evidence or '(none)'}"
        response = self.inner.create_response(inner_request)
        messages = [
            item for item in response["output"]
            if isinstance(item, dict) and item.get("type") == "message"
        ]
        return {"output": [*output, *messages], "usage": response.get("usage")}


_SCOPE_SUFFIX = re.compile(
    r"\n\nCompanies in scope: ([^\n]*)\.\nForms in scope: ([^\n]*)\.\Z"
)
_GRADE_ORDER = {"answers": 0, "part": 1, "related": 2, "unscored": 3}


def _round_evidence(round_state, passages, fact_calls, include_rejected=False):
    need_by_sequence = {row["sequence"]: row["need"] for row in round_state["actions"]}
    for batch in round_state["judged"]:
        need_id = need_by_sequence[batch["sequence"]]
        for grade in batch["grades"]:
            # The code rule distinguishes rejected passages from an empty search.
            if grade["grade"] in {"answers", "part", "related"} or (
                include_rejected and grade["grade"] == "not relevant"
            ) or (
                grade["grade"] == "unscored" and grade["handle"] in batch["forward"]
            ):
                item = passages[batch["sequence"]][grade["handle"]]
                yield need_id, {**item, "grade": grade["grade"], "text": item["text"][:300]}
    for action, result in fact_calls:
        if result["status"] == "completed":
            for item in json.loads(result["output"])["items"]:
                yield action["need"], item


def _enough_estimate(model, question, needs, evidence, round_no, rounds_left, rubric):
    prompt = {
        "question": question,
        "needs": {
            need["id"]: {**{key: value for key, value in need.items() if key != "id"},
                         "evidence": evidence[need["id"]]}
            for need in needs
        },
        "round_no": round_no,
        "rounds_left": rounds_left,
    }
    chars = len(rubric["text"]) + len(canonical(prompt).decode("utf-8"))
    price = _WORKFLOW["prices"].get(model, {}).get("input", "0")
    return chars * Decimal(price) / 3_500_000


def _need_targets(state, need, needs=None):
    tickers = state["scope"]["tickers"]
    needs = state["needs"] if needs is None else needs
    dropped = {row["company"] for row in needs.get("dropped", ()) if row.get("need") == need["id"]}
    return [ticker for ticker in tickers
            if need["company"] in ("each", ticker) and ticker not in dropped]


def _question_needs(needs):
    # Key-figure needs ("standard") are background lookups made for every company,
    # whatever the question; they never decide rounds, the verdict or unmet.
    return [need for need in needs if need.get("standard") is not True]


def _sufficiency_by_company(state, evidence, rounds_left=0, fallback_topic=""):
    rows = []
    for need in _question_needs(state["needs"]["items"]):
        need_id = need["id"]
        if need["kind"] == "passage" and not need["topic"]:
            need = {**need, "topic": fallback_topic}
        for ticker in _need_targets(state, need):
            items = [item for item in evidence[need_id] if item["ticker"] == ticker]
            enough = model_steps.code_enough([need], {need_id: items}, rounds_left=rounds_left)
            rows.extend((ticker, row) for row in enough["needs"])
    return rows


def _apply_rejected_passage_sufficiency(state, enough, evidence, rounds_left):
    if enough["status"] != "scored":
        return set()
    passages = {need["id"]: need for need in state["needs"]["items"] if need["kind"] == "passage"}
    overridden = set()
    for row in enough["needs"]:
        need_id = row["id"]
        need = passages.get(need_id)
        if need is None:
            continue
        for ticker in _need_targets(state, need):
            grades = [item.get("grade") for item in evidence[need_id] if item["ticker"] == ticker]
            if grades and all(grade == "not relevant" for grade in grades):
                break
        else:
            continue
        if row["state"] == "met":
            overridden.add(need_id)
        row["state"] = "not_met"
        if rounds_left and row["next"] is None and need["topic"] is not None:
            query = model_steps.refetch_query(need["topic"])
            if not model_steps._already_searched(query, need_id, evidence):
                row["next"] = {"action": "search", "value": query}
    if enough["verdict"] == "enough" and overridden:
        enough["verdict"] = "gather_more"
        enough["overridden"] = enough["verdict"] != enough["model_verdict"]
    return overridden


def _retry_actions(state, enough, evidence, bounds, company_rows=None):
    needs = {need["id"]: need for need in state["needs"]["items"]}
    retries = {}
    rows = ((None, row) for row in enough["needs"]) if company_rows is None else company_rows
    for ticker, row in rows:
        suggestion = row["next"]
        need_id = row["id"]
        if row["state"] not in {"partly", "not_met"} or suggestion is None or suggestion["action"] == "give_up":
            continue
        need = needs[need_id]
        if need.get("standard") is True:
            enough["dropped"].append(row.copy())
            row["next"] = None
            continue
        tickers = _need_targets(state, need) if ticker is None else [ticker]
        key = (need_id, ticker)
        if key in retries:
            row["next"] = None
            enough["dropped"].append(row.copy())
            continue
        action, value = suggestion["action"], suggestion["value"]
        if action == "other_form" and value in {"10-K", "10-Q"} and value in state["scope"]["forms"]:
            prior_search = next((
                entry["arguments"]["query"] for entry in evidence["actions"]
                if entry["need"] == need_id and entry["tool"] == "search_text"
            ), None)
            if prior_search is not None:
                value = restriction_query(need["topic"] or prior_search, {"form": value}, None)
                action = "search"
        retry = None
        if action == "search" and tickers and not any(
            entry["need"] == need_id and entry["tool"] == "search_text"
            and entry["arguments"]["query"] == value
            for entry in evidence["actions"]
        ):
            retry = {"need": need_id, "tool": "search_text",
                     "arguments": {"query": value, "tickers": tickers,
                                   "k": min(bounds.candidates, 20), "chars": 1200}}
        elif action == "other_period" and tickers and need["kind"] in {"fact", "calculated"}:
            prior = next((
                entry["arguments"] for entry in evidence["actions"]
                if entry["need"] == need_id and entry["tool"] == "get_facts"
                and (ticker is None or ticker in entry["arguments"]["tickers"])
            ), None)
            try:
                period_end = date.fromisoformat(value).isoformat()
            except ValueError:
                period_end = None
            if prior and period_end == value and value != prior.get("period_end"):
                retry = {"need": need_id, "tool": "get_facts",
                         "arguments": {**prior, "tickers": tickers, "period_end": value}}
        if retry is None:
            enough["dropped"].append(row.copy())
            row["next"] = None
        else:
            retries[key] = retry
    return list(retries.values())


def _run_workflow_rounds(state, actions, tool, judge_call, bounds, helpers, question, clock, started):
    evidence = {need["id"]: [] for need in state["needs"]["items"]}
    needs = _question_needs(state["needs"]["items"])
    background = {need["id"] for need in state["needs"]["items"]} - {need["id"] for need in needs}
    fallback_topic = _passage_fallback(question, state["needs"])
    evidence.update(scope=state["scope"], actions=[])
    fact_calls = []
    state.update(_fact_calls=fact_calls, _passages={}, _clock=clock)
    seen = set()
    retried_rejected_need = False
    limit = bounds.rounds
    model = state["settings"]["enough_model"]
    use_model = bool(model and model != "none")
    rubric = _WORKFLOW["rubrics"][state["settings"]["rubrics"]["enough"]]
    set_step = state["_set_step"]
    while True:
        set_step("gather")
        first_fact = len(fact_calls)
        state["seconds"] = clock() - started
        run_round(state, actions, tool, judge_call, bounds)
        round_state = state["rounds"][-1]
        evidence["actions"].extend(round_state["actions"])
        new_handles = set()
        for need_id, item in _round_evidence(
            round_state, state["_passages"], fact_calls[first_fact:], include_rejected=True,
        ):
            evidence[need_id].append(item)
            if need_id in background:
                continue
            if item.get("handle") and (not use_model or item.get("grade") != "not relevant"):
                new_handles.add(item["handle"])

        set_step("enough")
        round_no = round_state["n"]
        rounds_left = max(0, limit - round_no)
        estimate = 0
        if use_model:
            model_evidence = {**{key: value for key, value in evidence.items() if key not in background}, **{
                need["id"]: [item for item in evidence[need["id"]] if item.get("grade") != "not relevant"]
                for need in needs
            }}
            estimate = _enough_estimate(model, question, needs, model_evidence, round_no, rounds_left, rubric)
        cost = Decimal(state["cost_usd"])
        ceiling = Decimal(bounds.cost_usd)
        expired = clock() - started >= bounds.seconds
        if expired or cost + estimate > ceiling:
            _judge_stop(state, bounds, _last_sequence(state), expired)
        company_rows = None
        rejected_needs = set()
        if state["stopped"] == "bounds":
            enough = {"status": "unscored", "needs": [], "verdict": None, "dropped": [],
                      "usage": None, "cost_usd": None, "reason": "bounds"}
        elif use_model and not state.get("_gather_stopped"):
            enough = model_steps.enough(helpers, model, question, needs, model_evidence, round_no, rounds_left, rubric)
            rejected_needs = _apply_rejected_passage_sufficiency(state, enough, evidence, rounds_left)
            cost += Decimal(enough["cost_usd"] or "0")
            state["cost_usd"] = format(cost, "f")
        else:
            company_rows = _sufficiency_by_company(state, evidence, bounds.rounds - round_no, fallback_topic)
            rows = [row for _, row in company_rows]
            verdict = "gather_more" if any(row["state"] in {"partly", "not_met"} for row in rows) else "enough"
            enough = {"status": "code", "needs": rows, "verdict": verdict, "dropped": [], "usage": None}

        enough.setdefault("model_verdict", None)
        enough.setdefault("overridden", False)
        if rounds_left == 0:
            needs_by_id = {need["id"]: need for need in needs}
            rows = company_rows if company_rows is not None else ((None, row) for row in enough["needs"])
            for ticker, row in rows:
                if row["state"] not in {"partly", "not_met"}:
                    continue
                need = needs_by_id[row["id"]]
                ticker = row.get("ticker") or ticker
                if need["company"] != "each":
                    tickers = [need["company"]]
                else:
                    tickers = [ticker] if ticker is not None else state["scope"]["tickers"]
                suggestion = row["next"]
                if suggestion is not None:
                    action, value = suggestion["action"], suggestion["value"]
                    row["would_search"] = {
                        "action": action, "query": value if action == "search" else None,
                        "value": value, "tickers": tickers, "source": "model",
                    }
                elif need["kind"] == "passage":
                    row["would_search"] = {
                        "action": "search", "query": model_steps.refetch_query(need["topic"] or fallback_topic),
                        "value": None, "tickers": tickers, "source": "code",
                    }
                else:
                    row["would_search"] = None
        round_state["enough"] = enough
        set_step("loop")
        verdict = enough["verdict"]
        if state["stopped"] == "bounds":
            break
        if verdict in {"enough", "cannot_answer"}:
            state["stopped"] = verdict
            break
        if state.get("_gather_stopped"):
            state["stopped"] = "cannot_answer"
            break
        if enough["status"] == "unscored":
            state["stopped"] = "enough_unscored"
            break
        if retried_rejected_need and not new_handles - seen:
            state["stopped"] = "nothing_new"
            break
        expired = clock() - started >= bounds.seconds
        if expired or cost >= ceiling:
            _judge_stop(state, bounds, _last_sequence(state), expired)
            break
        if not rounds_left:
            state["stopped"] = "bounds"
            break
        if not new_handles - seen and not rejected_needs:
            state["stopped"] = "nothing_new"
            break
        actions = _retry_actions(state, enough, evidence, bounds, company_rows)
        retried_rejected_need = any(
            action["need"] in rejected_needs and action["tool"] == "search_text" for action in actions
        )
        if not actions or (not new_handles - seen and not retried_rejected_need):
            state["stopped"] = "nothing_new"
            break
        seen.update(new_handles)

    code_states = {
        (row["id"], ticker): row["state"]
        for ticker, row in _sufficiency_by_company(state, evidence, bounds.rounds - round_no, fallback_topic)
    }
    model_states = ({row["id"]: row["state"] for row in enough["needs"]}
                    if enough["status"] == "scored" else {})
    state["unmet"] = [
        {"need": need["id"], "ticker": ticker, "topic": need["topic"], "metric": need["metric"]}
        for need in needs for ticker in _need_targets(state, need)
        if model_states.get(need["id"], code_states[need["id"], ticker]) == "not_met"
    ]
    del state["_fact_calls"], state["_passages"], state["_clock"]
    state.pop("_gather_stopped", None)
    return fact_calls


def _select_calls(state, tool, bounds):
    forwarded = {}
    for round_state in state["rounds"]:
        for batch in round_state["judged"]:
            grades = {row["handle"]: row["grade"] for row in batch["grades"]}
            ranked = forwarded.setdefault(batch["ticker"], [])
            ranked.extend((_GRADE_ORDER[grades[handle]], handle) for handle in batch["forward"])

    results = []
    previous = _last_sequence(state)
    for ticker in state["scope"]["tickers"]:
        ranked = sorted(forwarded.get(ticker, ()), key=lambda row: row[0])
        handles = list(dict.fromkeys(handle for _, handle in ranked))[:min(bounds.per_company, 6)]
        if handles:
            action = {"tool": "select_evidence", "arguments": {"handles": handles}}
            _, result = standin.run_calls(tool, [action])
            _count_tool_result(state, result)
            sequence = _call_sequence(result, previous)
            next_sequence = previous + 1
            if sequence is not None:
                previous = sequence
            payload = json.loads(result["output"]) if result["status"] == "completed" else None
            stop = _result_stop(action["tool"], result, payload)
            if stop is not None:
                _record_stop(state, "select", stop[0], action["tool"], next_sequence, stop[1])
                if stop[0] == "server_stop":
                    break
                results.append((ticker, result))
                continue
            state["selected"].append({"ticker": ticker, "sequence": sequence, "handles": handles})
            results.append((ticker, result))
    return results


class WorkflowProvider:
    def __init__(self, inner, table, helpers, settings):
        self.inner = inner
        self.table = table
        self.helpers = helpers
        self.settings = settings
        self._last_error = None

    @property
    def last_error(self):
        return self._last_error if self._last_error is not None else self.inner.last_error

    @property
    def calls(self):
        return self.inner.calls

    def create_response(self, request):
        self._last_error = None
        step = "resolve"

        def set_step(name):
            nonlocal step
            step = name

        try:
            clock = self.settings.get("clock", time.monotonic)
            started = clock()
            given_input = request["input"]
            suffix = _SCOPE_SUFFIX.search(given_input)
            question = given_input[:suffix.start()] if suffix else given_input
            given, forms = [], list(companies.ALL_FORMS)
            if suffix:
                scope_line = suffix.group(1)
                if not scope_line.startswith("every company in the corpus") and not scope_line.endswith(
                    "(chosen by the workflow from the question)"
                ):
                    given = scope_line.split(", ") if scope_line else []

            state = new_state(question, given, forms)
            settings = state["settings"]
            if "helpers" in self.settings:
                settings["helpers"] = self.settings["helpers"].copy()
            bounds = self.settings.get("bounds", {})
            if not isinstance(bounds, Bounds):
                bounds = replace(Bounds(), **bounds)
            bounds = replace(bounds, candidates=self.settings.get("candidates", bounds.candidates))
            settings["bounds"].update({name: getattr(bounds, name) for name in settings["bounds"]})
            settings["candidates"] = bounds.candidates
            budget = self.settings.get("budget")
            if budget is not None:
                settings["budget"] = dict(budget)
            state["_tool_usage"] = {"calls": 0, "chars": 0}
            for name in ("needs_model", "judge_model", "enough_model"):
                settings[name] = self.settings.get(name, settings[name])

            resolution = companies.resolve(self.table, question)
            period = read_period(question)
            resolution.update(question=question, period=period)
            needs = state["needs"]
            scope = state["scope"]
            effective = companies.effective_scope(resolution, given)
            scope.update(
                tickers=effective["tickers"],
                how={"given": "given", "named_and_given": "given", "named": "resolved"}.get(effective["how"]),
                set_aside=effective["set_aside"],
            )
            step = "needs"
            needs_model = settings["needs_model"]
            metrics = load_metrics(files(__package__).joinpath("resources", "metrics.json"))
            if needs_model and needs_model != "none":
                model_resolution = {
                    **resolution,
                    "companies": [companies.lookup(self.table, ticker) for ticker in scope["tickers"]],
                }
                labels = sorted({company["sub_industry"] for company in self.table.companies
                                 if company["sub_industry"]})
                rubric = _WORKFLOW["rubrics"][settings["rubrics"]["needs"]]
                needs.update(model_steps.needs(
                    self.helpers, needs_model, question, model_resolution, metrics, labels, forms, rubric, self.table,
                ))
                state["cost_usd"] = needs["cost_usd"] or "0"
            tool = next(tool for tool in request["tools"] if tool["type"] == "mcp")
            tickers, how = _gather_scope(scope, needs, resolution, self.table)
            tickers = list(dict.fromkeys(tickers))
            oversized_sector = how == "sector" and len(tickers) > bounds.companies
            # "largest"/"top N" is ranked by revenue in code on either path, even within the bound.
            wanted = resolution.get("largest")
            ranked = bool(tickers) and bool(wanted) and how in ("sector", "proposed")
            if not tickers or oversized_sector or ranked:
                step = "candidates"
                if oversized_sector or ranked:
                    limit = bounds.companies if wanted is True or not wanted else min(wanted, bounds.companies)
                    largest = largest_by_revenue(state, tool, tickers, limit)
                    tickers = [row["ticker"] for row in largest["kept"]]
                    scope.update(tickers=tickers, how="sector_largest", largest=largest, candidates=[])
                else:
                    phrases = (needs.get("proposed") or {}).get("phrases") if needs["status"] == "scored" else []
                    fallback_query = " ".join(word for word in query_words(question) if word not in _STOP_WORDS)
                    tickers = candidate_search(state, tool, tickers, phrases, fallback_query or question, bounds)
                    scope.update(tickers=tickers, how="candidate_search")
                if state["stop"] is not None and budget is not None:
                    state["stop"]["limits"] = {
                        key: budget[key] for key in ("max_tool_calls", "max_result_chars")
                    }
                if not tickers:
                    del state["_tool_usage"]
                    state["stopped"] = "no_companies"
                    state["seconds"] = clock() - started
                    reply = canonical({"not_found": [], "sections": []}).decode("utf-8")
                    message = {"type": "message", "content": [{"type": "output_text", "text": reply}]}
                    return {"output": [message], "usage": None, "workflow": state}
            step = "needs"
            if needs["status"] != "scored":
                needs["items"] = model_steps.code_needs(
                    question, tickers[:bounds.companies], metrics, resolution=resolution,
                )
            in_scope = set(tickers[:bounds.companies])
            if in_scope:
                restriction = read_latest(question)
                standard_count = 0
                for metric in KEY_METRICS:
                    covered = {need["company"] for need in needs["items"] if need["metric"] == metric}
                    if "each" in covered or in_scope <= covered:
                        continue
                    standard_count += 1
                    need = {
                        "id": f"k{standard_count}",
                        "kind": model_steps._metric_kind(metrics[metric]),
                        "company": "each",
                        "topic": None,
                        "metric": metric,
                        "period": period,
                        "standard": True,
                    }
                    if restriction is not None:
                        need["restriction"] = restriction.copy()
                    needs["items"].append(need)
            step = "gather"
            gather_state = {**state, "settings": {**settings, "filings": self.settings.get("filings")}}
            actions = gather_actions(gather_state, needs, resolution, self.table, bounds)

            def judge_call(ticker, topic, passages):
                company = {"ticker": ticker, "name": companies.lookup(self.table, ticker)["name"]}
                rubric = _WORKFLOW["rubrics"][settings["rubrics"]["judge"]]
                return model_steps.judge(self.helpers, settings["judge_model"], question, company, topic, passages, rubric)

            state["_set_step"] = set_step
            state["settings"] = gather_state["settings"]
            fact_calls = _run_workflow_rounds(
                state, actions, tool, judge_call, bounds, self.helpers, question, clock, started,
            )
            state["settings"] = settings
            del state["_set_step"]
            step = "select"
            evidence = [([ticker], result) for ticker, result in _select_calls(state, tool, bounds)]
            del state["_tool_usage"]
            if not any(
                action["tool"] in {"search_text", "get_facts"}
                for round_state in state["rounds"]
                for action in round_state["actions"]
            ):
                state["stopped"] = "no_search"
                state["stop"] = {
                    "step": "gather", "cause": "no_search", "tool": None, "sequence": None,
                    "calls": 0, "chars": 0,
                    "limits": {
                        key: budget[key] for key in ("max_tool_calls", "max_result_chars")
                    } if budget is not None else {},
                    "detail": "No search was run, so no answer was asked for.",
                    "answer_sent": False,
                }
                state["seconds"] = clock() - started
                reply = canonical({"not_found": [], "sections": []}).decode("utf-8")
                message = {"type": "message", "content": [{"type": "output_text", "text": reply}]}
                return {"output": [message], "usage": None, "workflow": state}
            evidence.extend((action["arguments"]["tickers"], result) for action, result in fact_calls)
            step = "answer"
            names = {ticker: companies.lookup(self.table, ticker).get("name", ticker) for ticker in scope["tickers"]}
            if suffix and not given:
                chosen = ", ".join(f"{ticker} ({name})" for ticker, name in names.items())
                chosen = f"{chosen} (chosen by the workflow from the question)" if chosen else "every company in the corpus"
                given_input = f"{question}\n\nCompanies in scope: {chosen}.\nForms in scope: {', '.join(forms)}."
            blocks = [given_input]
            for ticker, name in names.items():
                calls = [result for owners, result in evidence if ticker in owners and result["status"] == "completed"]
                blocks.append("\n".join([
                    f"Evidence for {name} ({ticker}):",
                    *(f"call {number}: {item['name']} {item['arguments']}\n{item['output']}"
                      for number, item in enumerate(calls, 1)),
                ]))
            missing = [f"{row['ticker']}: {row['topic'] or row['metric']}" for row in state["unmet"]]
            blocks.append("\n".join([
                "Not found in the filings searched (say so; do not fill these):", *(missing or ["(none)"]),
            ]))

            inner_request = request.copy()
            del inner_request["tools"]
            inner_request["input"] = "\n\n".join(blocks)
            state["seconds"] = clock() - started
            if state["stop"] is not None:
                state["stop"]["answer_sent"] = True
            step = None  # The answering provider reports its own transport errors.
            response = self.inner.create_response(inner_request)
            step = "answer"
            messages = [
                item for item in response["output"]
                if isinstance(item, dict) and item.get("type") == "message"
            ]
            return {"output": [*(result for _, result in evidence), *messages],
                    "usage": response.get("usage"), "workflow": state}
        except Exception as error:
            if step is not None:
                self._last_error = f"workflow {step}: {type(error).__name__}: {error}"[:300]
            raise
