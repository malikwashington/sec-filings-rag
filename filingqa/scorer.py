from collections import Counter
from math import prod

from . import search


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


def score_gold(db, entry: dict, ks=(5, 10), aliases=None) -> dict:
    intervals = entry["gold"]
    if not intervals:
        raise ValueError(f"no gold interval: {entry['id']}")

    aliases = {} if aliases is None else aliases
    tickers = []
    for ticker in entry["tickers"]:
        store_ticker = resolve(db, ticker, aliases)
        if store_ticker is not None:
            tickers.append(store_ticker)

    query = " ".join(keywords(entry["question"]))
    results = search.search_text(db, query, tickers=tickers, forms=None, k=max(ks), mode="any")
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
    return {
        "id": entry["id"],
        "gold": len(intervals),
        "found": found,
        "hit": {k: count >= 1 for k, count in found.items()},
    }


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
