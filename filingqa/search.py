import re
from calendar import monthrange
from datetime import date, timedelta
from hashlib import sha256


_WORD_PATTERN = re.compile(r"[^\W_]+")
_COMPANY_FORM_WORDS = frozenset(
    "inc corp corporation co company companies the of and group holdings holding "
    "ltd plc llc lp sa nv de new ny com".split()
)
_PERIOD_YEAR = re.compile(r"\b(?:fy)?(?P<year>20[0-3][0-9])\b", re.IGNORECASE)
_FILING_PERIOD = re.compile(
    r"(?:FY(?P<fiscal_year>20[0-3][0-9])(?:-Q(?P<fiscal_quarter>[1-4]))?"
    r"|(?P<from>from-)?(?P<month_year>20[0-3][0-9])-(?P<month>0[1-9]|1[0-2])"
    r"|(?P<year>20[0-3][0-9])(?:-(?:Q(?P<quarter>[1-4])|(?P<part>early|mid|late)))?)"
)
_FISCAL_MARKER = re.compile(r"\b(?:fiscal|fy)\b[^.?,;]{0,30}\Z", re.IGNORECASE)
_PERIOD_MONTHS = {
    month: f"{number:02d}"
    for number, month in enumerate(
        "january february march april may june july august september october november december".split(),
        start=1,
    )
}
_MONTH_BEFORE_YEAR = re.compile(
    r"\b(" + "|".join(_PERIOD_MONTHS) + r")\s+(?:[0-9]{1,2},\s+)?\Z", re.IGNORECASE
)
_MONTH_END = re.compile(r"\b(?:ended|ending|end\s+of|as\s+of)\s+(?:the\s+)?\Z", re.IGNORECASE)
_MONTH_QUARTER = re.compile(r"\s+quarter\b", re.IGNORECASE)
_QUARTER_MARKERS = tuple(
    re.compile(
        rf"\b(?:q{number}|(?:{ordinal}|{numeric})\s+quarter)\b[^.?,;]{{0,20}}\Z",
        re.IGNORECASE,
    )
    for number, (ordinal, numeric) in enumerate(
        (("first", "1st"), ("second", "2nd"), ("third", "3rd"), ("fourth", "4th")),
        start=1,
    )
)
_FIRST_THREE_MONTHS = re.compile(r"\bfirst\s+three\s+months\b[^.?,;]{0,12}\Z", re.IGNORECASE)
_YEAR_PARTS = tuple(
    (part, re.compile(rf"\b(?:{synonyms})(?:\s*-\s*|\s+)\Z", re.IGNORECASE))
    for part, synonyms in (
        ("early", r"early|start\s+of|spring|winter"),
        ("mid", "mid|summer"),
        ("late", r"late|end\s+of|autumn|fall"),
    )
)


def text_key(text: str) -> str:
    normalized = " ".join(text.split()).casefold()
    return "K-" + sha256(normalized.encode("utf-8")).hexdigest()[:16]


def cut_passages(text: str, max_chars: int = 1500) -> list[tuple[int, int]]:
    if text and max_chars < 1:
        raise ValueError("max_chars must be positive")

    passages = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            first_end = end - max_chars // 5
            for candidate in range(end, first_end - 1, -1):
                if text[candidate - 1] in ".?!" and text[candidate].isspace():
                    end = candidate
                    break
        passages.append((start, end))
        start = end
    return passages


def build_passages(db, max_chars: int = 1500) -> int:
    made = 0
    db.execute("SAVEPOINT build_passages")
    try:
        db.execute("DELETE FROM passage_fts")
        db.execute("DELETE FROM passage")
        blocks = db.execute(
            "SELECT accession, ordinal, text FROM block "
            "WHERE kind = 'prose' AND text <> '' ORDER BY accession, ordinal"
        )
        for accession, block, text in blocks:
            for start, end in cut_passages(text, max_chars):
                identity = f"{accession}|{block}|{start}|{end}".encode("utf-8")
                passage_id = "P-" + sha256(identity).hexdigest()[:16]
                passage_text = text[start:end]
                db.execute(
                    "INSERT INTO passage (passage_id, accession, block, start, end, text_key) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (passage_id, accession, block, start, end, text_key(passage_text)),
                )
                db.execute(
                    "INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)",
                    (passage_id, passage_text),
                )
                made += 1
    except BaseException:
        db.execute("ROLLBACK TO build_passages")
        raise
    finally:
        db.execute("RELEASE build_passages")
    return made


