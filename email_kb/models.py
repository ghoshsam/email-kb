"""Canonical data structures shared across all sources and pipeline stages.

`CanonicalMessage` is the single record both the Graph and PST adapters emit,
keyed by RFC ``Message-ID`` so the same email from either source dedups to one.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from typing import Any, Literal, Optional

Source = Literal["graph", "pst"]


@dataclass
class CanonicalMessage:
    message_id: str                       # RFC Message-ID (Graph internetMessageId == PST Message-ID)
    source: Source
    mailbox: str
    subject: str = ""
    body: str = ""                        # raw body (plain preferred; HTML->text upstream)
    from_addr: str = ""
    to_addrs: list[str] = field(default_factory=list)
    cc_addrs: list[str] = field(default_factory=list)
    sent_at: str = ""                     # ISO-8601
    conversation_id: Optional[str] = None
    in_reply_to: Optional[str] = None
    references: list[str] = field(default_factory=list)
    folder: Optional[str] = None
    attachments: list[dict] = field(default_factory=list)  # {name, size} only in v1
    source_refs: list[str] = field(default_factory=list)   # provenance: ["graph:userId/msgId", "pst:archive.pst"]
    cleaned_body: str = ""                # filled by processing.clean

    def key(self) -> str:
        """Storage-safe key derived from message_id (or a fallback hash)."""
        mid = self.message_id or self.fallback_id()
        return hashlib.sha256(mid.encode("utf-8", "ignore")).hexdigest()

    def fallback_id(self) -> str:
        """A7 fallback when Message-ID is missing: from+subject+timestamp+body-prefix hash."""
        basis = f"{self.from_addr}|{self.subject}|{self.sent_at}|{self.body[:256]}"
        return "synth:" + hashlib.sha256(basis.encode("utf-8", "ignore")).hexdigest()[:32]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ActionItem:
    text: str
    owner: Optional[str] = None
    due: Optional[str] = None


@dataclass
class ExtractedKnowledge:
    message_id: str
    conversation_id: Optional[str]
    source: Source
    source_refs: list[str]
    mailbox: str
    customer: dict = field(default_factory=dict)     # {name, org, email}
    topic: str = ""
    objections: list[str] = field(default_factory=list)
    outcome: str = "none"                             # won|lost|pending|info|none
    action_items: list[dict] = field(default_factory=list)
    sentiment: str = "neutral"                        # positive|neutral|negative
    summary: str = ""
    participants: list[str] = field(default_factory=list)
    sent_at: str = ""
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Chunk:
    id: str
    message_id: str
    conversation_id: Optional[str]
    source: Source
    mailbox: str
    chunk_type: Literal["body", "summary"]
    text: str
    customer_org: str = ""
    topic: str = ""
    sentiment: str = ""
    sent_at: str = ""
    dense: Optional[list[float]] = None
    sparse: Optional[dict[int, float]] = None         # {token_id: weight}
