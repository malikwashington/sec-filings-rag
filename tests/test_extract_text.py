"""Tests for scripts/extract_text.py and scripts/filing_text.py.

Every test builds its own catalog and raw files in a temporary directory.
"""
from __future__ import annotations

import gzip
import contextlib
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import extract_text  # noqa: E402
import fetch_filings  # noqa: E402
from filing_text import PARSER_VERSION, UnclosedElement, decode, html_to_text  # noqa: E402

FIXTURE = """<html><head><title>Form 10-K</title><style>p {color: red}</style></head>
<body>
<ix:header><ix:hidden><ix:nonNumeric name="dei:EntityCentralIndexKey">0000320193</ix:nonNumeric>
</ix:hidden></ix:header>
<div><span>Item 8. Financial State</span><span>ments</span> &amp;&nbsp;Supplementary Data</div>
<p>First line<br>second line</p>
<script>var hidden = 1;</script>
<table>
<tr><th></th><th>2024</th><th></th><th>2023</th></tr>
<tr><td><div>Net sales</div></td><td></td><td>$</td><td><ix:nonFraction>391,035</ix:nonFraction></td>
    <td>&nbsp;</td><td></td><td>$</td><td>383,285</td></tr>
<tr><td></td><td> </td></tr>
</table>
<div>After the table</div>
</body></html>
"""

# Keyed by parser version: a new version needs a new entry, and a change of
# output under an existing version fails the comparison.
EXPECTED = {
    "3": (
        "Item 8. Financial Statements & Supplementary Data\n"
        "First line\n"
        "second line\n"
        "2024 | 2023\n"
        "Net sales | $ | 391,035 | $ | 383,285\n"
        "After the table\n"
    ),
}

LONG_HTML = "<html><body>" + "<p>Revenue rose on higher volumes.</p>" * 20 + "</body></html>"

_real_root = None


def setUpModule() -> None:
    # main() falls back to extract_text.ROOT when a test forgets root=. Point
    # it at nothing, so that mistake fails instead of writing to the real data/.
    global _real_root
    _real_root = mock.patch.object(extract_text, "ROOT", Path("/nonexistent/extract-text-tests"))
    _real_root.start()


def tearDownModule() -> None:
    _real_root.stop()


