import hashlib
import json
import re
from contextlib import closing
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from filingqa.store import open_store


ALL_FORMS = ("10-K", "10-Q")

_RESOURCES = Path(__file__).resolve().parent / "resources"


def normalise(text) -> str:
    text = text.casefold().replace("&", " and ").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


@dataclass(frozen=True)
class Table:
    companies: tuple[dict, ...]
    aliases: dict
    stored: frozenset[str]
    sha256: str


def _read_resource(path: Path) -> tuple[dict, bytes]:
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{path}: {error}") from error
    version = data.get("v") if isinstance(data, dict) else None
    if type(version) is not int or version != 1:
        raise ValueError(f"{path}: expected version 1")
    return data, raw


def _tickers(companies) -> set:
    return {ticker for company in companies for ticker in company["tickers"]}


def load(store_path=None, companies_path=None, aliases_path=None) -> Table:
    companies_path = _RESOURCES / "companies.json" if companies_path is None else Path(companies_path)
    aliases_path = _RESOURCES / "company_aliases.json" if aliases_path is None else Path(aliases_path)
    catalog, companies_raw = _read_resource(companies_path)
    aliases, aliases_raw = _read_resource(aliases_path)
    companies = tuple(catalog["companies"])
    tickers = _tickers(companies)
    # A table built for part of the catalog lacks some alias targets. Such an alias is
    # dropped when the full table in resources holds its target; a target in neither
    # table is a typo and still refused.
    full_path = _RESOURCES / "companies.json"
    partial = companies_path.resolve() != full_path.resolve()
    full_tickers = None
    names = {}
    for alias, target in aliases["names"].items():
        if isinstance(target, str) and target in tickers:
            names[alias] = target
            continue
        if partial and isinstance(target, str):
            if full_tickers is None:
                full_tickers = _tickers(_read_resource(full_path)[0]["companies"])
            if target in full_tickers:
                continue
        raise ValueError(f"{aliases_path}: alias target {target!r} is not a catalog ticker")
    aliases = {**aliases, "names": names}

    stored = frozenset()
    if store_path is not None:
        with closing(open_store(Path(store_path))) as db:
            stored = frozenset(ticker for ticker, in db.execute("SELECT DISTINCT ticker FROM filing"))

    sha256 = hashlib.sha256(companies_raw + b"\0" + aliases_raw + b"\0").hexdigest()
    return Table(companies, aliases, stored, sha256)


def _stored_ticker(company, stored):
    return next((ticker for ticker in company["tickers"] if ticker in stored), None)


def _lookup_result(company, ticker, how, stored):
    return {
        "status": "found" if ticker in stored else "not_in_corpus",
        "ticker": ticker,
        "name": company["name"],
        "how": how,
    }


def lookup(table, text) -> dict:
    ticker = text.strip().upper()
    name = normalise(text)
    by_ticker = {}
    for company in table.companies:
        for symbol in company["tickers"]:
            by_ticker.setdefault(symbol, company)

    if ticker in table.stored and ticker in by_ticker:
        return _lookup_result(by_ticker[ticker], ticker, "ticker", table.stored)

    names = table.aliases["names"]
    for alias, target in names.items():
        if name == normalise(alias):
            company = by_ticker[target]
            symbol = target if target in table.stored else _stored_ticker(company, table.stored) or target
            return _lookup_result(company, symbol, "alias", table.stored)

    if ticker in by_ticker:
        company = by_ticker[ticker]
        symbol = _stored_ticker(company, table.stored)
        return _lookup_result(company, symbol or ticker, "share class" if symbol else "ticker", table.stored)

    for company in table.companies:
        if ticker in company["ticker_aliases"]:
            symbol = _stored_ticker(company, table.stored) or company["tickers"][0]
            return _lookup_result(company, symbol, "share class", table.stored)

    for field, how in (("names", "name"), ("former_names", "former name")):
        for company in table.companies:
            if name in company[field] or (field == "names" and name == normalise(company["name"])):
                symbol = _stored_ticker(company, table.stored) or company["tickers"][0]
                return _lookup_result(company, symbol, how, table.stored)

    nearest = {}
    for company in table.companies:
        symbol = _stored_ticker(company, table.stored)
        if symbol is None:
            continue
        spellings = [
            normalise(company["name"]),
            *company["names"],
            *company["former_names"],
            *(value.lower() for value in company["ticker_aliases"]),
            *(normalise(alias) for alias, target in names.items() if target in company["tickers"]),
        ]
        score = max(SequenceMatcher(None, name, spelling).ratio() for spelling in spellings)
        if score >= 0.6 and (symbol not in nearest or score > nearest[symbol][0]):
            nearest[symbol] = (score, company["name"])

    ranked = sorted(nearest, key=lambda symbol: (-nearest[symbol][0], symbol))
    return {
        "status": "unknown",
        "nearest": [{"ticker": symbol, "name": nearest[symbol][1]} for symbol in ranked[:3]],
    }


