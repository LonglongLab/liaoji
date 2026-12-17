"""Self-hosted SQLite favorites sync, query, and browser BFF routes (record model v19, PSU-2.317 Phase 2).

Zero imports from `chat_archive.local` or any decryption adapter. Frozen PostgreSQL stores do
not implement `FavoritesMetadataStore` and stay at `record_model_version == 1`:
- Device sync/query endpoints return `400 QUERY_INVALID` when `record_model_version < 19`.
- Browser BFF routes are NOT registered when `record_model_version < 19` (404), and
  `/api/v1/capabilities` does NOT advertise `remote-favorites`.
"""

# pyright: reportUnusedFunction=false

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable
from typing import cast

from fastapi import FastAPI, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from chat_archive.domain.errors import ArchiveError, ErrorCode
from chat_archive.domain.tags import MAX_TAG_LENGTH, MAX_TAGS_PER_ENTITY, normalize_tags
from chat_archive.favorites_html_sanitize import (
    preserve_favorite_img_src,
    sanitize_favorite_html,
)
from chat_archive.favorites_markdown import (
    MarkdownFavoriteArticle,
    MarkdownFavoriteAttachment,
    MarkdownFavoriteRecord,
    build_favorites_markdown_bundle,
)
from chat_archive.ports.device_auth import DeviceAuthStore
from chat_archive.ports.metadata import (
    FavoriteArticleSyncInput,
    FavoriteAttachmentSyncInput,
    FavoritesMetadataStore,
    FavoriteSyncInput,
    MetadataStore,
    StoredFavoriteDetail,
    StoredFavoriteSummary,
)
from chat_archive.semantic.favorites_semantic import (
    FavoriteSemanticDoc,
    search_favorites_semantic,
)
from chat_archive.semantic.models import SemanticBusyError, SemanticError
from chat_archive.server.auth import authenticate_request
from chat_archive.server.browser_routes import BrowserGate
from chat_archive.server.http import RemoteServerError
from chat_archive.server.semantic_worker import SemanticService

_MAX_SLICE_ITEMS = 200
_MAX_ATTACHMENTS_PER_ITEM = 200
_MAX_TEXT_FIELD_LEN = 2_000_000
_MAX_META_FIELD_LEN = 4_096
_ALLOWED_CATEGORIES = frozenset(
    {"note", "article", "file", "record", "media", "voice", "text", "other"}
)
_ALLOWED_ATT_KINDS = frozenset({"image", "voice", "video", "file", "emoji", "html", "other"})
_ALLOWED_CACHE_STATUSES = frozenset({"ready", "uncached", "failed"})
_ALLOWED_ARTICLE_STATUSES = frozenset({"ready", "blocked_verification", "failed"})


class RemoteFavoriteMarkdownExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    favorite_ids: list[str] = Field(min_length=1, max_length=200)
    include_media: bool = True


def supports_remote_favorites(metadata_store: object) -> bool:
    return isinstance(metadata_store, FavoritesMetadataStore)


def _require_favorites_store(metadata_store: object) -> FavoritesMetadataStore:
    if not supports_remote_favorites(metadata_store) or not isinstance(
        metadata_store, FavoritesMetadataStore
    ):
        raise RemoteServerError("QUERY_INVALID", "当前远端存储后端不支持微信收藏同步（需 SQLite v19）。")
    return metadata_store


def _opt_str(obj: dict[str, object], key: str, *, max_len: int = _MAX_META_FIELD_LEN) -> str | None:
    val = obj.get(key)
    if val is None:
        return None
    if isinstance(val, str):
        if len(val) > max_len:
            raise RemoteServerError("QUERY_INVALID", f"字段 {key} 长度超出限制。")
        return val
    raise RemoteServerError("QUERY_INVALID", f"字段 {key} 类型不正确。")


def _opt_nonneg_int(obj: dict[str, object], key: str) -> int | None:
    val = obj.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise RemoteServerError("QUERY_INVALID", f"字段 {key} 必须为非负整数。")
    return val


def _req_str(
    obj: dict[str, object],
    key: str,
    *,
    allow_empty: bool = False,
    max_len: int = _MAX_META_FIELD_LEN,
) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or (not allow_empty and not val):
        raise RemoteServerError("QUERY_INVALID", f"字段 {key} 缺失或类型不正确。")
    if len(val) > max_len:
        raise RemoteServerError("QUERY_INVALID", f"字段 {key} 长度超出限制。")
    return val


