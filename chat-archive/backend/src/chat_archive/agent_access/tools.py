"""Shared tool contract and output policy for parsed archive readers."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from typing import Literal, Protocol, cast, runtime_checkable
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from chat_archive.agent_access.policy import (
    MAX_SELECTION_MESSAGES,
    Grant,
    Identifier,
    SelectionHandoff,
)
from chat_archive.domain.app_card import AppCard
from chat_archive.search import normalize_search_text, parse_search_terms

Source = Literal["local", "remote"]
SearchKind = Literal["message", "conversation", "person", "file", "favorite"]
SearchMode = Literal["literal", "semantic", "hybrid"]
PrepareMode = Literal["none", "preview", "original"]
Document = dict[str, object]
TokenPayload = TypeAdapter(list[object])


class ToolError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AccessContext(Arguments):
    requested_conversation_ids: list[Identifier] = Field(
        default_factory=list,
        max_length=10,
        description="Optional known conversation IDs the user wants to add to the authorization scope (max 10).",
    )


class Search(Arguments):
    kind: SearchKind = Field(
        description=(
            "Search target: 'message' (text and voice-message transcripts), "
            "'conversation' (chat or group name), 'person' (contact/sender), "
            "'file' (attachment name), or 'favorite' (WeChat favorites, when authorized)."
        ),
    )
    query: str = Field(
        min_length=1,
        max_length=200,
        description="Search keywords, distinct phrase from a chat/screenshot, contact/group name, or filename.",
    )
    conversation_id: Identifier | None = Field(
        default=None,
        description="Optional conversation_id to restrict search to one authorized WeChat chat.",
    )
    date_from: int | None = Field(
        default=None,
        ge=0,
        description="Optional inclusive lower bound as a Unix timestamp in seconds.",
    )
    date_to: int | None = Field(
        default=None,
        ge=0,
        description="Optional inclusive upper bound as a Unix timestamp in seconds.",
    )
    cursor: str | None = Field(
        default=None,
        max_length=4096,
        description="Opaque pagination cursor returned by a previous liaoji_search call.",
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=30,
        description="Maximum number of matches to return per page (1-30, default 15).",
    )
    mode: SearchMode = Field(
        default="literal",
        description=(
            "Search mode for kind='message' or kind='favorite': 'literal' (default exact/FTS keyword match), "
            "'semantic' (vector meaning search when semantic indexing is enabled), "
            "or 'hybrid' (literal matches plus deduplicated semantic supplements)."
        ),
    )

    @model_validator(mode="after")
    def check_mode(self) -> Search:
        if self.mode != "literal" and self.kind not in {"message", "favorite"}:
            raise ValueError("Semantic and hybrid search modes require kind='message' or kind='favorite'")
        if self.mode == "semantic" and self.cursor is not None:
            raise ValueError("Semantic search mode does not support pagination cursors")
        if self.kind == "favorite" and self.conversation_id is not None:
            raise ValueError("conversation_id filter is not supported for kind='favorite'")
        return self


class MessageRef(Arguments):
    conversation_id: Identifier = Field(
        description="Stable conversation_id returned by liaoji_search or liaoji_get_access_context.",
    )
    message_id: Identifier = Field(
        description="Stable message_id within the conversation.",
    )


class Context(Arguments):
    conversation_id: Identifier = Field(
        description="Target authorized WeChat conversation_id.",
    )
    message_id: Identifier | None = Field(
        default=None,
        description="Anchor message_id (provide exactly one of message_id or timestamp).",
    )
    timestamp: int | None = Field(
        default=None,
        ge=0,
        description="Anchor Unix timestamp in seconds (provide exactly one of message_id or timestamp).",
    )
    before: int = Field(
        default=5,
        ge=0,
        le=15,
        description="Number of messages to include before the anchor (0-15, default 5).",
    )
    after: int = Field(
        default=5,
        ge=0,
        le=15,
        description="Number of messages to include after the anchor (0-15, default 5).",
    )

    @model_validator(mode="after")
    def one_anchor(self) -> Context:
        if (self.message_id is None) == (self.timestamp is None):
            raise ValueError("Provide one anchor")
        return self


class Messages(Arguments):
    messages: list[MessageRef] = Field(
        min_length=1,
        max_length=20,
        description="Stable message references to fetch (1-20; must be exactly 1 when cursor is provided).",
    )
    cursor: str | None = Field(
        default=None,
        max_length=4096,
        description="Opaque continuation cursor for reading the next fragment of one truncated message.",
    )

    @model_validator(mode="after")
    def one_continuation(self) -> Messages:
        if self.cursor is not None and len(self.messages) != 1:
            raise ValueError("A continuation identifies one message")
        return self


class MessagePosition(Arguments):
    ref: MessageRef
    digest: str
    text_offset: int = Field(default=0, ge=0)
    transcript_offset: int = Field(default=0, ge=0)
    forward_index: int = Field(default=0, ge=0)
    forward_offset: int = Field(default=0, ge=0)
    attachment_offset: int = Field(default=0, ge=0)


class FileRef(MessageRef):
    attachment_id: Identifier = Field(
        description="Attachment identifier from a message's attachments list or liaoji_search(kind='file').",
    )


class ReadFile(FileRef):
    mode: Literal["info", "text", "preview"] = Field(
        default="info",
        description="'info' for metadata only, 'text' for UTF-8 text files, or 'preview' for an inline PNG/JPEG image.",
    )
    cursor: str | None = Field(
        default=None,
        max_length=4096,
        description="Opaque continuation cursor from a previous mode='text' response.",
    )
    image_variant: Literal["auto", "original"] = Field(
        default="auto",
        description="'auto' for thumbnail/default preview or 'original' for full-resolution detail (preview mode only).",
    )

    @model_validator(mode="after")
    def check_mode(self) -> ReadFile:
        if self.cursor is not None and self.mode != "text":
            raise ValueError("A file continuation requires text mode")
        if self.image_variant == "original" and self.mode != "preview":
            raise ValueError("An image variant requires preview mode")
        return self


class FilePosition(Arguments):
    digest: str
    offset: int = Field(gt=0)


class Downloads(Arguments):
    files: list[FileRef] = Field(
        min_length=1,
        max_length=5,
        description="Attachment references to issue temporary authenticated download URLs for (1-5).",
    )


class SyncConversation(Arguments):
    conversation_id: Identifier = Field(
        description="Specific authorized conversation_id to incrementally refresh from local WeChat storage.",
    )


class GetSelection(Arguments):
    selection_id: str = Field(
        min_length=5,
        max_length=64,
        pattern=r"^sel_[A-Za-z0-9]+$",
        description="Short-lived selection handoff ID (e.g. sel_k9m2p4x7q8ab) generated from selected messages.",
    )
    cursor: str | None = Field(
        default=None,
        min_length=1,
        max_length=4096,
        description="Opaque pagination cursor returned by a previous liaoji_get_selection call.",
    )


class FavoriteRef(Arguments):
    favorite_id: Identifier = Field(
        description="Stable favorite_id returned by liaoji_search(kind='favorite').",
    )


@dataclass(frozen=True)
class File:
    ref: FileRef
    name: str | None
    mime_type: str | None
    size: int | None
    status: str
    variant: str | None
    open_bytes: Callable[[], Iterator[bytes]] | None = None
    open_preview: Callable[[], Iterator[bytes]] | None = None
    prepare_attempted: bool = False

    @property
    def open_original(self) -> Callable[[], Iterator[bytes]] | None:
        return None if self.variant == "thumbnail" else self.open_bytes

    @property
    def original_status(self) -> str:
        if self.open_original is not None:
            return "available"
        if self.open_preview is not None or (self.variant == "thumbnail" and self.open_bytes is not None):
            return "thumbnail_only"
        if self.status in {"not_ready", "not_synced", "discovered", "locating", "decrypting",
                           "transcoding", "evicted"}:
            return "not_ready"
        return "unavailable"

    def metadata(self) -> Document:
        data: Document = {
            "ref": self.ref.model_dump(),
            "name": self.name,
            "mime_type": self.mime_type,
            "size": self.size,
            "status": self.status,
            "original_status": self.original_status,
            "variant": self.variant,
        }
        if self.prepare_attempted:
            data["prepare_attempted"] = True
        return data


@dataclass(frozen=True)
class SearchPage:
    items: list[Document]
    next_position: str | None = None
    status: str = "ready"
    semantic_items: list[Document] | None = None
    semantic_status: str | None = None
    indexed_ratio: float | None = None
    covered_until: int | None = None
    semantic_error_code: str | None = None


class ArchiveReader(Protocol):
    @property
    def source(self) -> Source: ...

    search_kinds: tuple[SearchKind, ...]

    def freshness(self, grant: Grant) -> int | None: ...
    def search(self, grant: Grant, args: Search, position: str | None) -> SearchPage: ...
    def message(self, grant: Grant, ref: MessageRef) -> Document | None: ...
    def context(self, grant: Grant, args: Context) -> list[Document] | None: ...
    def file(self, grant: Grant, ref: FileRef) -> File | None: ...


@runtime_checkable
class ChatVisibilityReader(Protocol):
    def is_chat_visible(self, grant: Grant, conversation_id: str) -> bool: ...


@runtime_checkable
class MediaPrepareReader(Protocol):
    @property
    def supports_media_prepare(self) -> bool: ...

    def file(self, grant: Grant, ref: FileRef, *, prepare: PrepareMode = "none") -> File | None: ...


@runtime_checkable
class ConversationSyncReader(Protocol):
    @property
    def supports_conversation_sync(self) -> bool: ...

    def sync_conversation(
        self,
        grant: Grant,
        conversation_id: str,
        *,
        is_authorized: Callable[[], bool] | None = None,
    ) -> Document: ...


@runtime_checkable
class SemanticSearchReader(Protocol):
    @property
    def supports_semantic_search(self) -> bool: ...


@runtime_checkable
class FavoritesAgentReader(Protocol):
    @property
    def supports_favorites(self) -> bool: ...

    def search_favorites(self, grant: Grant, args: Search, position: str | None) -> SearchPage: ...

    def get_favorite(self, grant: Grant, favorite_id: str) -> Document | None: ...


@dataclass(frozen=True)
class SelectionSummary:
    message_count: int
    media_count: int
    start_at: int | None
    end_at: int | None


class SelectionNotFoundError(LookupError):
    """Raised when the target account, conversation, or any selected message is missing."""


@runtime_checkable
class SelectionValidationReader(Protocol):
    def validate_selection(
        self,
        archive_id: str,
        account_id: str,
        conversation_id: str,
        message_ids: Sequence[str],
    ) -> SelectionSummary: ...


@runtime_checkable
class SelectionStore(Protocol):
    def get_selection(
        self,
        selection_id: str,
        *,
        archive_id: str,
        account_id: str,
        is_conversation_allowed: Callable[[str], bool],
        now: int | None = None,
    ) -> SelectionHandoff | None: ...


def _is_composing_unit(ch: str) -> bool:
    if unicodedata.combining(ch) != 0:
        return True
    code = ord(ch)
    return (
        code in (0xFF9E, 0xFF9F)
        or 0x1160 <= code <= 0x11FF
        or 0xD7B0 <= code <= 0xD7FF
    )


def _find_normalized_span(text: str, query: str) -> tuple[int, int] | None:
    """Locate ``query`` inside ``text`` under ``normalize_search_text`` and return original offsets."""
    norm_needle = normalize_search_text(" ".join(query.split()))
    if not norm_needle:
        return None
    full_norm = normalize_search_text(text)
    full_found = full_norm.find(norm_needle)
    if full_found < 0:
        return None
    norm_parts: list[str] = []
    spans: list[tuple[int, int]] = []
    length = len(text)
    index = 0
    while index < length:
        end = index + 1
        while end < length and _is_composing_unit(text[end]):
            end += 1
        piece = normalize_search_text(text[index:end])
        if piece:
            norm_parts.append(piece)
            spans.extend([(index, end)] * len(piece))
        index = end
    if "".join(norm_parts) == full_norm:
        return spans[full_found][0], spans[full_found + len(norm_needle) - 1][1]
    # Exact whole-string prefix verification fallback for any remaining cross-cluster interaction.
    prefix_target = full_norm[:full_found]
    end_target = full_norm[: full_found + len(norm_needle)]
    orig_start = 0
    for pos in range(length + 1):
        pref = normalize_search_text(text[:pos])
        if len(pref) <= len(prefix_target) and prefix_target.startswith(pref):
            orig_start = pos
        elif len(pref) > len(prefix_target) + 4:
            break
    orig_end = length
    for pos in range(orig_start + 1, length + 1):
        if normalize_search_text(text[:pos]).startswith(end_target):
            orig_end = pos
            break
    return orig_start, max(orig_start + 1, orig_end)


def transcript_search_excerpt(
    text: str, query: str, *, limit: int = 240
) -> tuple[str, bool]:
    """Return a bounded excerpt of a voice transcript centered on the matched query."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned, False
    terms = parse_search_terms(query)
    span: tuple[int, int] | None = None
    if len(terms) > 1:
        span = _find_normalized_span(cleaned, " ".join(terms))
    if span is None and terms:
        candidates = [
            found
            for term in terms
            if (found := _find_normalized_span(cleaned, term)) is not None
        ]
        if candidates:
            span = min(candidates, key=lambda item: (item[0], -(item[1] - item[0])))
    elif span is None:
        span = _find_normalized_span(cleaned, query)
    if span is not None:
        match_start, match_end = span
        match_len = max(1, match_end - match_start)
        lead = min(40, max(0, (limit - match_len) // 3))
        start = max(0, min(match_start - lead, len(cleaned) - limit))
        return cleaned[start : start + limit], True
    return cleaned[:limit], True


def message_document(
    ref: MessageRef,
    *,
    created_at: int,
    message_type: str | None,
    sender_id: str | None,
    sender_name: str | None,
    text: str,
    reply: str | None,
    card: AppCard | None,
    attachments: list[Document],
    transcript: str | None = None,
) -> Document:
    forwarded = None
    if card is not None and card.items:
        pending = [(item, [index]) for index, item in reversed(list(enumerate(card.items)))]
        items: list[Document] = []
        source_truncated = card.truncated
        while pending:
            item, path = pending.pop()
            items.append({"path": path, "sender": item.sender, "created_at": item.created_at,
                          "kind": item.kind, "text": item.text or "", "name": item.file_name})
            if item.nested is not None:
                source_truncated = source_truncated or item.nested.truncated
                pending.extend((child, [*path, index]) for index, child in reversed(list(enumerate(item.nested.items))))
        forwarded = {
            "items": items, "source_truncated": source_truncated,
        }
    return {
        "ref": ref.model_dump(), "created_at": created_at, "message_type": message_type,
        "sender_id": sender_id, "sender_name": sender_name, "text": text,
        "transcript": transcript,
        "reply": {"message_id": reply, "conversation_id": ref.conversation_id} if reply else None,
        "forwarded": forwarded, "attachments": attachments,
    }


@dataclass(frozen=True)
class ToolAnnotations:
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    open_world: bool = False

    def to_mcp(self) -> Document:
        return {
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "idempotentHint": self.idempotent,
            "openWorldHint": self.open_world,
        }


SERVER_WEBSITE_URL = "https://liaoji.gcdev.dev"
_INLINE_ICON_PNG_DATA_URI = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAYAAABXAvmHAAAE7klEQVR42u2ZbYhUVRjHf+fcM3dm7rzs6K4Smr0IhX5oUchCciGMJTAh+xCFBiF9yC9Bi+GHAomgCIWKlLAX8kOlEogJhoWEioa1VGpSWaBJLxRq2u7szOzce176sKtmunNn9mVWaR44cD9cDs//PM//ef7POaL92S7HdWyS69xaAFoAWgBaACbX1Fg3EEI09L9zbvIBSCERQmCsQRtNIy4p6Y24p3V2YgEIBFIKitUykdbkUxkK6RxSSIiFIXDOUQzLV0TBOkclqpD101hcQ1FS9Z+6wFhLX6VC1y2dPDq/m4Wz5tAetOEJGZs2nqc4X+7n/ndXc65cJOEpnHMYZ8n5AXfcMJsvf/mOwE+jpMTWCULV63xoNEp6vPHQap5Y8AAi4UMUgjX1JD54CjUcxX/zx1pLUiXY+fhL7Pj+c57ZtZHQaHxP1QVC1UNSYy1Kenz42AssnruIqHQOG1aGuFAncRUQGX3VtLRYqjpk5cKHuakwnUfeX4uxFikkLiY1ZXydlRSrFdYtWcXiuYsYLJ5BComSHlIIRINrJG4JIdGlM9w39x7WLVlFsVpBSjm2PiCFpBiW6Lq1k5ULlhKVzqO8xMTVdC9BOHCelQuW0jW7k2K1NFwgRg1AEGrNivndiISPdRbBxJp1FpHwWTGvm1BrZEyfqQlAW0NbKsNds+aAjmI3GxdpICXoiLtnzaEtlUHHFAlZm7yGfCrD9KAARl9WQSbKBIDRTAsK5IcB1Or2NauQG+aBlOPruBTiYjRHiqqUIjb/x0ULNUxU6TGoQyJjQICxZkR50RQx16jw+6vcT0dQYMOyHgCe+uhVzpb7GxaFzQcgBJHRLJ/XzZp7l3Nj+wwA7px5O+v3b0XrCEYBQjXr5I3RtAd5Xl/WA1YTlvsBmJlv57UHnyYKK5hRFIqmppAUgigsAwJvOO8jHQEhnpC4a50DF7r7f0GBwLVm4qs1AQTWWay1TXfMWjs8oYmas5Ic2X+HkpJitczZcj9Ij2ZcojoA6XG63Ef/YAkla0tqGdd0+gYH+Or3H0H5o5pZRyPmSPj0/nqcvsFSbJOTtTdzKKnYcuQzMFFTtJAUAheFfHB4D76Kn8pk3GnkkwF7T3zDlq8/xc9OITTRhDkf6ohEZiqbe3dx4Oej5JJBbNRlfEgdGT9Fz8cbOfhTL+lcR+ytgXOu7mWdQ1uDc5Z0fhp7fzjImt2byCYDrI1nnRd03fx87E9SUtWa7cf2MT3I0TnjNnD2ipSybohuCU8hpaxreSqBSmYQQvDOFzt4cvt6tDUkPC92HgYQ9b7QeFJSjqpk/TTHejbTkc6jjb4owrQ1JP00CDhbPHdB2dc0Yw1/lvro/e04W4/s4eDJo2STwfhfq1witEcuGVxWl621SClIZgqcOH2KtZ+8zaFTx/CUik01Yy39gyX6qiV8TzElyGGtq9v5hqXEUM7ai9/aGlLpLNpoNuzfyst73+PMwN9k/HR94Qc86dERtGGdw1jbHC2krUFIj1S2wKGTR3hu91vsP3mYtlSGqUF+yBFRX9dyuNi5d1wBOOeYGuToi6q8uHsTb36xk9BopmUKGGcvOeOuwet15xzKU2w7uo9XDmzj2z9O0B60kUr4YzrFMc0ajb4TSyEYCAfxhCDjpyfN8VGnkHWOrJ+GMebupD5wNEPUtQaaFoAWgP8JgH8AxWtCsOTnF1YAAAAASUVORK5CYII="
)
_INLINE_ICON_SVG_DATA_URI = (
    "data:image/svg+xml;base64,"
    "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSIxNiIgaGVpZ2h0PSIxNiIgdmlld0JveD0iMCAwIDE2IDE2IiByb2xlPSJpbWciIGFyaWEtbGFiZWxsZWRieT0idGl0bGUiPgogIDx0aXRsZSBpZD0idGl0bGUiPuiBiuiusCDCtyAxNiDlg4/ntKDlm77moIc8L3RpdGxlPgogIDxyZWN0IHg9IjEiIHk9IjEiIHdpZHRoPSIxNCIgaGVpZ2h0PSIxNCIgcng9IjQiIGZpbGw9IiMxMzdhM2QiLz4KICA8cGF0aCBkPSJNNiA0SDlWOEwxMCA3TDExIDhWNC4yQzEyLjIgNC42IDEzIDUuNyAxMyA3VjlDMTMgMTAuNyAxMS43IDEyIDEwIDEySDdMNCAxNFYxMS4yQzMuNCAxMC42IDMgOS44IDMgOVY3QzMgNS4zIDQuMyA0IDYgNFoiIGZpbGw9IiNmY2Y1ZWIiLz4KPC9zdmc+"
)
SERVER_ICONS: tuple[Document, ...] = (
    {
        "src": f"{SERVER_WEBSITE_URL}/apple-touch-icon.png",
        "mimeType": "image/png",
        "sizes": ["180x180"],
    },
    {
        "src": f"{SERVER_WEBSITE_URL}/favicon.svg",
        "mimeType": "image/svg+xml",
        "sizes": ["any"],
    },
    {
        "src": _INLINE_ICON_PNG_DATA_URI,
        "mimeType": "image/png",
        "sizes": ["48x48"],
    },
    {
        "src": _INLINE_ICON_SVG_DATA_URI,
        "mimeType": "image/svg+xml",
        "sizes": ["any"],
    },
)
MAX_PROMPT_ARG_LENGTH = 1_000
SEARCH_QUERY_MAX_LENGTH = 200


def server_info() -> Document:
    return {
        "name": "liaoji",
        "title": "聊册 (Liaoji)",
        "version": "1.0.0",
        "description": (
            "WeChat (微信) chat history archive (聊册): search messages, voice transcripts, "
            "conversations, people, and attachments, and read bounded surrounding context."
        ),
        "websiteUrl": SERVER_WEBSITE_URL,
        "icons": [dict(icon) for icon in SERVER_ICONS],
    }


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[Arguments]
    annotations: ToolAnnotations = ToolAnnotations()
    title: str = ""


@dataclass(frozen=True)
class PromptArgument:
    name: str
    description: str
    required: bool = False

    def to_mcp(self) -> Document:
        return {
            "name": self.name,
            "description": self.description,
            "required": self.required,
        }


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    title: str
    description: str
    arguments: tuple[PromptArgument, ...]
    render: Callable[[dict[str, str]], str]

    def to_mcp(self) -> Document:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "arguments": [arg.to_mcp() for arg in self.arguments],
        }


