import re
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from dataclasses import dataclass
from datetime import date
from inspect import signature
from pathlib import Path

from . import canonical, facts, index, search
from . import companies as company_lookup


@dataclass(frozen=True)
class Scope:
    tickers: tuple[str, ...]
    forms: tuple[str, ...]


@dataclass(frozen=True)
class SearchSettings:
    mode: str = "all"
    collapse: str = "none"
    keep: str = "latest"
    drop_names: bool = False
    read_period: bool = False
    depth: int = 100
    period_window: int = 50
    near_share: float = 0.6
    rrf_k: int = 10
    index: object = None
    embedder: object = None


class ToolError(Exception):
    code: str
    message: str

    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        message = re.sub(r"[\ud800-\udfff]", "\ufffd", message)
        if len(message) > 200:
            message = message[:199] + "…"
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _echo(value: str) -> str:
    return value if len(value) <= 60 else value[:60] + "…"


def validate(tool: str, arguments: object, names: bool = False) -> dict:
    shape = None
    if tool == "get_facts":
        required = {"tickers", "metric", "span"}
        optional = {"period_end"}
        if names:
            shape = ('Arguments must be {"tickers": list of tickers or company names, '
                     '"metric": a metric name, "span": "year" or "quarter", "period_end": optional YYYY-MM-DD}.')
    elif tool == "search_text":
        required = {"query", "tickers"}
        optional = {"k"}
        if names:
            required = {"query"}
            optional = {"tickers", "k", "chars"}
            shape = ('Arguments must be {"query": 1 to 200 characters, '
                     '"tickers": optional list of tickers or company names}.')
    elif names and tool == "select_evidence":
        required = {"handles"}
        optional = set()
        shape = 'Arguments must be {"handles": 1 to 6 strings}.'
    else:
        raise ToolError("unknown_tool", f"Unknown tool {_echo(tool)}")

    def bad_arguments(message: str) -> ToolError:
        return ToolError("bad_arguments", shape if shape is not None else message)

    if not isinstance(arguments, dict):
        raise bad_arguments("Arguments must be a dict")
    if not required <= arguments.keys() <= required | optional:
        raise bad_arguments(f"Missing or unexpected arguments for {tool}")

    if tool == "select_evidence":
        selected = arguments["handles"]
        if (not isinstance(selected, list) or not 1 <= len(selected) <= 6
                or not all(isinstance(handle, str) for handle in selected)):
            raise bad_arguments("handles must be a list of 1 to 6 strings")
        return dict(arguments)

    if "tickers" in arguments:
        tickers = arguments["tickers"]
        if (not isinstance(tickers, list) or not 1 <= len(tickers) <= 20
                or not all(isinstance(ticker, str) for ticker in tickers)):
            raise bad_arguments("tickers must be a list of 1 to 20 strings")
        if names:
            if any(not 1 <= len(ticker) <= 100 for ticker in tickers):
                raise bad_arguments("Each ticker must be 1 to 100 characters")
        elif any(re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker) is None for ticker in tickers):
            raise bad_arguments("Each ticker must match [A-Z][A-Z0-9.-]{0,11}")

    if tool == "get_facts":
        metric = arguments["metric"]
        if not isinstance(metric, str) or len(metric) > 64:
            raise bad_arguments("metric must be a string of at most 64 characters")
        span = arguments["span"]
        if not isinstance(span, str) or span not in ("year", "quarter"):
            raise bad_arguments("span must be year or quarter")
        period_end = arguments.get("period_end")
        if period_end is not None:
            message = "period_end must be a real date in YYYY-MM-DD format or None"
            if not isinstance(period_end, str):
                raise bad_arguments(message)
            try:
                parsed = date.fromisoformat(period_end)
            except ValueError:
                raise bad_arguments(message) from None
            if parsed.isoformat() != period_end:
                raise bad_arguments(message)
        return {**arguments, "period_end": period_end}

    query = arguments["query"]
    if not isinstance(query, str) or not 1 <= len(query) <= 200:
        raise bad_arguments("query must be a string of 1 to 200 characters")
    k = arguments.get("k", 5)
    max_k = 20 if names else 10
    if not isinstance(k, int) or isinstance(k, bool) or not 1 <= k <= max_k:
        raise bad_arguments(f"k must be an integer from 1 to {max_k}")
    if names:
        chars = arguments.get("chars", 300)
        if not isinstance(chars, int) or isinstance(chars, bool) or not 300 <= chars <= 1200:
            raise bad_arguments("chars must be an integer from 300 to 1200")
        return {**arguments, "k": k, "chars": chars}
    return {**arguments, "k": k}


