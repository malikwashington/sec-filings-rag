import json
import os
import re
import time
from concurrent.futures import Future
from hashlib import sha256
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import numpy as np

from filingqa import canonical


class FakeEmbedder:
    def __init__(self, dims: int = 16, max_tokens: int = 512):
        self.name = f"fake-{dims}"
        self.dims = dims
        self.max_tokens = max_tokens

    def embed(self, texts, kind, usage=None) -> np.ndarray:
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


def _http_transport(url, headers, body, *, timeout=30):
    request = Request(url, data=body, headers=headers, method="POST")
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            return response.status, response.read()
    except HTTPError as error:
        with error:
            return error.code, b""


class _HTTPEmbedder:
    def __init__(self, transport=_http_transport, sleeper=time.sleep):
        self._transport = transport
        self._sleeper = sleeper
        self._key = None

    def embed(self, texts, kind, usage=None) -> np.ndarray:
        deadline = time.monotonic() + 8 if kind == "query" else None
        if usage is not None:
            usage.setdefault("calls", 0)
            usage.setdefault("tokens", 0)
        rows = np.empty((len(texts), self.dims), dtype=np.float32)
        if len(texts) == 0:
            return rows

        if self._key is None:
            key = os.environ.get(self._key_variable, "").strip(self._key_strip)
            if not key or any(not "!" <= character <= "~" for character in key):
                raise ValueError("no embedding key")
            self._key = key

        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        start = 0
        batch = []
        characters = 0
        for index, text in enumerate(texts):
            text = text or " "
            if batch and (len(batch) == self._max_inputs
                          or characters + len(text) > self._max_characters):
                self._embed_batch(batch, kind, headers, rows[start:index], deadline, usage)
                start = index
                batch = []
                characters = 0
            batch.append(text)
            characters += len(text)
        self._embed_batch(batch, kind, headers, rows[start:], deadline, usage)
        return rows

    def _query_request(self, headers, body, deadline):
        now = time.monotonic()
        request_deadline = min(now + 5, deadline)
        timeout = request_deadline - now
        if timeout <= 0:
            raise EmbedError("embedding network error")
        result = Future()

        def request():
            try:
                args = (self._endpoint, headers, body)
                if self._transport is _http_transport:
                    response = self._transport(*args, timeout=timeout)
                else:
                    response = self._transport(*args)
                result.set_result(response)
            except BaseException as error:
                result.set_exception(error)

        # Socket timeouts alone cannot bound DNS resolution or a slow response body.
        Thread(target=request, daemon=True).start()
        try:
            response = result.result(timeout=max(0, request_deadline - time.monotonic()))
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise EmbedError("embedding network error") from None
            raise
        except TimeoutError:
            raise EmbedError("embedding network error") from None
        if time.monotonic() >= request_deadline:
            raise EmbedError("embedding network error")
        return response

    def _embed_batch(self, batch, kind, headers, rows, deadline=None, usage=None):
        if kind == "query" and deadline is None:
            deadline = time.monotonic() + 8
        body = canonical(self._payload(batch, kind))
        retries = 2 if kind == "query" else self._retries
        for attempt in range(retries + 1):
            try:
                if deadline is None:
                    status, response = self._transport(self._endpoint, headers, body)
                else:
                    status, response = self._query_request(headers, body, deadline)
            except OSError:
                status = None

            if status == 200:
                if usage is not None:
                    usage["calls"] += 1
                self._read_vectors(response, rows, usage)
                return
            retryable = status is None or status == 429 or 500 <= status < 600
            delay = min(2 ** attempt, 30)
            if (not retryable or attempt == retries
                    or (deadline is not None and time.monotonic() + delay >= deadline)):
                if status is None:
                    raise EmbedError("embedding network error")
                raise EmbedError(f"embedding HTTP status {status}")
            self._sleeper(delay)

    def _read_vectors(self, response, rows, usage=None):
        try:
            result = json.loads(response)
            if usage is not None and usage["tokens"] is not None:
                reported = result.get("usage") if isinstance(result, dict) else None
                tokens = reported.get("total_tokens") if isinstance(reported, dict) else None
                usage["tokens"] = usage["tokens"] + tokens if type(tokens) is int else None
            data = result["data"]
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


class OpenAIEmbedder(_HTTPEmbedder):
    name = "text-embedding-3-small"
    dims = 512
    max_tokens = 8191
    _endpoint = "https://api.openai.com/v1/embeddings"
    _key_variable = "OPENAI_API_KEY"
    _key_strip = None
    _max_inputs = 256
    _max_characters = 250_000
    _retries = 5

    def _payload(self, batch, kind):
        return {"model": self.name, "dimensions": self.dims, "input": batch}


class VoyageEmbedder(_HTTPEmbedder):
    name = "voyage-4-large"
    dims = 1024
    max_tokens = 32_000
    _endpoint = "https://api.voyageai.com/v1/embeddings"
    _key_variable = "VOYAGE_API_KEY"
    _key_strip = " \t\r\n"
    _max_inputs = 64
    _max_characters = 100_000
    _retries = 8

    def _payload(self, batch, kind):
        input_type = "query" if kind == "query" else "document"
        return {"model": self.name, "input": batch, "input_type": input_type}


def load_embedder(name: str):
    if name == "fake":
        return FakeEmbedder()
    match = re.fullmatch(r"fake-0*([1-9][0-9]*)", name)
    if match:
        return FakeEmbedder(int(match[1]))
    if name == OpenAIEmbedder.name:
        return OpenAIEmbedder()
    if name == VoyageEmbedder.name:
        return VoyageEmbedder()
    raise ValueError(f"unknown embedder: {name}")