def _render_screenshot_context(args: dict[str, str]) -> str:
    hint = args.get("hint", "")
    extra = f"\n补充线索：{hint}" if hint else ""
    long_hint_note = (
        f"\n注意：补充线索长度超过 {SEARCH_QUERY_MAX_LENGTH} 字，切勿整段传入 `liaoji_search`；请拆解为 {SEARCH_QUERY_MAX_LENGTH} 字以内的短语。"
        if len(hint) > SEARCH_QUERY_MAX_LENGTH
        else ""
    )
    return (
        "请使用聊册 (Liaoji) MCP 在我已授权的微信聊天记录中查找当前聊天截图或对话片段的完整上下文："
        f"{extra}{long_hint_note}\n"
        "执行步骤：\n"
        f"1. 从截图或引用内容中提取最具区分度的短语（每条检索词必须 <= {SEARCH_QUERY_MAX_LENGTH} 字，避开长段照搬）、"
        "联系人/群聊名称、文件名或大致时间。\n"
        "2. 若截图或线索明确指出了群聊或联系人名称，先调用 `liaoji_search(kind=\"conversation\", query=...)` 唯一定位 `conversation_id`："
        "若零命中或出现重名/多个候选，先停止并向用户澄清确认，不得回退全局搜索把其他会话混入答案；唯一定位后，后续每次 `liaoji_search` 都必须带上该 `conversation_id`。\n"
        "3. 调用 `liaoji_search`（优先 `kind=\"message\"`，必要时配合 `person`/`file`）定位原消息引用；"
        "若不确定可见授权范围，可调用 `liaoji_get_access_context`。\n"
        "4. 调用 `liaoji_get_context`（如 `before=10, after=10`）读取命中消息前后的完整对话窗口。\n"
        "5. 如涉及被截断的长文本、合并转发、语音转写或关键图片/文件，再按需调用 `liaoji_get_messages` 或 `liaoji_read_file`。\n"
        "6. 按时间顺序列出关键前后文，明确区分「截图本身」与「从聊册归档补全的背景事实」，严禁混入非目标会话内容。"
    )


