import hashlib
import json
from collections import Counter
from contextlib import ExitStack, closing
from importlib.resources import files
from itertools import combinations
from math import prod
from pathlib import Path

from . import index as vector_index
from . import search, store


STOPWORDS = frozenset("""
a an and are as at be been both by can did do does each for from has have how i if in into is it
its just me more most my of on or our over per s say says so than that the their them there these
they this those to up us was we were what when where which who why will with would you your about
above across after also among any between during either ever every give given had he her his she
him list show tell much many
according company companies describe describes described disclose discloses filing filings flag
flags main mention mentions report reports reported latest recent recently changed change compare
compared differ different last year years quarter quarters since today
""".split())


VARIANTS = {
    "keyword": {},
    "collapse": {"collapse": "exact"},
    "collapse-near": {"collapse": "near"},
    "names": {"drop_names": True},
    "period": {"period": True},
    "keyword+": {"collapse": "exact", "drop_names": True, "period": True},
    "keyword+near": {"collapse": "near", "drop_names": True, "period": True},
    "vector": {"mode": "vector"},
    "vector+": {"mode": "vector", "collapse": "exact", "drop_names": True, "period": True},
    "hybrid": {"mode": "hybrid"},
    "hybrid+": {"mode": "hybrid", "collapse": "exact", "drop_names": True, "period": True},
    "hybrid+near": {"mode": "hybrid", "collapse": "near", "drop_names": True, "period": True},
}


def keywords(question: str) -> list[str]:
    return [
        word for word in search.query_words(question)
        if word not in STOPWORDS and not word.isdigit()
    ]


def resolve(db, ticker: str, aliases: dict[str, str]) -> str | None:
    lookup = "SELECT 1 FROM filing WHERE ticker COLLATE BINARY = ? LIMIT 1"
    if db.execute(lookup, (ticker,)).fetchone() is not None:
        return ticker

    alias = aliases.get(ticker)
    if alias is not None and db.execute(lookup, (alias,)).fetchone() is not None:
        return alias
    return None


def expected_filings(db, ticker: str, period: str) -> list[str] | None:
    if period != "latest":
        return None

    rows = db.execute(
        """WITH annual AS (
            SELECT accession, filed
            FROM filing
            WHERE ticker = :ticker AND form = '10-K' AND is_amendment = 0
            ORDER BY filed DESC, accession DESC
            LIMIT 1
        )
        SELECT accession, filed FROM annual
        UNION ALL
        SELECT filing.accession, filing.filed
        FROM filing
        JOIN annual ON filing.filed > annual.filed
        WHERE filing.ticker = :ticker AND filing.form = '10-Q' AND filing.is_amendment = 0
        ORDER BY filed, accession""",
        {"ticker": ticker},
    )
    return [accession for accession, _ in rows] or None