def query_words(query) -> list[str]:
    return list(dict.fromkeys(word.lower() for word in _WORD_PATTERN.findall(query)))


def name_words(db, tickers) -> frozenset[str]:
    if not tickers:
        return frozenset()

    words = set()
    for ticker in tickers:
        parts = [part.lower() for part in _WORD_PATTERN.findall(ticker)]
        words.update(parts)
        if parts:
            words.add("".join(parts))

    if db.execute("PRAGMA table_info(company)").fetchone() is None:
        return frozenset(words)

    placeholders = ", ".join("?" for _ in tickers)
    for (name,) in db.execute(
        f"SELECT name FROM company WHERE ticker COLLATE BINARY IN ({placeholders})", tickers
    ):
        name = re.sub(r"/[A-Za-z]{2}/?\s*\Z", "", name)
        parts = [part.lower() for part in _WORD_PATTERN.findall(name)]
        parts = [part for part in parts if part not in _COMPANY_FORM_WORDS]
        for start in range(len(parts)):
            for end in range(start + 1, len(parts) + 1):
                words.add("".join(parts[start:end]))

    return frozenset(words)


def read_period(text: str) -> str | None:
    first_year = None
    previous_end = 0
    for match in _PERIOD_YEAR.finditer(text):
        year = match["year"]
        before = text[previous_end:match.start("year")]
        # F77 gives a month priority when it qualifies the first year.
        if first_year is None:
            month = _MONTH_BEFORE_YEAR.search(before)
            if month:
                date = f"{year}-{_PERIOD_MONTHS[month[1].lower()]}"
                if _MONTH_END.search(before[:month.start()]) or _MONTH_QUARTER.match(text, match.end()):
                    return date
                return f"from-{date}"

        fiscal = _FISCAL_MARKER.search(before) is not None
        if fiscal or first_year is None:
            period = f"FY{year}" if fiscal else year
            for number, marker in enumerate(_QUARTER_MARKERS, start=1):
                if marker.search(before):
                    period += f"-Q{number}"
                    break
            else:
                if _FIRST_THREE_MONTHS.search(before):
                    period += "-Q1"
                elif not fiscal:
                    for part, marker in _YEAR_PARTS:
                        if marker.search(before):
                            period += f"-{part}"
                            break
            if fiscal:
                return period
            first_year = period
        previous_end = match.end()
    return first_year


def _fiscal_period_ranges(db, ticker, year, quarter):
    ends = [
        date.fromisoformat(end)
        for (end,) in db.execute(
            "SELECT DISTINCT period_end FROM filing "
            "WHERE ticker = ? AND form = '10-K' AND is_amendment = 0 "
            "AND period_end IS NOT NULL ORDER BY period_end",
            (ticker,),
        )
    ]
    candidates = [
        end for end in ends
        if end.year == year or (end.year == year + 1 and end.month <= 2)
    ]
    if not candidates:
        month = ends[-1].month if ends else 12
        candidates = [date(year, month, 28)]
        if month <= 2:
            candidates.append(date(year + 1, month, 28))

    if quarter is None:
        return [(end - timedelta(days=290), end + timedelta(days=20)) for end in candidates]
    offset = timedelta(days=round(91.3 * (4 - int(quarter))))
    margin = timedelta(days=20)
    return [(end - offset - margin, end - offset + margin) for end in candidates]


