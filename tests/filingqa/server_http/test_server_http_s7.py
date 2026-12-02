"""S7 atom HT10: POST /api/lineage-graph in filingqa/server_http.py.

Design: design-v1-s7.md B2 and the HT10 row of plan-s7.md. The CSV is made by hand
in lineageCsv's format: the 40 columns in order, every cell quoted, CRLF endings.
Compatibility and preflight tests pass against the pre-S7 server.
"""
import asyncio
import builtins
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import ExitStack, chdir
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import server_http  # noqa: E402


COLUMNS = [
    "n", "section", "claim", "handle", "kind", "company", "form", "filed", "accession", "sec_url", "link",
    "metric", "tag", "label", "period_start", "period_end", "unit", "value", "display", "scale", "display_source",
    "block", "row", "position", "start", "end", "quote", "call_sequence", "call_tool", "call_arguments",
    "call_id", "call_recorded", "payload_sha256", "store_sha256", "inputs", "question_id",
    "document_sha256", "fetched_at", "extraction_sha256", "setup_fingerprint",
]
QUESTION_ID = "q-lineage-42"
LIMIT = 2_097_152


def csv_line(values):
    return ",".join('"' + str(value).replace('"', '""') + '"' for value in values) + "\r\n"


def lineage_row(number="1"):
    row = {column: "" for column in COLUMNS}
    row.update({
        "n": number,
        "section": "Results",
        "claim": "Revenue was recorded.",
        "handle": "fact-1",
        "kind": "tagged fact",
        "company": "Example Corp",
        "form": "10-K",
        "filed": "2026-02-01",
        "accession": "0000000001-26-000001",
        "sec_url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/example.htm",
        "metric": "revenue",
        "label": "Revenue",
        "unit": "USD",
        "value": "100",
        "display": "100",
        "question_id": QUESTION_ID,
    })
    return row


def lineage_csv(rows=()):
    return csv_line(COLUMNS) + "".join(csv_line(row[column] for column in COLUMNS) for row in rows)


def csv_of_size(size):
    row = lineage_row()
    base = lineage_csv([row])
    padding = size - len(base.encode("utf-8"))
    if padding < 0:
        raise AssertionError("the CSV fixture is already too large")
    # Keep the CSV valid at both byte boundaries. UTF-8 bytes and characters differ.
    pairs, odd_byte = divmod(padding, 2)
    row["quote"] = "é" * pairs + "x" * odd_byte
    result = lineage_csv([row]).encode("utf-8")
    if len(result) != size:
        raise AssertionError("the CSV fixture has the wrong size")
    return result


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def call(app, method, target, body=b"", content_type=None, *, chunks=None,
         more_to_come=False, headers=()):
    # Explicit chunks model a transfer with no Content-Length. more_to_come
    # leaves the upload open so a read past the size limit is immediately visible.
    parts = [body] if chunks is None else chunks

    async def run():
        parsed = urlsplit(target)
        messages = []
        sent = 0

        async def receive():
            nonlocal sent
            if sent == len(parts):
                if more_to_come:
                    raise AssertionError("read again after the upload crossed the byte limit")
                await asyncio.Event().wait()  # A connected client, after the final request frame.
            piece = parts[sent]
            sent += 1
            return {"type": "http.request", "body": piece,
                    "more_body": sent < len(parts) or more_to_come}

        async def send(message):
            messages.append(message)

        request_headers = [(b"host", b"127.0.0.1"), *headers]
        if chunks is None:
            request_headers.append((b"content-length", str(len(body)).encode("ascii")))
        if content_type is not None:
            request_headers.append((b"content-type", content_type))
        await app({
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": unquote(parsed.path),
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "headers": request_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }, receive, send)
        start = [message for message in messages if message["type"] == "http.response.start"][0]
        response_body = b"".join(message.get("body", b"") for message in messages
                                 if message["type"] == "http.response.body")
        return start["status"], list(start["headers"]), response_body

    return asyncio.run(run())


def post_csv(app, body=b"", content_type=b"text/csv", **kwargs):
    return call(app, "POST", "/api/lineage-graph", body, content_type, **kwargs)


class LineageGraphTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.records = self.root / "records"
        self.web = self.root / "web"
        self.records.mkdir()
        self.web.mkdir()
        self.saved = {
            "record_version": 1,
            "question_id": "q-new",
            "question": "New question",
            "created": "2026-11-30T19:00:00Z",
            "status": "ok",
            "failure": None,
        }
        (self.records / "q-new.json").write_bytes(canonical(self.saved))
        (self.web / "index.html").write_text("<!doctype html><title>Filing QA</title>", encoding="utf-8")
        (self.web / "app.js").write_text("const source = 'page';\n", encoding="utf-8")
        self.app = server_http.build_app(self.records, self.web, asker=None, store_path=None)

    def assert_error(self, response, status, code=None, message=None):
        got_status, headers, body = response
        self.assertEqual(got_status, status, body)
        self.assertEqual(dict(headers).get(b"content-type"), b"application/json")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(set(payload), {"error", "message"})
        self.assertIsInstance(payload["error"], str)
        self.assertTrue(payload["error"])
        if code is not None:
            self.assertEqual(payload["error"], code)
        self.assertIs(type(payload["message"]), str)
        self.assertNotEqual(payload["message"].strip(), "")
        if message is not None:
            self.assertEqual(payload["message"], message)
        self.assertEqual(body, canonical(payload), "the error is not canonical JSON")
        return payload

    def assert_success(self, response):
        status, headers, body = response
        self.assertEqual(status, 200, body[:500])
        headers = dict(headers)
        self.assertEqual(headers.get(b"content-type"), b"text/html; charset=utf-8")
        self.assertEqual(headers.get(b"content-disposition"), b'attachment; filename="lineage-graph.html"')
        self.assertEqual(headers.get(b"x-content-type-options"), b"nosniff")
        self.assertEqual(
            headers.get(b"content-security-policy"),
            b"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'",
        )
        return body

    def graph_data(self, body):
        # B1 pins the vendored page byte for byte. B3 replaces its DATA line.
        self.assertTrue(body.startswith(b"<!DOCTYPE html>"), body[:100])
        prefix = b"const DATA = "
        lines = [line for line in body.split(b"\n") if line.startswith(prefix)]
        self.assertEqual(len(lines), 1)
        self.assertNotIn(b"<", lines[0])
        return json.loads(lines[0][len(prefix):].rstrip().removesuffix(b";"))

    def test_get_is_405_with_allow_post(self):
        response = call(self.app, "GET", "/api/lineage-graph")
        self.assert_error(response, 405)
        self.assertEqual(dict(response[1]).get(b"allow"), b"POST")

    def test_cross_origin_preflight_is_never_granted(self):
        """DELIBERATE PIN: other origins cannot obtain permission to post CSV."""
        origin = b"https://reader.example"
        status, headers, _ = call(self.app, "OPTIONS", "/api/lineage-graph", headers=[
            (b"origin", origin),
            (b"access-control-request-method", b"POST"),
            (b"access-control-request-headers", b"content-type"),
        ])
        allowed_headers = {token.strip().lower() for name, value in headers
                           if name == b"access-control-allow-headers" for token in value.split(b",")}
        # POST itself is safelisted. A successful preflight for text/csv also
        # needs permission for this origin and the Content-Type header.
        granted = (200 <= status < 300 and dict(headers).get(b"access-control-allow-origin") in (origin, b"*")
                   and bool(allowed_headers & {b"content-type", b"*"}))
        self.assertFalse(granted)

    def test_form_text_and_json_media_types_are_415_bad_content_type(self):
        for content_type in (
            b"application/x-www-form-urlencoded",
            b"multipart/form-data; boundary=made-up-boundary",
            b"text/plain",
            b"text/plain;x=text/csv",
            b"text/csvx",
            b"application/json",
            None,
        ):
            with self.subTest(content_type=content_type):
                self.assert_error(
                    post_csv(self.app, lineage_csv().encode("utf-8"), content_type=content_type),
                    415,
                    "bad_content_type",
                )

    def test_exactly_two_mib_is_accepted_and_one_more_byte_is_413(self):
        exact = csv_of_size(LIMIT)
        oversized = csv_of_size(LIMIT + 1)
        cut = LIMIT // 2
        self.assert_success(post_csv(self.app, chunks=[exact[:cut], exact[cut:]]))
        self.assert_error(post_csv(self.app, chunks=[oversized[:-1], oversized[-1:]],
                                   more_to_come=True), 413, "too_large")
        self.assert_error(post_csv(self.app, oversized), 413, "too_large")

    def test_non_utf8_is_400_bad_lineage_with_the_decode_error(self):
        raw = b"\xff"
        with self.assertRaises(UnicodeDecodeError) as expected:
            raw.decode("utf-8")
        self.assert_error(post_csv(self.app, raw), 400, "bad_lineage", str(expected.exception))

    def test_every_lv1_refusal_is_400_bad_lineage_with_its_exact_message(self):
        repeated = lineage_csv([lineage_row(), lineage_row()])
        too_many = lineage_csv([lineage_row(str(number)) for number in range(1, 502)])
        cases = [
            ("header", csv_line(["not", "the", "lineage", "header"]), "the header is not the lineage header"),
            ("width", csv_line(COLUMNS) + csv_line(["1", "only two cells"]), None),
            ("citation", lineage_csv([lineage_row("01")]), None),
            ("repeated", repeated, "citation number 1 is repeated"),
            ("row limit", too_many, "more than 500 rows"),
        ]
        for name, text, message in cases:
            with self.subTest(name=name):
                payload = self.assert_error(post_csv(self.app, text.encode()), 400, "bad_lineage", message)
                if message is None:
                    # Row numbering belongs to LV1. HT10 forwards its actual exception.
                    from filingqa.lineage_graph import rows_from_csv
                    with self.assertRaises(ValueError) as refusal:
                        rows_from_csv(text)
                    self.assertEqual(payload["message"], str(refusal.exception))

    def test_success_has_the_exact_download_headers_and_the_kit_html(self):
        row = lineage_row()
        row.update(label="Revenue < target", claim='They reported "café".\r\nSecond line.')
        raw = lineage_csv([row]).encode()
        cut = raw.index("é".encode()) + 1
        for media in (b"text/csv;charset=utf-8", b"text/csv; charset=utf-8"):
            with self.subTest(media=media):
                body = self.assert_success(post_csv(self.app, content_type=media, chunks=[raw[:cut], raw[cut:]]))
                graph = self.graph_data(body)
                nodes = {node["id"]: node for node in graph["nodes"]}
                self.assertEqual(nodes["answer"]["question_id"], QUESTION_ID)
                self.assertEqual(nodes["cite:1"]["claim"], row["claim"])
                self.assertEqual(nodes["cite:1"]["printed_label"], row["label"])

    def test_five_hundred_citations_are_accepted(self):
        text = lineage_csv(lineage_row(str(n)) for n in range(1, 501))
        data = self.graph_data(self.assert_success(post_csv(self.app, text.encode())))
        self.assertEqual({node["id"] for node in data["nodes"] if node["type"] == "fact"},
                         {f"cite:{n}" for n in range(1, 501)})

    def test_header_only_csv_returns_one_answer_node(self):
        body = self.assert_success(post_csv(self.app, lineage_csv().encode()))
        data = self.graph_data(body)
        self.assertEqual(data["title"], "Lineage of this answer")
        self.assertEqual([(n["id"], n["label"]) for n in data["nodes"]],
                         [("answer", "Answer (no cited figure or quotation)")])

    def test_renderer_receives_verbatim_text_and_its_page_or_error_is_forwarded(self):
        # Load a private copy against the public LV2 interface. Both direct and
        # module imports see the same double, including an import inside the handler.
        page = "<html><p>Distinctive rendered page — café</p></html>\n"
        refusal = "CSV refusé — détail."
        spec = importlib.util.spec_from_file_location("filingqa._ht10_test_server", server_http.__file__)
        module = importlib.util.module_from_spec(spec)
        row = lineage_row()
        row.update(value="", display="100", label="'=Revenue", claim='first, "café"\r\nsecond')
        text = lineage_csv([row])
        raw = text.encode()
        split = raw.index("é".encode()) + 1
        # First exercise the installed route and its real adapter. On pre-S7
        # code this reports the missing route before trying to import LV2.
        real_body = self.assert_success(post_csv(self.app, raw))
        self.assertIn(QUESTION_ID.encode(), real_body)
        from filingqa import lineage_graph

        with (
            patch.object(lineage_graph, "render_graph", side_effect=[page, ValueError(refusal)]) as render,
            patch.dict(sys.modules, {spec.name: module}),
        ):
            spec.loader.exec_module(module)
            app = module.build_app(self.records, self.web)
            response = post_csv(app, chunks=[raw[:split], raw[split:]])
            self.assertEqual(self.assert_success(response), page.encode())
            render.assert_called_once_with(text)
            render.reset_mock()
            self.assert_error(post_csv(app, text.encode()), 400, "bad_lineage", refusal)
            render.assert_called_once_with(text)

    def test_configured_graph_is_stateless_and_cleans_up(self):
        store_path = self.root / "store.sqlite"
        ledger_path = self.root / "ledger.sqlite"
        store_path.touch()
        ledger_path.touch()
        asker = Mock(spec_set=["start", "state"])
        app = server_http.build_app(self.records, self.web, asker=asker, store_path=store_path)
        work = self.root / "work"
        temp = self.root / "tmp"
        work.mkdir()
        temp.mkdir()

        def snapshot():
            return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                    for p in self.root.rglob("*")}

        protected = (self.records, store_path, ledger_path)
        accesses = []
        writes = []
        temporary_folders = []
        make_folder = tempfile.mkdtemp

        def tracked_mkdtemp(*args, **kwargs):
            folder = make_folder(*args, **kwargs)
            temporary_folders.append(Path(folder).resolve())
            return folder

        def observe(owner, name):
            original = getattr(owner, name)

            def checked(*args, **kwargs):
                path = args[0] if args else next((kwargs[k] for k in ("file", "path", "database") if k in kwargs), ".")
                if isinstance(path, (str, bytes, os.PathLike)):
                    filename = os.fsdecode(path)
                    if owner is sqlite3 and filename.startswith("file:"):
                        filename = unquote(urlsplit(filename).path)
                    target = Path(filename).resolve()
                    if any(target.is_relative_to(root) for root in protected):
                        accesses.append((name, target))
                    # Catch package-relative or cwd writes even if they are deleted.
                    writing = name == "mkdir"
                    if name == "open":
                        if owner is os:
                            flags = args[1] if len(args) > 1 else kwargs["flags"]
                            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
                        else:
                            mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
                            writing = any(flag in mode for flag in "wax+")
                    if writing:
                        writes.append(target)
                return original(*args, **kwargs)
            return checked

        before = snapshot()
        with chdir(work), patch.object(tempfile, "tempdir", str(temp)), ExitStack() as stack:
            stack.enter_context(patch.object(sys, "dont_write_bytecode", True))
            stack.enter_context(patch.object(tempfile, "mkdtemp", tracked_mkdtemp))
            for owner, name in ((builtins, "open"), (io, "open"), (os, "open"), (os, "mkdir"),
                                (sqlite3, "connect")):
                stack.enter_context(patch.object(owner, name, observe(owner, name)))
            body = self.assert_success(post_csv(app, lineage_csv([lineage_row()]).encode()))
        self.assertIn(QUESTION_ID.encode(), body)
        self.assertEqual(asker.mock_calls, [])
        self.assertEqual(accesses, [])
        for path in writes:
            self.assertFalse(path.is_relative_to(self.web), path)
            self.assertTrue(any(path.is_relative_to(folder) for folder in temporary_folders), path)
        for folder in temporary_folders:
            self.assertFalse(folder.exists(), folder)
        self.assertEqual(snapshot(), before)

    def test_earlier_routes_still_answer_as_before(self):
        """DELIBERATE PIN: these existing behaviors pass before HT10 and must not change."""
        status, _, body = call(self.app, "GET", "/")
        self.assertEqual((status, body), (200, (self.web / "index.html").read_bytes()))
        status, _, body = call(self.app, "GET", "/app.js")
        self.assertEqual((status, body), (200, (self.web / "app.js").read_bytes()))
        status, _, body = call(self.app, "GET", "/api/records")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), [{
            "id": "q-new",
            "question": "New question",
            "status": "ok",
            "outcome": None,
            "created": "2026-11-30T19:00:00Z",
        }])
        status, _, body = call(self.app, "GET", "/api/record/q-new")
        self.assertEqual((status, json.loads(body)), (200, self.saved))
        options = {"limits": {"max_tickers": 3, "max_question_chars": 80, "max_period_chars": 20}}
        app = server_http.build_app(records=self.records, web=self.web, asker=None, store_path=None, options=options)
        status, _, body = call(app, "GET", "/api/options")
        self.assertEqual(status, 200)
        advertised = json.loads(body)
        self.assertEqual(set(advertised), {"asking", "mode", "model", "limits", "forms", "metrics", "examples"})
        self.assertIs(advertised["asking"], False)
        self.assertEqual(advertised["limits"], options["limits"])
        self.assertEqual(advertised["forms"], ["10-K", "10-Q"])
        self.assertIn("revenue", advertised["metrics"])
        self.assert_error(call(app, "GET", "/api/companies"), 503, "no_store")
        self.assert_error(call(app, "POST", "/api/ask", b"{}", b"application/json"), 503, "not_configured")
        self.assert_error(call(app, "GET", "/api/ask/submission-42"), 503, "not_configured")
        self.assertEqual(call(self.app, "GET", "/api/ask")[0], 405)
        self.assertEqual(call(self.app, "GET", "/api/unknown")[0], 404)
        self.assertEqual(call(self.app, "POST", "/api/records", b"{}", b"application/json")[0], 405)


if __name__ == "__main__":
    unittest.main()