def score_question(db, question: dict, ks=(5, 10), aliases=None) -> dict:
    row = {key: question[key] for key in ("id", "category", "period")}
    if row["category"] == "control":
        return dict(row, status="skipped", skip_reason="control")
    if not question["companies"]:
        return dict(row, status="skipped", skip_reason="no_company")

    aliases = {} if aliases is None else aliases
    resolved = []
    missing = []
    for ticker in question["companies"]:
        store_ticker = resolve(db, ticker, aliases)
        if store_ticker is None:
            missing.append(ticker)
        else:
            resolved.append((ticker, store_ticker))
    if not resolved:
        return dict(row, status="skipped", skip_reason="company_not_in_store")

    words = keywords(question["question"])
    query = " ".join(words)
    limit = max(ks)
    all_results = search.search_text(db, query, tickers=None, forms=None, k=limit, mode="all")
    any_results = search.search_text(db, query, tickers=None, forms=None, k=limit, mode="any")
    fields = ("accession", "form", "filed", "passage_id")
    unscoped = [
        {"rank": rank, "ticker": item["ticker"], **{field: item[field] for field in fields}}
        for rank, item in enumerate(any_results, start=1)
    ]

    counts = dict(db.execute(
        """SELECT filing.ticker, COUNT(*)
        FROM passage JOIN filing USING (accession)
        GROUP BY filing.ticker"""
    ))
    total = sum(counts.values())
    store_tickers = [store_ticker for _, store_ticker in resolved]
    shares = [counts.get(ticker, 0) / total if total else 0.0 for ticker in store_tickers]

    companies = []
    for ticker, store_ticker in resolved:
        expected = expected_filings(db, store_ticker, row["period"])
        scoped = search.search_text(db, query, tickers=[store_ticker], forms=None, k=limit, mode="any")
        results = [
            {"rank": rank, **{field: item[field] for field in fields}}
            for rank, item in enumerate(scoped, start=1)
        ]
        filing_hit = filing_chance = None
        if expected is not None:
            expected_accessions = set(expected)
            passage_counts = db.execute(
                """SELECT passage.accession, COUNT(*)
                FROM passage JOIN filing USING (accession)
                WHERE filing.ticker = ?
                GROUP BY passage.accession""",
                (store_ticker,),
            )
            expected_count = sum(
                count for accession, count in passage_counts if accession in expected_accessions
            )
            company_count = counts.get(store_ticker, 0)
            share = expected_count / company_count if company_count else 0.0
            filing_hit = {
                str(k): any(item["accession"] in expected_accessions for item in results[:k])
                for k in ks
            }
            filing_chance = {str(k): 1 - (1 - share) ** k for k in ks}
        companies.append({
            "ticker": ticker,
            "store_ticker": store_ticker,
            "expected_filings": expected,
            "results": results,
            "filing_hit": filing_hit,
            "filing_chance": filing_chance,
        })

    filing_hit = filing_chance = None
    if all(company["expected_filings"] is not None for company in companies):
        filing_hit = {str(k): all(company["filing_hit"][str(k)] for company in companies) for k in ks}
        filing_chance = {str(k): prod(company["filing_chance"][str(k)] for company in companies) for k in ks}

    return dict(
        row,
        status="scored",
        skip_reason=None,
        words=words,
        query=query,
        all_words_results=len(all_results),
        missing=missing,
        unscoped=unscoped,
        company_hit={
            str(k): set(store_tickers).issubset(item["ticker"] for item in unscoped[:k])
            for k in ks
        },
        company_chance={str(k): prod(1 - (1 - share) ** k for share in shares) for k in ks},
        companies=companies,
        filing_hit=filing_hit,
        filing_chance=filing_chance,
    )


def score_case(db, case: dict, ks=(5, 10), aliases=None) -> dict:
    question = case["question"]
    query = " ".join(keywords(question))
    limit = max(ks)
    aliases = {} if aliases is None else aliases
    pairs = []
    for ticker, phrases in case["expect"].items():
        store_ticker = resolve(db, ticker, aliases)
        first_rank = chance = None
        if store_ticker is not None:
            results = search.search_text(
                db, query, tickers=[store_ticker], forms=None, k=limit, mode="any"
            )
            passages = db.execute(
                """SELECT passage.passage_id, block.text, passage.start, passage.end
                FROM passage
                JOIN filing ON filing.accession = passage.accession
                JOIN block ON block.accession = passage.accession AND block.ordinal = passage.block
                WHERE filing.ticker = ?""",
                (store_ticker,),
            )
            folded_phrases = [phrase.casefold() for phrase in phrases]
            matching = set()
            total = 0
            for passage_id, text, start, end in passages:
                total += 1
                passage_text = text[start:end].casefold()
                if any(phrase in passage_text for phrase in folded_phrases):
                    matching.add(passage_id)
            share = len(matching) / total if total else 0.0
            chance = {str(k): 1 - (1 - share) ** k for k in ks}
            first_rank = next(
                (rank for rank, item in enumerate(results, start=1) if item["passage_id"] in matching),
                None,
            )
        pairs.append({
            "ticker": ticker,
            "store_ticker": store_ticker,
            "hit": {str(k): first_rank is not None and first_rank <= k for k in ks},
            "chance": chance,
            "first_rank": first_rank,
        })

    return {
        "question": question,
        "pairs": pairs,
        "hit": {str(k): all(pair["hit"][str(k)] for pair in pairs) for k in ks},
    }


