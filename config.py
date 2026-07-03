"""Central configuration, loaded from environment / .env (see .env.example)."""
from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Microsoft Graph
    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_client_secret: str = ""
    graph_mailboxes: str = ""  # comma-separated

    # PST
    pst_inbox_dir: str = "./data/pst/inbox"
    pst_done_dir: str = "./data/pst/done"
    pst_failed_dir: str = "./data/pst/failed"

    # Raw store
    raw_store_backend: str = "local"  # local | s3
    raw_store_local_dir: str = "./data/raw"
    s3_endpoint_url: str = "http://localhost:9000"
    s3_bucket: str = "email-kb-raw"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"

    # Local LLM
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "not-needed-for-local"
    llm_model: str = "llama3.1:8b"

    # Embeddings / reranker
    embed_model: str = "BAAI/bge-m3"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    embed_use_fp16: bool = True

    # Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""
    qdrant_collection: str = "email_chunks"

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8080
    mcp_port: int = 8081          # only used by the standalone `mcp` command
    # Bearer-token auth. Comma-separated tokens; if set, /retrieve and /mcp require
    # `Authorization: Bearer <token>`. Empty = OPEN (localhost dev only).
    api_auth_tokens: str = ""
    # Optional hard ACL: if set (comma-separated), the MCP search tool is clamped
    # to these mailboxes regardless of what the agent requests. Empty = no clamp.
    mcp_mailbox_allowlist: str = ""

    @property
    def mailbox_list(self) -> list[str]:
        return [m.strip() for m in self.graph_mailboxes.split(",") if m.strip()]

    @property
    def mcp_allowlist(self) -> list[str]:
        return [m.strip() for m in self.mcp_mailbox_allowlist.split(",") if m.strip()]

    @property
    def auth_token_set(self) -> list[str]:
        return [t.strip() for t in self.api_auth_tokens.split(",") if t.strip()]


settings = Settings()