def _req_nonneg_int(obj: dict[str, object], key: str) -> int:
    val = _opt_nonneg_int(obj, key)
    if val is None:
        raise RemoteServerError("QUERY_INVALID", f"字段 {key} 缺失。")
    return val


def _parse_attachment(raw: object) -> FavoriteAttachmentSyncInput:
    if not isinstance(raw, dict):
        raise RemoteServerError("QUERY_INVALID", "收藏附件格式不正确。")
    obj = cast(dict[str, object], raw)
    kind = _req_str(obj, "kind")
    cache_status = _req_str(obj, "cache_status")
    if kind not in _ALLOWED_ATT_KINDS or cache_status not in _ALLOWED_CACHE_STATUSES:
        raise RemoteServerError("QUERY_INVALID", "收藏附件类型或缓存状态无效。")
    return FavoriteAttachmentSyncInput(
        attachment_id=_req_str(obj, "attachment_id"),
        ordinal=_req_nonneg_int(obj, "ordinal"),
        kind=kind,
        data_id=_opt_str(obj, "data_id"),
        file_name=_opt_str(obj, "file_name"),
        mime_type=_opt_str(obj, "mime_type"),
        size=_opt_nonneg_int(obj, "size"),
        duration_ms=_opt_nonneg_int(obj, "duration_ms"),
        blob_id=_opt_str(obj, "blob_id"),
        thumb_blob_id=_opt_str(obj, "thumb_blob_id"),
        cache_status=cache_status,
    )


def _parse_article(raw: object) -> FavoriteArticleSyncInput | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RemoteServerError("QUERY_INVALID", "文章快照格式不正确。")
    obj = cast(dict[str, object], raw)
    status = _req_str(obj, "status")
    if status not in _ALLOWED_ARTICLE_STATUSES:
        raise RemoteServerError("QUERY_INVALID", "文章快照状态无效。")
    raw_article_html = _opt_str(obj, "content_html_sanitized", max_len=_MAX_TEXT_FIELD_LEN)
    sanitized_article_html = (
        sanitize_favorite_html(
            raw_article_html, resolve_image_src=preserve_favorite_img_src
        ).html
        if raw_article_html is not None
        else None
    )
    return FavoriteArticleSyncInput(
        source_url=_req_str(obj, "source_url"),
        status=status,
        article_title=_opt_str(obj, "article_title"),
        author=_opt_str(obj, "author"),
        content_html_sanitized=sanitized_article_html,
        content_text=_opt_str(obj, "content_text", max_len=_MAX_TEXT_FIELD_LEN),
        failure_reason=_opt_str(obj, "failure_reason"),
        fetched_at=_req_nonneg_int(obj, "fetched_at"),
    )


def _parse_tags_field(obj: dict[str, object]) -> tuple[str, ...] | None:
    if "tags" not in obj or obj["tags"] is None:
        return None
    raw = obj["tags"]
    if not isinstance(raw, list) or len(cast(list[object], raw)) > MAX_TAGS_PER_ENTITY:
        raise RemoteServerError("QUERY_INVALID", "收藏标签格式不正确。")
    items = cast(list[object], raw)
    out: list[str] = []
    for entry in items:
        if not isinstance(entry, str) or not entry.strip() or len(entry.strip()) > MAX_TAG_LENGTH:
            raise RemoteServerError("QUERY_INVALID", "收藏标签包含无效项。")
        out.append(entry)
    return normalize_tags(out)