def _render_search_chat(args: dict[str, str]) -> str:
    query = args["query"]
    chat = args.get("chat", "")
    long_query_note = (
        f"\n注意：上方输入共 {len(query)} 字，超过 `liaoji_search.query` 的 {SEARCH_QUERY_MAX_LENGTH} 字上限，"
        f"切勿原文直接传入 `liaoji_search`（会报错 -32602）；请先提炼 1–3 个 <= {SEARCH_QUERY_MAX_LENGTH} 字的核心辨识短语分别检索。"
        if len(query) > SEARCH_QUERY_MAX_LENGTH
        else f"\n提示：`liaoji_search.query` 上限为 {SEARCH_QUERY_MAX_LENGTH} 字；如原文较长，请先提取核心辨识短语再检索。"
    )
    if chat:
        scope_step = (
            f"1. 先调用 `liaoji_search(kind=\"conversation\", query={json.dumps(chat, ensure_ascii=False)})` "
            "唯一定位目标会话的 `conversation_id`。\n"
            "2. 严格核对候选结果：如果零命中或出现重名/多个候选，必须立即停止并向用户澄清确认具体会话，"
            "不得擅自猜测，也不得回退到不带 `conversation_id` 的全局搜索。\n"
            "3. 唯一确定 `conversation_id` 后，后续每次 `liaoji_search`（包括 `kind=\"message\"`、`kind=\"file\"`、`kind=\"person\"`）"
            "都必须传入该 `conversation_id`，只在该目标会话内检索。\n"
            "4. 对目标会话内最相关的命中调用 `liaoji_get_context` 读取前后文，避免断章取义。\n"
            "5. 整理结果时注明发送人、时间与结论，且答案只能引用该目标会话的记录；若该会话内无命中，直接说明并建议换关键词或核对同步状态。"
        )
    else:
        scope_step = (
            "1. 调用 `liaoji_search`（优先 `kind=\"message\"` 覆盖文字与语音转写，必要时补查 `file` / `person`）获取相关记录。\n"
            "2. 对最相关的命中调用 `liaoji_get_context` 读取前后文，避免断章取义。\n"
            "3. 整理结果时注明所属会话、发送人、时间与结论；若有效授权下无命中，建议换关键词或确认是否需要检查授权范围。"
        )
    return (
        f"请使用聊册 (Liaoji) MCP 在我已授权的微信聊天记录中检索「{query}」"
        + (f"（限定聊天：{chat}）" if chat else "")
        + "。"
        + long_query_note
        + "\n"
        + scope_step
    )


