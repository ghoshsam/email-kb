# Technical Specification — Email Knowledge Base (On-Prem RAG, Dual-Source)

**Status:** Draft v1.3
**Owner:** samarendra@appseconnect.com
**Date:** 2026-07-03
**Ingestion mode:** **Both** — Microsoft Graph API (live/incremental) **and** PST files (backfill/offline). Unified under one ingestion abstraction.
**Classification:** Confidential — contains architecture for processing corporate email (regulated data)

---

## 1. Purpose

Build an **on-premises retrieval backend** that turns a Microsoft 365 mail corpus into a queryable knowledge base and exposes it via a **retrieval API**. Mail is ingested from **two sources — the Microsoft Graph API and exported Outlook PST files** — normalized into one store, mined for structured knowledge (customers, topics, objections, outcomes, action items, sentiment), embedded, and made retrievable with hybrid search + reranking. All processing is on-prem, with **no email content sent to any third-party model or cloud**.

**The system's boundary is the `/retrieve` API.** It returns ranked, cited chunks. A downstream RAG consumer (chat UI, agent, or the local LLM used for answer generation) calls this API — **that consumer is out of scope for this spec** (see §2). A local LLM *is* used inside the system, but only for **knowledge extraction** during processing, not for answering user questions.

**Two locked decisions:**
- **RAG, not fine-tuning.** Keeps content in a governed store you can update, filter, and purge — which makes GDPR/DPDP "right to erasure" feasible. Fine-tuning bakes stale data into weights and leaks it.
- **Dual-source ingestion.** Graph for automatic freshness and deletion signals; PST for historical backfill and air-gapped/offline scenarios. Both feed one canonical, deduplicated store.

---

## 2. Scope

### In scope
- **Graph ingestion:** incremental delta sync + optional change-notification webhooks for designated mailboxes.
- **PST ingestion:** watched drop-folder for `.pst` files (historical backfill, archives, offline environments).
- **Cross-source dedup** on RFC `Message-ID` so the same email from Graph and PST is stored once.
- Idempotent parsing, thread reconstruction, and noise removal (signatures, disclaimers, quoted history).
- LLM-based structured knowledge extraction per email/thread.
- Embedding generation and storage in a vector DB with per-mailbox / per-source access metadata.
- Hybrid retrieval (dense + sparse) with reranking, exposed as a **retrieval API** (`/retrieve`) that returns ranked, cited chunks for any downstream consumer.

### Out of scope (v1)
- **Chat front-end / conversational UI, and final answer generation** (previously "OpenClaw"). The system ends at the `/retrieve` API; any RAG consumer that calls it — including the LLM prompt-assembly and answer generation — is owned elsewhere. Guidance for consumers is noted in §8 but is non-binding.
- Real-time (sub-minute) indexing — Graph webhooks give near-real-time; PST is batch.
- Attachment OCR / document RAG (phase 2 candidate).
- Multi-language beyond primary business language (phase 2).
- Outbound actions (auto-replying, CRM writes).

---

## 3. Assumptions

| # | Assumption | Risk if wrong |
|---|-----------|--------------|
| A1 | Tenant is M365 with Graph API access and admin consent obtainable for designated mailboxes. | Graph path disabled; PST-only fallback, no auto-freshness. |
| A2 | PST files are produced out-of-band (Outlook / eDiscovery export) and dropped on the host. | PST backfill unavailable; Graph-only. |
| A3 | A downstream RAG consumer (out of scope) integrates by calling the `/retrieve` HTTP endpoint; this spec owns everything up to and including that API. | If a consumer needs a different contract (e.g. direct Qdrant access), the API (§9) must be extended. |
| A4 | All components run on-prem / private VPC with no email content egress. | Compliance posture changes entirely. |
| A5 | A GPU host is available for local LLM + embedding + reranker inference. | CPU-only is viable but 10–50× slower; re-scope SLAs. |
| A6 | Processing host can run `libpff`/`libratom` (headless). Outlook not required. | Fall back to Outlook COM (needs Outlook installed on Windows). |
| A7 | Graph `internetMessageId` and PST `Message-ID` are the same RFC identifier for a given message. | Cross-source dedup weakens; add fuzzy fallback (from+subject+timestamp hash). |

> **Action:** Confirm A1 (which mailboxes get Graph access) and the PST source/cadence before build — those drive the design most.

---

## 4. Architecture

