"""HT11 (S8 C4). Exercise market and company-scoped requests through the in-process HTTP client."""

from uuid import UUID

from filingqa.asker import Asker
from filingqa.tools import Scope
from tests.filingqa.server_http import test_server_http_s3 as s3


class AskScopeTests(s3.AppTestCase):
    def assert_started(self, app, body, tickers):
        before = len(self.asker.started)
        response = s3.post(app, "/api/ask", body)
        self.assertEqual(self.json_of(response, 202), {
            "status": "pending", "submission_id": body["submission_id"],
        })
        self.assertEqual(self.asker.started[before:], [
            (body["question"], Scope(tickers, tuple(body["forms"])), body["submission_id"]),
        ])

    def test_market_scope(self):
        for mode in ("workflow", "loop", "retrieve"):
            app = self.app(options=dict(s3.OPTIONS, mode=mode))
            for name, tickers in (("absent", ...), ("null", None), ("empty", [])):
                with self.subTest(mode=mode, tickers=name):
                    body = self.body(tickers=tickers, forms=["10-Q", "10-K"],
                                     submission_id=f"{mode}-{name}")
                    self.assert_started(app, body, ())

    def test_market_period_and_generated_submission_id(self):
        app = self.app(options=dict(s3.OPTIONS, mode="workflow"))
        generated = set()
        for tickers in (..., None, []):
            for submission_id in (..., None):
                with self.subTest(tickers=tickers, submission_id=submission_id):
                    body = self.body(question="  What changed?  ", period="  fiscal 2025  ",
                                     tickers=tickers, forms=["10-K"], submission_id=submission_id)
                    before = len(self.asker.started)
                    answer = self.json_of(s3.post(app, "/api/ask", body), 202)
                    self.assertEqual(set(answer), {"status", "submission_id"})
                    self.assertEqual(answer["status"], "pending")
                    made = UUID(answer["submission_id"])
                    self.assertNotIn(made, generated)
                    generated.add(made)
                    self.assertEqual(self.asker.started[before:], [
                        ("What changed? Period: fiscal 2025.", Scope((), ("10-K",)),
                         answer["submission_id"]),
                    ])

    def test_market_retry_and_narrowed_followup_with_the_same_id(self):
        run = s3.HeldRun(self.saved)
        app = self.app(asker=Asker(run), options=dict(s3.OPTIONS, mode="workflow"))
        body = self.body(tickers=[])
        pending = {"status": "pending", "submission_id": body["submission_id"]}
        try:
            self.assertEqual(self.json_of(s3.post(app, "/api/ask", body), 202), pending)
            self.assertTrue(run.entered.wait(s3.WAIT))
            self.assertEqual(self.json_of(s3.post(app, "/api/ask", body), 202), pending)
            narrowed = dict(body, tickers=["BBB"])
            self.refused(s3.post(app, "/api/ask", narrowed), 409, "submission_reused")
        finally:
            run.release.set()
            for thread in run.threads:
                thread.join(s3.WAIT)
                self.assertFalse(thread.is_alive())
        self.assertEqual(run.calls, [(s3.QUESTION, Scope((), ("10-K",)), body["submission_id"])])

    def test_known_tickers(self):
        """DELIBERATE PIN. Keep every accepted size and the caller's ticker order."""
        self.thirteen_store()
        for limit, options in (
            (12, None),
            (2, dict(s3.OPTIONS, mode="workflow", limits=dict(s3.LIMITS, max_tickers=2))),
            (13, dict(s3.OPTIONS, limits=dict(s3.LIMITS, max_tickers=13))),
        ):
            app = self.app(options=options)
            for size in range(1, limit + 1):
                with self.subTest(limit=limit, size=size):
                    tickers = s3.THIRTEEN[1:size] + [s3.THIRTEEN[0]]
                    body = self.body(tickers=tickers, submission_id=f"narrow-{limit}-{size}")
                    self.assert_started(app, body, tuple(tickers))


