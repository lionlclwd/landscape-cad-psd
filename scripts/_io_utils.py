"""Shared console UTF-8, text sanitization, and IRI encoding helpers for skill scripts."""
from __future__ import annotations

import re
import sys
from urllib.parse import quote, urlsplit, urlunsplit

_WHITESPACE_RE = re.compile(r"[\xa0\u200b\u200c\u200d\ufeff\u3000\s]+")


def configure_utf8_stdio() -> None:
    """Ensure stdin, stdout and stderr use UTF-8 on Windows GBK consoles."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def clean_text(text: str | None) -> str:
    """Collapse non-breaking/zero-width spaces and normalize whitespace."""
    return _WHITESPACE_RE.sub(" ", text or "").strip()


def iri_to_uri(url: str) -> str:
    """Percent-encode non-ASCII path and query characters while preserving valid URI structure."""
    parts = urlsplit(url)
    path = quote(parts.path, safe="/%:@!$&'()*+,;=~-")
    query = quote(parts.query, safe="=&%/:?@!$'()*+,;~-")
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))