```
                          ON-PREM / PRIVATE VPC
┌──────────────────────────────────────────────────────────────────────┐
│                                                                        │
│  ┌────────────┐  delta +   ┌──────────────┐                           │
│  │ MS Graph   │  webhook    │ Graph Adapter │──┐                       │
│  │ API (M365) │───────────▶│ (incremental) │  │                       │
│  └────────────┘             └──────────────┘  │  canonical            │
│                                                 │  message record       │
│  ┌────────────┐  drop       ┌──────────────┐  │  (keyed by Message-ID)│
│  │ .pst        │───────────▶│ PST Adapter   │──┤                       │
│  │ file(s)     │  libpff/COM │ (backfill)    │  │                       │
│  └────────────┘             └──────────────┘  ▼                       │
│                                        ┌───────────┐  ┌──────────────┐ │
│                                        │  Dedup +   │─▶│  Raw Store    │ │
│                                        │  Provenance│  │ (MinIO)       │ │
│                                        └───────────┘  └──────┬───────┘ │
│                                                               ▼         │
│                                                      ┌────────────────┐ │
│                                                      │  Processing     │ │
│                                                      │  Pipeline       │ │
│                                                      │  Clean·Thread·  │ │
│                                                      │  Extract·Chunk· │ │  Extract uses
│                                                      │  Embed          │ │  local LLM
│                                                      └───────┬────────┘ │  (vLLM/Ollama)
│                                                              ▼          │
│                                    hybrid + rerank  ┌────────────────────┐
│                                                     │  Retrieval API      │  ◄── SYSTEM
│                                                     │  /retrieve          │      BOUNDARY
│                                                     │  + Qdrant (vectors) │
│                                                     │  + metadata / ACL   │
│                                                     └──────────┬─────────┘
└────────────────────────────────────────────────────────────── │ ──────┘
             ╎ (out of scope) downstream RAG consumer:            ▼
             ╎  chat UI / agent / answer-generation LLM  ── calls /retrieve
```

**Recommended stack**

| Layer | Choice | Why |
|-------|--------|-----|
| Live ingestion | Microsoft Graph API (delta query + change notifications) | Clean JSON, incremental, deletion signals. |
| Offline ingestion | Outlook `.pst` via watched folder | Historical backfill + air-gapped fallback. |
| PST parser (primary) | **`libpff`** via **`libratom`** | Open-source, eDiscovery-grade, headless, no Outlook. |
| PST parser (fallback, Windows) | **Outlook COM via `pywin32`** | Robust if Outlook is installed and preferred. |
| Raw store | MinIO (S3-compatible) | On-prem object store; immutable archive for reprocessing. |
| Orchestration | Prefect (or Airflow) | Retries, scheduling, observability. |
| Cleaning | `talon` + `mailparser` | Purpose-built signature/quote stripping. |
| Knowledge extraction | Local LLM via **vLLM / Ollama** | On-prem structured extraction; **not** used for answering. |
| Embedding model | **BGE-M3** (multilingual, dense+sparse) or `nomic-embed-text-v1.5` | Strong retrieval, on-prem, hybrid-capable. |
| Reranker | `bge-reranker-v2-m3` | Cross-encoder reranking lifts precision materially. |
| Vector DB | **Qdrant** | Native hybrid search, payload filtering for ACL, on-prem. |
| Retrieval API | FastAPI service | Stable contract; the system boundary consumers integrate against. |
| _Chat front-end / answer generation_ | _out of scope_ | Consumer-owned; calls `/retrieve`. |

---

## 5. Ingestion (dual-source)

Both sources implement the same interface: `iter_messages() -> CanonicalMessage`. Provenance (`source`, source-native id) is recorded on every record; **dedup on `Message-ID` is the cross-source glue**.

### 5.1 Graph adapter (live / incremental — primary for freshness)
- **Auth:** App registration with **application permissions** (`Mail.Read`), tenant-admin consented.
- **Least privilege:** scope with an **Application Access Policy** so the app reads *only designated mailboxes* — the single most important Graph control.
- **Incremental sync:** `GET /users/{id}/mailFolders/{folder}/messages/delta`; persist the `deltaLink` per mailbox/folder. Each run pulls only changes, **including deletions** (delta reports removed items → drives erasure).
- **Near-real-time (optional):** subscribe to **change notifications** (webhooks) to trigger delta pulls on new mail; otherwise poll (e.g. every 15 min).
- **Efficiency & limits:** `$select` only needed fields (`subject, body, from, toRecipients, ccRecipients, sentDateTime, conversationId, internetMessageId, internetMessageHeaders`); respect `429` + `Retry-After`.

