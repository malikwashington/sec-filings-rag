"""Rebuild audit item 10: what an index build costs.

`index.estimate` counts what a build would send, `index.build(usage=...)` hands the
provider's counts back, `filingqa index` reports them with the cost that
`record.embedding_cost_usd` gives (the code record.cost.embeddings uses), and
`record.embedding_cost_usd` prices tokens from prices.json. No test opens a socket: the
Voyage embedder runs on a fake transport with a made-up key."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import cli, embed, index, record  # noqa: E402
from tests.support.s1b import SCORER_FILINGS, build_store  # noqa: E402

TOKENS_PER_CALL = 1000


def voyage_transport(calls):
    """A transport answering every batch with unit vectors and TOKENS_PER_CALL tokens."""
    def transport(url, headers, body):
        texts = json.loads(body)["input"]
        calls.append(len(texts))
        data = [{"index": i, "embedding": [1.0] + [0.0] * (embed.VoyageEmbedder.dims - 1)}
                for i in range(len(texts))]
        return 200, json.dumps({"data": data, "usage": {"total_tokens": TOKENS_PER_CALL}}).encode()
    return transport


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = build_store(self.folder / "store.sqlite", SCORER_FILINGS)
        self.out = self.folder / "index.bin"
        environment = mock.patch.dict(os.environ, {"VOYAGE_API_KEY": "made-up-key"})
        environment.start()
        self.addCleanup(environment.stop)


class Estimate(Case):
    def test_it_counts_the_passages_and_characters_a_build_sends(self):
        sent = []

        class Recording(embed.FakeEmbedder):
            def embed(self, texts, kind, usage=None):
                sent.extend(texts)
                return super().embed(texts, kind)

        counts = index.estimate(self.store)
        index.build(self.store, self.out, Recording(16))
        self.assertEqual(counts["passages"], len(sent))
        self.assertEqual(counts["characters"], sum(len(text) for text in sent))
        self.assertEqual(counts["estimated_tokens"],
                         -(-counts["characters"] // index.CHARACTERS_PER_TOKEN))

    def test_it_embeds_nothing_and_writes_nothing(self):
        index.estimate(self.store)
        self.assertFalse(self.out.exists())


class BuildUsage(Case):
    def test_usage_is_handed_to_the_embedder_and_filled_by_the_provider(self):
        calls = []
        usage = {"calls": 0, "tokens": 0}
        index.build(self.store, self.out, embed.VoyageEmbedder(transport=voyage_transport(calls)), usage=usage)
        self.assertEqual(usage, {"calls": len(calls), "tokens": TOKENS_PER_CALL * len(calls)})
        self.assertGreater(len(calls), 0)

    def test_without_usage_the_embedder_is_called_with_two_arguments(self):
        class TwoArguments(embed.FakeEmbedder):
            def embed(self, texts, kind):
                return super().embed(texts, kind)

        report = index.build(self.store, self.out, TwoArguments(16))
        self.assertEqual(report["passages"], index.estimate(self.store)["passages"])


class Price(unittest.TestCase):
    def test_voyage_is_priced_from_prices_json(self):
        rate = json.loads((ROOT / "filingqa" / "resources" / "prices.json").read_text())["voyage-4-large"]["input"]
        self.assertEqual(rate, "0.12")
        self.assertEqual(record.embedding_cost_usd("voyage-4-large", 1_000_000), "0.120000")
        self.assertEqual(record.embedding_cost_usd("voyage-4-large", 1000), "0.000120")

    def test_a_model_with_no_price_has_no_cost(self):
        self.assertIsNone(record.embedding_cost_usd("fake-16", 1000))

    def test_the_record_cost_still_uses_it(self):
        entry = {"server_setup": {"embedding": {"provider": "voyage", "model": "voyage-4-large",
                                                "calls": 2, "tokens": 5000}}}
        self.assertEqual(record._embedding_cost([entry])["cost_usd"], record.embedding_cost_usd("voyage-4-large", 5000))


class Command(Case):
    def invoke(self, embedder_name, loaded):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(embed, "load_embedder", lambda name: loaded), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(["index", "--store", str(self.store), "--out", str(self.out), "--embedder", embedder_name])
        self.assertNotIn("made-up-key", stdout.getvalue() + stderr.getvalue())
        return code, json.loads(stdout.getvalue()) if code == 0 else None

    def test_the_report_gives_the_tokens_the_provider_reported_and_their_cost(self):
        calls = []
        code, report = self.invoke("voyage-4-large", embed.VoyageEmbedder(transport=voyage_transport(calls)))
        self.assertEqual(code, 0)
        tokens = TOKENS_PER_CALL * len(calls)
        self.assertEqual(report["embedding"], {"model": "voyage-4-large", "calls": len(calls), "tokens": tokens,
                                               "cost_usd": record.embedding_cost_usd("voyage-4-large", tokens)})

    def test_a_finished_index_built_again_costs_nothing(self):
        calls = []
        self.invoke("voyage-4-large", embed.VoyageEmbedder(transport=voyage_transport(calls)))
        code, report = self.invoke("voyage-4-large", embed.VoyageEmbedder(transport=voyage_transport(calls)))
        self.assertEqual((code, report["embedding"]["calls"], report["embedding"]["cost_usd"]), (0, 0, "0"))

    def test_a_fake_embedder_makes_no_calls_and_costs_nothing(self):
        code, report = self.invoke("fake", embed.FakeEmbedder(16))
        self.assertEqual((code, report["embedding"]),
                         (0, {"model": "fake-16", "calls": 0, "tokens": 0, "cost_usd": "0"}))

    def test_a_provider_that_reports_no_tokens_has_no_cost(self):
        def transport(url, headers, body):
            texts = json.loads(body)["input"]
            data = [{"index": i, "embedding": [1.0] + [0.0] * 1023} for i in range(len(texts))]
            return 200, json.dumps({"data": data}).encode()

        code, report = self.invoke("voyage-4-large", embed.VoyageEmbedder(transport=transport))
        self.assertEqual((code, report["embedding"]["tokens"], report["embedding"]["cost_usd"]), (0, None, None))


class FailingAfter:
    """A provider that counts calls and tokens into `usage`, then fails on call number k + 1."""
    name = "failing-after"
    dims = 16

    def __init__(self, k):
        self.k = k
        self.made = 0

    def embed(self, texts, kind, usage=None):
        if self.made == self.k:
            raise embed.EmbedError("provider down")
        self.made += 1
        usage["calls"] += 1
        usage["tokens"] += TOKENS_PER_CALL
        return np.ones((len(texts), self.dims), dtype=np.float32)


class FailedBuild(Case):
    def invoke(self, embedder):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(embed, "load_embedder", lambda name: embedder), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(["index", "--store", str(self.store), "--out", str(self.out),
                             "--embedder", "failing-after", "--batch", "1"])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_a_build_failing_after_some_calls_reports_what_was_spent_and_exits_1(self):
        code, stdout, stderr = self.invoke(FailingAfter(2))
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn(f"embedding calls made: 2, tokens: {2 * TOKENS_PER_CALL}", stderr)
        self.assertIn("provider down", stderr)

    def test_a_build_failing_on_the_first_call_prints_no_cost_line(self):
        code, _, stderr = self.invoke(FailingAfter(0))
        self.assertEqual(code, 1)
        self.assertNotIn("embedding calls made", stderr)
        self.assertIn("provider down", stderr)


if __name__ == "__main__":
    unittest.main()
