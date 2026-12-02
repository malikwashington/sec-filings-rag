import json
import re
from dataclasses import dataclass
from datetime import date
from importlib.resources import files

from . import companies, standin
from .search import query_words, read_period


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

_DEFAULTS = json.loads(
    files(__package__).joinpath("resources", "workflow.json").read_text(encoding="utf-8")
)["defaults"]


@dataclass(frozen=True)
class Bounds:
    rounds: int = _DEFAULTS["bounds"]["rounds"]
    companies: int = _DEFAULTS["bounds"]["companies"]
    candidates: int = _DEFAULTS["candidates"]
    per_company: int = _DEFAULTS["per_company"]
    cost_usd: str = _DEFAULTS["bounds"]["cost_usd"]
    seconds: int = _DEFAULTS["bounds"]["seconds"]
    needs_calls: int = 1

    @property
    def passages(self) -> int:
        return self.companies * self.candidates * self.rounds

    @property
    def judge_calls(self) -> int:
        return self.companies * self.rounds

    @property
    def enough_calls(self) -> int:
        return self.rounds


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


def _gather_scope(scope, needs, resolution, table):
    if scope["how"] == "candidate_search":
        return [row["ticker"] for row in scope["candidates"]], "candidate_search"
    if scope["tickers"]:
        return scope["tickers"], scope["how"] or "given"
    if resolution["companies"]:
        return [company["ticker"] for company in resolution["companies"]], "resolved"

    proposal = needs.get("proposed") or {}
    proposed = [companies.lookup(table, name) for name in proposal.get("companies", ())]
    tickers = [company["ticker"] for company in proposed if company["status"] == "found"]
    if tickers:
        return tickers, "proposed"
    if resolution["sectors"]:
        return [ticker for sector in resolution["sectors"] for ticker in sector["tickers"]], "sector"

    labels = set(proposal.get("sectors", ()))
    tickers = []
    for company in table.companies:
        if company["sub_industry"] in labels:
            ticker = next((ticker for ticker in company["tickers"] if ticker in table.stored), None)
            if ticker:
                tickers.append(ticker)
    return sorted(tickers), "sector" if tickers else None


def gather_actions(state, needs, resolution, table, bounds) -> list:
    """Plan retrieval using the question carried with the resolution.

    After a candidate action, the caller stores candidate_scope(items, None)
    in scope.candidates and calls again to plan the per-company retrieval.
    """
    scope = state["scope"]
    tickers, how = _gather_scope(scope, needs, resolution, table)
    tickers = list(dict.fromkeys(tickers))
    limit = min(bounds.companies, 8)
    question = resolution.get("question", "")
    proposal = needs.get("proposed") or {}
    phrases = proposal.get("phrases") or []
    fallback_query = " ".join(word for word in query_words(question) if word not in _STOP_WORDS)
    query = (phrases[0] if phrases else fallback_query or question)[:200]

    if how != "candidate_search" and (not tickers or (how == "sector" and len(tickers) > 8)):
        scope.update(tickers=[], how="candidate_search", candidates=[])
        if not query:
            return []
        arguments = {"query": query, "k": 40 if tickers else 50, "chars": 300}
        if tickers:
            arguments["tickers"] = tickers
        return [{"need": None, "tool": "search_text", "arguments": arguments}]

    tickers = tickers[:limit]
    scope.update(tickers=tickers, how=how)
    default_period = resolution.get("period") or read_period(question) or proposal.get("period")
    actions = []
    for need in needs["items"]:
        company = need["company"]
        targets = tickers if company == "each" else [company] if company in tickers else []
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
            tool = "get_facts"
            arguments = {"metric": need["metric"], "span": span}
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
                try:
                    arguments["period_end"] = date.fromisoformat(period).isoformat()
                except ValueError:
                    pass
        actions.extend(
            {"need": need["id"], "tool": tool, "arguments": {**arguments, "tickers": [ticker]}}
            for ticker in targets
        )
    return actions


def plan(question, tickers, metrics, max_calls=8, all_words=False) -> list[dict]:
    if not tickers or max_calls < 1:
        return []

    folded = question.casefold()
    span = "quarter" if _QUARTER.search(folded) else "year"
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

    calls = []
    for metric, positions in matches:
        if positions & longest_positions:
            calls.extend(
                {"tool": "get_facts", "arguments": {"tickers": [ticker], "metric": metric, "span": span}}
                for ticker in tickers
            )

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
