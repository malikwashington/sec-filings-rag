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