def _parse_sync_item(raw: object) -> FavoriteSyncInput:
    if not isinstance(raw, dict):
        raise RemoteServerError("QUERY_INVALID", "收藏条目格式不正确。")
    obj = cast(dict[str, object], raw)
    category = _req_str(obj, "category")
    if category not in _ALLOWED_CATEGORIES:
        raise RemoteServerError("QUERY_INVALID", "收藏分类无效。")
    raw_atts = obj.get("attachments", [])
    if not isinstance(raw_atts, list):
        raise RemoteServerError("QUERY_INVALID", "收藏附件列表格式不正确。")
    if len(cast(list[object], raw_atts)) > _MAX_ATTACHMENTS_PER_ITEM:
        raise RemoteServerError("QUERY_INVALID", "单条收藏附件数量超出限制。")
    attachments = tuple(_parse_attachment(a) for a in cast(list[object], raw_atts))
    raw_note_html = _opt_str(obj, "note_html_sanitized", max_len=_MAX_TEXT_FIELD_LEN)
    sanitized_note_html = (
        sanitize_favorite_html(
            raw_note_html, resolve_image_src=preserve_favorite_img_src
        ).html
        if raw_note_html is not None
        else None
    )
    return FavoriteSyncInput(
        favorite_id=_req_str(obj, "favorite_id"),
        fav_type=_req_nonneg_int(obj, "fav_type"),
        category=category,
        type_label=_req_str(obj, "type_label"),
        title=_req_str(obj, "title", allow_empty=True),
        summary=_req_str(obj, "summary", allow_empty=True, max_len=32_768),
        content_text=_req_str(obj, "content_text", allow_empty=True, max_len=_MAX_TEXT_FIELD_LEN),
        note_html_sanitized=sanitized_note_html,
        payload_json=_opt_str(obj, "payload_json", max_len=_MAX_TEXT_FIELD_LEN),
        source_conversation_uid=_opt_str(obj, "source_conversation_uid"),
        source_sender_uid=_opt_str(obj, "source_sender_uid"),
        source_display_name=_opt_str(obj, "source_display_name"),
        source_message_key=_opt_str(obj, "source_message_key"),
        source_url=_opt_str(obj, "source_url"),
        favorited_at=_req_nonneg_int(obj, "favorited_at"),
        updated_at=_req_nonneg_int(obj, "updated_at"),
        source_deleted_at=_opt_nonneg_int(obj, "source_deleted_at"),
        content_hash=_req_str(obj, "content_hash"),
        attachments=attachments,
        article_snapshot=_parse_article(obj.get("article_snapshot")),
        tags=_parse_tags_field(obj),
    )


def _wire_summary(item: StoredFavoriteSummary) -> dict[str, object]:
    return {
        "id": item.id,
        "source_account_id": item.source_account_id,
        "fav_type": item.fav_type,
        "type_label": item.type_label,
        "category": item.category,
        "title": item.title,
        "summary": item.summary,
        "source_display_name": item.source_display_name,
        "source_url": item.source_url,
        "favorited_at": item.favorited_at,
        "attachment_count": item.attachment_count,
        "uncached_attachment_count": item.uncached_attachment_count,
        "has_article_snapshot": item.has_article_snapshot,
        "has_source_jump": item.has_source_jump,
        "source_deleted": item.source_deleted,
        "tags": list(item.tags),
    }


def _bff_summary(item: StoredFavoriteSummary) -> dict[str, object]:
    return {
        "id": item.id,
        "fav_type": item.fav_type,
        "type_label": item.type_label,
        "category": item.category,
        "title": item.title,
        "summary": item.summary,
        "source_display_name": item.source_display_name,
        "source_url": item.source_url,
        "favorited_at": item.favorited_at,
        "attachment_count": item.attachment_count,
        "uncached_attachment_count": item.uncached_attachment_count,
        "has_article_snapshot": item.has_article_snapshot,
        # Remote never crawls WeChat MP articles on the server; only renders synced snapshots.
        "can_fetch_article": False,
        "has_source_jump": item.has_source_jump,
        "source_deleted": item.source_deleted,
        "tags": list(item.tags),
    }


