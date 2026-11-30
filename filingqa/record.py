from decimal import Decimal, InvalidOperation


def render_fact(db, item) -> dict:
    accession = item["accession"]
    company, sec_url, block, row, position, cell_text, figure_count = db.execute(
        """
        SELECT filing.ticker, filing.sec_url, cell.block, cell.row, cell.position,
               cell.text,
               (SELECT COUNT(*) FROM figure AS other
                WHERE other.accession = cell.accession AND other.block = cell.block
                  AND other.row = cell.row AND other.position = cell.position)
        FROM fact_figure
        JOIN figure ON figure.accession = ? AND figure.ordinal = fact_figure.ordinal
        JOIN filing ON filing.accession = figure.accession
        LEFT JOIN cell ON cell.accession = figure.accession AND cell.block = figure.block
                      AND cell.row = figure.row AND cell.position = figure.position
        WHERE fact_figure.fact_id = ?
        ORDER BY fact_figure.ordinal
        LIMIT 1
        """,
        (accession, item["handle"]),
    ).fetchone()

    value = Decimal(item["value"])
    display = format(value, ",f")
    scale = "units"
    display_source = "tag"
    if figure_count == 1:
        number = cell_text.strip().replace(",", "")
        if number.startswith("(") and number.endswith(")"):
            number = "-" + number[1:-1].strip()
        try:
            cell_value = Decimal(number) if "_" not in number else None
        except InvalidOperation:
            cell_value = None
        if cell_value is not None and cell_value.is_finite():
            sign, digits, exponent = cell_value.as_tuple()
            for shift, label in ((0, "units"), (3, "thousands"), (6, "millions"), (9, "billions")):
                # Shifting the exponent avoids rounding through the decimal context.
                if Decimal((sign, digits, exponent + shift)) == value:
                    display = cell_text
                    scale = label
                    display_source = "cell"
                    break

    return {
        "kind": "fact",
        "value": item["value"],
        "unit": item["unit"],
        "scale": scale,
        "display": display,
        "display_source": display_source,
        "company": company,
        "metric": item["metric"],
        "period_start": item["period_start"],
        "period_end": item["period_end"],
        "accession": accession,
        "filed": item["filed"],
        "sec_url": sec_url,
        "location": {"block": block, "row": row, "position": position} if position is not None else None,
    }
