"""FastAPI service — the system boundary. Exposes BOTH:

  * REST  POST /retrieve   — the stable HTTP contract (spec §9)
  * MCP    /mcp            — Streamable HTTP MCP server for agentic consumers (spec §9.1)

Answer generation is out of scope; this returns chunks only.

Run: uvicorn email_kb.retrieval.api:app --host 0.0.0.0 --port 8080
 or: python -m email_kb.cli serve
"""
from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from typing import List, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from config import settings
from . import service

# MCP is optional — REST still works if the `mcp` package isn't installed.
try:
    from ..mcp_server import mcp as _mcp
    _mcp_app = _mcp.streamable_http_app()
    _HAVE_MCP = True
except Exception as _exc:  # noqa: BLE001
    _mcp = None
    _mcp_app = None
    _HAVE_MCP = False
    _MCP_ERR = str(_exc)


def _preload_models() -> None:
    """Load embedder + reranker at startup (deploy time) so the first request is
    fast and the service is warm before it accepts traffic. Weights come from the
    cached HF volume; no runtime download on a provisioned host."""
    try:
        service.get_retriever()
    except Exception as exc:  # noqa: BLE001 — don't block startup if models are absent
        print(f"[startup] model preload failed (will lazy-load on first request): {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _preload_models()
    # The MCP Streamable-HTTP session manager must run for the lifetime of the app.
    if _HAVE_MCP:
        async with _mcp.session_manager.run():
            yield
    else:
        yield


app = FastAPI(title="Email KB Retrieval API", version="0.2.0", lifespan=lifespan)

# --- Bearer-token auth (protects /retrieve and /mcp when tokens are configured) ---
_AUTH_TOKENS = settings.auth_token_set
_PROTECTED = ("/retrieve", "/mcp")


@app.middleware("http")
async def bearer_auth(request: Request, call_next):
    if _AUTH_TOKENS and request.url.path.startswith(_PROTECTED):
        header = request.headers.get("authorization", "")
        provided = header[7:].strip() if header[:7].lower() == "bearer " else ""
        if not (provided and any(hmac.compare_digest(provided, t) for t in _AUTH_TOKENS)):
            return JSONResponse(
                {"error": "unauthorized", "detail": "missing or invalid bearer token"},
                status_code=401, headers={"WWW-Authenticate": "Bearer"})
    return await call_next(request)


class Filters(BaseModel):
    customer_org: Optional[str] = None
    since: Optional[str] = None
    until: Optional[str] = None
    source: Optional[str] = None


class RetrieveRequest(BaseModel):
    query: str
    mailbox_scope: List[str] = []          # enforced ACL
    filters: Filters = Filters()
    top_k: int = 8


@app.post("/retrieve")
def retrieve(req: RetrieveRequest) -> dict:
    hits = service.search(
        req.query, top_k=req.top_k,
        mailbox_scope=req.mailbox_scope or None,
        customer_org=req.filters.customer_org,
        since=req.filters.since, until=req.filters.until, source=req.filters.source,
    )
    return {"chunks": [
        {"text": h["text"], "score": h["score"], "message_id": h["message_id"],
         "sent_at": h["sent_at"], "customer": h["customer_org"],
         "mailbox": h["mailbox"], "source": h["source"]}
        for h in hits]}


@app.get("/health")
def health() -> dict:
    return {"status": "ok",
            "mcp": "/mcp" if _HAVE_MCP else "unavailable",
            "auth": "bearer" if _AUTH_TOKENS else "open"}


# Mount the MCP server. streamable_http_path="/" means it serves exactly at /mcp.
if _HAVE_MCP:
    app.mount("/mcp", _mcp_app)
