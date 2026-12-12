"""Self-hosted SQLite MCP adapter for already-synced archive records."""

from __future__ import annotations

import json
import mimetypes
import sqlite3
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import BinaryIO, Literal, cast

from chat_archive.adapters.sqlite.connection import open_sqlite
from chat_archive.adapters.sqlite.metadata import SQLiteMetadataStore
from chat_archive.agent_access.policy import Grant
from chat_archive.agent_access.tools import (
    IMAGE_LIMIT,
    Context,
    Document,
    File,
    FileRef,
    MessageRef,
    PrepareMode,
    Search,
    SearchKind,
    SearchPage,
    SelectionNotFoundError,
    SelectionSummary,
    ToolError,
    message_document,
    query_deadline,
    transcript_search_excerpt,
)
from chat_archive.directory_match import first_matching_tag, register_directory_match
from chat_archive.domain.app_card import AppCard, card_from_json
from chat_archive.domain.forward_media import card_blob_metadata
from chat_archive.domain.identity import thumbnail_blob_id
from chat_archive.domain.tags import decode_tags_json
from chat_archive.ports.blob_state import BlobManifestRecord, BlobStateStore
from chat_archive.ports.metadata import (
    MessagePosition,
    MetadataUnavailableError,
    StoredRecord,
)
from chat_archive.ports.objectstore import (
    ObjectStore,
    ObjectStoreError,
    StreamingObjectReader,
)
from chat_archive.search import normalize_search_text, parse_search_terms
from chat_archive.semantic.favorites_semantic import (
    FavoriteSemanticDoc,
    search_favorites_semantic,
)
from chat_archive.semantic.models import SemanticBusyError, SemanticError
from chat_archive.server.object_storage_config import ConfigurableObjectStore
from chat_archive.server.semantic_worker import SemanticService