def score_gold(db, entry: dict, ks=(5, 10), aliases=None, options=None,
               index=None, embedder=None) -> dict:
    search_options = {"mode": "any"}
    if options is not None:
        unknown = options.keys() - {"mode", "drop_names", "collapse", "period"}
        if unknown:
            raise ValueError(f"unknown option: {min(unknown)}")
        mode = options.get("mode", "any")
        search_options.update(
            mode=mode,
            drop_names=options.get("drop_names", False),
            collapse=options.get("collapse", "none"),
        )

    use_vectors = search_options["mode"] in ("vector", "hybrid")
    if use_vectors:
        if index is None:
            raise ValueError("variant needs an index")
        if embedder is None:
            raise ValueError("an index needs an embedder")

    intervals = entry["gold"]
    if not intervals:
        raise ValueError(f"no gold interval: {entry['id']}")

    aliases = {} if aliases is None else aliases
    tickers = []
    for ticker in entry["tickers"]:
        store_ticker = resolve(db, ticker, aliases)
        if store_ticker is not None:
            tickers.append(store_ticker)

    question = entry["question"]
    query = " ".join(keywords(question))
    if options is not None:
        period = search.read_period(question)
        search_options["period"] = period if options.get("period") else None
    if use_vectors:
        search_options.update(index=index, embedder=embedder, vector_query=question)
    results = search.search_text(db, query, tickers=tickers, forms=None, k=max(ks), **search_options)
    # The evidence handle carries snippet offsets. Use the stored passage bounds.
    passages = [
        db.execute(
            "SELECT accession, block, start, end FROM passage WHERE passage_id = ?",
            (item["passage_id"],),
        ).fetchone()
        for item in results
    ]

    found = {}
    for k in ks:
        top_passages = passages[:k]
        found[str(k)] = sum(
            any(
                accession == interval["accession"]
                and block == interval["block"]
                and max(start, interval["start"]) < min(end, interval["end"])
                for accession, block, start, end in top_passages
            )
            for interval in intervals
        )
    row = {
        "id": entry["id"],
        "gold": len(intervals),
        "found": found,
        "hit": {k: count >= 1 for k, count in found.items()},
    }
    if options is not None:
        primary = next(
            (interval for interval in intervals if interval.get("match") == "primary"),
            intervals[0],
        )
        row["period"] = period
        row["results"] = [
            {"rank": rank, "passage_id": item["passage_id"],
             "accession": item["accession"], "filed": item["filed"]}
            for rank, item in enumerate(results, start=1)
        ]
        row["primary_filing_hit"] = {
            str(k): any(item["accession"] == primary["accession"] for item in results[:k])
            for k in ks
        }
    return row


def repetition(db, results, k=5) -> dict:
    top_results = results[:k]
    if not top_results:
        return {"distinct": 0, "repeat": False, "near": False}

    keyed = any(column[1] == "text_key" for column in db.execute("PRAGMA table_info(passage)"))
    key_column = "passage.text_key" if keyed else "NULL"
    lookup = f"""
        SELECT passage.accession, block.text, passage.start, passage.end, {key_column}
        FROM passage
        JOIN block ON block.accession = passage.accession AND block.ordinal = passage.block
        WHERE passage.passage_id = ?
    """
    passages = []
    for result in top_results:
        row = db.execute(lookup, (result["passage_id"],)).fetchone()
        if row is None:
            continue
        accession, block_text, start, end, key = row
        text = block_text[start:end]
        if key is None:
            key = search.text_key(text)
        passages.append((accession, key, text))

    distinct = len({key for _, key, _ in passages})
    near = False
    for (accession, key, text), (other_accession, other_key, other_text) in combinations(passages, 2):
        if accession == other_accession:
            continue
        if key == other_key:
            return {"distinct": distinct, "repeat": True, "near": True}
        near = near or search.shingle_share(text, other_text) >= 0.6
    return {"distinct": distinct, "repeat": False, "near": near}


