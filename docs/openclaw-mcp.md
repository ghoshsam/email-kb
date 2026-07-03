# Connecting the OpenClaw agent platform to the Email KB (MCP)

The Email Knowledge Base exposes its retrieval boundary as an **MCP server** over
**Streamable HTTP**. OpenClaw (the agent platform) connects as an MCP client and calls
two read-only tools to ground its answers in email history. The server retrieves only —
**it never generates answers** (that's OpenClaw's job).

---

## 1. Endpoint

| | Value |
|---|---|
| Transport | **Streamable HTTP** (a.k.a. "HTTP" / "streamable-http" MCP transport) |
| URL (mounted in API) | `http://<host>:8080/mcp` |
| URL (standalone) | `http://<host>:8081/mcp` (`python -m email_kb.cli mcp`) |
| Auth | `Authorization: Bearer <token>` (when `API_AUTH_TOKENS` is set) |
| Session | Stateless JSON — no sticky sessions required |

> Use the mounted `:8080/mcp` in normal deployments (same process as `POST /retrieve`).

---

## 2. Authentication

Set one or more tokens on the server (`.env`):

```bash
# generate a token
python -c "import secrets; print(secrets.token_urlsafe(32))"

# .env
API_AUTH_TOKENS=Xy3...secret1,Ab9...secret2   # comma-separated; rotate by adding/removing
```

When set, every request to `/mcp` (and `/retrieve`) must send:

```
Authorization: Bearer Xy3...secret1
```

Missing/invalid → `401 {"error":"unauthorized"}`. Empty `API_AUTH_TOKENS` = **open** (localhost dev only — never expose unauthenticated beyond localhost).

---

## 3. OpenClaw connector config

Add an MCP server of type **Streamable HTTP / HTTP** with a custom auth header. Typical shape:

```json
{
  "mcpServers": {
    "email-kb": {
      "type": "streamable-http",
      "url": "http://email-kb-host:8080/mcp",
      "headers": {
        "Authorization": "Bearer Xy3...secret1"
      }
    }
  }
}
```

Field names vary by OpenClaw version — the essentials are: **transport = streamable HTTP**,
**url = …/mcp**, and an **`Authorization: Bearer` header**. If OpenClaw offers "SSE" vs
"HTTP/streamable", pick **HTTP/streamable** (SSE is the deprecated transport).

---

## 4. Tools available to the agent

### `email_kb_search` (read-only)
Hybrid semantic + keyword search over the email corpus, reranked.

| Param | Type | Notes |
|-------|------|-------|
| `query` | string (req) | question or keywords |
| `mailbox_scope` | string[] | **ACL** — the caller's authorized mailboxes; pass this |
| `customer_org` | string | filter to one customer org |
| `since` / `until` | ISO-8601 | date bounds |
| `source` | `"graph"`/`"pst"` | restrict to one ingestion source |
| `top_k` | int 1–50 | default 8 |

Returns JSON: `{ "count", "results": [ { text, score, message_id, sent_at, customer_org, topic, mailbox, source, chunk_type } ] }`.

### `email_kb_get_message` (read-only)
Fetch the full canonical email for a `message_id` from a search hit.
Returns JSON: `{ "found": true, "message": { message_id, subject, from_addr, to_addrs, cc_addrs, sent_at, mailbox, source, conversation_id, cleaned_body, source_refs } }`.

**Recommended agent pattern:** `email_kb_search` to find relevant chunks → `email_kb_get_message`
on the best hits for full context → generate a cited answer.

---

## 5. Access control (important)

- The agent passes `mailbox_scope`, but do **not** rely on that alone. Set a server-side hard cap:

  ```bash
  MCP_MAILBOX_ALLOWLIST=sales@contoso.com,support@contoso.com
  ```

  Results can never come from mailboxes outside this list, regardless of what the agent requests.
- Give different OpenClaw workspaces **different bearer tokens**; pair each token with an
  allowlist appropriate to that audience (deploy separate API instances if scopes differ).

---

## 6. Smoke test (Python MCP client)

```python
import asyncio
from mcp.client.streamable_http import streamablehttp_client
from mcp import ClientSession

async def main():
    headers = {"Authorization": "Bearer Xy3...secret1"}
    async with streamablehttp_client("http://localhost:8080/mcp", headers=headers) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print([t.name for t in (await s.list_tools()).tools])
            res = await s.call_tool("email_kb_search",
                {"params": {"query": "pricing objections", "top_k": 5,
                            "mailbox_scope": ["sales@contoso.com"]}})
            print(res.content[0].text)

asyncio.run(main())
```

---

## 7. Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `401 unauthorized` | Missing/wrong `Authorization: Bearer` header, or token not in `API_AUTH_TOKENS`. |
| Connects but `tools/list` empty | Wrong URL (missing `/mcp`) or hitting `/retrieve` instead. |
| Tool returns `{"error": "search failed…"}` | Qdrant unreachable or corpus not yet ingested — run `ingest-all`. |
| `email_kb_get_message` → `found:false` | The `message_id` isn't in the raw archive (erased/tombstoned or never ingested). |
| First call is slow | One-time BGE-M3 + reranker weight download into the `hf_cache` volume. |
| OpenClaw shows SSE errors | Select the **streamable HTTP** transport, not the legacy SSE one. |
