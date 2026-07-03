"""Ingestion source interface. Both Graph and PST adapters implement this so the
rest of the pipeline is source-agnostic."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterator

from ..models import CanonicalMessage


class SourceAdapter(ABC):
    #: "graph" | "pst"
    source: str

    @abstractmethod
    def iter_messages(self) -> Iterator[CanonicalMessage]:
        """Yield canonical messages from this source."""
        raise NotImplementedError
