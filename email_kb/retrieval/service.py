"""Shared retrieval service — a single lazily-built retriever reused by both the
REST API (`api.py`) and the MCP server (`email_kb.mcp_server`). Keeps heavy models
(embedder + reranker) loaded once per process.
"""
from __future__ import annotations

import hashlib
from typing import List, Optional

from config import settings

_retriever = None
_raw_store = None


def get_retriever():
    global _retriever
    if _retriever is None:
        from ..processing.embed import Embedder
        from ..vectordb.qdrant_store import QdrantStore
        from .retriever import Retriever
        embedder = Embedder(settings.embed_model, settings.embed_use_fp16)
        store = QdrantStore(settings.qdrant_url, settings.qdrant_api_key,
                            settings.qdrant_collection)
        _retriever = Retriever(embedder, store, settings.rerank_model,
                               settings.embed_use_fp16)
    return _retriever


def _get_raw_store():
    global _raw_store
    if _raw_store is None:
        from ..store.raw_store import RawStore
        s3 = dict(endpoint_url=settings.s3_endpoint_url,
                  aws_access_key_id=settings.s3_access_key,
                  aws_secret_access_key=settings.s3_secret_key)
        _raw_store = RawStore(settings.raw_store_backend, settings.raw_store_local_dir,
                              s3, settings.s3_bucket)
    return _raw_store


def search(query: str, top_k: int = 8, mailbox_scope: Optional[List[str]] = None,
           customer_org: Optional[str] = None, since: Optional[str] = None,
           until: Optional[str] = None, source: Optional[str] = None) -> list[dict]:
    """Hybrid search + rerank. Returns a list of chunk dicts (see api/mcp callers).

    ACL: if `mcp_mailbox_allowlist` is configured, the effective scope is the
    intersection of the requested scope and the allowlist (never wider).
    """
    allow = settings.mcp_allowlist
    if allow:
        mailbox_scope = [m for m in (mailbox_scope or allow) if m in allow] or allow
    hits = get_retriever().retrieve(
        query, top_k=top_k, mailbox_scope=mailbox_scope,
        customer_org=customer_org, since=since, until=until, source=source)
    return [{
        "text": h.get("text", ""),
        "score": h.get("rerank_score", h.get("score", 0.0)),
        "message_id": h.get("message_id", ""),
        "sent_at": h.get("sent_at", ""),
        "customer_org": h.get("customer_org", ""),
        "topic": h.get("topic", ""),
        "mailbox": h.get("mailbox", ""),
        "source": h.get("source", ""),
        "chunk_type": h.get("chunk_type", ""),
    } for h in hits]


def get_context(message_id: str) -> Optional[dict]:
    """Fetch the full canonical message from the raw archive by Message-ID."""
    key = hashlib.sha256(message_id.encode("utf-8", "ignore")).hexdigest()
    msg = _get_raw_store().get(key)
    return msg.to_dict() if msg else None
