"""EM5 bounds query embedding independently of passage indexing."""
import json
import os
import unittest
from unittest.mock import patch

from filingqa import embed


PROVIDERS = (embed.OpenAIEmbedder, embed.VoyageEmbedder)


class ScriptedTransport:
    """Advance virtual time on each request and backoff, then return a valid HTTP reply."""

    def __init__(self, dims, replies=()):
        self.dims = dims
        self.replies = iter(replies)
        self.now = 0.0
        self.events = []

    def __call__(self, url, headers, body):
        self.events.append("request")
        duration, status = next(self.replies, (0, 429))
        self.now += duration
        if status == 200:
            return 200, json.dumps({"data": [{"index": 0, "embedding": [1] * self.dims}]}).encode()
        return status, b""

    def sleep(self, seconds):
        self.events.append(seconds)
        self.now += seconds


class QueryRetryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "OPENAI_API_KEY": "fake-openai", "VOYAGE_API_KEY": "fake-voyage",
        }))

    def request(self, provider, transport, kind):
        client = provider(transport=transport, sleeper=transport.sleep)
        with patch.object(embed.time, "monotonic", new=lambda: transport.now):
            return client.embed(["tariff"], kind)

    def test_query_retries_twice_on_persistent_throttling(self):
        """DELIBERATE PIN. Both providers make three attempts with one- and two-second waits."""
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                transport = ScriptedTransport(provider.dims)
                with self.assertRaises(embed.EmbedError):
                    self.request(provider, transport, "query")
                self.assertEqual(transport.events, ["request", 1, "request", 2, "request"])

    def test_document_throttling_keeps_the_provider_retry_schedule(self):
        """DELIBERATE PIN. Passage indexing gets six OpenAI attempts and nine Voyage attempts."""
        for provider, waits in ((embed.OpenAIEmbedder, [1, 2, 4, 8, 16]),
                                (embed.VoyageEmbedder, [1, 2, 4, 8, 16, 30, 30, 30])):
            with self.subTest(provider=provider.name):
                transport = ScriptedTransport(provider.dims)
                with self.assertRaises(embed.EmbedError):
                    self.request(provider, transport, "passage")
                expected = ["request"]
                for delay in waits:
                    expected.extend([delay, "request"])
                self.assertEqual(transport.events, expected)

    def test_query_request_timeout(self):
        """DELIBERATE PIN. A valid reply just inside five seconds serves, a late one fails."""
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                timely = ScriptedTransport(provider.dims, [(4.9, 200)])
                self.assertEqual(self.request(provider, timely, "query").shape, (1, provider.dims))
                late = ScriptedTransport(provider.dims, [(5.1, 200)])
                with self.assertRaises(embed.EmbedError) as caught:
                    self.request(provider, late, "query")
                self.assertEqual(str(caught.exception), "embedding network error")

    def test_query_backoff_and_requests_share_the_overall_cap(self):
        """DELIBERATE PIN. Two sub-five-second requests can exceed the eight-second budget."""
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                timely = ScriptedTransport(provider.dims, [(4, 429), (2.5, 200)])
                self.assertEqual(self.request(provider, timely, "query").shape, (1, provider.dims))
                late = ScriptedTransport(provider.dims, [(4, 429), (3.5, 200)])
                with self.assertRaises(embed.EmbedError):
                    self.request(provider, late, "query")

    def test_persistent_throttling_cannot_sleep_past_the_overall_budget(self):
        """DELIBERATE PIN. With 7.5 s spent, a full two-second backoff would exceed the cap."""
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                transport = ScriptedTransport(provider.dims, [(4.5, 429), (2, 429)])
                with self.assertRaises(embed.EmbedError):
                    self.request(provider, transport, "query")
                self.assertLessEqual(transport.now, 8.1)

    def test_unresponsive_endpoint_uses_the_query_request_timeout(self):
        """DELIBERATE PIN. A socket with no reply times out and surfaces as an embedding error."""
        for provider in PROVIDERS:
            with self.subTest(provider=provider.name):
                clock = ScriptedTransport(provider.dims)
                timeouts = []

                class UnresponsiveEndpoint:
                    def open(self, request, *, timeout):
                        timeouts.append(timeout)
                        clock.now += timeout
                        raise TimeoutError("no response")

                # Exercise the normal HTTP adapter with an in-memory urllib endpoint.
                with (patch.object(embed, "build_opener", return_value=UnresponsiveEndpoint()),
                      patch.object(embed.time, "monotonic", new=lambda: clock.now)):
                    client = provider(sleeper=clock.sleep)
                    with self.assertRaises(embed.EmbedError) as caught:
                        client.embed(["tariff"], "query")
                self.assertEqual(str(caught.exception), "embedding network error")
                self.assertTrue(timeouts)
                self.assertAlmostEqual(timeouts[0], 5.0)
                self.assertLessEqual(clock.now, 8.1)
