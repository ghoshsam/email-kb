"""End-to-end batch pipeline: ingest (dual-source) -> dedup -> raw store ->
clean -> extract -> chunk -> embed -> Qdrant. Source-agnostic downstream.
"""
from __future__ import annotations

from typing import Iterable

from config import settings
from .dedup import DedupIndex
from .ingest.base import SourceAdapter
from .models import CanonicalMessage
from .processing.clean import clean_body
from .processing.chunk import chunk_message
from .processing.embed import Embedder
from .processing.extract import Extractor
from .store.raw_store import RawStore
from .vectordb.qdrant_store import QdrantStore


class Pipeline:
    def __init__(self):
        s3_kwargs = dict(endpoint_url=settings.s3_endpoint_url,
                         aws_access_key_id=settings.s3_access_key,
                         aws_secret_access_key=settings.s3_secret_key)
        self.raw = RawStore(settings.raw_store_backend, settings.raw_store_local_dir,
                            s3_kwargs, settings.s3_bucket)
        self.dedup = DedupIndex()
        self.extractor = Extractor(settings.llm_base_url, settings.llm_api_key,
                                   settings.llm_model)
        self.embedder = Embedder(settings.embed_model, settings.embed_use_fp16)
        self.qdrant = QdrantStore(settings.qdrant_url, settings.qdrant_api_key,
                                  settings.qdrant_collection)
        self.qdrant.ensure_collection()

    def run(self, adapters: Iterable[SourceAdapter]) -> dict:
        stats = {"seen": 0, "new": 0, "indexed_chunks": 0, "deleted": 0}
        for adapter in adapters:
            for msg in adapter.iter_messages():
                stats["seen"] += 1
                if not self.dedup.is_new(msg):
                    continue
                stats["new"] += 1
                self.raw.put(msg)                          # immutable archive first
                stats["indexed_chunks"] += self._index(msg)
            # Graph delta deletions -> erasure + tombstone
            for mid in getattr(adapter, "deleted_message_ids", []):
                self.erase(mid)
                stats["deleted"] += 1
        return stats

    def _index(self, msg: CanonicalMessage) -> int:
        msg.cleaned_body = clean_body(msg.body, sender=msg.from_addr)
        know = self.extractor.extract(msg)
        chunks = list(chunk_message(msg, know))
        self.embedder.embed_chunks(chunks)
        self.qdrant.upsert(chunks)
        return len(chunks)

    def reindex_from_raw(self) -> dict:
        """Re-run extraction/embedding over the raw archive (e.g. after a model change)."""
        stats = {"reindexed": 0, "chunks": 0}
        for msg in self.raw.iter_all():
            if msg.key() in self.dedup.tombstones:
                continue
            stats["chunks"] += self._index(msg)
            stats["reindexed"] += 1
        return stats

    def erase(self, message_id: str) -> None:
        """GDPR/DPDP erasure: drop from vector store + raw store + tombstone."""
        self.qdrant.delete_by_message_id(message_id)
        import hashlib
        key = hashlib.sha256(message_id.encode("utf-8", "ignore")).hexdigest()
        self.raw.delete(key)
        self.dedup.tombstone(message_id)
