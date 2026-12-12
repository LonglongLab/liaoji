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

from chat_archive.domain.tags import decode_tags_json, encode_tags_json, sort_tag_counts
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
            tags_json TEXT,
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
    if not {
        "archive_favorites",
        "archive_favorite_attachments",
        "archive_favorite_articles",
    }.issubset(tables):
        return False
    fav_cols = {
        str(row[1])
        for row in connection.execute("PRAGMA table_info(archive_favorites)").fetchall()
    }
    return "tags_json" in fav_cols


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
            SELECT updated_at, source_deleted_at, tags_json
            FROM archive_favorites
            WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
            """,
            (archive_id, source_account_id, item.favorite_id),
        ).fetchone()

        if existing is None or int(item.updated_at) >= int(existing["updated_at"]):
            # Preserve existing tags when an older v19 sender omits the tags field (`None`);
            # overwrite/clear explicitly when a v20+ sender supplies a tuple (including empty `()`).
            resolved_tags_json = (
                (str(existing["tags_json"]) if existing is not None and existing["tags_json"] is not None else None)
                if item.tags is None
                else encode_tags_json(item.tags)
            )
            # Never erase an existing deleted marker if a stale re-upload lacks it, unless newer update restored it.
            connection.execute(
                """
                INSERT INTO archive_favorites (
                    archive_id, source_account_id, favorite_id, fav_type, category,
                    type_label, title, summary, content_text, note_html_sanitized,
                    payload_json, source_conversation_uid, source_sender_uid,
                    source_display_name, source_message_key, source_url,
                    favorited_at, updated_at, source_deleted_at, content_hash, tags_json, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    tags_json = excluded.tags_json,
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
                    resolved_tags_json,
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
    tag: str | None = None,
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

    tag_count_rows = connection.execute(
        f"""
        SELECT je.value AS tag_name, COUNT(*) AS cnt
        FROM archive_favorites f,
             json_each(CASE WHEN json_valid(f.tags_json) THEN f.tags_json ELSE '[]' END) AS je
        WHERE {base_sql} AND f.tags_json IS NOT NULL
        GROUP BY je.value
        """,  # noqa: S608
        base_params,
    ).fetchall()
    tag_counts = sort_tag_counts(
        {
            str(row["tag_name"]): int(row["cnt"])
            for row in tag_count_rows
            if isinstance(row["tag_name"], str) and row["tag_name"].strip()
        }
    )

    where = list(base_where)
    params: list[object] = list(base_params)
    if category:
        where.append("f.category = ?")
        params.append(category)
    clean_tag = (tag or "").strip()
    if clean_tag:
        where.append(
            "f.tags_json IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM json_each("
            "CASE WHEN json_valid(f.tags_json) THEN f.tags_json ELSE '[]' END) AS jt "
            "WHERE jt.value = ?"
            ")"
        )
        params.append(clean_tag)
    term = (q or "").strip()
    if term:
        like_pat = f"%{_escape_like(term)}%"
        where.append(
            "(f.title LIKE ? ESCAPE '\\' OR f.summary LIKE ? ESCAPE '\\' "
            "OR f.content_text LIKE ? ESCAPE '\\' OR COALESCE(f.source_display_name, '') LIKE ? ESCAPE '\\' "
            "OR COALESCE(f.source_url, '') LIKE ? ESCAPE '\\' "
            "OR (f.tags_json IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM json_each("
            "CASE WHEN json_valid(f.tags_json) THEN f.tags_json ELSE '[]' END) AS jtq "
            "WHERE jtq.value LIKE ? ESCAPE '\\')) "
            "OR EXISTS (SELECT 1 FROM archive_favorite_articles a "
            "WHERE a.archive_id = f.archive_id AND a.source_account_id = f.source_account_id "
            "AND a.favorite_id = f.favorite_id AND a.status = 'ready' "
            "AND COALESCE(a.content_text, '') LIKE ? ESCAPE '\\'))"
        )
        params.extend([like_pat] * 7)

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
               f.tags_json,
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
            tags=decode_tags_json(row["tags_json"]),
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
        tag_counts=tag_counts,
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
        tags=decode_tags_json(row["tags_json"]),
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


def merge_account_favorites_tx(
    connection: sqlite3.Connection,
    archive_id: str,
    *,
    loser: str,
    primary: str,
) -> int:
    """Merge loser account favorites, attachments, and article snapshots into primary.

    FK-safe under ``PRAGMA foreign_keys = ON``: inserts/merges parent rows under
    ``primary`` before copying children, preserves ready blobs and ready article
    snapshots monotonically regardless of merge order, and removes loser rows in
    child-before-parent order at the end of the transaction.
    """
    if not loser or not primary or loser == primary:
        return 0
    loser_rows = connection.execute(
        """
        SELECT * FROM archive_favorites
        WHERE archive_id = ? AND source_account_id = ?
        ORDER BY favorite_id ASC
        """,
        (archive_id, loser),
    ).fetchall()
    if not loser_rows:
        return 0

    for row in loser_rows:
        fav_id = str(row["favorite_id"])
        primary_row = connection.execute(
            """
            SELECT * FROM archive_favorites
            WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
            """,
            (archive_id, primary, fav_id),
        ).fetchone()
        if primary_row is None:
            connection.execute(
                """
                INSERT INTO archive_favorites (
                    archive_id, source_account_id, favorite_id, fav_type, category,
                    type_label, title, summary, content_text, note_html_sanitized,
                    payload_json, source_conversation_uid, source_sender_uid,
                    source_display_name, source_message_key, source_url,
                    favorited_at, updated_at, source_deleted_at, content_hash, tags_json, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    archive_id,
                    primary,
                    fav_id,
                    int(row["fav_type"]),
                    str(row["category"]),
                    str(row["type_label"]),
                    str(row["title"]),
                    str(row["summary"]),
                    str(row["content_text"]),
                    row["note_html_sanitized"],
                    row["payload_json"],
                    row["source_conversation_uid"],
                    row["source_sender_uid"],
                    row["source_display_name"],
                    row["source_message_key"],
                    row["source_url"],
                    int(row["favorited_at"]),
                    int(row["updated_at"]),
                    row["source_deleted_at"],
                    str(row["content_hash"]),
                    row["tags_json"],
                    int(row["synced_at"]),
                ),
            )
        else:
            loser_wins = int(row["updated_at"]) > int(primary_row["updated_at"])
            winner = row if loser_wins else primary_row
            fallback = primary_row if loser_wins else row
            connection.execute(
                """
                UPDATE archive_favorites SET
                    fav_type = ?,
                    category = ?,
                    type_label = ?,
                    title = ?,
                    summary = ?,
                    content_text = ?,
                    note_html_sanitized = ?,
                    payload_json = ?,
                    source_conversation_uid = ?,
                    source_sender_uid = ?,
                    source_display_name = ?,
                    source_message_key = ?,
                    source_url = ?,
                    favorited_at = ?,
                    updated_at = ?,
                    source_deleted_at = ?,
                    content_hash = ?,
                    tags_json = ?,
                    synced_at = ?
                WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
                """,
                (
                    int(winner["fav_type"]),
                    str(winner["category"]),
                    str(winner["type_label"]),
                    str(winner["title"]),
                    str(winner["summary"]),
                    str(winner["content_text"]),
                    winner["note_html_sanitized"]
                    if winner["note_html_sanitized"] is not None
                    else fallback["note_html_sanitized"],
                    winner["payload_json"]
                    if winner["payload_json"] is not None
                    else fallback["payload_json"],
                    winner["source_conversation_uid"]
                    if winner["source_conversation_uid"] is not None
                    else fallback["source_conversation_uid"],
                    winner["source_sender_uid"]
                    if winner["source_sender_uid"] is not None
                    else fallback["source_sender_uid"],
                    winner["source_display_name"]
                    if winner["source_display_name"] is not None
                    else fallback["source_display_name"],
                    winner["source_message_key"]
                    if winner["source_message_key"] is not None
                    else fallback["source_message_key"],
                    winner["source_url"]
                    if winner["source_url"] is not None
                    else fallback["source_url"],
                    int(winner["favorited_at"]),
                    int(winner["updated_at"]),
                    winner["source_deleted_at"],
                    str(winner["content_hash"]),
                    winner["tags_json"]
                    if winner["tags_json"] is not None
                    else fallback["tags_json"],
                    max(int(row["synced_at"]), int(primary_row["synced_at"])),
                    archive_id,
                    primary,
                    fav_id,
                ),
            )

        # Merge attachments monotonically into primary (preserve already-uploaded blob_id/thumb_blob_id).
        connection.execute(
            """
            INSERT INTO archive_favorite_attachments (
                archive_id, source_account_id, favorite_id, attachment_id,
                ordinal, kind, data_id, file_name, mime_type, size,
                duration_ms, blob_id, thumb_blob_id, cache_status
            )
            SELECT archive_id, ?, favorite_id, attachment_id,
                   ordinal, kind, data_id, file_name, mime_type, size,
                   duration_ms, blob_id, thumb_blob_id, cache_status
            FROM archive_favorite_attachments
            WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
            ON CONFLICT(archive_id, source_account_id, favorite_id, attachment_id) DO UPDATE SET
                data_id = COALESCE(archive_favorite_attachments.data_id, excluded.data_id),
                file_name = COALESCE(archive_favorite_attachments.file_name, excluded.file_name),
                mime_type = COALESCE(archive_favorite_attachments.mime_type, excluded.mime_type),
                size = COALESCE(archive_favorite_attachments.size, excluded.size),
                duration_ms = COALESCE(archive_favorite_attachments.duration_ms, excluded.duration_ms),
                blob_id = COALESCE(archive_favorite_attachments.blob_id, excluded.blob_id),
                thumb_blob_id = COALESCE(archive_favorite_attachments.thumb_blob_id, excluded.thumb_blob_id),
                cache_status = CASE
                    WHEN archive_favorite_attachments.blob_id IS NOT NULL
                         OR excluded.blob_id IS NOT NULL THEN 'ready'
                    ELSE archive_favorite_attachments.cache_status
                END
            """,
            (primary, archive_id, loser, fav_id),
        )

        # Merge article snapshot monotonically into primary (never downgrade a ready snapshot).
        loser_art = connection.execute(
            """
            SELECT source_url, status, article_title, author, content_html_sanitized,
                   content_text, failure_reason, fetched_at
            FROM archive_favorite_articles
            WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
            """,
            (archive_id, loser, fav_id),
        ).fetchone()
        if loser_art is not None:
            primary_art = connection.execute(
                """
                SELECT status, fetched_at
                FROM archive_favorite_articles
                WHERE archive_id = ? AND source_account_id = ? AND favorite_id = ?
                """,
                (archive_id, primary, fav_id),
            ).fetchone()
            loser_ready = str(loser_art["status"]) == "ready"
            primary_ready = primary_art is not None and str(primary_art["status"]) == "ready"
            should_write = (
                primary_art is None
                or (
                    loser_ready
                    and (not primary_ready or int(loser_art["fetched_at"]) > int(primary_art["fetched_at"]))
                )
                or (
                    not primary_ready
                    and not loser_ready
                    and int(loser_art["fetched_at"]) > int(primary_art["fetched_at"])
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
                        primary,
                        fav_id,
                        str(loser_art["source_url"]),
                        str(loser_art["status"]),
                        loser_art["article_title"],
                        loser_art["author"],
                        loser_art["content_html_sanitized"],
                        loser_art["content_text"],
                        loser_art["failure_reason"],
                        int(loser_art["fetched_at"]),
                    ),
                )

    # Delete loser child rows first, then parent rows (safe with foreign_keys ON or OFF).
    connection.execute(
        "DELETE FROM archive_favorite_attachments WHERE archive_id = ? AND source_account_id = ?",
        (archive_id, loser),
    )
    connection.execute(
        "DELETE FROM archive_favorite_articles WHERE archive_id = ? AND source_account_id = ?",
        (archive_id, loser),
    )
    connection.execute(
        "DELETE FROM archive_favorites WHERE archive_id = ? AND source_account_id = ?",
        (archive_id, loser),
    )
    return len(loser_rows)


def rehome_favorite_conversation_tx(
    connection: sqlite3.Connection,
    archive_id: str,
    *,
    loser: str,
    primary: str,
) -> int:
    """Rewrite favorite source_conversation_uid references from loser to primary conversation."""
    if not loser or not primary or loser == primary:
        return 0
    cursor = connection.execute(
        """
        UPDATE archive_favorites
        SET source_conversation_uid = ?
        WHERE archive_id = ? AND source_conversation_uid = ?
        """,
        (primary, archive_id, loser),
    )
    return int(cursor.rowcount)


def has_unreconciled_merged_favorites(connection: sqlite3.Connection) -> bool:
    """Fast read-only probe for favorites stranded under loser accounts or loser conversations."""
    if connection.execute("SELECT 1 FROM archive_favorites LIMIT 1").fetchone() is None:
        return False
    acct_hit = connection.execute(
        """
        SELECT 1
        FROM archive_account_links AS l
        WHERE l.source_account_id <> l.primary_account_id
          AND EXISTS (
              SELECT 1 FROM archive_favorites AS f
              WHERE f.archive_id = l.archive_id AND f.source_account_id = l.source_account_id
          )
        LIMIT 1
        """
    ).fetchone()
    if acct_hit is not None:
        return True
    conv_hit = connection.execute(
        """
        SELECT 1
        FROM archive_favorites AS f
        JOIN archive_conversation_links AS l
          ON l.archive_id = f.archive_id AND l.conversation_id = f.source_conversation_uid
        WHERE f.source_conversation_uid IS NOT NULL
          AND l.conversation_id <> l.primary_conversation_id
        LIMIT 1
        """
    ).fetchone()
    return conv_hit is not None


def reconcile_merged_favorites_tx(connection: sqlite3.Connection) -> tuple[int, int]:
    """Idempotently self-heal stranded favorites across already-converged account/conversation links."""
    moved_favorites = 0
    pairs = connection.execute(
        """
        SELECT l.archive_id, l.source_account_id, l.primary_account_id
        FROM archive_account_links AS l
        WHERE l.source_account_id <> l.primary_account_id
          AND EXISTS (
              SELECT 1 FROM archive_favorites AS f
              WHERE f.archive_id = l.archive_id AND f.source_account_id = l.source_account_id
          )
        ORDER BY l.archive_id ASC, l.source_account_id ASC
        """
    ).fetchall()
    for row in pairs:
        moved_favorites += merge_account_favorites_tx(
            connection,
            str(row["archive_id"]),
            loser=str(row["source_account_id"]),
            primary=str(row["primary_account_id"]),
        )
    conv_cursor = connection.execute(
        """
        UPDATE archive_favorites
        SET source_conversation_uid = (
            SELECT l.primary_conversation_id
            FROM archive_conversation_links AS l
            WHERE l.archive_id = archive_favorites.archive_id
              AND l.conversation_id = archive_favorites.source_conversation_uid
        )
        WHERE source_conversation_uid IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM archive_conversation_links AS l
              WHERE l.archive_id = archive_favorites.archive_id
                AND l.conversation_id = archive_favorites.source_conversation_uid
                AND l.conversation_id <> l.primary_conversation_id
          )
        """
    )
    return moved_favorites, int(conv_cursor.rowcount)