def _resolve_tickers(table, inputs):
    tickers = []
    notes = []
    for text in inputs:
        match = company_lookup.lookup(table, text)
        if match["status"] == "unknown":
            nearest = ", ".join(
                f'{_echo(item["ticker"])} ({_echo(item["name"])})' for item in match["nearest"]
            ) or "none."
            raise ToolError("unknown_company",
                            f'No company in the corpus matches "{_echo(text)}". Nearest: {nearest}')
        ticker, name = match["ticker"], match["name"]
        if match["status"] == "not_in_corpus":
            raise ToolError("not_in_corpus", f"{_echo(name)} ({_echo(ticker)}) is not in the corpus.")
        tickers.append(ticker)
        if text != ticker:
            notes.append(f"{text} was read as {ticker} ({name}).")
    return tickers, notes


class _QueryEmbedder:
    def __init__(self, embedder, spent=None):
        self._spent = spent
        self.name = embedder.name
        self.dims = embedder.dims
        self.usage = {"calls": 0, "tokens": 0}
        self._embedder = embedder
        self.cache = False
        self.text = None
        self._cached_text = None
        self._cached_vectors = None

    def embed(self, texts, kind):
        text, = texts
        if self.text is not None:
            text = self.text
        if self.cache and text == self._cached_text:
            return self._cached_vectors

        embed = self._embedder.embed
        calls = self.usage["calls"]
        start = monotonic()
        try:
            try:
                signature(embed).bind([text], kind, usage=self.usage)
            except TypeError:
                vectors = embed([text], kind)
            else:
                vectors = embed([text], kind, usage=self.usage)
        finally:
            if self._spent is not None:
                self._spent[0] += monotonic() - start
        if self.usage["calls"] == calls:
            self.usage["calls"] += 1
            self.usage["tokens"] = None
        if self.cache:
            self._cached_text = text
            self._cached_vectors = vectors
        return vectors


class _TimedEmbedder:
    """Adds each embedding call's time to ``spent`` so the store deadline can exclude it."""

    def __init__(self, embedder, spent):
        self._embedder = embedder
        self._spent = spent

    def __getattr__(self, name):
        return getattr(self._embedder, name)

    def embed(self, texts, kind):
        start = monotonic()
        try:
            return self._embedder.embed(texts, kind)
        finally:
            self._spent[0] += monotonic() - start


