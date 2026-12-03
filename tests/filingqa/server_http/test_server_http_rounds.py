"""HT12. POST /api/ask checks `rounds` and hands a valid one to the asker."""

from filingqa.tools import Scope
from tests.filingqa.server_http import test_server_http_s3 as s3


class RecordingAsker(s3.FakeAsker):
    """Keeps the rounds each start was given; None means the argument was not passed."""

    def __init__(self):
        super().__init__()
        self.rounds = []

    def start(self, question, scope, submission_id, rounds=None):
        self.rounds.append(rounds)
        return super().start(question, scope, submission_id)


class AskRoundsTests(s3.AppTestCase):
    def setUp(self):
        super().setUp()
        self.asker = RecordingAsker()

    def test_bad_rounds_are_refused_and_nothing_starts(self):
        app = self.app()
        for rounds in (True, False, 0, 6, -1, 2.5, "3", [3], {"n": 3}):
            with self.subTest(rounds=rounds):
                response = s3.post(app, "/api/ask", self.body(rounds=rounds))
                value = self.refused(response, 400, "bad_rounds")
                self.assertEqual(value["message"], "Choose from 1 to 5 rounds.")
        self.assertEqual(self.asker.started, [])

    def test_valid_rounds_reach_the_asker(self):
        app = self.app()
        for rounds in (1, 2, 5):
            with self.subTest(rounds=rounds):
                self.asker.started.clear()
                body = self.body(rounds=rounds)
                self.assertEqual(self.json_of(s3.post(app, "/api/ask", body), 202),
                                 {"status": "pending", "submission_id": body["submission_id"]})
                self.assertEqual(self.asker.started, [
                    (s3.QUESTION, Scope(("AAA", "BBB"), ("10-K",)), body["submission_id"]),
                ])
                self.assertEqual(self.asker.rounds[-1], rounds)

    def test_omitted_or_null_rounds_pass_no_value(self):
        app = self.app()
        for rounds in (..., None):
            with self.subTest(rounds=rounds):
                self.assertEqual(self.json_of(s3.post(app, "/api/ask", self.body(rounds=rounds)), 202)["status"],
                                 "pending")
                self.assertIsNone(self.asker.rounds[-1])
