# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

On-prem RAG knowledge base over Microsoft 365 email. Two ingestion sources — **Microsoft Graph** (live/delta) and **PST files** (offline/backfill) — collapse into one canonical record, get cleaned/extracted/embedded, and land in Qdrant. The system's boundary is the **`/retrieve` REST endpoint and the `/mcp` MCP server**. Answer generation is explicitly out of scope; the system returns ranked chunks only. The local LLM is used solely for knowledge *extraction*, never for answering. Nothing leaves the on-prem host.

Reference spec: `TECHNICAL-SPEC.md` (v1.2). README covers operator-facing usage.

## Commands

Run everything **from the repo root** — `config.py` lives at the root (not inside the package) and is imported as `from config import settings`. Running from elsewhere breaks config loading.

```bash
# Full local stack (Qdrant + MinIO + Ollama + API) — CPU by default
docker compose up -d --build

# One deduped ingestion pass (the `ingest` service is under the "tools" profile)
docker compose run --rm ingest ingest-all      # or: ingest-graph | ingest-pst | reindex
docker compose run --rm ingest erase '<message-id>'

# Local Python (needs Qdrant + LLM reachable; run just those via compose if desired)
python -m email_kb.cli ingest-all              # graph + pst, one deduped pass
python -m email_kb.cli serve                   # REST /retrieve + /mcp on :8080
python -m email_kb.cli mcp                      # standalone MCP server on :8081
python -m email_kb.cli reindex                  # re-embed from the raw archive
python -m email_kb.cli erase '<message-id>'     # GDPR/DPDP erasure + tombstone
```

Config is env-driven via `.env` (copy `.env.example`). There is **no test suite** in the repo. `mypy` is used for type-checking (`mypy email_kb`).

### Smoke-testing the boundary

```bash
curl -s localhost:8080/health
curl -s localhost:8080/retrieve -H 'content-type: application/json' -d '{"query":"...","mailbox_scope":["sales@contoso.com"],"top_k":8}'
```

MCP is Streamable HTTP at `http://localhost:8080/mcp` (tools: `email_kb_search`, `email_kb_get_message`). See `docs/openclaw-mcp.md` for connector setup.

## Architecture — the non-obvious parts

**Single canonical record, keyed by Message-ID.** `CanonicalMessage` (`email_kb/models.py`) is the one record both adapters emit. `.key()` is the SHA-256 of the RFC Message-ID and is the identity used everywhere (raw store keys, dedup, tombstones, Qdrant payload). When Message-ID is missing, `.fallback_id()` synthesizes one from sender+subject+timestamp+body-prefix. **Downstream is source-agnostic** — nothing after dedup knows or cares whether a message came from Graph or PST.

**Dedup + tombstones unify the two sources** (`email_kb/dedup.py`). Same email from Graph and PST is stored once (second sighting just appends provenance to `seen_ids.json`). Erasure writes a **tombstone** so a later PST re-import or delayed Graph replay cannot silently re-add a purged message. State is JSON files under `./data/state`. This is why `erase` must go through the pipeline, not just delete from Qdrant.

**One shared retriever process-wide** (`email_kb/retrieval/service.py`). A module-level lazy singleton holds the embedder + reranker so the heavy BGE-M3 / reranker weights load once and are reused by **both** the REST API and the MCP server. Both `api.py` and `mcp_server.py` call the same `service.search()` / `service.get_context()`. Don't instantiate retrievers elsewhere.

**MCP is mounted inside the FastAPI app but optional** (`email_kb/retrieval/api.py`). `serve` runs one Uvicorn process exposing REST `/retrieve` and MCP `/mcp` on the same port. The `mcp` package import is guarded — if it's absent, REST still works and `/health` reports `mcp: unavailable`. The FastAPI `lifespan` must run the MCP session manager for `/mcp` to function. The standalone `mcp` CLI command is a separate path on port 8081.

**Retrieval is hybrid → fuse → rerank.** `QdrantStore.hybrid_search` (`email_kb/vectordb/qdrant_store.py`) runs dense + sparse prefetch and fuses with RRF server-side; `Retriever` (`retrieval/retriever.py`) then cross-encoder reranks the ~50 candidates down to `top_k`. Chunks carry **named** vectors `dense` (1024-dim BGE-M3) and `sparse`.

**ACL is enforced at two layers, defense-in-depth.** `mailbox_scope` becomes a Qdrant payload filter (`MatchAny` on `mailbox`). Independently, `MCP_MAILBOX_ALLOWLIST` is a hard cap applied in `service.search()` — the effective scope is the *intersection* of the request and the allowlist, never wider. Never trust the caller's scope alone.

**Pipeline flow** (`email_kb/pipeline.py`): ingest → `dedup.is_new` → raw store (immutable archive written *first*) → clean (talon) → extract (local LLM) → chunk → embed → Qdrant upsert. `reindex_from_raw` replays extraction/embedding from the raw archive (e.g. after a model change) while skipping tombstoned ids.

## Conventions

- **Optional deps are import-guarded.** PST parsing (`pypff`/Outlook COM), `mcp`, and heavy ML libs are imported lazily inside functions/methods or wrapped in try/except so the package imports cleanly without them. Preserve this — top-level imports of optional deps will break `import email_kb` on minimal installs.
- **PST parsing is platform-split** (`requirements.txt`): `libpff-python` on Linux/Docker (compiled from source in the image); Outlook COM via `pywin32` fallback on Windows.
- **CPU by default.** The Dockerfile installs the CPU-only torch wheel and compose sets `EMBED_USE_FP16=false`. GPU is opt-in: uncomment the `deploy:` blocks in `docker-compose.yml` and remove the CPU-torch line in the `Dockerfile`.
- **Auth**: `API_AUTH_TOKENS` (comma-separated) gates `/retrieve` and `/mcp` with `Authorization: Bearer`. Empty = open (localhost dev only). Token comparison uses `hmac.compare_digest`.
