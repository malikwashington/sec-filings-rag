#!/usr/bin/env python3
"""Extract the visible text, table structure and tagged figures of an SEC filing."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass, field
from decimal import Context as DecimalContext, Decimal, Inexact, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path


VOID = set("area base br col embed hr img input link meta source track wbr".split())
BLOCK = set("""
    address article aside blockquote body br caption center dd div dl dt fieldset
    figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p
    pre section table tbody td tfoot th thead tr ul
""".split())
ZERO_WIDTH = str.maketrans("", "", "\u200b\u200c\u200d\u2060\ufeff")
DECIMAL_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
DOT_FORMATS = {"numdotdecimal", "numcommadot", "numspacedot"}
COMMA_FORMATS = {"numcommadecimal", "numdotcomma", "numspacecomma"}
MAX_VALUE_CHARS = 4096
ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
TEMP_NAME = re.compile(r"\..+\.json\.[a-z0-9_]{8}", re.DOTALL)


def span(raw: str) -> int:
    return (int(Decimal(raw)) or 1) if raw.isdecimal() else 1


def plain_value(number: Decimal, power: Decimal, negate: bool) -> str:
    if not number:
        return "0"
    if negate:
        number = number.copy_negate()
    budget = MAX_VALUE_CHARS - int(number.is_signed())
    adjusted = number.adjusted() + int(power)
    error = f"plain decimal value exceeds the {MAX_VALUE_CHARS}-character formatting budget"
    if adjusted >= budget:
        raise ValueError(error)
    if adjusted < 0:
        precision = budget - 2 - (-adjusted - 1)  # Allow for "0." and leading fractional zeros.
    else:
        precision = max(adjusted + 1, budget - 1)  # Only a fractional value needs a point.
    if precision < 1:
        raise ValueError(error)
    context = DecimalContext(prec=precision, traps=[Inexact])
    try:
        scaled = context.normalize(context.scaleb(number, power))
    except Inexact:
        raise ValueError(error) from None
    return format(scaled, "f")


def figure_value(attrs: dict, pieces: list[str], declared: bool) -> tuple:
    if not declared:
        return None, "no_context"
    if any(k.endswith(":nil") and v == "true" for k, v in attrs.items()):
        return None, "nil"

    fmt = attrs.get("format", "numdotdecimal").rsplit(":", 1)[-1].replace("-", "").lower()
    if fmt in {"zerodash", "fixedzero"}:
        number = Decimal(0)
    elif fmt in DOT_FORMATS or fmt in COMMA_FORMATS:
        digits = "".join("".join(pieces).split())
        if fmt in COMMA_FORMATS:
            digits = digits.replace(".", "").replace(",", ".")
        else:
            digits = digits.replace(",", "")
        if not DECIMAL_NUMBER.fullmatch(digits):
            return None, "unparsable"
        try:
            number = Decimal(digits)
        except InvalidOperation:
            return None, "unparsable"
    else:
        return None, "format_unsupported"

    scale = attrs.get("scale", "0").strip()
    if not re.fullmatch(r"[+-]?\d+", scale):
        return None, "unparsable"
    power = Decimal(scale)
    if not -30 <= power <= 30:
        return None, "unparsable"
    return plain_value(number, power, attrs.get("sign") == "-"), None


@dataclass
class Context:
    start: list[str] = field(default_factory=list)
    end: list[str] = field(default_factory=list)
    members: list[tuple[str, list[str]]] = field(default_factory=list)

    def resolve(self):
        start = "".join(self.start).strip()
        end = "".join(self.end).strip()
        members = sorted([dim, "".join(s.strip() for s in parts)] for dim, parts in self.members)
        return start or None, end or None, members


@dataclass
class Element:
    tag: str = ""
    visible: bool = True
    depth: int = 0  # Number of enclosing visible tables, including this element.
    rows: list | None = None
    row: list | None = None
    cell: dict | None = None
    context: Context | None = None
    capture: list[str] | None = None


def finish_text(container):
    container["text"] = " ".join("".join(container["text"]).split())


class FilingParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = [Element()]
        self.open_tags = {}
        self.blocks = []
        self.prose = {"kind": "prose", "text": [], "figures": []}
        self.contexts = []
        self.figures = []
        self.captures = []

    def flush_prose(self):
        finish_text(self.prose)
        if self.prose["text"] or self.prose["figures"]:
            self.blocks.append(self.prose)
        self.prose = {"kind": "prose", "text": [], "figures": []}

    def append_visible(self, element, data):
        if element.cell is not None:
            element.cell["text"].append(data)
        elif element.depth == 0:
            self.prose["text"].append(data)

    def handle_data(self, data):
        data = data.translate(ZERO_WIDTH)
        for capture in self.captures:
            capture.append(data)
        element = self.stack[-1]
        if element.visible:
            self.append_visible(element, data)

    def start_layout(self, element, attrs):
        tag = element.tag
        if tag == "table":
            element.depth += 1
            if element.depth == 1:
                self.flush_prose()
                element.rows = []
                self.blocks.append({"kind": "table", "rows": element.rows})
        elif element.depth == 1:
            if tag == "tr":
                element.row = []
                element.rows.append(element.row)
            elif tag in {"td", "th"}:
                row = element.row
                if row is None:
                    row = []
                    element.rows.append(row)
                element.cell = {
                    "text": [], "colspan": span(attrs.get("colspan", "")),
                    "rowspan": span(attrs.get("rowspan", "")), "figures": [],
                }
                row.append(element.cell)

    def start_metadata(self, element, attrs, prefix, local):
        if prefix and local == "nonfraction":
            ordinal = len(self.figures)
            element.capture = []
            self.figures.append((attrs, element.visible, element.capture))
            if element.visible:
                owner = element.cell if element.cell is not None else self.prose
                owner["figures"].append(ordinal)
        elif prefix and local == "context":
            element.context = Context()
            if "id" in attrs:
                self.contexts.append((attrs["id"], element.context))
        elif element.context is not None:
            if local == "startdate":
                element.context.start = element.capture = []
            elif local in {"instant", "enddate"}:
                element.context.end = element.capture = []
            elif local in {"explicitmember", "typedmember"}:
                element.capture = []
                element.context.members.append((attrs.get("dimension", ""), element.capture))
        if element.capture is not None:
            self.captures.append(element.capture)

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        parent = self.stack[-1]
        prefix, _, local = tag.rpartition(":")
        style = attrs.get("style", "").replace(" ", "").lower()
        visible = (parent.visible and tag not in {"head", "script", "style", "title"}
                   and not (prefix and local == "header") and "hidden" not in attrs
                   and "display:none" not in style and "visibility:hidden" not in style)
        element = Element(tag, visible, parent.depth, parent.rows, parent.row,
                          parent.cell, parent.context)
        if visible and tag in BLOCK:
            self.append_visible(parent, " ")
            self.start_layout(element, attrs)
        self.start_metadata(element, attrs, prefix, local)
        self.stack.append(element)
        self.open_tags[tag] = self.open_tags.get(tag, 0) + 1
        if tag in VOID:
            self.pop_element()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.pop_element()

    def pop_element(self):
        element = self.stack.pop()
        self.open_tags[element.tag] -= 1
        if not self.open_tags[element.tag]:
            del self.open_tags[element.tag]
        if element.capture is not None:
            self.captures.pop()
        if element.visible and element.tag in BLOCK:
            parent = self.stack[-1]
            if element.cell is not parent.cell and element.cell is not None:
                finish_text(element.cell)
            self.append_visible(parent, " ")

    def handle_endtag(self, tag):
        if tag in self.open_tags:
            while self.stack[-1].tag != tag:
                self.pop_element()
            self.pop_element()

    def result(self):
        while len(self.stack) > 1:
            self.pop_element()
        self.flush_prose()
        declared = {}
        for key, context in self.contexts:
            period = context.resolve()
            if period[1] is not None:
                declared[key] = period
        figures = []
        for ordinal, (attrs, visible, pieces) in enumerate(self.figures):
            start, end, members = declared.get(attrs.get("contextref"), (None, None, []))
            value, skip = figure_value(attrs, pieces, end is not None)
            figures.append({
                "ordinal": ordinal, "name": attrs.get("name", ""), "unit": attrs.get("unitref"),
                "visible": visible, "value": value, "skip": skip, "period_start": start,
                "period_end": end, "members": members,
            })
        return {"blocks": self.blocks, "figures": figures}


def extract(markup: str) -> dict:
    parser = FilingParser()
    parser.feed(markup)
    parser.close()
    return parser.result()


def write_page(source: Path, target: Path):
    with gzip.open(source, "rt", encoding="utf-8", errors="replace", newline="") as page:
        markup = page.read()
    if not markup or markup.isspace():
        raise ValueError("empty page")
    result = extract(markup)

    temp = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", delete=False,
    )
    try:
        with temp:
            json.dump(result, temp, ensure_ascii=False, separators=(",", ":"))
            temp.flush()
            os.fchmod(temp.fileno(), 0o644)
            os.fsync(temp.fileno())
        os.replace(temp.name, target)
    finally:
        Path(temp.name).unlink(missing_ok=True)


CATALOG_QUERY = """
    SELECT d.accession, d.raw_path FROM documents d JOIN filings f USING (accession)
    WHERE d.is_main = 1 AND d.status = 'fetched' AND f.form IN ('10-K', '10-Q')
      AND lower(d.filename) LIKE '%.htm%' ORDER BY d.accession