def _question_words(question, strip_possessives):
    possessives = set()
    if strip_possessives:
        possessives = {
            match.end() - 1 for match in re.finditer(r"(?<=\w)['’][sS](?!\w)", question)
        }

    # Case folding and ampersands can expand a character. Keep the source offsets.
    parts = []
    offsets = []
    for index, char in enumerate(question):
        if index in possessives:
            offsets[-1] = (offsets[-1][0], index + 1)
            continue
        if char in "'’":
            continue
        part = " and " if char == "&" else char.casefold()
        parts.append(part)
        offsets.extend([(index, index + 1)] * len(part))

    return [
        (match.group(), offsets[match.start()][0], offsets[match.end() - 1][1])
        for match in re.finditer(r"[a-z0-9]+", "".join(parts))
    ]


def _phrase_spans(question, phrases):
    lengths = sorted({len(phrase.split()) for phrase in phrases if phrase})
    for strip_possessives in (False, True):
        words = _question_words(question, strip_possessives)
        for index, (_, start, _) in enumerate(words):
            for length in lengths:
                end_index = index + length
                if end_index > len(words):
                    break
                phrase = " ".join(word for word, _, _ in words[index:end_index])
                if phrase in phrases:
                    yield start, words[end_index - 1][2], phrase


def _resolve_sectors(table, question):
    phrases = {normalise(phrase): tuple(labels) for phrase, labels in table.aliases["sectors"].items()}
    members = {}
    for company in table.companies:
        label = company["sub_industry"]
        if not label:
            continue
        ticker = _stored_ticker(company, table.stored)
        tickers = members.setdefault(label, set())
        if ticker:
            tickers.add(ticker)
        phrase = normalise(label)
        alternate = phrase[:-1] if phrase.endswith("s") else phrase + "s"
        for spelling in (phrase, alternate):
            labels = phrases.setdefault(spelling, ())
            if label not in labels:
                phrases[spelling] = (*labels, label)

    results = []
    seen = set()
    end_of_span = 0
    spans = sorted(_phrase_spans(question, phrases), key=lambda span: (span[0], -span[1]))
    for start, end, phrase in spans:
        if start < end_of_span:
            continue
        end_of_span = end
        for label in phrases[phrase]:
            if label not in seen:
                seen.add(label)
                results.append({
                    "label": label,
                    "text": question[start:end][:60],
                    "tickers": sorted(members.get(label, ()))[:20],
                })
    return results


_COUNT_WORDS = {
    word: count
    for count, word in enumerate(
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split(),
        start=1,
    )
}
for tens, word in ((20, "twenty"), (30, "thirty"), (40, "forty")):
    for unit, value in tuple(_COUNT_WORDS.items())[:9]:
        _COUNT_WORDS[f"{word} {unit}"] = tens + value
    _COUNT_WORDS[word] = tens
_COUNT_WORDS["fifty"] = 50

_SCALE_WORD = "hundred|thousand|million|billion|trillion"
_NUMBER_WORD = (
    "zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
    "fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|"
    f"fifty|sixty|seventy|eighty|ninety|{_SCALE_WORD}"
)
_COUNT = (
    rf"(?>[0-9]+(?:,[0-9]+)*(?:\.[0-9]+)?(?:[\s-]+(?:{_SCALE_WORD})\b)*)"
    rf"|(?>(?:{_NUMBER_WORD})\b(?:[\s-]+(?:and\s+)?(?:{_NUMBER_WORD})\b)*)"
)
_COUNT_BEFORE = re.compile(rf"\b(?<!\w[-./])(?<![\d,.])({_COUNT})[\s-]+\Z", re.IGNORECASE)
_COUNT_AFTER = re.compile(rf"[\s-]+({_COUNT})\b(?![-./]\w)", re.IGNORECASE)
_RANKING = re.compile(r"\b(?:largest|biggest|top)\b", re.IGNORECASE)


def _ranking_count(question, ranking):
    adjacent = (
        _COUNT_AFTER.match(question, ranking.end()),
        _COUNT_BEFORE.search(question, 0, ranking.start()),
    )
    for match in adjacent:
        if match is None:
            continue
        count = match[1].lower()
        if count[0].isdigit():
            if len(count) == 4 and count.isdecimal():
                continue
            digits = count.replace(",", "").lstrip("0")
            if digits.isdecimal() and len(digits) <= 2 and int(digits) <= 50:
                return int(digits)
            return True
        return _COUNT_WORDS.get(re.sub(r"[\s-]+", " ", count), True)
    return True