def _bff_detail(detail: StoredFavoriteDetail) -> dict[str, object]:
    payload_obj: dict[str, object] | None = None
    if detail.payload_json:
        try:
            loaded: object = json.loads(detail.payload_json)
            if isinstance(loaded, dict):
                payload_obj = cast(dict[str, object], loaded)
        except json.JSONDecodeError:
            payload_obj = None
    source_jump = (
        {
            "conversation_id": detail.source_conversation_uid,
            "message_id": detail.source_message_key,
            "display_name": detail.source_display_name or detail.source_conversation_uid,
        }
        if detail.source_conversation_uid and detail.source_message_key
        else None
    )
    attachments = [
        {
            "id": att.attachment_id,
            "ordinal": att.ordinal,
            "kind": att.kind,
            "data_id": att.data_id,
            "file_name": att.file_name,
            "mime_type": att.mime_type,
            "size": att.size,
            "duration_ms": att.duration_ms,
            "cache_status": "ready" if att.blob_id else "uncached",
            "has_thumbnail": att.thumb_blob_id is not None,
            "content_url": None,
            "thumbnail_url": None,
            "blob_id": att.blob_id,
            "thumb_blob_id": att.thumb_blob_id,
        }
        for att in detail.attachments
    ]
    article_snapshot = (
        {
            "favorite_id": detail.id,
            "source_url": detail.article_snapshot.source_url,
            "status": detail.article_snapshot.status,
            "article_title": detail.article_snapshot.article_title,
            "author": detail.article_snapshot.author,
            "content_html_sanitized": detail.article_snapshot.content_html_sanitized,
            "content_text": detail.article_snapshot.content_text,
            "failure_reason": detail.article_snapshot.failure_reason,
            "fetched_at": detail.article_snapshot.fetched_at,
        }
        if detail.article_snapshot is not None
        else None
    )
    return {
        "id": detail.id,
        "fav_type": detail.fav_type,
        "type_label": detail.type_label,
        "category": detail.category,
        "title": detail.title,
        "summary": detail.summary,
        "content_text": detail.content_text,
        "note_html_sanitized": detail.note_html_sanitized,
        "payload": payload_obj,
        "source_display_name": detail.source_display_name,
        "source_url": detail.source_url,
        "favorited_at": detail.favorited_at,
        "can_fetch_article": False,
        "source_deleted": detail.source_deleted,
        "source_jump": source_jump,
        "attachments": attachments,
        "article_snapshot": article_snapshot,
        "tags": list(detail.tags),
    }


def register_favorite_sync_and_query_routes(
    app: FastAPI,
    auth_store: DeviceAuthStore,
    metadata_store: MetadataStore,
) -> None:
    """Register device-token sync & query endpoints for remote favorites (v19)."""

    @app.put("/api/v1/archives/{archive_id}/accounts/{source_account_id}/favorites")
    async def publish_favorites(
        archive_id: str,
        source_account_id: str,
        request: Request,
    ) -> dict[str, object]:
        authenticate_request(request, archive_id, auth_store)
        store = _require_favorites_store(metadata_store)
        if not source_account_id or len(source_account_id) > 128:
            raise RemoteServerError("QUERY_INVALID", "账号标识无效。")
        try:
            body_obj: object = await request.json()
        except Exception:
            raise RemoteServerError("QUERY_INVALID", "请求体必须是合法 JSON。") from None
        if not isinstance(body_obj, dict):
            raise RemoteServerError("QUERY_INVALID", "请求体格式不正确。")
        raw_items_obj = cast(dict[str, object], body_obj).get("items")
        if not isinstance(raw_items_obj, list):
            raise RemoteServerError(
                "QUERY_INVALID", f"收藏分片条数必须在 1 到 {_MAX_SLICE_ITEMS} 之间。"
            )
        raw_items = cast(list[object], raw_items_obj)
        if not 1 <= len(raw_items) <= _MAX_SLICE_ITEMS:
            raise RemoteServerError(
                "QUERY_INVALID", f"收藏分片条数必须在 1 到 {_MAX_SLICE_ITEMS} 之间。"
            )
        parsed = tuple(_parse_sync_item(item) for item in raw_items)
        accepted = await run_in_threadpool(
            store.publish_favorites, archive_id, source_account_id, parsed
        )
        return {"source_account_id": source_account_id, "favorite_count": accepted}

    @app.get("/api/v1/archives/{archive_id}/query/favorites")
    def list_archive_favorites(
        archive_id: str,
        request: Request,
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
        category: str | None = Query(default=None),
        q: str | None = Query(default=None, max_length=200),
        tag: str | None = Query(default=None, max_length=128),
        cursor: str | None = Query(default=None, max_length=512),
        limit: int = Query(default=50, ge=1, le=100),
    ) -> dict[str, object]:
        authenticate_request(request, archive_id, auth_store)
        store = _require_favorites_store(metadata_store)
        normalized_category = None if category in (None, "", "all") else category
        if normalized_category is not None and normalized_category not in _ALLOWED_CATEGORIES:
            raise RemoteServerError("QUERY_INVALID", "收藏分类无效。")
        page = store.list_favorites(
            archive_id,
            source_account_id=source_account_id,
            category=normalized_category,
            q=q,
            tag=tag,
            cursor=cursor,
            limit=limit,
        )
        return {
            "total_count": page.total_count,
            "category_counts": dict(page.category_counts),
            "tag_counts": dict(page.tag_counts),
            "items": [_wire_summary(item) for item in page.items],
            "next_cursor": page.next_cursor,
            "has_more": page.has_more,
        }

    @app.get("/api/v1/archives/{archive_id}/query/favorites/{favorite_id}")
    def get_archive_favorite(
        archive_id: str,
        favorite_id: str,
        request: Request,
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
    ) -> dict[str, object]:
        authenticate_request(request, archive_id, auth_store)
        store = _require_favorites_store(metadata_store)
        detail = store.get_favorite(
            archive_id, favorite_id, source_account_id=source_account_id
        )
        if detail is None:
            raise RemoteServerError("NOT_FOUND", "未找到该收藏条目。")
        return {
            "id": detail.id,
            "source_account_id": detail.source_account_id,
            "fav_type": detail.fav_type,
            "type_label": detail.type_label,
            "category": detail.category,
            "title": detail.title,
            "summary": detail.summary,
            "content_text": detail.content_text,
            "note_html_sanitized": detail.note_html_sanitized,
            "payload_json": detail.payload_json,
            "source_display_name": detail.source_display_name,
            "source_url": detail.source_url,
            "favorited_at": detail.favorited_at,
            "source_deleted": detail.source_deleted,
            "source_conversation_uid": detail.source_conversation_uid,
            "source_message_key": detail.source_message_key,
            "attachments": [
                {
                    "attachment_id": a.attachment_id,
                    "ordinal": a.ordinal,
                    "kind": a.kind,
                    "data_id": a.data_id,
                    "file_name": a.file_name,
                    "mime_type": a.mime_type,
                    "size": a.size,
                    "duration_ms": a.duration_ms,
                    "blob_id": a.blob_id,
                    "thumb_blob_id": a.thumb_blob_id,
                    "cache_status": a.cache_status,
                }
                for a in detail.attachments
            ],
            "article_snapshot": (
                {
                    "source_url": detail.article_snapshot.source_url,
                    "status": detail.article_snapshot.status,
                    "article_title": detail.article_snapshot.article_title,
                    "author": detail.article_snapshot.author,
                    "content_html_sanitized": detail.article_snapshot.content_html_sanitized,
                    "content_text": detail.article_snapshot.content_text,
                    "failure_reason": detail.article_snapshot.failure_reason,
                    "fetched_at": detail.article_snapshot.fetched_at,
                }
                if detail.article_snapshot is not None
                else None
            ),
            "tags": list(detail.tags),
        }


