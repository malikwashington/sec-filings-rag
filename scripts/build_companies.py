"""Build the company table from the catalog and the SEC submissions files.

    build_companies.py --catalog data/catalog.sqlite --submissions data/raw/sec_submissions
        [--full] [--out FILE] [--aliases FILE]

Only a build run with --full may write the tracked filingqa/resources/companies.json.
Without it the build is taken to cover part of the catalog and goes to
data/companies.json unless --out names another file; give that file to the tools with
--companies.

Every target of company_aliases.json is checked before anything is written. A full build
must hold each target. A partial build may lack a target that the tracked full table
holds (the loader drops that alias); a target in neither table is a typo. Exit 1 on a
missing input or a bad alias target, 2 on a refused output path.
"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from filingqa import canonical
from filingqa.companies import normalise

ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "filingqa" / "resources"
TRACKED = RESOURCES / "companies.json"
ALIASES = RESOURCES / "company_aliases.json"
PARTIAL_OUT = ROOT / "data" / "companies.json"


_LEGAL_WORDS = frozenset(
    "inc incorporated corp corporation co company companies ltd limited plc llc lp "
    "nv sa ag se holdings holding group".split()
)
_GENERIC_WORDS = frozenset(
    "technologies technology systems sciences communications financial wholesale motor "
    "platforms health international solutions enterprise entertainment brands com "
    "laboratories pharmaceuticals semiconductors networks worldwide industries services "
    "energy beverage".split()
)
_STATE_TAG = re.compile(r"\s*/[A-Za-z]{2}/\s*$")
_SHARE_CLASS = re.compile(r"([A-Z0-9]+)[.-]([A-Z])")


def _name_forms(name):
    words = normalise(_STATE_TAG.sub("", name)).split()
    while words and words[-1] in _LEGAL_WORDS:
        words.pop()
    if words[:1] == ["the"]:
        words = words[1:]
    full = " ".join(words)
    short = " ".join(words[:-1]) if words and words[-1] in _GENERIC_WORDS else ""
    return full, short if len(short) >= 4 else ""


def _name_owners(forms_by_cik):
    owners = defaultdict(set)
    for cik, forms in forms_by_cik.items():
        for full, short in forms:
            for name in (full, short):
                if name:
                    owners[name].add(cik)
    return owners


def _ticker_aliases(cik, tickers, sec_tickers, ticker_owners):
    aliases = set(tickers)
    roots = set()
    for ticker in tickers:
        match = _SHARE_CLASS.fullmatch(ticker)
        if match:
            root, letter = match.groups()
            aliases.update((f"{root}.{letter}", f"{root}-{letter}"))
            if not ticker_owners.get(root, set()) - {cik}:
                aliases.add(root)
        else:
            root = ticker
        roots.add(root)

    for ticker in sec_tickers:
        match = _SHARE_CLASS.fullmatch(ticker)
        if match and match[1] in roots:
            root, letter = match.groups()
            aliases.update((f"{root}.{letter}", f"{root}-{letter}"))
    return sorted(aliases)


def build(catalog_path, submissions_dir) -> dict:
    catalog_path = Path(catalog_path)
    submissions_dir = Path(submissions_dir)
    catalog_sha256 = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    catalog_uri = catalog_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(catalog_uri, uri=True)) as db:
        rows = db.execute("""
            SELECT c.cik, c.name, c.tickers, k.sic, k.sic_label,
                   k.gics_sector, k.gics_sub_industry
            FROM companies AS c LEFT JOIN company_classes AS k USING (cik)
            ORDER BY c.cik
        """).fetchall()

    companies = []
    ticker_owners = defaultdict(set)
    current_forms = {}
    former_forms = {}
    sec_tickers = {}
    submissions = 0
    for cik, name, ticker_text, sic, sic_label, sector, sub_industry in rows:
        tickers = ticker_text.split(",") if ticker_text else []
        for ticker in tickers:
            ticker_owners[ticker].add(cik)

        submission_path = submissions_dir / f"CIK{cik:010d}.json"
        try:
            raw = submission_path.read_bytes()
        except FileNotFoundError:
            submission = {}
        else:
            submission = json.loads(raw)
            submissions += 1

        current_forms[cik] = [_name_forms(name)]
        former_forms[cik] = [_name_forms(item["name"]) for item in submission.get("formerNames", [])]
        sec_tickers[cik] = submission.get("tickers", [])
        companies.append({
            "cik": cik,
            "name": name,
            "tickers": tickers,
            "sic": sic,
            "sic_label": sic_label,
            "sector": sector,
            "sub_industry": sub_industry,
        })

    current_claims = _name_owners(current_forms)
    current_names = defaultdict(set)
    for company in companies:
        cik = company["cik"]
        (full, short), = current_forms[cik]
        names = [full] if full else []
        if short and current_claims[short] == {cik}:
            names.append(short)
        company["names"] = names
        for name in names:
            current_names[name].add(cik)

    former_claims = _name_owners(former_forms)
    for company in companies:
        cik = company["cik"]
        former_names = set()
        for full, short in former_forms[cik]:
            if full and not current_names[full] - {cik}:
                former_names.add(full)
            if short and former_claims[short] == {cik} and not current_names[short] - {cik}:
                former_names.add(short)
        company["former_names"] = sorted(former_names)
        company["ticker_aliases"] = _ticker_aliases(
            cik, company["tickers"], sec_tickers[cik], ticker_owners
        )

    return {
        "v": 1,
        "source": {"catalog_sha256": catalog_sha256, "submissions": submissions},
        "companies": companies,
    }


def _tickers(companies) -> set:
    return {ticker for company in companies for ticker in company["tickers"]}


def alias_errors(document, aliases_path, full) -> list[str]:
    """One line per alias target the built table cannot take; empty when all is well."""
    built = _tickers(document["companies"])
    names = json.loads(Path(aliases_path).read_bytes())["names"]
    missing = sorted({target for target in names.values() if target not in built}, key=str)
    if missing and not full:
        known = _tickers(json.loads(TRACKED.read_bytes())["companies"])
        missing = [target for target in missing if target not in known]
    scope = "the full catalog" if full else "this catalog or the full table"
    return [f"{aliases_path}: alias target {target!r} is not a ticker of {scope}" for target in missing]


def main(argv) -> int:
    parser = argparse.ArgumentParser(description="Build the company table.")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--submissions", type=Path, required=True)
    parser.add_argument("--full", action="store_true",
                        help="the catalog is the whole S&P 500: write the tracked table")
    parser.add_argument("--out", type=Path, default=None,
                        help="default: filingqa/resources/companies.json with --full, "
                             "data/companies.json without")
    parser.add_argument("--aliases", type=Path, default=ALIASES,
                        help="hand aliases to check (default: filingqa/resources/company_aliases.json)")
    args = parser.parse_args(argv)
    out = args.out if args.out is not None else TRACKED if args.full else PARTIAL_OUT
    if not args.full and out.resolve() == TRACKED.resolve():
        print(f"{str(out)!r} is the tracked full table: only --full writes it", file=sys.stderr)
        return 2

    if not args.catalog.is_file():
        print(f"Missing catalog {str(args.catalog)!r}", file=sys.stderr)
        return 1
    if not args.submissions.is_dir():
        print(f"Missing submissions directory {str(args.submissions)!r}", file=sys.stderr)
        return 1

    document = build(args.catalog, args.submissions)
    errors = alias_errors(document, args.aliases, args.full)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(canonical(document))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
