"""Command-line entrypoint.

Examples:
  python -m email_kb.cli ingest-graph          # delta-sync designated mailboxes
  python -m email_kb.cli ingest-pst            # process PSTs in the inbox folder
  python -m email_kb.cli ingest-all            # both sources, one deduped run
  python -m email_kb.cli reindex               # re-embed from raw archive
  python -m email_kb.cli erase <message-id>    # GDPR/DPDP erasure + tombstone
  python -m email_kb.cli serve                 # REST /retrieve + MCP /mcp on one port
  python -m email_kb.cli mcp                   # standalone MCP server (Streamable HTTP)
"""
from __future__ import annotations

import argparse
import json

from config import settings


def _graph_adapter():
    from .ingest.graph_adapter import GraphAdapter
    return GraphAdapter(settings.graph_tenant_id, settings.graph_client_id,
                        settings.graph_client_secret, settings.mailbox_list)


def _pst_adapter():
    from .ingest.pst_adapter import PstAdapter
    return PstAdapter(settings.pst_inbox_dir, settings.pst_done_dir, settings.pst_failed_dir)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="email_kb")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest-graph")
    sub.add_parser("ingest-pst")
    sub.add_parser("ingest-all")
    sub.add_parser("reindex")
    e = sub.add_parser("erase"); e.add_argument("message_id")
    sub.add_parser("serve")
    sub.add_parser("mcp")
    args = p.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn
        uvicorn.run("email_kb.retrieval.api:app", host=settings.api_host,
                    port=settings.api_port)
        return

    if args.cmd == "mcp":
        from .mcp_server import run as run_mcp
        run_mcp(settings.api_host, settings.mcp_port)
        return

    from .pipeline import Pipeline
    pipe = Pipeline()

    if args.cmd == "ingest-graph":
        print(json.dumps(pipe.run([_graph_adapter()]), indent=2))
    elif args.cmd == "ingest-pst":
        print(json.dumps(pipe.run([_pst_adapter()]), indent=2))
    elif args.cmd == "ingest-all":
        print(json.dumps(pipe.run([_graph_adapter(), _pst_adapter()]), indent=2))
    elif args.cmd == "reindex":
        print(json.dumps(pipe.reindex_from_raw(), indent=2))
    elif args.cmd == "erase":
        pipe.erase(args.message_id)
        print(f"erased + tombstoned: {args.message_id}")


if __name__ == "__main__":
    main()