### 5.2 PST adapter (offline / backfill)
- **Input:** `.pst` dropped into a watched folder; file-level checksum skips re-processing identical files; move to `processing/` → `done/`/`failed/`.
- **Parsing (primary):** `libratom`/`libpff` walks folders headlessly, extracting `subject`, `body` (plain preferred; HTML→text fallback), `from/to/cc`, `sentDateTime`, `Message-ID`, `In-Reply-To`, `References`, `conversation-index`, folder path, attachment metadata.
- **Parsing (fallback, Windows):** Outlook COM via `pywin32` (open PST store, iterate `MailItem`s) if `libpff` can't parse a file.
- **Freshness:** PST is a full snapshot with no delta — handled by idempotent re-ingestion (dedup). Use date-scoped exports for recurring backfill; full exports are safe but slower. **PST re-exports do not signal deletions** — deletions come from Graph delta or the manual erasure job.

### 5.3 Dedup & provenance (the unifier)
- **Canonical key:** RFC `Message-ID` (Graph `internetMessageId` == PST `Message-ID`). First writer wins; later arrivals are skipped but may **append provenance** (e.g. "also seen in `archive_2021.pst`").
- **Fallback key (A7):** if `Message-ID` is missing/malformed, synthesize a hash of `from + subject + sentDateTime + normalized-body-prefix`.
- **Result:** the same email pulled live by Graph and later found in a PST is stored, extracted, and embedded **once**. Backfilling old PSTs never duplicates live-synced mail.

---

## 6. Processing pipeline

Source-agnostic; each stage idempotent and keyed by `Message-ID`.

1. **Normalize** — adapter output → canonical record (§7.1).
2. **Dedup + provenance** — §5.3.
3. **Clean** — `talon` strips signatures and quoted history; rules remove disclaimers/tracking footers. Keep net-new content.
4. **Thread reconstruction** — group by `conversationId` (Graph) / `conversation-index` (PST) / `References`; order by `sentDateTime`. Thread is often the retrieval unit.
5. **Filter noise** — drop out-of-office, delivery receipts, pure-marketing blasts.
6. **LLM knowledge extraction** — thread/message → strict JSON schema (§7) via constrained output.
7. **Chunk** — cleaned body per message (~300–500 tokens, small overlap) + the extracted summary as its own retrievable unit; full metadata on every chunk.
8. **Embed** — batch-embed with BGE-M3 (dense + sparse); upsert to Qdrant.

**PII note:** PII detection/tagging pass (e.g. Presidio) so sensitive fields can be flagged, masked in logs, and targeted for erasure.

---

## 7. Data model

### 7.1 Extracted knowledge record (from LLM)
```json
{
  "message_id": "string (RFC Message-ID)",
  "conversation_id": "string",
  "source": "graph | pst",
  "source_refs": ["graph:userId/messageId", "pst:archive_2021.pst"],
  "mailbox": "string (owning mailbox)",
  "customer": { "name": "string", "org": "string", "email": "string" },
  "topic": "string",
  "objections": ["string"],
  "outcome": "won | lost | pending | info | none",
  "action_items": [{ "text": "string", "owner": "string", "due": "date|null" }],
  "sentiment": "positive | neutral | negative",
  "summary": "string (2-4 sentences)",
  "participants": ["email"],
  "sent_at": "ISO-8601",
  "confidence": 0.0
}
```

### 7.2 Qdrant point (per chunk)
```json
{
  "id": "uuid",
  "vector": { "dense": [ ... ], "sparse": { ... } },
  "payload": {
    "message_id": "...",
    "conversation_id": "...",
    "source": "graph | pst",
    "mailbox": "...",          // used for ACL filtering
    "chunk_type": "body | summary",
    "text": "cleaned chunk text",
    "customer_org": "...",
    "topic": "...",
    "sentiment": "...",
    "sent_at": "ISO-8601"
  }
}
```

Indexed payload fields (`mailbox`, `source`, `sent_at`, `customer_org`, `sentiment`) let retrieval **filter before ranking** — critical for access control and time-scoped queries.

---

## 8. Retrieval

The retrieval API owns steps 1–4 and returns ranked, cited chunks. Prompt assembly and answer generation (steps 5–6) belong to the downstream consumer and are **out of scope** — listed here only as integration guidance.

