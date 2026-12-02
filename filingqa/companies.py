import hashlib
import json
import re
from contextlib import closing
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from filingqa.store import open_store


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


def load(store_path=None, companies_path=None, aliases_path=None) -> Table:
    companies_path = _RESOURCES / "companies.json" if companies_path is None else Path(companies_path)
    aliases_path = _RESOURCES / "company_aliases.json" if aliases_path is None else Path(aliases_path)
    catalog, companies_raw = _read_resource(companies_path)
    aliases, aliases_raw = _read_resource(aliases_path)
    companies = tuple(catalog["companies"])
    tickers = {ticker for company in companies for ticker in company["tickers"]}
    for target in aliases["names"].values():
        if not isinstance(target, str) or target not in tickers:
            raise ValueError(f"{aliases_path}: alias target {target!r} is not a catalog ticker")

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
