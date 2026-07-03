"""Chunk a message body + attach its extracted summary as a separate retrievable unit."""
from __future__ import annotations

import hashlib
import re
from typing import Iterator

from ..models import Chunk, CanonicalMessage, ExtractedKnowledge

_TOKENS_PER_CHUNK = 400   # ~ words as a cheap proxy for tokens
_OVERLAP = 40


def _split_words(text: str, size: int, overlap: int) -> list[str]:
    words = re.findall(r"\S+", text)
    if not words:
        return []
    out, i = [], 0
    while i < len(words):
        out.append(" ".join(words[i:i + size]))
        i += size - overlap
    return out


def chunk_message(msg: CanonicalMessage, know: ExtractedKnowledge) -> Iterator[Chunk]:
    base = dict(
        message_id=msg.message_id or msg.fallback_id(),
        conversation_id=msg.conversation_id,
        source=msg.source,
        mailbox=msg.mailbox,
        customer_org=(know.customer or {}).get("org", ""),
        topic=know.topic,
        sentiment=know.sentiment,
        sent_at=msg.sent_at,
    )

    # summary chunk (high-signal, retrievable on its own)
    if know.summary:
        yield Chunk(id=_cid(base["message_id"], "summary", 0),
                    chunk_type="summary", text=know.summary, **base)

    # body chunks
    body = msg.cleaned_body or msg.body
    for idx, piece in enumerate(_split_words(body, _TOKENS_PER_CHUNK, _OVERLAP)):
        yield Chunk(id=_cid(base["message_id"], "body", idx),
                    chunk_type="body", text=piece, **base)


def _cid(message_id: str, kind: str, idx: int) -> str:
    return hashlib.sha256(f"{message_id}|{kind}|{idx}".encode()).hexdigest()[:32]
