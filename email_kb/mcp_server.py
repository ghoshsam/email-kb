#!/usr/bin/env python3
"""MCP server exposing the on-prem Email Knowledge Base over Streamable HTTP.

This is the agentic-platform integration surface (spec §9.1). An MCP-speaking
consumer such as the OpenClaw agent platform connects to this server and calls its
tools to retrieve grounded email context. The server performs retrieval only — it
never generates answers, and no email content leaves the on-prem boundary.

Transport: Streamable HTTP, stateless JSON (simple to scale behind an agent platform).
Endpoint when mounted in the FastAPI app: ``http://<host>:8080/mcp``.
Standalone:  ``python -m email_kb.cli mcp``  ->  ``http://<host>:8081/mcp``.

Tools:
  - email_kb_search        : hybrid semantic + keyword search over the email corpus
  - email_kb_get_message   : fetch the full canonical message for a Message-ID
"""
from __future__ import annotations

import json
from enum import Enum
from typing import List, Optional

import anyio
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .retrieval import service

mcp = FastMCP(
    "email_kb_mcp",
    stateless_http=True,        # stateless JSON — simplest to scale behind an agent platform
    json_response=True,
    streamable_http_path="/",   # so it serves exactly at the mount point (…/mcp)
)


class SourceType(str, Enum):
    graph = "graph"
    pst = "pst"


class EmailSearchInput(BaseModel):
    """Input for email_kb_search."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(..., description="Natural-language question or keywords to search the "
                       "email history for (e.g. 'pricing objections from Contoso', "
                       "'renewal timeline for ACME').", min_length=2, max_length=1000)
    mailbox_scope: Optional[List[str]] = Field(
        default=None, max_length=50,
        description="ACL: restrict results to these mailbox addresses. The calling platform "
                    "MUST set this to the caller's authorized mailboxes. If omitted, all "
                    "mailboxes are searched (subject to the server's configured allowlist).")
    customer_org: Optional[str] = Field(
        default=None, max_length=200,
        description="Filter to a single customer organization (exact match on extracted org).")
    since: Optional[str] = Field(
        default=None,
        description="Only emails sent on/after this ISO-8601 date-time (e.g. '2025-01-01T00:00:00Z').")
    until: Optional[str] = Field(
        default=None, description="Only emails sent on/before this ISO-8601 date-time.")
    source: Optional[SourceType] = Field(
        default=None, description="Restrict to a single ingestion source: 'graph' or 'pst'.")
    top_k: int = Field(default=8, ge=1, le=50,
                       description="Maximum number of chunks to return after reranking.")

    @field_validator("query")
    @classmethod
    def _q(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("query cannot be empty")
        return v.strip()


class GetMessageInput(BaseModel):
    """Input for email_kb_get_message."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    message_id: str = Field(..., min_length=1, max_length=998,
                            description="RFC Message-ID of an email, as returned in a search "
                            "result's `message_id` field (e.g. '<abc123@contoso.com>').")


@mcp.tool(
    name="email_kb_search",
    annotations={
        "title": "Search Email Knowledge Base",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def email_kb_search(params: EmailSearchInput) -> str:
    """Search the on-prem email knowledge base and return the most relevant, cited chunks.

    Runs hybrid retrieval (dense + sparse) over the indexed email corpus, then a
    cross-encoder rerank, and returns the top matches with metadata for grounding.
    Use this FIRST to find relevant email content; then optionally call
    `email_kb_get_message` to pull a full message for any hit.

    Args:
        params (EmailSearchInput):
            - query (str): what to search for.
            - mailbox_scope (list[str] | None): ACL filter — the platform should set this.
            - customer_org (str | None): filter to one customer org.
            - since / until (str | None): ISO-8601 date bounds.
            - source ('graph' | 'pst' | None): restrict to one ingestion source.
            - top_k (int): number of results (1-50, default 8).

    Returns:
        str: JSON object:
        {
          "count": int,
          "results": [
            {
              "text": str,           # the chunk text to ground answers on
              "score": float,        # rerank relevance score (higher = better)
              "message_id": str,     # pass to email_kb_get_message for full context
              "sent_at": str,        # ISO-8601
              "customer_org": str,
              "topic": str,
              "mailbox": str,
              "source": "graph"|"pst",
              "chunk_type": "body"|"summary"
            }
          ]
        }
        On error: {"error": "<message>"}.

    Examples:
        - "What objections did Contoso raise about pricing?" -> query="Contoso pricing objections"
        - Scope to a rep's mailbox -> mailbox_scope=["sales@contoso.com"]
        - Only last quarter -> since="2026-04-01T00:00:00Z"
    """
    try:
        results = await anyio.to_thread.run_sync(
            lambda: service.search(
                query=params.query, top_k=params.top_k,
                mailbox_scope=params.mailbox_scope, customer_org=params.customer_org,
                since=params.since, until=params.until,
                source=params.source.value if params.source else None))
        return json.dumps({"count": len(results), "results": results}, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"search failed: {type(exc).__name__}: {exc}"})


@mcp.tool(
    name="email_kb_get_message",
    annotations={
        "title": "Get Full Email By Message-ID",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
async def email_kb_get_message(params: GetMessageInput) -> str:
    """Fetch the full canonical email for a Message-ID (typically from a search hit).

    Use after `email_kb_search` when a chunk looks relevant and you need the complete
    message — subject, participants, date, and cleaned body — to answer accurately.

    Args:
        params (GetMessageInput):
            - message_id (str): RFC Message-ID from a search result.

    Returns:
        str: JSON object with the message, or {"error": ...} / {"found": false} if absent:
        {
          "found": true,
          "message": {
            "message_id": str, "subject": str, "from_addr": str,
            "to_addrs": [str], "cc_addrs": [str], "sent_at": str,
            "mailbox": str, "source": "graph"|"pst", "conversation_id": str|null,
            "cleaned_body": str, "source_refs": [str]
          }
        }
    """
    try:
        msg = await anyio.to_thread.run_sync(lambda: service.get_context(params.message_id))
        if not msg:
            return json.dumps({"found": False,
                               "error": f"no message found for id {params.message_id}"})
        keep = ("message_id", "subject", "from_addr", "to_addrs", "cc_addrs", "sent_at",
                "mailbox", "source", "conversation_id", "cleaned_body", "source_refs")
        return json.dumps({"found": True, "message": {k: msg.get(k) for k in keep}},
                          ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"lookup failed: {type(exc).__name__}: {exc}"})


def run(host: str = "0.0.0.0", port: int = 8081) -> None:
    """Run the MCP server standalone over Streamable HTTP."""
    mcp.settings.host = host
    mcp.settings.port = port
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    run()
