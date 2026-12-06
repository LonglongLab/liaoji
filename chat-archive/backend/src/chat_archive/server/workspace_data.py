"""Read-only remote projections for the shared analysis and export engines.

Only parsed domain records are read. No local archive or acquisition service is
constructed, and no remote record is modified.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import closing
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from typing import cast

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.analysis import AnalysisPage, analysis_window, read_analysis
from chat_archive.domain.app_card import AppCard, card_from_json
from chat_archive.domain.errors import ArchiveError, ErrorCode
from chat_archive.domain.forward_media import card_blob_metadata, card_media_refs
from chat_archive.export import ExportScope, scope_conditions
from chat_archive.ports.blob_state import BlobManifestRecord

_MEDIA_MESSAGE_TYPES = frozenset({"image", "emoji", "audio", "video", "file"})
_CONTRACT_MESSAGE_TYPES = frozenset({
    "text", "image", "audio", "video", "file",
    "link", "quote", "emoji", "app", "system", "unknown",
})


def _raw_card_file_name(raw_card: str | None, parsed_card: AppCard | None) -> str | None:
    if raw_card:
        try:
            decoded: object = json.loads(raw_card)
        except (ValueError, TypeError):
            decoded = None
        if isinstance(decoded, dict):
            name = cast(dict[str, object], decoded).get("file_name")
            if isinstance(name, str) and name:
                return name
    if parsed_card is not None and parsed_card.kind == "file" and parsed_card.title:
        return parsed_card.title
    return None


def _parse_attachment_refs(raw: object) -> list[str]:
    if not isinstance(raw, str) or not raw:
        return []
    try:
        decoded: object = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(decoded, list):
        return []
    return [entry for entry in cast(list[object], decoded) if isinstance(entry, str) and entry]


def _const_str(value: str) -> Callable[[], str]:
    def getter() -> str:
        return value
    return getter


def _const_int(value: int) -> Callable[[], int]:
    def getter() -> int:
        return value
    return getter


def _safe_scope_time_bounds(scope: ExportScope) -> tuple[int | None, int | None]:
    overridden = {item.conversation_id for item in scope.conversation_date_ranges}
    has_default_chats = (
        not scope.conversation_ids
        or any(cid not in overridden for cid in scope.conversation_ids)
    )
    lowers: list[int] = []
    uppers: list[int] = []
    unbounded_lower = False
    unbounded_upper = False
    if has_default_chats:
        if scope.date_from is None:
            unbounded_lower = True
        else:
            lowers.append(scope.date_from)
        if scope.date_to is None:
            unbounded_upper = True
        else:
            uppers.append(scope.date_to)
    for override in scope.conversation_date_ranges:
        if override.date_from is None:
            unbounded_lower = True
        else:
            lowers.append(override.date_from)
        if override.date_to is None:
            unbounded_upper = True
        else:
            uppers.append(override.date_to)
    min_from = None if unbounded_lower or not lowers else min(lowers)
    max_to = None if unbounded_upper or not uppers else max(uppers)
    return min_from, max_to


class RemoteWorkspaceData:
    def __init__(
        self, path: Path, blob_state: Callable[[str, str], str | None] | None = None,
        *, blob_states: Callable[[str, tuple[str, ...]], Mapping[str, str | None]] | None = None,
    ) -> None:
        self.path = path
        self.blob_state = blob_state
        self.blob_states = blob_states

    def connection(self, archive_id: str, *, scope: ExportScope | None = None) -> sqlite3.Connection:
        connection = open_sqlite(self.path, read_only=True)
        connection.create_function("workspace_archive", 0, lambda: archive_id, deterministic=True)
        read_at = int(time.time())
        connection.create_function("workspace_read_time", 0, lambda: read_at)
        states: dict[str, str] = {}
        prepared = False

        def cache(values: Mapping[str, str | None]) -> None:
            for key, value in values.items():
                states[key] = "ready" if value == "remote_ready" else "discovered" if value is not None else "source_missing"

        def state(blob_id: str) -> str:
            nonlocal prepared
            if not prepared and self.blob_states is not None:
                prepared = True
                kinds = scope.attachment_kinds if scope is not None else ()
                where = " WHERE workspace_blob_kind(m.app_card_json,j.value,m.message_type) IN (" + ",".join("?" for _ in kinds) + ")" if kinds else ""
                cursor = connection.execute(
                    "SELECT DISTINCT j.value FROM messages m,"
                    "json_each(CASE WHEN json_valid(m.attachment_refs) AND json_type(m.attachment_refs)='array' "
                    "THEN m.attachment_refs ELSE '[]' END) j" + where,
                    kinds,
                )
                while rows := cursor.fetchmany(500):
                    cache(self.blob_states(archive_id, tuple(str(row[0]) for row in rows)))
            if blob_id not in states:
                value = (
                    self.blob_state(archive_id, blob_id) if self.blob_state is not None else None
                )
                states[blob_id] = (
                    "ready"
                    if value == "remote_ready"
                    else "discovered"
                    if value is not None
                    else "source_missing"
                )
            return states[blob_id]

        connection.create_function("workspace_blob_state", 1, state)

        @lru_cache(maxsize=8)
        def media_metadata(raw: str | None) -> Mapping[str, tuple[str, str | None]]:
            return card_blob_metadata(raw)

        def media_kind(raw: str | None, blob_id: str, message_type: str) -> str:
            meta = media_metadata(raw).get(blob_id)
            return (
                meta[0]
                if meta is not None
                else message_type
                if message_type in _MEDIA_MESSAGE_TYPES
                else "file"
            )

        def media_name(raw: str | None, blob_id: str) -> str | None:
            meta = media_metadata(raw).get(blob_id)
            return meta[1] if meta is not None else None

        connection.create_function("workspace_blob_kind", 3, media_kind)
        connection.create_function("workspace_blob_name", 2, media_name)

        def thumbnail_path(blob_id: str) -> str:
            return hashlib.sha256(blob_id.encode()).hexdigest() + ".thumbnail.bin"

        connection.create_function("workspace_thumbnail_path", 1, thumbnail_path)

        try:
            # Push a sound superset of the scope onto raw archive_records columns so
            # SQLite can seek ix_archive_records_reading_order / ix_archive_records_created_at
            # instead of scanning the full archive behind COALESCE alias expressions.
            raw_predicates = ["r.archive_id=workspace_archive()"]
            if scope is not None:
                account_candidates = {scope.account_id}
                for alias_row in connection.execute(
                    "SELECT source_account_id FROM archive_account_links "
                    "WHERE archive_id=? AND primary_account_id=?",
                    (archive_id, scope.account_id),
                ):
                    account_candidates.add(str(alias_row[0]))
                if len(account_candidates) == 1:
                    only_account = next(iter(account_candidates))
                    connection.create_function(
                        "workspace_push_account", 0, _const_str(only_account), deterministic=True
                    )
                    raw_predicates.append("r.source_account_id=workspace_push_account()")
                else:
                    connection.execute("CREATE TEMP TABLE _ws_scope_accounts(id TEXT PRIMARY KEY)")
                    connection.executemany(
                        "INSERT INTO _ws_scope_accounts(id) VALUES(?)",
                        [(value,) for value in sorted(account_candidates)],
                    )
                    raw_predicates.append("r.source_account_id IN (SELECT id FROM _ws_scope_accounts)")

                if scope.conversation_ids:
                    conv_candidates = set(scope.conversation_ids)
                    placeholders = ",".join("?" for _ in scope.conversation_ids)
                    for alias_row in connection.execute(
                        "SELECT conversation_id FROM archive_conversation_links "
                        f"WHERE archive_id=? AND primary_conversation_id IN ({placeholders})",
                        (archive_id, *scope.conversation_ids),
                    ):
                        conv_candidates.add(str(alias_row[0]))
                    if len(conv_candidates) == 1:
                        only_conv = next(iter(conv_candidates))
                        connection.create_function(
                            "workspace_push_conv", 0, _const_str(only_conv), deterministic=True
                        )
                        raw_predicates.append("r.conversation_id=workspace_push_conv()")
                    else:
                        connection.execute("CREATE TEMP TABLE _ws_scope_conversations(id TEXT PRIMARY KEY)")
                        connection.executemany(
                            "INSERT INTO _ws_scope_conversations(id) VALUES(?)",
                            [(value,) for value in sorted(conv_candidates)],
                        )
                        raw_predicates.append(
                            "r.conversation_id IN (SELECT id FROM _ws_scope_conversations)"
                        )

                min_from, max_to = _safe_scope_time_bounds(scope)
                if min_from is not None:
                    connection.create_function(
                        "workspace_push_from", 0, _const_int(min_from), deterministic=True
                    )
                    raw_predicates.append("r.created_at>=workspace_push_from()")
                if max_to is not None:
                    connection.create_function(
                        "workspace_push_to", 0, _const_int(max_to), deterministic=True
                    )
                    raw_predicates.append("r.created_at<=workspace_push_to()")

            raw_where = " AND ".join(raw_predicates)
            connection.executescript(f"""
            CREATE TEMP VIEW workspace_records AS
              SELECT r.record_key,r.created_at,r.content_text,r.sender_uid,r.sender_display_name,r.is_self,
                     r.message_type,r.reply_to_key,r.app_card_json,r.source_sequence,r.source_local_id,
                     r.attachment_refs,r.server_sequence,
                     COALESCE(a.primary_account_id,r.source_account_id) AS workspace_account_id,
                     COALESCE(c.primary_conversation_id,r.conversation_id) AS workspace_conversation_id
              FROM archive_records r
              LEFT JOIN archive_account_links a ON a.archive_id=r.archive_id
                AND a.source_account_id=r.source_account_id
              LEFT JOIN archive_conversation_links c ON c.archive_id=r.archive_id
                AND c.conversation_id=r.conversation_id
              WHERE {raw_where};
            CREATE TEMP VIEW source_accounts AS
              SELECT source_account_id AS id,display_name FROM archive_accounts
              WHERE archive_id=workspace_archive() AND NOT EXISTS(
                SELECT 1 FROM archive_account_links l WHERE l.archive_id=workspace_archive()
                  AND l.source_account_id=archive_accounts.source_account_id
                  AND l.primary_account_id!=l.source_account_id);
            CREATE TEMP VIEW conversations AS
              SELECT r.conversation_id AS id,r.source_account_id,
                     COALESCE(c.display_name,r.conversation_id) AS display_name,c.is_group,
                     r.conversation_id AS conversation_uid
              FROM (SELECT DISTINCT source_account_id,conversation_id FROM messages) r
              LEFT JOIN archive_conversations c ON c.archive_id=workspace_archive()
                AND c.source_account_id=r.source_account_id AND c.conversation_id=r.conversation_id;
            CREATE TEMP VIEW contacts AS
              SELECT source_account_id,uid AS contact_uid,display_name,remark,0 AS is_unknown
              FROM archive_identities WHERE archive_id=workspace_archive();
            CREATE TEMP VIEW workspace_all_messages AS
              SELECT record_key AS id,workspace_account_id AS source_account_id,
                     workspace_conversation_id AS conversation_id,
                     COALESCE(sender_uid,'') AS sender_uid,sender_display_name,
                     created_at,COALESCE(message_type,'unknown') AS message_type,
                     content_text,is_self,reply_to_key AS reply_to_id,'parsed' AS parse_status,
                     record_key AS source_message_id,app_card_json,
                     source_sequence,source_local_id,attachment_refs,server_sequence
              FROM workspace_records;
            CREATE TEMP VIEW messages AS SELECT * FROM workspace_all_messages;
            CREATE TEMP VIEW attachments AS
              SELECT j.value AS id,m.id AS message_id,
                     workspace_blob_kind(m.app_card_json,j.value,m.message_type) AS kind,
                     NULL AS cache_path,workspace_thumbnail_path(j.value) AS thumb_cache_path,workspace_blob_state(j.value) AS cache_status,
                     NULL AS mime_type,
                     COALESCE(workspace_blob_name(m.app_card_json,j.value),CASE WHEN json_valid(m.app_card_json) THEN json_extract(m.app_card_json,'$.file_name') END) AS file_name
              FROM messages m,
                   json_each(CASE WHEN json_valid(m.attachment_refs) AND json_type(m.attachment_refs)='array' THEN m.attachment_refs ELSE '[]' END) j
              UNION ALL
              SELECT m.id||':missing',m.id,m.message_type,NULL,NULL,'source_missing',NULL,NULL
              FROM messages m WHERE m.message_type IN ('image','emoji','audio','video','file')
                AND json_array_length(CASE WHEN json_valid(m.attachment_refs) AND json_type(m.attachment_refs)='array' THEN m.attachment_refs ELSE '[]' END)=0;
            """)
            if scope is not None:
                clauses, parameters = scope_conditions(scope)
                for i, value in enumerate(parameters):
                    def parameter(value: str | int = value) -> str | int:
                        return value
                    connection.create_function(f"workspace_scope_{i}", 0, parameter, deterministic=True)
                where = " AND ".join(clauses)
                for i in range(len(parameters)):
                    where = where.replace("?", f"workspace_scope_{i}()", 1)
                connection.execute("DROP VIEW messages")
                connection.execute(f"CREATE TEMP VIEW messages AS SELECT * FROM workspace_all_messages m WHERE {where}")
        except BaseException:
            connection.close()
            raise
        return connection

    @staticmethod
    def require_account(connection: sqlite3.Connection, account_id: str) -> None:
        if (
            connection.execute("SELECT 1 FROM source_accounts WHERE id=?", (account_id,)).fetchone()
            is None
        ):
            raise ArchiveError(ErrorCode.SOURCE_NOT_FOUND)

    def analysis(
        self,
        archive_id: str,
        account_id: str,
        *,
        date_from: str,
        date_to: str,
        conversation_kind: str = "all",
        conversation_id: str | None = None,
    ) -> AnalysisPage:
        _, _, start, stop = analysis_window(date_from, date_to)
        if conversation_kind not in {"all", "private", "group"}:
            raise ArchiveError(ErrorCode.QUERY_INVALID)
        scope = ExportScope(account_id, conversation_ids=(conversation_id,) if conversation_id is not None else (), date_from=start, date_to=stop-1)
        with closing(self.connection(archive_id, scope=scope)) as connection:
            connection.execute("BEGIN")
            self.require_account(connection, account_id)
            connection.execute("""
            CREATE TEMP TABLE analysis_hourly AS
              SELECT source_account_id,conversation_id,
                     CAST(created_at/3600 AS INTEGER)*3600 AS hour_start,
                     message_type,is_self,COUNT(*) AS message_count,
                     workspace_read_time() AS updated_at
              FROM messages WHERE message_type!='system'
              GROUP BY source_account_id,conversation_id,hour_start,message_type,is_self;
            """)
            connection.execute("CREATE INDEX analysis_hourly_scope ON analysis_hourly(source_account_id,conversation_id,hour_start)")
            connection.execute("CREATE TEMP TABLE analysis_conversations AS SELECT * FROM conversations")
            connection.execute("DROP VIEW conversations")
            connection.execute("CREATE TEMP VIEW conversations AS SELECT * FROM analysis_conversations")
            connection.execute("CREATE INDEX analysis_conversations_id ON analysis_conversations(source_account_id,id)")
            return read_analysis(
                connection,
                account_id,
                date_from=date_from,
                date_to=date_to,
                conversation_kind=conversation_kind,
                conversation_id=conversation_id,
            )

    @staticmethod
    def _extract_preview_attachments(
        row: sqlite3.Row,
        parsed_card: AppCard | None,
        allowed_kinds: Collection[str],
    ) -> list[tuple[str, str, str | None, bool]]:
        raw_card = str(row["app_card_json"]) if row["app_card_json"] is not None else None
        card_meta = card_blob_metadata(raw_card)
        card_file_name = _raw_card_file_name(raw_card, parsed_card)
        message_type = str(row["message_type"] or "unknown")
        refs = _parse_attachment_refs(row["attachment_refs"])
        extracted: list[tuple[str, str, str | None, bool]] = []
        if refs:
            for blob_id in refs:
                meta = card_meta.get(blob_id)
                kind = (
                    meta[0]
                    if meta is not None
                    else message_type
                    if message_type in _MEDIA_MESSAGE_TYPES
                    else "file"
                )
                if kind not in allowed_kinds:
                    continue
                file_name = meta[1] if meta is not None else card_file_name
                extracted.append((blob_id, kind, file_name, False))
        elif message_type in _MEDIA_MESSAGE_TYPES and message_type in allowed_kinds:
            extracted.append((f"{row['id']}:missing", message_type, None, True))
        return extracted

    @staticmethod
    def _serialize_preview_attachments(
        message_id: str,
        raw_card: str | None,
        extracted: Sequence[tuple[str, str, str | None, bool]],
        manifests: Mapping[str, BlobManifestRecord],
    ) -> list[dict[str, object]]:
        variants = (
            {ref["blob_id"]: ref["variant"] for ref in card_media_refs(raw_card)}
            if raw_card
            else {}
        )
        attachments: list[dict[str, object]] = []
        for blob_id, kind, file_name, is_missing in extracted:
            manifest = None if is_missing else manifests.get(blob_id)
            available = manifest is not None and manifest.state == "remote_ready"
            attachments.append(
                {
                    "id": blob_id,
                    "message_id": message_id,
                    "kind": kind,
                    "file_name": file_name,
                    "mime_type": None,
                    "size": manifest.size if manifest is not None else None,
                    "cache_status": "ready" if available else "source_missing",
                    "failure_code": None if available else "ATTACHMENT_SOURCE_MISSING",
                    "attempt_count": 0,
                    "content_available": available,
                    "variant": (
                        "thumbnail"
                        if manifest is not None and manifest.blob_id != blob_id
                        else variants.get(blob_id)
                    ),
                }
            )
        return attachments

    def preview_items(
        self,
        archive_id: str,
        account_id: str,
        message_ids: Sequence[str],
        *,
        attachment_kinds: Collection[str],
        resolve_manifests: Callable[[Sequence[str]], Mapping[str, BlobManifestRecord]] | None = None,
    ) -> list[dict[str, object]]:
        if not message_ids:
            return []
        unique_ids = tuple(dict.fromkeys(message_ids))
        placeholders = ", ".join("?" for _ in unique_ids)
        allowed_kinds = set(attachment_kinds)
        with closing(open_sqlite(self.path, read_only=True)) as connection:
            message_rows: dict[str, sqlite3.Row] = {}
            for row in connection.execute(
                "SELECT r.record_key AS id,"
                "       COALESCE(c.primary_conversation_id,r.conversation_id) AS conversation_id,"
                "       COALESCE(r.sender_uid,'') AS sender_uid,"
                "       r.sender_display_name,r.created_at,"
                "       COALESCE(r.message_type,'unknown') AS message_type,"
                "       r.content_text,r.is_self,r.reply_to_key AS reply_to_id,"
                "       'parsed' AS parse_status,r.app_card_json,r.attachment_refs,"
                "       COALESCE(a.primary_account_id,r.source_account_id) AS workspace_account_id "
                "FROM archive_records r "
                "LEFT JOIN archive_account_links a ON a.archive_id=r.archive_id "
                "  AND a.source_account_id=r.source_account_id "
                "LEFT JOIN archive_conversation_links c ON c.archive_id=r.archive_id "
                "  AND c.conversation_id=r.conversation_id "
                f"WHERE r.archive_id=? AND r.record_key IN ({placeholders})",
                (archive_id, *unique_ids),
            ).fetchall():
                if str(row["workspace_account_id"]) == account_id:
                    message_rows[str(row["id"])] = row

            reply_ids = tuple(
                dict.fromkeys(
                    str(row["reply_to_id"])
                    for row in message_rows.values()
                    if row["reply_to_id"] is not None
                )
            )
            reply_rows: dict[str, sqlite3.Row] = {}
            if reply_ids:
                reply_placeholders = ", ".join("?" for _ in reply_ids)
                for reply in connection.execute(
                    "SELECT r.record_key AS id,"
                    "       COALESCE(c.primary_conversation_id,r.conversation_id) AS conversation_id,"
                    "       r.sender_display_name,r.content_text,"
                    "       COALESCE(r.message_type,'unknown') AS message_type,"
                    "       r.app_card_json,r.attachment_refs,"
                    "       COALESCE(a.primary_account_id,r.source_account_id) AS workspace_account_id "
                    "FROM archive_records r "
                    "LEFT JOIN archive_account_links a ON a.archive_id=r.archive_id "
                    "  AND a.source_account_id=r.source_account_id "
                    "LEFT JOIN archive_conversation_links c ON c.archive_id=r.archive_id "
                    "  AND c.conversation_id=r.conversation_id "
                    f"WHERE r.archive_id=? AND r.record_key IN ({reply_placeholders})",
                    (archive_id, *reply_ids),
                ).fetchall():
                    if str(reply["workspace_account_id"]) == account_id:
                        reply_rows[str(reply["id"])] = reply

            transcripts: dict[str, dict[str, object]] = {}
            audio_ids = tuple(
                mid for mid, row in message_rows.items() if str(row["message_type"]) == "audio"
            )
            if audio_ids and connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_transcripts'"
            ).fetchone() is not None:
                audio_placeholders = ", ".join("?" for _ in audio_ids)
                for t_row in connection.execute(
                    "SELECT record_key,text,engine,low_confidence FROM archive_transcripts "
                    f"WHERE archive_id=? AND record_key IN ({audio_placeholders})",
                    (archive_id, *audio_ids),
                ).fetchall():
                    text = str(t_row["text"] or "")
                    if text.strip():
                        transcripts[str(t_row["record_key"])] = {
                            "text": text,
                            "status": "ok",
                            "engine": str(t_row["engine"] or ""),
                            "low_confidence": bool(t_row["low_confidence"]),
                            "failure_code": None,
                        }

        parsed_cards: dict[str, AppCard | None] = {}
        extracted_messages: dict[str, list[tuple[str, str, str | None, bool]]] = {}
        extracted_replies: dict[str, list[tuple[str, str, str | None, bool]]] = {}
        wanted_blob_ids: list[str] = []

        for mid, row in message_rows.items():
            card = card_from_json(row["app_card_json"]) if row["app_card_json"] else None
            parsed_cards[mid] = card
            extracted = self._extract_preview_attachments(row, card, allowed_kinds)
            extracted_messages[mid] = extracted
            for blob_id, _, _, is_missing in extracted:
                if not is_missing:
                    wanted_blob_ids.append(blob_id)

        for rid, reply in reply_rows.items():
            reply_card = card_from_json(reply["app_card_json"]) if reply["app_card_json"] else None
            extracted = self._extract_preview_attachments(reply, reply_card, allowed_kinds)
            extracted_replies[rid] = extracted
            for blob_id, _, _, is_missing in extracted:
                if not is_missing:
                    wanted_blob_ids.append(blob_id)

        manifests: Mapping[str, BlobManifestRecord] = (
            resolve_manifests(tuple(dict.fromkeys(wanted_blob_ids)))
            if resolve_manifests is not None and wanted_blob_ids
            else {}
        )
        fields = (
            "id",
            "conversation_id",
            "sender_uid",
            "sender_display_name",
            "created_at",
            "message_type",
            "content_text",
            "is_self",
            "reply_to_id",
            "parse_status",
        )
        items: list[dict[str, object]] = []
        for identifier in message_ids:
            row = message_rows.get(identifier)
            if row is None:
                continue
            item = {key: row[key] for key in fields}
            item["is_self"] = None if row["is_self"] is None else bool(row["is_self"])
            raw_card = str(row["app_card_json"]) if row["app_card_json"] is not None else None
            attachments = self._serialize_preview_attachments(
                identifier, raw_card, extracted_messages.get(identifier, ()), manifests
            )
            reply_preview: dict[str, object] | None = None
            reply_to_id = str(row["reply_to_id"]) if row["reply_to_id"] is not None else None
            if reply_to_id is not None:
                reply_row = reply_rows.get(reply_to_id)
                if reply_row is not None and str(reply_row["conversation_id"]) == str(row["conversation_id"]):
                    reply_type = str(reply_row["message_type"] or "unknown")
                    if reply_type not in _CONTRACT_MESSAGE_TYPES:
                        reply_type = "unknown"
                    reply_raw_card = (
                        str(reply_row["app_card_json"])
                        if reply_row["app_card_json"] is not None
                        else None
                    )
                    reply_preview = {
                        "message_id": reply_to_id,
                        "sender_display_name": (
                            str(reply_row["sender_display_name"])
                            if reply_row["sender_display_name"] is not None
                            else None
                        ),
                        "content_text": str(reply_row["content_text"] or ""),
                        "message_type": reply_type,
                        "attachments": self._serialize_preview_attachments(
                            reply_to_id,
                            reply_raw_card,
                            extracted_replies.get(reply_to_id, ()),
                            manifests,
                        ),
                    }
            parsed_card = parsed_cards.get(identifier)
            item.update(
                reply_preview=reply_preview,
                app_card=asdict(parsed_card) if parsed_card is not None else None,
                transcript=transcripts.get(identifier),
                attachments=attachments,
            )
            items.append(item)
        return items
