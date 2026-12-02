import hashlib
import json
import re
from contextlib import closing
from dataclasses import dataclass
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