def _render_summarize_topic(args: dict[str, str]) -> str:
    topic = args["topic"]
    chat = args.get("chat", "")
    long_topic_note = (
        f"\n注意：主题描述超过 {SEARCH_QUERY_MAX_LENGTH} 字，切勿整段传入 `liaoji_search`；"
        f"请先拆解为多个 <= {SEARCH_QUERY_MAX_LENGTH} 字的辨识短语分别检索。"
        if len(topic) > SEARCH_QUERY_MAX_LENGTH
        else f"\n提示：`liaoji_search.query` 上限为 {SEARCH_QUERY_MAX_LENGTH} 字，可拆分为多个简短辨识短语检索。"
    )
    if chat:
        steps = (
            f"1. 先调用 `liaoji_search(kind=\"conversation\", query={json.dumps(chat, ensure_ascii=False)})` "
            "唯一定位目标会话的 `conversation_id`。\n"
            "2. 若零命中或出现重名/多个候选，必须立即停止并向用户澄清确认具体会话，"
            "不得回退到不带 `conversation_id` 的全局搜索。\n"
            "3. 唯一确定 `conversation_id` 后，后续每次 `liaoji_search`（覆盖消息、语音转写与附件文件）都必须传入该 `conversation_id`。\n"
            "4. 对目标会话内的关键节点调用 `liaoji_get_context` / `liaoji_get_messages` 核对完整对话、回复引用与合并转发。\n"
            "5. 仅依据该目标会话的记录按时间线总结：讨论背景、各方观点、已确认结论、待办/未决事项及相关附件。"
        )
    else:
        steps = (
            "1. 用 `liaoji_search` 搜索相关消息、语音转写与附件文件（可拆分近义关键词多搜一次）。\n"
            "2. 对关键节点调用 `liaoji_get_context` / `liaoji_get_messages` 核对完整对话、回复引用与合并转发内容。\n"
            "3. 按时间线总结：讨论背景、各方观点、已确认结论、待办/未决事项，以及涉及的关键附件（跨会话时明确标出各自会话名）。"
        )
    return (
        f"请使用聊册 (Liaoji) MCP 梳理微信聊天记录中关于「{topic}」的讨论脉络"
        + (f"（限定聊天：{chat}）" if chat else "")
        + "："
        + long_topic_note
        + "\n"
        + steps
    )


PROMPTS: dict[str, PromptTemplate] = {
    "screenshot_context": PromptTemplate(
        name="screenshot_context",
        title="查聊天截图上下文",
        description="根据聊天截图或引用片段，在聊册微信归档中搜索原消息并补全前后完整上下文。",
        arguments=(
            PromptArgument(
                name="hint",
                description="可选补充线索（如群名、联系人、大致日期或关注的问题）。",
                required=False,
            ),
        ),
        render=_render_screenshot_context,
    ),
    "search_chat": PromptTemplate(
        name="search_chat",
        title="搜索微信聊天记录",
        description="在聊册微信归档中按关键词、联系人、群聊或文件名检索消息并查看上下文。",
        arguments=(
            PromptArgument(
                name="query",
                description="要搜索的关键词、原话片段、联系人或文件名。",
                required=True,
            ),
            PromptArgument(
                name="chat",
                description="可选：限定搜索的聊天对象或群聊名称。",
                required=False,
            ),
        ),
        render=_render_search_chat,
    ),
    "summarize_chat_topic": PromptTemplate(
        name="summarize_chat_topic",
        title="梳理话题聊天脉络",
        description="追踪聊册微信归档中某个话题的讨论时间线、关键结论与相关文件。",
        arguments=(
            PromptArgument(
                name="topic",
                description="要梳理的主题、项目或事项。",
                required=True,
            ),
            PromptArgument(
                name="chat",
                description="可选：限定聊天的对象或群聊名称。",
                required=False,
            ),
        ),
        render=_render_summarize_topic,
    ),
}

_BASE_INSTRUCTIONS = (
    "Liaoji (聊册) provides access to the user's authorized WeChat (微信) chat history archive, "
    "including text messages, voice-message transcripts (语音转写), replies, merged forwarded "
    "records, and attachments.\n\n"
    "When to use proactively:\n"
    "- The user shares a WeChat chat screenshot (聊天截图) or pastes a chat snippet—even without "
    "explicitly asking to search or check context (即使仅发图未明说查上下文)—whenever prior "
    "messages, surrounding discussion, or follow-up conclusions may help answer accurately "
    "(skip only if the user explicitly asks solely to transcribe or translate the image text).\n"
    "- The user asks about past WeChat discussions, group chats (群聊), contacts, decisions, "
    "voice messages, or shared files.\n\n"
    "Recommended workflow:\n"
    "1. Extract concise distinctive phrases (<= 200 chars for `liaoji_search.query`), sender/group "
    "names, filenames, or approximate timestamps from the user's message or screenshot.\n"
    "2. If a specific chat or group is named (in the user's request or screenshot title), first "
    "call `liaoji_search(kind='conversation')` to resolve its unique `conversation_id`. If zero or "
    "multiple candidates match, stop and clarify instead of falling back to an unfiltered search; "
    "once uniquely resolved, pass that `conversation_id` in every subsequent `liaoji_search` call.\n"
    "3. Call `liaoji_search` (`kind='message'` searches text and voice transcripts; also supports "
    "`conversation`, `person`, and `file`). Call `liaoji_get_access_context` if you need to "
    "confirm authorized scope or data freshness.\n"
    "4. Call `liaoji_get_context` with the matched `conversation_id` + `message_id` (or `timestamp`) "
    "to read surrounding messages before and after the match.\n"
    "5. Use `liaoji_get_messages` for full long text/forwards/transcripts and `liaoji_read_file` "
    "or `liaoji_get_downloads` when attachment content is needed."
)
_SYNC_INSTRUCTION_SUFFIX = (
    "\n6. Only if expected recent messages are missing in a specific known `conversation_id`, "
    "call `liaoji_sync_conversation` once to refresh from local WeChat storage, then re-query."
)


