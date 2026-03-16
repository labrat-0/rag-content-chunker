"""
File URL fetcher for RAG Content Chunker.

Fetches text content from a public HTTPS URL (Apify Key-Value Store or
any public URL) and returns it as a decoded string for chunking.

Supported content types:
- text/plain, text/markdown: returned as-is
- text/html: tags stripped using stdlib html.parser
- application/octet-stream: decoded as UTF-8 (latin-1 fallback)

Not supported: application/vnd.openxmlformats-* (Office), binary data.
"""

from __future__ import annotations

import html
import io
import ipaddress
import re
from html.parser import HTMLParser
from typing import Optional, Tuple
from urllib.parse import urlparse

import httpx
from pdfminer.high_level import extract_text as pdf_extract_text

# --- Constants ---
MAX_URL_LENGTH = 2048
MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5MB
FETCH_TIMEOUT_SECONDS = 30
MAX_REDIRECTS = 3

# Private/reserved IP ranges to block (SSRF prevention)
_PRIVATE_IP_PATTERNS = re.compile(
    r"^("
    r"127\.\d+\.\d+\.\d+"
    r"|10\.\d+\.\d+\.\d+"
    r"|192\.168\.\d+\.\d+"
    r"|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+"
    r"|169\.254\.\d+\.\d+"
    r"|0\.0\.0\.0"
    r"|::1"
    r"|fc[0-9a-f]{2}:"
    r")$",
    re.IGNORECASE,
)

_BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal"}


def validate_file_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    """Validate a file URL for safe HTTPS fetching.

    Returns:
        (url, None) on success.
        (None, error_message) on failure.
    """
    if not url or not url.strip():
        return None, "file_url is empty."

    if len(url) > MAX_URL_LENGTH:
        return None, (
            f"file_url exceeds maximum length of {MAX_URL_LENGTH} characters."
        )

    try:
        parsed = urlparse(url)
    except Exception:
        return None, "file_url could not be parsed as a URL."

    if parsed.scheme != "https":
        return None, (
            f"file_url must use HTTPS. Got scheme '{parsed.scheme}'. "
            f"Only HTTPS URLs are accepted."
        )

    if parsed.username or parsed.password:
        return None, (
            "file_url must not contain credentials (user:pass). "
            "Use a public URL without authentication embedded in it."
        )

    hostname = parsed.hostname or ""
    if not hostname:
        return None, "file_url is missing a hostname."

    if hostname.lower() in _BLOCKED_HOSTNAMES:
        return None, (
            f"file_url hostname '{hostname}' is not allowed. "
            f"Use a public HTTPS URL."
        )

    if _PRIVATE_IP_PATTERNS.match(hostname):
        return None, (
            f"file_url hostname '{hostname}' resolves to a private/reserved "
            f"IP range. Use a public HTTPS URL."
        )

    # If it looks like an IP address, validate with ipaddress module
    try:
        addr = ipaddress.ip_address(hostname)
        if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
            return None, (
                f"file_url IP address '{hostname}' is in a private or reserved range."
            )
    except ValueError:
        pass  # Not an IP address — hostname, that's fine

    return url, None


class _HTMLTextExtractor(HTMLParser):
    """Extract visible text from HTML, skipping script/style tags."""

    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip = False
        elif tag.lower() in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def get_text(self) -> str:
        return html.unescape(" ".join("".join(self._parts).split()))


def extract_text_from_response(
    content: bytes,
    content_type: str,
) -> Tuple[Optional[str], Optional[str]]:
    """Extract text from raw response bytes given a content-type header.

    Returns:
        (text, None) on success.
        (None, error_message) on unsupported type or decode failure.
    """
    ct = content_type.lower().split(";")[0].strip()

    # PDF — extract text with pdfminer
    if ct == "application/pdf" or (ct == "" and content[:4] == b"%PDF"):
        try:
            text = pdf_extract_text(io.BytesIO(content))
            if not text or not text.strip():
                return None, (
                    "PDF appears to be scanned or image-only — no text layer found. "
                    "Convert to text or Markdown before uploading."
                )
            return text, None
        except Exception as exc:
            return None, f"Failed to extract text from PDF: {exc}"

    # Unsupported binary types
    unsupported = (
        "application/vnd.",
        "application/msword",
        "image/",
        "audio/",
        "video/",
    )
    for prefix in unsupported:
        if ct.startswith(prefix):
            return None, (
                f"File type '{ct}' is not supported. "
                f"Supported types: .txt, .md, .html, .pdf"
            )

    # HTML — strip tags
    if ct in ("text/html", "application/xhtml+xml"):
        try:
            raw = content.decode("utf-8", errors="replace")
        except Exception:
            raw = content.decode("latin-1", errors="replace")
        extractor = _HTMLTextExtractor()
        extractor.feed(raw)
        return extractor.get_text(), None

    # Plain text, markdown, octet-stream — decode as text
    if ct in (
        "text/plain", "text/markdown", "text/x-markdown",
        "application/octet-stream", "",
    ) or ct.startswith("text/"):
        try:
            return content.decode("utf-8"), None
        except UnicodeDecodeError:
            try:
                return content.decode("latin-1"), None
            except Exception as exc:
                return None, f"Could not decode file content: {exc}"

    return None, (
        f"File type '{ct}' is not supported. "
        f"Supported types: text/plain, text/markdown, text/html."
    )


async def fetch_file_content(url: str) -> Tuple[Optional[str], Optional[str]]:
    """Fetch a file from a public HTTPS URL and return its text content.

    Args:
        url: Validated HTTPS URL (run validate_file_url first).

    Returns:
        (text_content, None) on success.
        (None, error_message) on failure.
    """
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            timeout=FETCH_TIMEOUT_SECONDS,
        ) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    return None, (
                        f"Failed to fetch file_url: HTTP {response.status_code}. "
                        f"Verify the URL is publicly accessible."
                    )

                content_type = response.headers.get("content-type", "text/plain")

                # Stream with size limit
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        return None, (
                            f"File exceeds maximum size of "
                            f"{MAX_RESPONSE_BYTES // (1024*1024)}MB. "
                            f"Split your file or use dataset_id for bulk processing."
                        )
                    chunks.append(chunk)

                content = b"".join(chunks)

    except httpx.TimeoutException:
        return None, (
            f"Timeout fetching file_url after {FETCH_TIMEOUT_SECONDS}s. "
            f"Verify the URL is accessible."
        )
    except httpx.RequestError as exc:
        return None, f"Network error fetching file_url: {exc}"

    return extract_text_from_response(content, content_type)
