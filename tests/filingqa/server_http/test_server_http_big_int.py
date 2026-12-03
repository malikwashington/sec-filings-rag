"""HT5: a valid JSON body with an over-long integer is judged on its fields, not refused as bad JSON."""

import json
import unittest

from tests.filingqa.server_http import test_server_http_s3 as s3

# Past Python's default 4,300-digit limit for int(), yet well under the 16,384-byte body limit.
HUGE = "1" * 5000


class BigIntegerTests(s3.AppTestCase):
    def raw_body(self, field):
        body = self.body()
        body[field] = "@"
        text = json.dumps(body)
        return text.replace('"@"', HUGE).encode("utf-8")

    def test_huge_integer_question_is_a_question_error(self):
        response = s3.post(self.app(), "/api/ask", raw=self.raw_body("question"))
        self.refused(response, 400, "bad_question")

    def test_huge_integer_rounds_is_a_rounds_error(self):
        response = s3.post(self.app(), "/api/ask", raw=self.raw_body("rounds"))
        self.refused(response, 400, "bad_rounds")

    def test_negative_huge_integer_rounds_is_a_rounds_error(self):
        raw = self.raw_body("rounds").replace(HUGE.encode(), b"-" + HUGE.encode())
        self.refused(s3.post(self.app(), "/api/ask", raw=raw), 400, "bad_rounds")

    def test_malformed_json_is_still_bad_json(self):
        raw = self.raw_body("question")[:-1]
        self.refused(s3.post(self.app(), "/api/ask", raw=raw), 400, "bad_json")


if __name__ == "__main__":
    unittest.main()