"""


def process_page(source, target):
    try:
        write_page(source, target)
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def prepare_output(out, reuse):
    out.mkdir(parents=True, exist_ok=True)
    for path in out.iterdir():
        if TEMP_NAME.fullmatch(path.name) and (path.is_symlink() or path.is_file()):
            path.unlink()
    if not reuse and any(out.iterdir()):
        raise ValueError(f"{out} is non-empty (use --reuse to reuse it)")


def fail_page(key, target, reason):
    print(f"{key}: {reason}", file=sys.stderr)
    try:
        target.unlink(missing_ok=True)
    except OSError as exc:
        print(f"{key}: {type(exc).__name__}: {exc}", file=sys.stderr)


def run_pages(rows, args, written):
    seen = set()
    pending = {}
    unconfirmed = []

    # JSON integers representing spans have no digit limit in the contract.
    with ProcessPoolExecutor(max_workers=args.workers, initializer=sys.set_int_max_str_digits,
                             initargs=(0,)) as pool:
        for key, path in rows:
            if not isinstance(key, str) or not ACCESSION.fullmatch(key):
                print(f"{key}: ValueError: invalid accession", file=sys.stderr)
                continue
            if key in seen:
                print(f"{key}: ValueError: repeated accession", file=sys.stderr)
                continue
            seen.add(key)
            target = args.out / f"{key}.json"
            if path is None:
                fail_page(key, target, "ValueError: NULL raw_path")
                continue
            try:
                future = pool.submit(process_page, args.root / path, target)
            except Exception as exc:
                unconfirmed.append((key, target, f"{type(exc).__name__}: {exc}"))
            else:
                pending[future] = (key, target)

        for future in as_completed(pending):
            key, target = pending[future]
            try:
                error = future.result()
            except Exception as exc:
                unconfirmed.append((key, target, f"{type(exc).__name__}: {exc}"))
                continue
            if error:
                fail_page(key, target, error)
            else:
                written.add(target.name)

    # A worker can die between publishing its file and acknowledging success.
    for key, target, reason in unconfirmed:
        fail_page(key, target, reason)


def run_catalog(args):
    selected = 0
    written = set()
    error = False
    try:
        with closing(sqlite3.connect(args.catalog.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(CATALOG_QUERY).fetchall()
        selected = len(rows)
        prepare_output(args.out, args.reuse)
        if rows:
            run_pages(rows, args, written)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        error = True
    if args.reuse and args.out.is_dir():
        try:
            for path in sorted(args.out.iterdir()):
                if path.name.endswith(".json") and path.name not in written:
                    print(f"not written: {path}", file=sys.stderr)
                    error = True
        except OSError as exc:
            print(exc, file=sys.stderr)
            error = True
    failed = selected - len(written)
    print(json.dumps({"selected": selected, "written": len(written), "failed": failed,
                      "python": sys.version}))
    return int(error or failed != 0 or selected == 0)


def main():
    if sys.version_info[:2] != (3, 14):
        sys.exit("extract_filing.py requires Python 3.14")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="*", metavar="PATH")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--reuse", action="store_true")
    args = parser.parse_args()
    if not any((args.catalog, args.root, args.out, args.workers is not None, args.reuse)):
        if len(args.paths) != 2:
            parser.error("expected PAGE.htm.gz OUT.json")
        sys.set_int_max_str_digits(0)
        error = process_page(*args.paths)
        if error:
            print(f"{args.paths[0]}: {error}", file=sys.stderr)
        return int(error is not None)
    if args.paths or not all((args.catalog, args.root, args.out)):
        parser.error("catalog mode requires --catalog, --root and --out")
    if args.workers is not None and args.workers < 1:
        parser.error("--workers must be positive")
    return run_catalog(args)


if __name__ == "__main__":
    sys.exit(main())
