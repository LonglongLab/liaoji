"""SQLite persistence helpers for synced WeChat favorites (record model v19, PSU-2.317 Phase 2).

Strictly server-side parsed domain storage: zero imports from `chat_archive.local` or any
decryption/Windows adapter. Enforces single-way append semantics: remote favorites are never
deleted because of local deletions or cache cleanup (`source_deleted_at` is stored only as a
soft marker).
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence

from chat_archive.ports.metadata import (
    FavoriteSyncInput,
    StoredFavoriteArticle,
    StoredFavoriteAttachment,
    StoredFavoriteDetail,
    StoredFavoritePage,
    StoredFavoriteSummary,
)

_ALLOWED_CATEGORIES = frozenset(
    {"note", "article", "file", "record", "media", "voice", "text", "other"}
)


def install_favorites_tables(connection: sqlite3.Connection) -> None:
    """Create remote SQLite favorites tables and indexes atomically inside caller transaction."""
    for statement in (
        """
        CREATE TABLE IF NOT EXISTS archive_favorites (
            archive_id TEXT NOT NULL,
            source_account_id TEXT NOT NULL,
            favorite_id TEXT NOT NULL,
            fav_type INTEGER NOT NULL,
            category TEXT NOT NULL,
            type_label TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            content_text TEXT NOT NULL,
            note_html_sanitized TEXT,
            payload_json TEXT,
            source_conversation_uid TEXT,
            source_sender_uid TEXT,
            source_display_name TEXT,
            source_message_key TEXT,
            source_url TEXT,
            favorited_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            source_deleted_at INTEGER,
            content_hash TEXT NOT NULL,
            synced_at INTEGER NOT NULL,
            PRIMARY KEY (archive_id, source_account_id, favorite_id)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_archive_favorites_order
            ON archive_favorites (archive_id, source_account_id, favorited_at DESC, favorite_id DESC)
        """,
        """
        CREATE INDEX IF NOT EXISTS ix_archive_favorites_category
            ON archive_favorites (archive_id, category, favorited_at DESC, favorite_id DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS archive_favorite_attachments (
            archive_id TEXT NOT NULL,
            source_account_id TEXT NOT NULL,
            favorite_id TEXT NOT NULL,
            attachment_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            kind TEXT NOT NULL,
            data_id TEXT,
            file_name TEXT,
            mime_type TEXT,
            size INTEGER,
            duration_ms INTEGER,
            blob_id TEXT,
            thumb_blob_id TEXT,
            cache_status TEXT NOT NULL,
            PRIMARY KEY (archive_id, source_account_id, favorite_id, attachment_id),
            FOREIGN KEY (archive_id, source_account_id, favorite_id)
                REFERENCES archive_favorites(archive_id, source_account_id, favorite_id)
                ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS archive_favorite_articles (
            archive_id TEXT NOT NULL,
            source_account_id TEXT NOT NULL,
            favorite_id TEXT NOT NULL,
            source_url TEXT NOT NULL,
            status TEXT NOT NULL,
            article_title TEXT,
            author TEXT,
            content_html_sanitized TEXT,
            content_text TEXT,
            failure_reason TEXT,
            fetched_at INTEGER NOT NULL,
            PRIMARY KEY (archive_id, source_account_id, favorite_id),
            FOREIGN KEY (archive_id, source_account_id, favorite_id)
                REFERENCES archive_favorites(archive_id, source_account_id, favorite_id)
                ON DELETE CASCADE
        )
        """,
    ):
        connection.execute(statement)


def favorites_schema_intact(connection: sqlite3.Connection) -> bool:
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'archive_favorite%'"
        ).fetchall()
    }
    return {
        "archive_favorites",
        "archive_favorite_attachments",
        "archive_favorite_articles",
    }.issubset(tables)


def publish_favorites_tx(
    connection: sqlite3.Connection,
    archive_id: str,
    source_account_id: str,
    items: Sequence[FavoriteSyncInput],
) -> int:
    """Idempotently upsert favorites, attachments, and article snapshots without deleting rows."""
    now = int(time.time())
    accepted = 0
    for item in items:
        existing = connection.execute(
            """
            SELECT updated_at, source_deleted_at
            FROM archive_favorites
            WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
            """,
            (archive_id, source_account_id, item.favorite_id),
        ).fetchone()

        if existing is None or int(item.updated_at) >= int(existing["updated_at"]):
            # Never erase an existing deleted marker if a stale re-upload lacks it, unless newer update restored it.
            connection.execute(
                """
                INSERT INTO archive_favorites (
                    archive_id, source_account_id, favorite_id, fav_type, category,
                    type_label, title, summary, content_text, note_html_sanitized,
                    payload_json, source_conversation_uid, source_sender_uid,
                    source_display_name, source_message_key, source_url,
                    favorited_at, updated_at, source_deleted_at, content_hash, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(archive_id, source_account_id, favorite_id) DO UPDATE SET
                    fav_type = excluded.fav_type,
                    category = excluded.category,
                    type_label = excluded.type_label,
                    title = excluded.title,
                    summary = excluded.summary,
                    content_text = excluded.content_text,
                    note_html_sanitized = COALESCE(excluded.note_html_sanitized, archive_favorites.note_html_sanitized),
                    payload_json = COALESCE(excluded.payload_json, archive_favorites.payload_json),
                    source_conversation_uid = COALESCE(excluded.source_conversation_uid, archive_favorites.source_conversation_uid),
                    source_sender_uid = COALESCE(excluded.source_sender_uid, archive_favorites.source_sender_uid),
                    source_display_name = COALESCE(excluded.source_display_name, archive_favorites.source_display_name),
                    source_message_key = COALESCE(excluded.source_message_key, archive_favorites.source_message_key),
                    source_url = COALESCE(excluded.source_url, archive_favorites.source_url),
                    favorited_at = excluded.favorited_at,
                    updated_at = excluded.updated_at,
                    source_deleted_at = excluded.source_deleted_at,
                    content_hash = excluded.content_hash,
                    synced_at = excluded.synced_at
                """,
                (
                    archive_id,
                    source_account_id,
                    item.favorite_id,
                    int(item.fav_type),
                    item.category if item.category in _ALLOWED_CATEGORIES else "other",
                    item.type_label,
                    item.title,
                    item.summary,
                    item.content_text,
                    item.note_html_sanitized,
                    item.payload_json,
                    item.source_conversation_uid,
                    item.source_sender_uid,
                    item.source_display_name,
                    item.source_message_key,
                    item.source_url,
                    int(item.favorited_at),
                    int(item.updated_at),
                    item.source_deleted_at,
                    item.content_hash,
                    now,
                ),
            )

        # Attachments: monotonic enrichment — preserve already-uploaded blob_id if incoming lacks one.
        for att in item.attachments:
            connection.execute(
                """
                INSERT INTO archive_favorite_attachments (
                    archive_id, source_account_id, favorite_id, attachment_id,
                    ordinal, kind, data_id, file_name, mime_type, size,
                    duration_ms, blob_id, thumb_blob_id, cache_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(archive_id, source_account_id, favorite_id, attachment_id) DO UPDATE SET
                    ordinal = excluded.ordinal,
                    kind = excluded.kind,
                    data_id = COALESCE(excluded.data_id, archive_favorite_attachments.data_id),
                    file_name = COALESCE(excluded.file_name, archive_favorite_attachments.file_name),
                    mime_type = COALESCE(excluded.mime_type, archive_favorite_attachments.mime_type),
                    size = COALESCE(excluded.size, archive_favorite_attachments.size),
                    duration_ms = COALESCE(excluded.duration_ms, archive_favorite_attachments.duration_ms),
                    blob_id = COALESCE(excluded.blob_id, archive_favorite_attachments.blob_id),
                    thumb_blob_id = COALESCE(excluded.thumb_blob_id, archive_favorite_attachments.thumb_blob_id),
                    cache_status = CASE
                        WHEN archive_favorite_attachments.blob_id IS NOT NULL THEN 'ready'
                        WHEN excluded.blob_id IS NOT NULL THEN 'ready'
                        ELSE excluded.cache_status
                    END
                """,
                (
                    archive_id,
                    source_account_id,
                    item.favorite_id,
                    att.attachment_id,
                    int(att.ordinal),
                    att.kind,
                    att.data_id,
                    att.file_name,
                    att.mime_type,
                    att.size,
                    att.duration_ms,
                    att.blob_id,
                    att.thumb_blob_id,
                    "ready" if att.blob_id else "uncached",
                ),
            )

        # Article snapshot: never overwrite an existing 'ready' snapshot with a failed/blocked attempt.
        art = item.article_snapshot
        if art is not None:
            prev_art = connection.execute(
                """
                SELECT status, fetched_at FROM archive_favorite_articles
                WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
                """,
                (archive_id, source_account_id, item.favorite_id),
            ).fetchone()
            should_write = (
                prev_art is None
                or art.status == "ready"
                or (
                    str(prev_art["status"]) != "ready"
                    and int(art.fetched_at) >= int(prev_art["fetched_at"])
                )
            )
            if should_write:
                connection.execute(
                    """
                    INSERT INTO archive_favorite_articles (
                        archive_id, source_account_id, favorite_id, source_url, status,
                        article_title, author, content_html_sanitized, content_text,
                        failure_reason, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(archive_id, source_account_id, favorite_id) DO UPDATE SET
                        source_url = excluded.source_url,
                        status = excluded.status,
                        article_title = excluded.article_title,
                        author = excluded.author,
                        content_html_sanitized = excluded.content_html_sanitized,
                        content_text = excluded.content_text,
                        failure_reason = excluded.failure_reason,
                        fetched_at = excluded.fetched_at
                    """,
                    (
                        archive_id,
                        source_account_id,
                        item.favorite_id,
                        art.source_url,
                        art.status,
                        art.article_title,
                        art.author,
                        art.content_html_sanitized,
                        art.content_text,
                        art.failure_reason,
                        int(art.fetched_at),
                    ),
                )
        accepted += 1
    return accepted


def _parse_cursor(cursor: str | None) -> tuple[int, str, str] | None:
    if not cursor:
        return None
    parts = cursor.split("|", 2)
    if len(parts) != 3:
        raise ValueError("invalid favorite cursor")
    return int(parts[0]), parts[1], parts[2]


def _encode_cursor(favorited_at: int, favorite_id: str, source_account_id: str) -> str:
    return f"{favorited_at}|{favorite_id}|{source_account_id}"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_favorites_query(
    connection: sqlite3.Connection,
    archive_id: str,
    *,
    source_account_id: str | None = None,
    category: str | None = None,
    q: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> StoredFavoritePage:
    clamped = max(1, min(int(limit), 100))
    base_where = ["f.archive_id = ?"]
    base_params: list[object] = [archive_id]
    if source_account_id:
        base_where.append("f.source_account_id = ?")
        base_params.append(source_account_id)

    base_sql = " AND ".join(base_where)
    count_rows = connection.execute(
        f"SELECT f.category, COUNT(*) AS cnt FROM archive_favorites f WHERE {base_sql} GROUP BY f.category",  # noqa: S608
        base_params,
    ).fetchall()
    category_counts: dict[str, int] = {}
    total_count = 0
    for row in count_rows:
        cnt = int(row["cnt"])
        category_counts[str(row["category"])] = cnt
        total_count += cnt

    where = list(base_where)
    params: list[object] = list(base_params)
    if category:
        where.append("f.category = ?")
        params.append(category)
    term = (q or "").strip()
    if term:
        like_pat = f"%{_escape_like(term)}%"
        where.append(
            "(f.title LIKE ? ESCAPE '\\' OR f.summary LIKE ? ESCAPE '\\' "
            "OR f.content_text LIKE ? ESCAPE '\\' OR COALESCE(f.source_display_name, '') LIKE ? ESCAPE '\\' "
            "OR COALESCE(f.source_url, '') LIKE ? ESCAPE '\\' "
            "OR EXISTS (SELECT 1 FROM archive_favorite_articles a "
            "WHERE a.archive_id = f.archive_id AND a.source_account_id = f.source_account_id "
            "AND a.favorite_id = f.favorite_id AND a.status = 'ready' "
            "AND COALESCE(a.content_text, '') LIKE ? ESCAPE '\\'))"
        )
        params.extend([like_pat] * 6)

    parsed_cursor = _parse_cursor(cursor)
    if parsed_cursor is not None:
        c_time, c_id, c_acc = parsed_cursor
        where.append(
            "(f.favorited_at < ? OR (f.favorited_at = ? AND (f.favorite_id < ? "
            "OR (f.favorite_id = ? AND f.source_account_id < ?))))"
        )
        params.extend([c_time, c_time, c_id, c_id, c_acc])

    where_sql = " AND ".join(where)
    rows = connection.execute(
        f"""
        SELECT f.favorite_id, f.source_account_id, f.fav_type, f.type_label, f.category,
               f.title, f.summary, f.source_display_name, f.source_url, f.favorited_at,
               f.source_conversation_uid, f.source_message_key, f.source_deleted_at,
               (SELECT COUNT(*) FROM archive_favorite_attachments att
                WHERE att.archive_id = f.archive_id AND att.source_account_id = f.source_account_id
                  AND att.favorite_id = f.favorite_id AND att.kind != 'html') AS att_count,
               (SELECT COUNT(*) FROM archive_favorite_attachments att
                WHERE att.archive_id = f.archive_id AND att.source_account_id = f.source_account_id
                  AND att.favorite_id = f.favorite_id AND att.kind != 'html'
                  AND att.cache_status != 'ready') AS uncached_count,
               EXISTS (SELECT 1 FROM archive_favorite_articles art
                       WHERE art.archive_id = f.archive_id AND art.source_account_id = f.source_account_id
                         AND art.favorite_id = f.favorite_id AND art.status = 'ready') AS has_art
        FROM archive_favorites f
        WHERE {where_sql}
        ORDER BY f.favorited_at DESC, f.favorite_id DESC, f.source_account_id DESC
        LIMIT ?
        """,  # noqa: S608
        [*params, clamped + 1],
    ).fetchall()

    has_more = len(rows) > clamped
    page_rows = rows[:clamped]
    items = tuple(
        StoredFavoriteSummary(
            id=str(row["favorite_id"]),
            source_account_id=str(row["source_account_id"]),
            fav_type=int(row["fav_type"]),
            type_label=str(row["type_label"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            source_display_name=(
                str(row["source_display_name"]) if row["source_display_name"] is not None else None
            ),
            source_url=str(row["source_url"]) if row["source_url"] is not None else None,
            favorited_at=int(row["favorited_at"]),
            attachment_count=int(row["att_count"]),
            uncached_attachment_count=int(row["uncached_count"]),
            has_article_snapshot=bool(row["has_art"]),
            has_source_jump=(
                row["source_conversation_uid"] is not None
                and row["source_message_key"] is not None
            ),
            source_deleted=row["source_deleted_at"] is not None,
        )
        for row in page_rows
    )
    next_cursor = (
        _encode_cursor(
            int(page_rows[-1]["favorited_at"]),
            str(page_rows[-1]["favorite_id"]),
            str(page_rows[-1]["source_account_id"]),
        )
        if has_more and page_rows
        else None
    )
    return StoredFavoritePage(
        total_count=total_count,
        category_counts=category_counts,
        items=items,
        next_cursor=next_cursor,
        has_more=has_more,
    )


def _hydrate_detail(
    connection: sqlite3.Connection, row: sqlite3.Row
) -> StoredFavoriteDetail:
    archive_id = str(row["archive_id"])
    account_id = str(row["source_account_id"])
    fav_id = str(row["favorite_id"])
    att_rows = connection.execute(
        """
        SELECT attachment_id, ordinal, kind, data_id, file_name, mime_type, size,
               duration_ms, blob_id, thumb_blob_id, cache_status
        FROM archive_favorite_attachments
        WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
        ORDER BY ordinal ASC, attachment_id ASC
        """,
        (archive_id, account_id, fav_id),
    ).fetchall()
    attachments = tuple(
        StoredFavoriteAttachment(
            attachment_id=str(a["attachment_id"]),
            ordinal=int(a["ordinal"]),
            kind=str(a["kind"]),
            data_id=str(a["data_id"]) if a["data_id"] is not None else None,
            file_name=str(a["file_name"]) if a["file_name"] is not None else None,
            mime_type=str(a["mime_type"]) if a["mime_type"] is not None else None,
            size=int(a["size"]) if a["size"] is not None else None,
            duration_ms=int(a["duration_ms"]) if a["duration_ms"] is not None else None,
            blob_id=str(a["blob_id"]) if a["blob_id"] is not None else None,
            thumb_blob_id=str(a["thumb_blob_id"]) if a["thumb_blob_id"] is not None else None,
            cache_status=str(a["cache_status"]),
        )
        for a in att_rows
    )
    art_row = connection.execute(
        """
        SELECT source_url, status, article_title, author, content_html_sanitized,
               content_text, failure_reason, fetched_at
        FROM archive_favorite_articles
        WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
        """,
        (archive_id, account_id, fav_id),
    ).fetchone()
    article = (
        StoredFavoriteArticle(
            source_url=str(art_row["source_url"]),
            status=str(art_row["status"]),
            article_title=str(art_row["article_title"]) if art_row["article_title"] is not None else None,
            author=str(art_row["author"]) if art_row["author"] is not None else None,
            content_html_sanitized=(
                str(art_row["content_html_sanitized"])
                if art_row["content_html_sanitized"] is not None
                else None
            ),
            content_text=str(art_row["content_text"]) if art_row["content_text"] is not None else None,
            failure_reason=(
                str(art_row["failure_reason"]) if art_row["failure_reason"] is not None else None
            ),
            fetched_at=int(art_row["fetched_at"]),
        )
        if art_row is not None
        else None
    )
    return StoredFavoriteDetail(
        id=fav_id,
        source_account_id=account_id,
        fav_type=int(row["fav_type"]),
        type_label=str(row["type_label"]),
        category=str(row["category"]),
        title=str(row["title"]),
        summary=str(row["summary"]),
        content_text=str(row["content_text"]),
        note_html_sanitized=(
            str(row["note_html_sanitized"]) if row["note_html_sanitized"] is not None else None
        ),
        payload_json=str(row["payload_json"]) if row["payload_json"] is not None else None,
        source_display_name=(
            str(row["source_display_name"]) if row["source_display_name"] is not None else None
        ),
        source_url=str(row["source_url"]) if row["source_url"] is not None else None,
        favorited_at=int(row["favorited_at"]),
        updated_at=int(row["updated_at"]),
        source_deleted=row["source_deleted_at"] is not None,
        source_conversation_uid=(
            str(row["source_conversation_uid"])
            if row["source_conversation_uid"] is not None
            else None
        ),
        source_message_key=(
            str(row["source_message_key"]) if row["source_message_key"] is not None else None
        ),
        attachments=attachments,
        article_snapshot=article,
    )


def get_favorite_query(
    connection: sqlite3.Connection,
    archive_id: str,
    favorite_id: str,
    *,
    source_account_id: str | None = None,
) -> StoredFavoriteDetail | None:
    if source_account_id:
        row = connection.execute(
            """
            SELECT * FROM archive_favorites
            WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
            """,
            (archive_id, source_account_id, favorite_id),
        ).fetchone()
    else:
        row = connection.execute(
            """
            SELECT * FROM archive_favorites
            WHERE archive_id = ? AND favorite_id = ?
            ORDER BY updated_at DESC, source_account_id ASC
            LIMIT 1
            """,
            (archive_id, favorite_id),
        ).fetchone()
    if row is None:
        return None
    return _hydrate_detail(connection, row)


def list_favorites_for_semantic_query(
    connection: sqlite3.Connection,
    archive_id: str,
    *,
    source_account_id: str | None = None,
    limit: int = 500,
) -> tuple[StoredFavoriteDetail, ...]:
    clamped = max(1, min(int(limit), 2000))
    if source_account_id:
        rows = connection.execute(
            """
            SELECT * FROM archive_favorites
            WHERE archive_id = ? AND source_account_id = ?
            ORDER BY favorited_at DESC, favorite_id DESC
            LIMIT ?
            """,
            (archive_id, source_account_id, clamped),
        ).fetchall()
    else:
        rows = connection.execute(
            """
            SELECT * FROM archive_favorites
            WHERE archive_id = ?
            ORDER BY favorited_at DESC, favorite_id DESC
            LIMIT ?
            """,
            (archive_id, clamped),
        ).fetchall()
    return tuple(_hydrate_detail(connection, row) for row in rows)
