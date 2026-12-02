"""Query embeddings use their own short request timeout; index building keeps 30 s.

`build_opener` is replaced so the real `_http_transport` runs without a socket, and the
timeout each request is opened with is recorded. The retry counts of both policies are
pinned in test_embed_search_query_retry.py.
"""
import json
import os
import unittest
from unittest import mock

from filingqa import embed

PROVIDERS = (embed.OpenAIEmbedder, embed.VoyageEmbedder)


class Reply:
    status = 200

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class RecordingOpener:
    def __init__(self, dims, rows=1):
        self.body = json.dumps({"data": [
            {"index": row, "embedding": [1] * dims} for row in range(rows)
        ]}).encode()
        self.timeouts = []

    def open(self, request, timeout):
        self.timeouts.append(timeout)
        return Reply(self.body)


class RequestTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {
            "OPENAI_API_KEY": "fake-openai", "VOYAGE_API_KEY": "fake-voyage",
        }))

    def timeouts(self, provider, kind, rows=1):
        opener = RecordingOpener(provider.dims, rows)
        with mock.patch.object(embed, "build_opener", lambda *handlers: opener):
            vectors = provider().embed(["tariff"] * rows, kind)
        self.assertEqual(vectors.shape, (rows, provider.dims))
        return opener.timeouts

    def test_a_query_request_is_opened_with_at_most_five_seconds(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                timeout, = self.timeouts(provider, "query")
                self.assertGreater(timeout, 4.0)
                self.assertLessEqual(timeout, 5.0)

    def test_a_passage_request_keeps_the_thirty_second_timeout(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                self.assertEqual(self.timeouts(provider, "passage", rows=3), [30])

    def test_the_index_build_retry_limits_are_unchanged(self):
        self.assertEqual((embed.OpenAIEmbedder._retries, embed.VoyageEmbedder._retries), (5, 8))


if __name__ == "__main__":
    unittest.main()
