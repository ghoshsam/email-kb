"""Thread reconstruction — group messages into conversations and order by time."""
from __future__ import annotations

from collections import defaultdict
from typing import Iterable

from ..models import CanonicalMessage


def group_threads(messages: Iterable[CanonicalMessage]) -> dict[str, list[CanonicalMessage]]:
    """Group by conversation_id, falling back to References/In-Reply-To, then subject."""
    threads: dict[str, list[CanonicalMessage]] = defaultdict(list)
    for m in messages:
        key = m.conversation_id
        if not key and m.references:
            key = m.references[0]
        if not key and m.in_reply_to:
            key = m.in_reply_to
        if not key:
            key = "subj:" + _norm_subject(m.subject)
        threads[key].append(m)
    for key in threads:
        threads[key].sort(key=lambda x: x.sent_at or "")
    return threads


def _norm_subject(subject: str) -> str:
    import re
    return re.sub(r"^\s*(re|fw|fwd)\s*:\s*", "", (subject or "").strip(), flags=re.I).lower()