class RemoteReader:
    source: Literal["remote"] = "remote"
    search_kinds: tuple[SearchKind, ...] = ("message", "conversation", "person", "file")
    supports_media_prepare: Literal[False] = False
    supports_conversation_sync: Literal[False] = False
    supports_favorites: Literal[True] = True

    def __init__(
        self, path: Path, records: SQLiteMetadataStore, manifests: BlobStateStore,
        objects: ObjectStore, *, semantic_service: SemanticService | None = None,
    ) -> None:
        self.path = path.resolve()
        self.records = records
        self.manifests = manifests
        self.objects = objects
        self._semantic_service = semantic_service

    def _connect(self) -> sqlite3.Connection:
        return open_sqlite(self.path, read_only=True)

    @staticmethod
    def _table_has_column(db: sqlite3.Connection, table: str, column: str) -> bool:
        return any(
            str(row[1]) == column
            for row in db.execute(f"PRAGMA table_info({table})").fetchall()
        )

    def owns_account(self, archive: str, account: str) -> bool:
        with closing(self._connect()) as db:
            return db.execute(
                "SELECT 1 FROM archive_conversation_state WHERE archive_id=? AND source_account_id=? LIMIT 1",
                (archive, account),
            ).fetchone() is not None

    def owns_chat(self, archive: str, account: str, chat: str) -> bool:
        with closing(self._connect()) as db:
            return db.execute(
                """SELECT 1 FROM archive_conversation_state
                   WHERE archive_id=? AND source_account_id=? AND conversation_id=?""",
                (archive, account, chat),
            ).fetchone() is not None

    def validate_selection(
        self,
        archive_id: str,
        account_id: str,
        conversation_id: str,
        message_ids: Sequence[str],
    ) -> SelectionSummary:
        deduped = tuple(dict.fromkeys(message_ids))
        if not deduped:
            raise SelectionNotFoundError("empty selection")
        if not self.owns_account(archive_id, account_id) or not self.owns_chat(
            archive_id, account_id, conversation_id
        ):
            raise SelectionNotFoundError(conversation_id)
        placeholders = ",".join("?" for _ in deduped)
        with closing(self._connect()) as db:
            rows = db.execute(
                f"""
                SELECT record_key, created_at, attachment_refs
                FROM archive_records
                WHERE archive_id = ? AND source_account_id = ? AND conversation_id = ?
                  AND record_key IN ({placeholders})
                """,
                (archive_id, account_id, conversation_id, *deduped),
            ).fetchall()
        if len(rows) != len(deduped):
            raise SelectionNotFoundError("one or more selected messages not found")
        timestamps: list[int] = []
        media_count = 0
        for row in rows:
            timestamps.append(int(row["created_at"]))
            raw_refs = row["attachment_refs"]
            if isinstance(raw_refs, str) and raw_refs:
                try:
                    decoded = json.loads(raw_refs)
                except json.JSONDecodeError:
                    decoded = None
                if isinstance(decoded, list):
                    media_count += sum(
                        1 for item in cast(list[object], decoded) if isinstance(item, str)
                    )
        return SelectionSummary(
            message_count=len(deduped),
            media_count=media_count,
            start_at=min(timestamps) if timestamps else None,
            end_at=max(timestamps) if timestamps else None,
        )

    def account_link_verified(self, archive: str, source_account: str, account: str) -> bool:
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT primary_account_id FROM archive_account_links
                WHERE archive_id=? AND source_account_id=?
                """, (archive, source_account)).fetchone()
        # A link requires an attributed stream and the same chat-ID namespace.
        return source_account == account and (row is None or row[0] == account) and (
            self.owns_account(archive, account)
        )

    def freshness(self, grant: Grant) -> int | None:
        if grant.scope is None:
            return None
        ids = grant.scope.conversation_ids
        scope = " AND conversation_id IN (" + ",".join("?" for _ in ids) + ")" if ids else ""
        with closing(self._connect()) as db:
            value = db.execute(
                "SELECT max(last_created_at) FROM archive_conversation_state"
                " WHERE archive_id=? AND source_account_id=?" + scope,
                (grant.archive_id, grant.account_id, *ids),
            ).fetchone()[0]
        return int(value) if value is not None else None

    def search(self, grant: Grant, args: Search, position: str | None) -> SearchPage:
        if grant.scope is None:
            return SearchPage([])
        is_chat = args.kind == "conversation"
        is_person = args.kind == "person"
        is_file = args.kind == "file"
        if is_chat:
            table = """archive_conversation_state r LEFT JOIN archive_conversations c
                USING (archive_id,source_account_id,conversation_id)"""
            key = "r.conversation_id"
            label = "coalesce(c.display_name,r.conversation_id)"
            timestamp = "r.last_created_at"
            message = """(SELECT record_key FROM archive_records m WHERE
                m.archive_id=r.archive_id AND m.source_account_id=r.source_account_id
                AND m.conversation_id=r.conversation_id
                ORDER BY created_at DESC,source_sequence DESC,source_local_id DESC,record_key DESC
                LIMIT 1)"""
        else:
            table = "archive_records r"
            key = "r.sender_uid" if is_person else "r.record_key"
            label = "coalesce(r.sender_display_name,r.sender_uid)" if is_person else "r.content_text"
            timestamp = "r.created_at"
            message = "r.record_key"
        if is_file:
            table += (
                " JOIN json_each(CASE WHEN json_valid(r.attachment_refs)"
                " THEN r.attachment_refs ELSE '[]' END) a"
            )
            key = "r.record_key || ':' || a.value"
            label = "agent_file_name(r.app_card_json,a.value)"
        attachment = "a.value" if is_file else "NULL"
        normalized = "r.normalized_content" if args.kind == "message" else f"agent_normalize({label})"
        with closing(self._connect()) as db:
            db.set_progress_handler(query_deadline(), 10_000)
            has_transcripts = (
                args.kind == "message"
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_transcripts'"
                ).fetchone()
                is not None
            )
            has_identities_tags = (
                (is_chat or is_person)
                and self._table_has_column(db, "archive_identities", "tags_json")
            )
            has_profiles = (
                is_chat
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_conversation_profiles'"
                ).fetchone()
                is not None
            )
            has_members = (
                is_chat
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_conversation_members'"
                ).fetchone()
                is not None
            )
            has_identities = (
                (is_chat or is_person)
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_identities'"
                ).fetchone()
                is not None
            )
            if has_transcripts:
                table += (
                    " LEFT JOIN archive_transcripts t"
                    " ON t.archive_id=r.archive_id"
                    " AND t.record_key=r.record_key"
                    " AND (r.message_type IS NULL OR r.message_type='audio')"
                )
            if is_chat and has_profiles and has_identities:
                table += (
                    " LEFT JOIN archive_conversation_profiles pf"
                    " ON pf.archive_id=r.archive_id"
                    " AND pf.source_account_id=r.source_account_id"
                    " AND pf.conversation_id=r.conversation_id"
                    " LEFT JOIN archive_identities ci"
                    " ON ci.archive_id=r.archive_id"
                    " AND ci.source_account_id=r.source_account_id"
                    " AND ci.uid=pf.contact_uid"
                )
            elif is_person and has_identities:
                table += (
                    " LEFT JOIN archive_identities ci"
                    " ON ci.archive_id=r.archive_id"
                    " AND ci.source_account_id=r.source_account_id"
                    " AND ci.uid=r.sender_uid"
                )
            transcript_col = "t.text AS transcript_text" if has_transcripts else "NULL AS transcript_text"
            is_group_col = "coalesce(c.is_group, 0) AS is_group" if is_chat else "0 AS is_group"
            tags_col = (
                "ci.tags_json AS contact_tags_json"
                if ((is_chat and has_profiles and has_identities_tags) or (is_person and has_identities_tags))
                else "NULL AS contact_tags_json"
            )
            use_directory_match = is_chat or is_person
            if args.kind == "message":
                terms = parse_search_terms(args.query)
                if not terms:
                    return SearchPage([])
                filters = ["r.archive_id=?", "r.source_account_id=?"]
                params: list[str | int] = [grant.archive_id, grant.account_id]
                if has_transcripts:
                    for term in terms:
                        filters.append(
                            "(instr(r.normalized_content,?)>0 OR "
                            "(t.text IS NOT NULL AND instr(agent_normalize(t.text),?)>0))"
                        )
                        params.extend((term, term))
                else:
                    for term in terms:
                        filters.append("instr(r.normalized_content,?)>0")
                        params.append(term)
            elif is_chat and has_profiles and has_identities:
                match_clauses = [f"directory_match({label}, ci.display_name, ci.remark, ?)=1"]
                params = [grant.archive_id, grant.account_id, args.query]
                if has_identities_tags:
                    match_clauses.append("(coalesce(c.is_group, 0) = 0 AND directory_tags_match(ci.tags_json, ?)=1)")
                    params.append(args.query)
                    if has_members:
                        match_clauses.append(
                            """EXISTS (
                                SELECT 1 FROM archive_conversation_members m
                                JOIN archive_identities mi
                                  ON mi.archive_id=m.archive_id
                                 AND mi.source_account_id=m.source_account_id
                                 AND mi.uid=m.member_uid
                                WHERE m.archive_id=r.archive_id
                                  AND m.source_account_id=r.source_account_id
                                  AND m.conversation_id=r.conversation_id
                                  AND directory_tags_match(mi.tags_json, ?)=1
                            )"""
                        )
                        params.append(args.query)
                filters = ["r.archive_id=?", "r.source_account_id=?", f"({' OR '.join(match_clauses)})"]
            elif is_person and has_identities:
                if has_identities_tags:
                    match_expr = (
                        f"(directory_match({label}, ci.display_name, ci.remark, ?)=1"
                        " OR directory_tags_match(ci.tags_json, ?)=1)"
                    )
                    params = [grant.archive_id, grant.account_id, args.query, args.query]
                else:
                    match_expr = f"directory_match({label}, ci.display_name, ci.remark, ?)=1"
                    params = [grant.archive_id, grant.account_id, args.query]
                filters = ["r.archive_id=?", "r.source_account_id=?", match_expr]
            elif use_directory_match:
                filters = ["r.archive_id=?", "r.source_account_id=?", f"directory_match({label},?)=1"]
                params = [grant.archive_id, grant.account_id, args.query]
            else:
                normalized_query = normalize_search_text(args.query)
                filters = ["r.archive_id=?", "r.source_account_id=?", f"instr({normalized},?)>0"]
                params = [grant.archive_id, grant.account_id, normalized_query]
            allowed = (args.conversation_id,) if args.conversation_id else grant.scope.conversation_ids
            if allowed:
                filters.append("r.conversation_id IN (" + ",".join("?" for _ in allowed) + ")")
                params.extend(allowed)
            if args.date_from is not None:
                filters.append(f"{timestamp}>=?")
                params.append(args.date_from)
            if args.date_to is not None:
                filters.append(f"{timestamp}<=?")
                params.append(args.date_to)
            rank = (
                "row_number() OVER (PARTITION BY r.sender_uid ORDER BY r.created_at DESC,r.record_key)"
                if is_person else "1"
            )
            after = ""
            if position is not None:
                ts, _, previous_key = position.partition(":")
                after = "AND (ts < ? OR (ts = ? AND row_key > ?))"
                params.extend((int(ts), int(ts), previous_key))

            if use_directory_match:
                register_directory_match(db)
            else:
                def normalize_label(text: str | None) -> str:
                    return normalize_search_text(text or "")

                db.create_function("agent_normalize", 1, normalize_label, deterministic=True)
            if is_file:
                db.create_function("agent_file_name", 2, self._file_name, deterministic=True)
            rows = db.execute(f"""
                SELECT * FROM (
                  SELECT r.conversation_id AS chat_id,{key} AS row_key,{timestamp} AS ts,
                         {message} AS message_id,{attachment} AS attachment_id,
                         substr({label},1,240) AS summary,
                         length({label}) > 240 AS truncated,{transcript_col},
                         {is_group_col},{tags_col},{rank} AS rank
                  FROM {table} WHERE {" AND ".join(filters)}
                ) WHERE rank=1 {after} ORDER BY ts DESC,row_key ASC LIMIT ?
                """, (*params, args.limit + 1)).fetchall()
            rows_page = rows[:args.limit]
            member_hints: dict[str, dict[str, str]] = {}
            if is_chat and has_identities_tags and has_members:
                group_ids = [str(row["chat_id"]) for row in rows_page if bool(row["is_group"])]
                if group_ids:
                    g_placeholders = ",".join("?" for _ in group_ids)
                    m_rows = db.execute(
                        f"""
                        SELECT m.conversation_id, m.member_uid, m.display_name AS member_name,
                               m.group_alias, mi.display_name AS identity_name, mi.remark, mi.tags_json
                        FROM archive_conversation_members m
                        JOIN archive_identities mi
                          ON mi.archive_id=m.archive_id
                         AND mi.source_account_id=m.source_account_id
                         AND mi.uid=m.member_uid
                        WHERE m.archive_id=? AND m.source_account_id=?
                          AND m.conversation_id IN ({g_placeholders})
                          AND mi.tags_json IS NOT NULL
                        ORDER BY m.conversation_id ASC, m.is_self ASC, m.member_uid ASC
                        """,
                        (grant.archive_id, grant.account_id, *group_ids),
                    ).fetchall()
                    for mrow in m_rows:
                        cid = str(mrow["conversation_id"])
                        if cid in member_hints:
                            continue
                        mtags = decode_tags_json(mrow["tags_json"])
                        hit = first_matching_tag(mtags, args.query)
                        if hit is None:
                            continue
                        mname = (
                            (str(mrow["remark"]).strip() if mrow["remark"] else "")
                            or (str(mrow["identity_name"]).strip() if mrow["identity_name"] else "")
                            or (str(mrow["group_alias"]).strip() if mrow["group_alias"] else "")
                            or (str(mrow["member_name"]).strip() if mrow["member_name"] else "")
                            or str(mrow["member_uid"])
                        )
                        member_hints[cid] = {"member_name": mname, "tag": hit}
        items: list[Document] = []
        for row in rows_page:
            ref: Document = {"conversation_id": row["chat_id"], "message_id": row["message_id"]}
            if is_person:
                ref["sender_id"] = row["row_key"]
            if is_file:
                ref["attachment_id"] = row["attachment_id"]
            entry: Document = {
                "ref": ref, "summary": row["summary"], "created_at": row["ts"],
                "truncated": bool(row["truncated"]),
            }
            if is_chat or is_person:
                tags = () if (is_chat and bool(row["is_group"])) else decode_tags_json(row["contact_tags_json"])
                if tags:
                    entry["tags"] = list(tags)
            if is_chat:
                hint = member_hints.get(str(row["chat_id"]))
                if hint is not None:
                    entry["matched_member_tag"] = hint
            stt_raw = row["transcript_text"]
            if isinstance(stt_raw, str) and stt_raw.strip():
                excerpt, excerpt_truncated = transcript_search_excerpt(stt_raw, args.query)
                entry["transcript"] = excerpt
                entry["transcript_truncated"] = excerpt_truncated
            items.append(entry)
        cursor = f"{rows_page[-1]['ts']}:{rows_page[-1]['row_key']}" if len(rows) > args.limit else None
        return SearchPage(items, cursor)

    @staticmethod
    def _file_name(raw: str | None, blob_id: str) -> str | None:
        metadata = card_blob_metadata(raw).get(blob_id)
        if metadata is not None:
            return metadata[1]
        card = card_from_json(raw) if raw else None
        if card is not None and card.kind == "file":
            # Top-level file cards name their primary attachment.
            return card.title or None
        return None

    def _record(self, grant: Grant, ref: MessageRef) -> StoredRecord | None:
        row = self.records.get_conversation_message(
            grant.archive_id, ref.conversation_id, record_key=ref.message_id,
            source_account_id=grant.account_id,
        )
        if row is None or (row.source_account_id, row.conversation_id) != (
            grant.account_id, ref.conversation_id,
        ):
            return None
        return row

    def _message(self, grant: Grant, row: StoredRecord) -> Document:
        reply = None
        if row.reply_to_key and self._record(grant, MessageRef(
            conversation_id=row.conversation_id, message_id=row.reply_to_key,
        )) is not None:
            reply = row.reply_to_key
        attachments: list[Document] = [
            {"attachment_id": ref, "name": self._file_name(row.app_card_json, ref)}
            for ref in row.attachment_refs
        ]
        transcript_text = (
            row.transcript.text
            if row.transcript is not None and row.transcript.text.strip()
            else None
        )
        return message_document(
            MessageRef(conversation_id=row.conversation_id, message_id=row.record_key),
            created_at=row.created_at, message_type=row.message_type, sender_id=row.sender_uid,
            sender_name=row.sender_display_name, text=row.content_text, reply=reply,
            card=card_from_json(row.app_card_json) if row.app_card_json else None,
            attachments=attachments, transcript=transcript_text,
        )

    def message(self, grant: Grant, ref: MessageRef) -> Document | None:
        record = self._record(grant, ref)
        return self._message(grant, record) if record is not None else None

    def context(self, grant: Grant, args: Context) -> list[Document] | None:
        anchor = args.message_id
        if anchor is None:
            with closing(self._connect()) as db:
                row = db.execute("""
                    SELECT record_key FROM archive_records WHERE archive_id=? AND
                    source_account_id=? AND conversation_id=? AND created_at>=?
                    ORDER BY created_at,source_sequence,source_local_id,record_key LIMIT 1
                    """, (grant.archive_id, grant.account_id, args.conversation_id,
                          args.timestamp)).fetchone()
            if row is None:
                return None
            anchor = str(row[0])
        record = self._record(grant, MessageRef(conversation_id=args.conversation_id,
                                                message_id=anchor))
        if record is None:
            return None
        position = MessagePosition(record.created_at, record.source_sequence,
                                   record.source_local_id, record.record_key)
        older = self.records.list_conversation_messages_before(
            grant.archive_id, args.conversation_id, before=position, limit=args.before,
            source_account_id=grant.account_id,
        ).records if args.before else ()
        newer = self.records.list_conversation_messages_in_time_order(
            grant.archive_id, args.conversation_id, after=position, limit=args.after,
            source_account_id=grant.account_id,
        ).records if args.after else ()
        return [self._message(grant, row) for row in (*older, record, *newer)
                if row.source_account_id == grant.account_id and row.conversation_id == args.conversation_id]

    def file(self, grant: Grant, ref: FileRef, *, prepare: PrepareMode = "none") -> File | None:
        _ = prepare
        record = self._record(grant, ref)
        if record is None or ref.attachment_id not in record.attachment_refs:
            return None
        name = self._file_name(record.app_card_json, ref.attachment_id)
        mime = mimetypes.guess_type(name)[0] if name else None
        card = card_from_json(record.app_card_json) if record.app_card_json else None
        manifest = self.manifests.get_manifest(grant.archive_id, ref.attachment_id)
        thumbnail = self.manifests.get_manifest(grant.archive_id, thumbnail_blob_id(ref.attachment_id))
        variant = self._variant(card, ref.attachment_id) or "archived"
        if manifest is None or manifest.state != "remote_ready":
            manifest = thumbnail
            variant = "thumbnail"
            mime = None
        if manifest is None or manifest.state != "remote_ready":
            return File(ref, name, mime, None, "not_synced", None)
        try:
            objects, generation = (
                self.objects.snapshot() if isinstance(self.objects, ConfigurableObjectStore)
                else (self.objects, 1)
            )
        except ObjectStoreError:
            return File(ref, name, mime, manifest.size, "storage_unavailable", None)
        if generation != manifest.storage_generation:
            return File(ref, name, mime, manifest.size, "storage_unavailable", None)
        preview = None
        if thumbnail is not None and thumbnail.state == "remote_ready" and (
            generation == thumbnail.storage_generation and thumbnail.size <= IMAGE_LIMIT
        ):
            preview = partial(self._stream, objects, thumbnail)
        return File(ref, name, mime, manifest.size, "ready", variant,
                    lambda: self._stream(objects, manifest), preview)

    @staticmethod
    def _variant(card: AppCard | None, blob_id: str) -> str | None:
        if card is None:
            return None
        for item in card.items:
            media = item.remote_media
            if media is not None and media["blob_id"] == blob_id:
                return media["variant"]
            nested = RemoteReader._variant(item.nested, blob_id)
            if nested is not None:
                return nested
        return None

    @staticmethod
    def _stream(objects: ObjectStore, manifest: BlobManifestRecord) -> Iterator[bytes]:
        if isinstance(objects, StreamingObjectReader):
            try:
                stream = objects.open_object_stream(
                    manifest.object_scope,
                    manifest.object_key,
                    expected_size=manifest.size,
                    expected_sha256=manifest.sha256,
                )
            except ObjectStoreError as exc:
                raise OSError("Object unavailable") from exc
            try:
                yield from stream
            except ObjectStoreError as exc:
                raise OSError("Object could not be verified") from exc
            return
        with cast(BinaryIO, tempfile.TemporaryFile(mode="w+b")) as stream:
            try:
                attrs = objects.download_object(manifest.object_scope, manifest.object_key, stream)
            except ObjectStoreError as exc:
                raise OSError("Object unavailable") from exc
            if (attrs.size, attrs.sha256) != (manifest.size, manifest.sha256):
                raise OSError("Object could not be verified")
            stream.seek(0)
            while chunk := stream.read(64 * 1024):
                yield chunk

    def search_favorites(self, grant: Grant, args: Search, position: str | None) -> SearchPage:
        if grant.scope is None or not grant.scope.allow_favorites:
            raise ToolError("favorites_not_authorized")
        if args.mode == "semantic":
            sem_items, sem_status, sem_err = self._search_favorites_semantic(grant, args)
            return SearchPage(
                items=sem_items,
                next_position=None,
                status="ready",
                semantic_status=sem_status,
                semantic_error_code=sem_err,
            )
        literal_page = self._search_favorites_literal(grant, args, position)
        if args.mode != "hybrid" or position is not None:
            return literal_page
        sem_items, sem_status, sem_err = self._search_favorites_semantic(grant, args)
        literal_items = [dict(item) for item in literal_page.items]
        literal_ids: dict[str, int] = {}
        for idx, item in enumerate(literal_items):
            ref = item.get("ref")
            if isinstance(ref, Mapping):
                fid = cast(Mapping[str, object], ref).get("favorite_id")
                if isinstance(fid, str):
                    literal_ids[fid] = idx
        supplements: list[Document] = []
        for sem_doc in sem_items:
            ref = sem_doc.get("ref")
            fid = cast(Mapping[str, object], ref).get("favorite_id") if isinstance(ref, Mapping) else None
            if isinstance(fid, str) and fid in literal_ids:
                literal_items[literal_ids[fid]]["match_source"] = "literal+semantic"
            else:
                supplements.append(sem_doc)
        return SearchPage(
            items=literal_items,
            next_position=literal_page.next_position,
            status=literal_page.status,
            semantic_items=supplements,
            semantic_status=sem_status,
            semantic_error_code=sem_err,
        )

    def _search_favorites_literal(
        self, grant: Grant, args: Search, position: str | None
    ) -> SearchPage:
        terms = parse_search_terms(args.query)
        if not terms:
            return SearchPage([])
        with closing(self._connect()) as db:
            db.set_progress_handler(query_deadline(), 10_000)
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_favorites'"
            ).fetchone()
            if has_table is None:
                return SearchPage([], status="ready")

            def _norm(text: str | None) -> str:
                return normalize_search_text(text or "")

            db.create_function("agent_normalize", 1, _norm, deterministic=True)
            read_account_id = grant.account_id
            link_row = db.execute(
                "SELECT primary_account_id FROM archive_account_links "
                "WHERE archive_id = ? AND source_account_id = ?",
                (grant.archive_id, grant.account_id),
            ).fetchone()
            if link_row is not None:
                read_account_id = str(link_row["primary_account_id"])
            has_fav_tags = self._table_has_column(db, "archive_favorites", "tags_json")
            fav_tags_col = "f.tags_json AS tags_json" if has_fav_tags else "NULL AS tags_json"
            filters = ["f.archive_id = ?", "f.source_account_id = ?"]
            params: list[str | int] = [grant.archive_id, read_account_id]
            haystack = (
                "agent_normalize("
                "coalesce(f.title, '') || ' ' || coalesce(f.summary, '') || ' ' || "
                "coalesce(f.content_text, '') || ' ' || coalesce(f.source_display_name, '') || ' ' || "
                "coalesce(f.source_url, '') || ' ' || coalesce(a.content_text, ''))"
            )
            for term in terms:
                if has_fav_tags:
                    filters.append(
                        f"(instr({haystack}, ?) > 0 OR "
                        "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(f.tags_json) THEN f.tags_json ELSE '[]' END) jt "
                        "WHERE instr(agent_normalize(CAST(jt.value AS TEXT)), ?) > 0))"
                    )
                    params.extend((term, term))
                else:
                    filters.append(f"instr({haystack}, ?) > 0")
                    params.append(term)
            if args.date_from is not None:
                filters.append("f.favorited_at >= ?")
                params.append(args.date_from)
            if args.date_to is not None:
                filters.append("f.favorited_at <= ?")
                params.append(args.date_to)
            if position is not None:
                ts_raw, _, prev_id = position.partition(":")
                filters.append("(f.favorited_at < ? OR (f.favorited_at = ? AND f.favorite_id > ?))")
                params.extend((int(ts_raw), int(ts_raw), prev_id))
            rows = db.execute(
                f"""
                SELECT f.favorite_id, f.fav_type, f.type_label, f.category, f.title, f.summary,
                       f.content_text, f.source_display_name, f.source_url, f.favorited_at,
                       f.source_deleted_at, {fav_tags_col}
                FROM archive_favorites f
                LEFT JOIN archive_favorite_articles a
                  ON a.archive_id = f.archive_id
                 AND a.source_account_id = f.source_account_id
                 AND a.favorite_id = f.favorite_id
                 AND a.status = 'ready'
                WHERE {" AND ".join(filters)}
                ORDER BY f.favorited_at DESC, f.favorite_id ASC
                LIMIT ?
                """,
                (*params, args.limit + 1),
            ).fetchall()
        page_rows = rows[: args.limit]
        items: list[Document] = []
        for row in page_rows:
            raw_summary = str(row["summary"] or row["content_text"] or row["title"] or "")
            items.append(
                {
                    "ref": {"favorite_id": str(row["favorite_id"])},
                    "fav_type": int(row["fav_type"]),
                    "type_label": str(row["type_label"]),
                    "category": str(row["category"]),
                    "title": str(row["title"] or ""),
                    "summary": raw_summary[:240],
                    "source_display_name": row["source_display_name"],
                    "source_url": row["source_url"],
                    "created_at": int(row["favorited_at"]),
                    "source_deleted": row["source_deleted_at"] is not None,
                    "tags": list(decode_tags_json(row["tags_json"])),
                    "truncated": len(raw_summary) > 240,
                }
            )
        next_pos = (
            f"{page_rows[-1]['favorited_at']}:{page_rows[-1]['favorite_id']}"
            if len(rows) > args.limit and page_rows
            else None
        )
        return SearchPage(items, next_pos, "ready")

    def _search_favorites_semantic(
        self, grant: Grant, args: Search
    ) -> tuple[list[Document], str, str | None]:
        sem = self._semantic_service
        if sem is None or not sem.is_enabled():
            return [], "disabled", "SEMANTIC_DISABLED"
        try:
            details = self.records.list_favorites_for_semantic(
                grant.archive_id, source_account_id=grant.account_id, limit=500
            )
        except MetadataUnavailableError:
            return [], "unavailable", "METADATA_UNAVAILABLE"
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
                    if d.article_snapshot is not None and d.article_snapshot.status == "ready"
                    else None
                ),
                source_display_name=d.source_display_name,
                favorited_at=d.favorited_at,
                content_hash=f"{d.updated_at}:{len(d.content_text)}:{','.join(d.tags)}",
                tags=d.tags,
            )
            for d in details
            if (args.date_from is None or d.favorited_at >= args.date_from)
            and (args.date_to is None or d.favorited_at <= args.date_to)
        )
        try:
            page = search_favorites_semantic(
                cache_db_path=sem.semantic_db_path.with_name("semantic-favorites.sqlite"),
                scope_key=f"remote:{grant.archive_id}:{grant.account_id}",
                query=args.query,
                docs=docs,
                embed_fn=lambda texts, purpose: sem.embed_for_favorites(
                    grant.archive_id, texts, purpose
                ),
                limit=args.limit,
            )
        except SemanticBusyError:
            return [], "busy", "SEMANTIC_BUSY"
        except SemanticError:
            return [], "unavailable", "SEMANTIC_UNAVAILABLE"
        status = str(page.get("semantic_status", "ready"))
        raw_items = page.get("items")
        if not isinstance(raw_items, list):
            return [], status, None
        items: list[Document] = []
        for entry in cast(list[object], raw_items):
            if not isinstance(entry, Mapping):
                continue
            em = cast(Mapping[str, object], entry)
            fid = em.get("favorite_id")
            if not isinstance(fid, str):
                continue
            snippet = str(em.get("snippet") or "")
            items.append(
                {
                    "ref": {"favorite_id": fid},
                    "fav_type": em.get("fav_type"),
                    "type_label": em.get("type_label"),
                    "category": em.get("category"),
                    "title": em.get("title"),
                    "summary": snippet[:240],
                    "source_display_name": em.get("source_display_name"),
                    "created_at": em.get("favorited_at"),
                    "score": em.get("score"),
                    "relevance_tier": em.get("relevance_tier"),
                    "tags": em.get("tags") if isinstance(em.get("tags"), list) else [],
                    "match_source": "semantic",
                    "truncated": len(snippet) > 240,
                }
            )
        return items, status, None

    def get_favorite(self, grant: Grant, favorite_id: str) -> Document | None:
        if grant.scope is None or not grant.scope.allow_favorites:
            raise ToolError("favorites_not_authorized")
        try:
            detail = self.records.get_favorite(
                grant.archive_id, favorite_id, source_account_id=grant.account_id
            )
        except MetadataUnavailableError as exc:
            raise ToolError("unavailable") from exc
        if detail is None:
            return None
        payload_obj: object = None
        if detail.payload_json:
            try:
                payload_obj = json.loads(detail.payload_json)
            except json.JSONDecodeError:
                payload_obj = None
        source_jump: Document | None = None
        if (
            detail.source_conversation_uid
            and detail.source_message_key
            and grant.scope.allows(detail.source_conversation_uid)
        ):
            source_jump = {
                "conversation_id": detail.source_conversation_uid,
                "message_id": detail.source_message_key,
                "display_name": detail.source_display_name or detail.source_conversation_uid,
            }
        attachments: list[Document] = [
            {
                "attachment_id": att.attachment_id,
                "ordinal": att.ordinal,
                "kind": att.kind,
                "name": att.file_name,
                "mime_type": att.mime_type,
                "size": att.size,
                "duration_ms": att.duration_ms,
                "status": "ready" if att.blob_id else att.cache_status,
            }
            for att in detail.attachments
        ]
        article_snapshot: Document | None = (
            {
                "source_url": detail.article_snapshot.source_url,
                "status": detail.article_snapshot.status,
                "article_title": detail.article_snapshot.article_title,
                "author": detail.article_snapshot.author,
                "content_text": detail.article_snapshot.content_text,
                "failure_reason": detail.article_snapshot.failure_reason,
                "fetched_at": detail.article_snapshot.fetched_at,
            }
            if detail.article_snapshot is not None
            else None
        )
        return {
            "favorite_id": detail.id,
            "fav_type": detail.fav_type,
            "type_label": detail.type_label,
            "category": detail.category,
            "title": detail.title,
            "summary": detail.summary,
            "content_text": detail.content_text,
            "payload": payload_obj,
            "source_display_name": detail.source_display_name,
            "source_url": detail.source_url,
            "favorited_at": detail.favorited_at,
            "source_deleted": detail.source_deleted,
            "source_jump": source_jump,
            "attachments": attachments,
            "article_snapshot": article_snapshot,
            "tags": list(detail.tags),
        }
