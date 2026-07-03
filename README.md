# Email Knowledge Base — On-Prem RAG (Graph + PST)

Turns Microsoft 365 mail into a queryable, on-prem knowledge base for a **local LLM**.
Implements [TECHNICAL-SPEC.md](TECHNICAL-SPEC.md) (v1.2, dual-source).

Two ingestion adapters — **Microsoft Graph** (live/incremental) and **PST** (offline/backfill) —
emit one canonical record keyed by RFC `Message-ID`, so the same email from either source
is stored, extracted, and embedded **once**. Nothing leaves the on-prem boundary.

**Scope boundary:** the system ends at the **`/retrieve` API**. The chat front-end and
answer-generation LLM that call it are **out of scope** (consumer-owned). The local LLM
here is used only for knowledge *extraction*, never for answering.

```
Graph API ─┐                      ┌─ clean (talon) ─ extract (local LLM) ─ chunk ─ embed (BGE-M3)
           ├─► dedup (Message-ID) ─► raw store (MinIO) ─►                                        ─► Qdrant
PST files ─┘                      └─────────────────────────────────────────────────────────────┘
                                                                                                   │
   [ out-of-scope RAG consumer ] ◄── /retrieve (hybrid + rerank) ◄──────────────────────────────────┘
```

> **New here?** Follow the end-to-end **[Usage Guide](docs/USAGE-GUIDE.md)** — deploy →
> ingest → verify → connect to [OpenClaw](https://openclaw.ai/) and other agentic tools,
> including what to check if you already have a local LLM installed.

## Layout

| Path | Role |
|------|------|
| `config.py` | Env-driven settings (`.env`) |
| `email_kb/models.py` | `CanonicalMessage`, `ExtractedKnowledge`, `Chunk` |
| `email_kb/ingest/graph_adapter.py` | Graph delta sync (+ deletion signals) |
| `email_kb/ingest/pst_adapter.py` | PST via `pypff` (Outlook COM fallback) |
| `email_kb/dedup.py` | Message-ID dedup + tombstone/suppression list |
| `email_kb/store/raw_store.py` | Immutable raw archive (local / S3-MinIO) |
| `email_kb/processing/` | clean · threads · extract · chunk · embed |
| `email_kb/vectordb/qdrant_store.py` | Hybrid (dense+sparse) + payload-ACL |
| `email_kb/retrieval/` | reranking retriever + FastAPI `/retrieve` |
| `email_kb/pipeline.py` | End-to-end orchestration |
| `email_kb/cli.py` | `ingest-graph` · `ingest-pst` · `ingest-all` · `reindex` · `erase` · `serve` |

## Prerequisites (on-prem)

- **Qdrant**: `docker run -p 6333:6333 qdrant/qdrant`
- **Local LLM** (OpenAI-compatible): Ollama (`ollama run llama3.1:8b`) or vLLM
- **MinIO** (optional, for S3 raw store): `docker run -p 9000:9000 minio/minio server /data`
- **GPU** recommended for BGE-M3 embedding + reranker throughput

## Quick start — Docker Compose (local hosting)

Brings up the whole on-prem stack: **Qdrant** (vectors), **MinIO** (raw store),
**Ollama** (extraction LLM, auto-pulls `llama3.1:8b`), and the **retrieval API**.

```bash
cp .env.example .env                       # add Graph creds if using Graph ingestion
mkdir -p data/pst/inbox                    # drop .pst files here for PST ingestion

docker compose up -d --build               # start qdrant + minio + ollama + api
docker compose run --rm ingest ingest-all  # one deduped ingestion pass (graph + pst)
# other passes: ingest-graph | ingest-pst | reindex | erase <message-id>
```

Then on **http://localhost:8080**: REST `POST /retrieve` **and** the MCP server at
**`/mcp`** (Streamable HTTP) for agentic platforms. (MinIO console: `:9001`, Qdrant:
`:6333`.) First call downloads BGE-M3 + reranker weights into the `hf_cache` volume
(one-time).

> **CPU by default.** The image installs CPU-only torch and runs `EMBED_USE_FP16=false`
> so it works without a GPU. Expect **slow queries** — the cross-encoder rerank on
> full-length passages is ~2–3 min/query on CPU. For anything beyond a functional
> smoke test, run on GPU (see **[Running on GPU](#running-on-gpu-recommended-for-production)**).

> **PST build note.** The Linux image compiles `libpff-python` from source (build tools
> included). If that build ever fails, comment out `libpff-python` in `requirements.txt`
> and parse PSTs on a Windows host instead (Outlook COM path).

## Running on GPU (recommended for production)

CPU works for validation but query latency is dominated by the cross-encoder rerank
(~2–3 min/query). On an NVIDIA GPU that drops to **sub-second**, and ingestion (LLM
extraction) speeds up too. Three models share the card: `llama3.1:8b` (~5 GB Q4) +
BGE-M3 (~1.2 GB fp16) + reranker (~1.2 GB fp16) ≈ **7–8 GB VRAM**.

| GPU VRAM | Recommendation |
|----------|----------------|
| 12 GB+ (RTX 3060/4070+) | Comfortable — run everything on GPU. |
| 8 GB | Works but tight — watch for OOM, or run ingest and serve at different times. |
| < 8 GB | LLM on GPU; keep embed/rerank on CPU (mixed — leave `EMBED_USE_FP16=false`). |

### Host prerequisites

- NVIDIA GPU + recent driver on the host.
- **NVIDIA Container Toolkit** enabled in Docker Desktop (Settings → Resources → GPU / WSL2 integration).
- Verify the GPU is visible to Docker:
  ```bash
  docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
  ```
  If that prints your GPU, you're ready.

### How to run on GPU

GPU is a **compose override**, not a separate stack — the base `docker-compose.yml`
stays CPU (portable), and `docker-compose.gpu.yml` layers on only the GPU deltas
(CUDA torch build arg, `EMBED_USE_FP16=true`, and the NVIDIA `deploy:` reservations
for `api`, `ingest`, `ollama`). No duplication to keep in sync.

```bash
# CPU (default)
docker compose up -d --build
docker compose run --rm ingest ingest-all

# GPU — add the override file to every compose command
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.gpu.yml run --rm ingest ingest-all
```

How it works: the `Dockerfile` selects the torch wheel via a `TORCH_INDEX` build arg
(defaults to CPU); the GPU override passes the CUDA index (`.../whl/cu121`). No
application code changes are needed — the embedder and reranker auto-select CUDA when
torch detects a GPU.

> The `api`/`ingest` image tag is shared between CPU and GPU builds, so switch modes
> with `--build`. First GPU build is larger/slower — the CUDA torch wheel is a big
> one-time download.
>
> **< 8 GB VRAM:** drop the `EMBED_USE_FP16` overrides in `docker-compose.gpu.yml`
> to keep embed/rerank on CPU and hand the GPU to the LLM.

## Setup — local Python (alternative to Docker)

```bash
python -m venv .venv && . .venv/Scripts/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # then edit
```

You still need Qdrant + a local LLM reachable (run just those via
`docker compose up -d qdrant ollama minio`, or point `.env` at your own).

> **PST parsing:** `pip install libpff-python` provides `pypff`. If a wheel isn't
> available on Windows, the PST adapter automatically falls back to Outlook COM
> (requires Outlook installed + `pywin32`).

## Run (local Python)

```bash
python -m email_kb.cli ingest-all        # Graph + PST, one deduped pass
python -m email_kb.cli serve             # retrieval API on :8080
```

Query it (this is the contract downstream consumers call):

```bash
curl -s localhost:8080/retrieve -H 'content-type: application/json' -d '{
  "query": "What pricing objections did Contoso raise?",
  "mailbox_scope": ["sales@contoso.com"],
  "filters": {"customer_org": "Contoso"},
  "top_k": 8
}'
```

## MCP integration (agentic platforms, e.g. OpenClaw)

The retrieval boundary is also exposed as an **MCP server** over Streamable HTTP so an
agent platform can retrieve email context as tool calls. Point the platform's MCP client at:

```
http://<host>:8080/mcp          # mounted in the FastAPI app (recommended)
# or standalone:  python -m email_kb.cli mcp  ->  http://<host>:8081/mcp
```

**Tools exposed:**

| Tool | Purpose |
|------|---------|
| `email_kb_search` | Hybrid semantic + keyword search over the corpus; returns ranked, cited chunks. Params: `query`, `mailbox_scope` (ACL), `customer_org`, `since`/`until`, `source`, `top_k`. |
| `email_kb_get_message` | Fetch the full canonical email for a `message_id` from a search hit. |

Both tools are **read-only** and return JSON. The server retrieves only — it never
generates answers (that's the agent platform's job). Set `MCP_MAILBOX_ALLOWLIST` to hard-cap
which mailboxes the tool can ever return, regardless of what the agent requests.

**Auth:** set `API_AUTH_TOKENS` (comma-separated) to require `Authorization: Bearer <token>`
on `/mcp` and `/retrieve`. Empty = open (localhost dev only). Full connector setup:
**[docs/openclaw-mcp.md](docs/openclaw-mcp.md)**.

## Compliance notes (see spec §10)

- Regulated data (GDPR / DPDP / SOC 2). `erase <message-id>` removes from Qdrant + raw
  store and **tombstones** the id so a later PST re-import can't silently re-add it.
- Enforce `mailbox_scope` ACL at the API — never trust the front-end alone.
- Encrypt PSTs at rest; vault/delete after processing; scope the Graph app via an
  Application Access Policy.

## Design note — no LlamaIndex/LangChain in v1

This build deliberately uses **direct components** (FlagEmbedding + qdrant-client + a
hand-wired retriever) rather than a RAG framework, to keep control over hybrid search,
payload-level ACL filtering, and the erasure/tombstone flow, and to keep the dependency
tree lean for on-prem regulated data. Rationale and the phase-2 revisit criteria are in
**[TECHNICAL-SPEC.md](TECHNICAL-SPEC.md) §14.1**. The ingest→embed→retrieve path is isolated
behind `email_kb.processing` + `email_kb.retrieval`, so adopting LlamaIndex later is contained.

## Status

Reference implementation / scaffold aligned to the spec. External services (Graph creds,
local LLM, Qdrant, MinIO) must be provisioned; optional-dependency imports are guarded so
the package imports without them, but a full run requires them.
