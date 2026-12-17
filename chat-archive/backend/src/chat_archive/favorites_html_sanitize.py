"""Strict stdlib allowlist HTML sanitizer for WeChat note & article snapshots (PSU-2.317 / PSU-2.331).

Shared by both local ingestion and self-hosted remote sync ingestion so the
server never trusts client-supplied ``*_html_sanitized`` fields blindly.
Zero imports from ``chat_archive.local``.

Strips executable elements (``script``, ``style``, ``iframe``, ``object``,
``embed``, ``svg``, ``math``, ``form``, ``input``, ``meta``, ``link``), removes
all event handler attributes, blocks ``javascript:`` / ``data:`` URLs, blocks
remote tracking images (``http(s)://...`` inside ``<img>``), and only permits
same-origin ``/api/v1/favorites/...`` image references resolved or validated by
an allowlisted resolver.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlparse, urlsplit

_ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "br",
        "div",
        "section",
        "article",
        "span",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "s",
        "del",
        "mark",
        "blockquote",
        "pre",
        "code",
        "hr",
        "ul",
        "ol",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "a",
        "img",
        "figure",
        "figcaption",
    }
)
_VOID_TAGS: frozenset[str] = frozenset({"br", "hr", "img"})
_VOID_DROP_TAGS: frozenset[str] = frozenset({"embed"})
_DROP_CONTENT_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "style",
        "iframe",
        "object",
        "embed",
        "svg",
        "math",
        "form",
        "template",
        "noscript",
        "head",
        "title",
    }
)
_BLOCK_BREAK_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "br",
        "div",
        "section",
        "article",
        "blockquote",
        "pre",
        "hr",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "tr",
    }
)
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_NEWLINES_RE = re.compile(r"\n{3,}")
_SAFE_FAVORITE_IMG_PATH_RE = re.compile(
    r"^/api/v1/favorites/[A-Za-z0-9._-]+/attachments/[A-Za-z0-9._-]+$"
)
_SAFE_FAVORITE_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]+$")


@dataclass(frozen=True)
class SanitizedHtml:
    html: str
    plain_text: str


ImageSrcResolver = Callable[[str], str | None]


def preserve_favorite_img_src(raw: str) -> str | None:
    """Allow already-rewritten same-origin ``/api/v1/favorites/.../attachments/...`` URLs."""
    cleaned = raw.strip()
    if not cleaned or ".." in cleaned or "//" in cleaned or "\\" in cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme or parsed.netloc or parsed.fragment:
        return None
    if _SAFE_FAVORITE_IMG_PATH_RE.fullmatch(parsed.path) is None:
        return None
    if any(seg in {".", ".."} for seg in parsed.path.split("/")):
        return None
    if parsed.query:
        try:
            pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            return None
        seen_keys: set[str] = set()
        for key, value in pairs:
            if key in seen_keys:
                return None
            seen_keys.add(key)
            if key == "account_id":
                if not value or _SAFE_FAVORITE_ACCOUNT_ID_RE.fullmatch(value) is None:
                    return None
            elif key == "variant":
                if value != "thumbnail":
                    return None
            else:
                return None
    return cleaned


def _safe_href(raw: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() in {"http", "https", "mailto"}:
        return cleaned
    return None


def _safe_local_img_src(raw: str, resolver: ImageSrcResolver | None) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    if resolver is not None:
        mapped = resolver(cleaned)
        if mapped and mapped.startswith("/api/v1/favorites/") and ".." not in mapped:
            return mapped
    return None


class _AllowlistSanitizer(HTMLParser):
    def __init__(self, *, resolve_image_src: ImageSrcResolver | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self._resolve_image_src = resolve_image_src
        self._out: list[str] = []
        self._text: list[str] = []
        self._drop_depth = 0
        self._open_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _DROP_CONTENT_TAGS:
            if lower not in _VOID_DROP_TAGS:
                self._drop_depth += 1
            return
        if self._drop_depth > 0:
            return
        if lower in _BLOCK_BREAK_TAGS:
            self._text.append("\n")
        if lower not in _ALLOWED_TAGS:
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        rendered_attrs: list[str] = []
        if lower == "a":
            href = _safe_href(attr_map.get("href", ""))
            if href is not None:
                rendered_attrs.append(f'href="{html.escape(href, quote=True)}"')
                rendered_attrs.append('target="_blank"')
                rendered_attrs.append('rel="noopener noreferrer"')
        elif lower == "img":
            raw_src = attr_map.get("src") or attr_map.get("data-src") or attr_map.get("data-id") or ""
            safe_src = _safe_local_img_src(raw_src, self._resolve_image_src)
            if safe_src is None:
                return
            rendered_attrs.append(f'src="{html.escape(safe_src, quote=True)}"')
            alt = attr_map.get("alt", "").strip()
            rendered_attrs.append(f'alt="{html.escape(alt, quote=True)}"')
            rendered_attrs.append('loading="lazy"')
        elif lower in {"th", "td"}:
            for span_attr in ("colspan", "rowspan"):
                raw_span = attr_map.get(span_attr, "").strip()
                if raw_span.isdigit():
                    val = int(raw_span)
                    if 1 <= val <= 32:
                        rendered_attrs.append(f'{span_attr}="{val}"')

        attr_suffix = f" {' '.join(rendered_attrs)}" if rendered_attrs else ""
        self._out.append(f"<{lower}{attr_suffix}>")
        if lower not in _VOID_TAGS:
            self._open_stack.append(lower)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _DROP_CONTENT_TAGS:
            return
        self.handle_starttag(tag, attrs)
        if lower in _ALLOWED_TAGS and lower not in _VOID_TAGS and self._open_stack and self._open_stack[-1] == lower:
            self._open_stack.pop()
            self._out.append(f"</{lower}>")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _DROP_CONTENT_TAGS:
            if lower not in _VOID_DROP_TAGS and self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0:
            return
        if lower in _BLOCK_BREAK_TAGS:
            self._text.append("\n")
        if lower not in _ALLOWED_TAGS or lower in _VOID_TAGS:
            return
        if lower in self._open_stack:
            while self._open_stack:
                top = self._open_stack.pop()
                self._out.append(f"</{top}>")
                if top == lower:
                    break

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0 or not data:
            return
        self._out.append(html.escape(data, quote=False))
        self._text.append(data)

    def finalize(self) -> SanitizedHtml:
        while self._open_stack:
            top = self._open_stack.pop()
            self._out.append(f"</{top}>")
        raw_text = "".join(self._text)
        lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in raw_text.splitlines()]
        normalized = _NEWLINES_RE.sub("\n\n", "\n".join(lines)).strip()
        return SanitizedHtml(html="".join(self._out).strip(), plain_text=normalized)


def sanitize_favorite_html(
    raw_html: str,
    *,
    resolve_image_src: ImageSrcResolver | None = None,
) -> SanitizedHtml:
    """Sanitize untrusted note/article HTML to allowlisted safe HTML and plain text."""
    if not raw_html or not raw_html.strip():
        return SanitizedHtml(html="", plain_text="")
    parser = _AllowlistSanitizer(resolve_image_src=resolve_image_src)
    parser.feed(raw_html)
    parser.close()
    return parser.finalize()


__all__ = [
    "ImageSrcResolver",
    "SanitizedHtml",
    "preserve_favorite_img_src",
    "sanitize_favorite_html",
]