TOOLS = {
    "liaoji_get_access_context": Tool(
        "Inspect which WeChat (微信) chats and capabilities are currently authorized in Liaoji (聊册), "
        "plus archive freshness. Call this when you need to confirm accessible scope or when a search "
        "returns empty. If the user requests additional known conversation IDs, pass them in "
        "requested_conversation_ids to obtain one user review link.",
        AccessContext,
        title="查看聊册授权范围 (Get Access Context)",
    ),
    "liaoji_search": Tool(
        "Search the user's authorized WeChat (微信) chat archive in Liaoji (聊册) for messages "
        "(including voice-message transcripts / 语音转写), conversations/groups, people, or filenames. "
        "Use proactively whenever the user shares a WeChat chat screenshot (聊天截图)—even without "
        "explicitly asking for context (即使仅发图未明说查上下文)—or asks about past chats, "
        "contacts, or shared files: extract concise distinctive phrases (<= 200 chars), names, or "
        "filenames; if a specific chat/group is identified, resolve its unique conversation_id first "
        "and pass conversation_id in every follow-up search; then call liaoji_get_context to read "
        "surrounding messages.",
        Search,
        title="搜索微信聊天记录 (Search WeChat Archive)",
    ),
    "liaoji_get_context": Tool(
        "Read a bounded chronological window of messages before and after an anchor message_id or "
        "Unix timestamp within one WeChat (微信) conversation in Liaoji (聊册). Use right after "
        "liaoji_search—especially when investigating a chat screenshot (聊天截图) or verifying what "
        "happened before and after a quoted message—to inspect surrounding dialogue, replies, "
        "forwarded records, voice transcripts, and attachments.",
        Context,
        title="读取聊天上下文窗口 (Get Chat Context)",
    ),
    "liaoji_get_messages": Tool(
        "Read complete WeChat (微信) messages by stable references in Liaoji (聊册), including full "
        "long text, voice transcripts, merged forwarded records, and attachment lists. For truncated "
        "items, call again with one message ref and its next_cursor until continuation_complete is "
        "true; a final fragment is not the entire message.",
        Messages,
        title="按引用读取完整消息 (Get Messages)",
    ),
    "liaoji_read_file": Tool(
        "Read metadata, UTF-8 text, or a validated PNG/JPEG preview for a WeChat (微信) attachment in "
        "Liaoji (聊册). For complete text, pass next_cursor as cursor with the same attachment and "
        "mode=text until continuation_complete. For original image detail request mode=preview and "
        "image_variant=original. In local desktop mode, explicit preview, original, text, or "
        "download requests prepare uncached source artifacts on demand when available; mode=info "
        "reads current status only. If the original is too large, use liaoji_get_downloads. "
        "Report unavailable, thumbnail_only, or corrupt content when it limits the answer.",
        ReadFile,
        title="查看聊天附件与图片 (Read Chat Attachment)",
    ),
    "liaoji_get_downloads": Tool(
        "Get Bearer-authenticated temporary download URLs for available archived original WeChat "
        "(微信) attachments in Liaoji (聊册) when originals exceed inline preview limits. If no URL "
        "is returned, check original_status and status before relying on the attachment.",
        Downloads,
        title="获取附件原件下载链接 (Get Attachment Downloads)",
    ),
    "liaoji_get_selection": Tool(
        "Read user-selected WeChat (微信) messages referenced by a short-lived selection_id "
        "(sel_*) from Liaoji (聊册), verifying real-time grant scope and returning up to 20 "
        "messages per page with full text, voice transcripts, replies, forwarded cards, and "
        "attachment references. If has_more is true, call again with selection_id and next_cursor.",
        GetSelection,
        title="读取用户多选消息 (Get Selected Messages)",
    ),
}

SELECTION_PAGE_SIZE = 20

SYNC_CONVERSATION_TOOL_NAME = "liaoji_sync_conversation"
SYNC_CONVERSATION_TOOL = Tool(
    "Incrementally refresh ONE known authorized WeChat (微信) conversation from local WeChat "
    "storage in Liaoji (聊册). Always search or read the archive first; call this ONLY when the "
    "target information is missing AND you already know the specific conversation_id, then "
    "re-query that chat. If still missing or the conversation is unknown, ask the user for "
    "details instead of scanning or polling multiple conversations.",
    SyncConversation,
    ToolAnnotations(read_only=False, destructive=False, idempotent=True, open_world=False),
    title="增量同步单个微信会话 (Sync One Conversation)",
)

GET_FAVORITE_TOOL_NAME = "liaoji_get_favorite"
GET_FAVORITE_TOOL = Tool(
    "Read one complete WeChat (微信) favorite item by stable favorite_id in Liaoji (聊册), "
    "including title, summary, full text, note text, saved WeChat article snapshot text (if "
    "preserved locally), nested chat records, source jump metadata (only when the source chat "
    "is also authorized), and attachment metadata. Requires explicit favorites authorization.",
    FavoriteRef,
    title="读取微信收藏详情 (Get WeChat Favorite)",
)

FAVORITE_TEXT_LIMIT = 12_000