class AskRefusalTests(s3.AppTestCase):
    def assert_error(self, app, changes, code, message, status=400, **details):
        response = s3.post(app, "/api/ask", self.body(**changes))
        self.assertEqual(self.json_of(response, status), {
            "error": code, "message": message, **details,
        })
        self.assertEqual(self.asker.started, [])

    def test_bad_tickers(self):
        """DELIBERATE PIN. Only a missing field, JSON null, or a list can mean no narrowing."""
        self.thirteen_store()
        for limit, options in (
            (12, None),
            (2, dict(s3.OPTIONS, limits=dict(s3.LIMITS, max_tickers=2))),
        ):
            app = self.app(options=options)
            cases = ("TA", "", {}, False, 0, ["TA", None], [["TA"]], ["TA", "TA"],
                     ["TA", "TB", "TA"], ["\ud800"], ["TA", "\udfff"], s3.THIRTEEN[:limit + 1])
            for tickers in cases:
                with self.subTest(limit=limit, tickers=tickers):
                    self.assert_error(app, {"tickers": tickers}, "bad_tickers",
                                      "Choose distinct companies within the company limit.")

    def test_unknown_ticker(self):
        """DELIBERATE PIN. Report the first unknown ticker exactly as submitted."""
        app = self.app()
        for tickers in (["ZZZ"], ["BBB", "ZZZ"]):
            with self.subTest(tickers=tickers):
                self.assert_error(app, {"tickers": tickers},
                                  "unknown_ticker", "Choose companies from the filing store.",
                                  ticker="ZZZ")
        for first in ("ZZZ", "aaa", " AAA", "GOOG", ""):
            with self.subTest(first=first):
                self.assert_error(app, {"tickers": ["BBB", first, "MISSING"], "forms": []},
                                  "unknown_ticker", "Choose companies from the filing store.",
                                  ticker=first)

    def test_validation_order(self):
        """DELIBERATE PIN. Check the body, question, ticker list, store and membership in order."""
        app = self.app(store=False)
        invalid = {"question": "", "tickers": ["MISSING", "MISSING"], "forms": []}
        self.assert_error(app, dict(invalid, mode="workflow"), "bad_json",
                          "Send a JSON object with only the supported fields.")
        self.assert_error(app, invalid, "bad_question", "Enter a question within the character limit.")
        self.assert_error(app, dict(invalid, question=s3.QUESTION), "bad_tickers",
                          "Choose distinct companies within the company limit.")
        self.assert_error(app, {"tickers": ["MISSING"], "forms": []}, "no_store",
                          "The filing store is unavailable.", status=503)
        self.assert_error(self.app(), dict(invalid, question=s3.QUESTION), "bad_tickers",
                          "Choose distinct companies within the company limit.")

    def test_market_scope_checks_store_and_fields(self):
        app = self.app()
        missing_store = self.app(store=False)
        later_errors = (
            ({"forms": ...}, "bad_forms",
             "Choose one or more distinct filing forms from the available options."),
            ({"forms": [], "period": "!", "submission_id": "x"}, "bad_forms",
             "Choose one or more distinct filing forms from the available options."),
            ({"period": "!", "submission_id": "x"}, "bad_period",
             "Use letters, digits, spaces, commas, slashes or hyphens within the period limit."),
            ({"submission_id": "x"}, "bad_submission_id",
             "Use 8 to 64 letters, digits or hyphens for the submission ID."),
        )
        for tickers in (..., None, []):
            for forms in (["10-K"], []):
                with self.subTest(tickers=tickers, forms=forms, error="no_store"):
                    self.assert_error(missing_store, {"tickers": tickers, "forms": forms}, "no_store",
                                      "The filing store is unavailable.", status=503)
            for changes, code, message in later_errors:
                with self.subTest(tickers=tickers, fields=changes, error=code):
                    self.assert_error(app, dict(changes, tickers=tickers), code, message)

    def test_market_scope_requires_a_question(self):
        """DELIBERATE PIN. The question is still required for an unscoped request."""
        app = self.app()
        for tickers in (..., None, []):
            with self.subTest(tickers=tickers):
                self.assert_error(app, {"tickers": tickers, "question": ...}, "bad_question",
                                  "Enter a question within the character limit.")

    def test_request_cannot_choose_mode(self):
        """DELIBERATE PIN. Even a valid server mode is an unsupported request field."""
        app = self.app(options=dict(s3.OPTIONS, mode="workflow"))
        self.assert_error(app, {"mode": "loop", "tickers": []}, "bad_json",
                          "Send a JSON object with only the supported fields.")


class OtherRouteTests(s3.AppTestCase):
    def test_existing_routes(self):
        """DELIBERATE PIN. Options, companies, saved records and the static page still answer."""
        app = self.app(options=dict(s3.OPTIONS, mode="workflow"))
        options = self.json_of(s3.get(app, "/api/options"), 200)
        self.assertEqual(set(options), {"asking", "mode", "model", "forms", "metrics", "limits", "examples"})
        self.assertIs(options["asking"], True)
        self.assertEqual((options["mode"], options["model"]), ("workflow", s3.OPTIONS["model"]))
        self.assertEqual(options["limits"], s3.LIMITS)
        self.assertEqual(options["forms"], ["10-K", "10-Q"])
        self.assertEqual(self.json_of(s3.get(app, "/api/companies"), 200),
                         {"companies": s3.COMPANIES, "named": True})
        self.assertEqual(self.json_of(s3.get(app, "/api/record/q-new"), 200), self.saved)
        status, _, body = s3.get(app, "/")
        self.assertEqual((status, body), (200, (self.web / "index.html").read_bytes()))
        self.assertEqual(self.asker.started, [])