def register_bff_favorite_routes(
    app: FastAPI,
    gate: BrowserGate,
    archive_id_fn: Callable[[], str],
    metadata_store: FavoritesMetadataStore,
    semantic_service: SemanticService | None = None,
) -> None:
    """Register browser BFF read-only favorites endpoints (only on self_hosted_sqlite v19)."""

    @app.get("/api/v1/remote/favorites")
    def bff_list_favorites(
        request: Request,
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
        category: str | None = Query(default=None),
        q: str | None = Query(default=None, max_length=200),
        tag: str | None = Query(default=None, max_length=128),
        cursor: str | None = Query(default=None, max_length=512),
        limit: int = Query(default=50, ge=1, le=100),
    ) -> dict[str, object]:
        gate.require(request)
        normalized_category = None if category in (None, "", "all") else category
        if normalized_category is not None and normalized_category not in _ALLOWED_CATEGORIES:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        page = metadata_store.list_favorites(
            archive_id_fn(),
            source_account_id=source_account_id,
            category=normalized_category,
            q=q,
            tag=tag,
            cursor=cursor,
            limit=limit,
        )
        return {
            "source_state": "ready",
            "total_count": page.total_count,
            "last_synced_at": None,
            "last_error_code": None,
            "category_counts": dict(page.category_counts),
            "tag_counts": dict(page.tag_counts),
            "items": [_bff_summary(item) for item in page.items],
            "next_cursor": page.next_cursor,
            "has_more": page.has_more,
        }

    @app.get("/api/v1/remote/favorites/{favorite_id}")
    def bff_get_favorite(
        favorite_id: str,
        request: Request,
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
    ) -> dict[str, object]:
        gate.require(request)
        detail = metadata_store.get_favorite(
            archive_id_fn(), favorite_id, source_account_id=source_account_id
        )
        if detail is None:
            raise ArchiveError(ErrorCode.NOT_FOUND)
        return _bff_detail(detail)

    @app.post("/api/v1/remote/favorites/export-markdown")
    def bff_export_favorites_markdown(
        body: RemoteFavoriteMarkdownExportBody,
        request: Request,
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
    ) -> Response:
        gate.guard_origin(request)
        gate.require(request)
        arch = archive_id_fn()
        records: list[MarkdownFavoriteRecord] = []
        for fav_id in dict.fromkeys(body.favorite_ids):
            detail = metadata_store.get_favorite(arch, fav_id, source_account_id=source_account_id)
            if detail is None:
                continue
            records.append(
                MarkdownFavoriteRecord(
                    id=detail.id,
                    title=detail.title,
                    type_label=detail.type_label,
                    favorited_at=detail.favorited_at,
                    source_display_name=detail.source_display_name,
                    source_url=detail.source_url,
                    source_deleted=detail.source_deleted,
                    content_text=detail.content_text,
                    payload_json=detail.payload_json,
                    attachments=tuple(
                        MarkdownFavoriteAttachment(
                            ordinal=a.ordinal,
                            kind=a.kind,
                            file_name=a.file_name,
                            cache_status="ready" if a.blob_id else "uncached",
                        )
                        for a in detail.attachments
                    ),
                    article_snapshot=(
                        MarkdownFavoriteArticle(
                            status=detail.article_snapshot.status,
                            article_title=detail.article_snapshot.article_title,
                            author=detail.article_snapshot.author,
                            content_text=detail.article_snapshot.content_text,
                        )
                        if detail.article_snapshot is not None
                        else None
                    ),
                    tags=detail.tags,
                )
            )
        if not records:
            raise ArchiveError(ErrorCode.NOT_FOUND)
        payload, media_type, filename = build_favorites_markdown_bundle(records)
        encoded = urllib.parse.quote(filename, safe="")
        ascii_fallback = "wechat-favorites.zip" if filename.endswith(".zip") else "favorite.md"
        return Response(
            content=payload,
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
                ),
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/v1/remote/favorites/search/semantic")
    async def bff_search_favorites_semantic(
        request: Request,
        q: str = Query(min_length=1, max_length=200),
        source_account_id: str | None = Query(default=None, min_length=1, max_length=128),
        category: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> dict[str, object]:
        gate.require(request)
        normalized_category = None if category in (None, "", "all") else category
        if normalized_category is not None and normalized_category not in _ALLOWED_CATEGORIES:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        arch = archive_id_fn()

        def _run() -> dict[str, object]:
            sem = semantic_service
            if sem is None or not sem.is_enabled():
                return {"items": [], "semantic_status": "disabled"}
            details = metadata_store.list_favorites_for_semantic(
                arch, source_account_id=source_account_id, limit=500
            )
            docs = tuple(
                FavoriteSemanticDoc(
                    favorite_id=d.id,
                    fav_type=d.fav_type,
                    type_label=d.type_label,
                    category=d.category,
                    title=d.title,
                    summary=d.summary,
                    content_text=d.content_text,
                    article_text=(
                        d.article_snapshot.content_text
                        if d.article_snapshot is not None
                        and d.article_snapshot.status == "ready"
                        else None
                    ),
                    source_display_name=d.source_display_name,
                    favorited_at=d.favorited_at,
                    content_hash=f"{d.updated_at}:{len(d.content_text)}:{','.join(d.tags)}",
                    cache_key=(
                        f"{d.source_account_id}:{d.id}"
                        if source_account_id is None
                        else None
                    ),
                    tags=d.tags,
                )
                for d in details
            )
            try:
                return search_favorites_semantic(
                    cache_db_path=sem.semantic_db_path.with_name(
                        "semantic-favorites.sqlite"
                    ),
                    scope_key=f"remote:{arch}:{source_account_id or '*'}",
                    query=q,
                    docs=docs,
                    embed_fn=lambda texts, purpose: sem.embed_for_favorites(
                        arch, texts, purpose
                    ),
                    category=normalized_category,
                    limit=limit,
                )
            except SemanticBusyError:
                return {"items": [], "semantic_status": "busy"}
            except SemanticError:
                return {"items": [], "semantic_status": "unavailable"}

        return await run_in_threadpool(_run)
