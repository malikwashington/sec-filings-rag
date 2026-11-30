import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import server_http  # noqa: E402


def request(app, method, target):
    async def run():
        parsed = urlsplit(target)
        body = b""
        messages = []
        sent_request = False

        async def receive():
            nonlocal sent_request
            if not sent_request:
                sent_request = True
                return {"type": "http.request", "body": body, "more_body": False}
            # The client stays connected until it has the response, as under a real server:
            # reporting a disconnect here makes Starlette abandon a file response unsent.
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)

        await app({
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": unquote(parsed.path),
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "headers": [(b"host", b"127.0.0.1")],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }, receive, send)
        starts = [message for message in messages if message["type"] == "http.response.start"]
        self_body = b"".join(message.get("body", b"") for message in messages
                             if message["type"] == "http.response.body")
        return starts[0]["status"], dict(starts[0]["headers"]), self_body

    return asyncio.run(run())


class ServerHTTPTests(unittest.TestCase):
    def make_app(self, folder):
        root = Path(folder)
        web = root / "web"
        records = root / "records"
        web.mkdir()
        records.mkdir()
        (web / "index.html").write_text("<!doctype html><title>S1 filings</title>", encoding="utf-8")
        (web / "app.js").write_text("const source = 'page';\n", encoding="utf-8")
        (web / "report").mkdir()
        (web / "report" / "render.mjs").write_text("export const marker = 'report';\n", encoding="utf-8")
        (root / "outside.txt").write_text("outside-secret", encoding="utf-8")
        self.rows = {
            "q-old": {
                "record_version": 1, "question_id": "q-old", "question": "Old question",
                "created": "2026-11-30T18:00:00Z", "status": "failed", "failure": "provider_error",
            },
            "q-new": {
                "record_version": 1, "question_id": "q-new", "question": "New question",
                "created": "2026-11-30T19:00:00Z", "status": "ok", "failure": None,
            },
        }
        for question_id, record in self.rows.items():
            (records / f"{question_id}.json").write_text(
                json.dumps(record, sort_keys=True, separators=(",", ":")), encoding="utf-8"
            )
        return server_http.build_app(records, web)

    def test_root_and_files_under_web_are_served_verbatim(self):
        with tempfile.TemporaryDirectory() as folder:
            app = self.make_app(folder)
            web = Path(folder) / "web"
            for target, name in [("/", "index.html"), ("/index.html", "index.html"),
                                 ("/app.js", "app.js"), ("/report/render.mjs", "report/render.mjs")]:
                with self.subTest(target=target):
                    status, _, body = request(app, "GET", target)
                    self.assertEqual(status, 200)
                    self.assertEqual(body, (web / name).read_bytes())

    def test_record_ids_questions_and_statuses_are_newest_first(self):
        with tempfile.TemporaryDirectory() as folder:
            app = self.make_app(folder)
            status, headers, body = request(app, "GET", "/api/records")
            self.assertEqual(status, 200)
            self.assertTrue(headers.get(b"content-type", b"").startswith(b"application/json"))
            payload = json.loads(body)
            self.assertIsInstance(payload, list)
            self.assertEqual(
                [(item["id"], item["question"], item["status"]) for item in payload],
                [("q-new", "New question", "ok"), ("q-old", "Old question", "failed")],
            )

    def test_record_by_id_is_exact_and_an_unknown_id_is_404(self):
        with tempfile.TemporaryDirectory() as folder:
            app = self.make_app(folder)
            status, _, body = request(app, "GET", "/api/record/q-new")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), self.rows["q-new"])
            status, _, body = request(app, "GET", "/api/record/not-there")
            self.assertEqual(status, 404)
            self.assertNotIn(b"New question", body)

    def test_post_other_methods_and_other_paths_are_refused(self):
        cases = [
            ("POST", "/", 405), ("POST", "/app.js", 405),
            ("POST", "/api/records", 405), ("POST", "/api/record/q-new", 405),
            ("PUT", "/api/records", 405), ("DELETE", "/api/record/q-new", 405),
            ("GET", "/api/unknown", 404), ("GET", "/api/record/q-new/extra", 404),
            ("GET", "/not-a-file", 404),
        ]
        with tempfile.TemporaryDirectory() as folder:
            app = self.make_app(folder)
            for method, target, expected in cases:
                with self.subTest(method=method, target=target):
                    status, _, _ = request(app, method, target)
                    self.assertEqual(status, expected)

    def test_path_traversal_out_of_web_or_records_is_refused(self):
        targets = [
            "/../outside.txt",
            "/%2e%2e/outside.txt",
            "/%2E%2E%2Foutside.txt",
            "/report/%2e%2e/%2e%2e/outside.txt",
            "/api/record/%2e%2e%2foutside",
            "/api/record/..%2f..%2foutside",
        ]
        with tempfile.TemporaryDirectory() as folder:
            app = self.make_app(folder)
            for target in targets:
                with self.subTest(target=target):
                    status, _, body = request(app, "GET", target)
                    self.assertEqual(status, 404)
                    self.assertNotIn(b"outside-secret", body)


if __name__ == "__main__":
    unittest.main()
