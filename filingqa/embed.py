import re
from hashlib import sha256

import numpy as np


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
