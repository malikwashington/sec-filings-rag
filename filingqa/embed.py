import json
import os
import re
import time
from hashlib import sha256
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import numpy as np

from filingqa import canonical


class FakeEmbedder:
    def __init__(self, dims: int = 16, max_tokens: int = 512):
        self.name = f"fake-{dims}"
        self.dims = dims
        self.max_tokens = max_tokens

    def embed(self, texts, kind) -> np.ndarray:
        if kind not in ("passage", "query"):
            raise ValueError(f"unknown kind: {kind}")

        rows = np.zeros((len(texts), self.dims), dtype=np.float32)
        for row, text in zip(rows, texts):
            tokens = re.findall(r"[^\W_]+", text.lower())
            for token in tokens[:self.max_tokens]:
                digest = sha256(token.encode("utf-8")).digest()
                position = int.from_bytes(digest[:4], "big") % self.dims
                row[position] += 1.0 if digest[4] % 2 == 0 else -1.0
            length = np.linalg.norm(row)
            if length:
                row /= length
        return rows


class EmbedError(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the bearer token on the embeddings endpoint.
        return None


def _http_transport(url, headers, body):
    request = Request(url, data=body, headers=headers, method="POST")
    try:
        with build_opener(_NoRedirect()).open(request, timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        with error:
            return error.code, b""


class OpenAIEmbedder:
    name = "text-embedding-3-small"
    dims = 512
    max_tokens = 8191

    def __init__(self, transport=_http_transport, sleeper=time.sleep):
        self._transport = transport
        self._sleeper = sleeper
        self._key = None

    def embed(self, texts, kind) -> np.ndarray:
        rows = np.empty((len(texts), self.dims), dtype=np.float32)
        if len(texts) == 0:
            return rows

        if self._key is None:
            key = os.environ.get("OPENAI_API_KEY", "").strip()
            if not key or any(not "!" <= character <= "~" for character in key):
                raise ValueError("no embedding key")
            self._key = key

        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        start = 0
        batch = []
        characters = 0
        for index, text in enumerate(texts):
            text = text or " "
            if batch and (len(batch) == 256 or characters + len(text) > 250_000):
                self._embed_batch(batch, headers, rows[start:index])
                start = index
                batch = []
                characters = 0
            batch.append(text)
            characters += len(text)
        self._embed_batch(batch, headers, rows[start:])
        return rows

    def _embed_batch(self, batch, headers, rows):
        body = canonical({"model": self.name, "dimensions": self.dims, "input": batch})
        for attempt in range(6):
            try:
                status, response = self._transport(
                    "https://api.openai.com/v1/embeddings", headers, body
                )
            except OSError:
                status = None

            if status == 200:
                self._read_vectors(response, rows)
                return
            retryable = status is None or status == 429 or 500 <= status < 600
            if not retryable or attempt == 5:
                if status is None:
                    raise EmbedError("embedding network error")
                raise EmbedError(f"embedding HTTP status {status}")
            self._sleeper(min(2 ** attempt, 30))

    def _read_vectors(self, response, rows):
        try:
            data = json.loads(response)["data"]
            if not isinstance(data, list) or len(data) != len(rows):
                raise EmbedError("bad vectors")
            seen = set()
            for item in data:
                index = item["index"]
                if type(index) is not int or not 0 <= index < len(rows) or index in seen:
                    raise EmbedError("bad vectors")
                values = item["embedding"]
                if not isinstance(values, list) or len(values) != self.dims:
                    raise EmbedError("bad vectors")
                if any(type(value) not in (int, float) for value in values):
                    raise EmbedError("bad vectors")
                vector = np.asarray(values, dtype=np.float64)
                if not np.isfinite(vector).all():
                    raise EmbedError("bad vectors")
                scale = np.max(np.abs(vector))
                if scale:
                    vector /= scale
                    vector /= np.linalg.norm(vector)
                rows[index] = vector
                seen.add(index)
        except (ValueError, TypeError, KeyError, OverflowError):
            raise EmbedError("bad vectors") from None


def load_embedder(name: str):
    if name == "fake":
        return FakeEmbedder()
    match = re.fullmatch(r"fake-0*([1-9][0-9]*)", name)
    if match:
        return FakeEmbedder(int(match[1]))
    if name == OpenAIEmbedder.name:
        return OpenAIEmbedder()
    raise ValueError(f"unknown embedder: {name}")
