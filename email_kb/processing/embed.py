"""BGE-M3 embeddings (dense + sparse) for hybrid retrieval — runs locally."""
from __future__ import annotations

from typing import List

from ..models import Chunk


class Embedder:
    def __init__(self, model_name: str = "BAAI/bge-m3", use_fp16: bool = True):
        from FlagEmbedding import BGEM3FlagModel
        self._model = BGEM3FlagModel(model_name, use_fp16=use_fp16)

    def embed_chunks(self, chunks: List[Chunk], batch_size: int = 32) -> List[Chunk]:
        texts = [c.text for c in chunks]
        if not texts:
            return chunks
        out = self._model.encode(
            texts, batch_size=batch_size,
            return_dense=True, return_sparse=True, return_colbert_vecs=False,
        )
        dense = out["dense_vecs"]
        sparse = out["lexical_weights"]  # list of {token_id(str): weight}
        for c, d, s in zip(chunks, dense, sparse):
            c.dense = [float(x) for x in d]
            c.sparse = {int(k): float(v) for k, v in s.items()}
        return chunks

    def embed_query(self, query: str):
        out = self._model.encode([query], return_dense=True, return_sparse=True)
        dense = [float(x) for x in out["dense_vecs"][0]]
        sparse = {int(k): float(v) for k, v in out["lexical_weights"][0].items()}
        return dense, sparse