1. **Hybrid search** — Qdrant dense + sparse fusion. Dense alone misses exact names/IDs common in email.
2. **Filter** — apply `mailbox` ACL (§10) and any time/customer filters *before* ranking.
3. **Rerank** — top ~50 → `bge-reranker-v2-m3` → top ~8.
4. **Return** — ranked chunks + metadata (sender, date, customer, `message_id`) as citations. This is the `/retrieve` response (§9).

*(Out of scope — consumer guidance)* **5. Assemble context** into the consumer's prompt; **6. Answer** with the consumer's LLM.

> **Grounding guidance (for consumers):** instruct the answering LLM to respond *only* from returned chunks and say "not found in the email history" otherwise. We surface citations to make this enforceable, but the system does not generate answers itself.

---

## 9. Retrieval API contract (system boundary)

```
POST /retrieve
{
  "query": "string",
  "mailbox_scope": ["addr@..."],   // enforced ACL
  "filters": { "customer_org": "?", "since": "?", "until": "?", "source": "?" },
  "top_k": 8
}
→
{
  "chunks": [
    { "text": "...", "score": 0.0, "message_id": "...",
      "sent_at": "...", "customer": "...", "mailbox": "...", "source": "graph|pst" }
  ]
}
```

This endpoint is the integration boundary. Any downstream consumer (chat UI, agent, or answer-generation LLM — all out of scope) calls it as a retrieval source. The contract is stable and consumer-agnostic; the system never performs generation.

### 9.1 MCP transport (agentic platforms)

The same retrieval boundary is also exposed as an **MCP server** over **Streamable HTTP** (stateless JSON), so MCP-speaking agent platforms (e.g. OpenClaw — the consumer, still out of scope) can retrieve email context as tool calls rather than raw REST. It is mounted in the FastAPI app at **`/mcp`** (one process/port with `/retrieve`), or runnable standalone.

**Tools (both read-only; return JSON; no generation):**
- `email_kb_search` — hybrid + reranked search. Params: `query`, `mailbox_scope` (ACL), `customer_org`, `since`/`until`, `source`, `top_k`. Returns ranked chunks with `message_id` citations.
- `email_kb_get_message` — fetch the full canonical email for a `message_id` (typically a search hit) from the raw archive.

**ACL:** the platform passes `mailbox_scope`; an optional server-side allowlist (`MCP_MAILBOX_ALLOWLIST`) hard-caps returnable mailboxes regardless of the request — enforcement stays server-side, never trusting the agent (§10).

---

## 10. Security & Compliance

> Processes corporate email — likely in scope for **GDPR**, India's **DPDP Act**, and **SOC 2**. Regulated data from day one.

- **Data residency:** all components on-prem / private VPC. No email content egress; no third-party LLM APIs.
- **Graph least privilege:** Application Access Policy scoped to designated mailboxes only; client secret/cert in a vault, rotated.
- **PST at rest:** a PST is a whole mailbox in one file — encrypt in drop/`done` folders, restrict folder ACLs to the ingestion service account, and **vault/delete PSTs after processing**. Log chain-of-custody (filename, checksum, who dropped, when, message count).
- **Encryption:** TLS in transit; encryption at rest for MinIO, Qdrant, backups.
- **Access control:** `mailbox`-level ACL enforced at the retrieval API — never rely on the downstream consumer alone.
- **PII handling:** detect/tag PII; mask in logs; support targeted deletion.
- **Right to erasure:** delete a message's raw object + Qdrant points by `Message-ID`, and add it to a **tombstone/suppression list** so a later PST re-import (or delayed Graph replay) can't silently re-add it. Graph delta deletions feed this automatically; PST deletions are manual.
- **Audit:** log every retrieval (who, query, mailbox scope, returned message_ids) for SOC 2 evidence.
- **Retention:** defined window; auto-expire chunks past policy.

> **Flag for legal/DPO review:** ingesting/re-processing employee/customer email into a searchable AI store likely needs a DPIA and a lawful basis. Confirm before production.

---

## 11. Non-functional requirements

| Requirement | Target (v1) |
|-------------|-------------|
| Freshness — Graph | ≤ 30 min (poll) / ≤ 5 min (webhooks) for designated mailboxes |
| Freshness — PST | Bounded by re-export cadence; no auto-detection |
| PST throughput | 5 GB PST end-to-end within one batch window (hours, not days) |
| Retrieval p95 latency | ≤ 2 s (incl. rerank) |
| Extraction accuracy (spot-checked) | ≥ 90% on customer/topic/outcome |
| Reprocessing | Full re-embed from raw store without re-fetch/re-parse |
| Dedup/idempotency | Same message from Graph + PST (or re-dropped PST) stored once |
| Scale (v1) | Design for ~1M messages; validate at target volume |