class Catalog:
    """A temporary project root with the two tables extract_text.py reads."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)
        (self.root / "data").mkdir()
        self.db = self.connect()
        self.db.execute("CREATE TABLE filings (accession TEXT PRIMARY KEY, cik INTEGER, form TEXT)")
        # The downloader's own DDL, so the tests run against the columns it writes.
        self.db.executescript(fetch_filings.SCHEMA)
        extract_text.ensure_columns(self.db)
        self.filings = 0

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.root / "data" / "catalog.sqlite")

    def add(self, filename, content: bytes, *, accession: str | None = None,
            form: str = "10-K", doc_type: str | None = None, sequence: int = 1,
            sha256: str | None = None, write_raw: bool = True) -> str:
        """Add a fetched document, in a filing of its own unless an accession is given.

        doc_type defaults to the form, which makes the document the filing's main one.
        """
        if accession is None:
            self.filings += 1
            accession = f"0000000001-24-{self.filings:06d}"
        raw_path = f"data/raw/filings/1/{accession}/{sequence}-raw.gz"
        if write_raw:
            target = self.root / raw_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(gzip.compress(content))
        self.db.execute("INSERT OR IGNORE INTO filings VALUES (?, 1, ?)", (accession, form))
        # is_main is given the wrong way round on purpose: extract_text.py must not read it.
        self.db.execute(
            "INSERT INTO documents (accession, filename, sequence, doc_type, is_main, wanted, "
            "status, raw_path, sha256) VALUES (?,?,?,?,?,1,'fetched',?,?)",
            (accession, filename, sequence, doc_type or form, int(doc_type is not None),
             raw_path, sha256 or hashlib.sha256(content).hexdigest()))
        self.db.commit()
        return accession

    def add_one_good_main_per_form(self, except_for: tuple = ()) -> None:
        for form in extract_text.FORMS:
            if form == "UPLOAD":
                continue
            if form not in except_for:
                self.add(f"{form}.htm", LONG_HTML.encode(), form=form)
        if "UPLOAD" not in except_for:
            self.add("letter.txt", b"We have completed our review. " * 10,
                     form="UPLOAD", doc_type="TEXT-EXTRACT")

    def row(self, filename) -> dict:
        cursor = self.db.execute("SELECT * FROM documents WHERE filename=?", (filename,))
        names = [c[0] for c in cursor.description]
        return dict(zip(names, cursor.fetchone()))

    def text_file(self, filename) -> Path:
        return self.root / self.row(filename)["text_path"]

    def run(self) -> dict:
        return extract_text.extract(self.db, self.root, workers=1).counts

    def run_main(self, workers: int = 1) -> tuple[int, dict, list[str]]:
        """Run main() on this root. Returns exit code, the report, and what was printed."""
        self.db.close()
        with mock.patch("builtins.print") as printed, \
                contextlib.redirect_stderr(io.StringIO()):
            code = extract_text.main(["--workers", str(workers)], root=self.root)
        self.db = self.connect()
        (report_file,) = (self.root / "data" / "reports").glob("extract_text-*.json")
        lines = [str(call.args[0]) for call in printed.call_args_list]
        return code, json.loads(report_file.read_text()), lines

    def temporary_files(self) -> list[Path]:
        return list(self.root.rglob("*.tmp"))


class CatalogCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.catalog = Catalog(folder.name)
        # A lambda, because run_main() replaces the connection.
        self.addCleanup(lambda: self.catalog.db.close())


class ConverterTest(unittest.TestCase):
    def test_fixture_converts_to_exact_text(self) -> None:
        self.assertEqual(html_to_text(FIXTURE), EXPECTED[PARSER_VERSION])

    def test_nested_table_rows_keep_their_own_lines(self) -> None:
        markup = ("<table><tr><td>outer</td><td><table><tr><td>a</td><td>b</td></tr>"
                  "<tr><td>c</td></tr></table>tail</td></tr></table>")
        self.assertEqual(html_to_text(markup), "outer\na | b\nc\ntail\n")

    def test_unclosed_head_does_not_drop_the_body(self) -> None:
        self.assertEqual(html_to_text("<head><title>t</title><body><p>kept</p>"), "kept\n")

    def test_unclosed_dropped_element_is_refused_not_truncated(self) -> None:
        for tag in ("ix:header", "script", "style"):
            with self.subTest(tag=tag):
                with self.assertRaises(UnclosedElement) as raised:
                    html_to_text(f"<body><p>kept</p><{tag}>x<p>lost</p></body>")
                self.assertIn(tag, str(raised.exception))
        with self.assertRaises(UnclosedElement):
            html_to_text("<head><title>t</title><p>no body tag follows</p>")

    def test_unclosed_comment_or_cdata_is_refused_not_truncated(self) -> None:
        for marker in ("<!--", "<![CDATA["):
            with self.subTest(marker=marker):
                with self.assertRaises(UnclosedElement) as raised:
                    html_to_text(f"<body><p>kept</p>{marker} note <p>lost</p></body>")
                self.assertIn(marker, str(raised.exception))

    def test_closed_comments_and_cdata_are_not_refused(self) -> None:
        markup = ("<p>a</p><!-- one --><p>b</p><!--><p>c</p><!---><p>d</p><!-- two --!>"
                  "<p>e</p><![CDATA[ hidden ]]><p>f</p>")
        self.assertEqual(html_to_text(markup), "a\nb\nc\nd\ne\nf\n")

    def test_cells_outside_a_row_are_not_run_together(self) -> None:
        self.assertEqual(html_to_text("<table><td>1,234</td><td>5,678</td></table>"),
                         "1,234 | 5,678\n")
        self.assertEqual(html_to_text("<td>1,234</td><td>5,678</td>"), "1,234\n5,678\n")

    def test_bytes_that_are_not_utf8_are_read_as_windows_1252(self) -> None:
        self.assertEqual(decode("café".encode("utf-8")), ("café", 0))
        self.assertEqual(decode(b"caf\xe9 \x93x\x94"), ("café “x”", 0))
        self.assertEqual(decode(b"caf\xe9 \x81"), ("café �", 1))

    def test_byte_order_mark_is_not_text(self) -> None:
        self.assertEqual(decode(b"\xef\xbb\xbfForm 10-K"), ("Form 10-K", 0))


class OutcomeTest(CatalogCase):
    def test_hash_mismatch_is_corrupt_and_missing_file_is_absent(self) -> None:
        self.catalog.add("changed.htm", LONG_HTML.encode(), sha256="0" * 64)
        self.catalog.add("gone.htm", LONG_HTML.encode(), write_raw=False)
        self.catalog.add("garbled.htm", LONG_HTML.encode())
        (self.catalog.root / self.catalog.row("garbled.htm")["raw_path"]).write_bytes(b"not gzip")
        self.catalog.add("cut-short.htm", LONG_HTML.encode())
        cut_short = self.catalog.root / self.catalog.row("cut-short.htm")["raw_path"]
        cut_short.write_bytes(cut_short.read_bytes()[:-12])

        counts = self.catalog.run()

        self.assertEqual(counts["by_status"], {"absent": 1, "corrupt": 3})
        self.assertEqual(self.catalog.row("changed.htm")["text_status"], "corrupt")
        self.assertIn("0" * 64, self.catalog.row("changed.htm")["text_reason"])
        self.assertEqual(self.catalog.row("garbled.htm")["text_status"], "corrupt")
        self.assertEqual(self.catalog.row("cut-short.htm")["text_status"], "corrupt")
        self.assertIn("EOFError", self.catalog.row("cut-short.htm")["text_reason"])
        self.assertEqual(self.catalog.row("gone.htm")["text_status"], "absent")
        self.assertIsNone(self.catalog.row("gone.htm")["text_path"])
        self.assertFalse((self.catalog.root / "data" / "text").exists())

    def test_unreadable_raw_file_is_error_with_class_and_message(self) -> None:
        self.catalog.add("folder.htm", LONG_HTML.encode(), write_raw=False)
        (self.catalog.root / self.catalog.row("folder.htm")["raw_path"]).mkdir(parents=True)
        self.catalog.run()
        row = self.catalog.row("folder.htm")
        self.assertEqual(row["text_status"], "error")
        self.assertTrue(row["text_reason"].startswith("IsADirectoryError: "))

    def test_unclosed_dropped_element_is_error_not_a_short_ok(self) -> None:
        markup = "<body>" + "<p>kept</p>" * 5 + "<ix:header>" + "<p>lost</p>" * 500 + "</body>"
        self.catalog.add("exhibit.htm", markup.encode(), doc_type="EX-99.1")
        self.catalog.run()
        row = self.catalog.row("exhibit.htm")
        self.assertEqual((row["text_status"], row["text_reason"]),
                         ("error", "UnclosedElement: <ix:header> is never closed"))

    def test_unclosed_comment_is_error_not_a_short_ok(self) -> None:
        markup = "<body>" + "<p>kept</p>" * 5 + "<!-- draft" + "<p>lost</p>" * 500 + "</body>"
        self.catalog.add("exhibit.htm", markup.encode(), doc_type="EX-99.1")
        self.catalog.run()
        row = self.catalog.row("exhibit.htm")
        self.assertEqual((row["text_status"], row["text_reason"]),
                         ("error", "UnclosedElement: <!-- is never closed"))

    def test_near_empty_main_document_is_empty(self) -> None:
        stub = b"<html><body><p>See Exhibit 13.</p></body></html>"
        self.catalog.add("main.htm", stub)
        self.catalog.add("exhibit.htm", stub, doc_type="EX-13")
        self.catalog.add("blank.htm", b"<html><body><p>&nbsp;</p></body></html>", doc_type="EX-13")

        self.catalog.run()

        main = self.catalog.row("main.htm")
        self.assertEqual(main["text_status"], "empty")
        self.assertEqual(main["text_chars"], len("See Exhibit 13.\n"))
        self.assertIsNone(main["text_path"])
        self.assertEqual(self.catalog.row("exhibit.htm")["text_status"], "ok")
        self.assertEqual(self.catalog.row("blank.htm")["text_status"], "empty")

    def test_other_extensions_are_unsupported_with_the_extension_as_reason(self) -> None:
        self.catalog.add("letter.PDF", b"%PDF-1.7")
        self.catalog.run()
        row = self.catalog.row("letter.PDF")
        self.assertEqual((row["text_status"], row["text_reason"]), ("unsupported", ".pdf"))

    def test_txt_is_stored_as_decoded(self) -> None:
        content = b"<DOCUMENT>\r\n  Dear Mr. Smith:\r\n\r\n" + b"We have completed our review. " * 10
        self.catalog.add("letter.txt", content)
        self.catalog.run()
        row = self.catalog.row("letter.txt")
        self.assertEqual(row["text_status"], "ok")
        self.assertEqual(self.catalog.text_file("letter.txt").read_bytes(), content)

    def test_worker_leaves_the_text_file_alone(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        row = self.catalog.row("main.htm")
        target, temporary = self.catalog.root / "out.txt", self.catalog.root / "out.txt.tmp"
        target.write_text("previous text")
        job = extract_text.Job(row["accession"], "main.htm", 1,
                               str(self.catalog.root / row["raw_path"]), row["sha256"],
                               str(target), str(temporary))

        outcome = extract_text.extract_one(job)

        self.assertEqual(outcome.status, "ok")
        self.assertEqual(target.read_text(), "previous text")
        self.assertEqual(hashlib.sha256(temporary.read_bytes()).hexdigest(), outcome.text_sha256)

    def test_a_programming_error_is_not_turned_into_a_row(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        row = self.catalog.row("main.htm")
        job = extract_text.Job(row["accession"], "main.htm", 1,
                               str(self.catalog.root / row["raw_path"]), row["sha256"],
                               str(self.catalog.root / "out.txt"),
                               str(self.catalog.root / "out.txt.tmp"))
        with mock.patch.object(extract_text, "html_to_text", side_effect=TypeError("bug")):
            with self.assertRaises(TypeError):
                extract_text.extract_one(job)
        with mock.patch.object(extract_text, "html_to_text", side_effect=AssertionError("bad")):
            self.assertEqual(extract_text.extract_one(job).status, "error")
            self.assertEqual(extract_text.extract_one(job).reason, "AssertionError: bad")


class FatalErrorTest(CatalogCase):
    """What a run that stops on a bug or a database error leaves behind."""

    def add_document_the_worker_cannot_handle(self) -> bytes:
        # SQLite stores any type in any column. A filename held as bytes makes
        # the worker raise TypeError in a real pool process, where a mock
        # would not reach under the spawn start method.
        self.catalog.add(b"blob.htm", LONG_HTML.encode())
        return b"blob.htm"

    def test_bug_in_a_worker_stops_the_run_and_writes_no_row_for_it(self) -> None:
        bad = self.add_document_the_worker_cannot_handle()
        with self.assertRaises(TypeError):
            self.catalog.run()
        self.assertIsNone(self.catalog.row(bad)["text_status"])
        self.assertEqual(self.catalog.temporary_files(), [])

    def test_outcomes_received_before_a_bug_are_stored_with_their_files(self) -> None:
        # Workers return results in chunks of 8, so these eight arrive
        # before the chunk that holds the failing document.
        names = [f"good-{n}.htm" for n in range(8)]
        for name in names:
            self.catalog.add(name, LONG_HTML.encode())
        self.catalog.run()
        self.add_document_the_worker_cannot_handle()

        with mock.patch.object(extract_text, "PARSER_VERSION", "next"):
            with self.assertRaises(TypeError):
                self.catalog.run()

        for name in names:
            row = self.catalog.row(name)
            self.assertEqual(row["parser_version"],
                             f"next/min-main-{extract_text.MIN_MAIN_CHARS}")
            self.assertEqual(row["text_sha256"], hashlib.sha256(
                self.catalog.text_file(name).read_bytes()).hexdigest())
        self.assertEqual(self.catalog.temporary_files(), [])

    def test_database_error_leaves_old_file_beside_old_row(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        self.catalog.run()
        before = self.catalog.row("main.htm")
        text_file = self.catalog.text_file("main.htm")
        text_file.write_text("marker")
        blocker = self.catalog.connect()
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")

        with mock.patch.object(extract_text, "PARSER_VERSION", "next"):
            self.catalog.db.execute("PRAGMA busy_timeout = 0")
            with self.assertRaises(sqlite3.OperationalError):
                self.catalog.run()
        blocker.rollback()

        self.assertEqual(text_file.read_text(), "marker")
        self.assertEqual(self.catalog.row("main.htm"), before)
        self.assertEqual(self.catalog.temporary_files(), [])


    def test_failed_move_part_way_through_a_batch_is_repaired_by_the_next_run(self) -> None:
        names = ["a.htm", "b.htm", "c.htm"]
        for name in names:
            self.catalog.add(name, LONG_HTML.encode())
        self.catalog.run()
        before = {name: self.catalog.row(name) for name in names}
        # New raw bytes, as after a re-download, so the new text differs from the old.
        for name in names:
            replacement = LONG_HTML.replace("rose", f"fell at {name}").encode()
            (self.catalog.root / before[name]["raw_path"]).write_bytes(gzip.compress(replacement))
            self.catalog.db.execute("UPDATE documents SET sha256=? WHERE filename=?",
                                    (hashlib.sha256(replacement).hexdigest(), name))
        self.catalog.db.commit()
        before = {name: self.catalog.row(name) for name in names}

        real_replace, calls = extract_text.os.replace, []

        def fail_on_second(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("disk went away")
            real_replace(source, target)

        with mock.patch.object(extract_text.os, "replace", fail_on_second):
            with self.assertRaises(OSError):
                self.catalog.run()

        # Rolled back: no row claims the new text, though one file already holds it.
        self.assertEqual({name: self.catalog.row(name) for name in names}, before)
        self.assertIn("fell", Path(calls[0]).read_text())
        self.assertEqual(self.catalog.temporary_files(), [])

        # Had the rows been committed before the files moved, they would be
        # current now and this run would skip them, leaving b and c with old text.
        self.assertEqual(self.catalog.run()["processed"], 3)
        for name in names:
            row = self.catalog.row(name)
            text = self.catalog.text_file(name).read_bytes()
            self.assertEqual(row["text_sha256"], hashlib.sha256(text).hexdigest(), name)
            self.assertIn(f"fell at {name}", text.decode())

    def test_stopped_run_exits_3_and_reports_what_stopped_it(self) -> None:
        self.catalog.add_one_good_main_per_form()
        self.add_document_the_worker_cannot_handle()

        code, report, _ = self.catalog.run_main()

        self.assertEqual(code, 3)
        self.assertEqual(report["verdict"], "aborted")
        self.assertTrue(report["error"].startswith("TypeError: "), report["error"])
        self.assertEqual(sum(report["documents_by_status"].values()), 6)


class SkipTest(CatalogCase):
    def test_current_ok_document_is_skipped_until_an_input_changes(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        first = self.catalog.run()
        self.assertEqual((first["processed"], first["skipped_as_current"]), (1, 0))
        text_file = self.catalog.text_file("main.htm")

        # The marker shows whether the file was rewritten.
        text_file.write_text("marker")
        second = self.catalog.run()
        self.assertEqual((second["processed"], second["skipped_as_current"]), (0, 1))
        self.assertEqual(text_file.read_text(), "marker")

        with mock.patch.object(extract_text, "PARSER_VERSION", "next"):
            third = self.catalog.run()
        self.assertEqual(third["processed"], 1)
        self.assertEqual(self.catalog.row("main.htm")["parser_version"],
                         f"next/min-main-{extract_text.MIN_MAIN_CHARS}")
        self.assertNotEqual(text_file.read_text(), "marker")

        # Now recorded as "next", so the real version is a change again.
        self.assertEqual(self.catalog.run()["processed"], 1)

    def test_raising_the_minimum_length_redoes_main_documents(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        self.catalog.run()
        text_file = self.catalog.text_file("main.htm")
        # Workers are separate processes and still apply the real minimum, so
        # only the redo is asserted here, not the new outcome.
        with mock.patch.object(extract_text, "MIN_MAIN_CHARS", 100_000):
            text_file.write_text("marker")
            self.assertEqual(self.catalog.run()["processed"], 1)
        self.assertNotEqual(text_file.read_text(), "marker")

    def test_changed_raw_hash_is_redone(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        self.catalog.run()
        replacement = LONG_HTML.replace("rose", "fell").encode()
        raw = self.catalog.root / self.catalog.row("main.htm")["raw_path"]
        raw.write_bytes(gzip.compress(replacement))
        self.catalog.db.execute("UPDATE documents SET sha256=?",
                                (hashlib.sha256(replacement).hexdigest(),))
        self.catalog.db.commit()

        self.assertEqual(self.catalog.run()["processed"], 1)
        row = self.catalog.row("main.htm")
        self.assertIn("fell", self.catalog.text_file("main.htm").read_text())
        self.assertEqual(row["text_raw_sha256"], row["sha256"])

    def test_existing_output_file_is_not_a_reason_to_skip(self) -> None:
        self.catalog.add("main.htm", LONG_HTML.encode())
        self.catalog.run()
        self.catalog.db.execute("UPDATE documents SET text_status='error'")
        self.catalog.db.commit()
        self.assertEqual(self.catalog.run()["processed"], 1)
        self.assertEqual(self.catalog.row("main.htm")["text_status"], "ok")


class LastGoodTextTest(CatalogCase):
    def extract_then_break(self, filename: str, content: bytes) -> tuple[dict, Path]:
        self.catalog.add(filename, content)
        self.catalog.run()
        return self.catalog.row(filename), self.catalog.text_file(filename)

    def test_last_good_text_is_kept_when_the_raw_file_goes_bad(self) -> None:
        good, text_file = self.extract_then_break("main.htm", LONG_HTML.encode())
        kept = text_file.read_bytes()
        raw = self.catalog.root / good["raw_path"]

        for status, damage in (("corrupt", lambda: raw.write_bytes(b"not gzip")),
                               ("absent", raw.unlink)):
            with self.subTest(status=status):
                damage()
                # A current document is skipped without reading its raw file,
                # so a new version is what makes the damage come to light.
                with mock.patch.object(extract_text, "PARSER_VERSION", "next"):
                    self.catalog.run()
                row = self.catalog.row("main.htm")
                self.assertEqual(row["text_status"], status)
                for column in ("text_path", "text_sha256", "text_chars", "parser_version",
                               "text_raw_sha256"):
                    self.assertEqual(row[column], good[column], column)
                self.assertEqual(text_file.read_bytes(), kept)

    def test_text_is_removed_when_verified_raw_bytes_no_longer_give_text(self) -> None:
        good, text_file = self.extract_then_break("main.htm", LONG_HTML.encode())
        stub = b"<html><body><p>Withdrawn.</p></body></html>"
        (self.catalog.root / good["raw_path"]).write_bytes(gzip.compress(stub))
        self.catalog.db.execute("UPDATE documents SET sha256=?",
                                (hashlib.sha256(stub).hexdigest(),))
        self.catalog.db.commit()

        self.catalog.run()

        row = self.catalog.row("main.htm")
        self.assertEqual((row["text_status"], row["text_path"], row["text_sha256"]),
                         ("empty", None, None))
        self.assertFalse(text_file.exists())


class MainDocumentTest(CatalogCase):
    """D29: which document of a filing counts as its main document."""

    def test_pdf_copy_is_not_main(self) -> None:
        self.catalog.add_one_good_main_per_form(except_for=("10-K",))
        accession = self.catalog.add("annual.pdf", b"%PDF-1.7", form="10-K", sequence=1)
        self.catalog.add("annual.htm", LONG_HTML.encode(), accession=accession,
                         form="10-K", sequence=2)

        code, report, _ = self.catalog.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(report["fetched_main_by_form"]["10-K"]["fetched_main_at_start"], 1)
        self.assertEqual(report["unsupported_by_extension"], {".pdf": 1})

    def test_staff_letter_main_is_the_text_extract(self) -> None:
        self.catalog.add_one_good_main_per_form(except_for=("UPLOAD",))
        accession = self.catalog.add("letter.pdf", b"%PDF-1.7", form="UPLOAD",
                                     doc_type="LETTER", sequence=1)
        self.catalog.add("letter.txt", b"Dear Ms. Jones: we have no further comments. " * 6,
                         accession=accession, form="UPLOAD", doc_type="TEXT-EXTRACT", sequence=2)

        code, report, _ = self.catalog.run_main()

        self.assertEqual(code, 0)
        self.assertEqual(report["fetched_main_by_form"]["UPLOAD"]["fetched_main_at_start"], 1)

    def test_lowest_sequence_document_of_the_form_type_is_main(self) -> None:
        stub = b"<html><body><p>See the annual report.</p></body></html>"
        accession = self.catalog.add("first.htm", stub, doc_type="10-K/A", sequence=2)
        self.catalog.add("second.htm", stub, accession=accession, sequence=3)
        self.catalog.add("cover.htm", stub, accession=accession, doc_type="EX-99.1", sequence=1)

        self.catalog.run()

        self.assertEqual(self.catalog.row("first.htm")["text_status"], "empty")
        self.assertEqual(self.catalog.row("second.htm")["text_status"], "ok")
        self.assertEqual(self.catalog.row("cover.htm")["text_status"], "ok")


class GateTest(CatalogCase):
    """D30: every form must reach the threshold on the documents fetched at run start."""

    def test_one_failing_form_fails_the_run_whatever_the_others_do(self) -> None:
        self.catalog.add_one_good_main_per_form(except_for=("10-K",))
        for n in range(30):
            self.catalog.add(f"8k-{n}.htm", LONG_HTML.encode(), form="8-K")
        self.catalog.add("annual.htm", LONG_HTML.encode(), form="10-K", sha256="0" * 64)

        code, report, lines = self.catalog.run_main()

        self.assertEqual(code, 1)
        self.assertEqual(report["verdict"], "fail")
        self.assertEqual(report["fetched_main_by_form"]["10-K"]["verdict"], "fail")
        self.assertEqual(report["fetched_main_by_form"]["8-K"]["verdict"], "pass")
        (message,) = [line for line in lines if line.startswith("FAILED")]
        self.assertIn("10-K: 0/1", message)
        self.assertIn("got 0.00%", message)
        self.assertIn("needed 98%", message)

    def test_threshold_is_98_percent_per_form(self) -> None:
        self.catalog.add_one_good_main_per_form(except_for=("8-K",))
        for n in range(49):
            self.catalog.add(f"8k-{n}.htm", LONG_HTML.encode(), form="8-K")
        self.catalog.add("8k-bad.htm", LONG_HTML.encode(), form="8-K", sha256="0" * 64)
        code, report, _ = self.catalog.run_main()
        self.assertEqual(report["fetched_main_by_form"]["8-K"]["got"], 0.98)
        self.assertEqual(code, 0)

        self.catalog.add("8k-bad-2.htm", LONG_HTML.encode(), form="8-K", sha256="0" * 64)
        for report_file in (self.catalog.root / "data" / "reports").iterdir():
            report_file.unlink()
        code, report, _ = self.catalog.run_main()
        self.assertEqual(report["fetched_main_by_form"]["8-K"]["ok"], 49)
        self.assertEqual(report["fetched_main_by_form"]["8-K"]["fetched_main_at_start"], 51)
        self.assertEqual(code, 1)

    def test_form_with_nothing_to_measure_is_not_evaluated(self) -> None:
        self.catalog.add_one_good_main_per_form(except_for=("CORRESP",))
        code, report, lines = self.catalog.run_main()
        self.assertEqual(code, 2)
        self.assertEqual(report["verdict"], "not_evaluated")
        self.assertEqual(report["fetched_main_by_form"]["CORRESP"]["verdict"], "not_evaluated")
        self.assertEqual(report["fetched_main_by_form"]["10-K"]["verdict"], "pass")
        self.assertTrue(any(line.startswith("NOT EVALUATED: CORRESP") for line in lines))

    def test_documents_fetched_during_the_run_are_outside_the_gate(self) -> None:
        self.catalog.add_one_good_main_per_form()
        run = extract_text.extract(self.catalog.db, self.catalog.root, workers=1)
        self.catalog.add("arrived-later.htm", LONG_HTML.encode(), form="10-K")

        report = extract_text.build_report(self.catalog.db, run)

        annual = report["fetched_main_by_form"]["10-K"]
        self.assertEqual((annual["fetched_main_at_start"], annual["ok"],
                          annual["fetched_since_start"], annual["verdict"]), (1, 1, 1, "pass"))
        self.assertEqual(report["documents_by_status"], {"awaiting_extraction": 1, "ok": 5})
        self.assertEqual(report["snapshot"]["fetched_documents"], 5)
        self.assertEqual(report["snapshot"]["fetched_main_documents"], 5)
        self.assertEqual(report["snapshot"]["taken_utc"], run.snapshot_utc)


class CoverageTest(CatalogCase):
    """The report says how much of the catalog a verdict covers."""

    def test_report_counts_filings_covered_and_filings_with_no_main_document(self) -> None:
        self.catalog.add_one_good_main_per_form()
        # Catalogued and not downloaded yet.
        for n in range(3):
            self.catalog.db.execute("INSERT INTO filings VALUES (?, 1, '10-K')", (f"pending-{n}",))
        # Downloaded, but nothing in it qualifies as the main document.
        accession = self.catalog.add("annual.pdf", b"%PDF-1.7", form="10-K")
        self.catalog.add("exhibit.htm", LONG_HTML.encode(), accession=accession,
                         form="10-K", doc_type="EX-13", sequence=2)

        code, report, _ = self.catalog.run_main()

        annual = report["fetched_main_by_form"]["10-K"]
        self.assertEqual((annual["filings_in_catalog"], annual["filings_in_snapshot"],
                          annual["filings_without_main_document"],
                          annual["fetched_main_at_start"]), (5, 2, 1, 1))
        quarterly = report["fetched_main_by_form"]["10-Q"]
        self.assertEqual((quarterly["filings_in_catalog"], quarterly["filings_in_snapshot"],
                          quarterly["filings_without_main_document"]), (1, 1, 0))
        self.assertEqual(code, 0)


class EndToEndTest(CatalogCase):
    def test_row_in_text_file_and_filled_row_out(self) -> None:
        self.catalog.add_one_good_main_per_form(except_for=("10-K",))
        self.catalog.add("aapl-20240928.htm", FIXTURE.encode() + LONG_HTML.encode())
        accession = self.catalog.row("aapl-20240928.htm")["accession"]

        code, report, _ = self.catalog.run_main(workers=2)

        self.assertEqual(code, 0)
        row = self.catalog.row("aapl-20240928.htm")
        self.assertEqual(row["text_status"], "ok")
        self.assertIsNone(row["text_reason"])
        self.assertEqual(row["text_path"], f"data/text/1/{accession}/aapl-20240928.htm.txt")
        self.assertEqual(row["parser_version"], extract_text.extraction_version())
        self.assertEqual(row["text_raw_sha256"], row["sha256"])
        written = self.catalog.text_file("aapl-20240928.htm").read_bytes()
        self.assertTrue(written.decode().startswith(EXPECTED[PARSER_VERSION]))
        self.assertEqual(row["text_sha256"], hashlib.sha256(written).hexdigest())
        self.assertEqual(row["text_chars"], len(written.decode()))
        self.assertEqual(self.catalog.temporary_files(), [])

        self.assertEqual(report["verdict"], "pass")
        self.assertEqual(report["parser_version"], PARSER_VERSION)
        self.assertEqual(report["min_main_chars"], extract_text.MIN_MAIN_CHARS)
        self.assertEqual(sorted(report["source"]["sha256"]), ["extract_text.py", "filing_text.py"])
        self.assertEqual(report["documents_by_status"], {"ok": 5})
        self.assertEqual(report["this_run"]["by_status"], {"ok": 5})
        self.assertEqual(report["fetched_main_by_form"]["10-K"],
                         {"filings_in_catalog": 1, "filings_in_snapshot": 1,
                          "filings_without_main_document": 0,
                          "fetched_main_at_start": 1, "ok": 1, "fetched_since_start": 0,
                          "got": 1.0, "needed": 0.98, "verdict": "pass"})

    def test_main_without_a_root_cannot_reach_the_real_data(self) -> None:
        with mock.patch("builtins.print") as printed, \
                contextlib.redirect_stderr(io.StringIO()):
            code = extract_text.main(["--workers", "1"])
        self.assertEqual(code, 3)
        report = json.loads(printed.call_args_list[-2].args[0])
        self.assertTrue(report["error"].startswith("OperationalError: "), report["error"])
        self.assertIsNone(report["documents_by_status"])


if __name__ == "__main__":
    unittest.main()
