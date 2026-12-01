import re


_NOTE_REFERENCE = re.compile(r"\(\s*(?:note\s+\d+[a-z]?|\d+|[a-z])\s*\)")
_FOOTNOTE_DIGITS = re.compile(r"(?<=[^\W\d_])\d+\b")
_GENERIC_WORDS = frozenset(
    "total totals consolidated company companies worldwide combined reported gaap as the "
    "and of for at in amount amounts balance balances end ending period year quarter "
    "unaudited january february march april may june july august september october "
    "november december".split()
)


def normalise(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = _NOTE_REFERENCE.sub("", text)
    text = _FOOTNOTE_DIGITS.sub("", text)
    text = "".join(char if char.isalpha() or char in "&'" else " " for char in text)
    return " ".join(text.split())


def is_generic(normalised: str) -> bool:
    return all(word in _GENERIC_WORDS for word in normalised.split())


def passes(label_rule: dict, normalised: str) -> bool:
    return (
        bool(normalised)
        and any(re.search(pattern, normalised) for pattern in label_rule["accept"])
        and not any(re.search(pattern, normalised) for pattern in label_rule["reject"])
    )


_HEADING_UNIT_PREFIXES = (
    "in millions", "in thousands", "in billions", "in u.s. dollars", "in dollars",
    "amounts in", "dollars in", "dollars and shares in", "shares in",
    "millions of", "thousands of", "billions of", "millions,", "thousands,", "billions,",
    "u.s. dollars", "$ in", "except per share",
)
_HEADING_DATE_PREFIX = re.compile(
    r"(?:(?:(?:for the|fiscal) )?years? ended|as of|"
    r"(?:three|six|nine|twelve) months ended)\b"
)
_HEADING_DATE = re.compile(
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
    r"(?: [0-9]{1,2})?|[0-9]{4}"
)


def _holds_letter(text):
    return any(char.isalpha() for char in text)


def _is_heading_note(text):
    caption = " ".join(text.lower().split())
    if caption.startswith("(") and caption.endswith(")"):
        depth = 0
        for index, char in enumerate(caption):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return index == len(caption) - 1
    return bool(
        caption.startswith(_HEADING_UNIT_PREFIXES)
        or _HEADING_DATE_PREFIX.match(caption)
        or _HEADING_DATE.fullmatch(caption)
    )


def _section_heading(rows, row):
    for previous in range(row - 1, max(-1, row - 16), -1):
        texts = [text for _, text, _, _ in rows.get(previous, ()) if text.strip()]
        if 1 <= len(texts) <= 2 and all(
            _holds_letter(text)
            and not any(char.isnumeric() for char in text)
            and not _is_heading_note(text)
            for text in texts
        ):
            return texts[0]
    return ""


def _printed_table(db, accession, block, last_row):
    # Figure locations have no table index. The accession is the primary-key prefix.
    first_tagged_row, = db.execute(
        """SELECT MIN(row) FROM figure
           WHERE accession = ? AND block = ? AND position IS NOT NULL""",
        (accession, block),
    ).fetchone()
    rows = {}
    spanning = {}
    previous_row = None
    column = 0
    for row, position, text, colspan, rowspan in db.execute(
        """SELECT row, position, text, colspan, rowspan FROM cell
           WHERE accession = ? AND block = ? AND row <= ?
           ORDER BY row, position""",
        (accession, block, last_row),
    ):
        if row != previous_row:
            previous_row = row
            rows[row] = []
            spanning = {col: end_row for col, end_row in spanning.items() if end_row > row}
            column = 0
        while column in spanning:
            column += 1
        end = column + colspan
        rows[row].append((position, text, column, end))
        if rowspan > 1:
            spanning.update((col, row + rowspan) for col in range(column, end))
        column = end
    column_headings = [
        (text, start, end)
        for row, cells in rows.items() if row < first_tagged_row
        for _, text, start, end in cells if _holds_letter(text)
    ]
    return rows, column_headings


def printed_places(db, fact_id) -> list:
    fact = db.execute("SELECT accession FROM fact WHERE fact_id = ?", (fact_id,)).fetchone()
    if fact is None:
        return []
    accession, = fact
    locations = db.execute(
        """SELECT f.ordinal, f.block, f.row, f.position
           FROM fact_figure AS ff
           JOIN figure AS f ON f.accession = ? AND f.ordinal = ff.ordinal
           WHERE ff.fact_id = ? AND f.position IS NOT NULL
           ORDER BY ff.ordinal""",
        (accession, fact_id),
    ).fetchall()
    last_rows = {}
    for _, block, row, _ in locations:
        last_rows[block] = max(row, last_rows.get(block, row))
    tables = {
        block: _printed_table(db, accession, block, last_row)
        for block, last_row in last_rows.items()
    }

    places = []
    for ordinal, block, row, position in locations:
        rows, column_headings = tables[block]
        cells = rows[row]
        _, _, start, end = cells[position]
        # With exclusive ends, equal endpoints mean the spans are directly beside each other.
        places.append({
            "ordinal": ordinal,
            "block": block,
            "row": row,
            "position": position,
            "row_label": next((text for _, text, _, _ in cells if _holds_letter(text)), ""),
            "heading": _section_heading(rows, row),
            "column_headings": [
                text for text, left, right in column_headings if left <= end and start <= right
            ],
        })
    return places


_NET_INCOME_TAGS = {
    "NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic",
}
_INCOME_SUPPORT_TAGS = {
    "IncomeTaxExpenseBenefit",
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "RevenuesNetOfInterestExpense",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxes",
}
_EPS_TAGS = {"EarningsPerShareBasic", "EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"}
_LIABILITY_TAGS = {"Liabilities", "LiabilitiesAndStockholdersEquity"}
_CASH_FLOW_TOTALS = {
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInInvestingActivities",
    "NetCashProvidedByUsedInFinancingActivities",
}
_STATEMENT_TITLES = {
    "income": re.compile(r"\bstatements? of (?:income|operations|earnings|profit and loss)$", re.I),
    "balance_sheet": re.compile(r"\b(?:balance sheets?|statements? of financial position)$", re.I),
    "cash_flow": re.compile(r"\bstatements? of cash flows?$", re.I),
}
_TRAILING_UNIT_NOTE = re.compile(r"\s*\([^()]{0,58}\)$")


def statements_of(db, accession, block) -> set:
    tags = {
        name.removeprefix("us-gaap:")
        for name, in db.execute(
            """SELECT DISTINCT name FROM figure
               WHERE accession = ? AND block = ? AND position IS NOT NULL AND members = '[]'""",
            (accession, block),
        )
        if name.startswith("us-gaap:")
    }
    statements = set()
    if tags & _NET_INCOME_TAGS and tags & _INCOME_SUPPORT_TAGS and tags & _EPS_TAGS:
        statements.add("income")
    if "Assets" in tags and tags & _LIABILITY_TAGS:
        statements.add("balance_sheet")
    if len(tags & _CASH_FLOW_TOTALS) >= 2:
        statements.add("cash_flow")

    captions = []
    prose = db.execute(
        """SELECT text FROM block
           WHERE accession = ? AND ordinal BETWEEN ? AND ? AND kind = 'prose'
           ORDER BY ordinal DESC LIMIT 1""",
        (accession, block - 3, block - 1),
    ).fetchone()
    if prose is not None:
        captions.append(_TRAILING_UNIT_NOTE.sub("", prose[0].rstrip()))

    rows = {}
    for row, text in db.execute(
        """SELECT row, text FROM cell
           WHERE accession = ? AND block = ? AND row < 3
           ORDER BY row, position""",
        (accession, block),
    ):
        rows.setdefault(row, []).append(text)
    captions.extend(" ".join(cells) for cells in rows.values())
    statements.update(
        statement for statement, title in _STATEMENT_TITLES.items()
        if any(title.search(" ".join(caption.split())) for caption in captions)
    )
    return statements