---

## 12. Delivery plan (phased)

**Phase 0 — Spike (1–2 wks):** (a) Graph app registration + access policy; pull one mailbox; confirm clean JSON. (b) Parse one real PST with `libratom`/`libpff` headlessly. Prove both adapters emit the **same canonical record** and dedup on `Message-ID`. Stand up Qdrant + embedding model; index 1k cleaned emails; validate retrieval manually.

**Phase 1 — Pipeline MVP (3–4 wks):** Both adapters + dedup/provenance; raw archive in MinIO; full pipeline (clean → extract → embed) via Prefect; Graph delta sync; PST watched-folder; retrieval API with hybrid + rerank; publish the `/retrieve` contract + a reference `curl`/client for consumers.

**Phase 2 — Hardening (2–3 wks):** ACL enforcement, PII tagging, erasure job **with tombstone/suppression list**, Graph-delta-deletion handling, PST chain-of-custody + audit logging; monitoring/alerting; evaluation harness for extraction + retrieval quality; Graph webhooks.

**Phase 3 — Extensions (backlog):** attachment/document RAG, multilingual, query analytics.

---

## 13. Open questions

1. Which mailboxes get **Graph** access, and what total volume? Sizing + privacy scope.
2. What's the **PST** source — historical archives only, or ongoing exports? Sets PST cadence + whether it overlaps Graph.
3. Are any PSTs password-protected/encrypted?
4. GPU host available? Which local LLM for the **extraction** step (Llama-class, Mistral-class)? Sets extraction throughput.
5. Who owns the DPIA / lawful-basis sign-off before production ingestion?
6. Retention policy — how far back, how long retained?
7. Which team owns the downstream consumer (out of scope) that will call `/retrieve`, so the contract meets their needs?

---

## 14. Design decisions & rejected alternatives

| Item | Decision |
|------|----------|
| Dual-source (Graph + PST) | **Adopted** — Graph for live/incremental + deletions, PST for backfill/offline; unified via `Message-ID` dedup. |
| Fine-tuning on emails | Rejected — stale, expensive to refresh, leaks data, incompatible with erasure. RAG is correct. |
| Dense-only retrieval | Rejected — misses exact names/IDs/quotes; hybrid + rerank materially better on email. |
| "Any of Chroma/Qdrant/Milvus" | Decided — Qdrant, for native hybrid + payload ACL. |
| Third-party LLM API for extraction | Rejected — sends confidential email off-prem; violates data residency. |
| Outlook COM as primary PST parser | Rejected as default — `libpff`/`libratom` is headless/license-free; COM is fallback only. |
| Single canonical key (`Message-ID`) | Adopted — with a from+subject+timestamp hash fallback when the header is missing (A7). |
| **LlamaIndex / LangChain** (RAG framework) | **Not used in v1** (direct components instead) — see §14.1. Revisit in phase 2. |

### 14.1 Why no LlamaIndex / LangChain (v1)

The original outline suggested LlamaIndex/LangChain for embeddings and RAG orchestration. v1 deliberately uses **direct, lower-level components** — `FlagEmbedding` (BGE-M3) for embeddings, `qdrant-client` for the store, a hand-wired `Retriever` for hybrid + rerank, `talon` for cleaning, and the OpenAI SDK against a local endpoint for extraction. Rationale:

- **Control over the load-bearing parts.** Native **hybrid (dense+sparse) search** and **payload-level ACL filtering** in Qdrant, plus the **tombstone/erasure** flow, are the crux of this system and are cleaner when we own the store calls directly rather than through a framework's query-engine abstraction.
- **Leaner dependency tree** for an on-prem, regulated-data deployment (fewer components to pin, patch, and secure).
- **The retrieval logic is small** (~40 lines) — the framework's value is mostly plumbing we don't need here yet.

**Adopt LlamaIndex in phase 2 if** we add **attachment/document RAG** (its readers/node-parsers save real work), want its **ingestion pipeline with caching + doc-store dedup**, or need to **swap vector stores / rerankers / LLMs by config**. The ingest→embed→retrieve path is isolated behind `email_kb.processing` + `email_kb.retrieval`, so this swap is contained and does not touch the MCP/REST boundary.
