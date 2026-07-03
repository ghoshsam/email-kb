# Usage Guide — Deploy, Ingest, and Consume the Email KB

A step-by-step walkthrough: stand up the on-prem stack, load email, verify the
API + MCP, then connect it to **[OpenClaw](https://openclaw.ai/)** and other agentic
tools. Companion to the [README](../README.md) (setup reference) and
[openclaw-mcp.md](openclaw-mcp.md) (deep MCP connector detail).

**What you end with:** a local retrieval boundary on `http://<host>:8080` exposing
`POST /retrieve` (REST) and an MCP server at `/mcp` (Streamable HTTP) that any
MCP-speaking agent platform can call as read-only tools. No email content leaves the host.

---

## 0. Prerequisites

- **Docker Desktop** running (`docker info` succeeds).
- ~15 GB free disk (model weights + images), 16 GB+ RAM.
- Email to ingest: a `.pst` file, and/or Microsoft Graph app credentials.
- **GPU strongly recommended** — on CPU a single query's rerank is ~2–3 min. See
  [Running on GPU](../README.md#running-on-gpu-recommended-for-production).

---

## 1. Pre-flight — if you already have a local LLM installed

The stack needs **two different kinds of model**, and this trips people up:

| Need | Default in stack | Can your existing LLM cover it? |
|------|------------------|-------------------------------|
| **Text generation** (knowledge *extraction* during ingest) | `llama3.1:8b` via Ollama | ✅ Yes — if it's OpenAI-compatible |
| **Embeddings + reranking** (BGE-M3 + bge-reranker-v2-m3) | loaded in-process via `FlagEmbedding` | ❌ No — these are **not** served by your LLM; the app always loads them itself |

So an existing local LLM replaces **only** the Ollama piece. Embeddings/reranking are
always handled in-process. Before you deploy, check:

1. **Is the endpoint OpenAI-compatible?** Ollama, vLLM, LM Studio, and `llama.cpp`'s
   server all expose `/v1/chat/completions`. Confirm it responds:
   ```bash
   curl -s http://<llm-host>:<port>/v1/models
   ```
2. **Does the model support JSON output?** Extraction uses
   `response_format={"type":"json_object"}`. `llama3.1` and most instruct models do;
   verify yours doesn't error on it.
3. **Point the app at it** in `.env` (names, not just URL):
   ```bash
   LLM_BASE_URL=http://<llm-host>:<port>/v1
   LLM_MODEL=<exact-model-name-as-the-server-reports-it>
   LLM_API_KEY=not-needed-for-local        # or the real key if your server requires one
   ```
4. **If the LLM runs on the host and the API runs in Docker**, the container can't reach
   `localhost`. Use `host.docker.internal`:
   ```bash
   LLM_BASE_URL=http://host.docker.internal:11434/v1
   ```
   and **skip the bundled Ollama** so you don't double-load a model / clash on port 11434:
   ```bash
   docker compose up -d qdrant minio api          # note: no `ollama`
   ```
5. **VRAM budget (GPU hosts):** your existing LLM + BGE-M3 (~1.2 GB) + reranker
   (~1.2 GB) share the card. If the LLM already fills the GPU, keep embed/rerank on CPU
   (leave `EMBED_USE_FP16=false`).

> If you have **no** local LLM yet, do nothing here — the bundled Ollama auto-pulls
> `llama3.1:8b` on first `up`.

---

## 2. Configure

```bash
cp .env.example .env
```

Edit `.env` for your case. Minimum you'll usually touch:

```bash
# Auth — REQUIRED before exposing beyond localhost. Empty = open (localhost dev only).
API_AUTH_TOKENS=            # generate: python -c "import secrets; print(secrets.token_urlsafe(32))"

# Hard ACL cap for the MCP search tool (results can NEVER come from outside this list)
MCP_MAILBOX_ALLOWLIST=      # e.g. sales@contoso.com,support@contoso.com

# Point at your own LLM if you have one (see §1); otherwise leave defaults for bundled Ollama.
LLM_BASE_URL=http://ollama:11434/v1
LLM_MODEL=llama3.1:8b
```

---

## 3. Deploy the stack

```bash
# CPU (portable default)
docker compose up -d --build

# GPU (recommended) — add the override to EVERY compose command
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

First run pulls the LLM (~5 GB) via `ollama-init` and, on first query/ingest, downloads
BGE-M3 + reranker into the `hf_cache` volume (one-time). Wait for the model pull:

```bash
docker compose logs -f ollama-init      # exits when the model is pulled
docker compose ps                        # all services Up; minio "healthy"
curl -s localhost:8080/health            # {"status":"ok","mcp":"/mcp","auth":"open"|"bearer"}
```

---

## 4. Ingest email

**PST:** name the file after the mailbox it represents (the filename becomes the
`mailbox` value used for ACL), drop it in the inbox, and run one pass:

```bash
mkdir -p data/pst/inbox
cp "sales@contoso.com.pst" data/pst/inbox/     # filename → mailbox
docker compose run --rm ingest ingest-pst
# GPU: docker compose -f docker-compose.yml -f docker-compose.gpu.yml run --rm ingest ingest-pst
```

Processed files move to `data/pst/done/` (or `data/pst/failed/`). Output is JSON stats;
confirm `indexed_chunks > 0`.

**Graph (live):** set `GRAPH_*` creds in `.env`, then `docker compose run --rm ingest ingest-graph`.
**Both:** `ingest-all`. Re-running is safe — Message-ID dedup stores each email once.

Verify the corpus:
```bash
curl -s localhost:6333/collections/email_chunks \
  | python -c "import sys,json;print('chunks:',json.load(sys.stdin)['result']['points_count'])"
```

---

## 5. Verify the API and MCP

**REST:**
```bash
curl -s localhost:8080/retrieve -H 'content-type: application/json' -d '{
  "query":"pricing objections","mailbox_scope":["sales@contoso.com"],"top_k":5
}'
```

**MCP (handshake + tool list):**
```bash
curl -s -X POST localhost:8080/mcp/ \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```
You should see `email_kb_search` and `email_kb_get_message`. (On CPU, a `tools/call`
search takes ~2–3 min — that's the rerank, not a hang.)

---

## 6. Connect OpenClaw (https://openclaw.ai/)

OpenClaw connects as an **MCP client** and calls the two read-only tools to ground its
answers. It never sees your raw store directly — only what the tools return.

1. **Make sure auth is on** for anything beyond localhost — set `API_AUTH_TOKENS` in
   `.env` and restart (`docker compose up -d api`). Give OpenClaw one of those tokens.
2. In OpenClaw, **add an MCP server** of type **Streamable HTTP** (labels vary by version;
   if offered "SSE" vs "HTTP/streamable", choose **HTTP/streamable** — SSE is deprecated):
   ```json
   {
     "mcpServers": {
       "email-kb": {
         "type": "streamable-http",
         "url": "http://<email-kb-host>:8080/mcp",
         "headers": { "Authorization": "Bearer <your-token>" }
       }
     }
   }
   ```
3. **Reachability:** OpenClaw must be able to route to `<email-kb-host>:8080`. If OpenClaw
   is cloud/SaaS and the KB is on-prem, expose `:8080` through your gateway/VPN (keep the
   bearer token + `MCP_MAILBOX_ALLOWLIST` on).
4. In an OpenClaw agent/workflow, enable the `email-kb` tools. The recommended pattern:
   `email_kb_search` → `email_kb_get_message` on the best hits → generate a cited answer.

Full connector reference, per-workspace token/ACL strategy, and troubleshooting:
**[openclaw-mcp.md](openclaw-mcp.md)**.

---

## 7. Consume the MCP from other agentic tools

The server is standard MCP over Streamable HTTP, so **any** MCP client works. Always
include the `Authorization: Bearer` header when `API_AUTH_TOKENS` is set.

**Claude Code** (native HTTP transport):
```bash
claude mcp add email-kb --transport http http://localhost:8080/mcp \
  --header "Authorization: Bearer <your-token>"
```

**Cursor** (`.cursor/mcp.json` or global MCP settings):
```json
{
  "mcpServers": {
    "email-kb": {
      "url": "http://localhost:8080/mcp",
      "headers": { "Authorization": "Bearer <your-token>" }
    }
  }
}
```

**Clients that only speak stdio** (some Claude Desktop versions, older clients) — bridge
with `mcp-remote`:
```json
{
  "mcpServers": {
    "email-kb": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8080/mcp",
               "--header", "Authorization: Bearer <your-token>"]
    }
  }
}
```

**Any language / custom agent** — use the raw JSON-RPC calls from §5, or the Python MCP
client in [openclaw-mcp.md §6](openclaw-mcp.md). Both tools return JSON strings.

**Standalone MCP port** (if you don't want it mounted with the REST API):
```bash
python -m email_kb.cli mcp      # serves http://<host>:8081/mcp
```

---

## 8. Before you expose it — security checklist

- [ ] `API_AUTH_TOKENS` set (never expose `/mcp` or `/retrieve` unauthenticated off-localhost).
- [ ] `MCP_MAILBOX_ALLOWLIST` set — the server-side hard cap on which mailboxes can ever
      be returned, independent of what an agent requests.
- [ ] Distinct bearer token per consuming workspace/tool (rotate by editing the list).
- [ ] PSTs encrypted at rest; vault/delete after processing.
- [ ] Regulated data (GDPR/DPDP/SOC 2): use `erase <message-id>` for right-to-erasure —
      it removes from Qdrant + raw store **and** tombstones the id so a later re-import
      can't silently re-add it.

---

## 9. Common issues

| Symptom | Fix |
|---------|-----|
| `ingest` shows `indexed_chunks: 0` or very low | Emails may be HTML-only with empty bodies, or the LLM endpoint is unreachable — check `LLM_BASE_URL` and `docker compose logs ollama`. |
| First query/tool call very slow | One-time BGE-M3 + reranker download, or CPU rerank latency (~2–3 min) — use GPU. |
| `401 unauthorized` | Missing/wrong `Authorization: Bearer` header or token not in `API_AUTH_TOKENS`. |
| MCP `tools/list` empty | Wrong URL — must end in `/mcp`, not `/retrieve`. |
| Tool returns `{"error":"search failed…"}` | Qdrant down or corpus not ingested — run an ingest pass. |
| Container can't reach host LLM | Use `host.docker.internal` in `LLM_BASE_URL`, not `localhost`. |

More MCP-specific troubleshooting: [openclaw-mcp.md §7](openclaw-mcp.md).