def resolve(table, question) -> dict:
    by_ticker = {}
    ticker_spellings = set()
    names = {}
    for company in table.companies:
        ticker = _stored_ticker(company, table.stored) or company["tickers"][0]
        for spelling in company["tickers"]:
            by_ticker.setdefault(spelling, company)
        ticker_spellings.update(company["tickers"])
        ticker_spellings.update(company["ticker_aliases"])
        for name in company["former_names"]:
            names.setdefault(name, (company, ticker, "former name"))
        for name in (*company["names"], normalise(company["name"])):
            previous = names.get(name)
            if previous is None or previous[2] == "former name":
                names[name] = (company, ticker, "name")

    for alias, target in table.aliases["names"].items():
        company = by_ticker[target]
        ticker = target if target in table.stored else _stored_ticker(company, table.stored) or target
        names[normalise(alias)] = (company, ticker, "alias")

    hits = []
    occupied = set()
    ticker_spellings.difference_update(table.aliases["ticker_words"])
    for match in re.finditer(r"(?<!\w)[A-Z][A-Z0-9]*(?:[.-][A-Z])?(?!\w)", question):
        ticker = match.group()
        if len(ticker) >= 2 and ticker in ticker_spellings:
            start, end = match.span()
            hits.append((start, end, lookup(table, ticker)))
            occupied.update(range(start, end))

    common_words = set(table.aliases["common_words"])
    spans = sorted(_phrase_spans(question, names), key=lambda span: (-len(span[2]), span[0], -span[1]))
    for start, end, phrase in spans:
        if phrase in common_words and not question[start].isupper():
            continue
        positions = range(start, end)
        if not occupied.isdisjoint(positions):
            continue
        company, ticker, how = names[phrase]
        hits.append((start, end, _lookup_result(company, ticker, how, table.stored)))
        occupied.update(positions)

    companies = []
    not_in_corpus = []
    seen = set()
    for start, end, hit in sorted(hits, key=lambda item: item[0]):
        ticker = hit["ticker"]
        symbols = by_ticker[ticker]["tickers"]
        if not seen.isdisjoint(symbols):
            continue
        seen.update(symbols)
        item = {"ticker": ticker, "name": hit["name"]}
        if hit["status"] == "found":
            item["how"] = hit["how"]
            companies.append(item)
        else:
            not_in_corpus.append(item)
        item["text"] = question[start:end][:60]
        if len(companies) + len(not_in_corpus) == 12:
            break

    resolution = {
        "v": 1,
        "companies": companies,
        "sectors": [] if hits else _resolve_sectors(table, question),
        "not_in_corpus": not_in_corpus,
        "table_sha256": table.sha256,
    }
    if not hits and (ranking := _RANKING.search(question)):
        resolution["largest"] = _ranking_count(question, ranking)
    return resolution


def effective_scope(resolution, given_tickers) -> dict:
    named = {}
    if resolution is not None and "error" not in resolution:
        named = dict.fromkeys(company["ticker"] for company in resolution["companies"])
    given = dict.fromkeys(given_tickers or ())

    if not given:
        return {"tickers": list(named), "how": "named" if named else "open", "set_aside": []}
    if not named:
        return {"tickers": list(given), "how": "given", "set_aside": []}
    if not named.keys().isdisjoint(given):
        return {"tickers": list(named | given), "how": "named_and_given", "set_aside": []}
    return {"tickers": list(named), "how": "named", "set_aside": list(given)}


def _company_item(table, company, ticker, how):
    return {
        "kind": "company",
        "ticker": ticker,
        "name": company["name"],
        "how": how,
        "sector": company["sector"],
        "sub_industry": company["sub_industry"],
        "in_corpus": ticker in table.stored,
    }


def find(table, text, limit=8) -> list:
    if limit <= 0:
        return []

    result = lookup(table, text)
    companies = {
        (ticker, company["name"]): company
        for company in reversed(table.companies)
        for ticker in company["tickers"]
    }
    if result["status"] in ("found", "not_in_corpus"):
        ticker = result["ticker"]
        return [_company_item(table, companies[ticker, result["name"]], ticker, result["how"])]

    phrase = normalise(text)
    labels = {
        label
        for alias, targets in table.aliases["sectors"].items()
        if normalise(alias) == phrase
        for label in targets
    }
    matches = {}
    for company in table.companies:
        sector = company["sector"]
        sub_industry = company["sub_industry"]
        if (
            (sector and normalise(sector) == phrase)
            or (sub_industry and normalise(sub_industry) == phrase)
            or sub_industry in labels
        ):
            ticker = _stored_ticker(company, table.stored) or company["tickers"][0]
            matches.setdefault(ticker, company)

    if matches:
        ranked = sorted(matches, key=lambda ticker: (ticker not in table.stored, ticker))
        return [_company_item(table, matches[ticker], ticker, "sector") for ticker in ranked[:limit]]

    return [
        _company_item(table, companies[hit["ticker"], hit["name"]], hit["ticker"], "nearest")
        for hit in result["nearest"][:limit]
    ]


def spelling_names(table, resolution) -> dict:
    known = {
        word
        for alias in table.aliases["names"]
        for word in re.findall(r"[a-z]{6,}", normalise(alias))
    }
    words_by_ticker = {}
    for company in table.companies:
        words = {
            word
            for name in (company["name"], *company["names"], *company["former_names"])
            for word in re.findall(r"[a-z]{6,}", normalise(name))
        }
        known.update(words)
        for ticker in company["tickers"]:
            words_by_ticker.setdefault(ticker, words)

    resolved_tickers = {item["ticker"] for item in (resolution or {}).get("companies", ())}
    scope = {ticker: sorted(words_by_ticker[ticker]) for ticker in sorted(resolved_tickers & words_by_ticker.keys())}
    return {"scope": scope, "known": sorted(known)}
