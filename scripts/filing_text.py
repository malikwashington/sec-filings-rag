"""Convert a filing document's bytes to plain text.

The only HTML-to-text converter in the project. Stored text records the
PARSER_VERSION that produced it, so any change to the output of this module,
or to what extract_text.extract_one makes of a document, needs a new version.
That is what makes extract_text.py redo every document. The expected text in
tests/test_extract_text.py is keyed by version, so a change of output without
a new version fails there.
"""
from __future__ import annotations

from html.parser import HTMLParser

PARSER_VERSION = "3"

# ix:header holds inline-XBRL metadata (contexts, units, hidden facts) that a
# browser does not show; in a 10-K it runs to thousands of lines of identifiers.
DROPPED = frozenset({"script", "style", "head", "ix:header"})
CELLS = frozenset({"td", "th"})
BLOCKS = frozenset({
    "address", "article", "aside", "blockquote", "body", "br", "caption", "center",
    "dd", "div", "dl", "dt", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "html", "li", "ol", "p", "pre", "section", "tbody", "tfoot",
    "thead", "title", "ul",
})


class UnclosedElement(ValueError):
    """A script, style, head or ix:header element, a comment or a CDATA
    section is opened and never closed.

    Everything after its opening would be dropped, so the document is
    refused instead of being returned short.
    """


def _unclosed_marker(markup: str) -> str | None:
    """The opening of a comment or CDATA section that has no end, if any.

    html.parser swallows the rest of the document after one and reports
    nothing, so this is checked on the markup itself. Only the last opening
    can be unclosed. The check does not know where the parser would see a
    comment: a last "<!--" inside a script, with no "-->" after it, is
    refused too. That errs towards a recorded error, never towards lost text.
    """
    start = markup.rfind("<!--")
    # "<!-->" and "<!--->" are complete comments, and "--!>" also ends one.
    if start != -1 and markup.find("-->", start + 2) == -1 and markup.find("--!>", start + 4) == -1:
        return "<!--"
    start = markup.rfind("<![CDATA[")
    if start != -1 and markup.find("]]>", start) == -1:
        return "<![CDATA["
    return None


def _collapse(parts: list[str]) -> str:
    # str.split() also splits on the non-breaking spaces filings use as padding.
    return " ".join("".join(parts).split())


class _TextBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.parts: list[str] = []   # text of the line or table cell being built
        # One entry per open <table>, innermost last: the finished cells of its
        # open row, or None between rows.
        self.tables: list[list[str] | None] = []
        self.dropping = ""           # the DROPPED tag being skipped, if any
        self.drop_depth = 0

    def in_row(self) -> bool:
        return bool(self.tables) and self.tables[-1] is not None

    def end_line(self) -> None:
        text = _collapse(self.parts)
        if text:
            self.lines.append(text)
        self.parts = []

    def end_cell(self) -> None:
        # Filings pad tables with spacer cells, so empty cells are left out
        # rather than kept as " |  | ".
        text = _collapse(self.parts)
        if text:
            self.tables[-1].append(text)
        self.parts = []

    def write_row(self, still_open: bool) -> None:
        self.end_cell()
        if self.tables[-1]:
            self.lines.append(" | ".join(self.tables[-1]))
        self.tables[-1] = [] if still_open else None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if self.dropping:
            if tag == self.dropping:
                self.drop_depth += 1
            elif tag == "body" and self.dropping == "head":
                # A <head> that is never closed would otherwise drop the whole document.
                self.dropping = ""
            return
        if tag in DROPPED:
            self.dropping, self.drop_depth = tag, 1
        elif tag == "table":
            if self.in_row():
                # A table nested in a cell: write the outer row's cells so far,
                # so the inner rows keep a line each and stay in document order.
                self.write_row(still_open=True)
            else:
                self.end_line()
            self.tables.append(None)
        elif tag == "tr":
            if not self.tables:
                self.tables.append(None)
            if self.in_row():
                self.write_row(still_open=False)
            else:
                self.end_line()
            self.tables[-1] = []
        elif tag in CELLS:
            if self.in_row():
                self.end_cell()
            elif self.tables:
                # A cell with no <tr> before it starts a row, as in a browser.
                self.end_line()
                self.tables[-1] = []
            else:
                # Outside any table there is no row to join; keeping the cells
                # on separate lines stops two adjacent figures reading as one.
                self.end_line()
        elif tag in BLOCKS:
            self.block_boundary()

    def handle_endtag(self, tag: str) -> None:
        if self.dropping:
            if tag == self.dropping:
                self.drop_depth -= 1
                if self.drop_depth == 0:
                    self.dropping = ""
            return
        if tag == "table":
            if self.tables:
                if self.in_row():
                    self.write_row(still_open=False)
                self.tables.pop()
            self.block_boundary()
        elif tag == "tr":
            if self.in_row():
                self.write_row(still_open=False)
        elif tag in CELLS:
            if self.in_row():
                self.end_cell()
            else:
                self.end_line()
        elif tag in BLOCKS:
            self.block_boundary()

    def block_boundary(self) -> None:
        if self.in_row():
            # Cells wrap each value in a <div> or <p>; breaking there would
            # split a financial-statement row over several lines.
            self.parts.append(" ")
        else:
            self.end_line()

    def handle_data(self, data: str) -> None:
        if not self.dropping:
            self.parts.append(data)

    def finish(self) -> str:
        self.close()
        if self.dropping:
            raise UnclosedElement(f"<{self.dropping}> is never closed")
        while self.tables:
            if self.in_row():
                self.write_row(still_open=False)
            self.tables.pop()
        self.end_line()
        return "".join(line + "\n" for line in self.lines)


def html_to_text(markup: str) -> str:
    """Text of an HTML document, one line per block and one line per table row.

    Cells of a row are joined with " | " and empty cells are left out. Blank
    lines are not kept. The content of script, style, head and ix:header is
    dropped; if one of those, a comment or a CDATA section is never closed,
    UnclosedElement is raised. Malformed declarations can make the
    standard-library parser raise AssertionError.
    """
    if marker := _unclosed_marker(markup):
        raise UnclosedElement(f"{marker} is never closed")
    builder = _TextBuilder()
    builder.feed(markup)
    return builder.finish()


def decode(raw: bytes) -> tuple[str, int]:
    """Decode document bytes as UTF-8, or as Windows-1252 if that fails.

    Returns the text and the number of bytes that had no character in
    Windows-1252 and were replaced with U+FFFD (0 when UTF-8 succeeded).
    A UTF-8 byte-order mark is not part of the text.
    """
    try:
        return raw.decode("utf-8-sig"), 0
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
        return text, text.count("�")