def _quota_search(db, query, tickers, forms, requested_k, options):
    if tickers is not None:
        tickers = list(dict.fromkeys(tickers))
    count = len(tickers or ())
    split = 2 <= count <= 5
    limit = max(2, 10 // count) if split else (8 if count == 1 else 10)
    k = limit if requested_k is None else min(requested_k, limit)
    embedder = options.get("embedder")
    if isinstance(embedder, _QueryEmbedder):
        embedder.cache = True
        if split and options.get("drop_names"):
            # Company-specific name filtering still applies to the lexical search.
            embedder.text = search._without_name_words(query, search.name_words(db, tickers))
    groups = ([ticker] for ticker in tickers) if split else (tickers,)
    return [
        item
        for group in groups
        for item in search.search_text(db, query, group, forms, k=k, **options)
    ]


_stage_seconds = ContextVar("_stage_seconds", default=None)


@contextmanager
def stage_timings():
    """Yield a dict that a search served inside the block fills with its stage seconds.

    The keys are ``embed`` (query embedding), ``index`` (index scan) and ``store``
    (the rest of the search). They stay out of the result, so equal calls still
    give equal results; other tools and failed calls leave the dict empty.
    """
    stages = {}
    token = _stage_seconds.set(stages)
    try:
        yield stages
    finally:
        _stage_seconds.reset(token)


def call(db, scope: Scope, tool: str, arguments: dict, call_id: str,
         max_items: int = 10, max_chars: int = 6000, max_seconds: float = 5.0,
         settings: SearchSettings | None = None, companies=None, quota: bool = False,
         served: frozenset[str] = frozenset()) -> dict:
    too_small = "The empty payload exceeds max_chars"
    try:
        validated = validate(tool, arguments, names=companies is not None)
        if tool == "select_evidence":
            raise ToolError("unknown_tool", f"Unknown tool {tool}")
        empty = {"items": [], "left_out": None}
        empty_exceeds_cap = len(payload(call_id, tool, empty).decode("utf-8")) > max_chars
        deadline_error = (
            ("too_small", too_small) if empty_exceeds_cap
            else ("timeout", "The tool query deadline expired")
        )
        if max_seconds <= 0:
            raise ToolError(*deadline_error)

        # The deadline covers index and store work only; the query embedding has
        # its own bound, so its time is taken back out of the clock.
        started = monotonic()
        deadline = started + max_seconds
        embed_spent = [0.0]
        stages = None
        db.set_progress_handler(lambda: monotonic() - embed_spent[0] >= deadline, 1000)
        notes = []
        query_embedder = None
        if companies is None:
            tickers = validated["tickers"]
            placeholders = ", ".join("?" for _ in tickers)
            known = {ticker for (ticker,) in db.execute(
                f"SELECT DISTINCT ticker FROM filing WHERE ticker IN ({placeholders})", tickers
            )}
            for ticker in tickers:
                if ticker not in known:
                    raise ToolError("unknown_ticker", f"No filing for ticker {_echo(ticker)}")
        elif "tickers" in validated:
            tickers, notes = _resolve_tickers(companies, validated["tickers"])
        else:
            tickers = scope.tickers or None

        if companies is None or scope.tickers:
            for ticker in tickers:
                if ticker not in scope.tickers:
                    raise ToolError("out_of_scope", f"Ticker {_echo(ticker)} is outside the scope")

        if tool == "get_facts":
            metric = validated["metric"]
            try:
                items = facts.get_facts(db, tickers, metric, validated["span"],
                                        validated["period_end"], scope.forms)
            except ValueError as error:
                metrics_path = Path(__file__).with_name("resources") / "metrics.json"
                available = list(facts.load_metrics(metrics_path))
                raise ToolError("unknown_metric", f"Unknown metric {_echo(metric)}",
                                details={"available": available}) from error
        else:
            query = validated["query"]
            options = {}
            if settings is not None:
                options = {
                    "mode": settings.mode,
                    "collapse": settings.collapse,
                    "keep": settings.keep,
                    "drop_names": settings.drop_names,
                    "period": search.read_period(query) if settings.read_period and tickers is not None else None,
                    "depth": settings.depth,
                    "period_window": settings.period_window,
                    "near_share": settings.near_share,
                    "rrf_k": settings.rrf_k,
                    "index": settings.index,
                    "embedder": settings.embedder,
                }
                if settings.embedder is not None:
                    options["embedder"] = _TimedEmbedder(settings.embedder, embed_spent)
                if settings.mode in ("vector", "hybrid") and callable(getattr(settings.embedder, "embed", None)):
                    query_embedder = _QueryEmbedder(settings.embedder, embed_spent)
                    options["embedder"] = query_embedder
            if companies is not None:
                options["snippet_chars"] = validated["chars"]
            with index.scan_timer() as index_spent:
                if quota:
                    items = _quota_search(db, query, tickers, scope.forms, arguments.get("k"), options)
                else:
                    items = search.search_text(db, query, tickers, scope.forms, k=validated["k"], **options)
            # Store time is what remains of the call once the embedding and index scan are taken out.
            embed_seconds, index_seconds = embed_spent[0], index_spent[0]
            stages = {
                "embed": embed_seconds,
                "index": index_seconds,
                "store": max(0.0, monotonic() - started - embed_seconds - index_seconds),
            }
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
            raise
        raise ToolError(*deadline_error) from error
    finally:
        db.set_progress_handler(None, 0)

    # Earlier query-dependent errors take precedence when the queries finish.
    if empty_exceeds_cap:
        raise ToolError("too_small", too_small)

    # Evidence this question was already given is dropped before the trims,
    # so its place goes to items the model has not seen (design L3, TL15).
    if served:
        fresh = [item for item in items
                 if not (item.get("kind") == "evidence" and item.get("handle") in served)]
        repeats = len(items) - len(fresh)
        if repeats:
            items = fresh
            notes = [*notes, "1 item already served to this question was left out."
                     if repeats == 1 else
                     f"{repeats} items already served to this question were left out."]

    kept = items[:max(0, max_items)]
    while True:
        omitted = len(items) - len(kept)
        left_out = {"items": omitted, "how": "Narrow the request."} if omitted else None
        result = {"items": kept, "left_out": left_out}
        if notes:
            result["note"] = notes
        if len(payload(call_id, tool, result).decode("utf-8")) <= max_chars:
            sink = _stage_seconds.get()
            if sink is not None and stages is not None:
                sink.update(stages)
            if query_embedder is not None and query_embedder.usage["calls"]:
                name = query_embedder.name
                result["embedding"] = {
                    "provider": "voyage" if name.startswith("voyage") else "openai",
                    "model": name,
                    **query_embedder.usage,
                }
            return result
        if not kept:
            raise ToolError("too_small", too_small)
        kept.pop()


def payload(call_id: str, tool: str, result: dict) -> bytes:
    envelope = {
        "v": 1,
        "call_id": call_id,
        "tool": tool,
        "items": result["items"],
        "left_out": result["left_out"],
    }
    note = result.get("note")
    if note:
        envelope["note"] = note
    return canonical(envelope)


def handles(result: dict) -> list[str]:
    return [item["handle"] for item in result["items"] if item["kind"] == "evidence"]