def summarise(rows: list[dict], ks=(5, 10)) -> dict:
    keys = tuple(str(k) for k in ks)

    def measures(eligible, hit_key, chance_key):
        count = len(eligible)
        result = {}
        for key in keys:
            hits = sum(row[hit_key][key] for row in eligible)
            result[key] = {
                "hits": hits,
                "of": count,
                "rate": hits / count if count else None,
                "chance": sum(row[chance_key][key] for row in eligible) / count if count else None,
            }
        return result

    def summary(group):
        scored = [row for row in group if row["status"] == "scored"]
        skipped = Counter(row["skip_reason"] for row in group if row["status"] == "skipped")
        filing_rows = [row for row in scored if row["filing_hit"] is not None]
        count = len(scored)
        return {
            "questions": len(group),
            "skipped": dict(skipped),
            "scored": count,
            "nonempty_all": {"hits": sum(row["all_words_results"] > 0 for row in scored), "of": count},
            "nonempty_any": {"hits": sum(bool(row["unscoped"]) for row in scored), "of": count},
            "company": measures(scored, "company_hit", "company_chance"),
            "filing": measures(filing_rows, "filing_hit", "filing_chance"),
        }

    categories = {}
    for row in rows:
        categories.setdefault(row["category"], []).append(row)
    return {
        "total": summary(rows),
        "by_category": {category: summary(group) for category, group in categories.items()},
    }


def _read_questions(raw: bytes) -> list[dict]:
    try:
        questions = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("bad questions file") from error

    text_keys = ("id", "category", "question", "period")
    if not isinstance(questions, list) or any(
        not isinstance(question, dict)
        or any(not isinstance(question.get(key), str) for key in text_keys)
        or not isinstance(question.get("companies"), list)
        or any(not isinstance(ticker, str) for ticker in question["companies"])
        for question in questions
    ):
        raise ValueError("bad questions file")
    return questions


def _hit_measure(rows, key, hit_field="hit"):
    count = len(rows)
    hits = sum(row[hit_field][key] for row in rows)
    return {"hits": hits, "of": count, "rate": hits / count if count else None}


def _run_cases(db, cases, ks, aliases):
    rows = [score_case(db, case, ks=ks, aliases=aliases) for case in cases]
    pairs = [pair for row in rows for pair in row["pairs"]]
    pair_chances = [pair["chance"] for pair in pairs if pair["chance"] is not None]
    return {
        "rows": rows,
        "pairs": {
            key: dict(
                _hit_measure(pairs, key),
                chance=sum(chance[key] for chance in pair_chances) / len(pair_chances)
                if pair_chances else None,
            )
            for key in map(str, ks)
        },
        "cases": {key: dict(_hit_measure(rows, key), chance=None) for key in map(str, ks)},
    }


def _gold_measures(scored, ks):
    def measures(group):
        passages = set()
        rows = []
        for entry, row in group:
            passage_id = entry.get("passage_id")
            passages.add(entry["id"] if passage_id is None else passage_id)
            rows.append(row)
        return {key: dict(_hit_measure(rows, key), passages=len(passages)) for key in map(str, ks)}

    def grouped_measures(field):
        groups = {}
        for entry, row in scored:
            value = entry.get(field)
            if value is not None:
                groups.setdefault(value, []).append((entry, row))
        return {value: measures(group) for value, group in groups.items()}

    return {
        "rows": [row for _, row in scored],
        "entries": measures(scored),
        "by_style": grouped_measures("style"),
        "by_topic": grouped_measures("topic"),
    }


def _run_gold(db, entries, ks, aliases):
    scored = [
        (entry, score_gold(db, entry, ks=ks, aliases=aliases))
        for entry in entries if entry["gold"]
    ]
    return dict(_gold_measures(scored, ks), gold_no_answer=len(entries) - len(scored))


