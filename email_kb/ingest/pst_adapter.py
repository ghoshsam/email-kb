"""PST adapter — offline / backfill ingestion from Outlook .pst files.

Primary parser: libpff via ``pypff`` (headless, eDiscovery-grade).
Fallback (Windows only): Outlook COM via ``pywin32`` when pypff can't parse a file.

Freshness note: PST is a full snapshot with no delta. Re-ingestion is made safe by
Message-ID dedup (see email_kb.dedup); PST re-exports never signal deletions.
"""
from __future__ import annotations

import email.parser
import os
import shutil
from typing import Iterator, Optional

from ..models import CanonicalMessage

try:
    import pypff  # type: ignore
    _HAVE_PYPFF = True
except Exception:  # pragma: no cover - optional dependency
    _HAVE_PYPFF = False


class PstAdapter:
    source = "pst"

    def __init__(self, inbox_dir: str, done_dir: str, failed_dir: str,
                 mailbox_hint: Optional[str] = None):
        self.inbox_dir = inbox_dir
        self.done_dir = done_dir
        self.failed_dir = failed_dir
        self.mailbox_hint = mailbox_hint
        for d in (inbox_dir, done_dir, failed_dir):
            os.makedirs(d, exist_ok=True)

    def iter_messages(self) -> Iterator[CanonicalMessage]:
        for name in sorted(os.listdir(self.inbox_dir)):
            if not name.lower().endswith(".pst"):
                continue
            path = os.path.join(self.inbox_dir, name)
            mailbox = self.mailbox_hint or os.path.splitext(name)[0]
            try:
                yield from self._parse(path, name, mailbox)
                shutil.move(path, os.path.join(self.done_dir, name))
            except Exception as exc:  # noqa: BLE001
                print(f"[pst] FAILED {name}: {exc}")
                shutil.move(path, os.path.join(self.failed_dir, name))

    # --- parsing ----------------------------------------------------------
    def _parse(self, path: str, pst_name: str, mailbox: str) -> Iterator[CanonicalMessage]:
        if _HAVE_PYPFF:
            yield from self._parse_pypff(path, pst_name, mailbox)
        elif os.name == "nt":
            yield from self._parse_com(path, pst_name, mailbox)
        else:
            raise RuntimeError("No PST parser available: install libpff-python (pypff).")

    def _parse_pypff(self, path: str, pst_name: str, mailbox: str) -> Iterator[CanonicalMessage]:
        pff = pypff.file()
        pff.open(path)
        try:
            yield from self._walk_pypff(pff.get_root_folder(), pst_name, mailbox, "")
        finally:
            pff.close()

    def _walk_pypff(self, folder, pst_name, mailbox, path) -> Iterator[CanonicalMessage]:
        for i in range(folder.get_number_of_sub_folders()):
            sub = folder.get_sub_folder(i)
            yield from self._walk_pypff(sub, pst_name, mailbox, f"{path}/{sub.get_name()}")
        for i in range(folder.get_number_of_sub_messages()):
            msg = folder.get_sub_message(i)
            yield self._pypff_to_canonical(msg, pst_name, mailbox, path)

    def _pypff_to_canonical(self, msg, pst_name, mailbox, folder_path) -> CanonicalMessage:
        headers_raw = ""
        try:
            headers_raw = msg.get_transport_headers() or ""
        except Exception:  # noqa: BLE001
            pass
        hdr = email.parser.Parser().parsestr(headers_raw, headersonly=True) if headers_raw else {}

        def h(name: str, default: str = "") -> str:
            try:
                return hdr.get(name, default) or default
            except Exception:  # noqa: BLE001
                return default

        def _read_body(getter) -> str:
            try:
                b = getter() or b""
            except Exception:  # noqa: BLE001
                return ""
            return b.decode("utf-8", "ignore") if isinstance(b, bytes) else str(b)

        # Prefer plain text; fall back to the HTML body (most modern mail is
        # HTML-only, so get_plain_text_body() is empty). clean_body() strips the
        # HTML to text downstream, so passing raw HTML here is fine.
        body = _read_body(msg.get_plain_text_body)
        if not body.strip():
            body = _read_body(getattr(msg, "get_html_body", lambda: b""))

        sent = ""
        try:
            dt = msg.get_delivery_time()
            sent = dt.isoformat() if dt else ""
        except Exception:  # noqa: BLE001
            pass

        refs = h("References")
        return CanonicalMessage(
            message_id=h("Message-ID") or h("Message-Id"),
            source="pst",
            mailbox=mailbox,
            subject=(msg.get_subject() or "") if hasattr(msg, "get_subject") else h("Subject"),
            body=body,
            from_addr=h("From"),
            to_addrs=[a.strip() for a in h("To").split(",") if a.strip()],
            cc_addrs=[a.strip() for a in h("Cc").split(",") if a.strip()],
            sent_at=sent or h("Date"),
            conversation_id=h("Thread-Index") or None,
            in_reply_to=h("In-Reply-To") or None,
            references=refs.split() if refs else [],
            folder=folder_path or None,
            source_refs=[f"pst:{pst_name}{folder_path}"],
        )

    def _parse_com(self, path: str, pst_name: str, mailbox: str) -> Iterator[CanonicalMessage]:
        """Windows fallback: drive an installed Outlook via COM."""
        import win32com.client  # type: ignore

        outlook = win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")
        outlook.AddStoreEx(os.path.abspath(path), 3)  # 3 = olStoreUnicode
        store = outlook.Stores.Item(outlook.Stores.Count)
        try:
            yield from self._walk_com(store.GetRootFolder(), pst_name, mailbox)
        finally:
            outlook.RemoveStore(store.GetRootFolder())

    def _walk_com(self, folder, pst_name, mailbox) -> Iterator[CanonicalMessage]:
        for i in range(1, folder.Folders.Count + 1):
            yield from self._walk_com(folder.Folders.Item(i), pst_name, mailbox)
        items = folder.Items
        for i in range(1, items.Count + 1):
            item = items.Item(i)
            if getattr(item, "MessageClass", "").startswith("IPM.Note"):
                yield self._com_to_canonical(item, pst_name, mailbox, folder.Name)

    def _com_to_canonical(self, item, pst_name, mailbox, folder_name) -> CanonicalMessage:
        # PR_INTERNET_MESSAGE_ID_W property tag
        mid = ""
        try:
            mid = item.PropertyAccessor.GetProperty(
                "http://schemas.microsoft.com/mapi/proptag/0x1035001F")
        except Exception:  # noqa: BLE001
            pass
        sent = ""
        try:
            sent = item.SentOn.isoformat()
        except Exception:  # noqa: BLE001
            pass
        return CanonicalMessage(
            message_id=mid,
            source="pst",
            mailbox=mailbox,
            subject=getattr(item, "Subject", "") or "",
            body=getattr(item, "Body", "") or "",
            from_addr=getattr(item, "SenderEmailAddress", "") or "",
            to_addrs=[getattr(item, "To", "")] if getattr(item, "To", "") else [],
            cc_addrs=[getattr(item, "CC", "")] if getattr(item, "CC", "") else [],
            sent_at=sent,
            conversation_id=getattr(item, "ConversationID", None),
            folder=folder_name,
            source_refs=[f"pst:{pst_name}/{folder_name}"],
        )
