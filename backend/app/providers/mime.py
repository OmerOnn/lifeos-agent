"""Safe MIME parsing for Gmail messages and HTML-to-text conversion.

Deliberate limits:
  * Attachments are never downloaded. We record filename / mime type / size /
    attachmentId only, so a later feature can fetch one on explicit request.
  * Every decode is defensive: a malformed part yields an empty string instead
    of raising, because one broken message must not fail a whole sync.
"""

from __future__ import annotations

import base64
import binascii
import html
import re
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

MAX_BODY_CHARS = 100_000
_SKIP_TAGS = {"script", "style", "head", "title", "meta", "link", "noscript"}
_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "tr",
    "li",
    "ul",
    "ol",
    "table",
    "section",
    "article",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:  # noqa: ARG002 - stdlib signature
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def html_to_text(raw_html: str) -> str:
    """Convert an HTML email part into readable plain text."""
    if not raw_html:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(raw_html)
        parser.close()
        text = parser.text()
    except Exception:
        # Fall back to a tag strip; malformed HTML is extremely common in email.
        text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = html.unescape(text)
    text = text.replace("‌", "").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def decode_base64url(data: Optional[str]) -> bytes:
    if not data:
        return b""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError):
        return b""


def _header_map(headers: Optional[List[Dict[str, str]]]) -> Dict[str, str]:
    return {str(h.get("name", "")).lower(): str(h.get("value", "")) for h in (headers or [])}


def _charset_of(part: Dict[str, Any]) -> str:
    content_type = _header_map(part.get("headers")).get("content-type", "")
    match = re.search(r"charset=\"?([\w\-]+)\"?", content_type, re.I)
    return match.group(1) if match else "utf-8"


def _decode_part_text(part: Dict[str, Any]) -> str:
    raw = decode_base64url((part.get("body") or {}).get("data"))
    if not raw:
        return ""
    for charset in (_charset_of(part), "utf-8", "latin-1"):
        try:
            return raw.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def walk_parts(payload: Dict[str, Any]) -> Tuple[str, str, List[Dict[str, Any]]]:
    """Depth-first walk. Returns (plain_text, html_text, attachment_metadata)."""
    plain: List[str] = []
    html_chunks: List[str] = []
    attachments: List[Dict[str, Any]] = []

    def visit(part: Dict[str, Any], depth: int = 0) -> None:
        if depth > 12 or not isinstance(part, dict):
            return
        mime_type = str(part.get("mimeType") or "")
        filename = str(part.get("filename") or "")
        body = part.get("body") or {}

        if filename or body.get("attachmentId"):
            attachments.append(
                {
                    "filename": filename or "(unnamed)",
                    "mime_type": mime_type,
                    "size_bytes": int(body.get("size") or 0),
                    "attachment_id": body.get("attachmentId"),
                    # LifeOS stores metadata only. Content is never fetched.
                    "downloaded": False,
                }
            )
            # Do not treat an attached .txt/.html file as message body.
            if filename:
                for child in part.get("parts") or []:
                    visit(child, depth + 1)
                return

        if mime_type == "text/plain":
            plain.append(_decode_part_text(part))
        elif mime_type == "text/html":
            html_chunks.append(_decode_part_text(part))

        for child in part.get("parts") or []:
            visit(child, depth + 1)

    visit(payload)
    return "\n".join(p for p in plain if p), "\n".join(h for h in html_chunks if h), attachments


def parse_gmail_message(message: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a Gmail `users.messages.get(format="full")` response."""
    payload = message.get("payload") or {}
    headers = _header_map(payload.get("headers"))
    plain, html_text, attachments = walk_parts(payload)

    body = plain.strip()
    if not body and html_text:
        body = html_to_text(html_text)
    if not body:
        body = str(message.get("snippet") or "")
    body = re.sub(r"\n{3,}", "\n\n", body)[:MAX_BODY_CHARS]

    label_ids = list(message.get("labelIds") or [])
    return {
        "provider": "google",
        "provider_message_id": str(message.get("id") or ""),
        "provider_thread_id": str(message.get("threadId") or ""),
        "sender": headers.get("from", ""),
        "recipients": headers.get("to", ""),
        "cc": headers.get("cc", ""),
        "subject": headers.get("subject", "(no subject)"),
        "body": body,
        "snippet": str(message.get("snippet") or "")[:400],
        "received_at": _received_at(message, headers),
        "labels": label_ids,
        "is_unread": "UNREAD" in label_ids,
        "attachments": attachments,
        "has_attachments": bool(attachments),
    }


def _received_at(message: Dict[str, Any], headers: Dict[str, str]) -> Optional[str]:
    """UTC ISO-8601. internalDate (epoch ms) is authoritative; Date: is a fallback."""
    from datetime import datetime, timezone

    internal = message.get("internalDate")
    if internal:
        try:
            return datetime.fromtimestamp(int(internal) / 1000, tz=timezone.utc).isoformat()
        except (ValueError, OSError, OverflowError):
            pass
    raw_date = headers.get("date")
    if raw_date:
        try:
            parsed = parsedate_to_datetime(raw_date)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            pass
    return None
