"""Qdrant store — named dense + sparse vectors, hybrid search with RRF fusion,
payload filtering for per-mailbox ACL."""
from __future__ import annotations

from typing import List, Optional

from qdrant_client import QdrantClient, models

from ..models import Chunk

_DENSE_DIM = 1024  # BGE-M3


class QdrantStore:
    def __init__(self, url: str, api_key: str = "", collection: str = "email_chunks"):
        self._c = QdrantClient(url=url, api_key=api_key or None)
        self._coll = collection

    def ensure_collection(self, dim: int = _DENSE_DIM) -> None:
        if self._c.collection_exists(self._coll):
            return
        self._c.create_collection(
            collection_name=self._coll,
            vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
            sparse_vectors_config={"sparse": models.SparseVectorParams()},
        )
        for field in ("mailbox", "source", "customer_org", "sentiment", "message_id"):
            self._c.create_payload_index(self._coll, field, models.PayloadSchemaType.KEYWORD)
        self._c.create_payload_index(self._coll, "sent_at", models.PayloadSchemaType.DATETIME)

    def upsert(self, chunks: List[Chunk]) -> None:
        points = []
        for c in chunks:
            if c.dense is None:
                continue
            points.append(models.PointStruct(
                id=c.id,
                vector={
                    "dense": c.dense,
                    "sparse": models.SparseVector(
                        indices=list((c.sparse or {}).keys()),
                        values=list((c.sparse or {}).values())),
                },
                payload={
                    "message_id": c.message_id, "conversation_id": c.conversation_id,
                    "source": c.source, "mailbox": c.mailbox, "chunk_type": c.chunk_type,
                    "text": c.text, "customer_org": c.customer_org, "topic": c.topic,
                    "sentiment": c.sentiment, "sent_at": c.sent_at,
                },
            ))
        if points:
            self._c.upsert(self._coll, points=points)

    def hybrid_search(self, dense, sparse: dict, top_k: int = 50,
                      mailbox_scope: Optional[List[str]] = None,
                      customer_org: Optional[str] = None,
                      since: Optional[str] = None, until: Optional[str] = None,
                      source: Optional[str] = None) -> list[dict]:
        must = []
        if mailbox_scope:
            must.append(models.FieldCondition(key="mailbox",
                        match=models.MatchAny(any=mailbox_scope)))
        if customer_org:
            must.append(models.FieldCondition(key="customer_org",
                        match=models.MatchValue(value=customer_org)))
        if source:
            must.append(models.FieldCondition(key="source",
                        match=models.MatchValue(value=source)))
        if since or until:
            must.append(models.FieldCondition(key="sent_at", range=models.DatetimeRange(
                gte=since or None, lte=until or None)))
        flt = models.Filter(must=must) if must else None

        res = self._c.query_points(
            self._coll,
            prefetch=[
                models.Prefetch(query=dense, using="dense", limit=top_k, filter=flt),
                models.Prefetch(
                    query=models.SparseVector(indices=list(sparse.keys()),
                                              values=list(sparse.values())),
                    using="sparse", limit=top_k, filter=flt),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=top_k,
        ).points
        return [{"score": p.score, **(p.payload or {})} for p in res]

    def delete_by_message_id(self, message_id: str) -> None:
        self._c.delete(self._coll, points_selector=models.Filter(
            must=[models.FieldCondition(key="message_id",
                  match=models.MatchValue(value=message_id))]))
