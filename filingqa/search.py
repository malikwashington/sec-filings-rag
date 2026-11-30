from hashlib import sha256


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
        blocks = db.execute(
            "SELECT accession, ordinal, text FROM block "
            "WHERE kind = 'prose' AND text <> '' ORDER BY accession, ordinal"
        )
        for accession, block, text in blocks:
            for start, end in cut_passages(text, max_chars):
                identity = f"{accession}|{block}|{start}|{end}".encode("utf-8")
                passage_id = "P-" + sha256(identity).hexdigest()[:16]
                db.execute(
                    "INSERT INTO passage (passage_id, accession, block, start, end) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (passage_id, accession, block, start, end),
                )
                db.execute(
                    "INSERT INTO passage_fts (passage_id, text) VALUES (?, ?)",
                    (passage_id, text[start:end]),
                )
                made += 1
    except BaseException:
        db.execute("ROLLBACK TO build_passages")
        raise
    finally:
        db.execute("RELEASE build_passages")
    return made
