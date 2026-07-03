"""Cross-source dedup + tombstone (suppression) list.

The unifier for dual-source ingestion: the same email pulled by Graph and later
found in a PST is stored once. Purged messages are tombstoned so a later PST
re-import (or delayed Graph replay) cannot silently re-add them.
"""
from __future__ import annotations

import json
import os

from .models import CanonicalMessage


class DedupIndex:
    def __init__(self, state_dir: str = "./data/state"):
        os.makedirs(state_dir, exist_ok=True)
        self._seen_path = os.path.join(state_dir, "seen_ids.json")
        self._tomb_path = os.path.join(state_dir, "tombstones.json")
        self.seen: dict[str, list[str]] = self._load(self._seen_path)   # key -> provenance refs
        self.tombstones: set[str] = set(self._load(self._tomb_path, as_dict=False))

    @staticmethod
    def _load(path, as_dict=True):
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
        return {} if as_dict else []

    def _save(self):
        with open(self._seen_path, "w") as f:
            json.dump(self.seen, f)
        with open(self._tomb_path, "w") as f:
            json.dump(sorted(self.tombstones), f)

    def is_new(self, msg: CanonicalMessage) -> bool:
        """True if this message should be processed. Records provenance either way."""
        key = msg.key()
        if key in self.tombstones:
            return False  # erased — must not be re-added
        if key in self.seen:
            # already stored via another source: append provenance, skip reprocessing
            for ref in msg.source_refs:
                if ref not in self.seen[key]:
                    self.seen[key].append(ref)
            self._save()
            return False
        self.seen[key] = list(msg.source_refs)
        self._save()
        return True

    def tombstone(self, message_id_or_key: str) -> None:
        """Mark a message erased. Accepts a raw Message-ID or a precomputed key."""
        import hashlib
        key = message_id_or_key
        if not all(c in "0123456789abcdef" for c in key) or len(key) != 64:
            key = hashlib.sha256(message_id_or_key.encode("utf-8", "ignore")).hexdigest()
        self.tombstones.add(key)
        self.seen.pop(key, None)
        self._save()
