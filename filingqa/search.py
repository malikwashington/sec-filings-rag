import re
from hashlib import sha256


_WORD_PATTERN = re.compile(r"[^\W_]+")
_COMPANY_FORM_WORDS = frozenset(
    "inc corp corporation co company companies the of and group holdings holding "
    "ltd plc llc lp sa nv de new ny com".split()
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
    drop_names=False,
) -> list[dict]:
    if mode not in ("all", "any"):
        raise ValueError(f"unknown mode: {mode}")

    words = query_words(query)
    if not words:
        return []
    if drop_names:
        names = name_words(db, tickers)
        words = [word for word in words if word not in names] or words

    operator = "AND" if mode == "all" else "OR"
    pattern = re.compile("|".join(re.escape(word) for word in words), re.IGNORECASE)
    items = []
    for passage_id, accession, block, start, end, text, ticker, form, filed in _match_passages(
        db, words, tickers, forms, k, operator
    ):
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
