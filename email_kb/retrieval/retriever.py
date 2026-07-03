"""Retriever: hybrid search in Qdrant, then cross-encoder rerank to top-k."""
from __future__ import annotations

from typing import List, Optional

from ..processing.embed import Embedder
from ..vectordb.qdrant_store import QdrantStore


class Retriever:
    def __init__(self, embedder: Embedder, store: QdrantStore, rerank_model: str,
                 use_fp16: bool = True):
        self._embedder = embedder
        self._store = store
        from FlagEmbedding import FlagReranker
        self._reranker = FlagReranker(rerank_model, use_fp16=use_fp16)

    def retrieve(self, query: str, top_k: int = 8, candidates: int = 50,
                 mailbox_scope: Optional[List[str]] = None, **filters) -> list[dict]:
        dense, sparse = self._embedder.embed_query(query)
        hits = self._store.hybrid_search(
            dense, sparse, top_k=candidates, mailbox_scope=mailbox_scope, **filters)
        if not hits:
            return []
        pairs = [[query, h["text"]] for h in hits]
        scores = self._reranker.compute_score(pairs, normalize=True)
        if not isinstance(scores, list):
            scores = [scores]
        for h, s in zip(hits, scores):
            h["rerank_score"] = float(s)
        hits.sort(key=lambda h: h["rerank_score"], reverse=True)
        return hits[:top_k]