TEXT_LIMIT = 8_192
TEXT_FILE_LIMIT = 1_048_576
IMAGE_LIMIT = 131_072
IMAGE_PIXEL_LIMIT = 4_000_000
_TEXT_MIME_TYPES = {"text/plain", "text/csv", "text/markdown"}
_RASTER_FORMATS = {
    "image/png": ("PNG", b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": ("JPEG", b"\xff\xd8\xff"),
}
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def _read_bounded(factory: Callable[[], Iterator[bytes]], limit: int) -> bytes:
    data = bytearray()
    stream = factory()
    try:
        for chunk in stream:
            data.extend(chunk[:limit + 1 - len(data)])
            if len(data) > limit:
                break
    finally:
        close = getattr(stream, "close", None)
        if close is not None:
            close()
    return bytes(data)


def _image_status(data: bytes, format_name: str) -> str:
    # Pillow verifies the PNG chunks up to IEND but skips its final checksum.
    if format_name == "PNG" and not data.endswith(_PNG_END):
        return "corrupt"
    try:
        with Image.open(BytesIO(data), formats=[format_name]) as image:
            if image.width * image.height > IMAGE_PIXEL_LIMIT:
                return "too_large"
            if getattr(image, "is_animated", False):
                return "unsupported_format"
            image.verify()
        with Image.open(BytesIO(data), formats=[format_name]) as image:
            image.load()
    except Image.DecompressionBombError:
        return "too_large"
    except (OSError, SyntaxError, ValueError, EOFError):
        return "corrupt"
    return "ready"


def _file_text_purpose(ref: FileRef) -> str:
    return "file-text:" + hashlib.sha256(ref.model_dump_json().encode()).hexdigest()


def query_deadline() -> Callable[[], int]:
    expires = time.monotonic() + 3
    return lambda: int(time.monotonic() >= expires)


def _permitted(grant: Grant, conversation_id: str) -> bool:
    return grant.scope is not None and grant.scope.allows(conversation_id)


def _make_review_ticket_cache(cipher: Fernet) -> Callable[[str, int, tuple[str, ...], int], str]:
    @lru_cache(maxsize=512)
    def _review_ticket(
        grant_id: str, version: int, ids: tuple[str, ...], _window: int
    ) -> str:
        return cipher.encrypt(json.dumps([grant_id, version, ids]).encode()).decode()

    return _review_ticket


class QueryTools:
    def __init__(
        self,
        reader: ArchiveReader,
        additions: Callable[[Grant, tuple[str, ...]], tuple[str, ...]],
        selections: SelectionStore | None = None,
    ) -> None:
        self.reader = reader
        self.additions = additions
        self.selections = selections
        self._cipher = Fernet(Fernet.generate_key())
        self._cached_review_ticket = _make_review_ticket_cache(self._cipher)

    def _review_ticket(
        self, grant_id: str, version: int, ids: tuple[str, ...], _window: int
    ) -> str:
        return self._cached_review_ticket(grant_id, version, ids, _window)

    def proposed_additions(self, ticket: str) -> tuple[str, int, tuple[str, ...]]:
        if len(ticket) > 8192 or not ticket.isascii():
            raise ToolError("invalid_or_stale_reference")
        try:
            raw = self._cipher.decrypt(ticket, ttl=600)
            return TypeAdapter(tuple[str, int, tuple[str, ...]]).validate_json(raw)
        except (ValueError, InvalidToken) as exc:
            raise ToolError("invalid_or_stale_reference") from exc

    def _seal(self, purpose: str, connection_id: str, grant: Grant, value: object) -> str:
        payload = [purpose, self.reader.source, connection_id, grant.id, grant.version, value]
        return self._cipher.encrypt(json.dumps(payload).encode()).decode("ascii")

    def _unseal(self, ticket: str, purpose: str, connection_id: str, grant: Grant) -> object:
        if len(ticket) > 4096 or not ticket.isascii():
            raise ToolError("invalid_or_stale_reference")
        try:
            parts = TokenPayload.validate_json(self._cipher.decrypt(ticket))
        except (ValueError, InvalidToken) as exc:
            raise ToolError("invalid_or_stale_reference") from exc
        if len(parts) != 6 or parts[:5] != [
            purpose, self.reader.source, connection_id, grant.id, grant.version,
        ]:
            raise ToolError("invalid_or_stale_reference")
        return parts[5]

    def _can_prepare_media(self) -> bool:
        return isinstance(self.reader, MediaPrepareReader) and self.reader.supports_media_prepare is True

    def _can_sync_conversation(self) -> bool:
        return isinstance(self.reader, ConversationSyncReader) and self.reader.supports_conversation_sync is True

    def _can_semantic_search(self) -> bool:
        return isinstance(self.reader, SemanticSearchReader) and self.reader.supports_semantic_search is True

    def _supports_favorites_reader(self) -> bool:
        return isinstance(self.reader, FavoritesAgentReader) and self.reader.supports_favorites is True

    def _can_read_favorites(self, grant: Grant | None = None) -> bool:
        return (
            self._supports_favorites_reader()
            and grant is not None
            and grant.scope is not None
            and grant.scope.allow_favorites is True
        )

    def available_tools(self, grant: Grant | None = None) -> dict[str, Tool]:
        available = dict(TOOLS)
        if self._can_sync_conversation():
            available[SYNC_CONVERSATION_TOOL_NAME] = SYNC_CONVERSATION_TOOL
        if self._can_read_favorites(grant):
            available[GET_FAVORITE_TOOL_NAME] = GET_FAVORITE_TOOL
        return available

    def instructions(self) -> str:
        if self._can_sync_conversation():
            return _BASE_INSTRUCTIONS + _SYNC_INSTRUCTION_SUFFIX
        return _BASE_INSTRUCTIONS

    def available_prompts(self) -> list[Document]:
        return [prompt.to_mcp() for prompt in PROMPTS.values()]

    def render_prompt(self, name: str, raw_arguments: object) -> Document:
        prompt = PROMPTS.get(name)
        if prompt is None:
            raise ValueError("Unknown prompt")
        if not isinstance(raw_arguments, dict):
            raise ValueError("Invalid prompt arguments")
        provided = cast(dict[object, object], raw_arguments)
        allowed = {arg.name: arg for arg in prompt.arguments}
        cleaned: dict[str, str] = {}
        for key, value in provided.items():
            if not isinstance(key, str) or key not in allowed or not isinstance(value, str):
                raise ValueError("Invalid prompt arguments")
            if len(value) > MAX_PROMPT_ARG_LENGTH:
                raise ValueError("Prompt argument too long")
            cleaned[key] = value.strip()
            if key == "chat" and len(cleaned[key]) > SEARCH_QUERY_MAX_LENGTH:
                raise ValueError("Chat name exceeds the search query limit")
        for arg in prompt.arguments:
            if arg.required and not cleaned.get(arg.name):
                raise ValueError("Missing required prompt argument")
        return {
            "description": prompt.description,
            "messages": [
                {
                    "role": "user",
                    "content": {"type": "text", "text": prompt.render(cleaned)},
                }
            ],
        }

    def get_file(self, grant: Grant, ref: FileRef, *, prepare: PrepareMode = "none") -> File | None:
        if not _permitted(grant, ref.conversation_id):
            return None
        if (
            prepare != "none"
            and isinstance(self.reader, MediaPrepareReader)
            and self.reader.supports_media_prepare is True
        ):
            return cast(MediaPrepareReader, self.reader).file(grant, ref, prepare=prepare)
        return self.reader.file(grant, ref)

    def _message_page(
        self, message: Document, connection_id: str, grant: Grant,
        position: MessagePosition | None = None,
    ) -> Document:
        ref = MessageRef.model_validate(message["ref"])
        digest = hashlib.sha256(json.dumps(message, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if position is None:
            position = MessagePosition(ref=ref, digest=digest)
        if position.ref != ref or position.digest != digest:
            raise ToolError("invalid_or_stale_reference")
        text = TypeAdapter(str).validate_python(message["text"])
        transcript_value = TypeAdapter[str | None](str | None).validate_python(message.get("transcript"))
        forward = TypeAdapter[dict[str, object] | None](dict[str, object] | None).validate_python(message.get("forwarded"))
        items = TypeAdapter(list[Document]).validate_python(forward.get("items", []) if forward else [])
        attachments = TypeAdapter(list[Document]).validate_python(message.get("attachments", []))
        transcript_len = len(transcript_value) if transcript_value is not None else 0
        if (
            position.text_offset > len(text)
            or position.transcript_offset > transcript_len
            or position.forward_index > len(items)
            or position.attachment_offset > len(attachments)
        ):
            raise ToolError("invalid_or_stale_reference")
        text_end = min(len(text), position.text_offset + 4_000)
        transcript_end = (
            min(transcript_len, position.transcript_offset + 4_000)
            if transcript_value is not None
            else 0
        )
        index, offset = position.forward_index, position.forward_offset
        forwarded: list[Document] = []
        while index < len(items) and len(forwarded) < 10:
            item = items[index]
            content = TypeAdapter(str).validate_python(item["text"])
            if offset > len(content):
                raise ToolError("invalid_or_stale_reference")
            end = min(len(content), offset + 500)
            forwarded.append({**item, "text": content[offset:end],
                              "text_range": [offset, end, len(content)],
                              "truncated": offset > 0 or end < len(content)})
            if end < len(content):
                offset = end
            else:
                index, offset = index + 1, 0
        attachment_end = min(len(attachments), position.attachment_offset + 20)
        has_more = (
            text_end < len(text)
            or (transcript_value is not None and transcript_end < transcript_len)
            or index < len(items)
            or attachment_end < len(attachments)
        )
        next_cursor = None
        if has_more:
            next_cursor = self._seal("message", connection_id, grant, MessagePosition(
                ref=ref, digest=digest, text_offset=text_end,
                transcript_offset=transcript_end, forward_index=index,
                forward_offset=offset, attachment_offset=attachment_end,
            ).model_dump())
        source_truncated = bool(forward and forward.get("source_truncated"))
        first_page = not any((position.text_offset, position.transcript_offset,
                              position.forward_index, position.forward_offset,
                              position.attachment_offset))
        return {
            **message, "text": text[position.text_offset:text_end],
            "text_range": [position.text_offset, text_end, len(text)],
            "truncated": position.text_offset > 0 or text_end < len(text),
            "transcript": (
                transcript_value[position.transcript_offset:transcript_end]
                if transcript_value is not None
                else None
            ),
            "transcript_range": (
                [position.transcript_offset, transcript_end, transcript_len]
                if transcript_value is not None
                else None
            ),
            "transcript_truncated": (
                transcript_value is not None
                and (position.transcript_offset > 0 or transcript_end < transcript_len)
            ),
            "forwarded": ({"items": forwarded, "truncated": source_truncated or
                           position.forward_index > 0 or position.forward_offset > 0 or index < len(items),
                           "source_truncated": source_truncated} if forward else None),
            "attachments": attachments[position.attachment_offset:attachment_end],
            "attachment_range": [position.attachment_offset, attachment_end, len(attachments)],
            "attachments_truncated": position.attachment_offset > 0 or attachment_end < len(attachments),
            "next_cursor": next_cursor, "continuation_complete": not has_more,
            "message_complete": first_page and not has_more and not source_truncated,
        }

    def download(self, connection_id: str, grant: Grant, ticket: str) -> File:
        value = self._unseal(ticket, "download", connection_id, grant)
        payload = TokenPayload.validate_python(value)
        if len(payload) != 2 or not isinstance(payload[0], int) or payload[0] <= time.time():
            raise ToolError("invalid_or_stale_reference")
        ref = FileRef.model_validate(payload[1])
        artifact = self.get_file(grant, ref, prepare="original")
        if artifact is None or artifact.open_original is None:
            raise ToolError("unavailable")
        return artifact

    def _text_page(
        self, file: File, connection_id: str, grant: Grant, position: FilePosition | None,
    ) -> Document:
        info = file.metadata()
        factory = file.open_original
        if factory is None:
            return {**info, "preview_status": "unavailable"}
        mime = (file.mime_type or "").partition(";")[0].strip().lower()
        if mime not in _TEXT_MIME_TYPES:
            return {**info, "preview_status": "unsupported_format"}
        if file.size is not None and file.size > TEXT_FILE_LIMIT:
            return {**info, "preview_status": "too_large"}
        try:
            data = _read_bounded(factory, TEXT_FILE_LIMIT)
        except OSError:
            return {**info, "preview_status": "unavailable"}
        if len(data) > TEXT_FILE_LIMIT:
            return {**info, "preview_status": "too_large"}
        if file.size is not None and len(data) != file.size:
            return {**info, "preview_status": "unavailable"}

        digest = hashlib.sha256(data).hexdigest()
        offset = 0
        if position is not None:
            if position.digest != digest or position.offset >= len(data):
                raise ToolError("invalid_or_stale_reference")
            offset = position.offset
        else:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                return {**info, "preview_status": "invalid_encoding"}
        end = min(offset + TEXT_LIMIT, len(data))
        while end < len(data) and data[end] & 0xC0 == 0x80:
            end -= 1
        has_more = end < len(data)
        cursor = None
        if has_more:
            cursor = self._seal(
                _file_text_purpose(file.ref), connection_id, grant,
                FilePosition(digest=digest, offset=end).model_dump(),
            )
        return {
            **info, "text": data[offset:end].decode("utf-8"),
            "text_range": [offset, end, len(data)],
            "truncated": offset > 0 or has_more, "next_cursor": cursor,
            "continuation_complete": not has_more,
        }

    @staticmethod
    def _image_preview(file: File, original_only: bool) -> tuple[Document, Document | None]:
        use_thumbnail = not original_only and (file.open_preview is not None or file.variant == "thumbnail")
        factory = (file.open_preview or file.open_bytes) if use_thumbnail else file.open_original
        status = file.metadata()
        if factory is None:
            return {**status, "preview_status": "unavailable"}, None
        info = {**status, "preview_variant": "thumbnail" if use_thumbnail else "original"}
        mime = (file.mime_type or "").partition(";")[0].strip().lower()
        if not use_thumbnail and mime and mime not in _RASTER_FORMATS:
            return {**info, "preview_status": "unsupported_format"}, None
        if file.open_preview is not factory and file.size is not None and file.size > IMAGE_LIMIT:
            return {**info, "preview_status": "too_large"}, None
        try:
            data = _read_bounded(factory, IMAGE_LIMIT)
        except OSError:
            return {**info, "preview_status": "unavailable"}, None
        if len(data) > IMAGE_LIMIT:
            return {**info, "preview_status": "too_large"}, None
        matched = next(
            (
                (raster_kind, raster_format)
                for raster_kind, (raster_format, signature) in _RASTER_FORMATS.items()
                if data.startswith(signature)
            ),
            None,
        )
        if matched is None:
            return {**info, "preview_status": "invalid_format"}, None
        kind, format_name = matched
        preview_status = _image_status(data, format_name)
        if preview_status != "ready":
            return {**info, "preview_status": preview_status}, None
        return {**info, "preview_status": preview_status}, {
            "type": "image", "mimeType": kind, "data": base64.b64encode(data).decode(),
        }

    @staticmethod
    def _bounded_favorite_detail(detail: Document) -> Document:
        bounded = dict(detail)
        raw_content = bounded.get("content_text")
        truncated = False
        if isinstance(raw_content, str) and len(raw_content) > FAVORITE_TEXT_LIMIT:
            bounded["content_text"] = raw_content[:FAVORITE_TEXT_LIMIT]
            truncated = True
        article = bounded.get("article_snapshot")
        if isinstance(article, dict):
            article_copy = dict(cast(dict[str, object], article))
            art_text = article_copy.get("content_text")
            if isinstance(art_text, str) and len(art_text) > FAVORITE_TEXT_LIMIT:
                article_copy["content_text"] = art_text[:FAVORITE_TEXT_LIMIT]
                article_copy["truncated"] = True
                truncated = True
            bounded["article_snapshot"] = article_copy
        raw_payload = bounded.get("payload")
        if raw_payload is not None:
            try:
                serialized_payload = json.dumps(raw_payload, ensure_ascii=False)
            except (TypeError, ValueError):
                serialized_payload = ""
            if len(serialized_payload) > FAVORITE_TEXT_LIMIT:
                bounded["payload"] = None
                truncated = True
        bounded["truncated"] = truncated
        bounded.setdefault("status", "ready")
        return bounded

    def call(
        self,
        name: str,
        params: object,
        connection_id: str,
        grant: Grant,
        origin: str,
        *,
        is_authorized: Callable[[], bool] | None = None,
    ) -> tuple[Document, Document | None]:
        if name == GET_FAVORITE_TOOL_NAME:
            if not (
                isinstance(self.reader, FavoritesAgentReader)
                and self.reader.supports_favorites is True
            ):
                raise ToolError("unknown_tool")
            fav_args = FavoriteRef.model_validate(params)
            if grant.scope is None:
                raise ToolError("authorization_required")
            if not grant.scope.allow_favorites:
                raise ToolError("favorites_not_authorized")
            if is_authorized is not None and not is_authorized():
                raise ToolError("authorization_required")
            detail = self.reader.get_favorite(grant, fav_args.favorite_id)
            if detail is None:
                return {"favorite_id": fav_args.favorite_id, "status": "unavailable"}, None
            return self._bounded_favorite_detail(detail), None
        tool = self.available_tools(grant).get(name)
        if tool is None:
            raise ToolError("unknown_tool")
        args = tool.arguments.model_validate(params)
        if grant.scope is None:
            raise ToolError("authorization_required")
        if isinstance(args, AccessContext):
            newest = self.reader.freshness(grant)
            favorites_authorized = self._can_read_favorites(grant)
            search_kinds = (
                (*self.reader.search_kinds, "favorite")
                if favorites_authorized and "favorite" not in self.reader.search_kinds
                else self.reader.search_kinds
            )
            scope_dump = grant.scope.model_dump(mode="json")
            if grant.scope.mode == "selected" and grant.scope.conversation_ids:
                scope_dump["conversation_ids"] = [
                    cid
                    for cid in grant.scope.conversation_ids
                    if self._chat_visible(grant, cid)
                ]
            result: Document = {
                "scope": scope_dump, "version": grant.version,
                "data_freshness": {"latest_message_at": newest},
                "search_kinds": search_kinds,
                "favorites_authorized": favorites_authorized,
                "capabilities": {
                    "conversation_sync": self._can_sync_conversation(),
                    "on_demand_media_prepare": self._can_prepare_media(),
                    "semantic_search": self._can_semantic_search(),
                },
                "download_authentication": "bearer", "file_preview": ["utf-8", "png", "jpeg"],
                "file_text_page_bytes": TEXT_LIMIT, "file_text_max_bytes": TEXT_FILE_LIMIT,
            }
            if args.requested_conversation_ids:
                ids = self.additions(grant, tuple(args.requested_conversation_ids))
                if ids:
                    ticket = self._review_ticket(grant.id, grant.version, ids, int(time.time()) // 300)
                    settings = "/settings" if self.reader.source == "local" else "/remote/settings"
                    result["review_url"] = f"{origin}{settings}?mcp_add={quote(ticket)}#agent-access"
            return result, None
        if isinstance(args, Search):
            if args.kind == "favorite":
                if not (
                    isinstance(self.reader, FavoritesAgentReader)
                    and self.reader.supports_favorites is True
                ):
                    raise ToolError("unsupported_search_kind")
                if not grant.scope.allow_favorites:
                    raise ToolError("favorites_not_authorized")
                if args.date_from is not None and args.date_to is not None and args.date_from > args.date_to:
                    raise ToolError("invalid_date_range")
                if is_authorized is not None and not is_authorized():
                    raise ToolError("authorization_required")
                binding = hashlib.sha256(args.model_dump_json(exclude={"cursor"}).encode()).hexdigest()
                position = None
                if args.cursor is not None:
                    value = self._unseal(args.cursor, binding, connection_id, grant)
                    if not isinstance(value, str):
                        raise ToolError("invalid_or_stale_reference")
                    position = value
                try:
                    page = self.reader.search_favorites(grant, args, position)
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                        raise
                    page = SearchPage([], status="query_budget_exceeded")
                cursor = (
                    self._seal(binding, connection_id, grant, page.next_position)
                    if page.next_position is not None
                    else None
                )
                fav_response: Document = {"items": page.items, "cursor": cursor, "status": page.status}
                if page.semantic_items is not None:
                    fav_response["semantic_items"] = page.semantic_items
                if page.semantic_status is not None:
                    fav_response["semantic_status"] = page.semantic_status
                if page.semantic_error_code is not None:
                    fav_response["semantic_error_code"] = page.semantic_error_code
                return fav_response, None
            if args.kind not in self.reader.search_kinds:
                raise ToolError("unsupported_search_kind")
            if args.date_from is not None and args.date_to is not None and args.date_from > args.date_to:
                raise ToolError("invalid_date_range")
            if args.conversation_id is not None and not _permitted(grant, args.conversation_id):
                empty_doc: Document = {"items": [], "cursor": None, "status": "ready"}
                if args.mode != "literal":
                    empty_doc["semantic_status"] = (
                        "ready" if self._can_semantic_search() else "disabled"
                    )
                    if args.mode == "hybrid":
                        empty_doc["semantic_items"] = []
                return empty_doc, None
            if args.mode == "semantic" and not isinstance(self.reader, SemanticSearchReader):
                return {
                    "items": [],
                    "cursor": None,
                    "status": "ready",
                    "semantic_status": "unsupported",
                }, None
            binding = hashlib.sha256(args.model_dump_json(exclude={"cursor"}).encode()).hexdigest()
            position = None
            if args.cursor is not None:
                value = self._unseal(args.cursor, binding, connection_id, grant)
                if not isinstance(value, str):
                    raise ToolError("invalid_or_stale_reference")
                position = value
            try:
                page = self.reader.search(grant, args, position)
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_INTERRUPT:
                    raise
                page = SearchPage([], status="query_budget_exceeded")
            cursor = (self._seal(binding, connection_id, grant, page.next_position)
                      if page.next_position is not None else None)
            response: Document = {"items": page.items, "cursor": cursor, "status": page.status}
            if args.mode == "hybrid" and not isinstance(self.reader, SemanticSearchReader):
                response["semantic_items"] = []
                response["semantic_status"] = "unsupported"
            else:
                if page.semantic_items is not None:
                    response["semantic_items"] = page.semantic_items
                if page.semantic_status is not None:
                    response["semantic_status"] = page.semantic_status
                if page.indexed_ratio is not None:
                    response["indexed_ratio"] = page.indexed_ratio
                if page.covered_until is not None:
                    response["covered_until"] = page.covered_until
                if page.semantic_error_code is not None:
                    response["semantic_error_code"] = page.semantic_error_code
            return response, None
        if isinstance(args, Messages):
            position = None
            if args.cursor is not None:
                position = MessagePosition.model_validate(self._unseal(args.cursor, "message", connection_id, grant))
                if position.ref != args.messages[0]:
                    raise ToolError("invalid_or_stale_reference")
            items: list[Document] = []
            for ref in args.messages:
                message = (self.reader.message(grant, ref)
                           if _permitted(grant, ref.conversation_id) else None)
                items.append(self._message_page(message, connection_id, grant, position) if message is not None else {
                    "ref": ref.model_dump(), "status": "unavailable",
                })
            return {"items": items}, None
        if isinstance(args, Context):
            context = (self.reader.context(grant, args)
                       if _permitted(grant, args.conversation_id) else None)
            return {"items": [self._message_page(item, connection_id, grant) for item in context or []],
                    "status": "ready" if context else "unavailable"}, None
        if isinstance(args, ReadFile):
            ref = FileRef(conversation_id=args.conversation_id, message_id=args.message_id,
                          attachment_id=args.attachment_id)
            position = None
            if args.cursor is not None:
                position = FilePosition.model_validate(
                    self._unseal(args.cursor, _file_text_purpose(ref), connection_id, grant),
                )
            prepare: PrepareMode = "none"
            if args.mode == "text" or (args.mode == "preview" and args.image_variant == "original"):
                prepare = "original"
            elif args.mode == "preview":
                prepare = "preview"
            artifact = self.get_file(grant, ref, prepare=prepare)
            if artifact is None:
                return {"ref": ref.model_dump(), "status": "unavailable"}, None
            if args.mode == "text":
                return self._text_page(artifact, connection_id, grant, position), None
            if args.mode == "preview":
                return self._image_preview(artifact, args.image_variant == "original")
            return artifact.metadata(), None
        if isinstance(args, Downloads):
            downloads: list[Document] = []
            for ref in args.files:
                artifact = self.get_file(grant, ref, prepare="original")
                if artifact is None:
                    downloads.append({"ref": ref.model_dump(), "status": "unavailable"})
                    continue
                item = artifact.metadata()
                if artifact.open_original is not None:
                    ticket = self._seal(
                        "download", connection_id, grant, [int(time.time()) + 300, ref.model_dump()],
                    )
                    item.update(url=f"{origin}/mcp/files/{quote(ticket)}", authentication="bearer",
                                redacted=False)
                downloads.append(item)
            return {"files": downloads}, None
        if isinstance(args, SyncConversation):
            if not (
                isinstance(self.reader, ConversationSyncReader)
                and self.reader.supports_conversation_sync is True
            ):
                raise ToolError("unknown_tool")
            if not _permitted(grant, args.conversation_id) or not self._chat_visible(
                grant, args.conversation_id
            ):
                return {"conversation_id": args.conversation_id, "status": "unavailable"}, None
            return self.reader.sync_conversation(
                grant, args.conversation_id, is_authorized=is_authorized,
            ), None
        if isinstance(args, GetSelection):
            return self._get_selection(args, connection_id, grant), None
        raise ToolError("unknown_tool")

    def _chat_visible(self, grant: Grant, conversation_id: str) -> bool:
        if isinstance(self.reader, ChatVisibilityReader):
            return self.reader.is_chat_visible(grant, conversation_id)
        return True

    def _get_selection(self, args: GetSelection, connection_id: str, grant: Grant) -> Document:
        if self.selections is None:
            raise ToolError("unavailable")
        offset = 0
        if args.cursor is not None:
            raw = self._unseal(args.cursor, "selection", connection_id, grant)
            if not isinstance(raw, dict):
                raise ToolError("invalid_or_stale_reference")
            raw_dict = cast(dict[str, object], raw)
            cursor_selection_id = raw_dict.get("selection_id")
            cursor_offset = raw_dict.get("offset")
            if (
                cursor_selection_id != args.selection_id
                or isinstance(cursor_offset, bool)
                or not isinstance(cursor_offset, int)
                or cursor_offset < 0
                or cursor_offset >= MAX_SELECTION_MESSAGES
            ):
                raise ToolError("invalid_or_stale_reference")
            offset = cursor_offset
        handoff = self.selections.get_selection(
            args.selection_id,
            archive_id=grant.archive_id,
            account_id=grant.account_id,
            is_conversation_allowed=lambda cid: (
                _permitted(grant, cid) and self._chat_visible(grant, cid)
            ),
        )
        if (
            handoff is None
            or handoff.archive_id != grant.archive_id
            or handoff.account_id != grant.account_id
            or not _permitted(grant, handoff.conversation_id)
            or not self._chat_visible(grant, handoff.conversation_id)
            or offset >= len(handoff.message_ids)
        ):
            raise ToolError("invalid_or_stale_reference")
        page_ids = handoff.message_ids[offset : offset + SELECTION_PAGE_SIZE]
        items: list[Document] = []
        unavailable_ids: list[str] = []
        for msg_id in page_ids:
            ref = MessageRef(conversation_id=handoff.conversation_id, message_id=msg_id)
            message = self.reader.message(grant, ref)
            if message is None:
                unavailable_ids.append(msg_id)
            else:
                items.append(self._message_page(message, connection_id, grant))
        next_offset = offset + len(page_ids)
        has_more = next_offset < len(handoff.message_ids)
        next_cursor = (
            self._seal(
                "selection",
                connection_id,
                grant,
                {"selection_id": args.selection_id, "offset": next_offset},
            )
            if has_more
            else None
        )
        return {
            "selection_id": handoff.selection_id,
            "conversation_id": handoff.conversation_id,
            "total_count": len(handoff.message_ids),
            "returned_count": len(items),
            "items": items,
            "unavailable_ids": unavailable_ids,
            "has_more": has_more,
            "next_cursor": next_cursor,
        }
