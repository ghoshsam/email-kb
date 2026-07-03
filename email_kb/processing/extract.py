"""LLM knowledge extraction against a local OpenAI-compatible endpoint (vLLM/Ollama).

Emits an ExtractedKnowledge record per message/thread using constrained JSON output.
No email content leaves the on-prem boundary.
"""
from __future__ import annotations

import json

from openai import OpenAI

from ..models import CanonicalMessage, ExtractedKnowledge

_SCHEMA_HINT = """Return ONLY a JSON object with exactly these keys:
{
 "customer": {"name": str, "org": str, "email": str},
 "topic": str,
 "objections": [str],
 "outcome": "won"|"lost"|"pending"|"info"|"none",
 "action_items": [{"text": str, "owner": str|null, "due": str|null}],
 "sentiment": "positive"|"neutral"|"negative",
 "summary": str,
 "confidence": float (0..1)
}"""

_SYSTEM = (
    "You extract structured sales/support knowledge from a single email. "
    "Base every field ONLY on the email text. If unknown, use empty string / [] / \"none\". "
    + _SCHEMA_HINT
)


class Extractor:
    def __init__(self, base_url: str, api_key: str, model: str):
        self._client = OpenAI(base_url=base_url, api_key=api_key)
        self._model = model

    def extract(self, msg: CanonicalMessage) -> ExtractedKnowledge:
        user = (
            f"From: {msg.from_addr}\nTo: {', '.join(msg.to_addrs)}\n"
            f"Date: {msg.sent_at}\nSubject: {msg.subject}\n\n"
            f"{msg.cleaned_body or msg.body}"
        )
        data = self._call(user)
        return ExtractedKnowledge(
            message_id=msg.message_id or msg.fallback_id(),
            conversation_id=msg.conversation_id,
            source=msg.source,
            source_refs=msg.source_refs,
            mailbox=msg.mailbox,
            customer=data.get("customer", {}) or {},
            topic=data.get("topic", "") or "",
            objections=data.get("objections", []) or [],
            outcome=data.get("outcome", "none") or "none",
            action_items=data.get("action_items", []) or [],
            sentiment=data.get("sentiment", "neutral") or "neutral",
            summary=data.get("summary", "") or "",
            participants=list({msg.from_addr, *msg.to_addrs, *msg.cc_addrs} - {""}),
            sent_at=msg.sent_at,
            confidence=float(data.get("confidence", 0.0) or 0.0),
        )

    def _call(self, user: str) -> dict:
        try:
            resp = self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "system", "content": _SYSTEM},
                          {"role": "user", "content": user}],
                temperature=0,
                response_format={"type": "json_object"},
            )
            return json.loads(resp.choices[0].message.content)
        except Exception as exc:  # noqa: BLE001
            print(f"[extract] LLM error, returning empty record: {exc}")
            return {}