def period_filings(db, ticker: str, period: str) -> list[str]:
    match = _FILING_PERIOD.fullmatch(period) if isinstance(period, str) else None
    if match is None:
        raise ValueError(f"bad period: {period}")

    column = "period_end"
    if match["fiscal_year"]:
        ranges = _fiscal_period_ranges(db, ticker, int(match["fiscal_year"]), match["fiscal_quarter"])
    elif match["from"]:
        column = "filed"
        start = date(int(match["month_year"]), int(match["month"]), 1)
        ranges = [(start, start + timedelta(days=400))]
    elif match["month"] or match["quarter"]:
        if match["month"]:
            year = int(match["month_year"])
            first_month = last_month = int(match["month"])
        else:
            year = int(match["year"])
            last_month = 3 * int(match["quarter"])
            first_month = last_month - 2
        start = date(year, first_month, 1)
        end = date(year, last_month, monthrange(year, last_month)[1])
        margin = timedelta(days=7)
        ranges = [(start - margin, end + margin)]
    else:
        column = "filed"
        year = int(match["year"])
        part = match["part"]
        if part == "early":
            ranges = [(date(year, 1, 1), date(year, 7, 31))]
        elif part == "mid":
            ranges = [(date(year, 4, 1), date(year, 12, 31))]
        else:
            start = date(year, 7 if part == "late" else 1, 1)
            ranges = [(start, date(year + 1, 3, 31))]

    conditions = " OR ".join(f"{column} BETWEEN ? AND ?" for _ in ranges)
    bounds = [bound.isoformat() for interval in ranges for bound in interval]
    return [
        accession for (accession,) in db.execute(
            f"SELECT accession FROM filing WHERE ticker = ? AND ({conditions}) "
            "ORDER BY filed, accession",
            (ticker, *bounds),
        )
    ]


def _match_passages(db, words, tickers, forms, k, operator):
    if not words:
        return []

    match = f" {operator} ".join(f'"{word}"' for word in words)
    conditions = ["passage_fts MATCH ?"]
    params = [match]
    for column, values in (("ticker", tickers), ("form", forms)):
        if values is None:
            continue
        if not values:
            return []
        placeholders = ", ".join("?" for _ in values)
        conditions.append(f"f.{column} IN ({placeholders})")
        params.extend(values)

    return db.execute(
        f"""
        SELECT p.passage_id, p.accession, p.block, p.start, p.end,
               passage_fts.text, f.ticker, f.form, f.filed
        FROM passage_fts
        JOIN passage AS p ON p.passage_id = passage_fts.passage_id
        JOIN filing AS f ON f.accession = p.accession
        WHERE {" AND ".join(conditions)}
        ORDER BY passage_fts.rank, p.accession, p.block, p.start
        LIMIT ?
        """,
        (*params, k),
    ).fetchall()


def search_text(
    db, query: str, tickers, forms, k: int = 5, snippet_chars: int = 300, mode="all",
    drop_names=False, period=None, period_window=50, depth=100,
) -> list[dict]:
    if mode not in ("all", "any"):
        raise ValueError(f"unknown mode: {mode}")
    if period is not None and (
        not isinstance(period, str) or _FILING_PERIOD.fullmatch(period) is None
    ):
        raise ValueError(f"bad period: {period}")
    for name, value in (("period_window", period_window), ("depth", depth)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"bad {name}: {value}")

    words = query_words(query)
    if not words:
        return []
    if drop_names:
        names = name_words(db, tickers)
        words = [word for word in words if word not in names] or words

    operator = "AND" if mode == "all" else "OR"
    limit = k if period is None else max(k, depth)
    candidates = _match_passages(db, words, tickers, forms, limit, operator)
    if period is not None and candidates:
        scoped_tickers = tickers
        if scoped_tickers is None:
            scoped_tickers = [ticker for (ticker,) in db.execute("SELECT DISTINCT ticker FROM filing")]
        preferred = {
            accession
            for ticker in scoped_tickers
            for accession in period_filings(db, ticker, period)
        }
        candidates[:period_window] = sorted(
            candidates[:period_window], key=lambda passage: passage[1] not in preferred
        )
        candidates = candidates[:k]

    pattern = re.compile("|".join(re.escape(word) for word in words), re.IGNORECASE)
    items = []
    for passage_id, accession, block, start, end, text, ticker, form, filed in candidates:
        match = pattern.search(text)
        offset = match.start() if match else 0
        while offset > 0 and text[offset - 1].isalnum():
            offset -= 1
        snippet_start = start + offset
        snippet_end = min(snippet_start + snippet_chars, end)
        items.append({
            "kind": "evidence",
            "handle": f"S-{accession}/{block}@{snippet_start}-{snippet_end}",
            "text": text[offset:offset + snippet_end - snippet_start],
            "ticker": ticker,
            "accession": accession,
            "form": form,
            "filed": filed,
            "passage_id": passage_id,
        })
    return items