def _run_variant(db, entries, ks, aliases, options, index, embedder):
    scored = [
        (entry, score_gold(db, entry, ks=ks, aliases=aliases, options=options,
                           index=index, embedder=embedder))
        for entry in entries if entry["gold"]
    ]
    repeat_k = min(5, max(ks))
    measured = []
    period_rows = {}
    for entry, row in scored:
        style = entry.get("style")
        if style == "paraphrase":
            measured.append(repetition(db, row["results"], k=repeat_k))
        if style is not None and row["period"] is not None:
            period_rows.setdefault(style, []).append(row)

    return {
        "options": options.copy(),
        "gold": _gold_measures(scored, ks),
        "repetition": {
            "style": "paraphrase",
            "k": repeat_k,
            "lists": len(measured),
            "with_repeat": sum(item["repeat"] for item in measured),
            "with_near": sum(item["near"] for item in measured),
            "mean_distinct": sum(item["distinct"] for item in measured) / len(measured)
            if measured else None,
        },
        "period": {
            style: {
                "of": len(rows),
                "gold": {key: _hit_measure(rows, key) for key in map(str, ks)},
                "primary_filing": {
                    key: _hit_measure(rows, key, "primary_filing_hit") for key in map(str, ks)
                },
            }
            for style, rows in period_rows.items()
        },
    }


def run(
    store_path: Path,
    questions_path: Path,
    cases_path: Path | None = None,
    gold_path: Path | None = None,
    aliases_path: Path | None = None,
    ks=(5, 10),
    variants=None,
    index_path=None,
    embedder=None,
) -> dict:
    variant_names = dict.fromkeys(variants or ())
    for name in variant_names:
        if name not in VARIANTS:
            raise ValueError(f"unknown variant: {name}")
    if variant_names and gold_path is None:
        raise ValueError("variants need a gold file")
    if index_path is None:
        for name in variant_names:
            if VARIANTS[name].get("mode") in ("vector", "hybrid"):
                raise ValueError(f"variant {name} needs an index")
        embedder = None
    elif embedder is None:
        raise ValueError("an index needs an embedder")

    ks = tuple(ks)
    store_sha256 = store.fingerprint(store_path)
    questions_raw = questions_path.read_bytes()
    cases_raw = cases_path.read_bytes() if cases_path is not None else None
    gold_raw = gold_path.read_bytes() if gold_path is not None else None
    alias_file = aliases_path
    if alias_file is None:
        alias_file = files("filingqa").joinpath("resources", "ticker_aliases.json")
    aliases = json.loads(alias_file.read_bytes())
    questions = _read_questions(questions_raw)
    cases = json.loads(cases_raw)["cases"] if cases_raw is not None else None
    gold = json.loads(gold_raw) if gold_raw is not None else None

    index_metadata = {}
    with ExitStack() as resources:
        index = None
        if index_path is not None:
            embedder_name = embedder.name
            index = resources.enter_context(
                closing(vector_index.open_index(index_path, store_sha256, embedder_name))
            )
            index_metadata = {"index_sha256": index.sha256, "embedder": embedder_name}
        db = resources.enter_context(closing(store.open_store(store_path)))
        rows = [score_question(db, question, ks=ks, aliases=aliases) for question in questions]
        case_result = _run_cases(db, cases, ks, aliases) if cases is not None else None
        gold_result = _run_gold(db, gold, ks, aliases) if gold is not None else None
        variant_results = {
            name: _run_variant(db, gold, ks, aliases, VARIANTS[name], index, embedder)
            for name in variant_names
        }

    result = {
        "scorer_version": 1,
        "mode": "any",
        "ks": list(ks),
        "store_sha256": store_sha256,
        "questions_sha256": hashlib.sha256(questions_raw).hexdigest(),
        "cases_sha256": hashlib.sha256(cases_raw).hexdigest() if cases_raw is not None else None,
        "gold_sha256": hashlib.sha256(gold_raw).hexdigest() if gold_raw is not None else None,
        "questions": rows,
        "summary": summarise(rows, ks),
        "cases": case_result,
        "gold": gold_result,
    }
    if variant_results:
        result["variants"] = variant_results
    result.update(index_metadata)
    return result
