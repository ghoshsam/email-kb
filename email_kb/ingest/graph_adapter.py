"""Microsoft Graph adapter — incremental delta sync of designated mailboxes.

Uses application permissions (Mail.Read) scoped by an Application Access Policy.
Persists a per-mailbox deltaLink so each run pulls only changes, INCLUDING
deletions (Graph delta reports removed items with an ``@removed`` annotation),
which feed the erasure/tombstone flow.
"""
from __future__ import annotations

import json
import os
from typing import Iterator, Optional

import msal
import requests
from tenacity import retry, stop_after_attempt, wait_exponential

from ..models import CanonicalMessage

GRAPH = "https://graph.microsoft.com/v1.0"
SCOPE = ["https://graph.microsoft.com/.default"]
_SELECT = (
    "subject,body,from,toRecipients,ccRecipients,sentDateTime,"
    "conversationId,internetMessageId,internetMessageHeaders"
)


class GraphAdapter:
    source = "graph"

    def __init__(self, tenant_id: str, client_id: str, client_secret: str,
                 mailboxes: list[str], state_dir: str = "./data/graph_state"):
        self.mailboxes = mailboxes
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        self._app = msal.ConfidentialClientApplication(
            client_id,
            authority=f"https://login.microsoftonline.com/{tenant_id}",
            client_credential=client_secret,
        )
        #: message_ids reported as deleted this run — pipeline routes these to erasure
        self.deleted_message_ids: list[str] = []

    # --- auth -------------------------------------------------------------
    def _token(self) -> str:
        res = self._app.acquire_token_for_client(scopes=SCOPE)
        if "access_token" not in res:
            raise RuntimeError(f"Graph auth failed: {res.get('error_description', res)}")
        return res["access_token"]

    @retry(stop=stop_after_attempt(5), wait=wait_exponential(min=1, max=30))
    def _get(self, url: str, token: str) -> dict:
        r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=60)
        if r.status_code == 429:  # throttled — tenacity retries after raising
            raise requests.HTTPError("429 throttled", response=r)
        r.raise_for_status()
        return r.json()

    # --- delta state ------------------------------------------------------
    def _delta_path(self, mailbox: str) -> str:
        safe = mailbox.replace("@", "_at_").replace("/", "_")
        return os.path.join(self.state_dir, f"{safe}.delta")

    def _load_delta(self, mailbox: str) -> Optional[str]:
        p = self._delta_path(mailbox)
        return open(p).read().strip() if os.path.exists(p) else None

    def _save_delta(self, mailbox: str, link: str) -> None:
        with open(self._delta_path(mailbox), "w") as f:
            f.write(link)

    # --- ingestion --------------------------------------------------------
    def iter_messages(self) -> Iterator[CanonicalMessage]:
        token = self._token()
        for mailbox in self.mailboxes:
            delta = self._load_delta(mailbox)
            url = delta or (
                f"{GRAPH}/users/{mailbox}/mailFolders/inbox/messages/delta?$select={_SELECT}"
            )
            while url:
                page = self._get(url, token)
                for item in page.get("value", []):
                    if item.get("@removed"):
                        mid = item.get("internetMessageId") or item.get("id", "")
                        if mid:
                            self.deleted_message_ids.append(mid)
                        continue
                    yield self._to_canonical(item, mailbox)
                if "@odata.nextLink" in page:
                    url = page["@odata.nextLink"]
                else:
                    if "@odata.deltaLink" in page:
                        self._save_delta(mailbox, page["@odata.deltaLink"])
                    url = None

    @staticmethod
    def _emails(recips: list[dict]) -> list[str]:
        return [r["emailAddress"]["address"] for r in recips or []
                if r.get("emailAddress", {}).get("address")]

    def _to_canonical(self, item: dict, mailbox: str) -> CanonicalMessage:
        headers = {h["name"].lower(): h["value"]
                   for h in item.get("internetMessageHeaders", []) or []}
        refs = headers.get("references", "")
        return CanonicalMessage(
            message_id=item.get("internetMessageId", ""),
            source="graph",
            mailbox=mailbox,
            subject=item.get("subject", "") or "",
            body=(item.get("body") or {}).get("content", "") or "",
            from_addr=(item.get("from") or {}).get("emailAddress", {}).get("address", ""),
            to_addrs=self._emails(item.get("toRecipients", [])),
            cc_addrs=self._emails(item.get("ccRecipients", [])),
            sent_at=item.get("sentDateTime", "") or "",
            conversation_id=item.get("conversationId"),
            in_reply_to=headers.get("in-reply-to"),
            references=refs.split() if refs else [],
            source_refs=[f"graph:{mailbox}/{item.get('id', '')}"],
        )
