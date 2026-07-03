"""Strip signatures, quoted reply history, disclaimers and HTML — keep net-new text.

Uses talon (purpose-built for signature/quote extraction). Falls back to light
regex if talon isn't initialized.
"""
from __future__ import annotations

import re

_DISCLAIMER_MARKERS = re.compile(
    r"(this (e-?mail|message) (is|and any).*confidential|"
    r"the information contained in this|"
    r"please consider the environment)", re.I)

try:
    import talon
    from talon import quotations, signature
    talon.init()
    _HAVE_TALON = True
except Exception:  # pragma: no cover
    _HAVE_TALON = False


def _strip_html(text: str) -> str:
    if "<" not in text:
        return text
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    return re.sub(r"[ \t]+", " ", text)


def clean_body(body: str, sender: str = "") -> str:
    text = _strip_html(body or "")
    if _HAVE_TALON:
        text = quotations.extract_from(text, "text/plain")
        try:
            text, _sig = signature.extract(text, sender=sender)
        except Exception:  # noqa: BLE001
            pass
    else:
        # crude fallback: drop everything from the first quoted-reply marker on
        text = re.split(r"\n\s*(On .*wrote:|-----Original Message-----|From:\s)", text)[0]
    # drop trailing legal disclaimer paragraph if present
    lines = [ln for ln in text.splitlines() if not _DISCLAIMER_MARKERS.search(ln)]
    return "\n".join(lines).strip()
